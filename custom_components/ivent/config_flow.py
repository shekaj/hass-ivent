"""Config flow for the i-Vent Smart Ventilation integration."""

from __future__ import annotations

import asyncio
import ipaddress
import logging
from typing import Any

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)
import probatio

from pyivent import (
    AutoDiscoverResult,
    IVentConnectionError,
    IVentError,
    IVentTimeoutError,
)

from .const import (
    CONF_BROADCAST_ADDR,
    CONF_LOCAL_IP,
    CONF_LOCATION_ID,
    DISCOVERY_TIMEOUT,
    DOMAIN,
)
from .network import (
    LocalIPv4,
    async_auto_discover_location,
    async_bound_discovery_client,
    async_list_local_addresses,
    async_list_local_ipv4_networks,
    async_resolve_network,
    choose_local_ip_for_source,
    suggested_local_ip,
)

_LOGGER = logging.getLogger(__name__)

_MENU_OPTIONS = ["discovery", "manual"]
_DISCOVERY_FAILURE_REASONS = {
    "timeout": "No i-Vent GroupState arrived.",
    "bind_failed": "UDP port 1028 could not be bound.",
    "unmatched_address": (
        "The sender did not match a unique local address on this host."
    ),
    "validation_failed": "The captured i-Vent location could not be validated.",
}


def _local_ip_selector(addresses: list[LocalIPv4]) -> SelectSelector:
    """Return a selector of listed local addresses, labeled with the adapter."""
    return SelectSelector(
        SelectSelectorConfig(
            options=[
                SelectOptionDict(
                    value=item.address,
                    label=f"{item.adapter} ({item.address})",
                )
                for item in addresses
            ],
            mode=SelectSelectorMode.DROPDOWN,
            custom_value=True,
        )
    )


def _user_schema(addresses: list[LocalIPv4]) -> probatio.Schema:
    """Return the user-step schema, including the local-address list when present."""
    schema: dict[Any, Any] = {
        probatio.Required(CONF_LOCATION_ID): str,
        probatio.Optional(CONF_BROADCAST_ADDR): str,
    }
    if addresses:
        schema[probatio.Required(CONF_LOCAL_IP)] = _local_ip_selector(addresses)
    return probatio.Schema(schema)


def _reconfigure_schema(addresses: list[LocalIPv4]) -> probatio.Schema:
    """Return the reconfigure schema for the current local-address list."""
    schema: dict[Any, Any] = {}
    if addresses:
        schema[probatio.Required(CONF_LOCAL_IP)] = _local_ip_selector(addresses)
    return probatio.Schema(schema)


class IVentConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for i-Vent Smart Ventilation."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize discovery state for this flow."""
        self._listen_task: asyncio.Task[AutoDiscoverResult] | None = None
        self._listen_capture: AutoDiscoverResult | None = None
        self._listen_error: BaseException | None = None
        self._captured_location_id: int | None = None
        self._discovery_failure = "timeout"

    def _discovery_progress_showing(self) -> bool:
        """Return True when the discovery step is waiting on a progress task."""
        return (
            self.cur_step is not None
            and self.cur_step.get("type") is FlowResultType.SHOW_PROGRESS
            and self.cur_step.get("step_id") == "discovery"
        )

    def _store_listen_outcome(self) -> None:
        """Keep the finished listen result for the step after progress."""
        listen_task = self._listen_task
        self._listen_task = None
        self._listen_capture = None
        self._listen_error = None
        if listen_task is None:
            return
        try:
            self._listen_capture = listen_task.result()
        except BaseException as err:
            self._listen_error = err

    async def async_step_user(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Offer auto-discovery first, and keep manual entry available."""
        addresses = await async_list_local_addresses(self.hass)
        if not addresses:
            return await self.async_step_manual(user_input)
        return self.async_show_menu(
            step_id="user",
            menu_options=_MENU_OPTIONS,
        )

    async def async_step_manual(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Handle manual location id, local address, and broadcast entry."""
        errors: dict[str, str] = {}
        addresses = await async_list_local_addresses(self.hass)
        listed = {item.address for item in addresses}
        resolved_local_ip, default_broadcast = await async_resolve_network(self.hass)
        default_local_ip = suggested_local_ip(resolved_local_ip, addresses)

        if not addresses:
            errors["base"] = "no_local_address"

        if user_input is not None:
            raw_location_id = str(user_input[CONF_LOCATION_ID]).strip()
            raw_broadcast = str(user_input.get(CONF_BROADCAST_ADDR, "")).strip()
            raw_local_ip = str(user_input.get(CONF_LOCAL_IP, "")).strip()

            location_id: int | None = None
            try:
                parsed_id = int(raw_location_id)
                if parsed_id <= 0:
                    raise ValueError("location_id must be positive")
                location_id = parsed_id
            except ValueError:
                errors[CONF_LOCATION_ID] = "invalid_location_id"

            broadcast_addr = default_broadcast
            if raw_broadcast:
                try:
                    broadcast_addr = str(ipaddress.IPv4Address(raw_broadcast))
                except ValueError:
                    errors[CONF_BROADCAST_ADDR] = "invalid_broadcast_addr"

            if not addresses:
                errors["base"] = "no_local_address"
            elif raw_local_ip not in listed:
                errors[CONF_LOCAL_IP] = "invalid_local_ip"

            if not errors and location_id is not None:
                await self.async_set_unique_id(str(location_id))
                self._abort_if_unique_id_configured()

                try:
                    await self._async_validate_connection(
                        location_id=location_id,
                        local_ip=raw_local_ip,
                        broadcast_addr=broadcast_addr,
                    )
                except IVentTimeoutError:
                    errors["base"] = "timeout"
                except OSError, IVentConnectionError, IVentError:
                    errors["base"] = "cannot_connect"
                except Exception:
                    _LOGGER.exception("Unexpected error during i-Vent config flow")
                    errors["base"] = "unknown"
                else:
                    return self.async_create_entry(
                        title=f"i-Vent ({location_id})",
                        data={
                            CONF_LOCATION_ID: str(location_id),
                            CONF_BROADCAST_ADDR: broadcast_addr,
                            CONF_LOCAL_IP: raw_local_ip,
                        },
                    )

        suggested: dict[str, Any] = (
            dict(user_input)
            if user_input is not None
            else {CONF_BROADCAST_ADDR: default_broadcast}
        )
        if user_input is None and default_local_ip is not None:
            suggested[CONF_LOCAL_IP] = default_local_ip
        if user_input is None and self._captured_location_id is not None:
            suggested[CONF_LOCATION_ID] = str(self._captured_location_id)
        return self.async_show_form(
            step_id="manual",
            data_schema=self.add_suggested_values_to_schema(
                _user_schema(addresses), suggested
            ),
            errors=errors,
        )

    async def async_step_discovery(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Listen for a GroupState push and capture the location id."""
        addresses = await async_list_local_addresses(self.hass)
        if not addresses:
            return await self.async_step_manual()

        if self._listen_task is None:
            self._listen_capture = None
            self._listen_error = None
            self._listen_task = self.hass.async_create_task(
                async_auto_discover_location(wait_seconds=DISCOVERY_TIMEOUT)
            )

        if not self._listen_task.done():
            return self.async_show_progress(
                step_id="discovery",
                progress_action="listen_group_state",
                progress_task=self._listen_task,
            )

        # Home Assistant rejects a progress step that returns a menu, entry, or abort.
        self._store_listen_outcome()
        if self._discovery_progress_showing():
            return self.async_show_progress_done(next_step_id="discovery_result")
        return await self.async_step_discovery_result()

    async def async_step_discovery_result(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Finish auto-discovery after the listen wait."""
        listen_error = self._listen_error
        capture = self._listen_capture
        self._listen_error = None
        self._listen_capture = None

        if isinstance(listen_error, OSError):
            _LOGGER.debug("Auto-discovery could not bind UDP port 1028")
            self._discovery_failure = "bind_failed"
            return await self.async_step_discovery_failed()
        if isinstance(listen_error, TimeoutError):
            self._discovery_failure = "timeout"
            return await self.async_step_discovery_failed()
        if listen_error is not None:
            if not isinstance(listen_error, Exception):
                raise listen_error
            _LOGGER.exception(
                "Unexpected error during i-Vent auto-discovery",
                exc_info=listen_error,
            )
            self._discovery_failure = "timeout"
            return await self.async_step_discovery_failed()

        if capture is None:
            self._discovery_failure = "timeout"
            return await self.async_step_discovery_failed()

        self._captured_location_id = capture.location_id
        networks = await async_list_local_ipv4_networks(self.hass)
        local_ip = choose_local_ip_for_source(capture.source_host, networks)
        if local_ip is None:
            self._discovery_failure = "unmatched_address"
            return await self.async_step_discovery_failed()

        return await self._async_finish_discovery(
            location_id=capture.location_id,
            local_ip=local_ip,
        )

    async def async_step_discovery_failed(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Offer a retry of auto-discovery or the manual form."""
        return self.async_show_menu(
            step_id="discovery_failed",
            menu_options=_MENU_OPTIONS,
            description_placeholders={
                "reason": _DISCOVERY_FAILURE_REASONS[self._discovery_failure]
            },
        )

    async def _async_finish_discovery(
        self,
        *,
        location_id: int,
        local_ip: str,
    ) -> ConfigFlowResult:
        """Validate the captured location and chosen local address."""
        await self.async_set_unique_id(str(location_id))
        self._abort_if_unique_id_configured()

        _resolved_local_ip, default_broadcast = await async_resolve_network(self.hass)
        try:
            await self._async_validate_connection(
                location_id=location_id,
                local_ip=local_ip,
                broadcast_addr=default_broadcast,
            )
        except IVentTimeoutError:
            self._discovery_failure = "validation_failed"
            return await self.async_step_discovery_failed()
        except OSError, IVentConnectionError, IVentError:
            self._discovery_failure = "validation_failed"
            return await self.async_step_discovery_failed()
        except Exception:
            _LOGGER.exception(
                "Unexpected error during i-Vent auto-discovery validation"
            )
            self._discovery_failure = "validation_failed"
            return await self.async_step_discovery_failed()

        return self.async_create_entry(
            title=f"i-Vent ({location_id})",
            data={
                CONF_LOCATION_ID: str(location_id),
                CONF_BROADCAST_ADDR: default_broadcast,
                CONF_LOCAL_IP: local_ip,
            },
        )

    async def async_step_reconfigure(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Let the user choose the local address again."""
        errors: dict[str, str] = {}
        entry = self._get_reconfigure_entry()
        addresses = await async_list_local_addresses(self.hass)
        listed = {item.address for item in addresses}
        resolved_local_ip, _default_broadcast = await async_resolve_network(self.hass)
        stored_local_ip = str(entry.data.get(CONF_LOCAL_IP, "")).strip()
        default_local_ip: str | None
        if stored_local_ip in listed:
            default_local_ip = stored_local_ip
        else:
            default_local_ip = suggested_local_ip(resolved_local_ip, addresses)

        if not addresses:
            errors["base"] = "no_local_address"

        if user_input is not None:
            raw_local_ip = str(user_input.get(CONF_LOCAL_IP, "")).strip()
            if not addresses:
                errors["base"] = "no_local_address"
            elif raw_local_ip not in listed:
                errors[CONF_LOCAL_IP] = "invalid_local_ip"

            if not errors:
                location_id = int(entry.data[CONF_LOCATION_ID])
                broadcast_addr = str(entry.data[CONF_BROADCAST_ADDR])
                try:
                    await self._async_validate_connection(
                        location_id=location_id,
                        local_ip=raw_local_ip,
                        broadcast_addr=broadcast_addr,
                    )
                except IVentTimeoutError:
                    errors["base"] = "timeout"
                except OSError, IVentConnectionError, IVentError:
                    errors["base"] = "cannot_connect"
                except Exception:
                    _LOGGER.exception("Unexpected error during i-Vent reconfigure")
                    errors["base"] = "unknown"
                else:
                    return self.async_update_reload_and_abort(
                        entry,
                        data_updates={CONF_LOCAL_IP: raw_local_ip},
                    )

        suggested: dict[str, Any] = (
            dict(user_input)
            if user_input is not None
            else ({CONF_LOCAL_IP: default_local_ip} if default_local_ip else {})
        )
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                _reconfigure_schema(addresses), suggested
            ),
            errors=errors,
        )

    async def _async_validate_connection(
        self,
        *,
        location_id: int,
        local_ip: str,
        broadcast_addr: str,
    ) -> None:
        """Discover the location over UDP broadcast and verify RPC connectivity."""
        async with async_bound_discovery_client(
            location_id=location_id,
            local_ip=local_ip,
            broadcast_addr=broadcast_addr,
        ) as client:
            await client.discover()
            await client.get_groups()

    def async_remove(self) -> None:
        """Cancel an in-progress listen when the flow is removed."""
        if self._listen_task is not None and not self._listen_task.done():
            self._listen_task.cancel()
        self._listen_task = None
