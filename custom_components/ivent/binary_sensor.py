"""Binary sensor platform for the i-Vent Smart Ventilation integration."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from pyivent import Device, DeviceStatus

from .coordinator import IVentConfigEntry, IVentCoordinator
from .entity import IVentEntity, async_setup_dynamic_entities


@dataclass(frozen=True, kw_only=True)
class IVentBinarySensorEntityDescription(BinarySensorEntityDescription):
    """Describes an i-Vent unit diagnostic binary sensor entity."""

    value_fn: Callable[[Device], bool]


UNIT_BINARY_SENSOR_DESCRIPTIONS: tuple[IVentBinarySensorEntityDescription, ...] = (
    IVentBinarySensorEntityDescription(
        key="alive",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda device: device.alive,
    ),
    IVentBinarySensorEntityDescription(
        key="filter",
        translation_key="filter",
        device_class=BinarySensorDeviceClass.PROBLEM,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda device: bool(device.status & DeviceStatus.FILTER_DIRTY),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: IVentConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up i-Vent diagnostic binary sensor entities from a config entry."""
    async_setup_dynamic_entities(
        entry,
        async_add_entities,
        lambda coordinator: (
            IVentUnitBinarySensor(coordinator, device, description)
            for device in coordinator.data.devices.values()
            for description in UNIT_BINARY_SENSOR_DESCRIPTIONS
        ),
    )


class IVentUnitBinarySensor(IVentEntity, BinarySensorEntity):
    """Diagnostic binary sensor entity for an individual i-Vent ventilation unit."""

    entity_description: IVentBinarySensorEntityDescription

    def __init__(
        self,
        coordinator: IVentCoordinator,
        device: Device,
        description: IVentBinarySensorEntityDescription,
    ) -> None:
        """Initialize the unit binary sensor entity."""
        super().__init__(coordinator)
        self.entity_description = description
        mac = format_mac(device.mac)
        self._device_mac = mac
        self._attr_unique_id = f"{mac}_{description.key}"
        self._attr_device_info = self._build_unit_device_info(device)

    @property
    def _device(self) -> Device | None:
        """Return the current Device snapshot, if present."""
        return self.coordinator.data.devices.get(self._device_mac)

    @property
    def available(self) -> bool:
        """Return True if the coordinator is healthy and the unit exists."""
        return super().available and self._device is not None

    @property
    def is_on(self) -> bool | None:
        """Return the current binary sensor state."""
        if (device := self._device) is None:
            return None
        return self.entity_description.value_fn(device)
