"""Tests for master rediscovery after a failed poll."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
import pytest
from pytest_homeassistant.common import MockConfigEntry

from pyivent import Hello, IVentTimeoutError, RemoteControl

from .conftest import TEST_LOCATION_ID, TEST_MASTER_IP, TEST_MASTER_MAC

NEW_MASTER_IP = "192.0.2.40"
NEW_MASTER_MAC = "02:00:00:00:00:99"
LIVING_ROOM_GROUP_ID = 0x11223344


def _hello(ip: str, mac: str) -> Hello:
    """Return a Hello for the test location."""
    return Hello(
        location_id=TEST_LOCATION_ID,
        mac=mac,
        ip=ip,
        stamp=1700000000,
    )


def _bind_reachable_master(
    client: MagicMock,
    master: dict[str, str],
) -> None:
    """Make RPCs succeed only while the client cache matches the reachable master."""

    def _require_reachable() -> None:
        if client.master_ip != master["ip"] or client.master_mac != master["mac"]:
            raise IVentTimeoutError("timed out")

    async def _discover() -> Hello:
        client.master_ip = master["ip"]
        client.master_mac = master["mac"]
        return _hello(master["ip"], master["mac"])

    original_groups = client.get_groups.side_effect
    original_devices = client.get_devices.side_effect

    async def _groups(*args: object, **kwargs: object) -> list[Any]:
        _require_reachable()
        groups = await original_groups(*args, **kwargs)
        return list(groups)

    async def _devices(*args: object, **kwargs: object) -> list[Any]:
        _require_reachable()
        devices = await original_devices(*args, **kwargs)
        return list(devices)

    async def _write(*_args: object, **_kwargs: object) -> None:
        _require_reachable()

    client.discover.side_effect = _discover
    client.get_groups.side_effect = _groups
    client.get_devices.side_effect = _devices
    client.modify_group.send.side_effect = _write


async def _load_entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Load the mock config entry."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()


async def test_failed_poll_rediscover_caches_new_master_address(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
) -> None:
    """Test a failed poll rediscovers and caches a changed master address."""
    await _load_entry(hass, mock_config_entry)
    coordinator = mock_config_entry.runtime_data
    master = {"ip": TEST_MASTER_IP, "mac": TEST_MASTER_MAC}
    _bind_reachable_master(mock_ivent_client, master)

    group_reads_before = mock_ivent_client.get_groups.await_count
    master["ip"] = NEW_MASTER_IP

    await coordinator.async_refresh()

    assert coordinator.last_update_success is False
    assert mock_ivent_client.discover.await_count == 2
    assert mock_ivent_client.master_ip == NEW_MASTER_IP
    assert mock_ivent_client.master_mac == TEST_MASTER_MAC
    assert mock_ivent_client.get_groups.await_count == group_reads_before + 1


async def test_later_poll_and_write_use_rediscovered_address(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
    sample_remote: RemoteControl,
) -> None:
    """Test later polls and writes use the address cached by rediscovery."""
    await _load_entry(hass, mock_config_entry)
    coordinator = mock_config_entry.runtime_data
    master = {"ip": TEST_MASTER_IP, "mac": TEST_MASTER_MAC}
    _bind_reachable_master(mock_ivent_client, master)
    master["ip"] = NEW_MASTER_IP

    await coordinator.async_refresh()
    failed = coordinator.last_update_success
    assert failed is False
    assert mock_ivent_client.master_ip == NEW_MASTER_IP

    await coordinator.async_refresh()
    assert coordinator.last_update_success
    assert mock_ivent_client.master_ip == NEW_MASTER_IP

    await coordinator.async_set_group_remote(LIVING_ROOM_GROUP_ID, sample_remote)
    mock_ivent_client.modify_group.send.assert_awaited()
    assert mock_ivent_client.master_ip == NEW_MASTER_IP


async def test_rediscovery_caches_replacement_master_identity(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
    sample_remote: RemoteControl,
) -> None:
    """Test rediscovery caches a different master MAC for the same location."""
    await _load_entry(hass, mock_config_entry)
    coordinator = mock_config_entry.runtime_data
    master = {"ip": TEST_MASTER_IP, "mac": TEST_MASTER_MAC}
    _bind_reachable_master(mock_ivent_client, master)
    master["ip"] = NEW_MASTER_IP
    master["mac"] = NEW_MASTER_MAC

    await coordinator.async_refresh()
    assert mock_ivent_client.master_ip == NEW_MASTER_IP
    assert mock_ivent_client.master_mac == NEW_MASTER_MAC

    await coordinator.async_refresh()
    assert coordinator.last_update_success

    await coordinator.async_set_group_remote(LIVING_ROOM_GROUP_ID, sample_remote)
    mock_ivent_client.modify_group.send.assert_awaited()
    assert mock_ivent_client.master_mac == NEW_MASTER_MAC


async def test_failed_rediscovery_keeps_poll_failure_and_retries_next_poll(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
) -> None:
    """Test failed rediscovery keeps the poll failure and tries again next poll."""
    await _load_entry(hass, mock_config_entry)
    coordinator = mock_config_entry.runtime_data
    previous_groups = dict(coordinator.data.groups)
    previous_devices = dict(coordinator.data.devices)

    mock_ivent_client.get_groups.side_effect = IVentTimeoutError("timed out")
    mock_ivent_client.discover.side_effect = IVentTimeoutError("timed out")

    await coordinator.async_refresh()

    assert coordinator.last_update_success is False
    assert mock_ivent_client.discover.await_count == 2
    assert coordinator.data.groups == previous_groups
    assert coordinator.data.devices == previous_devices
    fan_state = hass.states.get("fan.living_room")
    rssi_state = hass.states.get(
        "sensor.living_room_living_room_unit_1_signal_strength"
    )
    assert fan_state is not None
    assert fan_state.state == STATE_UNAVAILABLE
    assert rssi_state is not None
    assert rssi_state.state == STATE_UNAVAILABLE

    await coordinator.async_refresh()

    assert coordinator.last_update_success is False
    assert mock_ivent_client.discover.await_count == 3
    assert coordinator.data.groups == previous_groups


async def test_failed_first_refresh_rediscovers_and_setup_still_fails(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
) -> None:
    """Test a failed first refresh rediscovers, then setup still fails closed."""
    mock_ivent_client.get_groups.side_effect = IVentTimeoutError("timed out")
    mock_config_entry.add_to_hass(hass)

    assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert mock_ivent_client.discover.await_count == 2
    mock_ivent_client.close.assert_awaited()
    mock_ivent_client.udp_socket.close.assert_called()


async def test_write_timeout_does_not_rediscover(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
    sample_remote: RemoteControl,
) -> None:
    """Test a write timeout does not run discovery again."""
    await _load_entry(hass, mock_config_entry)
    coordinator = mock_config_entry.runtime_data
    mock_ivent_client.modify_group.send.side_effect = IVentTimeoutError("timed out")

    with pytest.raises(HomeAssistantError) as exc_info:
        await coordinator.async_set_group_remote(LIVING_ROOM_GROUP_ID, sample_remote)

    assert exc_info.value.translation_key == "command_timeout"
    mock_ivent_client.discover.assert_awaited_once()
    fan_state = hass.states.get("fan.living_room")
    assert fan_state is not None
    assert fan_state.state != STATE_UNAVAILABLE
