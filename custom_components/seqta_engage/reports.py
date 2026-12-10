"""Optional copies of each school report PDF: to a folder, to OneDrive, or both.

Two destinations, each switched on under Configure and each independent:

* **Folder** - any folder Home Assistant may write to, typically a NAS share
  added under Settings > System > Storage (it appears as ``/media/<name>``).
  Reports are saved as ``<folder>/<child>/<file name>.pdf``.
* **OneDrive** - through Home Assistant's own OneDrive integration (its
  ``onedrive.upload`` action). Files land under
  ``Apps/Home Assistant/<folder>/<child>/`` (the only place that integration
  may write). The action only takes a file path, so the PDF passes through a
  temporary file that is deleted straight after the upload.

How it behaves:

* A small ledger remembers which reports went where, so each report is
  copied once per destination, also across restarts. Switching a destination
  on copies every report SEQTA still lists, oldest first.
* Each report is downloaded from SEQTA once, even when it goes to both places.
* A failure (NAS offline, OneDrive signed out) stops the run; it is tried
  again after ``RETRY_MINUTES``. One destination failing does not undo the
  other.
"""

from __future__ import annotations

import asyncio
import logging
import os
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .api import SeqtaError
from .const import DOMAIN
from .model import FOLDER, ONEDRIVE, Child, Report, upgrade_ledger

if TYPE_CHECKING:
    from .coordinator import SeqtaCoordinator

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 1
RETRY_MINUTES = 15
# Folder for the short-lived temporary file, inside HA's media folder.
TEMP_FOLDER = ".seqta_engage_tmp"
# The part of OneDrive that Home Assistant's integration writes to.
ONEDRIVE_APP_FOLDER = "Apps/Home Assistant"


def _write(path: str, data: bytes) -> None:
    """Write a file, replacing any older copy (runs in a worker thread).

    Written under a temporary name first, so a half-written PDF is never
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


class ReportArchiver:
    """Copies reports that are not at every chosen destination yet."""

    def __init__(
        self,
        hass: HomeAssistant,
        coordinator: SeqtaCoordinator,
        onedrive_entry_id: str | None,
        onedrive_folder: str,
        local_folder: str | None,
    ) -> None:
        self.hass = hass
        self.coordinator = coordinator
        self.onedrive_entry_id = onedrive_entry_id or None
        # Slashes at the ends would make an empty folder name in OneDrive.
        self.onedrive_folder = onedrive_folder.strip(" /") or "School Reports"
        self.local_folder = (local_folder or "").strip() or None
        # The destinations that are switched on, in the order they are tried.
        self.destinations: tuple[str, ...] = tuple(
            name
            for name, enabled in ((FOLDER, self.local_folder), (ONEDRIVE, self.onedrive_entry_id))
            if enabled
        )
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.{coordinator.entry.entry_id}.reports"
        )
        # Ledger: {report uuid: {destination: {"path": where, "at": when}}}.
        self.done: dict[str, dict[str, dict[str, str]]] = {}
        # Last problem per destination (None = fine), shown on the sensor.
        self.errors: dict[str, str | None] = dict.fromkeys(self.destinations)
        self._task: asyncio.Task | None = None
        self._not_before: datetime | None = None  # no retry before this time

    async def async_load(self) -> None:
        """Read the ledger saved by earlier runs."""
        self.done = upgrade_ledger(await self._store.async_load())

    def path(self, report: Report, destination: str) -> str | None:
        """Where a report was put at one destination, or None if not yet."""
        entry = self.done.get(report.uuid, {}).get(destination)
        return entry["path"] if entry else None

    def count(self, child: Child, destination: str) -> int:
        """How many of a child's reports are at one destination."""
        return sum(1 for r in child.reports if self.path(r, destination))

    def _missing(self, report: Report) -> list[str]:
        """The switched-on destinations this report has not reached."""
        have = self.done.get(report.uuid, {})
        return [d for d in self.destinations if d not in have]

    @callback
    def kick(self) -> None:
        """Start a run unless one is going or a retry wait is on.

        Called after every refresh and every minute tick; it costs nothing
        when every report is already copied.
        """
        if self._task and not self._task.done():
            return
        if self._not_before and dt_util.utcnow() < self._not_before:
            return
        children = list((self.coordinator.data or {}).values())
        if not any(self._missing(r) for c in children for r in c.reports):
            return
        self._task = self.coordinator.entry.async_create_background_task(
            self.hass, self._run(children), "seqta_engage report copy"
        )

    async def _run(self, children: list[Child]) -> None:
        for child in children:
            # Oldest first, so the newest report is the last one written.
            for report in reversed(child.reports):
                missing = self._missing(report)
                if not missing:
                    continue
                try:
                    # One download serves every destination.
                    data = await self.coordinator.client.report_pdf(report.uuid)
                except SeqtaError as err:
                    self._failed(missing, child, report, err)
                    return
                for destination in missing:
                    try:
                        if destination == FOLDER:
                            path = await self._save(child, report, data)
                        else:
                            path = await self._upload(child, report, data)
                    except (HomeAssistantError, OSError) as err:
                        self._failed([destination], child, report, err)
                        return
                    self.done.setdefault(report.uuid, {})[destination] = {
                        "path": path,
                        "at": dt_util.utcnow().isoformat(),
                    }
                    await self._store.async_save(self.done)
                    self.errors[destination] = None
                    # Let the "latest report" sensor show the new path.
                    self.coordinator.async_update_listeners()

    def _failed(
        self, destinations: list[str], child: Child, report: Report, err: Exception
    ) -> None:
        """Note a failure and hold off until the retry time."""
        text = str(err) or type(err).__name__
        for destination in destinations:
            self.errors[destination] = text
        self._not_before = dt_util.utcnow() + timedelta(minutes=RETRY_MINUTES)
        _LOGGER.warning(
            "Could not copy the report '%s' for %s (%s), retrying in %d min: %s",
            report.title,
            child.name,
            ", ".join(destinations),
            RETRY_MINUTES,
            text,
        )
        self.coordinator.async_update_listeners()

    # --- folder (NAS share) -------------------------------------------------
    async def _save(self, child: Child, report: Report, data: bytes) -> str:
        """Write one report into the chosen folder. Returns its path."""
        folder = self.local_folder or ""
        # Checked on every save: a NAS share that is not mounted must fail
        # here, not quietly fill Home Assistant's own disk instead.
        if not await self.hass.async_add_executor_job(os.path.isdir, folder):
            raise HomeAssistantError(f"the folder {folder} is not there (NAS offline?)")
        path = os.path.join(folder, child.name, report.filename)
        if not self.hass.config.is_allowed_path(path):
            raise HomeAssistantError(f"Home Assistant may not write to {folder}")
        await self.hass.async_add_executor_job(_write, path, data)
        return path

    # --- OneDrive -----------------------------------------------------------
    def _temp_path(self, child: Child, report: Report) -> str:
        """A path the OneDrive action is allowed to read from."""
        media = self.hass.config.media_dirs.get("local") or next(
            iter(self.hass.config.media_dirs.values()), None
        )
        if not media:
            raise HomeAssistantError(
                "Home Assistant has no media folder to stage the file in"
            )
        # The child's id keeps two children's same-named reports apart.
        path = os.path.join(media, TEMP_FOLDER, str(child.id), report.filename)
        if not self.hass.config.is_allowed_path(path):
            raise HomeAssistantError(f"Home Assistant may not read files in {media}")
        return path

    async def _upload(self, child: Child, report: Report, data: bytes) -> str:
        """Upload one report to OneDrive. Returns its OneDrive path."""
        path = self._temp_path(child, report)
        destination = f"{self.onedrive_folder}/{child.name}"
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
        return f"{ONEDRIVE_APP_FOLDER}/{destination}/{report.filename}"
