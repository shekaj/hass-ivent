"""Network helpers for creating i-Vent UDP clients inside Home Assistant."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import ipaddress
from typing import NamedTuple

from homeassistant.components import network
from homeassistant.core import HomeAssistant

from pyivent import DEFAULT_PORT, IVentClient, create_udp_socket


class LocalIPv4(NamedTuple):
    """One enabled non-loopback IPv4 address and the adapter that owns it."""

    adapter: str
    address: str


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
