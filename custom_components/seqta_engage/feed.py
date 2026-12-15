"""Calendar feed: a private web address per child for Apple, Outlook or Google.

Calendar apps subscribe to the address and re-read it every so often. They
cannot sign in to Home Assistant, so the address itself is the secret: it
holds a long random key, and anyone without it gets "not found".

The feed is off until turned on in Configure. Each config entry keeps one
random key (in its options); each child's link uses a key derived from it,
so one child's link does not reveal another's.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import timedelta

from aiohttp import web
from homeassistant.components.http import HomeAssistantView
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers.network import NoURLAvailableError, get_url
from homeassistant.util import dt as dt_util

from .calendar import child_events
from .const import CONF_FEED_TOKEN, DOMAIN
from .ics import build_calendar

URL = f"/api/{DOMAIN}/calendar/{{key}}.ics"

# The feed covers recent weeks and everything published ahead (SEQTA itself
# only returns the window set in "Read the timetable this far ahead").
BACK = timedelta(days=60)
AHEAD = timedelta(days=400)


def new_token() -> str:
    """A fresh random key for an entry's feed links."""
    return secrets.token_urlsafe(32)


def child_key(token: str, child_id: int) -> str:
    """The part of a child's link that identifies them, derived from the key."""
    return hmac.new(token.encode(), str(child_id).encode(), hashlib.sha256).hexdigest()[:40]


def base_url(hass: HomeAssistant) -> tuple[str, bool]:
    """Home Assistant's address for the links, and whether it works away from home.

    Apple, Outlook and Google fetch the feed from their own servers, so only
    an internet address (Home Assistant Cloud or your own external URL) works
    for them. The home-network address is a fallback for testing.
    """
    try:
        return get_url(hass, allow_internal=False, prefer_cloud=True), True
    except NoURLAvailableError:
        pass
    try:
        return get_url(hass), False
    except NoURLAvailableError:
        return "", False


def feed_links(hass: HomeAssistant, token: str, children: dict[int, str]) -> dict[str, str]:
    """Child name -> full feed address."""
    root, _ = base_url(hass)
    return {
        name: root + URL.format(key=child_key(token, cid))
        for cid, name in children.items()
    }


class CalendarFeedView(HomeAssistantView):
    """Serves each child's timetable as an .ics file."""

    url = URL
    name = f"api:{DOMAIN}:calendar"
    # Calendar servers cannot sign in: the key in the address is the check.
    requires_auth = False

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass

    async def get(self, request: web.Request, key: str) -> web.Response:
        """Find the child whose link this is, and return their calendar."""
        for entry in self.hass.config_entries.async_entries(DOMAIN):
            token = entry.options.get(CONF_FEED_TOKEN)
            if not token or entry.state is not ConfigEntryState.LOADED:
                continue
            coordinator = entry.runtime_data
            for child in (coordinator.data or {}).values():
                # Constant-time compare, so timing gives nothing away.
                if hmac.compare_digest(child_key(token, child.id), key):
                    now = dt_util.utcnow()
                    events = child_events(coordinator, child, now - BACK, now + AHEAD)
                    body = build_calendar(
                        f"{child.name} timetable",
                        events,
                        f"{entry.entry_id}-{child.id}.{DOMAIN}",
                    )
                    return web.Response(
                        text=body,
                        content_type="text/calendar",
                        charset="utf-8",
                        headers={"Cache-Control": "no-cache"},
                    )
        # Wrong or old key, feed turned off, or the entry is not loaded.
        return web.Response(status=404)
