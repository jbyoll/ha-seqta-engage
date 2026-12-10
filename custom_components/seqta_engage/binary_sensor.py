"""Per-child "is it a school day" binary sensor."""

from __future__ import annotations

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import SeqtaConfigEntry
from .coordinator import SeqtaCoordinator
from .entity import SeqtaEntity, add_for_each_child, local_now


async def async_setup_entry(
    hass: HomeAssistant, entry: SeqtaConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    add_for_each_child(
        entry, async_add_entities, lambda coord, cid: [SchoolDaySensor(coord, cid)]
    )


class SchoolDaySensor(SeqtaEntity, BinarySensorEntity):
    """On when the child has classes today.

    Follows the published timetable, so it is off on weekends, holidays and
    pupil-free days without any calendar of its own.
    """

    def __init__(self, coordinator: SeqtaCoordinator, child_id: int) -> None:
        super().__init__(coordinator, child_id, "school_day")

    @property
    def is_on(self) -> bool | None:
        child = self.child
        if child is None:
            return None
        return local_now().date() in child.days
