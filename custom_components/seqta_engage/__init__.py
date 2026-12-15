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

from .const import DOMAIN, FOLDER_CHECK_MINUTES
from .coordinator import SeqtaCoordinator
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
    # Options changes take effect via a reload.
    entry.async_on_unload(entry.add_update_listener(_async_reload))
    return True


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
