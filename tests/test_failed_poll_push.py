"""Tests for publishing GroupState pushes after a failed poll."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from unittest.mock import MagicMock, patch

from homeassistant.components.fan import (
    ATTR_DIRECTION,
    ATTR_PERCENTAGE,
    ATTR_PRESET_MODE,
    DIRECTION_REVERSE,
    DOMAIN as FAN_DOMAIN,
    SERVICE_SET_PERCENTAGE,
    SERVICE_TURN_OFF,
)
from homeassistant.const import ATTR_ENTITY_ID, STATE_ON, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.ivent.const import PRESET_NIGHT
from pyivent import (
    BypassRotation,
    Device,
    FanSpeed,
    Group,
    GroupStateUpdate,
    IVentTimeoutError,
    RemoteControl,
    SpecialMode,
    WorkModeFamily,
)

from .conftest import TEST_LOCATION_ID

LIVING_ROOM_GROUP_ID = 0x11223344
BEDROOM_GROUP_ID = 0x55667788
KITCHEN_GROUP_ID = 0xAABBCCDD
UNIT_RSSI_ENTITY = "sensor.living_room_living_room_unit_1_signal_strength"
UNIT_ALIVE_ENTITY = "binary_sensor.living_room_living_room_unit_1_connectivity"
UNIT_REVERSE_ENTITY = "binary_sensor.living_room_living_room_unit_1_reverse_flow"


def _fail_polls(client: MagicMock) -> Callable[[], None]:
    """Make later group reads time out and return a restore callback."""
    original = client.get_groups.side_effect

    def _restore() -> None:
        client.get_groups.side_effect = original

    client.get_groups.side_effect = IVentTimeoutError("timed out")
    return _restore


def _push_group_state(
    client: MagicMock,
    group_id: int,
    remote: RemoteControl,
) -> None:
    """Deliver a GroupState push through the registered callbacks."""
    update = GroupStateUpdate(
        location_id=TEST_LOCATION_ID,
        group_id=group_id,
        remote=remote,
    )
    for callback in client.group_state_callbacks:
        callback(update)


async def _load_entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Load the mock config entry."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()


def _living_push_remote(sample_remote: RemoteControl) -> RemoteControl:
    """Return a living-room remote that changes power, speed, preset, and direction."""
    return (
        sample_remote.with_speed(FanSpeed.HIGH, family=WorkModeFamily.BYPASS)
        .with_special_mode(SpecialMode.NIGHT)
        .with_bypass_rotation(BypassRotation.REVERSE)
    )


def _assert_all_entities_unavailable(hass: HomeAssistant) -> None:
    """Assert fan and unit diagnostic entities are unavailable."""
    living_fan = hass.states.get("fan.living_room")
    bedroom_fan = hass.states.get("fan.bedroom")
    rssi_state = hass.states.get(UNIT_RSSI_ENTITY)
    alive_state = hass.states.get(UNIT_ALIVE_ENTITY)
    reverse_state = hass.states.get(UNIT_REVERSE_ENTITY)
    assert living_fan is not None
    assert living_fan.state == STATE_UNAVAILABLE
    assert bedroom_fan is not None
    assert bedroom_fan.state == STATE_UNAVAILABLE
    assert rssi_state is not None
    assert rssi_state.state == STATE_UNAVAILABLE
    assert alive_state is not None
    assert alive_state.state == STATE_UNAVAILABLE
    assert reverse_state is not None
    assert reverse_state.state == STATE_UNAVAILABLE


def _assert_unit_diagnostics_unavailable(hass: HomeAssistant) -> None:
    """Assert living-room unit sensors and binary sensors stay unavailable."""
    rssi_state = hass.states.get(UNIT_RSSI_ENTITY)
    alive_state = hass.states.get(UNIT_ALIVE_ENTITY)
    reverse_state = hass.states.get(UNIT_REVERSE_ENTITY)
    assert rssi_state is not None
    assert rssi_state.state == STATE_UNAVAILABLE
    assert alive_state is not None
    assert alive_state.state == STATE_UNAVAILABLE
    assert reverse_state is not None
    assert reverse_state.state == STATE_UNAVAILABLE


def _assert_living_fan_shows_push(hass: HomeAssistant) -> None:
    """Assert the living-room fan is available and shows the pushed remote."""
    living_fan = hass.states.get("fan.living_room")
    assert living_fan is not None
    assert living_fan.state == STATE_ON
    assert living_fan.attributes[ATTR_PERCENTAGE] == 100
    assert living_fan.attributes[ATTR_PRESET_MODE] == PRESET_NIGHT
    assert living_fan.attributes[ATTR_DIRECTION] == DIRECTION_REVERSE


async def _fail_latest_poll(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
) -> Callable[[], None]:
    """Load the entry, fail the latest poll, and return a poll-restore callback."""
    await _load_entry(hass, mock_config_entry)
    restore_polls = _fail_polls(mock_ivent_client)
    await mock_config_entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert mock_config_entry.runtime_data.last_update_success is False
    assert mock_ivent_client.group_state_callbacks
    _assert_all_entities_unavailable(hass)
    return restore_polls


async def test_known_group_push_after_failed_poll_publishes_that_fan(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
    sample_remote: RemoteControl,
) -> None:
    """Test a known-group push after a failed poll publishes that group's fan."""
    restore_polls = await _fail_latest_poll(hass, mock_config_entry, mock_ivent_client)
    coordinator = mock_config_entry.runtime_data
    assert coordinator.data.groups[LIVING_ROOM_GROUP_ID].remote.speed == FanSpeed.LOW

    previous_devices = dict(coordinator.data.devices)
    previous_bedroom = coordinator.data.groups[BEDROOM_GROUP_ID]
    previous_seq = coordinator._group_push_seq.get(LIVING_ROOM_GROUP_ID, 0)
    pushed_remote = _living_push_remote(sample_remote)

    with (
        patch.object(
            coordinator,
            "async_set_updated_data",
            wraps=coordinator.async_set_updated_data,
        ) as set_updated,
        patch.object(
            coordinator,
            "async_update_listeners",
            wraps=coordinator.async_update_listeners,
        ) as update_listeners,
    ):
        _push_group_state(mock_ivent_client, LIVING_ROOM_GROUP_ID, pushed_remote)
        await hass.async_block_till_done()

    set_updated.assert_not_called()
    update_listeners.assert_called()
    assert coordinator.data.groups[LIVING_ROOM_GROUP_ID].remote == pushed_remote
    assert coordinator.data.groups[BEDROOM_GROUP_ID] == previous_bedroom
    assert coordinator.data.devices == previous_devices
    assert coordinator._group_push_seq[LIVING_ROOM_GROUP_ID] == previous_seq + 1
    assert coordinator.last_update_success is False
    assert coordinator.group_was_restored_by_push(LIVING_ROOM_GROUP_ID)
    _assert_living_fan_shows_push(hass)

    bedroom_fan = hass.states.get("fan.bedroom")
    assert bedroom_fan is not None
    assert bedroom_fan.state == STATE_UNAVAILABLE
    _assert_unit_diagnostics_unavailable(hass)
    restore_polls()


async def test_later_known_group_push_updates_restored_fan(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
    sample_remote: RemoteControl,
) -> None:
    """Test a later known-group push updates the fan restored after failure."""
    restore_polls = await _fail_latest_poll(hass, mock_config_entry, mock_ivent_client)
    coordinator = mock_config_entry.runtime_data

    _push_group_state(
        mock_ivent_client,
        LIVING_ROOM_GROUP_ID,
        _living_push_remote(sample_remote),
    )
    await hass.async_block_till_done()
    _assert_living_fan_shows_push(hass)

    _push_group_state(
        mock_ivent_client,
        LIVING_ROOM_GROUP_ID,
        sample_remote.with_speed(FanSpeed.LOW),
    )
    await hass.async_block_till_done()

    living_fan = hass.states.get("fan.living_room")
    assert living_fan is not None
    assert living_fan.state == STATE_ON
    assert living_fan.attributes[ATTR_PERCENTAGE] == 33
    assert coordinator.data.groups[LIVING_ROOM_GROUP_ID].remote.speed == FanSpeed.LOW
    assert coordinator.last_update_success is False
    _assert_unit_diagnostics_unavailable(hass)
    restore_polls()


async def test_second_group_push_restores_that_group(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
    sample_groups: list[Group],
    sample_remote: RemoteControl,
) -> None:
    """Test a later push for a second known group restores that group's fan."""
    restore_polls = await _fail_latest_poll(hass, mock_config_entry, mock_ivent_client)
    coordinator = mock_config_entry.runtime_data

    _push_group_state(
        mock_ivent_client,
        LIVING_ROOM_GROUP_ID,
        _living_push_remote(sample_remote),
    )
    await hass.async_block_till_done()
    bedroom_fan = hass.states.get("fan.bedroom")
    assert bedroom_fan is not None
    assert bedroom_fan.state == STATE_UNAVAILABLE

    bedroom_remote = sample_groups[1].remote.with_speed(FanSpeed.HIGH)
    _push_group_state(mock_ivent_client, BEDROOM_GROUP_ID, bedroom_remote)
    await hass.async_block_till_done()

    _assert_living_fan_shows_push(hass)
    bedroom_fan = hass.states.get("fan.bedroom")
    assert bedroom_fan is not None
    assert bedroom_fan.state == STATE_ON
    assert bedroom_fan.attributes[ATTR_PERCENTAGE] == 100
    assert coordinator.data.groups[BEDROOM_GROUP_ID].remote == bedroom_remote
    assert coordinator.last_update_success is False
    _assert_unit_diagnostics_unavailable(hass)
    restore_polls()


async def test_unknown_group_push_after_failed_poll_is_not_stored(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
    sample_remote: RemoteControl,
) -> None:
    """Test an unknown-group push after a failed poll is not stored or refreshed."""
    restore_polls = await _fail_latest_poll(hass, mock_config_entry, mock_ivent_client)
    coordinator = mock_config_entry.runtime_data
    previous_groups = dict(coordinator.data.groups)
    group_reads = mock_ivent_client.get_groups.await_count
    with patch.object(
        coordinator,
        "async_request_refresh",
        wraps=coordinator.async_request_refresh,
    ) as request_refresh:
        _push_group_state(mock_ivent_client, KITCHEN_GROUP_ID, sample_remote)
        await hass.async_block_till_done()

    request_refresh.assert_not_called()
    assert mock_ivent_client.get_groups.await_count == group_reads
    assert KITCHEN_GROUP_ID not in coordinator.data.groups
    assert coordinator.data.groups == previous_groups
    assert hass.states.get("fan.kitchen") is None
    assert coordinator.last_update_success is False
    _assert_all_entities_unavailable(hass)
    restore_polls()


async def test_successful_command_updates_restored_fan(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
    sample_remote: RemoteControl,
) -> None:
    """Test a successful command updates a fan restored after a failed poll."""
    restore_polls = await _fail_latest_poll(hass, mock_config_entry, mock_ivent_client)
    coordinator = mock_config_entry.runtime_data
    _push_group_state(
        mock_ivent_client,
        LIVING_ROOM_GROUP_ID,
        _living_push_remote(sample_remote),
    )
    await hass.async_block_till_done()

    with patch.object(
        coordinator,
        "async_set_updated_data",
        wraps=coordinator.async_set_updated_data,
    ) as set_updated:
        await hass.services.async_call(
            FAN_DOMAIN,
            SERVICE_SET_PERCENTAGE,
            {ATTR_ENTITY_ID: "fan.living_room", ATTR_PERCENTAGE: 33},
            blocking=True,
        )
        await hass.async_block_till_done()

    set_updated.assert_not_called()
    mock_ivent_client.modify_group.send.assert_awaited()
    living_fan = hass.states.get("fan.living_room")
    assert living_fan is not None
    assert living_fan.state == STATE_ON
    assert living_fan.attributes[ATTR_PERCENTAGE] == 33
    assert coordinator.data.groups[LIVING_ROOM_GROUP_ID].remote.speed == FanSpeed.LOW
    bedroom_fan = hass.states.get("fan.bedroom")
    assert bedroom_fan is not None
    assert bedroom_fan.state == STATE_UNAVAILABLE
    _assert_unit_diagnostics_unavailable(hass)
    assert coordinator.last_update_success is False
    restore_polls()


async def test_unavailable_fan_does_not_receive_command(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
    sample_remote: RemoteControl,
) -> None:
    """Test a fan that received no push stays unavailable and ignores commands."""
    restore_polls = await _fail_latest_poll(hass, mock_config_entry, mock_ivent_client)
    coordinator = mock_config_entry.runtime_data
    previous_bedroom = coordinator.data.groups[BEDROOM_GROUP_ID]
    _push_group_state(
        mock_ivent_client,
        LIVING_ROOM_GROUP_ID,
        _living_push_remote(sample_remote),
    )
    await hass.async_block_till_done()

    await hass.services.async_call(
        FAN_DOMAIN,
        SERVICE_TURN_OFF,
        {ATTR_ENTITY_ID: "fan.bedroom"},
        blocking=True,
    )
    await hass.async_block_till_done()

    mock_ivent_client.modify_group.send.assert_not_awaited()
    bedroom_fan = hass.states.get("fan.bedroom")
    assert bedroom_fan is not None
    assert bedroom_fan.state == STATE_UNAVAILABLE
    assert coordinator.data.groups[BEDROOM_GROUP_ID] == previous_bedroom
    assert coordinator.last_update_success is False
    restore_polls()


async def test_failed_command_keeps_restored_fan_remote(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
    sample_remote: RemoteControl,
) -> None:
    """Test a failed command leaves the restored fan showing the pushed remote."""
    restore_polls = await _fail_latest_poll(hass, mock_config_entry, mock_ivent_client)
    coordinator = mock_config_entry.runtime_data
    pushed_remote = _living_push_remote(sample_remote)
    _push_group_state(mock_ivent_client, LIVING_ROOM_GROUP_ID, pushed_remote)
    await hass.async_block_till_done()

    mock_ivent_client.modify_group.send.side_effect = IVentTimeoutError("timed out")
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            FAN_DOMAIN,
            SERVICE_SET_PERCENTAGE,
            {ATTR_ENTITY_ID: "fan.living_room", ATTR_PERCENTAGE: 33},
            blocking=True,
        )
    await hass.async_block_till_done()

    _assert_living_fan_shows_push(hass)
    assert coordinator.data.groups[LIVING_ROOM_GROUP_ID].remote == pushed_remote
    assert coordinator.last_update_success is False
    restore_polls()


async def test_push_during_restored_fan_write_keeps_pushed_remote(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
    sample_remote: RemoteControl,
) -> None:
    """Test a push that arrives during a restored-fan write is not replaced."""
    restore_polls = await _fail_latest_poll(hass, mock_config_entry, mock_ivent_client)
    coordinator = mock_config_entry.runtime_data
    _push_group_state(
        mock_ivent_client,
        LIVING_ROOM_GROUP_ID,
        _living_push_remote(sample_remote),
    )
    await hass.async_block_till_done()

    pushed_during_write = replace(
        _living_push_remote(sample_remote),
        work_mode_changed_at=1700000123,
    )

    async def _set_and_push(group_id: int, remote: RemoteControl) -> None:
        _ = remote
        _push_group_state(mock_ivent_client, group_id, pushed_during_write)

    mock_ivent_client.modify_group.send.side_effect = _set_and_push

    await hass.services.async_call(
        FAN_DOMAIN,
        SERVICE_SET_PERCENTAGE,
        {ATTR_ENTITY_ID: "fan.living_room", ATTR_PERCENTAGE: 33},
        blocking=True,
    )
    await hass.async_block_till_done()

    assert coordinator.data.groups[LIVING_ROOM_GROUP_ID].remote == pushed_during_write
    _assert_living_fan_shows_push(hass)
    assert coordinator.last_update_success is False
    restore_polls()


async def test_later_failed_poll_keeps_restored_fan_and_rediscovers(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
    sample_remote: RemoteControl,
) -> None:
    """Test a later failed poll keeps the restored fan available and rediscovers."""
    restore_polls = await _fail_latest_poll(hass, mock_config_entry, mock_ivent_client)
    coordinator = mock_config_entry.runtime_data
    pushed_remote = _living_push_remote(sample_remote)
    _push_group_state(mock_ivent_client, LIVING_ROOM_GROUP_ID, pushed_remote)
    await hass.async_block_till_done()
    discover_count = mock_ivent_client.discover.await_count

    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert coordinator.last_update_success is False
    assert coordinator.data.groups[LIVING_ROOM_GROUP_ID].remote == pushed_remote
    assert mock_ivent_client.discover.await_count == discover_count + 1
    _assert_living_fan_shows_push(hass)
    bedroom_fan = hass.states.get("fan.bedroom")
    assert bedroom_fan is not None
    assert bedroom_fan.state == STATE_UNAVAILABLE
    _assert_unit_diagnostics_unavailable(hass)
    restore_polls()


async def test_later_successful_poll_publishes_master_group_list(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
    sample_groups: list[Group],
    sample_remote: RemoteControl,
) -> None:
    """Test a later successful poll publishes the master group list."""
    restore_polls = await _fail_latest_poll(hass, mock_config_entry, mock_ivent_client)
    coordinator = mock_config_entry.runtime_data
    _push_group_state(
        mock_ivent_client,
        LIVING_ROOM_GROUP_ID,
        _living_push_remote(sample_remote),
    )
    await hass.async_block_till_done()
    _assert_living_fan_shows_push(hass)
    bedroom_fan = hass.states.get("fan.bedroom")
    assert bedroom_fan is not None
    assert bedroom_fan.state == STATE_UNAVAILABLE
    _assert_unit_diagnostics_unavailable(hass)

    restore_polls()
    mock_ivent_client.get_groups.return_value = [
        replace(sample_groups[0], remote=sample_remote.with_speed(FanSpeed.LOW)),
        sample_groups[1],
    ]
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert coordinator.last_update_success is True
    living_fan = hass.states.get("fan.living_room")
    bedroom_fan = hass.states.get("fan.bedroom")
    rssi_state = hass.states.get(UNIT_RSSI_ENTITY)
    alive_state = hass.states.get(UNIT_ALIVE_ENTITY)
    assert living_fan is not None
    assert living_fan.state == STATE_ON
    assert living_fan.attributes[ATTR_PERCENTAGE] == 33
    assert bedroom_fan is not None
    assert bedroom_fan.state == STATE_ON
    assert rssi_state is not None
    assert rssi_state.state != STATE_UNAVAILABLE
    assert alive_state is not None
    assert alive_state.state != STATE_UNAVAILABLE
    assert coordinator.data.groups[LIVING_ROOM_GROUP_ID].remote.speed == FanSpeed.LOW
    assert not coordinator.group_was_restored_by_push(LIVING_ROOM_GROUP_ID)


async def test_later_successful_poll_discovers_group_from_unknown_push(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
    sample_groups: list[Group],
    sample_devices: list[Device],
    sample_remote: RemoteControl,
) -> None:
    """Test a later successful poll adds a group named by an earlier unknown push."""
    restore_polls = await _fail_latest_poll(hass, mock_config_entry, mock_ivent_client)
    coordinator = mock_config_entry.runtime_data
    _push_group_state(mock_ivent_client, KITCHEN_GROUP_ID, sample_remote)
    await hass.async_block_till_done()
    assert KITCHEN_GROUP_ID not in coordinator.data.groups
    assert hass.states.get("fan.kitchen") is None
    _assert_all_entities_unavailable(hass)

    restore_polls()
    kitchen_group = Group(
        id=KITCHEN_GROUP_ID,
        name="Kitchen",
        remote=sample_remote,
    )
    kitchen_unit = replace(
        sample_devices[0],
        mac="02:00:00:00:00:04",
        group_id=KITCHEN_GROUP_ID,
        rssi=-44,
        name="Kitchen Unit 1",
        ip="192.0.2.13",
    )
    mock_ivent_client.get_groups.return_value = [*sample_groups, kitchen_group]
    mock_ivent_client.get_devices.return_value = [*sample_devices, kitchen_unit]

    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert coordinator.last_update_success is True
    assert KITCHEN_GROUP_ID in coordinator.data.groups
    kitchen_fan = hass.states.get("fan.kitchen")
    living_fan = hass.states.get("fan.living_room")
    bedroom_fan = hass.states.get("fan.bedroom")
    rssi_state = hass.states.get(UNIT_RSSI_ENTITY)
    assert kitchen_fan is not None
    assert kitchen_fan.state == STATE_ON
    assert living_fan is not None
    assert living_fan.state == STATE_ON
    assert bedroom_fan is not None
    assert bedroom_fan.state == STATE_ON
    assert rssi_state is not None
    assert rssi_state.state != STATE_UNAVAILABLE
