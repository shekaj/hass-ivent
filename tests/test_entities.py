"""Tests for i-Vent fan, sensor, binary_sensor entities and device hierarchy."""

from __future__ import annotations

from dataclasses import replace
from unittest.mock import MagicMock

from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN
from homeassistant.components.button.const import SERVICE_PRESS, ButtonDeviceClass
from homeassistant.components.fan import (
    ATTR_DIRECTION,
    ATTR_PERCENTAGE,
    ATTR_PRESET_MODE,
    DIRECTION_REVERSE,
)
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.const import (
    ATTR_DEVICE_CLASS,
    ATTR_ENTITY_ID,
    ATTR_FRIENDLY_NAME,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityCategory,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import MockConfigEntry

from custom_components.ivent.const import (
    DOMAIN,
    PRESET_HEAT_RECOVERY,
    PRESET_NIGHT,
)
from pyivent import (
    Device,
    DeviceStatus,
    FanSpeed,
    Group,
    GroupStateUpdate,
    RemoteControl,
    SpecialMode,
)

from .conftest import TEST_LOCATION_ID, TEST_MASTER_MAC


async def test_device_hierarchy_groups_and_units(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
) -> None:
    """Test groups are top-level devices with ventilation units underneath them."""
    _ = mock_ivent_client
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    device_registry = dr.async_get(hass)
    entry_id = mock_config_entry.entry_id

    top_level_devices = [
        d for d in device_registry.devices if d.config_entry_id == entry_id
    ]
    child_devices = [
        d for d in device_registry.child_devices if d.config_entry_id == entry_id
    ]
    # Only the 2 groups (remotes) are top-level devices; all 3 units are child devices
    assert len(top_level_devices) == 2
    assert len(child_devices) == 3

    living_group = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{TEST_LOCATION_ID}_group_{0x11223344}"),
        entry_id,
    )
    bedroom_group = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{TEST_LOCATION_ID}_group_{0x55667788}"),
        entry_id,
    )
    assert living_group is not None
    assert living_group.via_device_id is None
    assert bedroom_group is not None
    assert bedroom_group.via_device_id is None

    # All units (including the master MAC) are child devices under their parent group
    child_by_mac = {
        next(ident[1] for ident in child.identifiers if ident[0] == DOMAIN): child
        for child in child_devices
    }
    assert child_by_mac[dr.format_mac(TEST_MASTER_MAC)].parent_device_id == (
        living_group.id
    )
    assert child_by_mac["02:00:00:00:00:02"].parent_device_id == living_group.id
    assert child_by_mac["02:00:00:00:00:03"].parent_device_id == bedroom_group.id


async def test_group_fan_entities_and_live_push(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
    sample_remote: RemoteControl,
) -> None:
    """Test fan entity attributes and live push updates."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    living_fan = hass.states.get("fan.living_room")
    assert living_fan is not None
    assert living_fan.state == STATE_ON
    assert living_fan.attributes[ATTR_PERCENTAGE] == 33
    assert living_fan.attributes[ATTR_PRESET_MODE] == PRESET_HEAT_RECOVERY
    assert ATTR_DIRECTION not in living_fan.attributes

    bedroom_fan = hass.states.get("fan.bedroom")
    assert bedroom_fan is not None
    assert bedroom_fan.state == STATE_ON
    assert bedroom_fan.attributes[ATTR_PERCENTAGE] == 66
    assert bedroom_fan.attributes[ATTR_PRESET_MODE] == PRESET_NIGHT
    assert bedroom_fan.attributes[ATTR_DIRECTION] == DIRECTION_REVERSE

    # Push speed change -> HIGH (100%)
    for cb in mock_ivent_client.group_state_callbacks:
        cb(
            GroupStateUpdate(
                location_id=TEST_LOCATION_ID,
                group_id=0x11223344,
                remote=sample_remote.with_speed(FanSpeed.HIGH),
            )
        )
    await hass.async_block_till_done()

    living_fan = hass.states.get("fan.living_room")
    assert living_fan is not None
    assert living_fan.state == STATE_ON
    assert living_fan.attributes[ATTR_PERCENTAGE] == 100

    # Push power off -> off (0%)
    for cb in mock_ivent_client.group_state_callbacks:
        cb(
            GroupStateUpdate(
                location_id=TEST_LOCATION_ID,
                group_id=0x11223344,
                remote=sample_remote.with_power(False),
            )
        )
    await hass.async_block_till_done()

    living_fan = hass.states.get("fan.living_room")
    assert living_fan is not None
    assert living_fan.state == STATE_OFF
    assert living_fan.attributes[ATTR_PERCENTAGE] == 0


async def test_unit_diagnostic_sensors_and_binary_sensors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
    sample_devices: list[Device],
) -> None:
    """Test per-unit diagnostics, filter binary sensor, and config switch."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    # Living Room Unit 1 (child device under Living Room group)
    rssi_1 = hass.states.get("sensor.living_room_living_room_unit_1_signal_strength")
    fw_1 = hass.states.get("sensor.living_room_living_room_unit_1_firmware_version")
    filter_1 = hass.states.get("binary_sensor.living_room_living_room_unit_1_filter")
    alive_1 = hass.states.get(
        "binary_sensor.living_room_living_room_unit_1_connectivity"
    )
    rev_1 = hass.states.get("switch.living_room_living_room_unit_1_reverse_airflow")
    mark_filter_1 = hass.states.get(
        "button.living_room_living_room_unit_1_mark_filter_cleaned"
    )

    assert rssi_1 is not None
    assert rssi_1.state == "-52"
    assert fw_1 is not None
    assert fw_1.state == "0.0.0+123"
    assert filter_1 is not None
    assert filter_1.state == STATE_OFF
    assert alive_1 is not None
    assert alive_1.state == STATE_ON
    assert mark_filter_1 is not None
    assert mark_filter_1.state == STATE_UNAVAILABLE
    assert rev_1 is not None
    assert rev_1.state == STATE_OFF
    identify_1 = hass.states.get("button.living_room_living_room_unit_1_identify")
    assert identify_1 is not None
    assert identify_1.attributes[ATTR_DEVICE_CLASS] == ButtonDeviceClass.IDENTIFY
    assert identify_1.attributes[ATTR_FRIENDLY_NAME] == "Living Room Unit 1 Identify"

    # Living Room Unit 2 (reverse_flow=True)
    rev_2 = hass.states.get("switch.living_room_living_room_unit_2_reverse_airflow")
    assert rev_2 is not None
    assert rev_2.state == STATE_ON
    identify_2 = hass.states.get("button.living_room_living_room_unit_2_identify")
    assert identify_2 is not None
    assert identify_2.attributes[ATTR_DEVICE_CLASS] == ButtonDeviceClass.IDENTIFY

    # Bedroom Unit 1 (alive=False)
    alive_3 = hass.states.get("binary_sensor.bedroom_bedroom_unit_1_connectivity")
    rssi_3 = hass.states.get("sensor.bedroom_bedroom_unit_1_signal_strength")
    assert alive_3 is not None
    assert alive_3.state == STATE_OFF
    assert rssi_3 is not None
    assert rssi_3.state == "-67"
    identify_3 = hass.states.get("button.bedroom_bedroom_unit_1_identify")
    assert identify_3 is not None
    assert identify_3.attributes[ATTR_DEVICE_CLASS] == ButtonDeviceClass.IDENTIFY

    mock_ivent_client.get_devices.return_value = [
        sample_devices[0],
        replace(sample_devices[1], status=DeviceStatus.FILTER_DIRTY),
        sample_devices[2],
    ]
    await mock_config_entry.runtime_data.async_refresh()
    await hass.async_block_till_done()

    filter_2 = hass.states.get("binary_sensor.living_room_living_room_unit_2_filter")
    mark_filter_2 = hass.states.get(
        "button.living_room_living_room_unit_2_mark_filter_cleaned"
    )
    assert filter_2 is not None
    assert filter_2.state == STATE_ON
    assert mark_filter_2 is not None
    assert mark_filter_2.state != STATE_UNAVAILABLE


async def test_reverse_flow_switch_writes_modify_device(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
) -> None:
    """Test reverse-flow switch toggles via modify_device().with_reverse_flow()."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entity_id = "switch.living_room_living_room_unit_1_reverse_airflow"
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_OFF

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SERVICE_TURN_ON,
        {ATTR_ENTITY_ID: entity_id},
        blocking=True,
    )
    device, reverse_flow = mock_ivent_client.modify_device.send.await_args.args
    assert device.mac == TEST_MASTER_MAC
    assert reverse_flow is True
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_ON

    await hass.services.async_call(
        SWITCH_DOMAIN,
        SERVICE_TURN_OFF,
        {ATTR_ENTITY_ID: entity_id},
        blocking=True,
    )
    device, reverse_flow = mock_ivent_client.modify_device.send.await_args.args
    assert device.mac == TEST_MASTER_MAC
    assert reverse_flow is False
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_OFF


async def test_identify_button_calls_identify_device(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
) -> None:
    """Test identify button sends identify_device to the matching unit."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entity_id = "button.living_room_living_room_unit_1_identify"
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes[ATTR_DEVICE_CLASS] == ButtonDeviceClass.IDENTIFY

    registry = er.async_get(hass)
    entry = registry.async_get(entity_id)
    assert entry is not None
    assert entry.entity_category is EntityCategory.DIAGNOSTIC

    mock_ivent_client.identify_device.reset_mock()
    await hass.services.async_call(
        BUTTON_DOMAIN,
        SERVICE_PRESS,
        {ATTR_ENTITY_ID: entity_id},
        blocking=True,
    )
    mock_ivent_client.identify_device.assert_awaited_once()
    device = mock_ivent_client.identify_device.await_args.args[0]
    assert device.mac == TEST_MASTER_MAC


async def test_mark_filter_cleaned_button_when_dirty(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
    sample_devices: list[Device],
) -> None:
    """Test mark-filter-cleaned sends mark_filter_cleaned and clears the dirty flag."""
    mock_ivent_client.get_devices.return_value = [
        sample_devices[0],
        replace(sample_devices[1], status=DeviceStatus.FILTER_DIRTY),
        sample_devices[2],
    ]
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entity_id = "button.living_room_living_room_unit_2_mark_filter_cleaned"
    filter_entity = "binary_sensor.living_room_living_room_unit_2_filter"
    filter_state = hass.states.get(filter_entity)
    assert filter_state is not None
    assert filter_state.state == STATE_ON

    registry = er.async_get(hass)
    entry = registry.async_get(entity_id)
    assert entry is not None
    assert entry.entity_category is EntityCategory.CONFIG

    mock_ivent_client.mark_filter_cleaned.reset_mock()
    await hass.services.async_call(
        BUTTON_DOMAIN,
        SERVICE_PRESS,
        {ATTR_ENTITY_ID: entity_id},
        blocking=True,
    )
    mock_ivent_client.mark_filter_cleaned.assert_awaited_once()
    device = mock_ivent_client.mark_filter_cleaned.await_args.args[0]
    assert device.mac == sample_devices[1].mac

    filter_state = hass.states.get(filter_entity)
    assert filter_state is not None
    assert filter_state.state == STATE_OFF
    mark_state = hass.states.get(entity_id)
    assert mark_state is not None
    assert mark_state.state == STATE_UNAVAILABLE


async def test_setup_removes_legacy_status_sensor(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
) -> None:
    """Test setup drops the removed per-unit status enum sensor registry row."""
    _ = mock_ivent_client
    mock_config_entry.add_to_hass(hass)
    registry = er.async_get(hass)
    legacy = registry.async_get_or_create(
        "sensor",
        DOMAIN,
        f"{TEST_MASTER_MAC}_status",
        config_entry=mock_config_entry,
        suggested_object_id="living_room_living_room_unit_1_status",
    )

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert registry.async_get(legacy.entity_id) is None
    assert (
        hass.states.get("binary_sensor.living_room_living_room_unit_1_filter")
        is not None
    )


async def test_group_special_mode_end_timestamp_sensor(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
    sample_groups: list[Group],
) -> None:
    """Test each group exposes a timestamp sensor for the special-mode end time."""
    ends_at = 1700003600
    mock_ivent_client.get_groups.return_value = [
        sample_groups[0],
        replace(
            sample_groups[1],
            remote=replace(
                sample_groups[1].remote,
                special_mode=SpecialMode.NIGHT,
                special_mode_ends_at=ends_at,
            ),
        ),
    ]

    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    living = hass.states.get("sensor.living_room_special_mode_end")
    bedroom = hass.states.get("sensor.bedroom_special_mode_end")
    assert living is not None
    assert living.state == STATE_UNKNOWN
    assert living.attributes.get(ATTR_DEVICE_CLASS) == "timestamp"
    assert bedroom is not None
    assert bedroom.state == dt_util.utc_from_timestamp(ends_at).isoformat()
    assert bedroom.attributes.get(ATTR_DEVICE_CLASS) == "timestamp"

    mock_ivent_client.get_groups.return_value = [
        sample_groups[0],
        replace(
            sample_groups[1],
            remote=replace(
                sample_groups[1].remote,
                special_mode=SpecialMode.OFF,
                special_mode_ends_at=ends_at,
            ),
        ),
    ]
    await mock_config_entry.runtime_data.async_refresh()
    await hass.async_block_till_done()

    bedroom = hass.states.get("sensor.bedroom_special_mode_end")
    assert bedroom is not None
    assert bedroom.state == STATE_UNKNOWN


async def test_user_rename_remote_and_device_persists_across_refresh_and_reload(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
    sample_groups: list[Group],
    sample_devices: list[Device],
    sample_remote: RemoteControl,
) -> None:
    """Test renaming remotes and units in HA persists across refreshes and reloads."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    device_registry = dr.async_get(hass)
    entry_id = mock_config_entry.entry_id

    living_group = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{TEST_LOCATION_ID}_group_{0x11223344}"),
        entry_id,
    )
    unit_2 = device_registry.async_get_child_device_by_identifier(
        (DOMAIN, "02:00:00:00:00:02"),
        entry_id,
    )
    assert living_group is not None
    assert unit_2 is not None

    # User renames both the remote (top-level device) and a unit (child device) in HA
    device_registry.async_update_device(
        living_group.id,
        name_by_user="Main Room Remote",
    )
    device_registry.async_update_child_device(
        unit_2.id,
        name_by_user="South Wall Unit",
    )
    await hass.async_block_till_done()

    fan_state = hass.states.get("fan.living_room")
    assert fan_state is not None
    assert fan_state.attributes[ATTR_FRIENDLY_NAME] == "Main Room Remote"

    unit_2_rssi = hass.states.get(
        "sensor.living_room_living_room_unit_2_signal_strength"
    )
    assert unit_2_rssi is not None
    assert "South Wall Unit" in unit_2_rssi.attributes[ATTR_FRIENDLY_NAME]

    # Live push updates still match by group_id after rename
    for cb in mock_ivent_client.group_state_callbacks:
        cb(
            GroupStateUpdate(
                location_id=TEST_LOCATION_ID,
                group_id=0x11223344,
                remote=sample_remote.with_speed(FanSpeed.HIGH),
            )
        )
    await hass.async_block_till_done()

    fan_state = hass.states.get("fan.living_room")
    assert fan_state is not None
    assert fan_state.attributes[ATTR_PERCENTAGE] == 100

    # Upstream rename + state change on the next poll preserves name_by_user
    mock_ivent_client.get_groups.return_value = [
        replace(sample_groups[0], name="App Living Room"),
        sample_groups[1],
    ]
    mock_ivent_client.get_devices.return_value = [
        sample_devices[0],
        replace(sample_devices[1], name="App Unit 2", rssi=-49),
        sample_devices[2],
    ]

    coordinator = mock_config_entry.runtime_data
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    updated_group = device_registry.async_get(living_group.id)
    updated_unit_2 = device_registry.async_get(unit_2.id)
    assert updated_group is not None
    assert updated_group.name == "App Living Room"
    assert updated_group.name_by_user == "Main Room Remote"
    assert updated_unit_2 is not None
    assert updated_unit_2.name == "App Unit 2"
    assert updated_unit_2.name_by_user == "South Wall Unit"

    unit_2_rssi = hass.states.get(
        "sensor.living_room_living_room_unit_2_signal_strength"
    )
    assert unit_2_rssi is not None
    assert unit_2_rssi.state == "-49"
    assert "South Wall Unit" in unit_2_rssi.attributes[ATTR_FRIENDLY_NAME]

    # Reloading the config entry preserves IDs and user names without duplicates
    assert await hass.config_entries.async_reload(entry_id)
    await hass.async_block_till_done()

    top_level_devices = [
        d for d in device_registry.devices if d.config_entry_id == entry_id
    ]
    child_devices = [
        d for d in device_registry.child_devices if d.config_entry_id == entry_id
    ]
    assert len(top_level_devices) == 2
    assert len(child_devices) == 3

    reloaded_group = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{TEST_LOCATION_ID}_group_{0x11223344}"),
        entry_id,
    )
    reloaded_unit_2 = device_registry.async_get_child_device_by_identifier(
        (DOMAIN, "02:00:00:00:00:02"),
        entry_id,
    )
    assert reloaded_group is not None
    assert reloaded_group.id == living_group.id
    assert reloaded_group.name_by_user == "Main Room Remote"
    assert reloaded_unit_2 is not None
    assert reloaded_unit_2.id == unit_2.id
    assert reloaded_unit_2.name_by_user == "South Wall Unit"

    fan_state = hass.states.get("fan.living_room")
    assert fan_state is not None
    assert fan_state.state == STATE_ON


async def test_upstream_rename_matches_by_unique_id_and_updates_registry_live(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
    sample_groups: list[Group],
    sample_devices: list[Device],
) -> None:
    """Test upstream renames (even swapped names) match by ID and update live."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    device_registry = dr.async_get(hass)
    entry_id = mock_config_entry.entry_id

    group_1_before = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{TEST_LOCATION_ID}_group_{0x11223344}"),
        entry_id,
    )
    group_2_before = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{TEST_LOCATION_ID}_group_{0x55667788}"),
        entry_id,
    )
    unit_2_before = device_registry.async_get_child_device_by_identifier(
        (DOMAIN, "02:00:00:00:00:02"),
        entry_id,
    )
    assert group_1_before is not None
    assert group_2_before is not None
    assert unit_2_before is not None

    # Swap remote names and rename unit 2 with uppercase MAC formatting
    mock_ivent_client.get_groups.return_value = [
        replace(sample_groups[0], name="Bedroom"),
        replace(sample_groups[1], name="Living Room"),
    ]
    mock_ivent_client.get_devices.return_value = [
        sample_devices[0],
        replace(
            sample_devices[1],
            mac="02:00:00:00:00:02".upper(),
            name="Hallway Unit",
            rssi=-41,
            reverse_flow=False,
        ),
        sample_devices[2],
    ]

    coordinator = mock_config_entry.runtime_data
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    group_1_after = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{TEST_LOCATION_ID}_group_{0x11223344}"),
        entry_id,
    )
    group_2_after = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{TEST_LOCATION_ID}_group_{0x55667788}"),
        entry_id,
    )
    unit_2_after = device_registry.async_get_child_device_by_identifier(
        (DOMAIN, "02:00:00:00:00:02"),
        entry_id,
    )
    assert group_1_after is not None
    assert group_1_after.id == group_1_before.id
    assert group_1_after.name == "Bedroom"

    assert group_2_after is not None
    assert group_2_after.id == group_2_before.id
    assert group_2_after.name == "Living Room"

    assert unit_2_after is not None
    assert unit_2_after.id == unit_2_before.id
    assert unit_2_after.name == "Hallway Unit"

    top_level_devices = [
        d for d in device_registry.devices if d.config_entry_id == entry_id
    ]
    child_devices = [
        d for d in device_registry.child_devices if d.config_entry_id == entry_id
    ]
    assert len(top_level_devices) == 2
    assert len(child_devices) == 3

    fan_state = hass.states.get("fan.living_room")
    assert fan_state is not None
    assert fan_state.attributes[ATTR_FRIENDLY_NAME] == "Bedroom"
    assert fan_state.attributes[ATTR_PRESET_MODE] == PRESET_HEAT_RECOVERY

    unit_2_rssi = hass.states.get(
        "sensor.living_room_living_room_unit_2_signal_strength"
    )
    assert unit_2_rssi is not None
    assert unit_2_rssi.state == "-41"
    assert "Hallway Unit" in unit_2_rssi.attributes[ATTR_FRIENDLY_NAME]

    unit_2_rev = hass.states.get(
        "switch.living_room_living_room_unit_2_reverse_airflow"
    )
    assert unit_2_rev is not None
    assert unit_2_rev.state == STATE_OFF


async def test_unit_group_change_on_refresh_reparents_and_preserves_user_name(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
    sample_devices: list[Device],
) -> None:
    """Test moving a unit reparents the child device and keeps name_by_user."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    device_registry = dr.async_get(hass)
    entry_id = mock_config_entry.entry_id
    bedroom_group = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{TEST_LOCATION_ID}_group_{0x55667788}"),
        entry_id,
    )
    unit_2_before = device_registry.async_get_child_device_by_identifier(
        (DOMAIN, "02:00:00:00:00:02"),
        entry_id,
    )
    assert bedroom_group is not None
    assert unit_2_before is not None

    device_registry.async_update_child_device(
        unit_2_before.id,
        name_by_user="South Wall Unit",
    )
    await hass.async_block_till_done()

    mock_ivent_client.get_devices.return_value = [
        sample_devices[0],
        replace(sample_devices[1], group_id=0x55667788, name="Moved Unit"),
        sample_devices[2],
    ]

    coordinator = mock_config_entry.runtime_data
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert coordinator.last_update_success is True
    unit_2_after = device_registry.async_get_child_device_by_identifier(
        (DOMAIN, "02:00:00:00:00:02"),
        entry_id,
    )
    assert unit_2_after is not None
    assert unit_2_after.id == unit_2_before.id
    assert unit_2_after.name == "Moved Unit"
    assert unit_2_after.name_by_user == "South Wall Unit"
    assert unit_2_after.parent_device_id == bedroom_group.id

    entity_registry = er.async_get(hass)
    rssi_entity_id = entity_registry.async_get_entity_id(
        "sensor", DOMAIN, "02:00:00:00:00:02_rssi"
    )
    assert rssi_entity_id is not None
    unit_2_rssi = hass.states.get(rssi_entity_id)
    assert unit_2_rssi is not None
    assert unit_2_rssi.state == "-58"
    assert "South Wall Unit" in unit_2_rssi.attributes[ATTR_FRIENDLY_NAME]


async def test_add_group_and_unit_on_refresh(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
    sample_groups: list[Group],
    sample_devices: list[Device],
    sample_remote: RemoteControl,
) -> None:
    """Test new groups and units from a poll create devices and entities."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    kitchen_group = Group(id=0xAABBCCDD, name="Kitchen", remote=sample_remote)
    kitchen_unit = replace(
        sample_devices[0],
        mac="02:00:00:00:00:04",
        group_id=0xAABBCCDD,
        rssi=-44,
        name="Kitchen Unit 1",
        ip="192.0.2.13",
    )
    mock_ivent_client.get_groups.return_value = [*sample_groups, kitchen_group]
    mock_ivent_client.get_devices.return_value = [*sample_devices, kitchen_unit]

    coordinator = mock_config_entry.runtime_data
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    device_registry = dr.async_get(hass)
    entry_id = mock_config_entry.entry_id
    kitchen_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{TEST_LOCATION_ID}_group_{0xAABBCCDD}"),
        entry_id,
    )
    kitchen_child = device_registry.async_get_child_device_by_identifier(
        (DOMAIN, "02:00:00:00:00:04"),
        entry_id,
    )
    assert kitchen_device is not None
    assert kitchen_child is not None
    assert kitchen_child.parent_device_id == kitchen_device.id

    kitchen_fan = hass.states.get("fan.kitchen")
    assert kitchen_fan is not None
    assert kitchen_fan.state == STATE_ON

    kitchen_rssi = hass.states.get("sensor.kitchen_kitchen_unit_1_signal_strength")
    kitchen_alive = hass.states.get("binary_sensor.kitchen_kitchen_unit_1_connectivity")
    assert kitchen_rssi is not None
    assert kitchen_rssi.state == "-44"
    assert kitchen_alive is not None
    assert kitchen_alive.state == STATE_ON


async def test_remove_group_and_unit_on_refresh(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ivent_client: MagicMock,
    sample_groups: list[Group],
    sample_devices: list[Device],
) -> None:
    """Test removed groups and units clean up devices and entities on refresh."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    mock_ivent_client.get_groups.return_value = [sample_groups[0]]
    mock_ivent_client.get_devices.return_value = sample_devices[:2]

    coordinator = mock_config_entry.runtime_data
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    device_registry = dr.async_get(hass)
    entity_registry = er.async_get(hass)
    entry_id = mock_config_entry.entry_id

    assert (
        device_registry.async_get_device_by_identifier(
            (DOMAIN, f"{TEST_LOCATION_ID}_group_{0x55667788}"),
            entry_id,
        )
        is None
    )
    assert (
        device_registry.async_get_child_device_by_identifier(
            (DOMAIN, "02:00:00:00:00:03"),
            entry_id,
        )
        is None
    )
    assert hass.states.get("fan.bedroom") is None
    assert hass.states.get("sensor.bedroom_bedroom_unit_1_signal_strength") is None
    assert (
        entity_registry.async_get_entity_id(
            "fan", DOMAIN, f"{TEST_LOCATION_ID}_group_{0x55667788}"
        )
        is None
    )

    living_fan = hass.states.get("fan.living_room")
    assert living_fan is not None
    assert living_fan.state == STATE_ON
    assert (
        device_registry.async_get_child_device_by_identifier(
            (DOMAIN, "02:00:00:00:00:02"),
            entry_id,
        )
        is not None
    )
