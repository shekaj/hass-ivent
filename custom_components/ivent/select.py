"""Select platform for the i-Vent Smart Ventilation integration."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

from homeassistant.components.select import SelectEntity, SelectEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import BUZZER_MODES, LED_MODES
from .coordinator import IVentConfigEntry, IVentCoordinator, IVentGroup
from .entity import IVentEntity, async_setup_dynamic_entities


@dataclass(frozen=True, kw_only=True)
class IVentGroupSelectEntityDescription(SelectEntityDescription):
    """Describes an i-Vent group select entity."""

    modes: Mapping[str, int]
    value_fn: Callable[[IVentGroup], int]
    set_fn: Callable[[IVentCoordinator, int, Any], Awaitable[None]]


GROUP_SELECT_DESCRIPTIONS: tuple[IVentGroupSelectEntityDescription, ...] = (
    IVentGroupSelectEntityDescription(
        key="led_mode",
        translation_key="led_mode",
        entity_category=EntityCategory.CONFIG,
        options=list(LED_MODES),
        modes=LED_MODES,
        value_fn=lambda group: group.led_mode,
        set_fn=IVentCoordinator.async_set_group_led,
    ),
    IVentGroupSelectEntityDescription(
        key="buzzer_mode",
        translation_key="buzzer_mode",
        entity_category=EntityCategory.CONFIG,
        options=list(BUZZER_MODES),
        modes=BUZZER_MODES,
        value_fn=lambda group: group.buzzer_mode,
        set_fn=IVentCoordinator.async_set_group_buzzer,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: IVentConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up i-Vent group LED and buzzer selects from a config entry."""
    async_setup_dynamic_entities(
        entry,
        async_add_entities,
        lambda coordinator: (
            IVentGroupSelect(coordinator, group, description)
            for group in coordinator.data.groups.values()
            for description in GROUP_SELECT_DESCRIPTIONS
        ),
    )


class IVentGroupSelect(IVentEntity, SelectEntity):
    """Select entity for an i-Vent ventilation group."""

    entity_description: IVentGroupSelectEntityDescription

    def __init__(
        self,
        coordinator: IVentCoordinator,
        group: IVentGroup,
        description: IVentGroupSelectEntityDescription,
    ) -> None:
        """Initialize the group select entity."""
        super().__init__(coordinator)
        self.entity_description = description
        self._group_id = group.id
        self._attr_unique_id = (
            f"{coordinator.client.location_id}_group_{group.id}_{description.key}"
        )
        self._attr_device_info = self._build_group_device_info(group)

    @property
    def _group(self) -> IVentGroup | None:
        """Return the current group snapshot, if present."""
        return self.coordinator.data.groups.get(self._group_id)

    @property
    def available(self) -> bool:
        """Return True if the coordinator is healthy and the group exists."""
        return super().available and self._group is not None

    @property
    def current_option(self) -> str | None:
        """Return the group's current mode, or None when it is not offered."""
        if (group := self._group) is None:
            return None
        mode = self.entity_description.value_fn(group)
        return next(
            (
                option
                for option, value in self.entity_description.modes.items()
                if value == mode
            ),
            None,
        )

    async def async_select_option(self, option: str) -> None:
        """Set the chosen mode on the group."""
        await self.entity_description.set_fn(
            self.coordinator, self._group_id, self.entity_description.modes[option]
        )
