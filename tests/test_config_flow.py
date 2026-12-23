"""Tests for the i-Vent Smart Ventilation config flow."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock, patch

from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant.common import MockConfigEntry

from custom_components.ivent.const import (
    CONF_BROADCAST_ADDR,
    CONF_LOCAL_IP,
    CONF_LOCATION_ID,
    DOMAIN,
)
from pyivent import IVentTimeoutError

from .conftest import TEST_BROADCAST_ADDR, TEST_LOCAL_IP, TEST_LOCATION_ID


def _user_input(**overrides: str) -> dict[str, str]:
    """Return a valid user-step submission."""
    data = {
        CONF_LOCATION_ID: str(TEST_LOCATION_ID),
        CONF_LOCAL_IP: TEST_LOCAL_IP,
    }
    data.update(overrides)
    return data


async def _async_open_manual_form(hass: HomeAssistant) -> Any:
    """Open setup and choose the manual entry path."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "user"
    return await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"next_step_id": "manual"},
    )


async def test_user_flow_infers_broadcast_and_discovers(
    hass: HomeAssistant,
    mock_ivent_client: MagicMock,
) -> None:
    """Test user flow pre-fills inferred broadcast address and discovers master."""
    result = await _async_open_manual_form(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "manual"

    # Verify broadcast_addr is pre-filled as suggested_value from HA subnet
    data_schema = result["data_schema"]
    assert data_schema is not None
    broadcast_key = next(
        key for key in data_schema.schema if key.schema == CONF_BROADCAST_ADDR
    )
    assert broadcast_key.description == {"suggested_value": TEST_BROADCAST_ADDR}
    local_ip_key = next(
        key for key in data_schema.schema if key.schema == CONF_LOCAL_IP
    )
    assert local_ip_key.description == {"suggested_value": TEST_LOCAL_IP}

    with patch(
        "custom_components.ivent.async_setup_entry",
        return_value=True,
    ) as mock_setup_entry:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            _user_input(),
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == f"i-Vent ({TEST_LOCATION_ID})"
    assert result["data"] == {
        CONF_LOCATION_ID: str(TEST_LOCATION_ID),
        CONF_BROADCAST_ADDR: TEST_BROADCAST_ADDR,
        CONF_LOCAL_IP: TEST_LOCAL_IP,
    }
    assert mock_ivent_client.broadcast_addr == TEST_BROADCAST_ADDR
    assert mock_ivent_client.local_ip == TEST_LOCAL_IP
    mock_ivent_client.discover.assert_awaited_once()
    mock_ivent_client.close.assert_awaited_once()
    mock_ivent_client.udp_socket.close.assert_called()
    mock_setup_entry.assert_awaited_once()


async def test_user_flow_override_broadcast_address(
    hass: HomeAssistant,
    mock_ivent_client: MagicMock,
) -> None:
    """Test user can override the pre-filled broadcast address."""
    result = await _async_open_manual_form(hass)

    custom_broadcast = "198.51.100.255"
    with patch(
        "custom_components.ivent.async_setup_entry",
        return_value=True,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            _user_input(**{CONF_BROADCAST_ADDR: custom_broadcast}),
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        CONF_LOCATION_ID: str(TEST_LOCATION_ID),
        CONF_BROADCAST_ADDR: custom_broadcast,
        CONF_LOCAL_IP: TEST_LOCAL_IP,
    }
    assert mock_ivent_client.broadcast_addr == custom_broadcast
    assert mock_ivent_client.local_ip == TEST_LOCAL_IP


async def test_user_flow_invalid_location_id(
    hass: HomeAssistant,
    mock_ivent_client: MagicMock,
) -> None:
    """Test validation error for a non-integer location ID."""
    result = await _async_open_manual_form(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        _user_input(**{CONF_LOCATION_ID: "not-a-number"}),
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_LOCATION_ID: "invalid_location_id"}
    mock_ivent_client.start.assert_not_awaited()


async def test_user_flow_invalid_broadcast_addr(
    hass: HomeAssistant,
    mock_ivent_client: MagicMock,
) -> None:
    """Test validation error for an invalid broadcast IPv4 override."""
    result = await _async_open_manual_form(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_LOCATION_ID: str(TEST_LOCATION_ID),
            CONF_LOCAL_IP: TEST_LOCAL_IP,
            CONF_BROADCAST_ADDR: "not-an-ip",
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_BROADCAST_ADDR: "invalid_broadcast_addr"}
    mock_ivent_client.start.assert_not_awaited()


async def test_user_flow_timeout(
    hass: HomeAssistant,
    mock_ivent_client: MagicMock,
) -> None:
    """Test timeout error during discovery."""
    mock_ivent_client.get_groups.side_effect = IVentTimeoutError("timed out")

    result = await _async_open_manual_form(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        _user_input(),
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "timeout"}
    mock_ivent_client.close.assert_awaited_once()


async def test_user_flow_already_configured(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
) -> None:
    """Test aborting when the location ID is already configured."""
    mock_config_entry.add_to_hass(hass)

    result = await _async_open_manual_form(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        _user_input(),
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    mock_ivent_client.start.assert_not_awaited()
