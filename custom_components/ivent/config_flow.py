"""Config flow for the i-Vent Smart Ventilation integration."""

from __future__ import annotations

import ipaddress
import logging
from typing import Any

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)
import probatio

from pyivent import (
    IVentConnectionError,
    IVentError,
    IVentTimeoutError,
)

from .const import CONF_BROADCAST_ADDR, CONF_LOCAL_IP, CONF_LOCATION_ID, DOMAIN
from .network import (
    LocalIPv4,
    async_bound_discovery_client,
    async_list_local_addresses,
    async_resolve_network,
    suggested_local_ip,
)

_LOGGER = logging.getLogger(__name__)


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

    async def async_step_user(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Handle the initial configuration step."""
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
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                _user_schema(addresses), suggested
            ),
            errors=errors,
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
