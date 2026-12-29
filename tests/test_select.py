"""Tests for group LED and buzzer selects."""

from __future__ import annotations

from dataclasses import replace
from unittest.mock import MagicMock

from homeassistant.const import STATE_UNKNOWN, EntityCategory
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
import pytest
from pytest_homeassistant.common import MockConfigEntry

from pyivent import (
    Group,
    IVentAckError,
    IVentConnectionError,
    IVentProtocolError,
    IVentTimeoutError,
)

from .conftest import TEST_LOCATION_ID

LIVING = 0x11223344
LIVING_LED = "select.living_room_led_mode"
LIVING_BUZZER = "select.living_room_buzzer_mode"


def _set_device(client: MagicMock, group_id: int, led: int, buzzer: int) -> None:
    client.group_modes[group_id] = {"led_mode": led, "buzzer_mode": buzzer}


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def _refresh(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()


async def _select(hass: HomeAssistant, entity_id: str, option: str) -> None:
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": entity_id, "option": option},
        blocking=True,
    )


def _state(hass: HomeAssistant, entity_id: str) -> State:
    state = hass.states.get(entity_id)
    assert state is not None
    return state


async def test_selects_show_group_modes(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
) -> None:
    """Selects show the modes read with each group."""
    _set_device(mock_ivent_client, LIVING, 3, 1)
    await _setup(hass, mock_config_entry)

    group = mock_config_entry.runtime_data.data.groups[LIVING]
    assert (group.led_mode, group.buzzer_mode) == (3, 1)
    led = _state(hass, LIVING_LED)
    assert led.state == "off_with_err"
    assert led.attributes["options"] == ["on", "off", "off_with_err"]
    buzzer = _state(hass, LIVING_BUZZER)
    assert buzzer.state == "on"
    assert "on_mute_err" in buzzer.attributes["options"]

    registry_entry = er.async_get(hass).async_get(LIVING_LED)
    assert registry_entry is not None
    assert registry_entry.unique_id == f"{TEST_LOCATION_ID}_group_{LIVING}_led_mode"
    assert registry_entry.entity_category is EntityCategory.CONFIG
    mock_ivent_client.modify_group.send_mode.assert_not_awaited()


async def test_outside_changes_and_new_groups(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
    sample_groups: list[Group],
) -> None:
    """The next poll shows outside changes and newly added groups."""
    await _setup(hass, mock_config_entry)
    _set_device(mock_ivent_client, LIVING, 0, 1)
    _set_device(mock_ivent_client, 7, 3, 1)
    mock_ivent_client.get_groups.return_value = [
        *sample_groups,
        replace(sample_groups[1], id=7, name="Attic"),
    ]
    await _refresh(hass, mock_config_entry)
    assert _state(hass, LIVING_LED).state == "off"
    assert _state(hass, "select.attic_led_mode").state == "off_with_err"
    mock_ivent_client.modify_group.send_mode.assert_not_awaited()


async def test_select_writes_single_field(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
) -> None:
    """Choosing an option writes only that field."""
    await _setup(hass, mock_config_entry)
    await _select(hass, LIVING_BUZZER, "on_mute_err")
    mock_ivent_client.modify_group.send_mode.assert_awaited_once_with(LIVING, None, 4)
    assert _state(hass, LIVING_BUZZER).state == "on_mute_err"
    assert _state(hass, LIVING_LED).state == "on"
    mock_ivent_client.modify_group.send.assert_not_awaited()


@pytest.mark.parametrize(
    ("error", "key"),
    [
        (IVentAckError(3), "command_rejected"),
        (IVentTimeoutError("timed out"), "command_timeout"),
        (IVentConnectionError("closed"), "command_failed"),
    ],
)
async def test_failed_select_keeps_state(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
    error: Exception,
    key: str,
) -> None:
    """A failed write leaves the select unchanged."""
    await _setup(hass, mock_config_entry)
    mock_ivent_client.modify_group.send_mode.side_effect = error
    with pytest.raises(HomeAssistantError) as exc_info:
        await _select(hass, LIVING_LED, "off")
    assert exc_info.value.translation_key == key
    assert _state(hass, LIVING_LED).state == "on"


async def test_failed_detail_read_fails_poll(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
) -> None:
    """An incomplete group read fails the poll and keeps the last snapshot."""
    await _setup(hass, mock_config_entry)
    coordinator = mock_config_entry.runtime_data
    mock_ivent_client.get_group_detail.side_effect = IVentProtocolError("bad")
    await _refresh(hass, mock_config_entry)
    assert not coordinator.last_update_success
    assert coordinator.data.groups[LIVING].led_mode == 1


@pytest.mark.parametrize("mode", [2, 9])
async def test_unsupported_modes_show_unknown(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
    mode: int,
) -> None:
    """Debug and unrecognized modes show as unknown and can be replaced."""
    _set_device(mock_ivent_client, LIVING, mode, 1)
    await _setup(hass, mock_config_entry)
    assert _state(hass, LIVING_LED).state == STATE_UNKNOWN
    await _select(hass, LIVING_LED, "off")
    assert _state(hass, LIVING_LED).state == "off"
