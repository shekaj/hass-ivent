"""Tests for Home Assistant network/broadcast address resolution."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

from homeassistant.core import HomeAssistant

from custom_components.ivent.network import async_resolve_network


async def test_resolve_network_prefers_default_adapter(hass: HomeAssistant) -> None:
    """Test that the default enabled adapter's subnet broadcast is preferred."""
    adapters = [
        {
            "name": "lo0",
            "index": 1,
            "enabled": True,
            "auto": False,
            "default": False,
            "ipv4": [{"address": "127.0.0.1", "network_prefix": 8}],
            "ipv6": [],
        },
        {
            "name": "en1",
            "index": 2,
            "enabled": True,
            "auto": True,
            "default": False,
            "ipv4": [{"address": "192.168.50.10", "network_prefix": 24}],
            "ipv6": [],
        },
        {
            "name": "en0",
            "index": 3,
            "enabled": True,
            "auto": True,
            "default": True,
            "ipv4": [{"address": "198.51.100.42", "network_prefix": 22}],
            "ipv6": [],
        },
    ]

    with patch(
        "custom_components.ivent.network.network.async_get_adapters",
        AsyncMock(return_value=adapters),
    ):
        local_ip, broadcast_addr = await async_resolve_network(hass)

    assert local_ip == "198.51.100.42"
    assert broadcast_addr == "198.51.103.255"


async def test_resolve_network_fallback_when_no_enabled_adapter(
    hass: HomeAssistant,
) -> None:
    """Test fallback to limited broadcast when no usable adapter exists."""
    adapters = [
        {
            "name": "en0",
            "index": 1,
            "enabled": False,
            "auto": False,
            "default": True,
            "ipv4": [{"address": "192.168.1.10", "network_prefix": 24}],
            "ipv6": [],
        }
    ]

    with patch(
        "custom_components.ivent.network.network.async_get_adapters",
        AsyncMock(return_value=adapters),
    ):
        local_ip, broadcast_addr = await async_resolve_network(hass)

    assert local_ip == "0.0.0.0"
    assert broadcast_addr == "255.255.255.255"
