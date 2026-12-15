"""Keep calendars in people's iCloud in step with Home Assistant's events.

Runs in the background after each refresh. Each person (a child, a player)
is one target: their Apple Account, an app-specific password and the name of
the calendar to keep. A refused password raises a Repairs warning instead of
stopping the integration; it clears itself once a sync works again.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import aiohttp
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.util import dt as dt_util

from .icloud import ICloudAuthError, ICloudCalendar, ICloudError, render

_LOGGER = logging.getLogger(__name__)

# Apple's blue, as the calendar's colour when it is first made.
COLOUR = "#1BADF8FF"

# Option keys for one target, stored under the entry's "icloud" option.
USER, PASSWORD, CALENDAR = "user", "password", "calendar"


@dataclass(frozen=True)
class Events:
    """What one target's calendar should hold right now."""

    events: list[Any]
    start: datetime
    end: datetime
    uid_suffix: str
    alarm_minutes: int | None = None


@dataclass
class Target:
    """One person's iCloud calendar."""

    key: str  # unique within the entry, e.g. the child id
    name: str  # shown in the Repairs warning, e.g. "Alexander"
    user: str
    password: str
    calendar: str
    events: Callable[[], Events | None]


def new_session(hass: HomeAssistant) -> aiohttp.ClientSession:
    """A web session that keeps no cookies, so Apple Accounts never mix.

    Made during an entry's setup, Home Assistant closes it when the entry
    unloads; each setup therefore makes its own (a cached one would be
    closed by the first reload and then fail every sync).
    """
    return async_create_clientsession(hass, cookie_jar=aiohttp.DummyCookieJar())


async def async_check_login(hass: HomeAssistant, user: str, password: str) -> str | None:
    """Sign in once. Returns an error key for the form, or None when it works."""
    # Outside an entry's setup nothing would close this session, so close it
    # here once the check is done.
    session = new_session(hass)
    try:
        await ICloudCalendar(session, user, password).home()
    except ICloudAuthError:
        return "icloud_auth"
    except ICloudError:
        return "icloud_connect"
    finally:
        await session.close()
    return None


class ICloudSync:
    """Syncs every target of one config entry, one run at a time."""

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, domain: str, targets: list[Target]
    ) -> None:
        self._hass = hass
        self._entry = entry
        self._domain = domain
        self._targets = targets
        self._session = new_session(hass)
        self._lock = asyncio.Lock()
        # Fingerprints of the last events written per target: unchanged
        # events are not even compared with iCloud again.
        self._done: dict[str, tuple[str, ...]] = {}

    def issue_id(self, target: Target) -> str:
        return f"icloud_login_{self._entry.entry_id}_{target.key}"

    @callback
    def kick(self) -> None:
        """Start a sync in the background (after a refresh, or at start-up)."""
        self._entry.async_create_background_task(
            self._hass, self._run(), f"{self._domain} iCloud sync"
        )

    @callback
    def clear_issues(self) -> None:
        """Remove our Repairs warnings (the entry is being unloaded)."""
        for target in self._targets:
            ir.async_delete_issue(self._hass, self._domain, self.issue_id(target))

    async def _run(self) -> None:
        async with self._lock:
            for target in self._targets:
                try:
                    await self._sync(target)
                except Exception:
                    # A background task's error is otherwise never shown.
                    _LOGGER.exception("iCloud sync for %s stopped", target.name)

    async def _sync(self, target: Target) -> None:
        source = target.events()
        if source is None:
            _LOGGER.debug("iCloud sync for %s: nothing to send yet", target.name)
            return
        _LOGGER.debug("iCloud sync for %s: %s events", target.name, len(source.events))
        wanted = render(source.events, source.uid_suffix, source.alarm_minutes)
        tags = tuple(sorted(w.tag for w in wanted))
        if self._done.get(target.key) == tags:
            return  # nothing changed since the last good sync
        cloud = ICloudCalendar(self._session, target.user, target.password)
        try:
            counts = await cloud.sync(
                target.calendar, COLOUR, wanted, source.start, source.end
            )
        except ICloudAuthError:
            ir.async_create_issue(
                self._hass,
                self._domain,
                self.issue_id(target),
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key="icloud_login",
                translation_placeholders={
                    "name": target.name,
                    "calendar": target.calendar,
                },
            )
            return
        except ICloudError as err:
            # Tried again after the next refresh.
            _LOGGER.warning("iCloud sync for %s failed: %s", target.name, err)
            return
        ir.async_delete_issue(self._hass, self._domain, self.issue_id(target))
        self._done[target.key] = tags
        _LOGGER.info(
            "iCloud calendar %s for %s: %s (at %s)",
            target.calendar,
            target.name,
            counts,
            dt_util.now().isoformat(timespec="seconds"),
        )
