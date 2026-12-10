"""Turns raw SEQTA timetable rows into school days, lessons and assignments.

Nothing in this file imports Home Assistant, so the logic can be unit-tested
with plain Python (see tests/test_model.py).
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time

# Class names that mean "roll call", not a subject. They are left out of the
# day's subject list.
HOMEGROUP_NAMES = (
    "homegroup",
    "home group",
    "homeroom",
    "home room",
    "form group",
    "tutor group",
)

# A reply that keeps fewer than this share of the school days we already know
# looks like a partial reply, not a timetable change (see looks_partial).
PARTIAL_MIN_SHARE = 0.6
# ...but only when we knew at least this many days, so the last few days of a
# term cannot trip the check.
PARTIAL_MIN_DAYS = 5

# Names of the places a report PDF can be copied to (keys in the ledger).
FOLDER = "folder"
ONEDRIVE = "onedrive"

# One line of the "period times" option: "Period 1 (J) = 08:55-09:45".
_PERIOD_LINE = re.compile(r"(.+?)\s*=\s*(\d{1,2}:\d{2})\s*-\s*(\d{1,2}:\d{2})")
_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
# Anything that is not a letter, digit, space or one of ( ) - _ . in a file name.
_UNSAFE_NAME = re.compile(r"[^\w ()\-.]")


@dataclass(frozen=True)
class Lesson:
    """One class on one day. Back-to-back periods of a class are one Lesson."""

    day: date
    start: time
    end: time
    subject: str
    room: str
    teacher: str
    period: str  # SEQTA's own period name, e.g. "Period 1 (J)"
    homegroup: bool = False

    @property
    def starts(self) -> datetime:
        """Start as a local date and time (no time zone)."""
        return datetime.combine(self.day, self.start)

    @property
    def ends(self) -> datetime:
        """End as a local date and time (no time zone)."""
        return datetime.combine(self.day, self.end)


@dataclass(frozen=True)
class SchoolDay:
    """Everything known about one school day."""

    day: date
    cycle: str  # timetable cycle label, e.g. "Day A"; "" when SEQTA has none
    lessons: tuple[Lesson, ...]
    sport: bool  # True when any class matches the sport keywords

    @property
    def subjects(self) -> list[str]:
        """Subjects in the order of the day, without repeats or homegroup."""
        names = (x.subject for x in self.lessons if not x.homegroup)
        # dict.fromkeys removes repeats but keeps the order.
        return list(dict.fromkeys(names))


@dataclass(frozen=True)
class Assignment:
    """One upcoming assessment or assignment."""

    uid: str
    title: str
    subject: str
    due: date


@dataclass(frozen=True)
class Report:
    """One published school report (a PDF kept by SEQTA)."""

    uuid: str  # what SEQTA wants when the file is downloaded
    title: str  # e.g. "2026 Semester 2"
    year_level: str  # e.g. "Y06"; "" when SEQTA gives none
    published: datetime | None  # when the school published it

    @property
    def filename(self) -> str:
        """A tidy file name: '2026 Semester 2 - Y06 (2026-12-10).pdf'.

        SEQTA's own file name is not used: it is full of punctuation and can
        hold the student's name. The date keeps reissued reports apart.
        """
        name = self.title
        if self.year_level:
            name += f" - {self.year_level}"
        if self.published:
            name += f" ({self.published:%Y-%m-%d})"
        # Only characters that are safe in a file name on any system.
        return _UNSAFE_NAME.sub("_", name).strip(" ._") + ".pdf"


@dataclass(frozen=True)
class Feedback:
    """One marked assessment whose teacher feedback has been released."""

    uid: int  # SEQTA's id for the assessment
    metaclass: int  # needed to ask SEQTA for the full item
    title: str
    subject: str
    due: date | None

    @property
    def folders(self) -> tuple[str, ...]:
        """Folders by due date: ('2026', 'Week 42'), or ('Undated',).

        ISO weeks are used, so the year is the ISO year: a due date of
        1 January can fall in week 53 of the year before.
        """
        if self.due is None:
            return ("Undated",)
        year, week, _ = self.due.isocalendar()
        return (str(year), f"Week {week:02d}")


@dataclass
class Child:
    """One student and their published timetable."""

    id: int
    name: str  # name shown in Home Assistant (first name when unique)
    full_name: str = ""  # as SEQTA lists the student, for matching subjects
    days: dict[date, SchoolDay] = field(default_factory=dict)
    assignments: list[Assignment] = field(default_factory=list)
    reports: list[Report] = field(default_factory=list)  # newest first


# ---- Options text -> usable values ------------------------------------------
def _clock(text: str) -> time:
    """'8:55' -> time(8, 55). Raises ValueError for an impossible time."""
    hour, minute = text.split(":")
    return time(int(hour), int(minute))


def _norm(text: str) -> str:
    """Lower case with single spaces, so period names compare loosely."""
    return " ".join(text.lower().split())


def parse_period_times(text: str | None) -> dict[str, tuple[time, time]]:
    """Read the "period times" option: one "Period name = HH:MM-HH:MM" a line.

    Some schools publish wrong times in SEQTA for some periods. These lines
    replace the times of the periods they name. Raises ValueError (with the
    bad line as its message) when a line cannot be read.
    """
    times: dict[str, tuple[time, time]] = {}
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        match = _PERIOD_LINE.fullmatch(line)
        if not match:
            raise ValueError(line)
        try:
            start, end = _clock(match[2]), _clock(match[3])
        except ValueError:
            raise ValueError(line) from None
        if end <= start:
            raise ValueError(line)
        times[_norm(match[1])] = (start, end)
    return times


def sport_pattern(keywords: str | None) -> re.Pattern[str] | None:
    """Build the "is this a sport class" test from a comma-separated list.

    Whole words only, so "PE" does not match "Performing Arts" or "Opera".
    Returns None when the list is empty (no day is ever a sport day).
    """
    words = [w.strip() for w in (keywords or "").split(",") if w.strip()]
    if not words:
        return None
    # Longest first, so "Physical Education" wins over a shorter keyword.
    words.sort(key=len, reverse=True)
    joined = "|".join(re.escape(w) for w in words)
    return re.compile(rf"(?<!\w)(?:{joined})(?!\w)", re.IGNORECASE)


# ---- Timetable rows -> school days ------------------------------------------
def _subject(row: dict) -> str:
    """'CHAPEL-' -> 'Chapel'. Two-letter names such as 'PE' stay in capitals."""
    text = (row.get("description") or "Class").strip(" -") or "Class"
    if text.isupper() and len(text) > 2:
        text = text.title()
    return text


def _times(row: dict, period_times: dict[str, tuple[time, time]]) -> tuple[time, time]:
    """Start and end of one row, using the user's override when there is one."""
    override = period_times.get(_norm(row.get("period") or ""))
    if override:
        return override
    # SEQTA sends "08:40" or "08:40:00".
    return _clock(row["from"][:5]), _clock(row["until"][:5])


def _is_homegroup(row: dict) -> bool:
    """True for roll-call classes, by class name or period name."""
    names = (_norm(row.get("description") or ""), _norm(row.get("period") or ""))
    return any(n.startswith(HOMEGROUP_NAMES) for n in names)


def build_days(
    items: list[dict],
    cycles: dict | None = None,
    period_times: dict[str, tuple[time, time]] | None = None,
    sport: re.Pattern[str] | None = None,
) -> dict[date, SchoolDay]:
    """Group SEQTA's timetable rows into school days.

    ``items`` and ``cycles`` are the "items" and "cycles" parts of SEQTA's
    load/timetable reply. A row with a missing date or time raises KeyError or
    ValueError: a malformed reply must not look like "no school".
    """
    cycles = cycles or {}
    period_times = period_times or {}

    # Only "class" rows are lessons; SEQTA also lists other kinds of entries.
    rows_by_day: dict[str, list[dict]] = {}
    for item in items:
        if item.get("type") == "class":
            rows_by_day.setdefault(item["date"][:10], []).append(item)

    days: dict[date, SchoolDay] = {}
    for iso, rows in rows_by_day.items():
        day = date.fromisoformat(iso)
        lessons: list[Lesson] = []
        for row in sorted(rows, key=lambda r: _times(r, period_times)):
            start, end = _times(row, period_times)
            lesson = Lesson(
                day=day,
                start=start,
                end=end,
                subject=_subject(row),
                room=(row.get("room") or "").strip(),
                teacher=(row.get("staff") or "").strip(),
                period=(row.get("period") or "").strip(),
                homegroup=_is_homegroup(row),
            )
            last = lessons[-1] if lessons else None
            # A double period (same class, room and teacher, no gap) is shown
            # as one long lesson.
            if (
                last
                and last.end == lesson.start
                and (last.subject, last.room, last.teacher)
                == (lesson.subject, lesson.room, lesson.teacher)
            ):
                lessons[-1] = replace(last, end=lesson.end)
            else:
                lessons.append(lesson)

        cycle = cycles.get(iso) or []
        if isinstance(cycle, str):
            cycle = [cycle]
        days[day] = SchoolDay(
            day=day,
            cycle=" / ".join(str(c) for c in cycle),
            lessons=tuple(lessons),
            # Tested on SEQTA's own text, before any tidying of the name.
            sport=bool(sport)
            and any(sport.search(r.get("description") or "") for r in rows),
        )
    return days


def parse_assignments(rows: list[dict]) -> list[Assignment]:
    """Read SEQTA's upcoming assessment list, soonest first.

    Field names (id, title, due, subject, code) follow the open-source parent
    client geoffwatts/schoolkid-engage. Rows without a due date are skipped.
    """
    found: list[Assignment] = []
    for row in rows:
        due = str(row.get("due") or "")[:10]
        if not _ISO_DATE.fullmatch(due):
            continue
        title = (row.get("title") or "Assignment").strip()
        found.append(
            Assignment(
                uid=str(row.get("id") or f"{due}-{title}"),
                title=title,
                subject=(row.get("subject") or row.get("code") or "").strip(),
                due=date.fromisoformat(due),
            )
        )
    return sorted(found, key=lambda a: (a.due, a.title))


def parse_reports(rows: list[dict]) -> list[Report]:
    """Read SEQTA's report list, newest first.

    Each row has uuid, types ("Semester 2"), terms ("2026S2Jun"), year ("Y06")
    and created_date ("2026-12-10 16:44:15.811616+11"), as seen on a real
    school's site. Rows without a uuid cannot be downloaded and are skipped.
    """
    found: list[Report] = []
    for row in rows:
        uuid = str(row.get("uuid") or "").strip()
        if not uuid:
            continue
        try:
            published = datetime.fromisoformat(str(row.get("created_date") or ""))
        except ValueError:
            published = None
        # The calendar year comes from the term code, else the publish date.
        terms = str(row.get("terms") or "")
        year = terms[:4] if terms[:4].isdigit() else (
            str(published.year) if published else ""
        )
        kind = str(row.get("types") or "").strip() or "Report"
        found.append(
            Report(
                uuid=uuid,
                title=f"{year} {kind}".strip(),
                year_level=str(row.get("year") or "").strip(),
                published=published,
            )
        )
    # Undated reports sort last.
    return sorted(
        found,
        key=lambda r: r.published.timestamp() if r.published else 0,
        reverse=True,
    )


# ---- Assessment feedback -----------------------------------------------------
def subject_pairs(groups: list[dict], full_name: str, position: int) -> list[list[tuple[int, int]]]:
    """Return the child's (programme, metaclass) pairs, one list per term,
    newest term first.

    SEQTA answers with a group for every student on the login. The right one
    is found by name; failing that, by position when the counts allow it.
    """
    wanted = " ".join(full_name.lower().split())
    group = next(
        (g for g in groups if " ".join(str(g.get("name") or "").lower().split()) == wanted),
        None,
    )
    # No name match: fall back to the same position in the list. A wrong
    # guess is harmless, because SEQTA returns nothing for another student's
    # subjects.
    if group is None and 0 <= position < len(groups):
        group = groups[position]
    if group is None:
        return []
    terms: list[list[tuple[int, int]]] = []
    for term in group.get("terms") or []:
        pairs = [
            (s["programme"], s["metaclass"])
            for s in term.get("subjects") or []
            if "programme" in s and "metaclass" in s
        ]
        terms.append(pairs)
    return terms


def parse_feedback(payload: dict) -> list[Feedback]:
    """Read the released-feedback items out of one subject's past list."""
    found: list[Feedback] = []
    for row in payload.get("feedback") or []:
        if "id" not in row or "metaclassID" not in row:
            continue
        due = str(row.get("due") or "")[:10]
        found.append(
            Feedback(
                uid=row["id"],
                metaclass=row["metaclassID"],
                title=(row.get("title") or "Assessment").strip(),
                subject=(row.get("subject") or row.get("code") or "").strip(),
                due=date.fromisoformat(due) if _ISO_DATE.fullmatch(due) else None,
            )
        )
    return found


def feedback_filenames(items: list[Feedback]) -> dict[int, str]:
    """Pick a file name for each item: 'English - Persuasive writing.html'.

    Two items that would share a folder and a name get ' (2)', ' (3)' and so
    on, in id order, so the names stay the same from one run to the next.
    """
    names: dict[int, str] = {}
    used: dict[tuple, int] = {}
    for item in sorted(items, key=lambda i: i.uid):
        base = f"{item.subject} - {item.title}" if item.subject else item.title
        base = _UNSAFE_NAME.sub("_", base).strip(" ._")[:120] or "Assessment"
        key = (item.folders, base.lower())
        used[key] = used.get(key, 0) + 1
        suffix = f" ({used[key]})" if used[key] > 1 else ""
        names[item.uid] = f"{base}{suffix}.html"
    return names


# Plain, print-friendly look for the saved feedback pages.
_PAGE_STYLE = (
    "<style>body{font-family:sans-serif;max-width:42em;margin:2em auto;padding:0 1em;"
    "line-height:1.5}h1{margin-bottom:0}.meta{color:#555;margin-top:.3em}"
    "h2{margin-top:1.5em;font-size:1.1em}p{white-space:pre-wrap}</style>"
)


def _plain(text: object) -> str:
    """Teacher comments can arrive as HTML: reduce them to plain text."""
    text = str(text or "")
    text = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</li>", "\n", text)
    text = re.sub(r"<[^>]+>", "", text)
    lines = [" ".join(line.split()) for line in html.unescape(text).splitlines()]
    return "\n".join(line for line in lines if line)


def feedback_html(child_name: str, item: Feedback, detail: dict) -> str:
    """One self-contained web page for a marked assessment.

    Everything from SEQTA is escaped, so nothing in a comment can run as
    script when the file is opened.
    """
    comment = _plain((detail.get("engagement") or {}).get("feedbackComment"))
    description = _plain(detail.get("description"))
    due = f"{item.due:%A %d %B %Y}" if item.due else "No due date"
    esc = html.escape
    parts = [
        "<!DOCTYPE html>",
        '<html lang="en"><head><meta charset="utf-8">',
        f"<title>{esc(item.title)}</title>",
        _PAGE_STYLE,
        "</head><body>",
        f"<h1>{esc(item.title)}</h1>",
        f'<p class="meta">{esc(child_name)} · {esc(item.subject or "No subject")} · Due {esc(due)}</p>',
    ]
    if description:
        parts += ["<h2>Task</h2>", f"<p>{esc(description)}</p>"]
    parts += [
        "<h2>Teacher feedback</h2>",
        f"<p>{esc(comment) if comment else 'No written comment.'}</p>",
        "</body></html>",
    ]
    return "\n".join(parts) + "\n"


def upgrade_ledger(raw: object) -> dict[str, dict[str, dict[str, str]]]:
    """Return the report ledger as {uuid: {destination: {"path", "at"}}}.

    Version 0.2 only copied to OneDrive and stored {uuid: {"path", "at"}}.
    Those entries are moved under "onedrive", so nothing is uploaded twice.
    Anything unreadable is dropped (that report is simply copied again).
    """
    ledger: dict[str, dict[str, dict[str, str]]] = {}
    if not isinstance(raw, dict):
        return ledger
    for uuid, entry in raw.items():
        if not isinstance(entry, dict):
            continue
        if "path" in entry:  # the 0.2 shape
            ledger[uuid] = {ONEDRIVE: {"path": entry["path"], "at": entry.get("at", "")}}
        else:
            ledger[uuid] = {
                place: where
                for place, where in entry.items()
                if isinstance(where, dict) and "path" in where
            }
    return ledger


def display_names(listed: list[tuple[int, str]]) -> dict[int, str]:
    """Pick the name shown for each child: first name, or the full name when
    two children share a first name."""
    firsts = [(full.split() or [full])[0] for _, full in listed]
    return {
        child_id: first if firsts.count(first) == 1 else full
        for (child_id, full), first in zip(listed, firsts)
    }


# ---- Questions the entities ask ---------------------------------------------
def lesson_at(days: dict[date, SchoolDay], now: datetime) -> Lesson | None:
    """The lesson running at ``now`` (local time, no time zone), if any."""
    today = days.get(now.date())
    for lesson in today.lessons if today else ():
        if lesson.starts <= now < lesson.ends:
            return lesson
    return None


def next_lesson(days: dict[date, SchoolDay], now: datetime) -> Lesson | None:
    """The first lesson that starts after ``now``, today or on a later day."""
    for day in sorted(d for d in days if d >= now.date()):
        for lesson in days[day].lessons:
            if lesson.starts > now:
                return lesson
    return None


def next_school_day(days: dict[date, SchoolDay], today: date) -> SchoolDay | None:
    """The first school day after today."""
    later = [d for d in days if d > today]
    return days[min(later)] if later else None


def looks_partial(old: set[date], new: set[date], today: date) -> bool:
    """True when a new reply has lost most of the school days we already knew.

    A rewritten timetable still covers roughly the same days. Far fewer days
    (or none) usually means SEQTA sent an incomplete reply. Past days are
    ignored, because they drop out of the reply naturally.
    """
    old = {d for d in old if d >= today}
    new = {d for d in new if d >= today}
    if not old:
        return False
    if not new:
        return True
    return len(old) >= PARTIAL_MIN_DAYS and len(old & new) < PARTIAL_MIN_SHARE * len(old)
