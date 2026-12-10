"""Per-child sensors: uniform, cycle day, classes and assignments."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import SeqtaConfigEntry
from .coordinator import SeqtaCoordinator
from .entity import SeqtaEntity, add_for_each_child, local_now
from .model import Child, Lesson, lesson_at, next_lesson, next_school_day
from .reports import FEEDBACK, REPORT, feedback_key


def _lesson_attrs(lesson: Lesson | None) -> dict[str, Any]:
    """Details of one class, as attributes."""
    if lesson is None:
        return {}
    return {
        "date": lesson.day.isoformat(),
        "start": f"{lesson.start:%H:%M}",
        "end": f"{lesson.end:%H:%M}",
        "room": lesson.room,
        "teacher": lesson.teacher,
        "period": lesson.period,
    }


def _class_list(lessons: tuple[Lesson, ...]) -> list[dict[str, Any]]:
    """A day's classes as a list a template or card can loop over."""
    return [{"subject": x.subject, **_lesson_attrs(x)} for x in lessons]


@dataclass(frozen=True, kw_only=True)
class SeqtaSensorDescription(SensorEntityDescription):
    """Adds getters for the value and the extra attributes.

    Both get the coordinator (for the uniform wording), the child, and the
    current local time without a time zone.
    """

    value: Callable[[SeqtaCoordinator, Child, datetime], Any]
    attrs: Callable[[SeqtaCoordinator, Child, datetime], dict[str, Any]] = (
        lambda coord, child, now: {}
    )


def _uniform(coord: SeqtaCoordinator, child: Child, now: datetime) -> str | None:
    """Today's uniform; unknown when there is no school today."""
    today = child.days.get(now.date())
    return coord.uniform(today) if today else None


def _uniform_attrs(coord: SeqtaCoordinator, child: Child, now: datetime) -> dict[str, Any]:
    """Also give the next school day's uniform, for an evening reminder."""
    upcoming = next_school_day(child.days, now.date())
    if upcoming is None:
        return {}
    return {
        "next_school_day": upcoming.day.isoformat(),
        "next_school_day_uniform": coord.uniform(upcoming),
    }


def _next_day_attrs(coord: SeqtaCoordinator, child: Child, now: datetime) -> dict[str, Any]:
    upcoming = next_school_day(child.days, now.date())
    if upcoming is None:
        return {}
    return {
        "uniform": coord.uniform(upcoming),
        "cycle_day": upcoming.cycle,
        "subjects": upcoming.subjects,
        "classes": _class_list(upcoming.lessons),
    }


def _today_attrs(coord: SeqtaCoordinator, child: Child, now: datetime) -> dict[str, Any]:
    today = child.days.get(now.date())
    if today is None:
        return {"subjects": [], "classes": []}
    return {"subjects": today.subjects, "classes": _class_list(today.lessons)}


def _upcoming(child: Child, now: datetime) -> list:
    """Assignments due today or later."""
    return [a for a in child.assignments if a.due >= now.date()]


def _assignment_attrs(coord: SeqtaCoordinator, child: Child, now: datetime) -> dict[str, Any]:
    upcoming = _upcoming(child, now)
    return {
        "next_due": upcoming[0].due.isoformat() if upcoming else None,
        "assignments": [
            {"title": a.title, "subject": a.subject, "due": a.due.isoformat()}
            for a in upcoming
        ],
    }


def _report_attrs(coord: SeqtaCoordinator, child: Child, now: datetime) -> dict[str, Any]:
    """Details of the newest report, and where its copies are."""
    if not child.reports:
        return {}
    newest = child.reports[0]
    attrs: dict[str, Any] = {
        "published": newest.published.isoformat() if newest.published else None,
        "year_level": newest.year_level,
        "reports": [r.title for r in child.reports],
    }
    archiver = coord.archiver
    # One group of attributes per destination that is switched on.
    for place in archiver.destinations(REPORT) if archiver else ():
        # None until the copy of the newest report has finished.
        attrs[f"{place}_path"] = archiver.path(newest.uuid, place)
        attrs[f"copied_to_{place}"] = archiver.report_count(child, place)
        attrs[f"{place}_error"] = archiver.errors[(REPORT, place)]
    return attrs


def _latest_feedback(coord: SeqtaCoordinator, child: Child, now: datetime) -> str | None:
    """Title of the newest marked assessment; unknown when saving is off."""
    items = coord.archiver.feedback_items(child) if coord.archiver else []
    return items[0].title if items else None


def _feedback_attrs(coord: SeqtaCoordinator, child: Child, now: datetime) -> dict[str, Any]:
    """Details of the newest feedback, and where the copies are."""
    archiver = coord.archiver
    items = archiver.feedback_items(child) if archiver else []
    if not items:
        return {}
    newest = items[0]
    attrs: dict[str, Any] = {
        "subject": newest.subject,
        "due": newest.due.isoformat() if newest.due else None,
        "items": len(items),
    }
    for place in archiver.destinations(FEEDBACK):
        attrs[f"{place}_path"] = archiver.path(feedback_key(child, newest), place)
        attrs[f"copied_to_{place}"] = archiver.feedback_count(child, place)
        attrs[f"{place}_error"] = archiver.errors[(FEEDBACK, place)]
    return attrs


SENSORS: tuple[SeqtaSensorDescription, ...] = (
    SeqtaSensorDescription(
        key="uniform",
        value=_uniform,
        attrs=_uniform_attrs,
    ),
    SeqtaSensorDescription(
        key="cycle_day",
        # e.g. "Day A"; unknown on days without school.
        value=lambda coord, child, now: (
            day.cycle or None if (day := child.days.get(now.date())) else None
        ),
    ),
    SeqtaSensorDescription(
        key="current_class",
        value=lambda coord, child, now: (
            x.subject if (x := lesson_at(child.days, now)) else None
        ),
        attrs=lambda coord, child, now: _lesson_attrs(lesson_at(child.days, now)),
    ),
    SeqtaSensorDescription(
        key="next_class",
        value=lambda coord, child, now: (
            x.subject if (x := next_lesson(child.days, now)) else None
        ),
        attrs=lambda coord, child, now: _lesson_attrs(next_lesson(child.days, now)),
    ),
    SeqtaSensorDescription(
        key="classes_today",
        native_unit_of_measurement="classes",
        value=lambda coord, child, now: (
            len(day.lessons) if (day := child.days.get(now.date())) else 0
        ),
        attrs=_today_attrs,
    ),
    SeqtaSensorDescription(
        key="next_school_day",
        device_class=SensorDeviceClass.DATE,
        value=lambda coord, child, now: (
            day.day if (day := next_school_day(child.days, now.date())) else None
        ),
        attrs=_next_day_attrs,
    ),
    SeqtaSensorDescription(
        key="assignments_due",
        native_unit_of_measurement="assignments",
        value=lambda coord, child, now: len(_upcoming(child, now)),
        attrs=_assignment_attrs,
    ),
    SeqtaSensorDescription(
        key="latest_report",
        # e.g. "2026 Semester 2". Changes when the school publishes a report,
        # which makes it a handy automation trigger.
        value=lambda coord, child, now: (
            child.reports[0].title if child.reports else None
        ),
        attrs=_report_attrs,
    ),
    SeqtaSensorDescription(
        key="latest_feedback",
        # Title of the newest assessment with teacher feedback. Only filled
        # in when saving assignment feedback is switched on.
        value=_latest_feedback,
        attrs=_feedback_attrs,
    ),
    SeqtaSensorDescription(
        key="last_update",
        # When SEQTA last answered properly. The other entities keep showing
        # the last timetable while SEQTA is down, so this is how to tell.
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        value=lambda coord, child, now: coord.last_success,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: SeqtaConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    add_for_each_child(
        entry,
        async_add_entities,
        lambda coord, cid: [SeqtaSensor(coord, cid, d) for d in SENSORS],
    )


class SeqtaSensor(SeqtaEntity, SensorEntity):
    """One value about one child, read from the stored timetable."""

    entity_description: SeqtaSensorDescription

    def __init__(
        self,
        coordinator: SeqtaCoordinator,
        child_id: int,
        description: SeqtaSensorDescription,
    ) -> None:
        super().__init__(coordinator, child_id, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> Any:
        child = self.child
        if child is None:
            return None
        return self.entity_description.value(self.coordinator, child, local_now())

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        child = self.child
        if child is None:
            return {}
        return self.entity_description.attrs(self.coordinator, child, local_now())
