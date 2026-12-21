"""Clock RPC and coordinator lifecycle tests without a Home Assistant installation."""

import asyncio
import importlib
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest

from aio_dahua_h5a import DahuaAuthError, DahuaConnectionError, DahuaH5AError
from aio_dahua_h5a.clock import CameraClock

ROOT = Path(__file__).resolve().parents[1]
COMPONENT = ROOT / "custom_components" / "dahua_h5a"
NOW = 1797741529
GET = "global.getCurrentTime"
SET = "global.setCurrentUTC"


class RPC:
    def __init__(self, drift):
        self.utc = NOW + drift
        self.calls = []
        self.methods = [GET, SET]
        self.error = None
        self.reject = None
        self.ignore = False
        self.is_connected = True

    async def rpc(self, method, params=None, *, reconnect):
        assert reconnect is False
        self.calls.append(method)
        await asyncio.sleep(0)
        if method == "global.listMethod":
            if self.methods is None:
                return {"result": False, "error": "InterfaceNotFound"}
            return {"result": True, "params": {"method": self.methods}}
        if method == GET:
            if isinstance(self.error, Exception):
                raise self.error
            if self.error is not None:
                return self.error
            return {"result": True, "params": {"utc": self.utc, "time": "local"}}
        assert method == SET and params == {"utc": NOW}
        if self.reject:
            return {"result": False, "error": self.reject}
        if not self.ignore:
            self.utc = params["utc"]
        return {"result": True, "params": None}


@pytest.fixture(autouse=True)
def system_clock():
    with patch("aio_dahua_h5a.clock.time") as timer:
        timer.time.return_value = NOW + 0.5
        timer.monotonic.return_value = 10
        yield timer


@pytest.mark.parametrize("drift,write", [
    (-63949, True), (30, True), (3, False), (5, False), (-5, False), (6, True)
])
async def test_threshold(drift, write):
    rpc = RPC(drift)
    clock = CameraClock(rpc)
    before, after = await clock.check(automatic=True)
    assert before.drift_seconds == drift
    assert rpc.calls[1:] == ([GET, SET, GET] if write else [GET])
    assert clock.last_sync == (NOW if write else None)
    if write:
        assert after == clock.sample and after.drift_seconds == 0


async def test_disabled_manual_and_fallback():
    rpc = RPC(2)
    rpc.methods = None
    clock = CameraClock(rpc)
    await clock.check()
    assert SET not in rpc.calls
    await clock.check(force=True)
    assert clock.last_sync == NOW and rpc.calls.count(SET) == 1


@pytest.mark.parametrize("listed", [True, False])
async def test_unsupported_keeps_reading(listed):
    rpc = RPC(30)
    rpc.methods = [GET] if listed else None
    rpc.reject = {"message": "InterfaceNotFound"}
    clock = CameraClock(rpc)
    for _ in range(4):
        try:
            await clock.check(automatic=True)
        except DahuaH5AError:
            assert not listed
    assert rpc.calls.count(SET) == (0 if listed else 1)
    assert rpc.calls.count(GET) == 4 and not clock.writable
    assert clock.sample.drift_seconds == 30


@pytest.mark.parametrize("error", [
    DahuaAuthError("denied"), DahuaConnectionError("offline"),
    {"result": False, "params": {"utc": 1}}, {"result": True},
    {"result": True, "params": None}, {"result": True, "params": {}},
    *[{"result": True, "params": {"utc": x}} for x in (True, "1", -1, 1.2, 10**14)],
])
async def test_invalid_read(error):
    rpc = RPC(60)
    rpc.error = error
    clock = CameraClock(rpc)
    with pytest.raises(DahuaH5AError):
        await clock.check(force=True)
    assert clock.sample is None and SET not in rpc.calls


async def test_verification_failure():
    rpc = RPC(30)
    rpc.ignore = True
    clock = CameraClock(rpc)
    clock.last_sync = NOW - 100
    with pytest.raises(DahuaH5AError, match="verification"):
        await clock.check(automatic=True)
    assert clock.last_sync == NOW - 100 and clock.sample.drift_seconds == 30


async def test_system_time_and_latency(system_clock):
    rpc = RPC(5)
    system_clock.time.return_value = NOW + 1.2
    system_clock.monotonic.side_effect = [1, 3]
    assert (await CameraClock(rpc).check())[0].drift_seconds == 5
    system_clock.monotonic.side_effect = None
    system_clock.time.return_value = 123
    with pytest.raises(DahuaH5AError):
        await CameraClock(rpc).check(force=True)
    assert SET not in rpc.calls


async def test_serialized_manual_and_auto():
    rpc = RPC(60)
    clock = CameraClock(rpc)
    await asyncio.gather(clock.check(force=True), clock.check(automatic=True))
    assert rpc.calls[1:] == [GET, SET, GET, GET]


def test_vendored_clock():
    for name in ("clock.py", "client.py"):
        assert (COMPONENT / "api" / name).read_bytes() == (
            ROOT / "aio_dahua_h5a" / name
        ).read_bytes()


@pytest.fixture
def coordinator_type():
    """Import the production coordinator with minimal HA adapters."""
    class Base:
        def __class_getitem__(cls, key):
            return cls

        def __init__(self, hass, *args, **kwargs):
            self.hass = hass
            self.async_update_listeners = Mock()

    package = ModuleType("test_component")
    package.__path__ = [str(COMPONENT)]
    modules = {"test_component": package, "test_component.api": sys.modules["aio_dahua_h5a"]}
    for name in ("config_entries", "core", "exceptions", "helpers.storage",
                 "helpers.update_coordinator", "const"):
        modules["homeassistant." + name] = Mock()
    modules["homeassistant.helpers.update_coordinator"].DataUpdateCoordinator = Base
    modules["homeassistant.core"].callback = lambda fn: fn
    modules["homeassistant.const"] = SimpleNamespace(
        CONF_HOST="host", CONF_PORT="port", CONF_USERNAME="user", CONF_PASSWORD="pw"
    )
    with patch.dict(sys.modules, modules):
        yield importlib.import_module("test_component.coordinator").DahuaH5ACoordinator


def make_camera(cls, rpc, **options):
    entry = SimpleNamespace(
        entry_id="test", options=options, data=dict(host="mock", user="", pw=""),
        async_create_background_task=lambda hass, coro, name: asyncio.create_task(coro),
    )
    coord = cls(Mock(), entry)
    coord._clock_store = AsyncMock()
    coord._clock_store.async_load.return_value = None
    coord.clock = CameraClock(rpc)
    coord.client = AsyncMock(protocol=rpc)
    coord.client.connect.side_effect = lambda: setattr(rpc, "is_connected", True)
    rpc.is_connected = False
    return coord


@pytest.mark.parametrize("reconnect", [True, False])
async def test_reconnect(coordinator_type, reconnect):
    rpc = RPC(0)
    coord = make_camera(coordinator_type, rpc, sync_on_reconnect=reconnect)
    await coord._async_update_data()
    rpc.is_connected = False
    rpc.utc -= 60
    await coord._async_update_data()
    assert rpc.calls.count(SET) == int(reconnect)
    assert rpc.calls.count(GET) == (3 if reconnect else 1)


async def test_camera_options_and_failure_isolation(coordinator_type):
    a, b = RPC(12), RPC(12)
    first = make_camera(coordinator_type, a, time_drift_threshold=20, time_sync_interval=30)
    second = make_camera(coordinator_type, b, time_drift_threshold=3)
    await asyncio.gather(first._async_update_data(), second._async_update_data())
    assert SET not in a.calls and SET in b.calls
    assert (first._interval, second._interval) == (30, 600)
    a.is_connected = False
    a.error = DahuaAuthError("denied")
    assert await first._async_update_data() is first.client.get_full_state.return_value
    assert not first.clock.sample
    first.client.close.assert_not_awaited()


async def test_reload_and_restore(coordinator_type):
    rpc = RPC(40)
    for _ in range(2):
        coord = make_camera(coordinator_type, rpc)
        coord._clock_store.async_load.return_value = {"auto_sync": False, "last_sync": NOW - 5}
        await coord.async_load_clock()
        rpc.utc = NOW - 40
        writes = rpc.calls.count(SET)
        await coord._async_update_data()
        assert rpc.calls.count(SET) == writes and coord.clock.last_sync == NOW - 5
        await coord.async_check_clock(force=True)
        coord._clock_store.async_save.assert_awaited_with({"auto_sync": False, "last_sync": NOW})
        rpc.utc -= 30
        await coord.async_set_auto_sync(True)
        assert rpc.calls.count(SET) == writes + 2
        coord.start_clock()
        task = coord._clock_task
        coord.start_clock()
        await asyncio.sleep(0)
        assert coord._clock_task is task and not task.done()
        await coord.async_shutdown()
        assert task.cancelled() and coord._clock_task is None


@pytest.mark.parametrize("ignored", [False, True])
async def test_repeated_rejections_stop_writes(ignored):
    rpc = RPC(30)
    rpc.methods = None
    rpc.ignore = ignored
    rpc.reject = None if ignored else {"code": 42}
    clock = CameraClock(rpc)
    for _ in range(3):
        with pytest.raises(DahuaH5AError):
            await clock.check(automatic=True)
    await clock.check(automatic=True)
    assert not clock.writable and rpc.calls.count(SET) == 3
    assert clock.sample.drift_seconds == 30 and clock.last_sync is None


async def test_periodic_reads_and_disable(coordinator_type):
    rpc = RPC(0)
    coord = make_camera(coordinator_type, rpc)
    await coord._async_update_data()
    await coord.async_set_auto_sync(False)
    rpc.utc += 60
    updated = asyncio.Event()
    coord.async_update_listeners.side_effect = updated.set
    coord._interval = 0.01
    coord.start_clock()
    try:
        await asyncio.wait_for(updated.wait(), 1)
        assert coord.clock.sample.drift_seconds == 60 and SET not in rpc.calls
    finally:
        await coord.async_shutdown()


@pytest.mark.parametrize("sync", [False, True])
async def test_cli_time(sync, capsys, monkeypatch):
    import json
    from aio_dahua_h5a import cli

    rpc = RPC(-30)
    client = AsyncMock()
    client.__aenter__.return_value = SimpleNamespace(clock=CameraClock(rpc))
    monkeypatch.setattr(cli, "DahuaH5AClient", lambda **kwargs: client)
    monkeypatch.setattr(cli, "_load_dotenv", lambda path: None)
    args = cli._build_parser().parse_args(["--json", "time"] + (["sync"] if sync else []))
    args.host = args.username = args.password = "mock"
    assert await cli._async_main(args) == 0
    data = json.loads(capsys.readouterr().out)
    before = data["before"] if sync else data
    assert before == dict(camera_local="local", camera_utc=NOW - 30,
                          system_utc=NOW, drift_seconds=-30)
    if sync:
        assert data["verified"] and data["after"]["drift_seconds"] == 0
    assert rpc.calls.count(SET) == int(sync)


async def test_entities(coordinator_type):
    """Only the switch is registered for clock management."""
    from dataclasses import dataclass

    @dataclass(frozen=True, kw_only=True)
    class Description:
        key: str
        translation_key: str
        icon: str | None = None
        entity_category: str | None = None
        state_class: str | None = None
        device_class: str | None = None
        native_unit_of_measurement: str | None = None

    class Entity:
        available = True

        def __class_getitem__(cls, key):
            return cls

        def __init__(self, coordinator):
            self.coordinator = coordinator

    sys.modules["homeassistant.helpers.update_coordinator"].CoordinatorEntity = Entity
    sys.modules["homeassistant.helpers.device_registry"] = Mock()
    sys.modules["homeassistant.helpers.entity_platform"] = Mock()
    const = sys.modules["homeassistant.const"]
    const.EntityCategory = SimpleNamespace(CONFIG="config", DIAGNOSTIC="diagnostic")
    const.UnitOfInformation = Mock()
    const.PERCENTAGE = "%"
    rpc = RPC(5)
    coord = make_camera(coordinator_type, rpc)
    coord.client.get_device_info.return_value = SimpleNamespace(
        serial_number="camera", machine_name="mock", vendor="", device_type="",
        software_version="", hardware_version=""
    )
    await coord._async_update_data()
    entry = SimpleNamespace(runtime_data=coord)
    added = []
    for name in ("sensor", "switch", "button"):
        module = Mock()
        setattr(module, name.title() + "Entity", type(name.title(), (), {}))
        setattr(module, name.title() + "EntityDescription", Description)
        sys.modules["homeassistant.components." + name] = module
        platform = importlib.import_module("test_component." + name)
        await platform.async_setup_entry(coord.hass, entry, added.extend)
    entities = {e._attr_unique_id: e for e in added}
    switch = entities["camera_auto_time_sync"]
    for key in ("sync_time_now", "camera_time", "last_time_sync", "time_drift"):
        assert f"camera_{key}" not in entities
    assert switch.is_on and switch.available
    await switch.async_turn_off()
    assert not switch.is_on
    rpc.utc -= 60
    await switch.async_turn_on()
    assert switch.is_on and rpc.calls.count(SET) == 1
    coord.clock.writable = False
    assert not switch.available
