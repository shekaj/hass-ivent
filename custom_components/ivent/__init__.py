"""The i-Vent Smart Ventilation integration."""

from __future__ import annotations

from homeassistant.const import EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers import entity_registry as er

from pyivent import (
    DEFAULT_PORT,
    IVentClient,
    IVentConnectionError,
    IVentTimeoutError,
    create_udp_socket,
)

from .const import CONF_BROADCAST_ADDR, CONF_LOCAL_IP, CONF_LOCATION_ID, DOMAIN
from .coordinator import IVentConfigEntry, IVentCoordinator, async_discover_master
from .network import (
    async_bound_discovery_client,
    async_list_local_addresses,
    async_resolve_network,
)

PLATFORMS: list[Platform] = [
    Platform.FAN,
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
    Platform.SWITCH,
    Platform.BUTTON,
    Platform.SELECT,
]

__all__ = ["PLATFORMS", "IVentConfigEntry", "async_setup_entry", "async_unload_entry"]

# (platform, unique_id suffix) for entities this integration no longer creates.
_LEGACY_ENTITY_UNIQUE_ID_SUFFIXES: tuple[tuple[Platform, str], ...] = (
    (Platform.BINARY_SENSOR, "_reverse_flow"),
    (Platform.SENSOR, "_status"),
)


@callback
def _async_remove_legacy_entities(
    hass: HomeAssistant,
    entry: IVentConfigEntry,
) -> None:
    """Drop registry rows for entities this integration no longer creates."""
    registry = er.async_get(hass)
    for entity_entry in registry.entities.get_entries_for_config_entry_id(
        entry.entry_id
    ):
        unique_id = entity_entry.unique_id
        for domain, suffix in _LEGACY_ENTITY_UNIQUE_ID_SUFFIXES:
            if entity_entry.domain == domain and unique_id.endswith(suffix):
                registry.async_remove(entity_entry.entity_id)
                break


async def _async_require_stored_local_ip(
    hass: HomeAssistant,
    entry: IVentConfigEntry,
) -> str:
    """Return the stored local address when it is currently listed."""
    stored = str(entry.data.get(CONF_LOCAL_IP) or "").strip()
    listed = {item.address for item in await async_list_local_addresses(hass)}
    if (stored) and (stored in listed):
        return stored
    if stored:
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="missing_local_ip",
            translation_placeholders={"local_ip": stored},
        )
    raise ConfigEntryError(
        translation_domain=DOMAIN,
        translation_key="missing_local_ip_unset",
    )


async def async_setup_entry(hass: HomeAssistant, entry: IVentConfigEntry) -> bool:
    """Set up i-Vent Smart Ventilation from a config entry."""
    location_id = int(entry.data[CONF_LOCATION_ID])
    local_ip = await _async_require_stored_local_ip(hass, entry)
    _resolved_local_ip, default_broadcast = await async_resolve_network(hass)
    broadcast_addr: str = entry.data.get(CONF_BROADCAST_ADDR) or default_broadcast

    try:
        async with async_bound_discovery_client(
            location_id=location_id,
            local_ip=local_ip,
            broadcast_addr=broadcast_addr,
        ) as discovery_client:
            hello = await async_discover_master(discovery_client)
    except OSError as err:
        raise ConfigEntryNotReady(
            f"Unable to bind UDP port {DEFAULT_PORT}: {err}"
        ) from err
    except IVentConnectionError as err:
        raise ConfigEntryNotReady(
            f"Unable to start i-Vent discovery for location {location_id}: {err}"
        ) from err
    except IVentTimeoutError as err:
        raise ConfigEntryNotReady(
            f"Unable to discover i-Vent master for location {location_id}: {err}"
        ) from err

    try:
        sock = create_udp_socket(
            ("0.0.0.0", DEFAULT_PORT),
            allow_broadcast=True,
            reuse_port=False,
        )
    except OSError as err:
        raise ConfigEntryNotReady(
            f"Unable to bind UDP port {DEFAULT_PORT}: {err}"
        ) from err

    client = IVentClient(
        location_id=location_id,
        local_ip=local_ip,
        broadcast_addr=broadcast_addr,
        master_ip=hello.ip,
        master_mac=hello.mac,
        sock=sock,
    )
    coordinator: IVentCoordinator | None = None

    async def _async_release_setup_client() -> None:
        """Close the client, then the socket. Both closes are safe to repeat."""
        if coordinator is not None:
            await coordinator.async_release()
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

    coordinator = IVentCoordinator(hass, entry, client, sock)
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

    _async_remove_legacy_entities(hass, entry)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: IVentConfigEntry) -> bool:
    """Unload an i-Vent Smart Ventilation config entry."""
    coordinator = entry.runtime_data
    unload_ok = False
    try:
        unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    finally:
        # Failed unload skips async_on_unload, so this path must release the
        # client even when platform unload returns false or raises.
        try:
            await coordinator.async_release()
        finally:
            if not unload_ok:
                await coordinator.async_shutdown()
    return unload_ok
