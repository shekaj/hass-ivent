"""Tests for i-Vent integration lifecycle and coordinator."""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock, patch

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
import pytest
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
    mock_ivent_client.close.assert_not_awaited()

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
    mock_ivent_client.close.assert_awaited()
    mock_ivent_client.udp_socket.close.assert_called()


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
    mock_ivent_client.close.assert_awaited()
    mock_ivent_client.udp_socket.close.assert_called()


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


async def test_setup_discovery_timeout_closes_client(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
) -> None:
    """Test discovery timeout closes the started client and leaves setup unloaded."""

    async def _timeout() -> None:
        raise IVentTimeoutError("timed out")

    mock_ivent_client.discover.side_effect = _timeout
    mock_config_entry.add_to_hass(hass)

    assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    mock_ivent_client.close.assert_awaited()
    mock_ivent_client.udp_socket.close.assert_called()


async def test_setup_start_failure_closes_socket(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
) -> None:
    """Test a failed client start closes the bound socket."""
    mock_ivent_client.start.side_effect = OSError("start failed")
    mock_config_entry.add_to_hass(hass)

    assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    mock_ivent_client.close.assert_awaited()
    mock_ivent_client.udp_socket.close.assert_called()


async def test_setup_start_cancellation_closes_socket(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
) -> None:
    """Test cancelling setup during start closes the bound socket."""
    started = asyncio.Event()

    async def _hang_start() -> None:
        started.set()
        await asyncio.Future()

    mock_ivent_client.start.side_effect = _hang_start
    mock_config_entry.add_to_hass(hass)

    task = asyncio.create_task(
        hass.config_entries.async_setup(mock_config_entry.entry_id)
    )
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    mock_ivent_client.close.assert_awaited()
    mock_ivent_client.udp_socket.close.assert_called()


async def test_setup_cancellation_during_discovery_closes_client(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
) -> None:
    """Test cancelling setup during discovery closes the started client."""
    started = asyncio.Event()

    async def _hang_discover() -> None:
        started.set()
        await asyncio.Future()

    mock_ivent_client.discover.side_effect = _hang_discover
    mock_config_entry.add_to_hass(hass)

    task = asyncio.create_task(
        hass.config_entries.async_setup(mock_config_entry.entry_id)
    )
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await hass.async_block_till_done()

    assert mock_config_entry.state is not ConfigEntryState.LOADED
    mock_ivent_client.close.assert_awaited()
    mock_ivent_client.udp_socket.close.assert_called()


async def test_setup_cancellation_during_first_refresh_closes_client(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
) -> None:
    """Test cancelling setup during the first refresh closes the client."""
    started = asyncio.Event()

    async def _hang_refresh(*_args: object, **_kwargs: object) -> int:
        started.set()
        await asyncio.Future()
        return 0

    mock_ivent_client.get_network_hash.side_effect = _hang_refresh
    mock_config_entry.add_to_hass(hass)

    task = asyncio.create_task(
        hass.config_entries.async_setup(mock_config_entry.entry_id)
    )
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await hass.async_block_till_done()

    assert mock_config_entry.state is not ConfigEntryState.LOADED
    mock_ivent_client.close.assert_awaited()
    mock_ivent_client.udp_socket.close.assert_called()


async def test_setup_platform_forward_error_closes_client(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
) -> None:
    """Test a platform-forward error closes the client and unsubscribes pushes."""
    mock_config_entry.add_to_hass(hass)

    with patch.object(
        hass.config_entries,
        "async_forward_entry_setups",
        side_effect=RuntimeError("forward failed"),
    ):
        assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    mock_ivent_client.close.assert_awaited()
    mock_ivent_client.udp_socket.close.assert_called()
    mock_ivent_client.unsub_group_state_mock.assert_called_once()


async def test_setup_retry_starts_after_previous_client_closed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
) -> None:
    """Test a setup retry starts only after the previous client was closed."""
    original_groups = mock_ivent_client.get_groups.side_effect
    mock_ivent_client.get_groups.side_effect = IVentTimeoutError("timed out")
    mock_config_entry.add_to_hass(hass)

    assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    mock_ivent_client.close.assert_awaited()
    closed_after_failure = mock_ivent_client.close.await_count
    starts_after_failure = mock_ivent_client.start.await_count
    mock_config_entry.async_cancel_retry_setup()

    mock_ivent_client.get_groups.side_effect = original_groups
    await mock_config_entry.async_setup_locked(hass)
    await hass.async_block_till_done()

    retried = hass.config_entries.async_get_known_entry(mock_config_entry.entry_id)
    assert retried.state is ConfigEntryState.LOADED
    assert mock_ivent_client.start.await_count == starts_after_failure + 1
    assert mock_ivent_client.close.await_count == closed_after_failure


async def test_platform_setup_exception_keeps_loaded_client_open(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
) -> None:
    """Test a swallowed platform setup error leaves a loaded client open."""
    mock_config_entry.add_to_hass(hass)

    with patch(
        "custom_components.ivent.fan.async_setup_entry",
        side_effect=RuntimeError("fan setup failed"),
    ):
        setup_ok = await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert setup_ok
    assert mock_config_entry.state is ConfigEntryState.LOADED
    mock_ivent_client.close.assert_not_awaited()

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    mock_ivent_client.close.assert_awaited()
