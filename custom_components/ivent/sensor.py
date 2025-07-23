"""Sensor platform for the i-Vent Smart Ventilation integration."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import SIGNAL_STRENGTH_DECIBELS_MILLIWATT, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from pyivent import Device

from .coordinator import IVentConfigEntry, IVentCoordinator
from .entity import IVentEntity, async_setup_dynamic_entities

DEVICE_STATUS_MAP = {
    0: "ok",
    1024: "clean_filter",
}
STATUS_OPTIONS = [*DEVICE_STATUS_MAP.values(), "unknown"]


@dataclass(frozen=True, kw_only=True)
class IVentSensorEntityDescription(SensorEntityDescription):
    """Describes an i-Vent unit diagnostic sensor entity."""

    value_fn: Callable[[Device], int | str | None]


UNIT_SENSOR_DESCRIPTIONS: tuple[IVentSensorEntityDescription, ...] = (
    IVentSensorEntityDescription(
        key="rssi",
        device_class=SensorDeviceClass.SIGNAL_STRENGTH,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda device: device.rssi,
    ),
    IVentSensorEntityDescription(
        key="firmware_version",
        translation_key="firmware_version",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda device: str(device.firmware_version),
    ),
    IVentSensorEntityDescription(
        key="status",
        translation_key="status",
        device_class=SensorDeviceClass.ENUM,
        options=list(STATUS_OPTIONS),
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda device: DEVICE_STATUS_MAP.get(device.status, "unknown"),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: IVentConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up i-Vent diagnostic sensor entities from a config entry."""
    async_setup_dynamic_entities(
        entry,
        async_add_entities,
        lambda coordinator: (
            IVentUnitSensor(coordinator, device, description)
            for device in coordinator.data.devices.values()
            for description in UNIT_SENSOR_DESCRIPTIONS
        ),
    )


class IVentUnitSensor(IVentEntity, SensorEntity):
    """Diagnostic sensor entity for an individual i-Vent ventilation unit."""

    entity_description: IVentSensorEntityDescription

    def __init__(
        self,
        coordinator: IVentCoordinator,
        device: Device,
        description: IVentSensorEntityDescription,
    ) -> None:
        """Initialize the unit sensor entity."""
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
    def native_value(self) -> int | str | None:
        """Return the current sensor value."""
        if (device := self._device) is None:
            return None
        return self.entity_description.value_fn(device)
