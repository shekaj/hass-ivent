"""Network helpers for creating i-Vent UDP clients inside Home Assistant."""

from __future__ import annotations

import ipaddress

from homeassistant.components import network
from homeassistant.core import HomeAssistant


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
