"""Write calendar events as an iCalendar (.ics) file for a calendar feed.

Apple Calendar, Outlook and Google Calendar can all subscribe to a web
address that returns one of these files, and re-read it every so often.

Plain Python with no Home Assistant imports, so the tests can load it on
their own. Events only need ``start``, ``end``, ``summary``, ``description``,
``location`` and ``uid`` attributes, which Home Assistant's CalendarEvent has;
an optional ``geo`` (latitude, longitude) adds a map pin.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from datetime import UTC, date, datetime
from typing import Any

# How often calendar apps are asked to re-read the feed. Apple follows this;
# Outlook and Google pick their own pace (hours) whatever it says.
REFRESH = "PT1H"


def _escape(text: str) -> str:
    """Escape a text value: backslash, semicolon, comma and line breaks."""
    return (
        text.replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\r\n", "\\n")
        .replace("\n", "\\n")
    )


def _fold(line: str) -> str:
    """Split a long line into 75-byte pieces, as iCalendar requires.

    Each extra piece starts with a space. A multi-byte character (an
    accent, an emoji) and an escape such as "\\," are never cut in half:
    the standard allows it, but not every calendar app copes.
    """
    # Split into units that must stay whole: "\x" escapes and single characters.
    units: list[str] = []
    i = 0
    while i < len(line):
        step = 2 if line[i] == "\\" and i + 1 < len(line) else 1
        units.append(line[i : i + step])
        i += step
    out: list[str] = []
    piece = ""
    size = 0
    for unit in units:
        width = len(unit.encode("utf-8"))
        if size + width > 75:
            out.append(piece)
            piece = " "  # continuation lines start with one space
            size = 1
        piece += unit
        size += width
    out.append(piece)
    return "\r\n".join(out)


def _when(name: str, value: date | datetime) -> str:
    """DTSTART/DTEND: a date for all-day events, else a UTC time."""
    if isinstance(value, datetime):
        # UTC ("Z") needs no time-zone block, and every calendar app shows it
        # in the viewer's own time zone.
        if value.tzinfo is None:
            raise ValueError("timed events need a time zone")
        return f"{name}:{value.astimezone(UTC):%Y%m%dT%H%M%SZ}"
    return f"{name};VALUE=DATE:{value:%Y%m%d}"


def _vevent(
    event: Any, uid: str, stamp: str, alarm_minutes: int | None
) -> list[str]:
    """The VEVENT lines for one event (unfolded)."""
    lines = [
        "BEGIN:VEVENT",
        f"UID:{_escape(uid)}",
        f"DTSTAMP:{stamp}",
        _when("DTSTART", event.start),
        _when("DTEND", event.end),
        f"SUMMARY:{_escape(event.summary)}",
    ]
    if event.location:
        lines.append(f"LOCATION:{_escape(event.location)}")
    # Optional (latitude, longitude): a pin on the map instead of a
    # guess from the address. GEO is the standard; Apple reads its own.
    if geo := getattr(event, "geo", None):
        lat, lon = geo
        title = (event.location or "").replace('"', "'")
        lines += [
            f"GEO:{lat};{lon}",
            "X-APPLE-STRUCTURED-LOCATION;VALUE=URI;X-APPLE-RADIUS=100;"
            f'X-TITLE="{title}":geo:{lat},{lon}',
        ]
    if event.description:
        lines.append(f"DESCRIPTION:{_escape(event.description)}")
    # A reminder before timed events. Apple drops alerts from subscribed
    # calendars unless "Remove Alerts" is turned off for the subscription.
    if alarm_minutes and isinstance(event.start, datetime):
        lines += [
            "BEGIN:VALARM",
            "ACTION:DISPLAY",
            f"DESCRIPTION:{_escape(event.summary)}",
            f"TRIGGER:-PT{alarm_minutes}M",
            "END:VALARM",
        ]
    lines.append("END:VEVENT")
    return lines


def _header(name: str | None) -> list[str]:
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Home Assistant custom integration//calendar feed//EN",
        "CALSCALE:GREGORIAN",
    ]
    if name is not None:
        lines += [
            "METHOD:PUBLISH",
            f"X-WR-CALNAME:{_escape(name)}",
            f"REFRESH-INTERVAL;VALUE=DURATION:{REFRESH}",
            f"X-PUBLISHED-TTL:{REFRESH}",
        ]
    return lines


def _join(lines: list[str]) -> str:
    """Fold every line; lines end in CRLF, the last one too."""
    return "".join(_fold(line) + "\r\n" for line in lines)


def build_calendar(
    name: str,
    events: Iterable[Any],
    uid_suffix: str,
    now: datetime | None = None,
    alarm_minutes: int | None = None,
) -> str:
    """The whole .ics file for ``events``, titled ``name``.

    ``uid_suffix`` makes each event's id unique across calendars (say
    "entry-child.seqta_engage"): Google mixes up events from two subscribed
    calendars that share an id. ``alarm_minutes`` adds a reminder that long
    before each timed event (not all-day ones).
    """
    stamp = f"{(now or datetime.now(UTC)).astimezone(UTC):%Y%m%dT%H%M%SZ}"
    lines = _header(name)
    for event in events:
        lines += _vevent(event, f"{event.uid}@{uid_suffix}", stamp, alarm_minutes)
    lines.append("END:VCALENDAR")
    return _join(lines)


def event_document(
    event: Any,
    uid_suffix: str,
    alarm_minutes: int | None = None,
    extra_tag: str | None = None,
    now: datetime | None = None,
) -> tuple[str, str]:
    """(uid, .ics text) for one event on its own, as CalDAV stores them.

    With ``extra_tag``, the event also carries ``extra_tag:<fingerprint>``:
    a hash of everything but the time stamp, so a changed event is spotted
    without reading it back in full.
    """
    uid = f"{event.uid}@{uid_suffix}"
    stamp = f"{(now or datetime.now(UTC)).astimezone(UTC):%Y%m%dT%H%M%SZ}"
    vevent = _vevent(event, uid, stamp, alarm_minutes)
    if extra_tag:
        digest = hashlib.sha1(
            "\n".join(x for x in vevent if not x.startswith("DTSTAMP:")).encode()
        ).hexdigest()[:16]
        vevent.insert(-1, f"{extra_tag}:{digest}")
    return uid, _join([*_header(None), *vevent, "END:VCALENDAR"])
