"""Tests for choosing, storing, and binding the local i-Vent address."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant.common import MockConfigEntry

from custom_components.ivent.const import (
    CONF_BROADCAST_ADDR,
    CONF_LOCAL_IP,
    CONF_LOCATION_ID,
    DOMAIN,
)
from custom_components.ivent.network import LocalIPv4
from pyivent import FanSpeed, GroupStateUpdate, IVentTimeoutError, RemoteControl

from .conftest import (
    TEST_ADAPTER_NAME,
    TEST_BROADCAST_ADDR,
    TEST_LOCAL_IP,
    TEST_LOCATION_ID,
)

DEFAULT_LAN_IP = "10.0.0.5"
IVENT_LAN_IP = "192.168.10.5"
SECOND_DEFAULT_IP = "198.51.100.43"


async def _async_open_manual_form(hass: HomeAssistant) -> Any:
    """Open setup and choose the manual entry path."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU
    return await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"next_step_id": "manual"},
    )


def _schema_marker(result: Mapping[str, Any], key_name: str) -> Any:
    """Return the schema marker for a form field."""
    data_schema = result["data_schema"]
    assert data_schema is not None
    return next(key for key in data_schema.schema if key.schema == key_name)


def _selector_options(result: Mapping[str, Any]) -> list[dict[str, str]]:
    """Return the local-address selector options from a form result."""
    data_schema = result["data_schema"]
    assert data_schema is not None
    marker = _schema_marker(result, CONF_LOCAL_IP)
    selector = data_schema.schema[marker]
    return list(selector.config["options"])


def _listed(*pairs: tuple[str, str]) -> list[LocalIPv4]:
    """Return LocalIPv4 entries for adapter/address pairs."""
    return [LocalIPv4(adapter, address) for adapter, address in pairs]


async def test_user_form_lists_multi_homed_addresses_and_preselects_default(
    hass: HomeAssistant,
    mock_ivent_client: MagicMock,
) -> None:
    """Test a multi-homed host lists both LANs and preselects the default."""
    listed = _listed(("en0", DEFAULT_LAN_IP), ("en1", IVENT_LAN_IP))
    with (
        patch(
            "custom_components.ivent.config_flow.async_list_local_addresses",
            AsyncMock(return_value=listed),
        ),
        patch(
            "custom_components.ivent.config_flow.async_resolve_network",
            AsyncMock(return_value=(DEFAULT_LAN_IP, "10.0.0.255")),
        ),
    ):
        result = await _async_open_manual_form(hass)

    assert result["type"] is FlowResultType.FORM
    options = _selector_options(result)
    assert [option["value"] for option in options] == [DEFAULT_LAN_IP, IVENT_LAN_IP]
    assert options[0]["label"] == f"en0 ({DEFAULT_LAN_IP})"
    assert options[1]["label"] == f"en1 ({IVENT_LAN_IP})"
    assert _schema_marker(result, CONF_LOCAL_IP).description == {
        "suggested_value": DEFAULT_LAN_IP
    }
    mock_ivent_client.discover.assert_not_awaited()
    assert mock_ivent_client.socket_binds == []


async def test_user_form_lists_second_address_on_default_adapter(
    hass: HomeAssistant,
    mock_ivent_client: MagicMock,
) -> None:
    """Test a default adapter with two IPv4 addresses lists both."""
    listed = _listed(
        ("en0", "198.51.100.42"),
        ("en0", SECOND_DEFAULT_IP),
    )
    with (
        patch(
            "custom_components.ivent.config_flow.async_list_local_addresses",
            AsyncMock(return_value=listed),
        ),
        patch(
            "custom_components.ivent.config_flow.async_resolve_network",
            AsyncMock(return_value=("198.51.100.42", "198.51.100.255")),
        ),
    ):
        result = await _async_open_manual_form(hass)

    options = _selector_options(result)
    assert [option["value"] for option in options] == [
        "198.51.100.42",
        SECOND_DEFAULT_IP,
    ]
    assert _schema_marker(result, CONF_LOCAL_IP).description == {
        "suggested_value": "198.51.100.42"
    }
    mock_ivent_client.discover.assert_not_awaited()


async def test_user_form_does_not_probe_or_suggest_unspecified_address(
    hass: HomeAssistant,
    mock_ivent_client: MagicMock,
) -> None:
    """Test an empty address list shows an error and does not suggest 0.0.0.0."""
    with (
        patch(
            "custom_components.ivent.config_flow.async_list_local_addresses",
            AsyncMock(return_value=[]),
        ),
        patch(
            "custom_components.ivent.config_flow.async_resolve_network",
            AsyncMock(return_value=("0.0.0.0", "255.255.255.255")),
        ),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        assert result["type"] is FlowResultType.FORM
        assert result["errors"] == {"base": "no_local_address"}
        data_schema = result["data_schema"]
        assert data_schema is not None
        assert all(key.schema != CONF_LOCAL_IP for key in data_schema.schema)

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_LOCATION_ID: str(TEST_LOCATION_ID)},
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "no_local_address"}
    mock_ivent_client.discover.assert_not_awaited()
    assert mock_ivent_client.socket_binds == []
    assert hass.config_entries.async_entries(DOMAIN) == []


async def test_user_flow_rejects_address_not_on_current_list(
    hass: HomeAssistant,
    mock_ivent_client: MagicMock,
) -> None:
    """Test a submitted address missing from the list is rejected before discovery."""
    result = await _async_open_manual_form(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_LOCATION_ID: str(TEST_LOCATION_ID),
            CONF_LOCAL_IP: IVENT_LAN_IP,
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_LOCAL_IP: "invalid_local_ip"}
    mock_ivent_client.discover.assert_not_awaited()
    assert mock_ivent_client.socket_binds == []
    assert hass.config_entries.async_entries(DOMAIN) == []


async def test_user_flow_stores_chosen_non_default_address(
    hass: HomeAssistant,
    mock_ivent_client: MagicMock,
) -> None:
    """Test validation binds only the chosen address and stores it."""
    listed = _listed(("en0", DEFAULT_LAN_IP), ("en1", IVENT_LAN_IP))
    with (
        patch(
            "custom_components.ivent.config_flow.async_list_local_addresses",
            AsyncMock(return_value=listed),
        ),
        patch(
            "custom_components.ivent.config_flow.async_resolve_network",
            AsyncMock(return_value=(DEFAULT_LAN_IP, "10.0.0.255")),
        ),
        patch(
            "custom_components.ivent.async_setup_entry",
            return_value=True,
        ),
    ):
        result = await _async_open_manual_form(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_LOCATION_ID: str(TEST_LOCATION_ID),
                CONF_LOCAL_IP: IVENT_LAN_IP,
            },
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_LOCAL_IP] == IVENT_LAN_IP
    assert result["data"][CONF_BROADCAST_ADDR] == "10.0.0.255"
    assert mock_ivent_client.local_ip == IVENT_LAN_IP
    mock_ivent_client.discover.assert_awaited_once()
    mock_ivent_client.get_groups.assert_awaited()
    mock_ivent_client.close.assert_awaited_once()
    assert mock_ivent_client.socket_binds == [
        ((IVENT_LAN_IP, 1028), {"allow_broadcast": True, "reuse_port": False})
    ]
    mock_ivent_client.udp_socket.close.assert_called()


async def test_user_flow_broadcast_override_keeps_chosen_local_address(
    hass: HomeAssistant,
    mock_ivent_client: MagicMock,
) -> None:
    """Test a broadcast override stores that broadcast with the chosen local IP."""
    listed = _listed(("en0", DEFAULT_LAN_IP), ("en1", IVENT_LAN_IP))
    custom_broadcast = "198.51.100.255"
    with (
        patch(
            "custom_components.ivent.config_flow.async_list_local_addresses",
            AsyncMock(return_value=listed),
        ),
        patch(
            "custom_components.ivent.config_flow.async_resolve_network",
            AsyncMock(return_value=(DEFAULT_LAN_IP, "10.0.0.255")),
        ),
        patch(
            "custom_components.ivent.async_setup_entry",
            return_value=True,
        ),
    ):
        result = await _async_open_manual_form(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                CONF_LOCATION_ID: str(TEST_LOCATION_ID),
                CONF_BROADCAST_ADDR: custom_broadcast,
                CONF_LOCAL_IP: IVENT_LAN_IP,
            },
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        CONF_LOCATION_ID: str(TEST_LOCATION_ID),
        CONF_BROADCAST_ADDR: custom_broadcast,
        CONF_LOCAL_IP: IVENT_LAN_IP,
    }


async def test_setup_binds_discovery_then_wildcard_running_socket(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
    sample_remote: RemoteControl,
) -> None:
    """Test setup discovery binds the stored address before the wildcard client."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_ivent_client.socket_binds == [
        ((TEST_LOCAL_IP, 1028), {"allow_broadcast": True, "reuse_port": False}),
        (("0.0.0.0", 1028), {"allow_broadcast": True, "reuse_port": False}),
    ]
    discovery_sock, running_sock = mock_ivent_client.udp_sockets
    discovery_sock.close.assert_called()
    running_sock.close.assert_not_called()
    assert mock_ivent_client.local_ip == TEST_LOCAL_IP
    assert mock_ivent_client.master_ip is not None
    mock_ivent_client.discover.assert_awaited_once()
    assert mock_ivent_client.broadcast_addr == TEST_BROADCAST_ADDR

    coordinator = mock_config_entry.runtime_data
    updated_remote = sample_remote.with_speed(FanSpeed.HIGH)
    for cb in mock_ivent_client.group_state_callbacks:
        cb(
            GroupStateUpdate(
                location_id=TEST_LOCATION_ID,
                group_id=0x11223344,
                remote=updated_remote,
            )
        )
    assert coordinator.data.groups[0x11223344].remote.speed == FanSpeed.HIGH


async def test_setup_discovery_closes_before_running_socket_is_used(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
) -> None:
    """Test the discovery socket is closed before the running socket binds."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_ivent_client.socket_events[:3] == [
        ("bind", (TEST_LOCAL_IP, 1028)),
        ("close", (TEST_LOCAL_IP, 1028)),
        ("bind", ("0.0.0.0", 1028)),
    ]


async def test_reload_discovers_with_stored_address(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
) -> None:
    """Test reload repeats discovery on the stored local address."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    binds_after_setup = list(mock_ivent_client.socket_binds)

    assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_ivent_client.socket_binds[len(binds_after_setup) :] == [
        ((TEST_LOCAL_IP, 1028), {"allow_broadcast": True, "reuse_port": False}),
        (("0.0.0.0", 1028), {"allow_broadcast": True, "reuse_port": False}),
    ]
    assert mock_ivent_client.discover.await_count == 2


async def test_setup_fails_when_stored_address_is_missing(
    hass: HomeAssistant,
    mock_ivent_client: MagicMock,
) -> None:
    """Test setup fails and does not substitute another address."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=str(TEST_LOCATION_ID),
        title=f"i-Vent ({TEST_LOCATION_ID})",
        data={
            CONF_LOCATION_ID: str(TEST_LOCATION_ID),
            CONF_BROADCAST_ADDR: TEST_BROADCAST_ADDR,
            CONF_LOCAL_IP: IVENT_LAN_IP,
        },
    )
    entry.add_to_hass(hass)

    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert entry.data[CONF_LOCAL_IP] == IVENT_LAN_IP
    mock_ivent_client.discover.assert_not_awaited()
    assert mock_ivent_client.socket_binds == []
    assert getattr(entry, "runtime_data", None) is None


async def test_setup_fails_when_entry_has_no_stored_local_address(
    hass: HomeAssistant,
    mock_ivent_client: MagicMock,
) -> None:
    """Test an older entry without a local address fails and is not rewritten."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=str(TEST_LOCATION_ID),
        title=f"i-Vent ({TEST_LOCATION_ID})",
        data={
            CONF_LOCATION_ID: str(TEST_LOCATION_ID),
            CONF_BROADCAST_ADDR: TEST_BROADCAST_ADDR,
        },
    )
    entry.add_to_hass(hass)

    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    stored = hass.config_entries.async_get_entry(entry.entry_id)
    assert stored is not None
    assert stored.state is ConfigEntryState.SETUP_ERROR
    assert CONF_LOCAL_IP not in stored.data
    mock_ivent_client.discover.assert_not_awaited()
    assert mock_ivent_client.socket_binds == []


async def test_reconfigure_stores_new_address_and_reloads(
    hass: HomeAssistant,
    mock_ivent_client: MagicMock,
) -> None:
    """Test reconfigure stores the newly chosen address and reloads discovery."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=str(TEST_LOCATION_ID),
        title=f"i-Vent ({TEST_LOCATION_ID})",
        data={
            CONF_LOCATION_ID: str(TEST_LOCATION_ID),
            CONF_BROADCAST_ADDR: TEST_BROADCAST_ADDR,
        },
    )
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR

    listed = _listed((TEST_ADAPTER_NAME, TEST_LOCAL_IP), ("en1", IVENT_LAN_IP))
    with (
        patch(
            "custom_components.ivent.config_flow.async_list_local_addresses",
            AsyncMock(return_value=listed),
        ),
        patch(
            "custom_components.ivent.async_list_local_addresses",
            AsyncMock(return_value=listed),
        ),
        patch(
            "custom_components.ivent.config_flow.async_resolve_network",
            AsyncMock(return_value=(TEST_LOCAL_IP, TEST_BROADCAST_ADDR)),
        ),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={
                "source": config_entries.SOURCE_RECONFIGURE,
                "entry_id": entry.entry_id,
            },
        )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "reconfigure"
        options = _selector_options(result)
        assert [option["value"] for option in options] == [TEST_LOCAL_IP, IVENT_LAN_IP]

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_LOCAL_IP: IVENT_LAN_IP},
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    reloaded = hass.config_entries.async_get_entry(entry.entry_id)
    assert reloaded is not None
    assert reloaded.data[CONF_LOCAL_IP] == IVENT_LAN_IP
    assert reloaded.data[CONF_BROADCAST_ADDR] == TEST_BROADCAST_ADDR
    assert reloaded.data[CONF_LOCATION_ID] == str(TEST_LOCATION_ID)
    assert reloaded.state is ConfigEntryState.LOADED
    assert mock_ivent_client.local_ip == IVENT_LAN_IP
    assert ((IVENT_LAN_IP, 1028), {"allow_broadcast": True, "reuse_port": False}) in (
        mock_ivent_client.socket_binds
    )


async def test_reload_succeeds_when_missing_address_returns(
    hass: HomeAssistant,
    mock_ivent_client: MagicMock,
) -> None:
    """Test reload succeeds with the stored address after it is present again."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=str(TEST_LOCATION_ID),
        title=f"i-Vent ({TEST_LOCATION_ID})",
        data={
            CONF_LOCATION_ID: str(TEST_LOCATION_ID),
            CONF_BROADCAST_ADDR: TEST_BROADCAST_ADDR,
            CONF_LOCAL_IP: IVENT_LAN_IP,
        },
    )
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR

    listed = _listed(("en1", IVENT_LAN_IP))
    with patch(
        "custom_components.ivent.async_list_local_addresses",
        AsyncMock(return_value=listed),
    ):
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()

    reloaded = hass.config_entries.async_get_entry(entry.entry_id)
    assert reloaded is not None
    assert reloaded.state is ConfigEntryState.LOADED
    assert reloaded.data[CONF_LOCAL_IP] == IVENT_LAN_IP
    assert mock_ivent_client.socket_binds[0][0] == (IVENT_LAN_IP, 1028)


async def test_failed_poll_rediscovery_uses_running_socket(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
) -> None:
    """Test rediscovery uses the running socket and does not bind port 1028 again."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    running_sock = mock_ivent_client.udp_sockets[1]
    binds_after_setup = list(mock_ivent_client.socket_binds)
    mock_ivent_client.get_groups.side_effect = IVentTimeoutError("timed out")

    await mock_config_entry.runtime_data.async_refresh()

    assert mock_config_entry.runtime_data.last_update_success is False
    assert mock_ivent_client.discover.await_count == 2
    assert mock_ivent_client.socket_binds == binds_after_setup
    running_sock.close.assert_not_called()
    assert mock_ivent_client.local_ip == TEST_LOCAL_IP
    assert mock_ivent_client.socket_binds[1][0] == ("0.0.0.0", 1028)


async def test_failed_first_refresh_closes_running_socket(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
) -> None:
    """Test a failed first refresh rediscovers, then closes the running socket."""
    mock_ivent_client.get_groups.side_effect = IVentTimeoutError("timed out")
    mock_config_entry.add_to_hass(hass)

    assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert mock_ivent_client.discover.await_count == 2
    assert mock_ivent_client.socket_binds == [
        ((TEST_LOCAL_IP, 1028), {"allow_broadcast": True, "reuse_port": False}),
        (("0.0.0.0", 1028), {"allow_broadcast": True, "reuse_port": False}),
    ]
    discovery_sock, running_sock = mock_ivent_client.udp_sockets
    discovery_sock.close.assert_called()
    running_sock.close.assert_called()
    mock_ivent_client.close.assert_awaited()
