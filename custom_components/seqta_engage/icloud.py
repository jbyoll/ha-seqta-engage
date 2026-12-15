"""Write events straight into a calendar in someone's iCloud (CalDAV).

For people without an iPad or Mac to subscribe on: Home Assistant signs in
to the person's Apple Account with an app-specific password and keeps one
named calendar ("Timetable", "Basketball") in step with its own events.
iCloud then sends it to their iPhone and Apple Watch, alerts included.

Only events this code made are ever changed or deleted: each carries an
X-HA-SYNC line with a fingerprint of its contents. Anything typed into the
calendar by hand is left alone.

No Home Assistant imports, so the tests can load it on their own. Network
calls use the aiohttp session they are given, and never block.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import xml.etree.ElementTree as ET
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urljoin

import aiohttp

_LOGGER = logging.getLogger(__name__)

try:
    from .ics import event_document
except ImportError:  # loaded on its own by the tests
    from ics import event_document

ICLOUD_URL = "https://caldav.icloud.com/"
# Marks events made here. Its value is a fingerprint of the event, so an
# unchanged event is never written again.
TAG = "X-HA-SYNC"

DAV, CALDAV = "{DAV:}", "{urn:ietf:params:xml:ns:caldav}"
_NS = (
    'xmlns:D="DAV:" xmlns:C="urn:ietf:params:xml:ns:caldav" '
    'xmlns:A="http://apple.com/ns/ical/"'
)
_XML = "application/xml; charset=utf-8"
_ICS = "text/calendar; charset=utf-8"
_TIMEOUT = aiohttp.ClientTimeout(total=60)


class ICloudError(Exception):
    """iCloud could not be reached or answered with an error."""


class ICloudAuthError(ICloudError):
    """iCloud refused the email and app-specific password."""


# ---- Plain helpers (tested on their own) -------------------------------------
def multistatus(raw: bytes) -> list[tuple[str, dict[str, ET.Element]]]:
    """(href, {property tag: element}) for each <response> in a WebDAV reply."""
    out = []
    for response in ET.fromstring(raw).iter(DAV + "response"):
        props: dict[str, ET.Element] = {}
        for stat in response.iter(DAV + "propstat"):
            found = stat.find(DAV + "prop")
            if found is not None and " 200 " in (stat.findtext(DAV + "status") or ""):
                for prop in found:
                    props[prop.tag] = prop
        out.append((response.findtext(DAV + "href") or "", props))
    return out


def ics_property(text: str, name: str) -> str | None:
    """Value of the first ``name`` line in an .ics text (folded lines joined)."""
    for line in text.replace("\r\n ", "").replace("\n ", "").splitlines():
        key, sep, value = line.partition(":")
        if sep and key.split(";")[0] == name:
            return value.strip()
    return None


def file_name(uid: str) -> str:
    """A safe file name for an event (UIDs can hold spaces and symbols)."""
    return hashlib.sha1(uid.encode()).hexdigest() + ".ics"


@dataclass(frozen=True)
class Wanted:
    """One event as it should be in iCloud."""

    uid: str
    tag: str
    body: str


def render(
    events: Iterable[Any], uid_suffix: str, alarm_minutes: int | None = None
) -> list[Wanted]:
    """Each event as a one-event .ics file, tagged with its fingerprint."""
    out = []
    for event in events:
        uid, body = event_document(
            event, uid_suffix, alarm_minutes=alarm_minutes, extra_tag=TAG
        )
        out.append(Wanted(uid, ics_property(body, TAG) or "", body))
    return out


def plan(
    wanted: list[Wanted], existing: dict[str, dict[str, str]]
) -> tuple[list[Wanted], list[str]]:
    """What to write and which old events (hrefs) to delete.

    ``existing`` is uid -> {"href", "tag"} for events this code made.
    Unchanged events (same fingerprint) are skipped.
    """
    uids = {w.uid for w in wanted}
    writes = [w for w in wanted if existing.get(w.uid, {}).get("tag") != w.tag]
    deletes = [old["href"] for uid, old in existing.items() if uid not in uids]
    return writes, deletes


# ---- The account --------------------------------------------------------------
class ICloudCalendar:
    """CalDAV calls for one Apple Account and one named calendar in it."""

    def __init__(
        self, session: aiohttp.ClientSession, user: str, password: str
    ) -> None:
        self._session = session
        self._auth = aiohttp.BasicAuth(user, password)

    async def _dav(
        self,
        method: str,
        url: str,
        body: str | None = None,
        depth: str | None = None,
        content_type: str = _XML,
    ) -> bytes:
        """Send one request; retry while iCloud says it is busy."""
        headers = {}
        if depth is not None:
            headers["Depth"] = depth
        if body is not None:
            headers["Content-Type"] = content_type
        for attempt in range(5):
            try:
                async with self._session.request(
                    method,
                    url,
                    data=body.encode() if body is not None else None,
                    headers=headers,
                    auth=self._auth,
                    timeout=_TIMEOUT,
                ) as resp:
                    if resp.status == 401:
                        raise ICloudAuthError("iCloud refused the login")
                    if resp.status in (429, 503) and attempt < 4:
                        wait = resp.headers.get("Retry-After", "5")
                        seconds = min(int(wait) if wait.isdigit() else 5, 60)
                        # Logged, so a slow sync is never a silent one.
                        _LOGGER.warning(
                            "iCloud is busy (%s to %s); trying again in %s s",
                            resp.status,
                            method,
                            seconds,
                        )
                        await asyncio.sleep(seconds)
                        continue
                    if resp.status >= 400:
                        raise ICloudError(f"iCloud answered {resp.status} to {method}")
                    return await resp.read()
            except (aiohttp.ClientError, TimeoutError) as err:
                raise ICloudError(f"Could not reach iCloud: {err}") from err
        raise ICloudError("iCloud stayed busy")

    async def _find(self, url: str, prop_xml: str, depth: str) -> list:
        body = (
            f'<?xml version="1.0" encoding="utf-8"?><D:propfind {_NS}>'
            f"<D:prop>{prop_xml}</D:prop></D:propfind>"
        )
        return multistatus(await self._dav("PROPFIND", url, body, depth))

    async def home(self) -> str:
        """The folder holding the account's calendars (also checks the login)."""
        found = await self._find(ICLOUD_URL, "<D:current-user-principal/>", "0")
        try:
            principal = urljoin(
                ICLOUD_URL,
                found[0][1][DAV + "current-user-principal"].findtext(DAV + "href"),
            )
            found = await self._find(principal, "<C:calendar-home-set/>", "0")
            # iCloud answers with the account's own server, e.g. p52-caldav.
            return urljoin(
                principal, found[0][1][CALDAV + "calendar-home-set"].findtext(DAV + "href")
            )
        except (IndexError, KeyError, TypeError) as err:
            raise ICloudError("Unexpected reply from iCloud") from err

    async def calendar(self, name: str, colour: str) -> str:
        """URL of the calendar called ``name``; made first if it is missing."""
        home = await self.home()
        for href, props in await self._find(
            home, "<D:displayname/><D:resourcetype/>", "1"
        ):
            kind = props.get(DAV + "resourcetype")
            title = props.get(DAV + "displayname")
            if (
                kind is not None
                and kind.find(CALDAV + "calendar") is not None
                and title is not None
                and (title.text or "") == name
            ):
                return urljoin(home, href)
        url = urljoin(home, f"home-assistant-{hashlib.sha1(name.encode()).hexdigest()[:12]}/")
        safe = name.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        await self._dav(
            "MKCALENDAR",
            url,
            f'<?xml version="1.0" encoding="utf-8"?><C:mkcalendar {_NS}>'
            f"<D:set><D:prop><D:displayname>{safe}</D:displayname>"
            f"<A:calendar-color>{colour}</A:calendar-color>"
            '<C:supported-calendar-component-set><C:comp name="VEVENT"/>'
            "</C:supported-calendar-component-set></D:prop></D:set>"
            "</C:mkcalendar>",
        )
        return url

    async def own_events(
        self, cal_url: str, start: datetime, end: datetime
    ) -> dict[str, dict[str, str]]:
        """uid -> {"href", "tag"} for events made here, in a time range."""
        body = (
            f'<?xml version="1.0" encoding="utf-8"?><C:calendar-query {_NS}>'
            "<D:prop><C:calendar-data/></D:prop><C:filter>"
            '<C:comp-filter name="VCALENDAR"><C:comp-filter name="VEVENT">'
            f'<C:time-range start="{start.astimezone(UTC):%Y%m%dT%H%M%SZ}" '
            f'end="{end.astimezone(UTC):%Y%m%dT%H%M%SZ}"/>'
            "</C:comp-filter></C:comp-filter></C:filter></C:calendar-query>"
        )
        found: dict[str, dict[str, str]] = {}
        for href, props in multistatus(await self._dav("REPORT", cal_url, body, "1")):
            data = props.get(CALDAV + "calendar-data")
            text = (data.text or "") if data is not None else ""
            tag = ics_property(text, TAG)
            uid = ics_property(text, "UID")
            if tag and uid:  # ours only
                found[uid] = {"href": urljoin(cal_url, href), "tag": tag}
        return found

    async def sync(
        self,
        name: str,
        colour: str,
        wanted: list[Wanted],
        start: datetime,
        end: datetime,
    ) -> dict[str, int]:
        """Make the calendar match ``wanted`` between ``start`` and ``end``."""
        cal_url = await self.calendar(name, colour)
        existing = await self.own_events(cal_url, start, end)
        writes, deletes = plan(wanted, existing)
        for item in writes:
            url = existing.get(item.uid, {}).get("href") or cal_url + file_name(item.uid)
            await self._dav("PUT", url, item.body, content_type=_ICS)
        for href in deletes:
            await self._dav("DELETE", href)
        changed = sum(1 for w in writes if w.uid in existing)
        return {
            "created": len(writes) - changed,
            "updated": changed,
            "deleted": len(deletes),
            "events": len(wanted),
        }
