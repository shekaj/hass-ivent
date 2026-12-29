"""Tests for i-Vent group fan controls and error handling."""

from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
from unittest.mock import MagicMock

from homeassistant.components.fan import (
    ATTR_DIRECTION,
    ATTR_PERCENTAGE,
    ATTR_PRESET_MODE,
    DIRECTION_FORWARD,
    DIRECTION_REVERSE,
    DOMAIN as FAN_DOMAIN,
    SERVICE_SET_DIRECTION,
    SERVICE_SET_PERCENTAGE,
    SERVICE_SET_PRESET_MODE,
    FanEntityFeature,
)
from homeassistant.const import (
    ATTR_ENTITY_ID,
    ATTR_SUPPORTED_FEATURES,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_OFF,
    STATE_ON,
)
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import (
    HomeAssistantError,
    ServiceNotSupported,
    ServiceValidationError,
)
from homeassistant.helpers import device_registry as dr, entity_registry as er
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.ivent.const import (
    DOMAIN,
    PRESET_BOOST,
    PRESET_BYPASS,
    PRESET_HEAT_RECOVERY,
    PRESET_NIGHT,
    PRESET_SNOOZE,
)
from pyivent import (
    BypassRotation,
    FanSpeed,
    Group,
    GroupStateUpdate,
    IVentAckError,
    IVentConnectionError,
    IVentTimeoutError,
    RemoteControl,
    SpecialMode,
    WorkMode,
    WorkModeFamily,
)

from .conftest import TEST_LOCATION_ID

_ALWAYS_FAN_FEATURES = (
    FanEntityFeature.SET_SPEED
    | FanEntityFeature.PRESET_MODE
    | FanEntityFeature.TURN_ON
    | FanEntityFeature.TURN_OFF
)
_COMPONENT_DIR = Path(__file__).resolve().parents[1] / "custom_components" / DOMAIN


async def _setup_entry(hass: HomeAssistant, mock_config_entry: MockConfigEntry) -> None:
    """Load the mock config entry."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()


def _fan_state(hass: HomeAssistant, entity_id: str) -> State:
    """Return a fan state or fail the test."""
    state = hass.states.get(entity_id)
    assert state is not None
    return state


def _assert_always_fan_features(features: int) -> None:
    """Assert set speed, preset mode, turn on, and turn off stay supported."""
    assert features & _ALWAYS_FAN_FEATURES == _ALWAYS_FAN_FEATURES


def _assert_direction_supported(hass: HomeAssistant, entity_id: str) -> None:
    """Assert the fan advertises direction and the other fan features."""
    features = _fan_state(hass, entity_id).attributes[ATTR_SUPPORTED_FEATURES]
    _assert_always_fan_features(features)
    assert features & FanEntityFeature.DIRECTION


def _assert_direction_unsupported(hass: HomeAssistant, entity_id: str) -> None:
    """Assert the fan omits direction and keeps the other fan features."""
    state = _fan_state(hass, entity_id)
    features = state.attributes[ATTR_SUPPORTED_FEATURES]
    _assert_always_fan_features(features)
    assert not features & FanEntityFeature.DIRECTION
    assert ATTR_DIRECTION not in state.attributes


def _push_group_remote(
    mock_ivent_client: MagicMock, group_id: int, remote: RemoteControl
) -> None:
    """Deliver a GroupState push through the registered callbacks."""
    update = GroupStateUpdate(
        location_id=TEST_LOCATION_ID,
        group_id=group_id,
        remote=remote,
    )
    for callback in mock_ivent_client.group_state_callbacks:
        callback(update)


async def test_fan_power_off_and_on_preserves_speed_and_family(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
) -> None:
    """Test turn_off clears special_mode and turn_on restores persisted speed/family."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    # Bedroom starts ON in NIGHT mode, BYPASS family, MEDIUM speed, REVERSE rotation
    await hass.services.async_call(
        FAN_DOMAIN,
        SERVICE_TURN_OFF,
        {ATTR_ENTITY_ID: "fan.bedroom"},
        blocking=True,
    )

    group_id, sent_off = mock_ivent_client.modify_group.send.await_args.args
    assert group_id == 0x55667788
    assert sent_off.work_mode == WorkMode.OFF
    assert sent_off.special_mode == SpecialMode.OFF
    assert sent_off.family == WorkModeFamily.BYPASS
    assert sent_off.speed == FanSpeed.MEDIUM
    assert sent_off.bypass_rotation == BypassRotation.REVERSE

    state = hass.states.get("fan.bedroom")
    assert state is not None
    assert state.state == STATE_OFF
    assert state.attributes[ATTR_PERCENTAGE] == 0
    assert state.attributes[ATTR_PRESET_MODE] == PRESET_BYPASS

    # Turn back on without arguments -> restores BYPASS_MEDIUM
    await hass.services.async_call(
        FAN_DOMAIN,
        SERVICE_TURN_ON,
        {ATTR_ENTITY_ID: "fan.bedroom"},
        blocking=True,
    )

    group_id, sent_on = mock_ivent_client.modify_group.send.await_args.args
    assert group_id == 0x55667788
    assert sent_on.work_mode == WorkMode.BYPASS_MEDIUM
    assert sent_on.special_mode == SpecialMode.OFF
    assert sent_on.family == WorkModeFamily.BYPASS
    assert sent_on.speed == FanSpeed.MEDIUM

    state = hass.states.get("fan.bedroom")
    assert state is not None
    assert state.state == STATE_ON
    assert state.attributes[ATTR_PERCENTAGE] == 66
    assert state.attributes[ATTR_PRESET_MODE] == PRESET_BYPASS


@pytest.mark.parametrize(
    ("percentage", "expected_speed", "expected_work_mode", "expected_pct"),
    [
        (1, FanSpeed.LOW, WorkMode.HEAT_RECOVERY_LOW, 33),
        (33, FanSpeed.LOW, WorkMode.HEAT_RECOVERY_LOW, 33),
        (50, FanSpeed.MEDIUM, WorkMode.HEAT_RECOVERY_MEDIUM, 66),
        (66, FanSpeed.MEDIUM, WorkMode.HEAT_RECOVERY_MEDIUM, 66),
        (67, FanSpeed.HIGH, WorkMode.HEAT_RECOVERY_HIGH, 100),
        (100, FanSpeed.HIGH, WorkMode.HEAT_RECOVERY_HIGH, 100),
    ],
)
async def test_fan_set_percentage_levels(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
    percentage: int,
    expected_speed: FanSpeed,
    expected_work_mode: WorkMode,
    expected_pct: int,
) -> None:
    """Test set_percentage maps HA percentages to the three i-Vent speed levels."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    await hass.services.async_call(
        FAN_DOMAIN,
        SERVICE_SET_PERCENTAGE,
        {ATTR_ENTITY_ID: "fan.living_room", ATTR_PERCENTAGE: percentage},
        blocking=True,
    )

    group_id, sent = mock_ivent_client.modify_group.send.await_args.args
    assert group_id == 0x11223344
    assert sent.speed == expected_speed
    assert sent.work_mode == expected_work_mode
    assert sent.special_mode == SpecialMode.OFF

    state = hass.states.get("fan.living_room")
    assert state is not None
    assert state.state == STATE_ON
    assert state.attributes[ATTR_PERCENTAGE] == expected_pct


async def test_fan_set_percentage_zero_turns_off_and_clears_special_mode(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
) -> None:
    """Test set_percentage(0) turns off and setting speed clears active special mode."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    # Bedroom is in NIGHT special mode -> setting speed clears NIGHT
    await hass.services.async_call(
        FAN_DOMAIN,
        SERVICE_SET_PERCENTAGE,
        {ATTR_ENTITY_ID: "fan.bedroom", ATTR_PERCENTAGE: 100},
        blocking=True,
    )
    _, sent_high = mock_ivent_client.modify_group.send.await_args.args
    assert sent_high.work_mode == WorkMode.BYPASS_HIGH
    assert sent_high.speed == FanSpeed.HIGH
    assert sent_high.special_mode == SpecialMode.OFF

    # Setting percentage to 0 turns off
    await hass.services.async_call(
        FAN_DOMAIN,
        SERVICE_SET_PERCENTAGE,
        {ATTR_ENTITY_ID: "fan.bedroom", ATTR_PERCENTAGE: 0},
        blocking=True,
    )
    _, sent_off = mock_ivent_client.modify_group.send.await_args.args
    assert sent_off.work_mode == WorkMode.OFF
    assert sent_off.special_mode == SpecialMode.OFF

    state = hass.states.get("fan.bedroom")
    assert state is not None
    assert state.state == STATE_OFF
    assert state.attributes[ATTR_PERCENTAGE] == 0


async def test_fan_set_preset_mode_families_and_special_modes(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
) -> None:
    """Test switching between Heat Recovery, Bypass, Boost, Snooze, and Night."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    # Heat Recovery -> Bypass (ON, LOW)
    await hass.services.async_call(
        FAN_DOMAIN,
        SERVICE_SET_PRESET_MODE,
        {ATTR_ENTITY_ID: "fan.living_room", ATTR_PRESET_MODE: PRESET_BYPASS},
        blocking=True,
    )
    _, sent = mock_ivent_client.modify_group.send.await_args.args
    assert sent.family == WorkModeFamily.BYPASS
    assert sent.work_mode == WorkMode.BYPASS_LOW
    assert sent.special_mode == SpecialMode.OFF

    # Bypass -> Boost / Snooze / Night preserve speed & work_mode
    for preset, expected_special in (
        (PRESET_BOOST, SpecialMode.BOOST),
        (PRESET_SNOOZE, SpecialMode.SNOOZE),
        (PRESET_NIGHT, SpecialMode.NIGHT),
    ):
        await hass.services.async_call(
            FAN_DOMAIN,
            SERVICE_SET_PRESET_MODE,
            {ATTR_ENTITY_ID: "fan.living_room", ATTR_PRESET_MODE: preset},
            blocking=True,
        )
        _, sent = mock_ivent_client.modify_group.send.await_args.args
        assert sent.special_mode == expected_special
        assert sent.work_mode == WorkMode.BYPASS_LOW
        assert sent.speed == FanSpeed.LOW

        state = hass.states.get("fan.living_room")
        assert state is not None
        assert state.attributes[ATTR_PRESET_MODE] == preset

    # Night -> Heat Recovery clears special_mode and switches family
    await hass.services.async_call(
        FAN_DOMAIN,
        SERVICE_SET_PRESET_MODE,
        {ATTR_ENTITY_ID: "fan.living_room", ATTR_PRESET_MODE: PRESET_HEAT_RECOVERY},
        blocking=True,
    )
    _, sent = mock_ivent_client.modify_group.send.await_args.args
    assert sent.family == WorkModeFamily.HEAT_RECOVERY
    assert sent.work_mode == WorkMode.HEAT_RECOVERY_LOW
    assert sent.special_mode == SpecialMode.OFF

    # While OFF: family preset keeps fan OFF; special mode turns fan ON
    await hass.services.async_call(
        FAN_DOMAIN,
        SERVICE_TURN_OFF,
        {ATTR_ENTITY_ID: "fan.living_room"},
        blocking=True,
    )
    await hass.services.async_call(
        FAN_DOMAIN,
        SERVICE_SET_PRESET_MODE,
        {ATTR_ENTITY_ID: "fan.living_room", ATTR_PRESET_MODE: PRESET_BYPASS},
        blocking=True,
    )
    _, sent_off_family = mock_ivent_client.modify_group.send.await_args.args
    assert sent_off_family.work_mode == WorkMode.OFF
    assert sent_off_family.family == WorkModeFamily.BYPASS
    assert sent_off_family.special_mode == SpecialMode.OFF

    await hass.services.async_call(
        FAN_DOMAIN,
        SERVICE_SET_PRESET_MODE,
        {ATTR_ENTITY_ID: "fan.living_room", ATTR_PRESET_MODE: PRESET_BOOST},
        blocking=True,
    )
    _, sent_on_boost = mock_ivent_client.modify_group.send.await_args.args
    assert sent_on_boost.work_mode == WorkMode.BYPASS_LOW
    assert sent_on_boost.special_mode == SpecialMode.BOOST

    # Invalid preset raises ServiceValidationError
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            FAN_DOMAIN,
            SERVICE_SET_PRESET_MODE,
            {ATTR_ENTITY_ID: "fan.living_room", ATTR_PRESET_MODE: "turbo"},
            blocking=True,
        )


async def test_fan_turn_on_with_percentage_and_preset_mode(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
) -> None:
    """Test turn_on combines percentage and preset_mode into a single RPC write."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    await hass.services.async_call(
        FAN_DOMAIN,
        SERVICE_TURN_OFF,
        {ATTR_ENTITY_ID: "fan.living_room"},
        blocking=True,
    )
    mock_ivent_client.modify_group.send.reset_mock()

    # turn_on with percentage + family preset -> single RPC call
    await hass.services.async_call(
        FAN_DOMAIN,
        SERVICE_TURN_ON,
        {
            ATTR_ENTITY_ID: "fan.living_room",
            ATTR_PERCENTAGE: 100,
            ATTR_PRESET_MODE: PRESET_BYPASS,
        },
        blocking=True,
    )
    assert mock_ivent_client.modify_group.send.await_count == 1
    _, sent = mock_ivent_client.modify_group.send.await_args.args
    assert sent.family == WorkModeFamily.BYPASS
    assert sent.speed == FanSpeed.HIGH
    assert sent.work_mode == WorkMode.BYPASS_HIGH
    assert sent.special_mode == SpecialMode.OFF

    # turn_on with percentage + special preset -> single RPC call
    mock_ivent_client.modify_group.send.reset_mock()
    await hass.services.async_call(
        FAN_DOMAIN,
        SERVICE_TURN_ON,
        {
            ATTR_ENTITY_ID: "fan.living_room",
            ATTR_PERCENTAGE: 66,
            ATTR_PRESET_MODE: PRESET_NIGHT,
        },
        blocking=True,
    )
    assert mock_ivent_client.modify_group.send.await_count == 1
    _, sent = mock_ivent_client.modify_group.send.await_args.args
    assert sent.speed == FanSpeed.MEDIUM
    assert sent.work_mode == WorkMode.BYPASS_MEDIUM
    assert sent.special_mode == SpecialMode.NIGHT

    # turn_on with percentage=0 turns off
    await hass.services.async_call(
        FAN_DOMAIN,
        SERVICE_TURN_ON,
        {ATTR_ENTITY_ID: "fan.living_room", ATTR_PERCENTAGE: 0},
        blocking=True,
    )
    _, sent_off = mock_ivent_client.modify_group.send.await_args.args
    assert sent_off.work_mode == WorkMode.OFF
    assert sent_off.special_mode == SpecialMode.OFF


async def test_heat_recovery_omits_direction_feature(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
) -> None:
    """Test Heat Recovery omits direction and keeps the other fan features."""
    _ = mock_ivent_client
    await _setup_entry(hass, mock_config_entry)

    state = _fan_state(hass, "fan.living_room")
    assert state.attributes[ATTR_PRESET_MODE] == PRESET_HEAT_RECOVERY
    _assert_direction_unsupported(hass, "fan.living_room")


async def test_bypass_includes_direction_feature(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
) -> None:
    """Test a Bypass group with special mode off advertises direction."""
    _ = mock_ivent_client
    await _setup_entry(hass, mock_config_entry)

    await hass.services.async_call(
        FAN_DOMAIN,
        SERVICE_SET_PRESET_MODE,
        {ATTR_ENTITY_ID: "fan.living_room", ATTR_PRESET_MODE: PRESET_BYPASS},
        blocking=True,
    )

    state = _fan_state(hass, "fan.living_room")
    assert state.attributes[ATTR_PRESET_MODE] == PRESET_BYPASS
    _assert_direction_supported(hass, "fan.living_room")
    assert state.attributes[ATTR_DIRECTION] == DIRECTION_FORWARD


async def test_unknown_family_omits_direction_feature(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
    sample_groups: list[Group],
) -> None:
    """Test an unknown family omits direction and keeps the other fan features."""
    mock_ivent_client.get_groups.return_value = [
        replace(sample_groups[0], remote=replace(sample_groups[0].remote, family=99)),
        sample_groups[1],
    ]
    await _setup_entry(hass, mock_config_entry)

    _assert_direction_unsupported(hass, "fan.living_room")


async def test_missing_group_snapshot_omits_direction_feature(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
) -> None:
    """Test a missing group snapshot omits direction."""
    _ = mock_ivent_client
    await _setup_entry(hass, mock_config_entry)

    coordinator = mock_config_entry.runtime_data
    groups = dict(coordinator.data.groups)
    del groups[0x11223344]
    coordinator.async_set_updated_data(replace(coordinator.data, groups=groups))
    await hass.async_block_till_done()

    entity_registry = er.async_get(hass)
    entity_id = entity_registry.async_get_entity_id(
        "fan", DOMAIN, f"{TEST_LOCATION_ID}_group_{0x11223344}"
    )
    assert entity_id == "fan.living_room"
    _assert_direction_unsupported(hass, "fan.living_room")


@pytest.mark.parametrize("preset", [PRESET_BOOST, PRESET_SNOOZE, PRESET_NIGHT])
async def test_special_mode_on_bypass_includes_direction_feature(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
    preset: str,
) -> None:
    """Test Boost, Snooze, or Night on a Bypass family still advertise direction."""
    _ = mock_ivent_client
    await _setup_entry(hass, mock_config_entry)

    if preset == PRESET_NIGHT:
        state = _fan_state(hass, "fan.bedroom")
        assert state.attributes[ATTR_PRESET_MODE] == PRESET_NIGHT
        _assert_direction_supported(hass, "fan.bedroom")
        assert state.attributes[ATTR_DIRECTION] == DIRECTION_REVERSE
        return

    await hass.services.async_call(
        FAN_DOMAIN,
        SERVICE_SET_PRESET_MODE,
        {ATTR_ENTITY_ID: "fan.bedroom", ATTR_PRESET_MODE: preset},
        blocking=True,
    )
    state = _fan_state(hass, "fan.bedroom")
    assert state.attributes[ATTR_PRESET_MODE] == preset
    _assert_direction_supported(hass, "fan.bedroom")


@pytest.mark.parametrize("preset", [PRESET_BOOST, PRESET_SNOOZE, PRESET_NIGHT])
async def test_special_mode_on_heat_recovery_omits_direction_feature(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
    preset: str,
) -> None:
    """Test Boost, Snooze, or Night on Heat Recovery omit direction."""
    _ = mock_ivent_client
    await _setup_entry(hass, mock_config_entry)

    await hass.services.async_call(
        FAN_DOMAIN,
        SERVICE_SET_PRESET_MODE,
        {ATTR_ENTITY_ID: "fan.living_room", ATTR_PRESET_MODE: preset},
        blocking=True,
    )
    state = _fan_state(hass, "fan.living_room")
    assert state.attributes[ATTR_PRESET_MODE] == preset
    _assert_direction_unsupported(hass, "fan.living_room")


async def test_off_bypass_group_still_includes_direction_feature(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
) -> None:
    """Test turning a Bypass group off leaves direction supported."""
    _ = mock_ivent_client
    await _setup_entry(hass, mock_config_entry)

    await hass.services.async_call(
        FAN_DOMAIN,
        SERVICE_TURN_OFF,
        {ATTR_ENTITY_ID: "fan.bedroom"},
        blocking=True,
    )
    state = _fan_state(hass, "fan.bedroom")
    assert state.state == STATE_OFF
    _assert_direction_supported(hass, "fan.bedroom")


async def test_off_heat_recovery_group_omits_direction_feature(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
) -> None:
    """Test turning a Heat Recovery group off leaves direction unsupported."""
    _ = mock_ivent_client
    await _setup_entry(hass, mock_config_entry)

    await hass.services.async_call(
        FAN_DOMAIN,
        SERVICE_TURN_OFF,
        {ATTR_ENTITY_ID: "fan.living_room"},
        blocking=True,
    )
    state = _fan_state(hass, "fan.living_room")
    assert state.state == STATE_OFF
    _assert_direction_unsupported(hass, "fan.living_room")


async def test_switching_family_updates_direction_feature(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
) -> None:
    """Test preset family changes publish the matching direction support."""
    _ = mock_ivent_client
    await _setup_entry(hass, mock_config_entry)
    _assert_direction_unsupported(hass, "fan.living_room")

    await hass.services.async_call(
        FAN_DOMAIN,
        SERVICE_SET_PRESET_MODE,
        {ATTR_ENTITY_ID: "fan.living_room", ATTR_PRESET_MODE: PRESET_BYPASS},
        blocking=True,
    )
    _assert_direction_supported(hass, "fan.living_room")
    assert _fan_state(hass, "fan.living_room").attributes[ATTR_DIRECTION] == (
        DIRECTION_FORWARD
    )

    await hass.services.async_call(
        FAN_DOMAIN,
        SERVICE_SET_PRESET_MODE,
        {ATTR_ENTITY_ID: "fan.living_room", ATTR_PRESET_MODE: PRESET_HEAT_RECOVERY},
        blocking=True,
    )
    _assert_direction_unsupported(hass, "fan.living_room")


async def test_poll_family_change_updates_direction_feature(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
    sample_groups: list[Group],
) -> None:
    """Test a poll that changes family publishes the matching direction support."""
    await _setup_entry(hass, mock_config_entry)
    _assert_direction_unsupported(hass, "fan.living_room")

    mock_ivent_client.get_groups.return_value = [
        replace(
            sample_groups[0],
            remote=sample_groups[0].remote.with_family(WorkModeFamily.BYPASS),
        ),
        sample_groups[1],
    ]
    await mock_config_entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    _assert_direction_supported(hass, "fan.living_room")

    mock_ivent_client.get_groups.return_value = sample_groups
    await mock_config_entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    _assert_direction_unsupported(hass, "fan.living_room")


async def test_group_state_push_leaving_bypass_removes_direction_feature(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
    sample_groups: list[Group],
) -> None:
    """Test a GroupState push that leaves Bypass removes direction support."""
    await _setup_entry(hass, mock_config_entry)
    _assert_direction_supported(hass, "fan.bedroom")

    _push_group_remote(
        mock_ivent_client,
        0x55667788,
        replace(
            sample_groups[1].remote,
            family=WorkModeFamily.HEAT_RECOVERY,
            work_mode=WorkMode.HEAT_RECOVERY_MEDIUM,
            special_mode=SpecialMode.OFF,
        ),
    )
    await hass.async_block_till_done()
    _assert_direction_unsupported(hass, "fan.bedroom")


async def test_fan_set_direction(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
) -> None:
    """Test setting Bypass airflow direction updates bypass_rotation."""
    await _setup_entry(hass, mock_config_entry)

    await hass.services.async_call(
        FAN_DOMAIN,
        SERVICE_SET_PRESET_MODE,
        {ATTR_ENTITY_ID: "fan.living_room", ATTR_PRESET_MODE: PRESET_BYPASS},
        blocking=True,
    )
    mock_ivent_client.modify_group.send.reset_mock()

    await hass.services.async_call(
        FAN_DOMAIN,
        SERVICE_SET_DIRECTION,
        {ATTR_ENTITY_ID: "fan.living_room", ATTR_DIRECTION: DIRECTION_REVERSE},
        blocking=True,
    )
    group_id, sent_rev = mock_ivent_client.modify_group.send.await_args.args
    assert group_id == 0x11223344
    assert sent_rev.bypass_rotation == BypassRotation.REVERSE
    assert sent_rev.family == WorkModeFamily.BYPASS
    assert sent_rev.work_mode == WorkMode.BYPASS_LOW
    assert sent_rev.speed == FanSpeed.LOW
    assert sent_rev.special_mode == SpecialMode.OFF

    state = _fan_state(hass, "fan.living_room")
    assert state.attributes[ATTR_DIRECTION] == DIRECTION_REVERSE

    await hass.services.async_call(
        FAN_DOMAIN,
        SERVICE_SET_DIRECTION,
        {ATTR_ENTITY_ID: "fan.living_room", ATTR_DIRECTION: DIRECTION_FORWARD},
        blocking=True,
    )
    _, sent_fwd = mock_ivent_client.modify_group.send.await_args.args
    assert sent_fwd.bypass_rotation == BypassRotation.FORWARD
    assert sent_fwd.family == WorkModeFamily.BYPASS
    assert sent_fwd.work_mode == WorkMode.BYPASS_LOW
    assert sent_fwd.speed == FanSpeed.LOW
    assert sent_fwd.special_mode == SpecialMode.OFF

    state = _fan_state(hass, "fan.living_room")
    assert state.attributes[ATTR_DIRECTION] == DIRECTION_FORWARD


async def test_heat_recovery_rejects_direction_service_call(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
) -> None:
    """Test set_direction fails in Heat Recovery without writing the remote."""
    await _setup_entry(hass, mock_config_entry)
    mock_ivent_client.modify_group.send.reset_mock()

    with pytest.raises(ServiceNotSupported):
        await hass.services.async_call(
            FAN_DOMAIN,
            SERVICE_SET_DIRECTION,
            {ATTR_ENTITY_ID: "fan.living_room", ATTR_DIRECTION: DIRECTION_REVERSE},
            blocking=True,
        )

    mock_ivent_client.modify_group.send.assert_not_awaited()
    coordinator = mock_config_entry.runtime_data
    remote = coordinator.data.groups[0x11223344].remote
    assert remote.family == WorkModeFamily.HEAT_RECOVERY
    assert remote.work_mode == WorkMode.HEAT_RECOVERY_LOW
    _assert_direction_unsupported(hass, "fan.living_room")


async def test_unknown_direction_in_bypass_is_rejected(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
) -> None:
    """Test an unknown direction string fails in Bypass without writing."""
    await _setup_entry(hass, mock_config_entry)

    await hass.services.async_call(
        FAN_DOMAIN,
        SERVICE_SET_PRESET_MODE,
        {ATTR_ENTITY_ID: "fan.living_room", ATTR_PRESET_MODE: PRESET_BYPASS},
        blocking=True,
    )
    mock_ivent_client.modify_group.send.reset_mock()

    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            FAN_DOMAIN,
            SERVICE_SET_DIRECTION,
            {ATTR_ENTITY_ID: "fan.living_room", ATTR_DIRECTION: "sideways"},
            blocking=True,
        )

    assert exc_info.value.translation_key == "invalid_direction"
    mock_ivent_client.modify_group.send.assert_not_awaited()


def test_direction_labels_stay_forward_and_reverse() -> None:
    """Test the integration adds no direction translations or In/Out labels."""
    for relative in ("strings.json", "translations/en.json"):
        payload = json.loads((_COMPONENT_DIR / relative).read_text())
        fan_attrs = payload["entity"]["fan"]["ventilation"]["state_attributes"]
        assert "direction" not in fan_attrs
        dumped = json.dumps(payload)
        assert '"In"' not in dumped
        assert '"Out"' not in dumped


async def test_fan_echoes_timing_fields_and_respects_concurrent_push(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
    sample_groups: list[Group],
) -> None:
    """Test writes echo timing fields and do not clobber a master push during RPC."""
    enriched_remote = replace(
        sample_groups[0].remote,
        special_mode_ends_at=1700003600,
        work_mode_changed_at=1700000000,
        current_mode_duration_in=65,
        current_mode_duration_out=65,
    )
    mock_ivent_client.get_groups.return_value = [
        replace(sample_groups[0], remote=enriched_remote),
        sample_groups[1],
    ]

    async def _set_and_push(group_id: int, remote: RemoteControl) -> None:
        master_remote = replace(remote, work_mode_changed_at=1700000123)
        for cb in mock_ivent_client.group_state_callbacks:
            cb(
                GroupStateUpdate(
                    location_id=TEST_LOCATION_ID,
                    group_id=group_id,
                    remote=master_remote,
                )
            )

    mock_ivent_client.modify_group.send.side_effect = _set_and_push

    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    await hass.services.async_call(
        FAN_DOMAIN,
        SERVICE_SET_PERCENTAGE,
        {ATTR_ENTITY_ID: "fan.living_room", ATTR_PERCENTAGE: 66},
        blocking=True,
    )

    _, sent = mock_ivent_client.modify_group.send.await_args.args
    assert sent.special_mode_ends_at == 1700003600
    assert sent.work_mode_changed_at == 1700000000
    assert sent.current_mode_duration_in == 65
    assert sent.current_mode_duration_out == 65

    # Coordinator retained the master-pushed work_mode_changed_at instead of clobbering
    coordinator = mock_config_entry.runtime_data
    assert coordinator.data.groups[0x11223344].remote.work_mode_changed_at == 1700000123


@pytest.mark.parametrize(
    ("client_error", "expected_translation_key"),
    [
        (IVentAckError(2), "command_rejected"),
        (IVentTimeoutError("timed out"), "command_timeout"),
        (IVentConnectionError("disconnected"), "command_failed"),
    ],
)
async def test_fan_write_errors_map_to_homeassistant_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
    client_error: Exception,
    expected_translation_key: str,
) -> None:
    """Test pyivent write errors surface as translated HomeAssistantError."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    mock_ivent_client.modify_group.send.side_effect = client_error

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            FAN_DOMAIN,
            SERVICE_TURN_OFF,
            {ATTR_ENTITY_ID: "fan.living_room"},
            blocking=True,
        )

    assert exc_info.value.translation_key == expected_translation_key
    # State must remain unchanged after a failed write
    state = hass.states.get("fan.living_room")
    assert state is not None
    assert state.state == STATE_ON
    assert state.attributes[ATTR_PERCENTAGE] == 33
    mock_ivent_client.discover.assert_awaited_once()


async def test_unit_devices_expose_diagnostics_and_config_switch(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
) -> None:
    """Test units expose diagnostics, filter, reverse-flow switch, and buttons."""
    _ = mock_ivent_client
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    device_registry = dr.async_get(hass)
    entity_registry = er.async_get(hass)
    entry_id = mock_config_entry.entry_id

    child_device_ids = {
        d.id for d in device_registry.child_devices if d.config_entry_id == entry_id
    }
    assert len(child_device_ids) == 3

    unit_entities = [
        entity
        for entity in entity_registry.entities.values()
        if entity.device_id in child_device_ids
    ]
    assert len(unit_entities) == 21
    assert {entity.domain for entity in unit_entities} == {
        "sensor",
        "binary_sensor",
        "switch",
        "button",
    }
    assert sum(1 for entity in unit_entities if entity.domain == "sensor") == 6
    assert sum(1 for entity in unit_entities if entity.domain == "binary_sensor") == 6
    assert sum(1 for entity in unit_entities if entity.domain == "switch") == 3
    assert sum(1 for entity in unit_entities if entity.domain == "button") == 6
