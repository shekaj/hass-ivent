"""Tests for i-Vent integration lifecycle and coordinator."""

from __future__ import annotations

from unittest.mock import MagicMock

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from pytest_homeassistant.common import MockConfigEntry

from pyivent import FanSpeed, GroupStateUpdate, IVentTimeoutError, RemoteControl


async def test_setup_and_unload_entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
) -> None:
    """Test setting up and unloading a config entry."""
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    mock_ivent_client.start.assert_awaited_once()
    mock_ivent_client.discover.assert_awaited_once()
    mock_ivent_client.get_groups.assert_awaited_once()
    mock_ivent_client.get_devices.assert_awaited_once()
    mock_ivent_client.on_group_state.assert_called_once()

    coordinator = mock_config_entry.runtime_data
    assert 0x11223344 in coordinator.data.groups
    assert 0x55667788 in coordinator.data.groups
    assert "02:00:00:00:00:02" in coordinator.data.devices

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entry = hass.config_entries.async_get_entry(mock_config_entry.entry_id)
    assert entry is not None
    assert entry.state is ConfigEntryState.NOT_LOADED
    mock_ivent_client.unsub_group_state_mock.assert_called_once()
    mock_ivent_client.close.assert_awaited_once()


async def test_setup_entry_not_ready_on_timeout(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
) -> None:
    """Test setup retries when the location times out during first refresh."""
    mock_ivent_client.get_groups.side_effect = IVentTimeoutError("timed out")
    mock_config_entry.add_to_hass(hass)

    assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    mock_ivent_client.close.assert_awaited_once()


async def test_group_state_push_updates_coordinator(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
    sample_remote: RemoteControl,
) -> None:
    """Test unsolicited GroupState pushes immediately update coordinator data."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    coordinator = mock_config_entry.runtime_data
    assert coordinator.data.groups[0x11223344].remote.speed == FanSpeed.LOW

    updated_remote = sample_remote.with_speed(FanSpeed.HIGH)
    update = GroupStateUpdate(
        location_id=mock_ivent_client.location_id,
        group_id=0x11223344,
        remote=updated_remote,
    )
    for cb in mock_ivent_client.group_state_callbacks:
        cb(update)

    assert coordinator.data.groups[0x11223344].remote.speed == FanSpeed.HIGH


async def test_coordinator_skips_groups_when_hash_unchanged(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
) -> None:
    """Test hash skip avoids group reads; devices still refresh every poll."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    coordinator = mock_config_entry.runtime_data
    assert mock_ivent_client.get_groups.await_count == 1
    assert mock_ivent_client.get_devices.await_count == 1

    # Unchanged hash -> devices refresh, groups do not
    await coordinator.async_refresh()
    assert mock_ivent_client.get_groups.await_count == 1
    assert mock_ivent_client.get_devices.await_count == 2
    mock_ivent_client.discover.assert_awaited_once()

    # Changed hash -> refetches groups and devices
    mock_ivent_client.get_network_hash.return_value = 0x12345678
    await coordinator.async_refresh()
    assert mock_ivent_client.get_groups.await_count == 2
    assert mock_ivent_client.get_devices.await_count == 3
    assert coordinator.data.network_hash == 0x12345678
