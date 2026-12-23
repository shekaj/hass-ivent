"""Network helpers for creating i-Vent UDP clients inside Home Assistant."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
import ipaddress
import logging
from typing import NamedTuple

from homeassistant.components import network
from homeassistant.core import HomeAssistant

from pyivent import DEFAULT_PORT, IVentClient, IVentProtocolError, create_udp_socket
from pyivent.codec import decode_datagram

_LOGGER = logging.getLogger(__name__)

GROUP_STATE_TYPE = 6


class LocalIPv4(NamedTuple):
    """One enabled non-loopback IPv4 address and the adapter that owns it."""

    adapter: str
    address: str


class LocalIPv4Network(NamedTuple):
    """One enabled non-loopback IPv4 address and its adapter prefix."""

    adapter: str
    address: str
    prefix: int


class GroupStateCapture(NamedTuple):
    """A captured GroupState location id and the datagram's UDP source host."""

    location_id: int
    source_host: str


async def async_list_local_addresses(hass: HomeAssistant) -> list[LocalIPv4]:
    """Return each enabled non-loopback IPv4 in Home Assistant adapter order."""
    adapters = await network.async_get_adapters(hass)
    addresses: list[LocalIPv4] = []

    for adapter in adapters:
        if not adapter["enabled"]:
            continue
        for ipv4 in adapter["ipv4"]:
            address = ipv4["address"]
            ip = ipaddress.IPv4Address(address)
            if ip.is_loopback or ip == ipaddress.IPv4Address("0.0.0.0"):
                continue
            addresses.append(LocalIPv4(adapter["name"], address))

    return addresses


async def async_list_local_ipv4_networks(
    hass: HomeAssistant,
) -> list[LocalIPv4Network]:
    """Return each enabled non-loopback IPv4 with its adapter prefix."""
    adapters = await network.async_get_adapters(hass)
    networks: list[LocalIPv4Network] = []

    for adapter in adapters:
        if not adapter["enabled"]:
            continue
        for ipv4 in adapter["ipv4"]:
            address = ipv4["address"]
            ip = ipaddress.IPv4Address(address)
            if ip.is_loopback or ip == ipaddress.IPv4Address("0.0.0.0"):
                continue
            networks.append(
                LocalIPv4Network(
                    adapter["name"],
                    address,
                    int(ipv4["network_prefix"]),
                )
            )

    return networks


def choose_local_ip_for_source(
    source_host: str,
    networks: Sequence[LocalIPv4Network],
) -> str | None:
    """Return the unique longest-prefix local address that contains source_host."""
    try:
        source = ipaddress.IPv4Address(source_host)
    except ValueError:
        return None

    matches: list[tuple[int, str]] = []
    for item in networks:
        network_prefix = ipaddress.IPv4Network(
            f"{item.address}/{item.prefix}",
            strict=False,
        )
        if source in network_prefix:
            matches.append((item.prefix, item.address))

    if not matches:
        return None

    longest = max(prefix for prefix, _address in matches)
    chosen = [address for prefix, address in matches if prefix == longest]
    if len(chosen) != 1:
        return None
    return chosen[0]


def parse_group_state_datagram(
    data: bytes,
    addr: tuple[object, ...],
) -> GroupStateCapture | None:
    """Return a capture when data is a usable type-6 GroupState from an IPv4 host."""
    if not addr:
        return None
    source_host = str(addr[0])
    try:
        ipaddress.IPv4Address(source_host)
    except ValueError:
        return None

    try:
        datagram = decode_datagram(data)
    except IVentProtocolError:
        return None

    if datagram.type != GROUP_STATE_TYPE or not datagram.HasField("announce"):
        return None

    announce = datagram.announce
    if announce.WhichOneof("payload") != "group_state":
        return None
    if not announce.HasField("location_id"):
        return None

    location_id = int(announce.location_id)
    if location_id <= 0:
        return None
    return GroupStateCapture(location_id, source_host)


async def async_listen_for_group_state(
    *,
    wait_seconds: float,
) -> GroupStateCapture | None:
    """Listen on UDP 0.0.0.0:1028 for the first valid GroupState push.

    Returns the capture, or None when the wait times out. Raises OSError when
    the listen socket cannot bind. The listen socket is closed before return.
    """
    sock = create_udp_socket(
        ("0.0.0.0", DEFAULT_PORT),
        allow_broadcast=True,
        reuse_port=False,
    )
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[tuple[bytes, tuple[object, ...]]] = asyncio.Queue()
    transport: asyncio.DatagramTransport | None = None

    class _ListenProtocol(asyncio.DatagramProtocol):
        def datagram_received(
            self,
            data: bytes,
            addr: tuple[str, int],
        ) -> None:
            queue.put_nowait((data, addr))

        def error_received(self, exc: Exception) -> None:
            _LOGGER.debug("Auto-discovery UDP error received: %s", exc)

    try:
        transport, _protocol = await loop.create_datagram_endpoint(
            _ListenProtocol,
            sock=sock,
        )
        async with asyncio.timeout(wait_seconds):
            while True:
                data, addr = await queue.get()
                capture = parse_group_state_datagram(data, addr)
                if capture is not None:
                    return capture
    except TimeoutError:
        return None
    finally:
        if transport is not None:
            transport.close()
        else:
            sock.close()


async def async_resolve_network(hass: HomeAssistant) -> tuple[str, str]:
    """Return (local_ip, broadcast_addr) inferred from Home Assistant's IPv4 adapter.

    Prefers the default enabled non-loopback IPv4 adapter, falling back to any
    other enabled non-loopback IPv4 adapter and finally ("0.0.0.0", "255.255.255.255").
    """
    adapters = await network.async_get_adapters(hass)
    fallback: tuple[str, str] | None = None

    for adapter in adapters:
        if not adapter["enabled"]:
            continue
        for ipv4 in adapter["ipv4"]:
            address = ipv4["address"]
            prefix = ipv4["network_prefix"]
            interface = ipaddress.IPv4Interface(f"{address}/{prefix}")
            if interface.ip.is_loopback:
                continue
            resolved = (address, str(interface.network.broadcast_address))
            if adapter["default"]:
                return resolved
            if fallback is None:
                fallback = resolved

    return fallback if fallback is not None else ("0.0.0.0", "255.255.255.255")


def suggested_local_ip(
    resolved_local_ip: str,
    addresses: list[LocalIPv4],
) -> str | None:
    """Return the address async_resolve_network would choose when it is listed."""
    listed = {item.address for item in addresses}
    if resolved_local_ip in listed:
        return resolved_local_ip
    return None


@asynccontextmanager
async def async_bound_discovery_client(
    *,
    location_id: int,
    local_ip: str,
    broadcast_addr: str,
) -> AsyncIterator[IVentClient]:
    """Start a short-lived client bound to local_ip and UDP port 1028."""
    sock = create_udp_socket(
        (local_ip, DEFAULT_PORT),
        allow_broadcast=True,
        reuse_port=False,
    )
    client = IVentClient(
        location_id=location_id,
        local_ip=local_ip,
        broadcast_addr=broadcast_addr,
        sock=sock,
    )
    try:
        await client.start()
        yield client
    finally:
        await client.close()
        sock.close()
