"""Shared base entity: one Home Assistant device per child."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import datetime

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .coordinator import SeqtaCoordinator
from .model import Child


def local_now() -> datetime:
    """Now as school wall-clock time (Home Assistant's time zone, no tzinfo).

    SEQTA's times are plain "08:55" in the school's own time, so the model
    compares against a plain local time too.
    """
    return dt_util.now().replace(tzinfo=None)


class SeqtaEntity(CoordinatorEntity[SeqtaCoordinator]):
    """Base class wiring an entity to the coordinator and its child's device."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: SeqtaCoordinator, child_id: int, key: str) -> None:
        super().__init__(coordinator)
        self._child_id = child_id
        entry = coordinator.entry
        self._attr_unique_id = f"{entry.entry_id}_{child_id}_{key}"
        self._attr_translation_key = key
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"{entry.entry_id}_{child_id}")},
            name=coordinator.data[child_id].name,
            manufacturer="SEQTA",
            model="Engage student",
            entry_type=DeviceEntryType.SERVICE,
            configuration_url=coordinator.base_url,
        )

    @property
    def child(self) -> Child | None:
        """This entity's child, or None once SEQTA stops listing them."""
        return (self.coordinator.data or {}).get(self._child_id)

    @property
    def available(self) -> bool:
        # A published timetable stays valid while SEQTA is briefly down, so
        # keep showing it. The "last update" sensor shows how old it is.
        return self.child is not None


@callback
def add_for_each_child(
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
    make: Callable[[SeqtaCoordinator, int], Iterable[Entity]],
) -> None:
    """Create ``make(coordinator, child_id)`` entities for every child.

    Also runs after each refresh, so a child who appears in SEQTA later (for
    example a sibling starting school) gets entities without a restart.
    """
    coordinator: SeqtaCoordinator = entry.runtime_data
    known: set[int] = set()

    @callback
    def _add_new() -> None:
        new = [cid for cid in (coordinator.data or {}) if cid not in known]
        if new:
            known.update(new)
            async_add_entities(e for cid in new for e in make(coordinator, cid))

    _add_new()
    entry.async_on_unload(coordinator.async_add_listener(_add_new))
