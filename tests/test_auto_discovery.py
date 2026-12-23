"""Tests for config-flow auto-discovery of an i-Vent location."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import socket
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, UnknownFlow
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.ivent.const import (
    CONF_BROADCAST_ADDR,
    CONF_LOCAL_IP,
    CONF_LOCATION_ID,
    DISCOVERY_TIMEOUT,
    DOMAIN,
)
from custom_components.ivent.network import (
    LocalIPv4,
    LocalIPv4Network,
    async_auto_discover_location,
)
from pyivent import (
    AutoDiscoverResult,
    IVentTimeoutError,
    auto_discover,
    create_udp_socket,
)
from pyivent._proto import ivent_pb2

from .conftest import (
    TEST_BROADCAST_ADDR,
    TEST_LOCAL_IP,
    TEST_LOCATION_ID,
    TEST_MASTER_IP,
)

OTHER_LOCATION_ID = 1111111111111111111
DEFAULT_LAN_IP = "10.0.0.5"
IVENT_LAN_IP = "192.168.10.5"


def _group_state_datagram(
    location_id: int | None = TEST_LOCATION_ID,
    *,
    include_location_id: bool = True,
    payload: str = "group_state",
) -> bytes:
    """Return a type-6 datagram, optionally omitting location_id or payload."""
    announce = ivent_pb2.Announce()
    if include_location_id and location_id is not None:
        announce.location_id = location_id
    if payload == "group_state":
        announce.group_state.group_id = 0x11223344
    elif payload == "hello":
        announce.hello.stamp = 1
        announce.hello.mac = 1
        announce.hello.ip = 1
    payload_bytes = ivent_pb2.Datagram(
        type=6,
        version=1,
        announce=announce,
    ).SerializeToString()
    return bytes(payload_bytes)


def _hello_datagram() -> bytes:
    """Return a type-2 Hello datagram."""
    announce = ivent_pb2.Announce(location_id=TEST_LOCATION_ID)
    announce.hello.stamp = 1
    announce.hello.mac = 1
    announce.hello.ip = 1
    payload_bytes = ivent_pb2.Datagram(
        type=2,
        version=1,
        announce=announce,
    ).SerializeToString()
    return bytes(payload_bytes)


def _schema_marker(result: dict[str, Any], key_name: str) -> Any:
    """Return the schema marker for a form field."""
    data_schema = result["data_schema"]
    assert data_schema is not None
    return next(key for key in data_schema.schema if key.schema == key_name)


async def _async_open_menu(hass: HomeAssistant) -> Any:
    """Open the user config flow menu."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "user"
    return result


async def _async_choose(hass: HomeAssistant, flow_id: str, step_id: str) -> Any:
    """Choose a menu option."""
    return await hass.config_entries.flow.async_configure(
        flow_id,
        {"next_step_id": step_id},
    )


async def _async_wait_until_progress_finishes(
    hass: HomeAssistant,
    flow_id: str,
) -> Any | None:
    """Wait until a progress step finishes, or the flow completes."""
    for _ in range(100):
        await hass.async_block_till_done()
        flow = hass.config_entries.flow._progress.get(flow_id)
        if flow is None or flow.cur_step is None:
            return None
        current = flow.cur_step
        if current["type"] is FlowResultType.SHOW_PROGRESS:
            await asyncio.sleep(0.02)
            continue
        if current["type"] is FlowResultType.SHOW_PROGRESS_DONE:
            try:
                return await hass.config_entries.flow.async_configure(flow_id)
            except UnknownFlow:
                return None
        return current
    raise AssertionError("auto-discovery progress did not finish")


def _send_udp(payload: bytes, port: int = 1028) -> None:
    """Send one UDP datagram to the local listen port."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.sendto(payload, ("127.0.0.1", port))
    finally:
        sock.close()


async def test_opening_setup_offers_auto_discovery_first(
    hass: HomeAssistant,
    mock_ivent_client: MagicMock,
) -> None:
    """Test the first setup option is auto-discovery and manual remains."""
    result = await _async_open_menu(hass)

    assert list(result["menu_options"]) == ["discovery", "manual"]
    mock_ivent_client.discover.assert_not_awaited()
    assert mock_ivent_client.socket_binds == []


async def test_manual_entry_still_asks_for_current_fields(
    hass: HomeAssistant,
    mock_ivent_client: MagicMock,
) -> None:
    """Test manual entry keeps location, local address, and broadcast prefill."""
    result = await _async_open_menu(hass)
    result = await _async_choose(hass, result["flow_id"], "manual")

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "manual"
    data_schema = result["data_schema"]
    assert data_schema is not None
    keys = {key.schema for key in data_schema.schema}
    assert keys == {CONF_LOCATION_ID, CONF_LOCAL_IP, CONF_BROADCAST_ADDR}
    assert _schema_marker(result, CONF_BROADCAST_ADDR).description == {
        "suggested_value": TEST_BROADCAST_ADDR
    }


def test_pyivent_020_exports_auto_discover() -> None:
    """Test the pinned package exports auto_discover and AutoDiscoverResult."""
    assert callable(auto_discover)
    result = AutoDiscoverResult(
        location_id=TEST_LOCATION_ID,
        source_host=TEST_MASTER_IP,
    )
    assert result.location_id == TEST_LOCATION_ID
    assert result.source_host == TEST_MASTER_IP


async def test_listen_binds_wildcard_and_captures_first_group_state(
    socket_enabled: None,
) -> None:
    """Test the listen socket, ignored datagrams, and first-capture win."""
    created: list[socket.socket] = []
    pktinfo_values: list[int] = []
    bind_addrs: list[tuple[str, int]] = []

    def _create_socket(
        local_addr: tuple[str, int] = ("0.0.0.0", 1028),
        *,
        allow_broadcast: bool = True,
        reuse_port: bool = False,
    ) -> socket.socket:
        sock = create_udp_socket(
            local_addr,
            allow_broadcast=allow_broadcast,
            reuse_port=reuse_port,
        )
        created.append(sock)
        bind_addrs.append(sock.getsockname())
        pktinfo_values.append(sock.getsockopt(socket.IPPROTO_IP, socket.IP_PKTINFO))
        assert local_addr == ("0.0.0.0", 1028)
        assert allow_broadcast is True
        assert reuse_port is False
        return sock

    with (
        patch(
            "custom_components.ivent.network.create_udp_socket",
            side_effect=_create_socket,
        ),
        patch("custom_components.ivent.network.IVentClient") as client_cls,
        patch("pyivent.IVentClient") as public_client_cls,
        patch(
            "custom_components.ivent.network.auto_discover",
            wraps=auto_discover,
        ) as discover_mock,
    ):
        task = asyncio.create_task(async_auto_discover_location(wait_seconds=2))
        await asyncio.sleep(0.05)
        _send_udp(_hello_datagram())
        _send_udp(b"malformed")
        _send_udp(_group_state_datagram(0))
        _send_udp(_group_state_datagram(include_location_id=False))
        _send_udp(_group_state_datagram(TEST_LOCATION_ID))
        _send_udp(_group_state_datagram(OTHER_LOCATION_ID))
        capture = await task

    assert capture == AutoDiscoverResult(
        location_id=TEST_LOCATION_ID,
        source_host="127.0.0.1",
    )
    discover_mock.assert_awaited_once()
    assert discover_mock.await_args is not None
    assert discover_mock.await_args.kwargs["timeout"] == 2
    assert discover_mock.await_args.kwargs["sock"] is created[0]
    assert pktinfo_values == [0]
    assert bind_addrs == [("0.0.0.0", 1028)]
    assert created[0].fileno() == -1
    client_cls.assert_not_called()
    public_client_cls.assert_not_called()


async def test_listen_timeout_closes_socket(
    socket_enabled: None,
) -> None:
    """Test a listen timeout closes UDP port 1028."""
    with pytest.raises(TimeoutError):
        await async_auto_discover_location(wait_seconds=0.05)
    rebound = create_udp_socket(
        ("0.0.0.0", 1028), allow_broadcast=True, reuse_port=False
    )
    rebound.close()


async def test_listen_cancellation_closes_socket(
    socket_enabled: None,
) -> None:
    """Test cancelling the listen closes UDP port 1028."""
    task = asyncio.create_task(async_auto_discover_location(wait_seconds=5))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    rebound = create_udp_socket(
        ("0.0.0.0", 1028), allow_broadcast=True, reuse_port=False
    )
    rebound.close()


async def test_auto_discovery_creates_entry_from_push(
    hass: HomeAssistant,
    mock_ivent_client: MagicMock,
) -> None:
    """Test a captured GroupState validates and stores the discovered values."""
    listen = AsyncMock(
        return_value=AutoDiscoverResult(
            location_id=TEST_LOCATION_ID,
            source_host=TEST_MASTER_IP,
        ),
    )
    with (
        patch(
            "custom_components.ivent.config_flow.async_auto_discover_location",
            listen,
        ),
        patch(
            "custom_components.ivent.async_setup_entry",
            return_value=True,
        ),
    ):
        result = await _async_open_menu(hass)
        result = await _async_choose(hass, result["flow_id"], "discovery")
        if result["type"] is FlowResultType.SHOW_PROGRESS:
            finished = await _async_wait_until_progress_finishes(
                hass, result["flow_id"]
            )
            assert finished is None
        await hass.async_block_till_done()

    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    assert entries[0].data == {
        CONF_LOCATION_ID: str(TEST_LOCATION_ID),
        CONF_BROADCAST_ADDR: TEST_BROADCAST_ADDR,
        CONF_LOCAL_IP: TEST_LOCAL_IP,
    }
    assert mock_ivent_client.local_ip == TEST_LOCAL_IP
    assert mock_ivent_client.broadcast_addr == TEST_BROADCAST_ADDR
    mock_ivent_client.discover.assert_awaited()
    listen.assert_awaited_once_with(wait_seconds=DISCOVERY_TIMEOUT)
    assert mock_ivent_client.socket_binds == [
        ((TEST_LOCAL_IP, 1028), {"allow_broadcast": True, "reuse_port": False})
    ]


async def test_auto_discovery_chooses_matching_lan_address(
    hass: HomeAssistant,
    mock_ivent_client: MagicMock,
) -> None:
    """Test the master source chooses the local address on that subnet."""
    listed = [
        LocalIPv4("en0", DEFAULT_LAN_IP),
        LocalIPv4("en1", IVENT_LAN_IP),
    ]
    networks = [
        LocalIPv4Network("en0", DEFAULT_LAN_IP, 24),
        LocalIPv4Network("en1", IVENT_LAN_IP, 24),
    ]
    listen = AsyncMock(
        return_value=AutoDiscoverResult(
            location_id=TEST_LOCATION_ID,
            source_host="192.168.10.10",
        ),
    )
    with (
        patch(
            "custom_components.ivent.config_flow.async_list_local_addresses",
            AsyncMock(return_value=listed),
        ),
        patch(
            "custom_components.ivent.config_flow.async_list_local_ipv4_networks",
            AsyncMock(return_value=networks),
        ),
        patch(
            "custom_components.ivent.config_flow.async_resolve_network",
            AsyncMock(return_value=(DEFAULT_LAN_IP, "10.0.0.255")),
        ),
        patch(
            "custom_components.ivent.config_flow.async_auto_discover_location",
            listen,
        ),
        patch(
            "custom_components.ivent.async_setup_entry",
            return_value=True,
        ),
    ):
        result = await _async_open_menu(hass)
        result = await _async_choose(hass, result["flow_id"], "discovery")
        if result["type"] is FlowResultType.SHOW_PROGRESS:
            assert (
                await _async_wait_until_progress_finishes(hass, result["flow_id"])
                is None
            )
        await hass.async_block_till_done()

    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    assert entries[0].data[CONF_LOCAL_IP] == IVENT_LAN_IP
    assert entries[0].data[CONF_LOCAL_IP] != DEFAULT_LAN_IP
    assert entries[0].data[CONF_BROADCAST_ADDR] == "10.0.0.255"
    assert mock_ivent_client.local_ip == IVENT_LAN_IP


async def test_unmatched_source_offers_manual_entry_with_location_id(
    hass: HomeAssistant,
    mock_ivent_client: MagicMock,
) -> None:
    """Test an unmatched source returns to manual entry with the location id."""
    listen = AsyncMock(
        return_value=AutoDiscoverResult(
            location_id=TEST_LOCATION_ID,
            source_host="192.168.10.10",
        ),
    )
    with (
        patch(
            "custom_components.ivent.config_flow.async_list_local_addresses",
            AsyncMock(return_value=[LocalIPv4("en0", DEFAULT_LAN_IP)]),
        ),
        patch(
            "custom_components.ivent.config_flow.async_list_local_ipv4_networks",
            AsyncMock(return_value=[LocalIPv4Network("en0", DEFAULT_LAN_IP, 24)]),
        ),
        patch(
            "custom_components.ivent.config_flow.async_auto_discover_location",
            listen,
        ),
    ):
        result = await _async_open_menu(hass)
        flow_id = result["flow_id"]
        result = await _async_choose(hass, flow_id, "discovery")
        if result["type"] is FlowResultType.SHOW_PROGRESS:
            result = await _async_wait_until_progress_finishes(hass, flow_id)
        assert result is not None
        assert result["type"] is FlowResultType.MENU
        assert result["step_id"] == "discovery_failed"
        result = await _async_choose(hass, flow_id, "manual")

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "manual"
    assert _schema_marker(result, CONF_LOCATION_ID).description == {
        "suggested_value": str(TEST_LOCATION_ID)
    }
    assert hass.config_entries.async_entries(DOMAIN) == []
    mock_ivent_client.discover.assert_not_awaited()


async def test_tied_local_addresses_offer_manual_entry(
    hass: HomeAssistant,
    mock_ivent_client: MagicMock,
) -> None:
    """Test two addresses on the same prefix cannot be chosen automatically."""
    listen = AsyncMock(
        return_value=AutoDiscoverResult(
            location_id=TEST_LOCATION_ID,
            source_host="192.168.10.10",
        ),
    )
    listed = [
        LocalIPv4("en0", "192.168.10.5"),
        LocalIPv4("en0", "192.168.10.6"),
    ]
    networks = [
        LocalIPv4Network("en0", "192.168.10.5", 24),
        LocalIPv4Network("en0", "192.168.10.6", 24),
    ]
    with (
        patch(
            "custom_components.ivent.config_flow.async_list_local_addresses",
            AsyncMock(return_value=listed),
        ),
        patch(
            "custom_components.ivent.config_flow.async_list_local_ipv4_networks",
            AsyncMock(return_value=networks),
        ),
        patch(
            "custom_components.ivent.config_flow.async_auto_discover_location",
            listen,
        ),
    ):
        result = await _async_open_menu(hass)
        flow_id = result["flow_id"]
        result = await _async_choose(hass, flow_id, "discovery")
        if result["type"] is FlowResultType.SHOW_PROGRESS:
            result = await _async_wait_until_progress_finishes(hass, flow_id)
        assert result is not None
        result = await _async_choose(hass, flow_id, "manual")

    assert _schema_marker(result, CONF_LOCATION_ID).description == {
        "suggested_value": str(TEST_LOCATION_ID)
    }
    assert hass.config_entries.async_entries(DOMAIN) == []


async def test_already_configured_location_aborts_auto_discovery(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
) -> None:
    """Test auto-discovery aborts when the captured location is already configured."""
    mock_config_entry.add_to_hass(hass)
    listen = AsyncMock(
        return_value=AutoDiscoverResult(
            location_id=TEST_LOCATION_ID,
            source_host=TEST_MASTER_IP,
        ),
    )
    with patch(
        "custom_components.ivent.config_flow.async_auto_discover_location",
        listen,
    ):
        result = await _async_open_menu(hass)
        flow_id = result["flow_id"]
        result = await _async_choose(hass, flow_id, "discovery")
        if result["type"] is FlowResultType.SHOW_PROGRESS:
            result = await _async_wait_until_progress_finishes(hass, flow_id)

    if result is not None:
        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "already_configured"
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1
    mock_ivent_client.start.assert_not_awaited()


async def test_failed_validation_returns_to_manual_entry(
    hass: HomeAssistant,
    mock_ivent_client: MagicMock,
) -> None:
    """Test a validation timeout offers manual entry with the location id."""
    mock_ivent_client.get_groups.side_effect = IVentTimeoutError("timed out")
    listen = AsyncMock(
        return_value=AutoDiscoverResult(
            location_id=TEST_LOCATION_ID,
            source_host=TEST_MASTER_IP,
        ),
    )
    with patch(
        "custom_components.ivent.config_flow.async_auto_discover_location",
        listen,
    ):
        result = await _async_open_menu(hass)
        flow_id = result["flow_id"]
        result = await _async_choose(hass, flow_id, "discovery")
        if result["type"] is FlowResultType.SHOW_PROGRESS:
            result = await _async_wait_until_progress_finishes(hass, flow_id)
        assert result is not None
        assert result["step_id"] == "discovery_failed"
        result = await _async_choose(hass, flow_id, "manual")

    assert result["type"] is FlowResultType.FORM
    assert _schema_marker(result, CONF_LOCATION_ID).description == {
        "suggested_value": str(TEST_LOCATION_ID)
    }
    assert hass.config_entries.async_entries(DOMAIN) == []
    mock_ivent_client.close.assert_awaited()


async def test_timeout_offers_manual_entry_and_retry(
    hass: HomeAssistant,
    mock_ivent_client: MagicMock,
) -> None:
    """Test a listen timeout offers manual entry and auto-discovery retry."""
    listen = AsyncMock(side_effect=TimeoutError)
    with patch(
        "custom_components.ivent.config_flow.async_auto_discover_location",
        listen,
    ):
        result = await _async_open_menu(hass)
        flow_id = result["flow_id"]
        result = await _async_choose(hass, flow_id, "discovery")
        if result["type"] is FlowResultType.SHOW_PROGRESS:
            result = await _async_wait_until_progress_finishes(hass, flow_id)
        assert result is not None
        assert result["type"] is FlowResultType.MENU
        assert result["step_id"] == "discovery_failed"
        assert list(result["menu_options"]) == ["discovery", "manual"]
        retry = await _async_choose(hass, flow_id, "discovery")
        if retry["type"] is FlowResultType.SHOW_PROGRESS:
            retry = await _async_wait_until_progress_finishes(hass, flow_id)
        assert retry is not None
        assert retry["step_id"] == "discovery_failed"
        manual = await _async_choose(hass, flow_id, "manual")

    assert manual["type"] is FlowResultType.FORM
    assert hass.config_entries.async_entries(DOMAIN) == []
    listen.assert_awaited_with(wait_seconds=DISCOVERY_TIMEOUT)
    assert listen.await_count == 2


async def test_listen_bind_failure_offers_manual_entry(
    hass: HomeAssistant,
    mock_ivent_client: MagicMock,
) -> None:
    """Test a listen bind failure offers the fallback without creating an entry."""
    listen = AsyncMock(side_effect=OSError("address in use"))
    with patch(
        "custom_components.ivent.config_flow.async_auto_discover_location",
        listen,
    ):
        result = await _async_open_menu(hass)
        flow_id = result["flow_id"]
        result = await _async_choose(hass, flow_id, "discovery")
        if result["type"] is FlowResultType.SHOW_PROGRESS:
            result = await _async_wait_until_progress_finishes(hass, flow_id)
        assert result is not None
        assert result["type"] is FlowResultType.MENU
        assert result["step_id"] == "discovery_failed"
        result = await _async_choose(hass, flow_id, "manual")

    assert result["type"] is FlowResultType.FORM
    assert hass.config_entries.async_entries(DOMAIN) == []


async def test_leaving_auto_discovery_closes_listen_socket(
    hass: HomeAssistant,
    mock_ivent_client: MagicMock,
    socket_enabled: None,
) -> None:
    """Test cancelling the flow closes a real listen socket."""
    real_create = create_udp_socket

    def _create_socket(
        local_addr: tuple[str, int] = ("0.0.0.0", 1028),
        *,
        allow_broadcast: bool = True,
        reuse_port: bool = False,
    ) -> socket.socket | MagicMock:
        if local_addr[0] == "0.0.0.0":
            return real_create(
                local_addr,
                allow_broadcast=allow_broadcast,
                reuse_port=reuse_port,
            )
        sock = MagicMock()
        sock.close = MagicMock()
        return sock

    with patch(
        "custom_components.ivent.network.create_udp_socket",
        side_effect=_create_socket,
    ):
        result = await _async_open_menu(hass)
        flow_id = result["flow_id"]
        result = await _async_choose(hass, flow_id, "discovery")
        assert result["type"] is FlowResultType.SHOW_PROGRESS
        hass.config_entries.flow.async_abort(flow_id)
        await hass.async_block_till_done()

    rebound = real_create(("0.0.0.0", 1028), allow_broadcast=True, reuse_port=False)
    rebound.close()
    assert hass.config_entries.async_entries(DOMAIN) == []


async def test_setup_loads_auto_discovered_entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
) -> None:
    """Test setup of an auto-discovered entry still uses stored-address discovery."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_ivent_client.socket_binds == [
        ((TEST_LOCAL_IP, 1028), {"allow_broadcast": True, "reuse_port": False}),
        (("0.0.0.0", 1028), {"allow_broadcast": True, "reuse_port": False}),
    ]
    assert mock_ivent_client.local_ip == TEST_LOCAL_IP


def test_discovery_timeout_is_120_seconds() -> None:
    """Test auto-discovery waits up to 120 seconds."""
    assert DISCOVERY_TIMEOUT == 120


async def test_longest_prefix_choice_is_used_by_the_flow(
    hass: HomeAssistant,
    mock_ivent_client: MagicMock,
) -> None:
    """Test the flow prefers the longest matching prefix."""
    listed = [
        LocalIPv4("en0", "192.168.1.5"),
        LocalIPv4("en1", IVENT_LAN_IP),
    ]
    networks = [
        LocalIPv4Network("en0", "192.168.1.5", 16),
        LocalIPv4Network("en1", IVENT_LAN_IP, 24),
    ]
    listen = AsyncMock(
        return_value=AutoDiscoverResult(
            location_id=TEST_LOCATION_ID,
            source_host="192.168.10.10",
        ),
    )
    with (
        patch(
            "custom_components.ivent.config_flow.async_list_local_addresses",
            AsyncMock(return_value=listed),
        ),
        patch(
            "custom_components.ivent.config_flow.async_list_local_ipv4_networks",
            AsyncMock(return_value=networks),
        ),
        patch(
            "custom_components.ivent.config_flow.async_auto_discover_location",
            listen,
        ),
        patch(
            "custom_components.ivent.async_setup_entry",
            return_value=True,
        ),
    ):
        result = await _async_open_menu(hass)
        result = await _async_choose(hass, result["flow_id"], "discovery")
        if result["type"] is FlowResultType.SHOW_PROGRESS:
            assert (
                await _async_wait_until_progress_finishes(hass, result["flow_id"])
                is None
            )
        await hass.async_block_till_done()

    entries = hass.config_entries.async_entries(DOMAIN)
    assert entries[0].data[CONF_LOCAL_IP] == IVENT_LAN_IP


def _hybrid_udp_sockets(
    created: list[socket.socket],
) -> Callable[..., socket.socket | MagicMock]:
    """Bind a real wildcard listen socket and mock every other UDP bind."""
    real_create = create_udp_socket

    def _create_socket(
        local_addr: tuple[str, int] = ("0.0.0.0", 1028),
        *,
        allow_broadcast: bool = True,
        reuse_port: bool = False,
    ) -> socket.socket | MagicMock:
        if local_addr[0] == "0.0.0.0":
            sock = real_create(
                local_addr,
                allow_broadcast=allow_broadcast,
                reuse_port=reuse_port,
            )
            created.append(sock)
            return sock
        sock = MagicMock()
        sock.close = MagicMock()
        sock.bind_addr = local_addr
        return sock

    return _create_socket


async def test_real_progress_wait_creates_entry_from_group_state(
    hass: HomeAssistant,
    mock_ivent_client: MagicMock,
    socket_enabled: None,
) -> None:
    """Test a real listen shows progress, then creates an entry after capture."""
    created: list[socket.socket] = []
    listed = [LocalIPv4("lo-test", "127.0.0.1")]
    networks = [LocalIPv4Network("lo-test", "127.0.0.1", 8)]
    with (
        patch(
            "custom_components.ivent.config_flow.async_list_local_addresses",
            AsyncMock(return_value=listed),
        ),
        patch(
            "custom_components.ivent.config_flow.async_list_local_ipv4_networks",
            AsyncMock(return_value=networks),
        ),
        patch(
            "custom_components.ivent.network.create_udp_socket",
            side_effect=_hybrid_udp_sockets(created),
        ),
        patch(
            "custom_components.ivent.async_setup_entry",
            return_value=True,
        ),
    ):
        result = await _async_open_menu(hass)
        flow_id = result["flow_id"]
        result = await _async_choose(hass, flow_id, "discovery")
        assert result["type"] is FlowResultType.SHOW_PROGRESS
        assert result["step_id"] == "discovery"
        await asyncio.sleep(0.05)
        _send_udp(_group_state_datagram(TEST_LOCATION_ID))
        finished = await _async_wait_until_progress_finishes(hass, flow_id)
        await hass.async_block_till_done()

    assert finished is not None
    assert finished["type"] is FlowResultType.CREATE_ENTRY
    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    assert entries[0].data == {
        CONF_LOCATION_ID: str(TEST_LOCATION_ID),
        CONF_BROADCAST_ADDR: TEST_BROADCAST_ADDR,
        CONF_LOCAL_IP: "127.0.0.1",
    }
    assert created
    assert created[0].fileno() == -1
    mock_ivent_client.discover.assert_awaited()
    assert mock_ivent_client.local_ip == "127.0.0.1"


async def test_real_progress_wait_unmatched_source_offers_manual_entry(
    hass: HomeAssistant,
    mock_ivent_client: MagicMock,
    socket_enabled: None,
) -> None:
    """Test a real listen shows progress, then offers manual entry if unmatched."""
    created: list[socket.socket] = []
    with patch(
        "custom_components.ivent.network.create_udp_socket",
        side_effect=_hybrid_udp_sockets(created),
    ):
        result = await _async_open_menu(hass)
        flow_id = result["flow_id"]
        result = await _async_choose(hass, flow_id, "discovery")
        assert result["type"] is FlowResultType.SHOW_PROGRESS
        await asyncio.sleep(0.05)
        _send_udp(_group_state_datagram(TEST_LOCATION_ID))
        result = await _async_wait_until_progress_finishes(hass, flow_id)
        assert result is not None
        assert result["type"] is FlowResultType.MENU
        assert result["step_id"] == "discovery_failed"
        result = await _async_choose(hass, flow_id, "manual")

    assert result["type"] is FlowResultType.FORM
    assert _schema_marker(result, CONF_LOCATION_ID).description == {
        "suggested_value": str(TEST_LOCATION_ID)
    }
    assert created[0].fileno() == -1
    assert hass.config_entries.async_entries(DOMAIN) == []
    mock_ivent_client.discover.assert_not_awaited()


async def test_real_progress_wait_timeout_offers_fallback(
    hass: HomeAssistant,
    mock_ivent_client: MagicMock,
    socket_enabled: None,
) -> None:
    """Test a real listen timeout finishes progress and offers the fallback menu."""
    created: list[socket.socket] = []
    with (
        patch(
            "custom_components.ivent.config_flow.DISCOVERY_TIMEOUT",
            0.05,
        ),
        patch(
            "custom_components.ivent.network.create_udp_socket",
            side_effect=_hybrid_udp_sockets(created),
        ),
    ):
        result = await _async_open_menu(hass)
        flow_id = result["flow_id"]
        result = await _async_choose(hass, flow_id, "discovery")
        assert result["type"] is FlowResultType.SHOW_PROGRESS
        result = await _async_wait_until_progress_finishes(hass, flow_id)

    assert result is not None
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "discovery_failed"
    assert list(result["menu_options"]) == ["discovery", "manual"]
    assert created[0].fileno() == -1
    assert hass.config_entries.async_entries(DOMAIN) == []


async def test_real_progress_wait_already_configured_aborts(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
    socket_enabled: None,
) -> None:
    """Test a real listen abort after progress when the location is configured."""
    mock_config_entry.add_to_hass(hass)
    created: list[socket.socket] = []
    listed = [LocalIPv4("lo-test", "127.0.0.1")]
    networks = [LocalIPv4Network("lo-test", "127.0.0.1", 8)]
    with (
        patch(
            "custom_components.ivent.config_flow.async_list_local_addresses",
            AsyncMock(return_value=listed),
        ),
        patch(
            "custom_components.ivent.config_flow.async_list_local_ipv4_networks",
            AsyncMock(return_value=networks),
        ),
        patch(
            "custom_components.ivent.network.create_udp_socket",
            side_effect=_hybrid_udp_sockets(created),
        ),
    ):
        result = await _async_open_menu(hass)
        flow_id = result["flow_id"]
        result = await _async_choose(hass, flow_id, "discovery")
        assert result["type"] is FlowResultType.SHOW_PROGRESS
        await asyncio.sleep(0.05)
        _send_udp(_group_state_datagram(TEST_LOCATION_ID))
        finished = await _async_wait_until_progress_finishes(hass, flow_id)

    assert finished is not None
    assert finished["type"] is FlowResultType.ABORT
    assert finished["reason"] == "already_configured"
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1
    assert created[0].fileno() == -1
    mock_ivent_client.start.assert_not_awaited()
