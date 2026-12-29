"""Constants for the i-Vent Smart Ventilation integration."""

from __future__ import annotations

from datetime import timedelta

from pyivent import BuzzerWorkMode, LedWorkMode

DOMAIN = "ivent"
MANUFACTURER = "i-Vent"

CONF_LOCATION_ID = "location_id"
CONF_BROADCAST_ADDR = "broadcast_addr"
CONF_LOCAL_IP = "local_ip"

DISCOVERY_TIMEOUT = 120
DEFAULT_SCAN_INTERVAL = timedelta(seconds=30)
LIST_PAGE_LIMIT = 16

PRESET_HEAT_RECOVERY = "heat_recovery"
PRESET_BYPASS = "bypass"
PRESET_BOOST = "boost"
PRESET_SNOOZE = "snooze"
PRESET_NIGHT = "night"

PRESET_MODES: list[str] = [
    PRESET_HEAT_RECOVERY,
    PRESET_BYPASS,
    PRESET_BOOST,
    PRESET_SNOOZE,
    PRESET_NIGHT,
]

# Modes offered to users: option key -> device mode. Debug is left out.
LED_MODES: dict[str, LedWorkMode] = {
    "on": LedWorkMode.ON,
    "off": LedWorkMode.OFF,
    "off_with_err": LedWorkMode.OFF_WITH_ERR,
}
BUZZER_MODES: dict[str, BuzzerWorkMode] = {
    "on": BuzzerWorkMode.ON,
    "off": BuzzerWorkMode.OFF,
    "off_with_err": BuzzerWorkMode.OFF_WITH_ERR,
    "on_mute_err": BuzzerWorkMode.ON_MUTE_ERR,
}
