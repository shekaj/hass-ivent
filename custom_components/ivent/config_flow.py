"""Config flow for the i-Vent Smart Ventilation integration."""

from __future__ import annotations

import ipaddress
import logging
from typing import Any

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
import probatio

from pyivent import (
    DEFAULT_PORT,
    IVentClient,
    IVentConnectionError,
    IVentError,
    IVentTimeoutError,
    create_udp_socket,
)

from .const import CONF_BROADCAST_ADDR, CONF_LOCATION_ID, DOMAIN
from .network import async_resolve_network

_LOGGER = logging.getLogger(__name__)

STEP_USER_DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_LOCATION_ID): str,
        probatio.Optional(CONF_BROADCAST_ADDR): str,
    }
)


class IVentConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for i-Vent Smart Ventilation."""

    VERSION = 1

    async def async_step_user(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Handle the initial configuration step."""
        errors: dict[str, str] = {}
        local_ip, default_broadcast = await async_resolve_network(self.hass)

        if user_input is not None:
            raw_location_id = str(user_input[CONF_LOCATION_ID]).strip()
            raw_broadcast = str(user_input.get(CONF_BROADCAST_ADDR, "")).strip()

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

            if not errors and location_id is not None:
                await self.async_set_unique_id(str(location_id))
                self._abort_if_unique_id_configured()

                try:
                    await self._async_validate_connection(
                        location_id=location_id,
                        local_ip=local_ip,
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
                        },
                    )

        suggested: dict[str, Any] = (
            dict(user_input)
            if user_input is not None
            else {CONF_BROADCAST_ADDR: default_broadcast}
        )
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                STEP_USER_DATA_SCHEMA, suggested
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
        sock = create_udp_socket(
            ("0.0.0.0", DEFAULT_PORT),
            allow_broadcast=True,
            reuse_port=True,
        )
        client = IVentClient(
            location_id=location_id,
            local_ip=local_ip,
            broadcast_addr=broadcast_addr,
            sock=sock,
        )
        started = False
        try:
            await client.start()
            started = True
            await client.discover()
            await client.get_groups()
        finally:
            if started:
                await client.close()
            else:
                sock.close()
