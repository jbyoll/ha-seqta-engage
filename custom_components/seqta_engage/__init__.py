"""SEQTA Engage: school timetable, uniform and assignments for each child."""

from __future__ import annotations

from datetime import timedelta

import aiohttp
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.event import (
    async_track_time_change,
    async_track_time_interval,
)
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import dt as dt_util

from .calendar import child_events
from .cloudsync import CALENDAR, PASSWORD, USER, Events, ICloudSync, Target
from .const import CONF_ICLOUD, DOMAIN, FOLDER_CHECK_MINUTES, PAST_DAYS
from .coordinator import SeqtaCoordinator
from .model import Child
from .feed import CalendarFeedView

PLATFORMS = [Platform.BINARY_SENSOR, Platform.CALENDAR, Platform.SENSOR]

# Set up from the UI only (no YAML).
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

type SeqtaConfigEntry = ConfigEntry[SeqtaCoordinator]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the calendar feed address once, for every entry.

    It answers "not found" for any entry whose feed is off (see feed.py).
    """
    hass.http.register_view(CalendarFeedView(hass))
    return True


async def async_setup_entry(hass: HomeAssistant, entry: SeqtaConfigEntry) -> bool:
    """Sign in, read the timetables once, then create the entities."""
    # A session of our own, because SEQTA keeps the sign-in in a cookie and it
    # must not mix with other integrations (or a second parent login).
    session = async_create_clientsession(hass, cookie_jar=aiohttp.CookieJar())
    coordinator = SeqtaCoordinator(hass, entry, session)
    if coordinator.archiver:
        await coordinator.archiver.async_load()  # "already copied" ledger
        # Warn in Repairs if a chosen NAS folder is missing (not mounted), now
        # and every few minutes; the warning clears itself once it is back.
        await coordinator.archiver.async_check_folders()
        entry.async_on_unload(
            async_track_time_interval(
                hass,
                coordinator.archiver.async_check_folders,
                timedelta(minutes=FOLDER_CHECK_MINUTES),
                name="seqta_engage folder check",
            )
        )
    # Raises "not ready" (retried later) or starts the re-login flow.
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    # "Current class" and "next class" depend on the clock, not on new data.
    entry.async_on_unload(
        async_track_time_change(hass, coordinator.async_tick, second=0)
    )
    # Copy any report that is not in OneDrive yet, now and after each refresh.
    if coordinator.archiver:
        entry.async_on_unload(coordinator.async_add_listener(coordinator.archiver.kick))
        coordinator.archiver.kick()
    # Write each chosen child's timetable into their iCloud, now and after
    # each refresh (only changed events are sent).
    if targets := _icloud_targets(entry, coordinator):
        sync = ICloudSync(hass, entry, DOMAIN, targets)
        entry.async_on_unload(sync.clear_issues)
        entry.async_on_unload(coordinator.async_add_listener(sync.kick))
        sync.kick()
    # Options changes take effect via a reload.
    entry.async_on_unload(entry.add_update_listener(_async_reload))
    return True


def _icloud_targets(entry: SeqtaConfigEntry, coordinator: SeqtaCoordinator) -> list[Target]:
    """One iCloud target per child that has an Apple Account set in Configure."""
    targets = []
    for key, account in (entry.options.get(CONF_ICLOUD) or {}).items():

        def events(key: str = key) -> Events | None:
            child = _child(coordinator, key)
            if child is None:
                return None  # not listed by SEQTA (any more): leave iCloud alone
            now = dt_util.now()
            start = now - timedelta(days=PAST_DAYS)
            end = now + timedelta(days=coordinator.days_ahead + 1)
            return Events(
                child_events(coordinator, child, start, end),
                start,
                end,
                f"{entry.entry_id}-{key}.{DOMAIN}",
            )

        child = _child(coordinator, key)
        targets.append(
            Target(
                key=key,
                name=child.name if child else key,
                user=account[USER],
                password=account[PASSWORD],
                calendar=account[CALENDAR],
                events=events,
            )
        )
    return targets


def _child(coordinator: SeqtaCoordinator, key: str) -> Child | None:
    """The child saved in options as ``key``.

    Options keep the id as text; SEQTA may give it as text or as a number,
    so the two are compared as text.
    """
    for child_id, child in (coordinator.data or {}).items():
        if str(child_id) == key:
            return child
    return None


async def async_unload_entry(hass: HomeAssistant, entry: SeqtaConfigEntry) -> bool:
    """Remove the entities."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded and entry.runtime_data.archiver:
        # A warning about folders no longer in use would never clear.
        ir.async_delete_issue(
            hass, DOMAIN, entry.runtime_data.archiver.folder_issue_id
        )
    return unloaded


async def _async_reload(hass: HomeAssistant, entry: SeqtaConfigEntry) -> None:
    """Reload after an options change."""
    await hass.config_entries.async_reload(entry.entry_id)
