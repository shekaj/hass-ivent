"""Switch platform for the i-Vent Smart Ventilation integration."""

from __future__ import annotations

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from pyivent import Device

from .const import DOMAIN
from .coordinator import IVentConfigEntry, IVentCoordinator
from .entity import IVentEntity, async_setup_dynamic_entities


async def async_setup_entry(
    hass: HomeAssistant,
    entry: IVentConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up i-Vent unit switch entities from a config entry."""
    async_setup_dynamic_entities(
        entry,
        async_add_entities,
        lambda coordinator: (
            IVentReverseFlowSwitch(coordinator, device)
            for device in coordinator.data.devices.values()
        ),
    )


class IVentReverseFlowSwitch(IVentEntity, SwitchEntity):
    """Switch that inverts airflow phase on a ventilation unit."""

    _attr_translation_key = "reverse_flow"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: IVentCoordinator, device: Device) -> None:
        """Initialize the reverse-flow switch for one unit."""
        super().__init__(coordinator)
        mac = format_mac(device.mac)
        self._device_mac = mac
        self._attr_unique_id = f"{mac}_reverse_flow"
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
        """Return True when reverse flow is enabled."""
        if (device := self._device) is None:
            return None
        return device.reverse_flow

    def _require_device(self) -> Device:
        """Return the current Device or raise if unavailable."""
        if (device := self._device) is None:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="device_unavailable",
            )
        return device

    async def async_turn_on(self, **kwargs: object) -> None:
        """Enable reverse flow on the unit."""
        _ = kwargs
        self._require_device()
        await self.coordinator.async_set_device_reverse_flow(self._device_mac, True)

    async def async_turn_off(self, **kwargs: object) -> None:
        """Disable reverse flow on the unit."""
        _ = kwargs
        self._require_device()
        await self.coordinator.async_set_device_reverse_flow(self._device_mac, False)
