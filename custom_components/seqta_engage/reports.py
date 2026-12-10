"""Optional copies of school files: to a folder, to OneDrive, or both.

Two kinds of file are handled:

* **Reports** - the PDF school reports SEQTA lists for each child, saved as
  ``<base>/<child>/<file>.pdf``.
* **Assignment feedback** - one small web page per marked assessment with the
  teacher's comment, saved as ``<base>/<year>/Week NN/<child>/<file>.html``.

Each kind has its own two destinations, switched on under Configure:

* **Folder** - any folder Home Assistant may write to, typically a NAS share
  added under Settings > System > Storage (it appears as ``/media/<name>``).
* **OneDrive** - through Home Assistant's own OneDrive integration (its
  ``onedrive.upload`` action). Files land under ``Apps/Home Assistant/``
  (the only place that integration may write). The action only takes a file
  path, so the file passes through a temporary copy that is deleted straight
  after the upload.

How it behaves:

* A small ledger remembers what went where, so each file is copied once per
  destination, also across restarts. Switching a destination on copies
  everything SEQTA still lists, oldest first.
* Each file is fetched from SEQTA once, even when it goes to both places.
* A failure (NAS offline, OneDrive signed out) stops the run; it is tried
  again after ``RETRY_MINUTES``. One destination failing does not undo the
  other.
* Feedback is looked for in the background, never during Home Assistant's
  start-up: every term on the first pass, then only the two newest terms.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .api import SeqtaError
from .const import DOMAIN
from .model import (
    FOLDER,
    ONEDRIVE,
    Child,
    Feedback,
    Report,
    feedback_filenames,
    feedback_html,
    parse_feedback,
    subject_pairs,
    upgrade_ledger,
)

if TYPE_CHECKING:
    from .coordinator import SeqtaCoordinator

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 1
RETRY_MINUTES = 15
# Folder for the short-lived temporary file, inside HA's media folder.
TEMP_FOLDER = ".seqta_engage_tmp"
# The part of OneDrive that Home Assistant's integration writes to.
ONEDRIVE_APP_FOLDER = "Apps/Home Assistant"
# The two kinds of file.
REPORT = "report"
FEEDBACK = "feedback"
# After the first full pass, only this many of the newest terms are checked.
RECENT_TERMS = 2


@dataclass
class Job:
    """One file that should exist at every switched-on destination."""

    kind: str  # REPORT or FEEDBACK
    key: str  # its key in the ledger
    label: str  # for log messages
    child: Child
    folders: tuple[str, ...]  # folders under the base, ending with the child
    filename: str
    fetch: Callable[[], Awaitable[bytes]]  # gets the file's bytes from SEQTA


def _write(path: str, data: bytes) -> None:
    """Write a file, replacing any older copy (runs in a worker thread).

    Written under a temporary name first, so a half-written file is never
    left behind if the NAS drops out part-way.
    """
    os.makedirs(os.path.dirname(path), exist_ok=True)
    partial = path + ".part"
    with open(partial, "wb") as handle:
        handle.write(data)
    os.replace(partial, path)


def _remove(path: str) -> None:
    """Delete the temporary file and its folder if empty (worker thread)."""
    try:
        os.remove(path)
        os.rmdir(os.path.dirname(path))
    except OSError:
        pass  # already gone, or another upload is using the folder


def feedback_key(child: Child, item: Feedback) -> str:
    """Ledger key for one feedback item (ids are only unique per student)."""
    return f"feedback:{child.id}:{item.uid}"


class ReportArchiver:
    """Copies reports and feedback that are not at every destination yet."""

    def __init__(
        self,
        hass: HomeAssistant,
        coordinator: SeqtaCoordinator,
        onedrive_entry_id: str | None,
        report_onedrive_folder: str,
        report_dir: str | None,
        feedback_onedrive_folder: str | None = None,
        feedback_dir: str | None = None,
    ) -> None:
        self.hass = hass
        self.coordinator = coordinator
        self.onedrive_entry_id = onedrive_entry_id or None

        def tidy(text: str | None) -> str | None:
            """Empty means "off"; slashes at the ends make empty folder names."""
            return (text or "").strip().strip("/") or None

        def local(text: str | None) -> str | None:
            return (text or "").strip() or None

        # Where each kind goes: {kind: {destination: base}}. Only switched-on
        # destinations are listed. OneDrive needs an account as well.
        has_onedrive = bool(self.onedrive_entry_id)
        wanted = {
            REPORT: {
                FOLDER: local(report_dir),
                ONEDRIVE: (tidy(report_onedrive_folder) or "School Reports")
                if has_onedrive
                else None,
            },
            FEEDBACK: {
                FOLDER: local(feedback_dir),
                ONEDRIVE: tidy(feedback_onedrive_folder) if has_onedrive else None,
            },
        }
        self.bases: dict[str, dict[str, str]] = {
            kind: {place: base for place, base in places.items() if base}
            for kind, places in wanted.items()
        }
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.{coordinator.entry.entry_id}.reports"
        )
        # Ledger: {key: {destination: {"path": where, "at": when}}}.
        self.done: dict[str, dict[str, dict[str, str]]] = {}
        # Last problem per kind and destination (None = fine), for the sensors.
        self.errors: dict[tuple[str, str], str | None] = {
            (kind, place): None for kind, places in self.bases.items() for place in places
        }
        # Released feedback found so far: {child id: {assessment id: item}}.
        self.feedback: dict[int, dict[int, Feedback]] = {}
        self._scanned_all: set[int] = set()  # children whose every term was read
        self._last_scan: datetime | None = None
        self._task: asyncio.Task | None = None
        self._not_before: datetime | None = None  # no retry before this time

    @property
    def enabled(self) -> bool:
        """True when at least one destination is switched on."""
        return any(self.bases.values())

    def destinations(self, kind: str) -> tuple[str, ...]:
        """The switched-on destinations for one kind of file."""
        return tuple(self.bases[kind])

    async def async_load(self) -> None:
        """Read the ledger saved by earlier runs."""
        self.done = upgrade_ledger(await self._store.async_load())

    # --- questions the sensors ask ------------------------------------------
    def path(self, key: str, destination: str) -> str | None:
        """Where a file was put at one destination, or None if not yet."""
        entry = self.done.get(key, {}).get(destination)
        return entry["path"] if entry else None

    def report_count(self, child: Child, destination: str) -> int:
        """How many of a child's reports are at one destination."""
        return sum(1 for r in child.reports if self.path(r.uuid, destination))

    def feedback_items(self, child: Child) -> list[Feedback]:
        """A child's released feedback, newest due date first."""
        items = self.feedback.get(child.id, {}).values()
        return sorted(items, key=lambda i: (i.due is not None, i.due, i.uid), reverse=True)

    def feedback_count(self, child: Child, destination: str) -> int:
        """How many of a child's feedback files are at one destination."""
        return sum(
            1
            for item in self.feedback.get(child.id, {}).values()
            if self.path(feedback_key(child, item), destination)
        )

    # --- what needs doing ---------------------------------------------------
    def _missing(self, job: Job) -> list[str]:
        """The switched-on destinations this file has not reached."""
        have = self.done.get(job.key, {})
        return [d for d in self.bases[job.kind] if d not in have]

    def _jobs(self, children: list[Child]) -> list[Job]:
        """Every file that should exist, oldest first within each child."""
        jobs: list[Job] = []
        client = self.coordinator.client
        for child in children:
            if self.bases[REPORT]:
                # Oldest first, so the newest report is the last one written.
                for report in reversed(child.reports):
                    jobs.append(self._report_job(child, report))
            if self.bases[FEEDBACK]:
                items = list(reversed(self.feedback_items(child)))
                names = feedback_filenames(items)
                for item in items:

                    async def fetch(child: Child = child, item: Feedback = item) -> bytes:
                        detail = await client.assessment(child.id, item.uid, item.metaclass)
                        return feedback_html(child.name, item, detail).encode("utf-8")

                    jobs.append(
                        Job(
                            kind=FEEDBACK,
                            key=feedback_key(child, item),
                            label=f"feedback '{item.title}'",
                            child=child,
                            folders=(*item.folders, child.name),
                            filename=names[item.uid],
                            fetch=fetch,
                        )
                    )
        return jobs

    def _report_job(self, child: Child, report: Report) -> Job:
        client = self.coordinator.client

        async def fetch() -> bytes:
            return await client.report_pdf(report.uuid)

        return Job(
            kind=REPORT,
            key=report.uuid,
            label=f"report '{report.title}'",
            child=child,
            folders=(child.name,),
            filename=report.filename,
            fetch=fetch,
        )

    def _scan_due(self) -> bool:
        """True when it is time to look for newly released feedback."""
        if not self.bases[FEEDBACK]:
            return False
        if self._last_scan is None:
            return True
        every = self.coordinator.update_interval or timedelta(hours=6)
        return dt_util.utcnow() - self._last_scan >= every

    @callback
    def kick(self) -> None:
        """Start a run unless one is going or a retry wait is on.

        Called after every refresh and every minute tick; it costs nothing
        when there is nothing to look for and every file is already copied.
        """
        if self._task and not self._task.done():
            return
        if self._not_before and dt_util.utcnow() < self._not_before:
            return
        children = list((self.coordinator.data or {}).values())
        if not children:
            return
        if not self._scan_due() and not any(self._missing(j) for j in self._jobs(children)):
            return
        self._task = self.coordinator.entry.async_create_background_task(
            self.hass, self._run(children), "seqta_engage file copy"
        )

    # --- the run ------------------------------------------------------------
    async def _scan(self, children: list[Child]) -> None:
        """Ask SEQTA which assessments have feedback released."""
        client = self.coordinator.client
        for position, child in enumerate(children):
            groups = await client.subjects(child.id)
            terms = subject_pairs(groups, child.full_name, position)
            # Everything once, then only the newest terms.
            if child.id in self._scanned_all:
                terms = terms[:RECENT_TERMS]
            found = self.feedback.setdefault(child.id, {})
            for pairs in terms:
                for programme, metaclass in pairs:
                    payload = await client.past_assessments(child.id, programme, metaclass)
                    for item in parse_feedback(payload):
                        found[item.uid] = item
            self._scanned_all.add(child.id)
        self._last_scan = dt_util.utcnow()

    async def _run(self, children: list[Child]) -> None:
        if self._scan_due():
            try:
                await self._scan(children)
            except (SeqtaError, KeyError, TypeError, ValueError) as err:
                # Carry on with the files already known; look again later.
                _LOGGER.warning("Could not list assignment feedback: %s", err)
                self._last_scan = dt_util.utcnow()
            self.coordinator.async_update_listeners()

        for job in self._jobs(children):
            missing = self._missing(job)
            if not missing:
                continue
            try:
                # One fetch serves every destination.
                data = await job.fetch()
            except (SeqtaError, KeyError, TypeError, ValueError) as err:
                self._failed(missing, job, err)
                return
            for destination in missing:
                try:
                    if destination == FOLDER:
                        path = await self._save(job, data)
                    else:
                        path = await self._upload(job, data)
                except (HomeAssistantError, OSError) as err:
                    self._failed([destination], job, err)
                    return
                self.done.setdefault(job.key, {})[destination] = {
                    "path": path,
                    "at": dt_util.utcnow().isoformat(),
                }
                await self._store.async_save(self.done)
                self.errors[(job.kind, destination)] = None
                # Let the sensors show the new path and count.
                self.coordinator.async_update_listeners()

    def _failed(self, destinations: list[str], job: Job, err: Exception) -> None:
        """Note a failure and hold off until the retry time."""
        text = str(err) or type(err).__name__
        for destination in destinations:
            self.errors[(job.kind, destination)] = text
        self._not_before = dt_util.utcnow() + timedelta(minutes=RETRY_MINUTES)
        _LOGGER.warning(
            "Could not copy the %s for %s (%s), retrying in %d min: %s",
            job.label,
            job.child.name,
            ", ".join(destinations),
            RETRY_MINUTES,
            text,
        )
        self.coordinator.async_update_listeners()

    # --- folder (NAS share) -------------------------------------------------
    async def _save(self, job: Job, data: bytes) -> str:
        """Write one file into the chosen folder. Returns its path."""
        base = self.bases[job.kind][FOLDER]
        # Checked on every save: a NAS share that is not mounted must fail
        # here, not quietly fill Home Assistant's own disk instead.
        if not await self.hass.async_add_executor_job(os.path.isdir, base):
            raise HomeAssistantError(f"the folder {base} is not there (NAS offline?)")
        path = os.path.join(base, *job.folders, job.filename)
        if not self.hass.config.is_allowed_path(path):
            raise HomeAssistantError(f"Home Assistant may not write to {base}")
        await self.hass.async_add_executor_job(_write, path, data)
        return path

    # --- OneDrive -----------------------------------------------------------
    def _temp_path(self, job: Job) -> str:
        """A path the OneDrive action is allowed to read from."""
        media = self.hass.config.media_dirs.get("local") or next(
            iter(self.hass.config.media_dirs.values()), None
        )
        if not media:
            raise HomeAssistantError(
                "Home Assistant has no media folder to stage the file in"
            )
        # The child's id keeps two children's same-named files apart.
        path = os.path.join(media, TEMP_FOLDER, str(job.child.id), job.filename)
        if not self.hass.config.is_allowed_path(path):
            raise HomeAssistantError(f"Home Assistant may not read files in {media}")
        return path

    async def _upload(self, job: Job, data: bytes) -> str:
        """Upload one file to OneDrive. Returns its OneDrive path."""
        path = self._temp_path(job)
        destination = "/".join((self.bases[job.kind][ONEDRIVE], *job.folders))
        await self.hass.async_add_executor_job(_write, path, data)
        try:
            await self.hass.services.async_call(
                "onedrive",
                "upload",
                {
                    "config_entry_id": self.onedrive_entry_id,
                    "filename": [path],
                    "destination_folder": destination,
                },
                blocking=True,
            )
        finally:
            # Never leave the temporary copy on the Home Assistant machine.
            await self.hass.async_add_executor_job(_remove, path)
        return f"{ONEDRIVE_APP_FOLDER}/{destination}/{job.filename}"
