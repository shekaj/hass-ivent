"""Tests for keeping GroupState pushes after a failed poll."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from unittest.mock import MagicMock, patch

from homeassistant.components.fan import ATTR_PERCENTAGE
from homeassistant.const import STATE_ON, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from pytest_homeassistant.common import MockConfigEntry

from pyivent import (
    Device,
    FanSpeed,
    Group,
    GroupStateUpdate,
    IVentTimeoutError,
    RemoteControl,
)

from .conftest import TEST_LOCATION_ID

LIVING_ROOM_GROUP_ID = 0x11223344
BEDROOM_GROUP_ID = 0x55667788
KITCHEN_GROUP_ID = 0xAABBCCDD
UNIT_RSSI_ENTITY = "sensor.living_room_living_room_unit_1_signal_strength"
UNIT_ALIVE_ENTITY = "binary_sensor.living_room_living_room_unit_1_connectivity"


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


def _assert_entities_unavailable(hass: HomeAssistant) -> None:
    """Assert fan and unit diagnostic entities are unavailable."""
    living_fan = hass.states.get("fan.living_room")
    rssi_state = hass.states.get(UNIT_RSSI_ENTITY)
    alive_state = hass.states.get(UNIT_ALIVE_ENTITY)
    assert living_fan is not None
    assert living_fan.state == STATE_UNAVAILABLE
    assert rssi_state is not None
    assert rssi_state.state == STATE_UNAVAILABLE
    assert alive_state is not None
    assert alive_state.state == STATE_UNAVAILABLE


async def test_known_group_push_after_failed_poll_is_stored_without_publish(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
    sample_remote: RemoteControl,
) -> None:
    """Test a known-group push after a failed poll is stored and not published."""
    await _load_entry(hass, mock_config_entry)
    coordinator = mock_config_entry.runtime_data
    restore_polls = _fail_polls(mock_ivent_client)

    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert coordinator.last_update_success is False
    assert mock_ivent_client.group_state_callbacks
    _assert_entities_unavailable(hass)
    assert coordinator.data.groups[LIVING_ROOM_GROUP_ID].remote.speed == FanSpeed.LOW

    previous_devices = dict(coordinator.data.devices)
    previous_bedroom = coordinator.data.groups[BEDROOM_GROUP_ID]
    previous_seq = coordinator._group_push_seq.get(LIVING_ROOM_GROUP_ID, 0)
    fan_before = hass.states.get("fan.living_room")
    assert fan_before is not None

    high_remote = sample_remote.with_speed(FanSpeed.HIGH)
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
        _push_group_state(mock_ivent_client, LIVING_ROOM_GROUP_ID, high_remote)
        await hass.async_block_till_done()

    set_updated.assert_not_called()
    update_listeners.assert_not_called()
    assert coordinator.data.groups[LIVING_ROOM_GROUP_ID].remote.speed == FanSpeed.HIGH
    assert coordinator.data.groups[BEDROOM_GROUP_ID] == previous_bedroom
    assert coordinator.data.devices == previous_devices
    assert coordinator._group_push_seq[LIVING_ROOM_GROUP_ID] == previous_seq + 1
    assert coordinator.last_update_success is False
    _assert_entities_unavailable(hass)

    fan_after = hass.states.get("fan.living_room")
    assert fan_after is not None
    assert fan_after.state == fan_before.state
    assert fan_after.last_updated == fan_before.last_updated
    restore_polls()


async def test_later_known_group_push_replaces_stored_remote(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
    sample_remote: RemoteControl,
) -> None:
    """Test a later known-group push replaces the remote stored after failure."""
    await _load_entry(hass, mock_config_entry)
    coordinator = mock_config_entry.runtime_data
    restore_polls = _fail_polls(mock_ivent_client)

    await coordinator.async_refresh()
    await hass.async_block_till_done()

    _push_group_state(
        mock_ivent_client,
        LIVING_ROOM_GROUP_ID,
        sample_remote.with_speed(FanSpeed.HIGH),
    )
    assert coordinator.data.groups[LIVING_ROOM_GROUP_ID].remote.speed == FanSpeed.HIGH

    _push_group_state(
        mock_ivent_client,
        LIVING_ROOM_GROUP_ID,
        sample_remote.with_speed(FanSpeed.LOW),
    )
    await hass.async_block_till_done()

    assert coordinator.data.groups[LIVING_ROOM_GROUP_ID].remote.speed == FanSpeed.LOW
    assert coordinator.last_update_success is False
    _assert_entities_unavailable(hass)
    restore_polls()


async def test_unknown_group_push_after_failed_poll_is_not_stored(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
    sample_remote: RemoteControl,
) -> None:
    """Test an unknown-group push after a failed poll is not stored or refreshed."""
    await _load_entry(hass, mock_config_entry)
    coordinator = mock_config_entry.runtime_data
    restore_polls = _fail_polls(mock_ivent_client)

    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert mock_ivent_client.group_state_callbacks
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
    _assert_entities_unavailable(hass)
    restore_polls()


async def test_later_failed_poll_keeps_stored_push_and_rediscovers(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
    sample_remote: RemoteControl,
) -> None:
    """Test a later failed poll keeps the stored remote and rediscovers."""
    await _load_entry(hass, mock_config_entry)
    coordinator = mock_config_entry.runtime_data
    restore_polls = _fail_polls(mock_ivent_client)

    await coordinator.async_refresh()
    _push_group_state(
        mock_ivent_client,
        LIVING_ROOM_GROUP_ID,
        sample_remote.with_speed(FanSpeed.HIGH),
    )
    discover_count = mock_ivent_client.discover.await_count

    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert coordinator.last_update_success is False
    assert coordinator.data.groups[LIVING_ROOM_GROUP_ID].remote.speed == FanSpeed.HIGH
    assert mock_ivent_client.discover.await_count == discover_count + 1
    _assert_entities_unavailable(hass)
    restore_polls()


async def test_later_successful_poll_publishes_master_group_list(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
    sample_groups: list[Group],
    sample_remote: RemoteControl,
) -> None:
    """Test a later successful poll publishes the master group list."""
    await _load_entry(hass, mock_config_entry)
    coordinator = mock_config_entry.runtime_data
    restore_polls = _fail_polls(mock_ivent_client)

    await coordinator.async_refresh()
    await hass.async_block_till_done()
    _push_group_state(
        mock_ivent_client,
        LIVING_ROOM_GROUP_ID,
        sample_remote.with_speed(FanSpeed.HIGH),
    )
    _assert_entities_unavailable(hass)

    restore_polls()
    mock_ivent_client.get_groups.return_value = [
        replace(sample_groups[0], remote=sample_remote.with_speed(FanSpeed.LOW)),
        sample_groups[1],
    ]
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert coordinator.last_update_success is True
    living_fan = hass.states.get("fan.living_room")
    rssi_state = hass.states.get(UNIT_RSSI_ENTITY)
    assert living_fan is not None
    assert living_fan.state == STATE_ON
    assert living_fan.attributes[ATTR_PERCENTAGE] == 33
    assert rssi_state is not None
    assert rssi_state.state != STATE_UNAVAILABLE
    assert coordinator.data.groups[LIVING_ROOM_GROUP_ID].remote.speed == FanSpeed.LOW


async def test_later_successful_poll_discovers_group_from_unknown_push(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
    sample_groups: list[Group],
    sample_devices: list[Device],
    sample_remote: RemoteControl,
) -> None:
    """Test a later successful poll adds a group named by an earlier unknown push."""
    await _load_entry(hass, mock_config_entry)
    coordinator = mock_config_entry.runtime_data
    restore_polls = _fail_polls(mock_ivent_client)

    await coordinator.async_refresh()
    _push_group_state(mock_ivent_client, KITCHEN_GROUP_ID, sample_remote)
    await hass.async_block_till_done()
    assert KITCHEN_GROUP_ID not in coordinator.data.groups
    assert hass.states.get("fan.kitchen") is None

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
    assert kitchen_fan is not None
    assert kitchen_fan.state == STATE_ON
    assert living_fan is not None
    assert living_fan.state == STATE_ON
