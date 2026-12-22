"""The i-Vent Smart Ventilation integration."""

from __future__ import annotations

from homeassistant.const import EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import Event, HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady

from pyivent import (
    DEFAULT_PORT,
    IVentClient,
    IVentConnectionError,
    IVentTimeoutError,
    create_udp_socket,
)

from .const import CONF_BROADCAST_ADDR, CONF_LOCATION_ID
from .coordinator import IVentConfigEntry, IVentCoordinator, async_discover_master
from .network import async_resolve_network

PLATFORMS: list[Platform] = [
    Platform.FAN,
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
]

__all__ = ["PLATFORMS", "IVentConfigEntry", "async_setup_entry", "async_unload_entry"]


async def async_setup_entry(hass: HomeAssistant, entry: IVentConfigEntry) -> bool:
    """Set up i-Vent Smart Ventilation from a config entry."""
    location_id = int(entry.data[CONF_LOCATION_ID])
    local_ip, default_broadcast = await async_resolve_network(hass)
    broadcast_addr: str = entry.data.get(CONF_BROADCAST_ADDR) or default_broadcast

    try:
        sock = create_udp_socket(
            ("0.0.0.0", DEFAULT_PORT),
            allow_broadcast=True,
            reuse_port=True,
        )
    except OSError as err:
        raise ConfigEntryNotReady(
            f"Unable to bind UDP port {DEFAULT_PORT}: {err}"
        ) from err

    client = IVentClient(
        location_id=location_id,
        local_ip=local_ip,
        broadcast_addr=broadcast_addr,
        sock=sock,
    )
    coordinator: IVentCoordinator | None = None

    async def _async_release_setup_client() -> None:
        """Close the client, then the socket. Both closes are safe to repeat."""
        if coordinator is not None:
            await coordinator.async_close()
        else:
            await client.close()
        sock.close()

    # Setup failure runs these callbacks. async_unload_entry is not called then.
    entry.async_on_unload(_async_release_setup_client)

    try:
        await client.start()
    except (OSError, IVentConnectionError) as err:
        await _async_release_setup_client()
        raise ConfigEntryNotReady(f"Unable to start i-Vent UDP client: {err}") from err

    try:
        await async_discover_master(client)
    except (IVentConnectionError, IVentTimeoutError) as err:
        await _async_release_setup_client()
        raise ConfigEntryNotReady(
            f"Unable to discover i-Vent master for location {location_id}: {err}"
        ) from err

    coordinator = IVentCoordinator(hass, entry, client)
    try:
        await coordinator.async_config_entry_first_refresh()
    except Exception:
        await _async_release_setup_client()
        raise

    coordinator.async_subscribe_pushes()
    entry.runtime_data = coordinator

    loaded_coordinator = coordinator

    async def _async_handle_stop(_event: Event) -> None:
        await loaded_coordinator.async_close()

    entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _async_handle_stop)
    )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: IVentConfigEntry) -> bool:
    """Unload an i-Vent Smart Ventilation config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        await entry.runtime_data.async_close()
    return unload_ok
