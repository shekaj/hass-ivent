"""Fan platform for the i-Vent Smart Ventilation integration."""

from __future__ import annotations

import math
from typing import Any

from homeassistant.components.fan import (
    DIRECTION_FORWARD,
    DIRECTION_REVERSE,
    FanEntity,
    FanEntityFeature,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util.percentage import (
    percentage_to_ranged_value,
    ranged_value_to_percentage,
)

from pyivent import (
    BypassRotation,
    FanSpeed,
    Group,
    RemoteControl,
    SpecialMode,
    WorkModeFamily,
)

from .const import (
    DOMAIN,
    PRESET_BOOST,
    PRESET_BYPASS,
    PRESET_HEAT_RECOVERY,
    PRESET_MODES,
    PRESET_NIGHT,
    PRESET_SNOOZE,
)
from .coordinator import IVentConfigEntry, IVentCoordinator
from .entity import IVentEntity, async_setup_dynamic_entities

SPEED_RANGE = (int(FanSpeed.LOW), int(FanSpeed.HIGH))

_SPECIAL_MODE_TO_PRESET: dict[int, str] = {
    int(SpecialMode.BOOST): PRESET_BOOST,
    int(SpecialMode.SNOOZE): PRESET_SNOOZE,
    int(SpecialMode.NIGHT): PRESET_NIGHT,
}

_PRESET_TO_SPECIAL_MODE: dict[str, SpecialMode] = {
    PRESET_BOOST: SpecialMode.BOOST,
    PRESET_SNOOZE: SpecialMode.SNOOZE,
    PRESET_NIGHT: SpecialMode.NIGHT,
}

_FAMILY_TO_PRESET: dict[int, str] = {
    int(WorkModeFamily.HEAT_RECOVERY): PRESET_HEAT_RECOVERY,
    int(WorkModeFamily.BYPASS): PRESET_BYPASS,
}

_PRESET_TO_FAMILY: dict[str, WorkModeFamily] = {
    PRESET_HEAT_RECOVERY: WorkModeFamily.HEAT_RECOVERY,
    PRESET_BYPASS: WorkModeFamily.BYPASS,
}

_ROTATION_TO_DIRECTION: dict[int, str] = {
    int(BypassRotation.FORWARD): DIRECTION_FORWARD,
    int(BypassRotation.REVERSE): DIRECTION_REVERSE,
}

_DIRECTION_TO_ROTATION: dict[str, BypassRotation] = {
    DIRECTION_FORWARD: BypassRotation.FORWARD,
    DIRECTION_REVERSE: BypassRotation.REVERSE,
}

_ALWAYS_SUPPORTED_FEATURES = (
    FanEntityFeature.SET_SPEED
    | FanEntityFeature.PRESET_MODE
    | FanEntityFeature.TURN_ON
    | FanEntityFeature.TURN_OFF
)


def _family_is_bypass(remote: RemoteControl) -> bool:
    """Return True when the stored family is Bypass."""
    return int(remote.family) == int(WorkModeFamily.BYPASS)


def _current_family(remote: RemoteControl) -> WorkModeFamily:
    """Return a valid WorkModeFamily for the remote, defaulting to Heat Recovery."""
    try:
        return WorkModeFamily(int(remote.family))
    except ValueError:
        return WorkModeFamily.HEAT_RECOVERY


def _current_speed(remote: RemoteControl) -> FanSpeed:
    """Return a valid FanSpeed for the remote, defaulting to Low."""
    try:
        return FanSpeed(int(remote.speed))
    except ValueError:
        return FanSpeed.LOW


def _percentage_to_speed(percentage: int) -> FanSpeed:
    """Convert a positive HA fan percentage (1..100) into a FanSpeed level."""
    clamped = max(1, min(100, percentage))
    level = math.ceil(percentage_to_ranged_value(SPEED_RANGE, clamped))
    return FanSpeed(max(SPEED_RANGE[0], min(SPEED_RANGE[1], level)))


async def async_setup_entry(
    hass: HomeAssistant,
    entry: IVentConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up i-Vent fan entities from a config entry."""
    async_setup_dynamic_entities(
        entry,
        async_add_entities,
        lambda coordinator: (
            IVentGroupFan(coordinator, group)
            for group in coordinator.data.groups.values()
        ),
    )


class IVentGroupFan(IVentEntity, FanEntity):
    """Representation of an i-Vent ventilation group (remote)."""

    _attr_name = None
    _attr_translation_key = "ventilation"
    _attr_speed_count = len(FanSpeed)
    _attr_preset_modes = PRESET_MODES

    def __init__(self, coordinator: IVentCoordinator, group: Group) -> None:
        """Initialize the group fan entity."""
        super().__init__(coordinator)
        self._group_id = group.id
        self._attr_unique_id = f"{coordinator.client.location_id}_group_{group.id}"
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
    def supported_features(self) -> FanEntityFeature:
        """Return fan features, including direction only while family is Bypass."""
        features = _ALWAYS_SUPPORTED_FEATURES
        if (group := self._group) is not None and _family_is_bypass(group.remote):
            features |= FanEntityFeature.DIRECTION
        return features

    @property
    def is_on(self) -> bool | None:
        """Return True if the ventilation group is powered on."""
        if (group := self._group) is None:
            return None
        return group.remote.is_on

    @property
    def percentage(self) -> int | None:
        """Return the current speed as a percentage."""
        if (group := self._group) is None:
            return None
        if not group.remote.is_on:
            return 0
        speed = int(group.remote.speed)
        if SPEED_RANGE[0] <= speed <= SPEED_RANGE[1]:
            return ranged_value_to_percentage(SPEED_RANGE, speed)
        return None

    @property
    def preset_mode(self) -> str | None:
        """Return the active preset mode (special mode or ventilation family)."""
        if (group := self._group) is None:
            return None
        special = _SPECIAL_MODE_TO_PRESET.get(int(group.remote.special_mode))
        if special is not None:
            return special
        return _FAMILY_TO_PRESET.get(int(group.remote.family))

    @property
    def current_direction(self) -> str | None:
        """Return the configured Bypass airflow rotation direction."""
        if (group := self._group) is None:
            return None
        return _ROTATION_TO_DIRECTION.get(int(group.remote.bypass_rotation))

    def _require_group(self) -> Group:
        """Return the current Group or raise if unavailable."""
        if (group := self._group) is None:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="group_unavailable",
            )
        return group

    async def async_turn_on(
        self,
        percentage: int | None = None,
        preset_mode: str | None = None,
        **kwargs: Any,
    ) -> None:
        """Turn on the ventilation group with optional speed and preset mode."""
        _ = kwargs
        if preset_mode is not None:
            self._valid_preset_mode_or_raise(preset_mode)
        if percentage == 0:
            await self.async_turn_off()
            return

        group = self._require_group()
        remote = group.remote
        target_family = (
            _PRESET_TO_FAMILY[preset_mode]
            if preset_mode in _PRESET_TO_FAMILY
            else _current_family(remote)
        )
        target_speed = (
            _percentage_to_speed(percentage)
            if percentage is not None
            else _current_speed(remote)
        )
        updated = remote.with_speed(target_speed, family=target_family)
        if preset_mode in _PRESET_TO_SPECIAL_MODE:
            updated = updated.with_special_mode(_PRESET_TO_SPECIAL_MODE[preset_mode])
        elif preset_mode in _PRESET_TO_FAMILY or percentage is not None:
            updated = updated.with_special_mode(SpecialMode.OFF)

        await self.coordinator.async_set_group_remote(self._group_id, updated)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off the ventilation group."""
        _ = kwargs
        group = self._require_group()
        updated = group.remote.with_power(False).with_special_mode(SpecialMode.OFF)
        await self.coordinator.async_set_group_remote(self._group_id, updated)

    async def async_set_percentage(self, percentage: int) -> None:
        """Set the speed percentage of the ventilation group."""
        if percentage <= 0:
            await self.async_turn_off()
            return

        group = self._require_group()
        speed = _percentage_to_speed(percentage)
        updated = group.remote.with_speed(
            speed,
            family=_current_family(group.remote),
        ).with_special_mode(SpecialMode.OFF)
        await self.coordinator.async_set_group_remote(self._group_id, updated)

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        """Set the preset mode (ventilation family or special mode) of the group."""
        self._valid_preset_mode_or_raise(preset_mode)
        group = self._require_group()
        remote = group.remote

        if preset_mode in _PRESET_TO_FAMILY:
            target_family = _PRESET_TO_FAMILY[preset_mode]
            if remote.is_on:
                updated = remote.with_speed(
                    _current_speed(remote),
                    family=target_family,
                ).with_special_mode(SpecialMode.OFF)
            else:
                updated = remote.with_family(target_family).with_special_mode(
                    SpecialMode.OFF
                )
        else:
            target_special = _PRESET_TO_SPECIAL_MODE[preset_mode]
            if not remote.is_on:
                remote = remote.with_speed(
                    _current_speed(remote),
                    family=_current_family(remote),
                )
            updated = remote.with_special_mode(target_special)

        await self.coordinator.async_set_group_remote(self._group_id, updated)

    async def async_set_direction(self, direction: str) -> None:
        """Set the Bypass airflow direction of the ventilation group."""
        rotation = _DIRECTION_TO_ROTATION.get(direction)
        if rotation is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="invalid_direction",
                translation_placeholders={"direction": direction},
            )

        group = self._require_group()
        updated = group.remote.with_bypass_rotation(rotation)
        await self.coordinator.async_set_group_remote(self._group_id, updated)
