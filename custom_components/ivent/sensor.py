"""Sensor platform for the i-Vent Smart Ventilation integration."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime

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
from homeassistant.util import dt as dt_util

from pyivent import Device, DeviceStatus, Group, SpecialMode

from .coordinator import IVentConfigEntry, IVentCoordinator
from .entity import IVentEntity, async_setup_dynamic_entities

STATUS_OPTIONS = ["ok", "clean_filter", "unknown"]


def _device_status_label(device: Device) -> str:
    """Map DeviceStatus flags to the enum sensor state."""
    if device.status & DeviceStatus.FILTER_DIRTY:
        return "clean_filter"
    if not device.status:
        return "ok"
    return "unknown"


@dataclass(frozen=True, kw_only=True)
class IVentUnitSensorEntityDescription(SensorEntityDescription):
    """Describes an i-Vent unit diagnostic sensor entity."""

    value_fn: Callable[[Device], int | str | None]


@dataclass(frozen=True, kw_only=True)
class IVentGroupSensorEntityDescription(SensorEntityDescription):
    """Describes an i-Vent group sensor entity."""

    value_fn: Callable[[Group], datetime | None]


def _special_mode_end(group: Group) -> datetime | None:
    """Return the special-mode end time, or None when no timer is active."""
    remote = group.remote
    if int(remote.special_mode) == int(SpecialMode.OFF):
        return None
    ends_at = remote.special_mode_ends_at
    if not ends_at:
        return None
    return dt_util.utc_from_timestamp(ends_at)


GROUP_SENSOR_DESCRIPTIONS: tuple[IVentGroupSensorEntityDescription, ...] = (
    IVentGroupSensorEntityDescription(
        key="special_mode_end",
        translation_key="special_mode_end",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=_special_mode_end,
    ),
)

UNIT_SENSOR_DESCRIPTIONS: tuple[IVentUnitSensorEntityDescription, ...] = (
    IVentUnitSensorEntityDescription(
        key="rssi",
        device_class=SensorDeviceClass.SIGNAL_STRENGTH,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda device: device.rssi,
    ),
    IVentUnitSensorEntityDescription(
        key="firmware_version",
        translation_key="firmware_version",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda device: str(device.firmware_version),
    ),
    IVentUnitSensorEntityDescription(
        key="status",
        translation_key="status",
        device_class=SensorDeviceClass.ENUM,
        options=list(STATUS_OPTIONS),
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_device_status_label,
    ),
)


def _iter_sensor_entities(coordinator: IVentCoordinator) -> Iterable[SensorEntity]:
    """Yield group and unit sensors for the current coordinator snapshot."""
    for group in coordinator.data.groups.values():
        for group_description in GROUP_SENSOR_DESCRIPTIONS:
            yield IVentGroupSensor(coordinator, group, group_description)
    for device in coordinator.data.devices.values():
        for unit_description in UNIT_SENSOR_DESCRIPTIONS:
            yield IVentUnitSensor(coordinator, device, unit_description)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: IVentConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up i-Vent sensor entities from a config entry."""
    async_setup_dynamic_entities(entry, async_add_entities, _iter_sensor_entities)


class IVentGroupSensor(IVentEntity, SensorEntity):
    """Sensor entity for an i-Vent ventilation group (remote)."""

    entity_description: IVentGroupSensorEntityDescription

    def __init__(
        self,
        coordinator: IVentCoordinator,
        group: Group,
        description: IVentGroupSensorEntityDescription,
    ) -> None:
        """Initialize the group sensor entity."""
        super().__init__(coordinator)
        self.entity_description = description
        self._group_id = group.id
        self._attr_unique_id = (
            f"{coordinator.client.location_id}_group_{group.id}_{description.key}"
        )
        self._attr_device_info = self._build_group_device_info(group)

    @property
    def _group(self) -> Group | None:
        """Return the current Group snapshot, if present."""
        return self.coordinator.data.groups.get(self._group_id)

    @property
    def available(self) -> bool:
        """Return True if the group exists and a poll or a push refreshed it."""
        return self._group is not None and (
            self.coordinator.last_update_success
            or self.coordinator.group_was_restored_by_push(self._group_id)
        )

    @property
    def native_value(self) -> datetime | None:
        """Return the current sensor value."""
        if (group := self._group) is None:
            return None
        return self.entity_description.value_fn(group)


class IVentUnitSensor(IVentEntity, SensorEntity):
    """Diagnostic sensor entity for an individual i-Vent ventilation unit."""

    entity_description: IVentUnitSensorEntityDescription

    def __init__(
        self,
        coordinator: IVentCoordinator,
        device: Device,
        description: IVentUnitSensorEntityDescription,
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
