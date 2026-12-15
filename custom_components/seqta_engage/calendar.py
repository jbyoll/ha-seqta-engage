"""One calendar per child: every class, assignments due, and a day summary."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING

from homeassistant.components.calendar import CalendarEntity, CalendarEvent
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from .coordinator import SeqtaCoordinator
from .entity import SeqtaEntity, add_for_each_child, local_now
from .model import Assignment, Child, Lesson, SchoolDay, lesson_at, next_lesson

if TYPE_CHECKING:
    # Type only: feed.py imports this module while the package is loading.
    from . import SeqtaConfigEntry


async def async_setup_entry(
    hass: HomeAssistant, entry: SeqtaConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    add_for_each_child(
        entry, async_add_entities, lambda coord, cid: [SeqtaCalendar(coord, cid)]
    )


def _lesson_event(lesson: Lesson) -> CalendarEvent:
    """A timed event for one class."""
    # SEQTA's times are school wall-clock time: attach Home Assistant's zone.
    zone = dt_util.get_default_time_zone()
    notes = [lesson.teacher, lesson.period]
    return CalendarEvent(
        start=lesson.starts.replace(tzinfo=zone),
        end=lesson.ends.replace(tzinfo=zone),
        summary=lesson.subject,
        location=lesson.room or None,
        description="\n".join(n for n in notes if n) or None,
        uid=f"{lesson.day.isoformat()}-{lesson.start:%H%M}-{lesson.subject}",
    )


def _all_day(day: date, summary: str, description: str, uid: str) -> CalendarEvent:
    """An all-day event (the end date is the day after, as calendars expect)."""
    return CalendarEvent(
        start=day,
        end=day + timedelta(days=1),
        summary=summary,
        description=description,
        uid=uid,
    )


def _summary_event(coordinator: SeqtaCoordinator, day: SchoolDay) -> CalendarEvent:
    """All-day line: 'Sports uniform - Day A: Maths, English, PE'."""
    label = coordinator.uniform(day)
    if day.cycle:
        label += f" - {day.cycle}"
    return _all_day(
        day.day,
        f"{label}: {', '.join(day.subjects)}",
        # One line per class: "08:55 Maths (B12, Ms Smith)".
        "\n".join(
            f"{x.start:%H:%M} {x.subject} ({x.room}, {x.teacher})"
            for x in day.lessons
        ),
        f"{day.day.isoformat()}-summary",
    )


def _due_event(task: Assignment) -> CalendarEvent:
    """All-day line on the due date: 'Due: Science - Volcano report'."""
    what = f"{task.subject} - {task.title}" if task.subject else task.title
    return _all_day(task.due, f"Due: {what}", "Details are in SEQTA.", f"due-{task.uid}")


def child_events(
    coordinator: SeqtaCoordinator,
    child: Child,
    start_date: datetime,
    end_date: datetime,
) -> list[CalendarEvent]:
    """A child's classes, day summaries and due dates between two moments.

    Used by the calendar entity and by the calendar feed (feed.py), so both
    always show the same events.
    """
    # All-day entries are compared by local date.
    first = dt_util.as_local(start_date).date()
    last = dt_util.as_local(end_date).date()
    events: list[CalendarEvent] = []
    for day in sorted(child.days):
        if not first <= day <= last:
            continue
        school_day = child.days[day]
        if coordinator.daily_summary:
            events.append(_summary_event(coordinator, school_day))
        for lesson in school_day.lessons:
            event = _lesson_event(lesson)
            # Keep only classes that overlap the requested window.
            if event.end > start_date and event.start < end_date:
                events.append(event)
    events.extend(
        _due_event(task) for task in child.assignments if first <= task.due <= last
    )
    return events


class SeqtaCalendar(SeqtaEntity, CalendarEntity):
    """The child's timetable as a Home Assistant calendar."""

    def __init__(self, coordinator: SeqtaCoordinator, child_id: int) -> None:
        super().__init__(coordinator, child_id, "timetable")

    @property
    def event(self) -> CalendarEvent | None:
        """The class running now, else the next class.

        Only classes count here, so the calendar is "on" during a class and
        "off" between classes. All-day entries still show in the calendar.
        """
        child = self.child
        if child is None:
            return None
        now = local_now()
        lesson = lesson_at(child.days, now) or next_lesson(child.days, now)
        return _lesson_event(lesson) if lesson else None

    async def async_get_events(
        self, hass: HomeAssistant, start_date: datetime, end_date: datetime
    ) -> list[CalendarEvent]:
        """Everything between two moments, for the calendar page and cards."""
        child = self.child
        if child is None:
            return []
        return child_events(self.coordinator, child, start_date, end_date)
