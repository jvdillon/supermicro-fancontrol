"""Unit tests for fan-daemon.py."""

from __future__ import annotations

from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
from typing import TYPE_CHECKING, Final, Protocol, cast, final
from unittest.mock import MagicMock, patch

import argparse
import logging
import signal
import sys

import pytest

import sensors


if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence
    from threading import Event


_CWD: Final[Path] = Path(__file__).resolve().parent

# The module name must be the file stem: mutmut keys its mutants by it.
_spec = spec_from_loader(
    "fan-daemon",
    SourceFileLoader(
        "fan-daemon",
        str(_CWD / "fan-daemon.py"),
    ),
)
assert _spec is not None
_module = module_from_spec(_spec)
sys.modules["fan-daemon"] = _module
assert _spec.loader is not None
_spec.loader.exec_module(_module)

MappingPoint = tuple[float, float, float | None, float | None]
MappingKey = tuple[str, int, int]
Speeds = dict[MappingKey, tuple[MappingPoint, ...] | None]


# The hyphenated file cannot be imported by name, so the checkers see only a
# ModuleType. These Protocols mirror the parts of fan-daemon.py the tests use.
class FanSpeedConfigLike(Protocol):
    """Instance view of ``FanSpeed.Config``."""

    hysteresis_celsius: float
    hysteresis_seconds: float
    speeds: Speeds

    def setup(self) -> FanSpeedLike: ...


class FanSpeedConfigType(Protocol):
    """Class view of ``FanSpeed.Config``."""

    def __call__(
        self,
        *,
        hysteresis_celsius: float = ...,
        hysteresis_seconds: float = ...,
        speeds: Speeds = ...,
    ) -> FanSpeedConfigLike: ...

    def add_args(self, argparser: argparse.ArgumentParser) -> None: ...

    def from_args(
        self,
        argparser: argparse.ArgumentParser,
        flags: argparse.Namespace,
    ) -> FanSpeedConfigLike: ...

    def _parse_speeds(
        self,
        spec: str,
    ) -> tuple[MappingKey, tuple[MappingPoint, ...] | None]: ...


class FanSpeedLike(Protocol):
    """Instance view of ``FanSpeed``."""

    config: FanSpeedConfigLike

    def get(
        self,
        device_type: str,
        device_idx: int,
        zone: int,
    ) -> tuple[tuple[MappingPoint, ...], MappingKey] | None: ...

    def lookup(
        self,
        temp: float,
        mapping: tuple[MappingPoint, ...],
        active_threshold: float | None = None,
        time_in_drop_zone: float | None = None,
        current_time: float | None = None,
    ) -> tuple[float, float, float | None]: ...


class FanSpeedType(Protocol):
    """Class view of ``FanSpeed``."""

    Config: FanSpeedConfigType

    def __call__(self, config: FanSpeedConfigLike) -> FanSpeedLike: ...


class ClockLike(Protocol):
    """Mirror of ``Clock``."""

    def time(self) -> float: ...

    def sleep(self, seconds: float, /) -> None: ...


class HardwareLike(Protocol):
    """Mirror of ``Hardware``."""

    def initialize(self) -> bool: ...

    def get_temps(self) -> dict[str, tuple[int, ...] | None] | None: ...

    def get_zones(self) -> tuple[int, ...]: ...

    def set_zone_speed(self, zone: int, percent: int) -> bool: ...

    def set_fail_safe(self) -> bool: ...


class SupermicroH13ConfigLike(Protocol):
    """Instance view of ``SupermicroH13.Config``."""

    zones: tuple[int, ...]
    ipmi_temps: bool
    ipmi_sensors: dict[str, str]

    def setup(self) -> SupermicroH13Like: ...


class SupermicroH13ConfigType(Protocol):
    """Class view of ``SupermicroH13.Config``."""

    def __call__(
        self,
        *,
        zones: tuple[int, ...] = ...,
        ipmi_write_delay_seconds: float = ...,
        ipmi_ready_timeout_seconds: float = ...,
        ipmi_ready_retry_seconds: float = ...,
        ipmi_temps: bool = ...,
        ipmi_sensors: dict[str, str] = ...,
    ) -> SupermicroH13ConfigLike: ...

    def add_args(self, argparser: argparse.ArgumentParser) -> None: ...

    def from_args(
        self,
        argparser: argparse.ArgumentParser,
        flags: argparse.Namespace,
    ) -> SupermicroH13ConfigLike: ...


class SupermicroH13Like(HardwareLike, Protocol):
    """Instance view of ``SupermicroH13``."""

    config: SupermicroH13ConfigLike
    _sensors: Sequence[object]

    def _get_zone_speed(self, zone: int) -> int | None: ...

    def _set_full_mode(self) -> bool: ...


class SupermicroH13Type(Protocol):
    """Class view of ``SupermicroH13``."""

    Config: SupermicroH13ConfigType

    def __call__(
        self,
        config: SupermicroH13ConfigLike,
        *,
        clock: ClockLike = ...,
    ) -> SupermicroH13Like: ...


class FanDaemonConfigLike(Protocol):
    """Instance view of ``FanDaemon.Config``."""

    interval_seconds: float
    heartbeat_seconds: float

    def setup(self, hardware: HardwareLike, speed: FanSpeedLike) -> FanDaemonLike: ...


class FanDaemonConfigType(Protocol):
    """Class view of ``FanDaemon.Config``."""

    def __call__(
        self,
        *,
        interval_seconds: float = ...,
        heartbeat_seconds: float = ...,
    ) -> FanDaemonConfigLike: ...

    def add_args(self, argparser: argparse.ArgumentParser) -> None: ...

    def from_args(
        self,
        argparser: argparse.ArgumentParser,
        flags: argparse.Namespace,
    ) -> FanDaemonConfigLike: ...


class FanDaemonLike(Protocol):
    """Instance view of ``FanDaemon``."""

    config: FanDaemonConfigLike
    hardware: HardwareLike
    speed: FanSpeedLike
    stop_requested: Event
    active_thresholds: dict[MappingKey, float]
    last_heartbeat: float

    def run(self) -> None: ...

    def control_loop(self) -> None: ...

    def shutdown(self, signum: int | None = None, frame: object = None) -> None: ...

    def _format_status(
        self,
        zone_speeds: dict[int, tuple[int, str, int]],
        temps: dict[str, tuple[int, ...] | None],
    ) -> str: ...

    def _compute_zone_speeds(
        self,
        temps: dict[str, tuple[int, ...] | None],
    ) -> dict[int, tuple[int, str, int]]: ...


class FanDaemonType(Protocol):
    """Class view of ``FanDaemon``."""

    Config: FanDaemonConfigType


FanSpeed = cast(FanSpeedType, _module.FanSpeed)
FanDaemon = cast(FanDaemonType, _module.FanDaemon)
SupermicroH13 = cast(SupermicroH13Type, _module.SupermicroH13)
main = cast("Callable[[], int]", _module.main)

_MODE_QUERY = ("ipmitool", "raw", "0x30", "0x45", "0x00")
_MODE_SET_FULL = ("ipmitool", "raw", "0x30", "0x45", "0x01", "0x01")
_SET_ZONE0_50 = ("ipmitool", "raw", "0x30", "0x70", "0x66", "0x01", "0x00", "0x32")
_GET_ZONE0 = ("ipmitool", "raw", "0x30", "0x70", "0x66", "0x00", "0x00")
_SENSOR_CLASSES = ("K10Temp", "Nvidiasmi", "Smartctl", "Nvmecli", "Ipmitool")


def _make_mock_sensors(
    cpu: tuple[float, ...] | None = (45.0,),
    gpu: tuple[float, ...] | None = (65.0, 70.0),
    hdd: tuple[float, ...] | None = None,
    nvme: tuple[float, ...] | None = None,
) -> list[FakeSensor]:
    """Create mock sensor list for SupermicroH13 tests."""
    return [
        FakeSensor({"cpu": cpu}),
        FakeSensor({"gpu": gpu}),
        FakeSensor({"hdd": hdd}),
        FakeSensor({"nvme": nvme}),
    ]


@final
class FakeSensor:
    """Sensor returning a fixed reading."""

    def __init__(self, result: dict[str, tuple[float, ...] | None]) -> None:
        self.result = result

    def get(self) -> dict[str, tuple[float, ...] | None]:
        return self.result


@final
class FakeSensorClass:
    """Stand-in for a sensor class: records constructor args, returns one instance."""

    def __init__(self) -> None:
        self.instance = FakeSensor({})
        self.calls: list[tuple[object, ...]] = []

    def __call__(self, *args: object) -> FakeSensor:
        self.calls.append(args)
        return self.instance


@final
class FakeStopEvent:
    """Stop event that reports set after ``iterations`` checks; records waits."""

    def __init__(self, iterations: int) -> None:
        self.remaining = iterations
        self.waits: list[float] = []

    def is_set(self) -> bool:
        self.remaining -= 1
        return self.remaining < 0

    def wait(self, timeout: float) -> bool:
        self.waits.append(timeout)
        return False


@final
class FakeClock:
    """Clock whose sleeps advance its time instantly and are recorded."""

    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float, /) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


@final
class FakeRunCmd:
    """Scripted ``run_cmd``: each command pops its next reply; the last one repeats."""

    def __init__(self, replies: dict[tuple[str, ...], list[str | None]]) -> None:
        self.replies = replies
        self.calls: list[tuple[str, ...]] = []

    def __call__(self, cmd: list[str], timeout: float = 5.0) -> str | None:
        del timeout
        self.calls.append(tuple(cmd))
        queue = self.replies[tuple(cmd)]
        return queue.pop(0) if len(queue) > 1 else queue[0]


class MockHardware:
    """Mock hardware for testing."""

    temps: dict[str, tuple[int, ...] | None] | None
    zones: tuple[int, ...]
    zone_speeds: dict[int, int]
    fail_safe_called: bool

    def __init__(self, zones: tuple[int, ...] = (0, 1)) -> None:
        self.zones = zones
        self.temps = {
            "cpu": (50,),
            "gpu": (70, 75),
            "gpu_ipmi": None,
            "ram": None,
            "hdd": None,
            "nvme": None,
            "vrm_soc": None,
            "vrm_cpu": None,
            "vrm_vddio": None,
            "system": None,
            "peripheral": None,
        }
        self.zone_speeds = {}
        self.fail_safe_called = False

    def initialize(self) -> bool:
        return True

    def get_temps(self) -> dict[str, tuple[int, ...] | None] | None:
        return self.temps

    def get_zones(self) -> tuple[int, ...]:
        return self.zones

    def set_zone_speed(self, zone: int, percent: int) -> bool:
        self.zone_speeds[zone] = percent
        return True

    def set_fail_safe(self) -> bool:
        self.fail_safe_called = True
        return True


@pytest.fixture
def sensor_classes(monkeypatch: pytest.MonkeyPatch) -> dict[str, FakeSensorClass]:
    """Replace every sensor class so construction never probes sysfs or /dev."""
    fakes = {name: FakeSensorClass() for name in _SENSOR_CLASSES}
    for name, fake in fakes.items():
        monkeypatch.setattr(sensors, name, fake)
    return fakes


class TestFanSpeedConfigParse:
    def test_basic(self) -> None:
        _, mapping = FanSpeed.Config._parse_speeds("x=40:15,60:30,80:100")
        assert mapping == (
            (40.0, 15.0, None, None),
            (60.0, 30.0, None, None),
            (80.0, 100.0, None, None),
        )

    def test_sorts_by_temp(self) -> None:
        _, mapping = FanSpeed.Config._parse_speeds("x=80:100,40:15,60:30")
        assert mapping == (
            (40.0, 15.0, None, None),
            (60.0, 30.0, None, None),
            (80.0, 100.0, None, None),
        )

    def test_with_hysteresis_celsius(self) -> None:
        _, mapping = FanSpeed.Config._parse_speeds("x=40:15:3,80:100:5")
        assert mapping == ((40.0, 15.0, 3.0, None), (80.0, 100.0, 5.0, None))

    def test_with_hysteresis_full(self) -> None:
        _, mapping = FanSpeed.Config._parse_speeds("x=40:15:3:20,80:100:5:60")
        assert mapping == ((40.0, 15.0, 3.0, 20.0), (80.0, 100.0, 5.0, 60.0))

    def test_with_hysteresis_seconds_empty_celsius(self) -> None:
        # Empty hyst_c placeholder: 70:80::60 means default temp hyst, 60s time hyst.
        _, mapping = FanSpeed.Config._parse_speeds("x=40:15::30,80:100::60")
        assert mapping == ((40.0, 15.0, None, 30.0), (80.0, 100.0, None, 60.0))

    def test_empty_returns_none(self) -> None:
        _, mapping = FanSpeed.Config._parse_speeds("x=")
        assert mapping is None

    def test_too_few_points(self) -> None:
        with pytest.raises(ValueError, match="at least 2"):
            FanSpeed.Config._parse_speeds("x=40:15")

    def test_invalid_speed(self) -> None:
        with pytest.raises(ValueError, match="Speed must be 0-100"):
            FanSpeed.Config._parse_speeds("x=40:15,80:150")

    def test_negative_speed(self) -> None:
        with pytest.raises(ValueError, match="Speed must be 0-100"):
            FanSpeed.Config._parse_speeds("x=40:-1,80:100")

    def test_nan_speed(self) -> None:
        with pytest.raises(ValueError, match="Speed must be 0-100"):
            FanSpeed.Config._parse_speeds("x=40:nan,80:100")

    def test_speed_bounds_inclusive(self) -> None:
        _, mapping = FanSpeed.Config._parse_speeds("x=40:0,80:100")
        assert mapping == ((40.0, 0.0, None, None), (80.0, 100.0, None, None))

    def test_invalid_hysteresis_celsius(self) -> None:
        with pytest.raises(ValueError, match="Hysteresis celsius must be >= 0"):
            FanSpeed.Config._parse_speeds("x=40:15:-5,80:100:5")

    def test_invalid_hysteresis_seconds(self) -> None:
        with pytest.raises(ValueError, match="Hysteresis seconds must be >= 0"):
            FanSpeed.Config._parse_speeds("x=40:15:5:-30,80:100:5:60")

    def test_invalid_format(self) -> None:
        with pytest.raises(ValueError, match="Invalid point format"):
            FanSpeed.Config._parse_speeds("x=40:15:5:10:extra,80:100")

    def test_gpu_zone(self) -> None:
        key, mapping = FanSpeed.Config._parse_speeds("gpu-zone=40:15,80:100")
        assert key == ("gpu", -1, -1)
        assert mapping == ((40.0, 15.0, None, None), (80.0, 100.0, None, None))

    def test_gpu_zone0(self) -> None:
        key, _ = FanSpeed.Config._parse_speeds("gpu-zone0=40:15,80:100")
        assert key == ("gpu", -1, 0)

    def test_gpu0_zone1(self) -> None:
        key, _ = FanSpeed.Config._parse_speeds("gpu0-zone1=40:15,80:100")
        assert key == ("gpu", 0, 1)

    def test_disabled(self) -> None:
        key, mapping = FanSpeed.Config._parse_speeds("hdd-zone=")
        assert key == ("hdd", -1, -1)
        assert mapping is None

    def test_missing_equals(self) -> None:
        with pytest.raises(ValueError, match="missing '='"):
            FanSpeed.Config._parse_speeds("gpu-zone40:15,80:100")

    def test_invalid_key_format(self) -> None:
        with pytest.raises(ValueError, match="Invalid mapping key format"):
            FanSpeed.Config._parse_speeds("123gpu=40:15,80:100")  # Starts with digit.

    def test_ram_zone(self) -> None:
        key, _ = FanSpeed.Config._parse_speeds("ram-zone0=40:15,80:100")
        assert key == ("ram", -1, 0)


class TestFanSpeedGet:
    def test_exact_match(self) -> None:
        m = FanSpeed.Config(
            speeds={
                ("gpu", 0, 1): ((50.0, 20.0, None, None), (80.0, 100.0, None, None)),
            },
        ).setup()
        result = m.get("gpu", 0, 1)
        assert result is not None
        mapping, key = result
        assert mapping == ((50.0, 20.0, None, None), (80.0, 100.0, None, None))
        assert key == ("gpu", 0, 1)

    def test_fallback_to_all_zones(self) -> None:
        m = FanSpeed.Config(
            speeds={
                ("gpu", 0, -1): ((50.0, 20.0, None, None), (80.0, 100.0, None, None)),
            },
        ).setup()
        result = m.get("gpu", 0, 1)
        assert result is not None
        mapping, key = result
        assert mapping == ((50.0, 20.0, None, None), (80.0, 100.0, None, None))
        assert key == ("gpu", 0, -1)  # Matched wildcard zone.

    def test_fallback_to_all_devices(self) -> None:
        m = FanSpeed.Config(
            speeds={
                ("gpu", -1, 1): ((50.0, 20.0, None, None), (80.0, 100.0, None, None)),
            },
        ).setup()
        result = m.get("gpu", 0, 1)
        assert result is not None
        mapping, key = result
        assert mapping == ((50.0, 20.0, None, None), (80.0, 100.0, None, None))
        assert key == ("gpu", -1, 1)  # Matched wildcard device.

    def test_default_gpu(self) -> None:
        m = FanSpeed.Config().setup()
        assert m.get("gpu", 0, 0) is not None
        assert m.get("gpu", 0, 1) is not None

    def test_default_cpu_zone0_only(self) -> None:
        m = FanSpeed.Config().setup()
        assert m.get("cpu", 0, 0) is not None
        assert m.get("cpu", 0, 1) is None


class TestFanSpeedLookup:
    @pytest.fixture
    def m(self) -> FanSpeedLike:
        return FanSpeed.Config(hysteresis_celsius=5.0, hysteresis_seconds=0.0).setup()

    def test_below_min(self, m: FanSpeedLike) -> None:
        mapping = ((40.0, 15.0, None, None), (80.0, 100.0, None, None))
        speed, thresh, drop_time = m.lookup(30, mapping)
        assert speed == 15.0
        assert thresh == 40.0  # Returns first threshold.
        assert drop_time is None

    def test_above_max(self, m: FanSpeedLike) -> None:
        mapping = ((40.0, 15.0, None, None), (80.0, 100.0, None, None))
        speed, thresh, drop_time = m.lookup(90, mapping)
        assert speed == 100.0
        assert thresh == 80.0
        assert drop_time is None

    def test_between_thresholds(self, m: FanSpeedLike) -> None:
        mapping = ((40.0, 15.0, None, None), (80.0, 100.0, None, None))
        speed, thresh, drop_time = m.lookup(60, mapping)
        assert speed == 15.0  # Piecewise constant: 60 >= 40, < 80.
        assert thresh == 40.0
        assert drop_time is None

    def test_hysteresis_rising(self, m: FanSpeedLike) -> None:
        mapping = (
            (40.0, 15.0, 5.0, None),
            (70.0, 50.0, 5.0, None),
            (80.0, 100.0, 5.0, None),
        )
        # Rising from below - active at 40, now at 75 -> should go to 70 threshold.
        speed, thresh, drop_time = m.lookup(75, mapping, active_threshold=40.0)
        assert speed == 50.0
        assert thresh == 70.0
        assert drop_time is None

    def test_hysteresis_falling_stays(self, m: FanSpeedLike) -> None:
        mapping = (
            (40.0, 15.0, 5.0, None),
            (70.0, 50.0, 5.0, None),
            (80.0, 100.0, 5.0, None),
        )
        # Falling from 80 to 68 - should stay at 70 threshold (68 >= 70-5=65)
        speed, thresh, drop_time = m.lookup(68, mapping, active_threshold=70.0)
        assert speed == 50.0
        assert thresh == 70.0
        assert drop_time is None  # Not in drop zone yet.

    def test_hysteresis_falling_drops(self, m: FanSpeedLike) -> None:
        mapping = (
            (40.0, 15.0, 5.0, None),
            (70.0, 50.0, 5.0, None),
            (80.0, 100.0, 5.0, None),
        )
        # Falling from 70 to 64 - should drop to 40 threshold (64 < 70-5=65)
        # With hysteresis_seconds=0, drops immediately.
        speed, thresh, drop_time = m.lookup(64, mapping, active_threshold=70.0)
        assert speed == 15.0
        assert thresh == 40.0
        assert drop_time is None

    def test_time_hysteresis_starts_timer(self) -> None:
        """When temp enters drop zone, timer starts and speed stays high."""
        m = FanSpeed(
            FanSpeed.Config(hysteresis_celsius=0.0, hysteresis_seconds=30.0, speeds={}),
        )
        mapping = ((40.0, 15.0, 5.0, 30.0), (70.0, 50.0, 5.0, 30.0))
        # Temp 64 < 70-5=65, enters drop zone, but timer just started.
        speed, thresh, drop_time = m.lookup(
            64,
            mapping,
            active_threshold=70.0,
            time_in_drop_zone=None,
            current_time=100,
        )
        assert speed == 50.0  # Stay at active speed.
        assert thresh == 70.0  # Stay at active threshold.
        assert drop_time == 100  # Timer started.

    def test_time_hysteresis_waiting(self) -> None:
        """While waiting for time hysteresis, stay at high speed."""
        m = FanSpeed(
            FanSpeed.Config(hysteresis_celsius=0.0, hysteresis_seconds=30.0, speeds={}),
        )
        mapping = ((40.0, 15.0, 5.0, 30.0), (70.0, 50.0, 5.0, 30.0))
        # 15 seconds into 30s wait.
        speed, thresh, drop_time = m.lookup(
            64,
            mapping,
            active_threshold=70.0,
            time_in_drop_zone=100,
            current_time=115,
        )
        assert speed == 50.0
        assert thresh == 70.0
        assert drop_time == 100  # Timer preserved.

    def test_time_hysteresis_expires(self) -> None:
        """When time hysteresis expires, drop to lower speed."""
        m = FanSpeed(
            FanSpeed.Config(hysteresis_celsius=0.0, hysteresis_seconds=30.0, speeds={}),
        )
        mapping = ((40.0, 15.0, 5.0, 30.0), (70.0, 50.0, 5.0, 30.0))
        # 30+ seconds elapsed.
        speed, thresh, drop_time = m.lookup(
            64,
            mapping,
            active_threshold=70.0,
            time_in_drop_zone=100,
            current_time=130,
        )
        assert speed == 15.0  # Dropped.
        assert thresh == 40.0  # New threshold.
        assert drop_time is None  # Timer reset.

    def test_time_hysteresis_reset_on_spike(self) -> None:
        """Temp spike resets the timer."""
        m = FanSpeed(
            FanSpeed.Config(hysteresis_celsius=0.0, hysteresis_seconds=30.0, speeds={}),
        )
        mapping = ((40.0, 15.0, 5.0, 30.0), (70.0, 50.0, 5.0, 30.0))
        # Temp goes back above drop zone threshold (66 >= 65)
        speed, thresh, drop_time = m.lookup(
            66,
            mapping,
            active_threshold=70.0,
            time_in_drop_zone=100,
            current_time=115,
        )
        assert speed == 50.0
        assert thresh == 70.0
        assert drop_time is None  # Timer reset.


class TestFanDaemon:
    @pytest.fixture
    def fan_speed(self) -> FanSpeedLike:
        return FanSpeed.Config(
            speeds={
                ("cpu", -1, -1): (
                    (0.0, 15.0, None, None),
                    (40.0, 15.0, None, None),
                    (80.0, 100.0, None, None),
                ),
                ("gpu", -1, -1): (
                    (0.0, 15.0, None, None),
                    (40.0, 15.0, None, None),
                    (80.0, 100.0, None, None),
                ),
                ("ram", -1, -1): (
                    (0.0, 15.0, None, None),
                    (40.0, 15.0, None, None),
                    (80.0, 100.0, None, None),
                ),
                ("hdd", -1, -1): (
                    (0.0, 15.0, None, None),
                    (25.0, 15.0, None, None),
                    (50.0, 100.0, None, None),
                ),
                ("nvme", -1, -1): (
                    (0.0, 15.0, None, None),
                    (35.0, 15.0, None, None),
                    (70.0, 100.0, None, None),
                ),
            },
            hysteresis_celsius=5.0,
            hysteresis_seconds=0.0,
        ).setup()

    @pytest.fixture
    def hardware(self) -> MockHardware:
        return MockHardware()

    @pytest.fixture
    def daemon(self, fan_speed: FanSpeedLike, hardware: MockHardware) -> FanDaemonLike:
        config = FanDaemon.Config()
        return config.setup(hardware, fan_speed)

    def test_get_temps(self, hardware: MockHardware) -> None:
        temps = hardware.get_temps()
        assert temps is not None
        assert temps["cpu"] == (50,)

    def test_get_temps_failure(self, hardware: MockHardware) -> None:
        hardware.temps = None
        assert hardware.get_temps() is None

    def test_compute_zone_speeds(
        self,
        daemon: FanDaemonLike,
        hardware: MockHardware,
    ) -> None:
        assert hardware.temps is not None
        hardware.temps["cpu"] = (70,)
        hardware.temps["gpu"] = (40,)
        temps = hardware.get_temps()
        assert temps is not None
        speeds = daemon._compute_zone_speeds(temps)
        assert speeds[0][1] == "CPU0"

    def test_control_loop(self, daemon: FanDaemonLike, hardware: MockHardware) -> None:
        daemon.control_loop()
        assert 0 in hardware.zone_speeds

    def test_control_loop_failure_goes_fail_safe(
        self,
        daemon: FanDaemonLike,
        hardware: MockHardware,
    ) -> None:
        hardware.temps = None
        daemon.control_loop()
        assert hardware.fail_safe_called

    def test_hysteresis(self, hardware: MockHardware) -> None:
        # Set up mapping with clear thresholds - use zone 0 specific keys to override defaults.
        fan_speed = FanSpeed.Config(
            speeds={
                ("cpu", -1, 0): ((40.0, 15.0, 5.0, None), (70.0, 50.0, 5.0, None)),
                ("gpu", -1, 0): ((40.0, 15.0, 5.0, None), (70.0, 50.0, 5.0, None)),
                ("ram", -1, 0): ((40.0, 15.0, 5.0, None), (70.0, 50.0, 5.0, None)),
                ("hdd", -1, 0): ((25.0, 15.0, 5.0, None), (50.0, 100.0, 5.0, None)),
                ("nvme", -1, 0): ((35.0, 15.0, 5.0, None), (70.0, 100.0, 5.0, None)),
            },
            hysteresis_celsius=5.0,
            hysteresis_seconds=0.0,  # Disable time hysteresis for this test.
        ).setup()
        daemon = FanDaemon.Config().setup(hardware, fan_speed)
        assert hardware.temps is not None
        hardware.temps["cpu"] = (75,)
        hardware.temps["gpu"] = None
        daemon.control_loop()
        # Should be at 70 threshold -> 50%.
        assert hardware.zone_speeds[0] == 50

        # Drop to 68 - should stay at 50% due to hysteresis (68 >= 70-5=65)
        hardware.temps["cpu"] = (68,)
        daemon.control_loop()
        assert hardware.zone_speeds[0] == 50

        # Drop to 64 - should drop to 15% (64 < 65)
        hardware.temps["cpu"] = (64,)
        daemon.control_loop()
        assert hardware.zone_speeds[0] == 15

    def test_hysteresis_non_winner_threshold_updated(
        self,
        hardware: MockHardware,
    ) -> None:
        """Non-winning devices must update their active_threshold.

        Bug regression test: Previously, only the winning device's threshold
        was updated, causing non-winners to keep stale thresholds and restart
        their hysteresis timers every iteration.
        """
        fan_speed = FanSpeed.Config(
            speeds={
                # Two GPUs with same mapping.
                ("gpu", -1, 0): (
                    (0.0, 15.0, 5.0, None),
                    (70.0, 80.0, 5.0, None),
                    (80.0, 100.0, 5.0, None),
                ),
            },
            hysteresis_celsius=5.0,
            hysteresis_seconds=0.0,  # Immediate drop for easier testing.
        ).setup()
        daemon = FanDaemon.Config().setup(hardware, fan_speed)

        # Both GPUs hot - both at 100%.
        hardware.temps = {"gpu": (85, 85)}
        daemon.control_loop()
        assert hardware.zone_speeds[0] == 100
        # Both should have active_threshold=80.
        assert daemon.active_thresholds[("gpu", 0, 0)] == 80.0
        assert daemon.active_thresholds[("gpu", 1, 0)] == 80.0

        # gpu0 cools to 20C, gpu1 stays hot at 85C
        # gpu0 should drop to threshold=0, gpu1 stays at threshold=80.
        hardware.temps = {"gpu": (20, 85)}
        daemon.control_loop()
        assert hardware.zone_speeds[0] == 100  # gpu1 wins.
        # CRITICAL: gpu0's threshold must be updated even though it lost
        assert daemon.active_thresholds[("gpu", 0, 0)] == 0.0  # Dropped!
        assert daemon.active_thresholds[("gpu", 1, 0)] == 80.0  # Still high.

        # Now gpu1 also cools - should drop immediately since gpu0 already dropped.
        hardware.temps = {"gpu": (20, 20)}
        daemon.control_loop()
        # With the bug, gpu0 would restart its timer here because its
        # threshold was stale. With the fix, both are at threshold=0.
        assert hardware.zone_speeds[0] == 15  # Both at low speed.
        assert daemon.active_thresholds[("gpu", 0, 0)] == 0.0
        assert daemon.active_thresholds[("gpu", 1, 0)] == 0.0

    def test_control_loop_set_zone_speed_failure(
        self,
        daemon: FanDaemonLike,
        hardware: MockHardware,
    ) -> None:
        with patch.object(hardware, "set_zone_speed", return_value=False):
            daemon.control_loop()
        assert hardware.fail_safe_called

    def test_compute_zone_speeds_no_candidates(self, hardware: MockHardware) -> None:
        # Use empty mappings.
        hardware.zones = (0,)
        fan_speed = FanSpeed.Config(speeds={}).setup()
        daemon = FanDaemon.Config().setup(hardware, fan_speed)
        assert hardware.temps is not None
        hardware.temps["cpu"] = None
        hardware.temps["gpu"] = None
        temps = hardware.get_temps()
        assert temps is not None
        speeds = daemon._compute_zone_speeds(temps)
        assert speeds[0] == (100, "none", 0)  # fail-safe when no mappings.

    def test_arbitrary_device_key_decoupled(self) -> None:
        """Prove hardware and mapping flags are decoupled.

        Hardware can return any arbitrary key, and a --speeds flag can
        reference that key without any hardcoded coupling in FanDaemon.
        """
        # Parse a mapping for an arbitrary device type "custom_sensor"
        key, mapping = FanSpeed.Config._parse_speeds("custom_sensor-zone0=50:30,80:100")
        assert key == ("custom_sensor", -1, 0)
        assert mapping is not None

        # Create config with this custom mapping.
        fan_speed = FanSpeed.Config(speeds={key: mapping}).setup()

        # Create mock hardware that returns the arbitrary key.
        @final
        class CustomHardware:
            zones = (0,)

            def initialize(self) -> bool:
                return True

            def get_temps(self) -> dict[str, tuple[int, ...] | None]:
                return {
                    "custom_sensor": (75,),  # Arbitrary key from hardware.
                    "another_sensor": (40,),  # Another arbitrary key, no mapping.
                }

            def get_zones(self) -> tuple[int, ...]:
                return self.zones

            def set_zone_speed(self, zone: int, percent: int) -> bool:
                del zone, percent
                return True

            def set_fail_safe(self) -> bool:
                return True

        daemon = FanDaemon.Config().setup(CustomHardware(), fan_speed)
        temps = daemon.hardware.get_temps()
        assert temps is not None
        speeds = daemon._compute_zone_speeds(temps)

        # custom_sensor at 75°C should trigger the 50:30 threshold -> 30%.
        assert speeds[0][0] == 30
        assert speeds[0][1] == "CUSTOM_SENSOR0"
        assert speeds[0][2] == 75


class TestSupermicroH13:
    """Tests for SupermicroH13 hardware class with mocked sensors."""

    @pytest.fixture
    def clock(self) -> FakeClock:
        return FakeClock()

    @pytest.fixture
    def hw(
        self,
        sensor_classes: dict[str, FakeSensorClass],
        clock: FakeClock,
    ) -> SupermicroH13Like:
        del sensor_classes
        hw = SupermicroH13(SupermicroH13.Config(), clock=clock)
        hw._sensors = _make_mock_sensors()
        return hw

    def test_get_temps_success(self, hw: SupermicroH13Like) -> None:
        hw._sensors = _make_mock_sensors(
            cpu=(45.0,),
            gpu=(65.0, 70.0),
            hdd=(35.0,),
            nvme=(42.0,),
        )
        assert hw.get_temps() == {
            "cpu": (45,),
            "gpu": (65, 70),
            "hdd": (35,),
            "nvme": (42,),
        }

    def test_get_temps_keeps_reading_over_later_none(
        self,
        hw: SupermicroH13Like,
    ) -> None:
        late = FakeSensor({"cpu": None, "ram": None})
        hw._sensors = [*_make_mock_sensors(), late]
        assert hw.get_temps() == {
            "cpu": (45,),
            "gpu": (65, 70),
            "hdd": None,
            "nvme": None,
            "ram": None,
        }

    def test_get_temps_cpu_failure(self, hw: SupermicroH13Like) -> None:
        hw._sensors = _make_mock_sensors(cpu=None, gpu=(65.0,))
        temps = hw.get_temps()
        assert temps is None

    def test_get_temps_cpu_empty(self, hw: SupermicroH13Like) -> None:
        hw._sensors = _make_mock_sensors(cpu=(), gpu=(65.0,))
        assert hw.get_temps() is None

    def test_get_temps_gpu_failure(self, hw: SupermicroH13Like) -> None:
        hw._sensors = _make_mock_sensors(cpu=(45.0,), gpu=None)
        temps = hw.get_temps()
        assert temps is None

    def test_get_temps_gpu_empty(self, hw: SupermicroH13Like) -> None:
        hw._sensors = _make_mock_sensors(cpu=(45.0,), gpu=())
        assert hw.get_temps() is None

    def test_get_temps_with_hdd(self, hw: SupermicroH13Like) -> None:
        hw._sensors = _make_mock_sensors(hdd=(35.0,))
        temps = hw.get_temps()
        assert temps is not None
        assert temps["hdd"] == (35,)

    def test_get_temps_with_nvme(self, hw: SupermicroH13Like) -> None:
        hw._sensors = _make_mock_sensors(nvme=(42.0,))
        temps = hw.get_temps()
        assert temps is not None
        assert temps["nvme"] == (42,)

    def test_set_zone_speed_success(
        self,
        hw: SupermicroH13Like,
        clock: FakeClock,
    ) -> None:
        run_cmd = FakeRunCmd({_SET_ZONE0_50: [""]})
        with patch.object(sensors, "run_cmd", side_effect=run_cmd):
            result = hw.set_zone_speed(0, 50)
        assert result is True
        assert run_cmd.calls == [_SET_ZONE0_50]
        assert clock.sleeps == [2.0]

    def test_set_zone_speed_skips_if_unchanged(self, hw: SupermicroH13Like) -> None:
        """Setting same speed twice skips the IPMI call."""
        run_cmd = FakeRunCmd({_SET_ZONE0_50: [""]})
        with patch.object(sensors, "run_cmd", side_effect=run_cmd):
            # First call should set speed.
            assert hw.set_zone_speed(0, 50) is True
            assert run_cmd.calls == [_SET_ZONE0_50]
            # Second call with same speed should skip.
            assert hw.set_zone_speed(0, 50) is True
            assert run_cmd.calls == [_SET_ZONE0_50]  # No additional call.

    def test_set_zone_speed_failure(
        self,
        hw: SupermicroH13Like,
        clock: FakeClock,
    ) -> None:
        run_cmd = FakeRunCmd({_SET_ZONE0_50: [None]})
        with patch.object(sensors, "run_cmd", side_effect=run_cmd):
            assert hw.set_zone_speed(0, 50) is False
            # A failed write is not cached, so the next call retries it.
            assert hw.set_zone_speed(0, 50) is False
        assert run_cmd.calls == [_SET_ZONE0_50, _SET_ZONE0_50]
        assert clock.sleeps == []

    @pytest.mark.parametrize(
        ("readback", "warnings"),
        [
            (" 32\n", ()),
            ("1e\n", ("Zone 0: set 50% but BMC reports 30%",)),
            (None, ()),
            ("zz\n", ()),
        ],
    )
    def test_set_zone_speed_debug_readback(
        self,
        hw: SupermicroH13Like,
        caplog: pytest.LogCaptureFixture,
        readback: str | None,
        warnings: tuple[str, ...],
    ) -> None:
        caplog.set_level(logging.DEBUG, logger="fan-daemon")
        run_cmd = FakeRunCmd({_SET_ZONE0_50: [""], _GET_ZONE0: [readback]})
        with patch.object(sensors, "run_cmd", side_effect=run_cmd):
            assert hw.set_zone_speed(0, 50) is True
        assert run_cmd.calls == [_SET_ZONE0_50, _GET_ZONE0]
        assert (
            tuple(
                r.getMessage() for r in caplog.records if r.levelno == logging.WARNING
            )
            == warnings
        )

    def test_set_zone_speed_no_readback_above_debug(
        self,
        hw: SupermicroH13Like,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        caplog.set_level(logging.INFO, logger="fan-daemon")
        run_cmd = FakeRunCmd({_SET_ZONE0_50: [""]})
        with patch.object(sensors, "run_cmd", side_effect=run_cmd):
            assert hw.set_zone_speed(0, 50) is True
        assert run_cmd.calls == [_SET_ZONE0_50]

    @pytest.mark.parametrize(
        ("reply", "speed"),
        [("64\n", 100), ("0f", 15), (None, None), ("", None), ("na", None)],
    )
    def test_get_zone_speed(
        self,
        hw: SupermicroH13Like,
        reply: str | None,
        speed: int | None,
    ) -> None:
        run_cmd = FakeRunCmd({_GET_ZONE0: [reply]})
        with patch.object(sensors, "run_cmd", side_effect=run_cmd):
            assert hw._get_zone_speed(0) == speed
        assert run_cmd.calls == [_GET_ZONE0]

    def test_set_fail_safe(self, hw: SupermicroH13Like, clock: FakeClock) -> None:
        run_cmd = FakeRunCmd({_SET_ZONE0_50: [""], _MODE_QUERY: ["01"]})
        with patch.object(sensors, "run_cmd", side_effect=run_cmd):
            assert hw.set_zone_speed(0, 50) is True
            assert hw.set_fail_safe() is True
            # The speed cache was cleared, so the same speed is written again.
            assert hw.set_zone_speed(0, 50) is True
        assert run_cmd.calls == [_SET_ZONE0_50, _MODE_QUERY, _SET_ZONE0_50]
        assert clock.sleeps == [2.0, 2.0]

    def test_set_fail_safe_retries_until_ready(
        self,
        hw: SupermicroH13Like,
        clock: FakeClock,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        run_cmd = FakeRunCmd({_MODE_QUERY: [None, "01"], _MODE_SET_FULL: [None]})
        with patch.object(sensors, "run_cmd", side_effect=run_cmd):
            assert hw.set_fail_safe() is True
        assert run_cmd.calls == [_MODE_QUERY, _MODE_SET_FULL, _MODE_QUERY]
        assert clock.sleeps == [5.0]
        assert "Fail-safe failed, retrying in 5s..." in caplog.messages

    def test_set_fail_safe_times_out(
        self,
        sensor_classes: dict[str, FakeSensorClass],
        clock: FakeClock,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        del sensor_classes
        hw = SupermicroH13(
            SupermicroH13.Config(ipmi_ready_timeout_seconds=10.0),
            clock=clock,
        )
        run_cmd = FakeRunCmd({_MODE_QUERY: [None], _MODE_SET_FULL: [None]})
        with patch.object(sensors, "run_cmd", side_effect=run_cmd):
            assert hw.set_fail_safe() is False
        # Attempts at t=0, 5 and 10; the deadline is inclusive.
        assert clock.sleeps == [5.0, 5.0]
        assert len(run_cmd.calls) == 6
        assert "Failed to set fail-safe after 10s" in caplog.messages

    def test_initialize(self, hw: SupermicroH13Like, clock: FakeClock) -> None:
        run_cmd = FakeRunCmd({_MODE_QUERY: ["01"]})
        with patch.object(sensors, "run_cmd", side_effect=run_cmd):
            assert hw.initialize() is True
        assert run_cmd.calls == [_MODE_QUERY]
        assert clock.sleeps == []

    def test_initialize_retries_until_ready(
        self,
        hw: SupermicroH13Like,
        clock: FakeClock,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        run_cmd = FakeRunCmd({_MODE_QUERY: [None, "01"], _MODE_SET_FULL: [None]})
        with patch.object(sensors, "run_cmd", side_effect=run_cmd):
            assert hw.initialize() is True
        assert run_cmd.calls == [_MODE_QUERY, _MODE_SET_FULL, _MODE_QUERY]
        assert clock.sleeps == [5.0]
        assert "BMC not ready, retrying in 5s..." in caplog.messages

    def test_initialize_times_out(
        self,
        sensor_classes: dict[str, FakeSensorClass],
        clock: FakeClock,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        del sensor_classes
        hw = SupermicroH13(
            SupermicroH13.Config(ipmi_ready_timeout_seconds=10.0),
            clock=clock,
        )
        run_cmd = FakeRunCmd({_MODE_QUERY: [None], _MODE_SET_FULL: [None]})
        with patch.object(sensors, "run_cmd", side_effect=run_cmd):
            assert hw.initialize() is False
        # Attempts at t=0, 5 and 10; the deadline is inclusive.
        assert clock.sleeps == [5.0, 5.0]
        assert len(run_cmd.calls) == 6
        assert "BMC not ready after 10s" in caplog.messages

    def test_get_zones(self, hw: SupermicroH13Like) -> None:
        assert hw.get_zones() == (0, 1)

    def test_set_full_mode_already_full(
        self,
        hw: SupermicroH13Like,
        clock: FakeClock,
    ) -> None:
        run_cmd = FakeRunCmd({_MODE_QUERY: [" 01\n"]})
        with patch.object(sensors, "run_cmd", side_effect=run_cmd):
            assert hw._set_full_mode() is True
        assert run_cmd.calls == [_MODE_QUERY]
        assert clock.sleeps == []

    def test_set_full_mode_needs_set(
        self,
        hw: SupermicroH13Like,
        clock: FakeClock,
    ) -> None:
        run_cmd = FakeRunCmd({_MODE_QUERY: ["00"], _MODE_SET_FULL: [""]})
        with patch.object(sensors, "run_cmd", side_effect=run_cmd):
            assert hw._set_full_mode() is True
        assert run_cmd.calls == [_MODE_QUERY, _MODE_SET_FULL]
        assert clock.sleeps == [2.0]

    def test_set_full_mode_failure(
        self,
        hw: SupermicroH13Like,
        clock: FakeClock,
    ) -> None:
        run_cmd = FakeRunCmd({_MODE_QUERY: [None], _MODE_SET_FULL: [None]})
        with patch.object(sensors, "run_cmd", side_effect=run_cmd):
            assert hw._set_full_mode() is False
        assert run_cmd.calls == [_MODE_QUERY, _MODE_SET_FULL]
        assert clock.sleeps == []

    def test_ipmi_temps_adds_ipmitool_sensor(
        self,
        sensor_classes: dict[str, FakeSensorClass],
    ) -> None:
        """When ipmi_temps=True, Ipmitool sensor is added."""
        config = SupermicroH13.Config(ipmi_temps=True)
        hw = config.setup()
        assert sensor_classes["Ipmitool"].calls == [(config.ipmi_sensors,)]
        assert hw._sensors == [
            sensor_classes[name].instance for name in _SENSOR_CLASSES
        ]

    def test_ipmi_temps_false_no_ipmitool_sensor(
        self,
        sensor_classes: dict[str, FakeSensorClass],
    ) -> None:
        """When ipmi_temps=False (default), no Ipmitool sensor."""
        hw = SupermicroH13.Config(ipmi_temps=False).setup()
        assert sensor_classes["Ipmitool"].calls == []
        assert hw._sensors == [
            sensor_classes[name].instance for name in _SENSOR_CLASSES[:-1]
        ]


class TestConfigFromArgs:
    """Tests for Config.from_args methods."""

    def test_fan_speed_config_from_args(self) -> None:
        argparser = argparse.ArgumentParser()
        FanSpeed.Config.add_args(argparser)
        args = argparser.parse_args(
            [
                "--speeds",
                "gpu=50:20,80:100",
                "--speeds",
                "hdd=",
                "--hysteresis_celsius",
                "3",
                "--hysteresis_seconds",
                "7",
            ],
        )
        config = FanSpeed.Config.from_args(argparser, args)
        assert config.hysteresis_celsius == 3.0
        assert config.hysteresis_seconds == 7.0
        assert config.speeds[("gpu", -1, -1)] == (
            (50.0, 20.0, None, None),
            (80.0, 100.0, None, None),
        )
        assert config.speeds[("hdd", -1, -1)] is None

    def test_fan_speed_config_from_args_no_speeds(self) -> None:
        argparser = argparse.ArgumentParser()
        FanSpeed.Config.add_args(argparser)
        args = argparser.parse_args([])
        config = FanSpeed.Config.from_args(argparser, args)
        assert config == FanSpeed.Config()

    def test_supermicro_h13_config_from_args(self) -> None:
        argparser = argparse.ArgumentParser()
        SupermicroH13.Config.add_args(argparser)
        args = argparser.parse_args([])
        config = SupermicroH13.Config.from_args(argparser, args)
        assert config == SupermicroH13.Config()

    def test_supermicro_h13_config_from_args_ipmi_temps(self) -> None:
        argparser = argparse.ArgumentParser()
        SupermicroH13.Config.add_args(argparser)
        args = argparser.parse_args(["--ipmi-temps"])
        config = SupermicroH13.Config.from_args(argparser, args)
        assert config == SupermicroH13.Config(ipmi_temps=True)

    def test_fan_daemon_config_from_args(self) -> None:
        argparser = argparse.ArgumentParser()
        FanDaemon.Config.add_args(argparser)
        args = argparser.parse_args(
            ["--interval_seconds", "10", "--heartbeat_seconds", "60"],
        )
        config = FanDaemon.Config.from_args(argparser, args)
        assert config == FanDaemon.Config(interval_seconds=10.0, heartbeat_seconds=60.0)

    def test_fan_daemon_config_from_args_defaults(self) -> None:
        argparser = argparse.ArgumentParser()
        FanDaemon.Config.add_args(argparser)
        args = argparser.parse_args([])
        config = FanDaemon.Config.from_args(argparser, args)
        assert config.interval_seconds == 5.0
        assert config.heartbeat_seconds == 30.0


class TestFanDaemonLifecycle:
    """Tests for FanDaemon run/shutdown lifecycle."""

    def test_format_status(self) -> None:
        hardware = MockHardware()
        fan_speed = FanSpeed.Config().setup()
        daemon = FanDaemon.Config().setup(hardware, fan_speed)

        # (speed, trigger, temp)
        zone_speeds = {0: (50, "GPU0", 70), 1: (30, "CPU0", 45)}
        temps: dict[str, tuple[int, ...] | None] = {
            "cpu": (45,),
            "gpu": (70,),
            "ram": None,
        }

        status = daemon._format_status(zone_speeds, temps)
        assert status == "\n".join(
            [
                "z0=50% z1=30%",
                "      cpu0   45C  z0:25%  <-- z1",
                "      gpu0   70C  z0:40%  z1:100%  <-- z0",
            ],
        )

    def test_format_status_with_informational_sensors(self) -> None:
        """Sensors without speed curves (gpu_ipmi, vrm_cpu) appear in output."""
        hardware = MockHardware()
        # Only gpu has a curve in defaults, gpu_ipmi and vrm_cpu don't.
        fan_speed = FanSpeed.Config(
            speeds={
                ("gpu", -1, -1): ((0.0, 15.0, None, None), (80.0, 100.0, None, None)),
            },
        ).setup()
        daemon = FanDaemon.Config().setup(hardware, fan_speed)

        zone_speeds = {0: (50, "GPU0", 70)}
        # gpu_ipmi and vrm_cpu have no speed curves - informational only.
        temps: dict[str, tuple[int, ...] | None] = {
            "vrm_cpu": (45,),
            "gpu": (70,),
            "gpu_ipmi": (72,),
        }

        status = daemon._format_status(zone_speeds, temps)
        # Devices with curves come first; the rest follow, informational.
        assert status == "\n".join(
            [
                "z0=50%",
                "      gpu0        70C  z*:15%  <-- z0",
                "      vrm_cpu0    45C",
                "      gpu_ipmi0   72C",
            ],
        )

    def test_format_status_wildcard_split_by_hysteresis(self) -> None:
        """One wildcard curve shows per-zone speeds when hysteresis holds one zone."""
        hardware = MockHardware()
        fan_speed = FanSpeed.Config(
            speeds={
                ("gpu", -1, -1): ((0.0, 15.0, None, None), (80.0, 100.0, None, None)),
            },
            hysteresis_celsius=5.0,
        ).setup()
        daemon = FanDaemon.Config().setup(hardware, fan_speed)
        daemon.active_thresholds[("gpu", 0, 0)] = 80.0

        status = daemon._format_status(
            {0: (100, "GPU0", 78), 1: (15, "GPU0", 78)},
            {"gpu": (78,)},
        )
        assert status == "z0=100% z1=15%\n      gpu0   78C  z0:100%  z1:15%  <-- z0,z1"

    def test_heartbeat_logging(self, caplog: pytest.LogCaptureFixture) -> None:
        caplog.set_level(logging.INFO, logger="fan-daemon")
        hardware = MockHardware()
        fan_speed = FanSpeed.Config().setup()
        config = FanDaemon.Config(heartbeat_seconds=30.0)
        daemon = config.setup(hardware, fan_speed)

        clock = FakeClock()
        with patch.object(_module, "time", clock):
            # First call logs (speeds changed) and sets heartbeat.
            clock.now = 1000.0
            daemon.control_loop()
            assert daemon.last_heartbeat == 1000.0
            assert len(caplog.records) == 1

            # Same speeds, heartbeat not yet due: nothing at INFO.
            clock.now = 1029.0
            daemon.control_loop()
            assert daemon.last_heartbeat == 1000.0
            assert len(caplog.records) == 1

            # Heartbeat due exactly at the interval.
            clock.now = 1030.0
            daemon.control_loop()
        assert daemon.last_heartbeat == 1030.0
        first, beat = caplog.messages
        head, _, rest = first.partition("\n")
        assert beat == f"{head} (heartbeat)\n{rest}"

    def test_heartbeat_disabled(self, caplog: pytest.LogCaptureFixture) -> None:
        caplog.set_level(logging.INFO, logger="fan-daemon")
        daemon = FanDaemon.Config(heartbeat_seconds=0.0).setup(
            MockHardware(),
            FanSpeed.Config().setup(),
        )
        clock = FakeClock()
        with patch.object(_module, "time", clock):
            clock.now = 1000.0
            daemon.control_loop()
            clock.now = 5000.0
            daemon.control_loop()
        assert len(caplog.records) == 1
        assert daemon.last_heartbeat == 1000.0

    def test_shutdown(self) -> None:
        hardware = MockHardware()
        fan_speed = FanSpeed.Config().setup()
        daemon = FanDaemon.Config().setup(hardware, fan_speed)

        with pytest.raises(SystemExit) as exc_info:
            daemon.shutdown(signum=15)
        assert exc_info.value.code == 0
        assert daemon.stop_requested.is_set()
        assert hardware.fail_safe_called


class TestFromArgsErrors:
    """Tests for from_args error paths."""

    def test_fan_speed_config_from_args_invalid_speeds(self) -> None:
        """Test from_args with invalid speeds spec triggers argparser.error."""
        argparser = argparse.ArgumentParser()
        FanSpeed.Config.add_args(argparser)
        # Use invalid spec that will cause _parse_speeds to raise ValueError.
        args = argparser.parse_args(["--speeds", "invalid"])

        with pytest.raises(SystemExit):  # argparser.error() calls sys.exit.
            FanSpeed.Config.from_args(argparser, args)

    def test_fan_daemon_config_from_args_interval_zero(self) -> None:
        """Test from_args with interval_seconds <= 0 triggers argparser.error."""
        argparser = argparse.ArgumentParser()
        FanDaemon.Config.add_args(argparser)
        args = argparser.parse_args(["--interval_seconds", "0"])

        with pytest.raises(SystemExit):  # argparser.error() calls sys.exit.
            FanDaemon.Config.from_args(argparser, args)

    def test_fan_daemon_config_from_args_interval_negative(self) -> None:
        """Test from_args with negative interval_seconds triggers argparser.error."""
        argparser = argparse.ArgumentParser()
        FanDaemon.Config.add_args(argparser)
        args = argparser.parse_args(["--interval_seconds", "-5"])

        with pytest.raises(SystemExit):  # argparser.error() calls sys.exit.
            FanDaemon.Config.from_args(argparser, args)


class TestFanDaemonRun:
    """Tests for FanDaemon.run() method."""

    @pytest.fixture(autouse=True)
    def signal_calls(self) -> Iterator[MagicMock]:
        """Keep run() from installing real handlers in the test process."""
        mock_signal = MagicMock()
        with patch.object(signal, "signal", mock_signal):
            yield mock_signal

    def test_run_calls_initialize(self, signal_calls: MagicMock) -> None:
        """Test that run() installs handlers, initializes, and loops."""
        hardware = MockHardware()
        fan_speed = FanSpeed.Config().setup()
        daemon = FanDaemon.Config().setup(hardware, fan_speed)
        stop = FakeStopEvent(iterations=1)

        with (
            patch.object(daemon, "stop_requested", stop),
            patch.object(hardware, "initialize", return_value=True) as initialize,
        ):
            daemon.run()

        initialize.assert_called_once_with()
        assert signal_calls.call_args_list == [
            ((signal.SIGTERM, daemon.shutdown),),
            ((signal.SIGINT, daemon.shutdown),),
        ]
        assert hardware.zone_speeds == {0: 50, 1: 100}
        assert stop.waits == [5.0]

    def test_run_control_loop_exception_sets_fail_safe(self) -> None:
        """Test that exceptions in control_loop trigger fail-safe."""
        hardware = MockHardware()
        fan_speed = FanSpeed.Config().setup()
        daemon = FanDaemon.Config(interval_seconds=7.0).setup(hardware, fan_speed)
        stop = FakeStopEvent(iterations=2)

        with (
            patch.object(daemon, "stop_requested", stop),
            patch.object(hardware, "set_fail_safe", return_value=True) as fail_safe,
            patch.object(
                daemon,
                "control_loop",
                side_effect=[RuntimeError("Test error"), None],
            ) as control_loop,
        ):
            daemon.run()

        assert control_loop.call_count == 2
        # Once for the error, once on exit.
        assert fail_safe.call_count == 2
        assert stop.waits == [7.0, 7.0]

    def test_run_sets_fail_safe_on_exit(self) -> None:
        """Test that run() sets fail-safe when exiting normally."""
        hardware = MockHardware()
        fan_speed = FanSpeed.Config().setup()
        daemon = FanDaemon.Config().setup(hardware, fan_speed)
        with patch.object(daemon, "stop_requested", FakeStopEvent(iterations=0)):
            daemon.run()

        assert hardware.zone_speeds == {}
        assert hardware.fail_safe_called

    def test_run_exits_if_initialize_fails(self) -> None:
        """Test that run() exits with code 1 if hardware.initialize() fails."""
        hardware = MockHardware()
        fan_speed = FanSpeed.Config().setup()
        daemon = FanDaemon.Config().setup(hardware, fan_speed)

        with (
            patch.object(hardware, "initialize", return_value=False),
            pytest.raises(SystemExit) as exc_info,
        ):
            daemon.run()
        assert exc_info.value.code == 1

    def test_run_exits_if_get_temps_fails_at_startup(self) -> None:
        """Test that run() exits with code 1 if initial get_temps() returns None."""
        hardware = MockHardware()
        hardware.temps = None
        fan_speed = FanSpeed.Config().setup()
        daemon = FanDaemon.Config().setup(hardware, fan_speed)

        with pytest.raises(SystemExit) as exc_info:
            daemon.run()
        assert exc_info.value.code == 1

    def test_run_exits_if_mapping_references_missing_sensor(
        self,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """Test that run() exits if speed mapping references non-existent sensor."""
        hardware = MockHardware()
        # Hardware only returns cpu temps, but we have a mapping for "nonexistent"
        hardware.temps = {"cpu": (45,)}

        fan_speed = FanSpeed.Config(
            speeds={
                ("nonexistent", -1, -1): (
                    (0.0, 15.0, None, None),
                    (80.0, 100.0, None, None),
                ),
                ("cpu", -1, -1): ((0.0, 15.0, None, None), (80.0, 100.0, None, None)),
                ("disabled", -1, -1): None,
                ("absent", 0, 1): ((0.0, 15.0, None, None), (80.0, 100.0, None, None)),
            },
        ).setup()
        daemon = FanDaemon.Config().setup(hardware, fan_speed)

        with pytest.raises(SystemExit) as exc_info:
            daemon.run()
        assert exc_info.value.code == 1
        assert "Speed mappings reference missing sensors: absent, nonexistent" in (
            caplog.messages
        )


class TestMain:
    """Tests for the command-line entry point."""

    def test_main_builds_daemon_from_flags(
        self,
        monkeypatch: pytest.MonkeyPatch,
        sensor_classes: dict[str, FakeSensorClass],
    ) -> None:
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "fan-daemon.py",
                "--ipmi-temps",
                "--speeds",
                "hdd=",
                "--hysteresis_celsius",
                "3",
                "--interval_seconds",
                "7",
                "--heartbeat_seconds",
                "0",
                "--log-level",
                "DEBUG",
            ],
        )
        captured: list[FanDaemonLike] = []
        with (
            patch.object(FanDaemon, "run", autospec=True, side_effect=captured.append),
            patch.object(logging, "basicConfig") as basic_config,
        ):
            assert main() == 0

        basic_config.assert_called_once_with(
            level=logging.DEBUG,
            format="%(levelname)s: %(message)s",
        )
        (daemon,) = captured
        assert daemon.config == FanDaemon.Config(
            interval_seconds=7.0,
            heartbeat_seconds=0.0,
        )
        assert daemon.speed.config.hysteresis_celsius == 3.0
        assert daemon.speed.config.speeds[("hdd", -1, -1)] is None
        hardware = cast(SupermicroH13Like, daemon.hardware)
        assert hardware.config == SupermicroH13.Config(ipmi_temps=True)
        assert sensor_classes["Ipmitool"].calls == [
            (SupermicroH13.Config().ipmi_sensors,),
        ]

    def test_main_defaults(
        self,
        monkeypatch: pytest.MonkeyPatch,
        sensor_classes: dict[str, FakeSensorClass],
    ) -> None:
        del sensor_classes
        monkeypatch.setattr(sys, "argv", ["fan-daemon.py"])
        captured: list[FanDaemonLike] = []
        with (
            patch.object(FanDaemon, "run", autospec=True, side_effect=captured.append),
            patch.object(logging, "basicConfig") as basic_config,
        ):
            assert main() == 0

        basic_config.assert_called_once_with(
            level=logging.INFO,
            format="%(levelname)s: %(message)s",
        )
        (daemon,) = captured
        assert daemon.config == FanDaemon.Config()
        assert daemon.speed.config == FanSpeed.Config()
        assert cast(SupermicroH13Like, daemon.hardware).config == SupermicroH13.Config()


class TestEdgeCases:
    """Edge case tests for better coverage."""

    def test_parse_speeds_empty_part(self) -> None:
        # Test with empty part between commas.
        _, mapping = FanSpeed.Config._parse_speeds("x=40:15,,80:100")
        assert mapping == ((40.0, 15.0, None, None), (80.0, 100.0, None, None))


if __name__ == "__main__":
    from codedoctor.lib.testing.runner import test_main

    test_main(__file__)
