"""Shared pytest fixtures for the i-Vent Smart Ventilation integration."""

from __future__ import annotations

from collections.abc import Callable, Generator
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.ivent.const import (
    CONF_BROADCAST_ADDR,
    CONF_LOCAL_IP,
    CONF_LOCATION_ID,
    DOMAIN,
    LIST_PAGE_LIMIT,
)
from custom_components.ivent.network import LocalIPv4, LocalIPv4Network
from pyivent import (
    BuzzerWorkMode,
    BypassRotation,
    Device,
    DeviceStatus,
    FanSpeed,
    FirmwareVersion,
    Group,
    GroupDetail,
    GroupStateUpdate,
    Hello,
    LedWorkMode,
    RemoteControl,
    SpecialMode,
    WorkMode,
    WorkModeFamily,
)
from pyivent.client import DeviceModify, GroupModify

TEST_LOCATION_ID = 3976804361735287565
TEST_LOCAL_IP = "192.0.2.20"
TEST_BROADCAST_ADDR = "192.0.2.255"
TEST_MASTER_IP = "192.0.2.10"
TEST_MASTER_MAC = "02:00:00:00:00:01"
TEST_ADAPTER_NAME = "eth0"


def paged_list_mock[ItemT](items: list[ItemT]) -> AsyncMock:
    """Return an AsyncMock that slices return_value by offset and limit."""
    mock = AsyncMock()
    mock.return_value = list(items)

    async def _page(
        *_args: object,
        offset: int = 0,
        limit: int = LIST_PAGE_LIMIT,
    ) -> list[ItemT]:
        return list(mock.return_value)[offset : offset + limit]

    mock.side_effect = _page
    return mock


@pytest.fixture
def sample_remote() -> RemoteControl:
    """Return a sample RemoteControl state."""
    return RemoteControl(
        special_mode=SpecialMode.OFF,
        work_mode=WorkMode.HEAT_RECOVERY_LOW,
        bypass_rotation=BypassRotation.FORWARD,
        family=WorkModeFamily.HEAT_RECOVERY,
        speed=FanSpeed.LOW,
    )


@pytest.fixture
def sample_groups(sample_remote: RemoteControl) -> list[Group]:
    """Return a sample list of ventilation groups."""
    bedroom_remote = RemoteControl(
        special_mode=SpecialMode.NIGHT,
        work_mode=WorkMode.BYPASS_MEDIUM,
        bypass_rotation=BypassRotation.REVERSE,
        family=WorkModeFamily.BYPASS,
        speed=FanSpeed.MEDIUM,
    )
    return [
        Group(
            id=0x11223344,
            name="Living Room",
            remote=sample_remote,
        ),
        Group(
            id=0x55667788,
            name="Bedroom",
            remote=bedroom_remote,
        ),
    ]


@pytest.fixture
def sample_devices() -> list[Device]:
    """Return a sample list of ventilation units across groups."""
    return [
        Device(
            mac=TEST_MASTER_MAC,
            group_id=0x11223344,
            rssi=-52,
            alive=True,
            reverse_flow=False,
            name="Living Room Unit 1",
            firmware_version=FirmwareVersion.from_int(123),
            ip=TEST_MASTER_IP,
            status=DeviceStatus(0),
        ),
        Device(
            mac="02:00:00:00:00:02",
            group_id=0x11223344,
            rssi=-58,
            alive=True,
            reverse_flow=True,
            name="Living Room Unit 2",
            firmware_version=FirmwareVersion.from_int(123),
            ip="192.0.2.11",
            status=DeviceStatus(0),
        ),
        Device(
            mac="02:00:00:00:00:03",
            group_id=0x55667788,
            rssi=-67,
            alive=False,
            reverse_flow=False,
            name="Bedroom Unit 1",
            firmware_version=FirmwareVersion.from_int(122),
            ip="192.0.2.12",
            status=DeviceStatus(0),
        ),
    ]


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Return a mock config entry for an i-Vent location."""
    return MockConfigEntry(
        domain=DOMAIN,
        unique_id=str(TEST_LOCATION_ID),
        title=f"i-Vent ({TEST_LOCATION_ID})",
        data={
            CONF_LOCATION_ID: str(TEST_LOCATION_ID),
            CONF_BROADCAST_ADDR: TEST_BROADCAST_ADDR,
            CONF_LOCAL_IP: TEST_LOCAL_IP,
        },
    )


@pytest.fixture
def mock_ivent_client(
    sample_remote: RemoteControl,
    sample_groups: list[Group],
    sample_devices: list[Device],
) -> Generator[MagicMock]:
    """Patch IVentClient, network resolution, and UDP socket creation."""
    callbacks: list[Callable[[GroupStateUpdate], None]] = []
    unsub_mock = MagicMock()
    sockets: list[MagicMock] = []
    socket_binds: list[tuple[tuple[str, int], dict[str, Any]]] = []
    socket_events: list[tuple[str, tuple[str, int]]] = []

    client = MagicMock()
    client.location_id = TEST_LOCATION_ID
    client.local_ip = TEST_LOCAL_IP
    client.master_ip = TEST_MASTER_IP
    client.master_mac = TEST_MASTER_MAC
    client.broadcast_addr = TEST_BROADCAST_ADDR
    client.start = AsyncMock()
    client.close = AsyncMock()
    client.discover = AsyncMock(
        return_value=Hello(
            location_id=TEST_LOCATION_ID,
            mac=TEST_MASTER_MAC,
            ip=TEST_MASTER_IP,
            stamp=1700000000,
        )
    )
    client.get_network_hash = AsyncMock(return_value=0xABCDEF01)
    client.get_groups = paged_list_mock(sample_groups)
    client.get_devices = paged_list_mock(sample_devices)
    # Real builders; .send stands in for the UDP _send path in tests.
    modify_group_send = AsyncMock()
    modify_device_send = AsyncMock()

    # Stateful LED/buzzer modes per group; unlisted groups report On/On.
    group_modes: dict[int, dict[str, int]] = {}
    mode_send = AsyncMock()

    def _modes(group_id: int) -> dict[str, int]:
        return group_modes.setdefault(
            group_id,
            {"led_mode": int(LedWorkMode.ON), "buzzer_mode": int(BuzzerWorkMode.ON)},
        )

    async def _group_detail(group_id: int) -> GroupDetail:
        modes = _modes(group_id)
        return GroupDetail(
            id=group_id,
            name="",
            remote=sample_remote,
            led_mode=modes["led_mode"],
            buzzer_mode=modes["buzzer_mode"],
        )

    client.get_group_detail = AsyncMock(side_effect=_group_detail)
    client.group_modes = group_modes

    class _RecordingGroupModify(GroupModify):
        async def _send(self) -> None:
            if self._led_mode is None and self._buzzer_mode is None:
                await modify_group_send(self._group_id, self._remote)
                return
            assert self._remote is None
            led = None if self._led_mode is None else int(self._led_mode)
            buzzer = None if self._buzzer_mode is None else int(self._buzzer_mode)
            await mode_send(self._group_id, led, buzzer)
            if led is not None:
                _modes(self._group_id)["led_mode"] = led
            if buzzer is not None:
                _modes(self._group_id)["buzzer_mode"] = buzzer

    class _RecordingDeviceModify(DeviceModify):
        async def _send(self) -> None:
            await modify_device_send(self._device, self._reverse_flow)

    client.modify_group = MagicMock(
        side_effect=lambda group_id: _RecordingGroupModify(client, group_id)
    )
    client.modify_group.send = modify_group_send
    client.modify_group.send_mode = mode_send
    client.modify_device = MagicMock(
        side_effect=lambda device: _RecordingDeviceModify(client, device)
    )
    client.modify_device.send = modify_device_send
    client.identify_device = AsyncMock()
    client.mark_filter_cleaned = AsyncMock()

    def _register_group_state(
        cb: Callable[[GroupStateUpdate], None],
    ) -> Callable[[], None]:
        callbacks.append(cb)

        def _unsub() -> None:
            unsub_mock()
            if cb in callbacks:
                callbacks.remove(cb)

        return _unsub

    client.on_group_state = MagicMock(side_effect=_register_group_state)
    client.group_state_callbacks = callbacks
    client.unsub_group_state_mock = unsub_mock
    client.udp_sockets = sockets
    client.socket_binds = socket_binds
    client.socket_events = socket_events

    def _factory(
        location_id: int,
        *,
        local_ip: str | None = None,
        broadcast_addr: str = "255.255.255.255",
        master_ip: str | None = None,
        master_mac: str | None = None,
        sock: MagicMock | None = None,
        **_kwargs: object,
    ) -> MagicMock:
        client.location_id = location_id
        client.local_ip = local_ip
        client.broadcast_addr = broadcast_addr
        client.master_ip = master_ip
        client.master_mac = master_mac
        if sock is not None:
            client.udp_socket = sock

        async def _discover() -> Hello:
            client.master_ip = TEST_MASTER_IP
            client.master_mac = TEST_MASTER_MAC
            return Hello(
                location_id=location_id,
                mac=TEST_MASTER_MAC,
                ip=TEST_MASTER_IP,
                stamp=1700000000,
            )

        if client.discover.side_effect is None:
            client.discover.side_effect = _discover
        return client

    def _create_socket(
        local_addr: tuple[str, int] = ("0.0.0.0", 1028),
        *,
        allow_broadcast: bool = True,
        reuse_port: bool = False,
    ) -> MagicMock:
        sock = MagicMock()
        sock.bind_addr = local_addr
        original_close = sock.close

        def _close(*_args: object, **_kwargs: object) -> None:
            socket_events.append(("close", local_addr))
            original_close()

        sock.close = MagicMock(side_effect=_close)
        sockets.append(sock)
        socket_binds.append(
            (
                local_addr,
                {"allow_broadcast": allow_broadcast, "reuse_port": reuse_port},
            )
        )
        socket_events.append(("bind", local_addr))
        client.udp_socket = sock
        return sock

    listed = [LocalIPv4(TEST_ADAPTER_NAME, TEST_LOCAL_IP)]
    listed_networks = [LocalIPv4Network(TEST_ADAPTER_NAME, TEST_LOCAL_IP, 24)]

    with (
        patch(
            "custom_components.ivent.async_resolve_network",
            AsyncMock(return_value=(TEST_LOCAL_IP, TEST_BROADCAST_ADDR)),
        ),
        patch(
            "custom_components.ivent.config_flow.async_resolve_network",
            AsyncMock(return_value=(TEST_LOCAL_IP, TEST_BROADCAST_ADDR)),
        ),
        patch(
            "custom_components.ivent.async_list_local_addresses",
            AsyncMock(return_value=listed),
        ),
        patch(
            "custom_components.ivent.config_flow.async_list_local_addresses",
            AsyncMock(return_value=listed),
        ),
        patch(
            "custom_components.ivent.config_flow.async_list_local_ipv4_networks",
            AsyncMock(return_value=listed_networks),
        ),
        patch(
            "custom_components.ivent.create_udp_socket",
            side_effect=_create_socket,
        ),
        patch(
            "custom_components.ivent.network.create_udp_socket",
            side_effect=_create_socket,
        ),
        patch(
            "custom_components.ivent.IVentClient",
            side_effect=_factory,
        ),
        patch(
            "custom_components.ivent.network.IVentClient",
            side_effect=_factory,
        ),
    ):
        yield client
