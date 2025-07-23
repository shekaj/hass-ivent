"""Base entity classes for the i-Vent Smart Ventilation integration."""

from __future__ import annotations

from collections.abc import Callable, Iterable

from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import (
    CONNECTION_NETWORK_MAC,
    ChildDeviceInfo,
    DeviceInfo,
    format_mac,
)
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from pyivent import Device, Group

from .const import MANUFACTURER
from .coordinator import (
    IVentConfigEntry,
    IVentCoordinator,
    group_device_identifier,
    group_display_name,
    unit_device_identifier,
    unit_display_name,
)


def async_setup_dynamic_entities(
    entry: IVentConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
    entity_factory: Callable[[IVentCoordinator], Iterable[Entity]],
) -> None:
    """Add current entities and listen for later topology changes.

    Ids are tracked for this process only. Registry rows from the last run still
    need a live entity, or they stay unavailable after restart.
    """

    added: set[str] = set()

    @callback
    def _async_add_missing() -> None:
        # Child reparent removes+recreates the device and purges entity registry
        # rows; drop those unique_ids so they can be added again.
        registry = er.async_get(entry.runtime_data.hass)
        present = {
            ent.unique_id
            for ent in registry.entities.get_entries_for_config_entry_id(entry.entry_id)
            if ent.unique_id is not None
        }
        added.intersection_update(present)

        new_entities = []
        for entity in entity_factory(entry.runtime_data):
            unique_id = entity.unique_id
            if unique_id is None or unique_id in added:
                continue
            added.add(unique_id)
            new_entities.append(entity)
        if new_entities:
            async_add_entities(new_entities)

    _async_add_missing()
    entry.async_on_unload(entry.runtime_data.async_add_listener(_async_add_missing))


class IVentEntity(CoordinatorEntity[IVentCoordinator]):
    """Shared base entity for i-Vent coordinator-backed entities."""

    _attr_has_entity_name = True

    def _build_group_device_info(self, group: Group) -> DeviceInfo:
        """Build DeviceInfo for a ventilation group (remote)."""
        location_id = self.coordinator.client.location_id
        return DeviceInfo(
            identifiers={group_device_identifier(location_id, group.id)},
            manufacturer=MANUFACTURER,
            model="Ventilation Group",
            name=group_display_name(group),
        )

    def _build_unit_device_info(self, device: Device) -> DeviceInfo | ChildDeviceInfo:
        """Build ChildDeviceInfo for a unit nested under its group remote."""
        mac = format_mac(device.mac)
        unit_name = unit_display_name(device)
        parent_device_id = self.coordinator.unit_parent_device_ids.get(
            mac
        ) or self.coordinator.group_device_ids.get(device.group_id)
        if parent_device_id is not None:
            return ChildDeviceInfo(
                identifiers={unit_device_identifier(mac)},
                name=unit_name,
                parent_device_id=parent_device_id,
            )

        return DeviceInfo(
            identifiers={unit_device_identifier(mac)},
            connections={(CONNECTION_NETWORK_MAC, mac)},
            manufacturer=MANUFACTURER,
            model="Ventilation Unit",
            name=unit_name,
            sw_version=str(device.firmware_version),
        )
