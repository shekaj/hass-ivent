"""Tests for re-reading groups on every coordinator poll."""

from __future__ import annotations

from dataclasses import replace
from unittest.mock import AsyncMock, MagicMock

from homeassistant.components.fan import ATTR_PERCENTAGE
from homeassistant.const import STATE_ON
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.update_coordinator import UpdateFailed
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.ivent.const import DOMAIN, LIST_PAGE_LIMIT
from pyivent import (
    Device,
    FanSpeed,
    Group,
    IVentTimeoutError,
    RemoteControl,
)

from .conftest import TEST_LOCATION_ID

LIVING_ROOM_GROUP_ID = 0x11223344


def _groups(count: int, remote: RemoteControl) -> list[Group]:
    """Return count uniquely named groups."""
    return [
        Group(id=0x1000 + index, name=f"Zone {index:02d}", remote=remote)
        for index in range(count)
    ]


def _assert_page_limits(mock: AsyncMock) -> None:
    """Assert every recorded list call requested LIST_PAGE_LIMIT."""
    assert mock.await_count > 0
    for call in mock.await_args_list:
        assert call.kwargs["limit"] == LIST_PAGE_LIMIT
        assert call.kwargs["limit"] != 0


async def test_missed_push_is_corrected_by_next_poll(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
    sample_groups: list[Group],
    sample_remote: RemoteControl,
) -> None:
    """Test a missed GroupState push is repaired by the next group poll."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    living_fan = hass.states.get("fan.living_room")
    assert living_fan is not None
    assert living_fan.state == STATE_ON
    assert living_fan.attributes[ATTR_PERCENTAGE] == 33

    mock_ivent_client.get_groups.return_value = [
        replace(sample_groups[0], remote=sample_remote.with_speed(FanSpeed.HIGH)),
        sample_groups[1],
    ]
    group_reads = mock_ivent_client.get_groups.await_count

    await mock_config_entry.runtime_data.async_refresh()
    await hass.async_block_till_done()

    assert mock_ivent_client.get_groups.await_count > group_reads
    living_fan = hass.states.get("fan.living_room")
    assert living_fan is not None
    assert living_fan.attributes[ATTR_PERCENTAGE] == 100
    assert (
        mock_config_entry.runtime_data.data.groups[LIVING_ROOM_GROUP_ID].remote.speed
        == FanSpeed.HIGH
    )


async def test_later_poll_pages_seventeen_groups(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
    sample_remote: RemoteControl,
) -> None:
    """Test a later poll still pages a 17-group location at offsets 0 and 16."""
    mock_ivent_client.get_groups.return_value = _groups(17, sample_remote)
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get("fan.zone_16") is not None
    group_reads = mock_ivent_client.get_groups.await_count

    await mock_config_entry.runtime_data.async_refresh()

    later_offsets = [
        call.kwargs["offset"]
        for call in mock_ivent_client.get_groups.await_args_list[group_reads:]
    ]
    assert later_offsets == [0, 16]
    assert len(mock_config_entry.runtime_data.data.groups) == 17
    _assert_page_limits(mock_ivent_client.get_groups)


async def test_later_group_page_timeout_keeps_snapshot_and_registry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
    sample_remote: RemoteControl,
) -> None:
    """Test a later group page timeout keeps the previous groups and registry."""
    groups = _groups(17, sample_remote)
    mock_ivent_client.get_groups.return_value = groups
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    coordinator = mock_config_entry.runtime_data
    previous_groups = dict(coordinator.data.groups)

    async def _fail_second_page(
        *_args: object,
        offset: int = 0,
        limit: int = LIST_PAGE_LIMIT,
    ) -> list[Group]:
        if offset == 0:
            return groups[:limit]
        raise IVentTimeoutError("timed out")

    mock_ivent_client.get_groups.side_effect = _fail_second_page

    with pytest.raises(UpdateFailed):
        await coordinator._async_update_data()

    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert coordinator.last_update_success is False
    assert coordinator.data.groups == previous_groups

    device_registry = dr.async_get(hass)
    for group in groups:
        assert (
            device_registry.async_get_device_by_identifier(
                (DOMAIN, f"{TEST_LOCATION_ID}_group_{group.id}"),
                mock_config_entry.entry_id,
            )
            is not None
        )


async def test_poll_updates_unit_signal_strength(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
    sample_devices: list[Device],
) -> None:
    """Test a successful poll publishes the latest unit diagnostics."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    rssi_state = hass.states.get(
        "sensor.living_room_living_room_unit_1_signal_strength"
    )
    assert rssi_state is not None
    assert rssi_state.state == "-52"

    mock_ivent_client.get_devices.return_value = [
        replace(sample_devices[0], rssi=-41),
        sample_devices[1],
        sample_devices[2],
    ]
    await mock_config_entry.runtime_data.async_refresh()
    await hass.async_block_till_done()

    rssi_state = hass.states.get(
        "sensor.living_room_living_room_unit_1_signal_strength"
    )
    assert rssi_state is not None
    assert rssi_state.state == "-41"


async def test_rename_group_on_poll_preserves_user_name(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
    sample_groups: list[Group],
) -> None:
    """Test a group rename on the next poll updates the registry name."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    device_registry = dr.async_get(hass)
    living_group = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{TEST_LOCATION_ID}_group_{LIVING_ROOM_GROUP_ID}"),
        mock_config_entry.entry_id,
    )
    assert living_group is not None
    device_registry.async_update_device(living_group.id, name_by_user="Main Room")
    await hass.async_block_till_done()

    mock_ivent_client.get_groups.return_value = [
        replace(sample_groups[0], name="App Living Room"),
        sample_groups[1],
    ]
    await mock_config_entry.runtime_data.async_refresh()
    await hass.async_block_till_done()

    updated = device_registry.async_get(living_group.id)
    assert updated is not None
    assert updated.name == "App Living Room"
    assert updated.name_by_user == "Main Room"
