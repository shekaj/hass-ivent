"""Tests for paged group and unit list reads."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.update_coordinator import UpdateFailed
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.ivent.const import DOMAIN, LIST_PAGE_LIMIT
from custom_components.ivent.coordinator import async_fetch_paged_list
from pyivent import (
    Device,
    FirmwareVersion,
    Group,
    IVentTimeoutError,
    RemoteControl,
)

from .conftest import TEST_LOCATION_ID


def _groups(count: int, remote: RemoteControl) -> list[Group]:
    """Return count uniquely named groups."""
    return [
        Group(id=0x1000 + index, name=f"Zone {index:02d}", remote=remote)
        for index in range(count)
    ]


def _devices(count: int, group_id: int) -> list[Device]:
    """Return count units that belong to one group."""
    return [
        Device(
            mac=f"02:00:00:01:00:{index:02x}",
            group_id=group_id,
            rssi=-50,
            alive=True,
            reverse_flow=False,
            name=f"Unit {index:02d}",
            firmware_version=FirmwareVersion.from_int(123),
            ip=f"192.0.2.{index + 20}",
            status=0,
        )
        for index in range(count)
    ]


def _assert_page_limits(mock: AsyncMock) -> None:
    """Assert every recorded list call requested LIST_PAGE_LIMIT."""
    assert mock.await_count > 0
    for call in mock.await_args_list:
        assert call.kwargs["limit"] == LIST_PAGE_LIMIT
        assert call.kwargs["limit"] != 0


async def test_fetch_paged_list_reads_a_short_second_page() -> None:
    """Test the pager requests offset 16 and returns 17 items."""
    items = list(range(17))

    async def _page(*, offset: int, limit: int) -> list[int]:
        return items[offset : offset + limit]

    fetch = AsyncMock(side_effect=_page)

    result = await async_fetch_paged_list(fetch)

    assert result == items
    assert [call.kwargs["offset"] for call in fetch.await_args_list] == [0, 16]
    _assert_page_limits(fetch)


async def test_fetch_paged_list_reads_empty_page_after_full_page() -> None:
    """Test a list of exactly 16 items stops after the following empty page."""
    items = list(range(16))

    async def _page(*, offset: int, limit: int) -> list[int]:
        return items[offset : offset + limit]

    fetch = AsyncMock(side_effect=_page)

    result = await async_fetch_paged_list(fetch)

    assert result == items
    assert [call.kwargs["offset"] for call in fetch.await_args_list] == [0, 16]
    _assert_page_limits(fetch)


async def test_fetch_paged_list_empty_location_uses_positive_limit() -> None:
    """Test an empty first page ends the read and still requests limit 16."""
    fetch = AsyncMock(return_value=[])

    result = await async_fetch_paged_list(fetch)

    assert result == []
    fetch.assert_awaited_once_with(offset=0, limit=LIST_PAGE_LIMIT)
    _assert_page_limits(fetch)


async def test_setup_loads_seventeenth_group_fan(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
    sample_remote: RemoteControl,
) -> None:
    """Test a 17-group location creates a fan for the group past page one."""
    mock_ivent_client.get_groups.return_value = _groups(17, sample_remote)
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    coordinator = mock_config_entry.runtime_data
    assert len(coordinator.data.groups) == 17
    assert 0x1000 + 16 in coordinator.data.groups
    assert hass.states.get("fan.zone_16") is not None
    assert [
        call.kwargs["offset"] for call in mock_ivent_client.get_groups.await_args_list
    ] == [0, 16]
    _assert_page_limits(mock_ivent_client.get_groups)


async def test_unchanged_hash_refresh_pages_all_units(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
    sample_groups: list[Group],
) -> None:
    """Test an unchanged hash still returns every unit across two pages."""
    units = _devices(17, sample_groups[0].id)
    mock_ivent_client.get_devices.return_value = units
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    coordinator = mock_config_entry.runtime_data
    assert len(coordinator.data.devices) == 17
    group_reads = mock_ivent_client.get_groups.await_count

    await coordinator.async_refresh()

    assert mock_ivent_client.get_groups.await_count == group_reads
    assert len(coordinator.data.devices) == 17
    assert units[16].mac in coordinator.data.devices
    _assert_page_limits(mock_ivent_client.get_devices)


async def test_later_page_timeout_keeps_previous_snapshot(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
    sample_groups: list[Group],
) -> None:
    """Test a later unit page timeout fails the refresh and keeps the snapshot."""
    units = _devices(17, sample_groups[0].id)
    mock_ivent_client.get_devices.return_value = units
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    coordinator = mock_config_entry.runtime_data
    previous_devices = dict(coordinator.data.devices)

    async def _fail_second_page(
        *_args: object,
        offset: int = 0,
        limit: int = LIST_PAGE_LIMIT,
    ) -> list[Device]:
        if offset == 0:
            return units[:limit]
        raise IVentTimeoutError("timed out")

    mock_ivent_client.get_devices.side_effect = _fail_second_page

    with pytest.raises(UpdateFailed):
        await coordinator._async_update_data()

    await coordinator.async_refresh()
    assert coordinator.last_update_success is False
    assert coordinator.data.devices == previous_devices


async def test_failed_paged_refresh_keeps_registry_units(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
    sample_groups: list[Group],
) -> None:
    """Test registry cleanup does not run when a later unit page times out."""
    units = _devices(17, sample_groups[0].id)
    mock_ivent_client.get_devices.return_value = units
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    device_registry = dr.async_get(hass)
    entry_id = mock_config_entry.entry_id
    mock_ivent_client.get_network_hash.return_value = 0x99999999

    async def _fail_second_page(
        *_args: object,
        offset: int = 0,
        limit: int = LIST_PAGE_LIMIT,
    ) -> list[Device]:
        if offset == 0:
            return units[:limit]
        raise IVentTimeoutError("timed out")

    mock_ivent_client.get_devices.side_effect = _fail_second_page
    await mock_config_entry.runtime_data.async_refresh()
    await hass.async_block_till_done()

    for unit in units:
        assert (
            device_registry.async_get_child_device_by_identifier(
                (DOMAIN, unit.mac),
                entry_id,
            )
            is not None
        )


async def test_first_refresh_timeout_on_later_page_retries_setup(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
    sample_groups: list[Group],
) -> None:
    """Test setup retries when the first refresh cannot finish the unit list."""
    units = _devices(17, sample_groups[0].id)

    async def _fail_second_page(
        *_args: object,
        offset: int = 0,
        limit: int = LIST_PAGE_LIMIT,
    ) -> list[Device]:
        if offset == 0:
            return units[:limit]
        raise IVentTimeoutError("timed out")

    mock_ivent_client.get_devices.side_effect = _fail_second_page
    mock_config_entry.add_to_hass(hass)

    assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert getattr(mock_config_entry, "runtime_data", None) is None
    device_registry = dr.async_get(hass)
    assert [
        device
        for device in device_registry.devices
        if device.config_entry_id == mock_config_entry.entry_id
    ] == []
    mock_ivent_client.close.assert_awaited()


async def test_complete_paged_refresh_removes_missing_group(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
    sample_groups: list[Group],
    sample_devices: list[Device],
) -> None:
    """Test a later complete paged refresh removes a group missing from the snapshot."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    mock_ivent_client.get_network_hash.return_value = 0x66666666
    mock_ivent_client.get_groups.return_value = [sample_groups[0]]
    mock_ivent_client.get_devices.return_value = sample_devices[:2]

    await mock_config_entry.runtime_data.async_refresh()
    await hass.async_block_till_done()

    device_registry = dr.async_get(hass)
    entry_id = mock_config_entry.entry_id
    assert (
        device_registry.async_get_device_by_identifier(
            (DOMAIN, f"{TEST_LOCATION_ID}_group_{sample_groups[1].id}"),
            entry_id,
        )
        is None
    )
    assert hass.states.get("fan.bedroom") is None
    living_fan = hass.states.get("fan.living_room")
    assert living_fan is not None
    assert (
        device_registry.async_get_device_by_identifier(
            (DOMAIN, f"{TEST_LOCATION_ID}_group_{sample_groups[0].id}"),
            entry_id,
        )
        is not None
    )
