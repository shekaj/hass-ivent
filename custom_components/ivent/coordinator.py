"""DataUpdateCoordinator for the i-Vent Smart Ventilation integration."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field, replace
import logging
import socket

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from pyivent import (
    BuzzerWorkMode,
    Device,
    DeviceStatus,
    Group,
    GroupStateUpdate,
    Hello,
    IVentAckError,
    IVentClient,
    IVentError,
    IVentTimeoutError,
    LedWorkMode,
    RemoteControl,
)

from .const import (
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    LIST_PAGE_LIMIT,
    MANUFACTURER,
)

_LOGGER = logging.getLogger(__name__)


async def async_discover_master(client: IVentClient) -> Hello:
    """Discover the location master, cache the Hello, and log the result."""
    try:
        hello = await client.discover()
    except IVentError:
        _LOGGER.debug(
            "Failed to discover i-Vent master for location %s",
            client.location_id,
            exc_info=True,
        )
        raise
    _LOGGER.debug(
        "Discovered i-Vent master %s (%s) for location %s",
        hello.ip,
        hello.mac,
        client.location_id,
    )
    return hello


def group_device_identifier(location_id: int, group_id: int) -> tuple[str, str]:
    """Return the stable device registry identifier for a ventilation group."""
    return (DOMAIN, f"{location_id}_group_{group_id}")


def unit_device_identifier(mac: str) -> tuple[str, str]:
    """Return the stable device registry identifier for a ventilation unit."""
    return (DOMAIN, dr.format_mac(mac))


def group_display_name(group: Group) -> str:
    """Return the default display name for a ventilation group."""
    return group.name.strip() or f"Group {group.id}"


def unit_display_name(device: Device) -> str:
    """Return the default display name for a ventilation unit."""
    return device.name.strip() or dr.format_mac(device.mac)


async def async_fetch_paged_list[ItemT](
    fetch: Callable[..., Awaitable[list[ItemT]]],
) -> list[ItemT]:
    """Read a full group or unit list in pages of LIST_PAGE_LIMIT."""
    items: list[ItemT] = []
    offset = 0
    while True:
        page = await fetch(offset=offset, limit=LIST_PAGE_LIMIT)
        items.extend(page)
        if len(page) != LIST_PAGE_LIMIT:
            return items
        offset += LIST_PAGE_LIMIT


@dataclass(frozen=True, slots=True)
class IVentGroup(Group):
    """A ventilation group together with its LED and buzzer modes."""

    led_mode: int = field(kw_only=True)
    buzzer_mode: int = field(kw_only=True)


async def _async_fetch_groups(client: IVentClient) -> dict[int, IVentGroup]:
    """Read the group list and complete each group with its details."""
    groups: dict[int, IVentGroup] = {}
    for group in await async_fetch_paged_list(client.get_groups):
        detail = await client.get_group_detail(group.id)
        groups[group.id] = IVentGroup(
            id=group.id,
            name=group.name,
            remote=group.remote,
            profile=group.profile,
            live_cycle_a=group.live_cycle_a,
            live_cycle_b=group.live_cycle_b,
            trailing=group.trailing,
            led_mode=detail.led_mode,
            buzzer_mode=detail.buzzer_mode,
        )
    return groups


@dataclass(frozen=True, slots=True)
class IVentData:
    """Snapshot of state for an i-Vent location."""

    groups: dict[int, IVentGroup]
    devices: dict[str, Device]


@contextmanager
def _translate_command_errors() -> Iterator[None]:
    """Map pyivent write errors to translated Home Assistant errors."""
    try:
        yield
    except IVentAckError as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="command_rejected",
            translation_placeholders={"status": str(err.status)},
        ) from err
    except IVentTimeoutError as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="command_timeout",
        ) from err
    except IVentError as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="command_failed",
            translation_placeholders={"error": str(err)},
        ) from err


class IVentCoordinator(DataUpdateCoordinator[IVentData]):
    """Coordinate local push updates and polling for an i-Vent location."""

    config_entry: IVentConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: IVentConfigEntry,
        client: IVentClient,
        sock: socket.socket,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=f"{DOMAIN}_{config_entry.unique_id or config_entry.entry_id}",
            update_interval=DEFAULT_SCAN_INTERVAL,
        )
        self.client = client
        self.sock = sock
        self.group_device_ids: dict[int, str] = {}
        self.unit_parent_device_ids: dict[str, str] = {}
        self._group_push_seq: dict[int, int] = {}
        self._groups_restored_by_push: set[int] = set()
        self._unsub_group_state: Callable[[], None] | None = None

    @callback
    def group_was_restored_by_push(self, group_id: int) -> bool:
        """Return True if a GroupState push restored this group after a failed poll."""
        return group_id in self._groups_restored_by_push

    @callback
    def _async_sync_device_registry(
        self,
        groups: Mapping[int, Group],
        devices: dict[str, Device],
    ) -> None:
        """Create, update, reparent, or remove group and unit device entries."""
        device_registry = dr.async_get(self.hass)
        entry_id = self.config_entry.entry_id
        location_id = self.client.location_id

        group_device_ids: dict[int, str] = {}
        for group in groups.values():
            entry = device_registry.async_get_or_create(
                config_entry_id=entry_id,
                identifiers={group_device_identifier(location_id, group.id)},
                manufacturer=MANUFACTURER,
                model="Ventilation Group",
                name=group_display_name(group),
            )
            group_device_ids[group.id] = entry.id
        self.group_device_ids = group_device_ids

        unit_parent_device_ids: dict[str, str] = {}
        for mac, device in devices.items():
            identifier = unit_device_identifier(mac)
            unit_name = unit_display_name(device)
            group_device_id = group_device_ids.get(device.group_id)
            existing_child = device_registry.async_get_child_device_by_identifier(
                identifier, entry_id
            )

            if group_device_id is not None:
                if (
                    existing_child is not None
                    and existing_child.parent_device_id != group_device_id
                ):
                    _LOGGER.debug(
                        "Unit %s moved to group 0x%08x; reparenting child device",
                        mac,
                        device.group_id,
                    )
                    device_registry.async_remove_device(existing_child.id)
                child_entry = device_registry.async_get_or_create_child(
                    config_entry_id=entry_id,
                    identifiers={identifier},
                    name=unit_name,
                    parent_device_id=group_device_id,
                )
                unit_parent_device_ids[mac] = child_entry.parent_device_id
            else:
                if existing_child is not None:
                    device_registry.async_remove_device(existing_child.id)
                device_registry.async_get_or_create(
                    config_entry_id=entry_id,
                    identifiers={identifier},
                    connections={(dr.CONNECTION_NETWORK_MAC, mac)},
                    manufacturer=MANUFACTURER,
                    model="Ventilation Unit",
                    name=unit_name,
                    sw_version=str(device.firmware_version),
                )
        self.unit_parent_device_ids = unit_parent_device_ids

        live_identifiers = {
            group_device_identifier(location_id, group_id) for group_id in groups
        } | {unit_device_identifier(mac) for mac in devices}

        for child in list(device_registry.child_devices):
            if child.config_entry_id == entry_id and child.identifiers.isdisjoint(
                live_identifiers
            ):
                device_registry.async_remove_device(child.id)

        for device_entry in list(device_registry.devices):
            if (
                device_entry.config_entry_id == entry_id
                and device_entry.identifiers.isdisjoint(live_identifiers)
            ):
                device_registry.async_remove_device(device_entry.id)

        for group_id in tuple(self._group_push_seq):
            if group_id not in groups:
                del self._group_push_seq[group_id]
        self._groups_restored_by_push.intersection_update(groups)

    def async_subscribe_pushes(self) -> None:
        """Subscribe to unsolicited GroupState UDP broadcasts."""
        if self._unsub_group_state is None:
            self._unsub_group_state = self.client.on_group_state(
                self._handle_group_state
            )

    @callback
    def _handle_group_state(self, update: GroupStateUpdate) -> None:
        """Apply an incoming GroupState push to coordinator data and entities."""
        existing = self.data.groups.get(update.group_id)
        if existing is None:
            if not self.last_update_success:
                _LOGGER.debug(
                    "Received push for unknown group 0x%08x after failed poll; "
                    "waiting for the next poll",
                    update.group_id,
                )
                return
            _LOGGER.debug(
                "Received push for unknown group 0x%08x; requesting refresh",
                update.group_id,
            )
            self.hass.async_create_task(self.async_request_refresh())
            return

        self._group_push_seq[update.group_id] = (
            self._group_push_seq.get(update.group_id, 0) + 1
        )
        updated = replace(
            self.data,
            groups={
                **self.data.groups,
                update.group_id: replace(existing, remote=update.remote),
            },
        )
        if not self.last_update_success:
            # Publish only this group. async_set_updated_data would mark the
            # coordinator successful and make unit diagnostics available.
            self._groups_restored_by_push.add(update.group_id)
            self.data = updated
            self.async_update_listeners()
            return
        self.async_set_updated_data(updated)

    async def async_set_group_remote(
        self,
        group_id: int,
        remote: RemoteControl,
    ) -> None:
        """Send a RemoteControl update to the master and reflect accepted state."""
        push_seq_before = self._group_push_seq.get(group_id, 0)
        with _translate_command_errors():
            await self.client.modify_group(group_id).with_remote(remote)

        if (
            self._group_push_seq.get(group_id, 0) != push_seq_before
            or (existing := self.data.groups.get(group_id)) is None
        ):
            return

        updated = replace(
            self.data,
            groups={
                **self.data.groups,
                group_id: replace(existing, remote=remote),
            },
        )
        if self.last_update_success:
            self.async_set_updated_data(updated)
            return
        if group_id in self._groups_restored_by_push:
            # A restored fan can be commanded while the poll is still failed.
            # Publish that remote without marking the coordinator successful.
            self.data = updated
            self.async_update_listeners()

    async def async_set_device_reverse_flow(
        self,
        mac: str,
        reverse_flow: bool,
    ) -> None:
        """Set reverse flow on a unit and reflect the accepted state."""
        device = self.data.devices.get(mac)
        if device is None:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="device_unavailable",
            )
        with _translate_command_errors():
            await self.client.modify_device(device).with_reverse_flow(reverse_flow)

        if (existing := self.data.devices.get(mac)) is None:
            return
        updated = replace(
            self.data,
            devices={
                **self.data.devices,
                mac: replace(existing, reverse_flow=reverse_flow),
            },
        )
        if self.last_update_success:
            self.async_set_updated_data(updated)

    async def async_identify_device(self, mac: str) -> None:
        """Blink/identify a ventilation unit."""
        device = self.data.devices.get(mac)
        if device is None:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="device_unavailable",
            )
        with _translate_command_errors():
            await self.client.identify_device(device)

    async def async_mark_filter_cleaned(self, mac: str) -> None:
        """Mark a unit's filter as cleaned and reflect the cleared dirty flag."""
        device = self.data.devices.get(mac)
        if device is None:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="device_unavailable",
            )
        with _translate_command_errors():
            await self.client.mark_filter_cleaned(device)

        if (existing := self.data.devices.get(mac)) is None:
            return
        cleared_status = DeviceStatus(existing.status & ~DeviceStatus.FILTER_DIRTY)
        updated = replace(
            self.data,
            devices={
                **self.data.devices,
                mac: replace(existing, status=cleared_status),
            },
        )
        if self.last_update_success:
            self.async_set_updated_data(updated)

    async def async_set_group_led(self, group_id: int, mode: LedWorkMode) -> None:
        """Set a group's LED mode and reflect the accepted value."""
        await self._async_set_group_mode(group_id, led_mode=mode)

    async def async_set_group_buzzer(self, group_id: int, mode: BuzzerWorkMode) -> None:
        """Set a group's buzzer mode and reflect the accepted value."""
        await self._async_set_group_mode(group_id, buzzer_mode=mode)

    async def _async_set_group_mode(
        self,
        group_id: int,
        *,
        led_mode: LedWorkMode | None = None,
        buzzer_mode: BuzzerWorkMode | None = None,
    ) -> None:
        if group_id not in self.data.groups:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="group_unavailable",
            )
        builder = self.client.modify_group(group_id)
        if led_mode is not None:
            builder = builder.with_led(led_mode)
        if buzzer_mode is not None:
            builder = builder.with_buzzer(buzzer_mode)
        with _translate_command_errors():
            await builder

        if (existing := self.data.groups.get(group_id)) is None:
            return
        updated = replace(
            existing,
            led_mode=existing.led_mode if led_mode is None else led_mode,
            buzzer_mode=existing.buzzer_mode if buzzer_mode is None else buzzer_mode,
        )
        data = replace(self.data, groups={**self.data.groups, group_id: updated})
        if self.last_update_success:
            self.async_set_updated_data(data)

    async def _async_update_data(self) -> IVentData:
        """Poll the group and unit lists, then each group's LED and buzzer modes."""
        try:
            groups, devices_list = await asyncio.gather(
                _async_fetch_groups(self.client),
                async_fetch_paged_list(self.client.get_devices),
            )
            devices = {dr.format_mac(device.mac): device for device in devices_list}
            self._async_sync_device_registry(groups, devices)
            self._groups_restored_by_push.clear()
            return IVentData(groups=groups, devices=devices)
        except IVentError as err:
            with suppress(IVentError):
                await async_discover_master(self.client)
            raise UpdateFailed(
                f"Error communicating with i-Vent location: {err}"
            ) from err

    async def async_close(self) -> None:
        """Unsubscribe push callbacks and close the underlying UDP client."""
        if self._unsub_group_state is not None:
            self._unsub_group_state()
            self._unsub_group_state = None
        await self.client.close()

    async def async_release(self) -> None:
        """Close the client, then the bound socket. Both closes are safe to repeat."""
        await self.async_close()
        self.sock.close()


type IVentConfigEntry = ConfigEntry[IVentCoordinator]
