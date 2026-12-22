"""Shared pytest fixtures for the i-Vent Smart Ventilation integration."""

from __future__ import annotations

from collections.abc import Callable, Generator
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.ivent.const import (
    CONF_BROADCAST_ADDR,
    CONF_LOCATION_ID,
    DOMAIN,
    LIST_PAGE_LIMIT,
)
from pyivent import (
    BypassRotation,
    Device,
    FanSpeed,
    FirmwareVersion,
    Group,
    GroupStateUpdate,
    Hello,
    RemoteControl,
    SpecialMode,
    WorkMode,
    WorkModeFamily,
)

TEST_LOCATION_ID = 3976804361735287565
TEST_LOCAL_IP = "192.0.2.20"
TEST_BROADCAST_ADDR = "192.0.2.255"
TEST_MASTER_IP = "192.0.2.10"
TEST_MASTER_MAC = "02:00:00:00:00:01"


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
            status=0,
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
            status=0,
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
            status=0,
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
        },
    )


@pytest.fixture
def mock_ivent_client(
    sample_groups: list[Group],
    sample_devices: list[Device],
) -> Generator[MagicMock]:
    """Patch IVentClient, network resolution, and UDP socket creation."""
    callbacks: list[Callable[[GroupStateUpdate], None]] = []
    unsub_mock = MagicMock()

    client = MagicMock()
    client.location_id = TEST_LOCATION_ID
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
    client.set_group_remote = AsyncMock()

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

    def _factory(
        location_id: int,
        *,
        broadcast_addr: str = "255.255.255.255",
        **_kwargs: object,
    ) -> MagicMock:
        client.location_id = location_id
        client.broadcast_addr = broadcast_addr
        client.master_ip = None
        client.master_mac = None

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

    fake_sock = MagicMock()
    client.udp_socket = fake_sock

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
            "custom_components.ivent.create_udp_socket",
            return_value=fake_sock,
        ),
        patch(
            "custom_components.ivent.config_flow.create_udp_socket",
            return_value=fake_sock,
        ),
        patch(
            "custom_components.ivent.IVentClient",
            side_effect=_factory,
        ),
        patch(
            "custom_components.ivent.config_flow.IVentClient",
            side_effect=_factory,
        ),
    ):
        yield client
