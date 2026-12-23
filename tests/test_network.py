"""Tests for Home Assistant network/broadcast address resolution."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

from homeassistant.core import HomeAssistant

from custom_components.ivent.network import (
    LocalIPv4,
    LocalIPv4Network,
    async_list_local_addresses,
    async_list_local_ipv4_networks,
    async_resolve_network,
    choose_local_ip_for_source,
    suggested_local_ip,
)


def _adapter(
    name: str,
    ipv4: list[dict[str, Any]],
    *,
    enabled: bool = True,
    default: bool = False,
    index: int = 1,
) -> dict[str, Any]:
    """Return a Home Assistant adapter fixture."""
    return {
        "name": name,
        "index": index,
        "enabled": enabled,
        "auto": enabled,
        "default": default,
        "ipv4": ipv4,
        "ipv6": [],
    }


async def test_resolve_network_prefers_default_adapter(hass: HomeAssistant) -> None:
    """Test that the default enabled adapter's subnet broadcast is preferred."""
    adapters = [
        _adapter("lo0", [{"address": "127.0.0.1", "network_prefix": 8}], index=1),
        _adapter(
            "en1",
            [{"address": "192.168.50.10", "network_prefix": 24}],
            index=2,
        ),
        _adapter(
            "en0",
            [{"address": "198.51.100.42", "network_prefix": 22}],
            default=True,
            index=3,
        ),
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
        _adapter(
            "en0",
            [{"address": "192.168.1.10", "network_prefix": 24}],
            enabled=False,
            default=True,
        )
    ]

    with patch(
        "custom_components.ivent.network.network.async_get_adapters",
        AsyncMock(return_value=adapters),
    ):
        local_ip, broadcast_addr = await async_resolve_network(hass)

    assert local_ip == "0.0.0.0"
    assert broadcast_addr == "255.255.255.255"
    assert suggested_local_ip(local_ip, []) is None


async def test_list_local_addresses_omits_loopback_and_disabled(
    hass: HomeAssistant,
) -> None:
    """Test the address list keeps only enabled non-loopback IPv4 addresses."""
    adapters = [
        _adapter("lo0", [{"address": "127.0.0.1", "network_prefix": 8}], index=1),
        _adapter(
            "en1",
            [{"address": "192.168.50.10", "network_prefix": 24}],
            enabled=False,
            index=2,
        ),
        _adapter(
            "en0",
            [{"address": "198.51.100.42", "network_prefix": 24}],
            default=True,
            index=3,
        ),
        _adapter(
            "en2",
            [{"address": "0.0.0.0", "network_prefix": 0}],
            index=4,
        ),
    ]

    with patch(
        "custom_components.ivent.network.network.async_get_adapters",
        AsyncMock(return_value=adapters),
    ):
        addresses = await async_list_local_addresses(hass)

    assert addresses == [LocalIPv4("en0", "198.51.100.42")]


async def test_list_local_addresses_includes_second_address_on_default_adapter(
    hass: HomeAssistant,
) -> None:
    """Test a default adapter with two IPv4 addresses returns both, in order."""
    adapters = [
        _adapter(
            "en0",
            [
                {"address": "198.51.100.42", "network_prefix": 24},
                {"address": "198.51.100.43", "network_prefix": 24},
            ],
            default=True,
        )
    ]

    with patch(
        "custom_components.ivent.network.network.async_get_adapters",
        AsyncMock(return_value=adapters),
    ):
        addresses = await async_list_local_addresses(hass)
        local_ip, _broadcast_addr = await async_resolve_network(hass)

    assert addresses == [
        LocalIPv4("en0", "198.51.100.42"),
        LocalIPv4("en0", "198.51.100.43"),
    ]
    assert local_ip == "198.51.100.42"
    assert suggested_local_ip(local_ip, addresses) == "198.51.100.42"


async def test_list_local_addresses_includes_link_local(hass: HomeAssistant) -> None:
    """Test link-local IPv4 addresses stay choosable."""
    adapters = [
        _adapter(
            "en0",
            [{"address": "169.254.10.5", "network_prefix": 16}],
            default=True,
        )
    ]

    with patch(
        "custom_components.ivent.network.network.async_get_adapters",
        AsyncMock(return_value=adapters),
    ):
        addresses = await async_list_local_addresses(hass)

    assert addresses == [LocalIPv4("en0", "169.254.10.5")]


async def test_list_local_ipv4_networks_includes_prefixes(
    hass: HomeAssistant,
) -> None:
    """Test prefix listing keeps enabled non-loopback IPv4 addresses."""
    adapters = [
        _adapter("lo0", [{"address": "127.0.0.1", "network_prefix": 8}], index=1),
        _adapter(
            "en0",
            [{"address": "10.0.0.5", "network_prefix": 24}],
            default=True,
            index=2,
        ),
        _adapter(
            "en1",
            [{"address": "192.168.10.5", "network_prefix": 24}],
            index=3,
        ),
    ]

    with patch(
        "custom_components.ivent.network.network.async_get_adapters",
        AsyncMock(return_value=adapters),
    ):
        networks = await async_list_local_ipv4_networks(hass)

    assert networks == [
        LocalIPv4Network("en0", "10.0.0.5", 24),
        LocalIPv4Network("en1", "192.168.10.5", 24),
    ]


def test_choose_local_ip_prefers_matching_subnet_over_default() -> None:
    """Test a master source on the i-Vent LAN chooses that LAN address."""
    networks = [
        LocalIPv4Network("en0", "10.0.0.5", 24),
        LocalIPv4Network("en1", "192.168.10.5", 24),
    ]

    chosen = choose_local_ip_for_source("192.168.10.10", networks)

    assert chosen == "192.168.10.5"
    assert chosen != "10.0.0.5"


def test_choose_local_ip_prefers_longest_matching_prefix() -> None:
    """Test the longest containing prefix wins."""
    networks = [
        LocalIPv4Network("en0", "192.168.1.5", 16),
        LocalIPv4Network("en1", "192.168.10.5", 24),
    ]

    assert choose_local_ip_for_source("192.168.10.10", networks) == "192.168.10.5"


def test_choose_local_ip_returns_none_when_unmatched_or_tied() -> None:
    """Test unmatched and tied prefixes cannot choose a local address."""
    unmatched = [LocalIPv4Network("en0", "10.0.0.5", 24)]
    tied = [
        LocalIPv4Network("en0", "192.168.10.5", 24),
        LocalIPv4Network("en0", "192.168.10.6", 24),
    ]

    assert choose_local_ip_for_source("192.168.10.10", unmatched) is None
    assert choose_local_ip_for_source("192.168.10.10", tied) is None
