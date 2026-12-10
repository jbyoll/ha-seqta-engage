"""Reads every child's timetable and assignments from SEQTA on a schedule."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PASSWORD, CONF_URL, CONF_USERNAME
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import SeqtaAuthError, SeqtaClient, SeqtaError
from .const import (
    CONF_DAILY_SUMMARY,
    CONF_DAYS_AHEAD,
    CONF_FEEDBACK_DIR,
    CONF_FEEDBACK_FOLDER,
    CONF_NORMAL_UNIFORM,
    CONF_ONEDRIVE_ENTRY,
    CONF_PERIOD_TIMES,
    CONF_REPORTS_DIR,
    CONF_REPORTS_FOLDER,
    CONF_SCAN_INTERVAL,
    CONF_SPORT_KEYWORDS,
    CONF_SPORT_UNIFORM,
    DEFAULT_OPTIONS,
    DOMAIN,
    PARTIAL_ACCEPT_AFTER,
    PAST_DAYS,
)
from .model import (
    Child,
    SchoolDay,
    build_days,
    display_names,
    looks_partial,
    parse_assignments,
    parse_period_times,
    parse_reports,
    sport_pattern,
)
from .reports import ReportArchiver

_LOGGER = logging.getLogger(__name__)


class SeqtaCoordinator(DataUpdateCoordinator[dict[int, Child]]):
    """Holds {student id: Child} for one parent login."""

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, session: Any
    ) -> None:
        # Options the user has not set yet fall back to the defaults.
        options = {**DEFAULT_OPTIONS, **entry.options}
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(hours=options[CONF_SCAN_INTERVAL]),
        )
        self.entry = entry
        self.base_url: str = entry.data[CONF_URL]
        self.client = SeqtaClient(
            session, self.base_url, entry.data[CONF_USERNAME], entry.data[CONF_PASSWORD]
        )
        self.days_ahead: int = options[CONF_DAYS_AHEAD]
        self.daily_summary: bool = options[CONF_DAILY_SUMMARY]
        self._sport_name: str = options[CONF_SPORT_UNIFORM]
        self._normal_name: str = options[CONF_NORMAL_UNIFORM]
        self._sport = sport_pattern(options[CONF_SPORT_KEYWORDS])
        try:
            self._period_times = parse_period_times(options[CONF_PERIOD_TIMES])
        except ValueError:
            # The Configure dialog checks this text, so this should not happen.
            _LOGGER.warning("Ignoring unreadable period times in the options")
            self._period_times = {}
        # When SEQTA last answered properly (shown by the "last update" sensor).
        self.last_success: datetime | None = None
        # How many partial-looking replies in a row, per child.
        self._suspect: dict[int, int] = {}
        # Optional copies of report PDFs to a folder and/or OneDrive (None
        # when neither is set up).
        self.archiver: ReportArchiver | None = None
        archiver = ReportArchiver(
            hass,
            self,
            options[CONF_ONEDRIVE_ENTRY],
            options[CONF_REPORTS_FOLDER],
            options[CONF_REPORTS_DIR],
            options[CONF_FEEDBACK_FOLDER],
            options[CONF_FEEDBACK_DIR],
        )
        if archiver.enabled:
            self.archiver = archiver

    def uniform(self, day: SchoolDay) -> str:
        """The uniform wording for one school day."""
        return self._sport_name if day.sport else self._normal_name

    @callback
    def async_tick(self, now: datetime) -> None:
        """Once a minute: let the entities work out "current class" again.

        No call to SEQTA is made; the entities just re-read the stored data.
        """
        if self.data:
            # The report copier listens too, so a failed copy is retried.
            self.async_update_listeners()

    async def _async_update_data(self) -> dict[int, Child]:
        today = dt_util.now().date()
        first = today - timedelta(days=PAST_DAYS)
        last = today + timedelta(days=self.days_ahead)
        previous = self.data or {}
        result: dict[int, Child] = {}
        try:
            listed = await self.client.children()
            if not listed:
                raise UpdateFailed("SEQTA listed no children for this login")
            names = display_names(listed)
            for child_id, full_name in listed:
                old = previous.get(child_id)
                items, cycles = await self.client.timetable(child_id, first, last)
                days = build_days(items, cycles, self._period_times, self._sport)

                # Safety check: keep what we have when the reply has lost most
                # of the known school days, unless it keeps happening.
                if old and looks_partial(set(old.days), set(days), today):
                    count = self._suspect.get(child_id, 0) + 1
                    self._suspect[child_id] = count
                    if count < PARTIAL_ACCEPT_AFTER:
                        _LOGGER.warning(
                            "SEQTA listed far fewer school days than before for "
                            "%s; keeping the last timetable (%s of %s)",
                            names[child_id],
                            count,
                            PARTIAL_ACCEPT_AFTER,
                        )
                        days = old.days
                else:
                    self._suspect.pop(child_id, None)

                # Assignments are a bonus: a problem there must never take the
                # timetable down with it.
                try:
                    assignments = parse_assignments(
                        await self.client.assignments(child_id)
                    )
                except SeqtaAuthError:
                    raise
                except (SeqtaError, KeyError, TypeError, ValueError) as err:
                    _LOGGER.debug("No assignment list for %s: %s", names[child_id], err)
                    assignments = old.assignments if old else []

                # The same goes for the list of school reports.
                try:
                    reports = parse_reports(await self.client.reports(child_id))
                except SeqtaAuthError:
                    raise
                except (SeqtaError, KeyError, TypeError, ValueError) as err:
                    _LOGGER.debug("No report list for %s: %s", names[child_id], err)
                    reports = old.reports if old else []

                result[child_id] = Child(
                    id=child_id,
                    name=names[child_id],
                    full_name=full_name,
                    days=days,
                    assignments=assignments,
                    reports=reports,
                )
        except SeqtaAuthError as err:
            # Starts Home Assistant's "re-enter your password" flow.
            raise ConfigEntryAuthFailed(str(err)) from err
        except (SeqtaError, KeyError, TypeError, ValueError) as err:
            raise UpdateFailed(f"{type(err).__name__}: {err}") from err
        self.last_success = dt_util.utcnow()
        return result
