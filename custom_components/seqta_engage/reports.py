"""Optional copy of each school report PDF to OneDrive, through Home
Assistant's own OneDrive integration (its ``onedrive.upload`` action).

* Nothing is kept on the Home Assistant machine. The PDF is written to a
  temporary file (the OneDrive action only takes a file path), uploaded, and
  the temporary file is deleted straight away.
* A small ledger remembers which reports were copied, so each one is uploaded
  once, also across restarts. Turning the option on copies every report SEQTA
  still lists, oldest first.
* Files land in OneDrive under ``Apps/Home Assistant/<folder>/<child>/``
  (the only place HA's integration may write), for example
  ``Apps/Home Assistant/School Reports/Sam/2026 Semester 2 - Y06 (2026-12-10).pdf``.
* A failure (no internet, OneDrive signed out) stops the run; it is tried
  again after ``RETRY_MINUTES``.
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
from .model import Child, Report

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
    """Write the temporary file (runs in a worker thread)."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(data)


def _remove(path: str) -> None:
    """Delete the temporary file and its folder if empty (worker thread)."""
    try:
        os.remove(path)
        os.rmdir(os.path.dirname(path))
    except OSError:
        pass  # already gone, or another upload is using the folder


class ReportArchiver:
    """Copies reports that are not in OneDrive yet, one at a time."""

    def __init__(
        self,
        hass: HomeAssistant,
        coordinator: SeqtaCoordinator,
        onedrive_entry_id: str,
        folder: str,
    ) -> None:
        self.hass = hass
        self.coordinator = coordinator
        self.onedrive_entry_id = onedrive_entry_id
        # Slashes at the ends would make an empty folder name in OneDrive.
        self.folder = folder.strip(" /") or "School Reports"
        self._store: Store[dict[str, dict[str, Any]]] = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.{coordinator.entry.entry_id}.reports"
        )
        # Ledger: {report uuid: {"path": where it went, "at": when}}.
        self.done: dict[str, dict[str, Any]] = {}
        self.last_error: str | None = None
        self._task: asyncio.Task | None = None
        self._not_before: datetime | None = None  # no retry before this time

    async def async_load(self) -> None:
        """Read the ledger saved by earlier runs."""
        self.done = await self._store.async_load() or {}

    def onedrive_path(self, report: Report) -> str | None:
        """Where a report was put in OneDrive, or None if not copied yet."""
        entry = self.done.get(report.uuid)
        return entry["path"] if entry else None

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
        if not any(r.uuid not in self.done for c in children for r in c.reports):
            return
        self._task = self.coordinator.entry.async_create_background_task(
            self.hass, self._run(children), "seqta_engage report copy"
        )

    async def _run(self, children: list[Child]) -> None:
        for child in children:
            # Oldest first, so the newest report is the last one written.
            for report in reversed(child.reports):
                if report.uuid in self.done:
                    continue
                try:
                    path = await self._copy(child, report)
                except (SeqtaError, HomeAssistantError, OSError) as err:
                    self.last_error = str(err) or type(err).__name__
                    self._not_before = dt_util.utcnow() + timedelta(
                        minutes=RETRY_MINUTES
                    )
                    _LOGGER.warning(
                        "Could not copy the report '%s' for %s to OneDrive, "
                        "retrying in %d min: %s",
                        report.title,
                        child.name,
                        RETRY_MINUTES,
                        self.last_error,
                    )
                    self.coordinator.async_update_listeners()
                    return
                self.done[report.uuid] = {
                    "path": path,
                    "at": dt_util.utcnow().isoformat(),
                }
                await self._store.async_save(self.done)
                self.last_error = None
                # Let the "latest report" sensor show the new OneDrive path.
                self.coordinator.async_update_listeners()

    def _temp_path(self, child: Child, report: Report) -> str:
        """A path the OneDrive action is allowed to read from."""
        media = self.hass.config.media_dirs.get("local") or next(
            iter(self.hass.config.media_dirs.values()), None
        )
        if not media:
            raise HomeAssistantError("Home Assistant has no media folder to stage the file in")
        # The child's id keeps two children's same-named reports apart.
        path = os.path.join(media, TEMP_FOLDER, str(child.id), report.filename)
        if not self.hass.config.is_allowed_path(path):
            raise HomeAssistantError(f"Home Assistant may not read files in {media}")
        return path

    async def _copy(self, child: Child, report: Report) -> str:
        """Download one report and upload it. Returns its OneDrive path."""
        data = await self.coordinator.client.report_pdf(report.uuid)
        path = self._temp_path(child, report)
        destination = f"{self.folder}/{child.name}"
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
            # Never leave a report lying on the Home Assistant machine.
            await self.hass.async_add_executor_job(_remove, path)
        return f"{ONEDRIVE_APP_FOLDER}/{destination}/{report.filename}"
