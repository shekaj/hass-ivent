"""Button platform for the i-Vent Smart Ventilation integration."""

from __future__ import annotations

from homeassistant.components.button import ButtonDeviceClass, ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from pyivent import Device, DeviceStatus

from .coordinator import IVentConfigEntry, IVentCoordinator
from .entity import IVentEntity, async_setup_dynamic_entities


def _iter_unit_buttons(
    coordinator: IVentCoordinator,
) -> list[IVentIdentifyButton | IVentMarkFilterCleanedButton]:
    """Return identify and mark-filter-cleaned buttons for each unit."""
    entities: list[IVentIdentifyButton | IVentMarkFilterCleanedButton] = []
    for device in coordinator.data.devices.values():
        entities.append(IVentIdentifyButton(coordinator, device))
        entities.append(IVentMarkFilterCleanedButton(coordinator, device))
    return entities


async def async_setup_entry(
    hass: HomeAssistant,
    entry: IVentConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up i-Vent unit buttons from a config entry."""
    async_setup_dynamic_entities(
        entry,
        async_add_entities,
        _iter_unit_buttons,
    )


class IVentIdentifyButton(IVentEntity, ButtonEntity):
    """Button that blinks/identifies a ventilation unit."""

    _attr_device_class = ButtonDeviceClass.IDENTIFY
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: IVentCoordinator, device: Device) -> None:
        """Initialize the identify button for one unit."""
        super().__init__(coordinator)
        mac = format_mac(device.mac)
        self._device_mac = mac
        self._attr_unique_id = f"{mac}_identify"
        self._attr_device_info = self._build_unit_device_info(device)

    @property
    def _device(self) -> Device | None:
        """Return the current Device snapshot, if present."""
        return self.coordinator.data.devices.get(self._device_mac)

    @property
    def available(self) -> bool:
        """Return True if the coordinator is healthy and the unit exists."""
        return super().available and self._device is not None

    async def async_press(self) -> None:
        """Identify the ventilation unit in real life."""
        await self.coordinator.async_identify_device(self._device_mac)


class IVentMarkFilterCleanedButton(IVentEntity, ButtonEntity):
    """Button that clears the filter-dirty flag after maintenance."""

    _attr_translation_key = "mark_filter_cleaned"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: IVentCoordinator, device: Device) -> None:
        """Initialize the mark-filter-cleaned button for one unit."""
        super().__init__(coordinator)
        mac = format_mac(device.mac)
        self._device_mac = mac
        self._attr_unique_id = f"{mac}_mark_filter_cleaned"
        self._attr_device_info = self._build_unit_device_info(device)

    @property
    def _device(self) -> Device | None:
        """Return the current Device snapshot, if present."""
        return self.coordinator.data.devices.get(self._device_mac)

    @property
    def available(self) -> bool:
        """Return True when the unit exists and reports a dirty filter."""
        device = self._device
        return (
            super().available
            and device is not None
            and bool(device.status & DeviceStatus.FILTER_DIRTY)
        )

    async def async_press(self) -> None:
        """Mark the unit's filter as cleaned."""
        await self.coordinator.async_mark_filter_cleaned(self._device_mac)
