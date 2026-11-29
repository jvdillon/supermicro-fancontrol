"""Unit tests for fan-daemon.py."""

from __future__ import annotations

from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
from types import MethodType
from typing import TYPE_CHECKING, Final, Protocol, cast, final

import argparse
import logging
import os
import re
import signal
import sys
import time

import pytest

import sensors


if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence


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
Temps = dict[str, tuple[int, ...] | None]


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
        *,
        current_time: float,
        active_threshold: float | None = None,
        time_in_drop_zone: float | None = None,
    ) -> tuple[float, float, float | None]: ...


class FanSpeedType(Protocol):
    """Class view of ``FanSpeed``."""

    Config: FanSpeedConfigType

    def __call__(self, config: FanSpeedConfigLike) -> FanSpeedLike: ...


class ClockLike(Protocol):
    """Mirror of ``Clock``."""

    def time(self) -> float: ...

    def sleep(self, seconds: float, /) -> None: ...


class RunCmdLike(Protocol):
    """Mirror of ``RunCmd``."""

    def __call__(self, cmd: list[str], timeout: float = 5.0) -> str | None: ...


class HardwareLike(Protocol):
    """Mirror of ``Hardware``."""

    def initialize(self) -> bool: ...

    def get_temps(self) -> Temps | None: ...

    def get_zones(self) -> tuple[int, ...]: ...

    def set_zone_speed(self, zone: int, percent: int) -> bool: ...

    def set_fail_safe(self) -> bool: ...


class SensorLike(Protocol):
    """Mirror of ``sensors.Sensor``."""

    def get(self) -> dict[str, tuple[float, ...] | None]: ...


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

    def from_args(self, flags: argparse.Namespace) -> SupermicroH13ConfigLike: ...


class SupermicroH13Like(HardwareLike, Protocol):
    """Instance view of ``SupermicroH13``."""

    config: SupermicroH13ConfigLike
    _sensors: Sequence[SensorLike]

    def _get_zone_speed(self, zone: int) -> int | None: ...

    def _set_full_mode(self) -> bool: ...


class SupermicroH13Type(Protocol):
    """Class view of ``SupermicroH13``."""

    Config: SupermicroH13ConfigType

    def __call__(
        self,
        config: SupermicroH13ConfigLike,
        *,
        sensor_list: Sequence[SensorLike],
        clock: ClockLike = ...,
        run_cmd: RunCmdLike = ...,
    ) -> SupermicroH13Like: ...


class FanDaemonConfigLike(Protocol):
    """Instance view of ``FanDaemon.Config``."""

    interval_seconds: float
    heartbeat_seconds: float

    def setup(
        self,
        hardware: HardwareLike,
        speed: FanSpeedLike,
        *,
        clock: ClockLike = ...,
    ) -> FanDaemonLike: ...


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


class StopEventLike(Protocol):
    """The part of ``threading.Event`` the daemon uses."""

    def is_set(self) -> bool: ...

    def set(self) -> None: ...

    def wait(self, timeout: float | None = None) -> bool: ...


class FanDaemonLike(Protocol):
    """Instance view of ``FanDaemon``."""

    config: FanDaemonConfigLike
    hardware: HardwareLike
    speed: FanSpeedLike
    stop_requested: StopEventLike
    active_thresholds: dict[MappingKey, float]
    time_in_drop_zone: dict[MappingKey, float | None]
    last_heartbeat: float

    def run(self) -> None: ...

    def control_loop(self) -> None: ...

    def shutdown(self, signum: int | None = None, frame: object = None) -> None: ...

    def _format_status(
        self,
        zone_speeds: dict[int, tuple[int, str, int]],
        temps: Temps,
    ) -> str: ...

    def _compute_zone_speeds(self, temps: Temps) -> dict[int, tuple[int, str, int]]: ...


class FanDaemonType(Protocol):
    """Class view of ``FanDaemon``."""

    Config: FanDaemonConfigType
    shutdown: Callable[..., None]


class MainLike(Protocol):
    """Mirror of ``main``."""

    def __call__(
        self,
        argv: Sequence[str] | None = None,
        *,
        make_hardware: Callable[[argparse.Namespace], HardwareLike] = ...,
    ) -> int: ...


FanSpeed = cast(FanSpeedType, _module.FanSpeed)
FanDaemon = cast(FanDaemonType, _module.FanDaemon)
SupermicroH13 = cast(SupermicroH13Type, _module.SupermicroH13)
main = cast(MainLike, _module.main)
supermicro_h13 = cast(
    "Callable[[argparse.Namespace], SupermicroH13Like]",
    _module.supermicro_h13,
)
_parser = cast("Callable[[], argparse.ArgumentParser]", _module._parser)
_add_arguments = cast(
    "Callable[[argparse.ArgumentParser], None]",
    _module._add_arguments,
)

_LOG = "fan-daemon"
_MODE_QUERY = ("ipmitool", "raw", "0x30", "0x45", "0x00")
_MODE_SET_FULL = ("ipmitool", "raw", "0x30", "0x45", "0x01", "0x01")
_SET_ZONE0_50 = ("ipmitool", "raw", "0x30", "0x70", "0x66", "0x01", "0x00", "0x32")
_GET_ZONE0 = ("ipmitool", "raw", "0x30", "0x70", "0x66", "0x00", "0x00")


def _make_mock_sensors(
    cpu: tuple[float, ...] | None = (45.0,),
    gpu: tuple[float, ...] | None = (65.0, 70.0),
    hdd: tuple[float, ...] | None = None,
    nvme: tuple[float, ...] | None = None,
) -> list[FakeSensor]:
    """Create fake sensor list for SupermicroH13 tests."""
    return [
        FakeSensor({"cpu": cpu}),
        FakeSensor({"gpu": gpu}),
        FakeSensor({"hdd": hdd}),
        FakeSensor({"nvme": nvme}),
    ]


def _curve(*points: tuple[float, float]) -> tuple[MappingPoint, ...]:
    """Build a mapping from (temp, speed) points with default hysteresis."""
    return tuple((t, s, None, None) for t, s in points)


@final
class FakeSensor:
    """Sensor returning a fixed reading."""

    def __init__(self, result: dict[str, tuple[float, ...] | None]) -> None:
        self.result = result

    def get(self) -> dict[str, tuple[float, ...] | None]:
        return self.result


@final
class FakeClock:
    """Clock whose sleeps advance its time instantly and are recorded."""

    def __init__(self, now: float = 0.0) -> None:
        self.now = now
        self.sleeps: list[float] = []

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float, /) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


@final
class TickingClock:
    """Clock whose every ``time()`` call advances one second."""

    def __init__(self, start: float) -> None:
        self.now = start

    def time(self) -> float:
        self.now += 1.0
        return self.now

    def sleep(self, seconds: float, /) -> None:
        del seconds


@final
class FakeRunCmd:
    """Scripted ``run_cmd``: each command pops its next reply; the last one repeats."""

    def __init__(self) -> None:
        self.replies: dict[tuple[str, ...], list[str | None]] = {}
        self.calls: list[tuple[str, ...]] = []

    def __call__(self, cmd: list[str], timeout: float = 5.0) -> str | None:
        del timeout
        self.calls.append(tuple(cmd))
        queue = self.replies[tuple(cmd)]
        return queue.pop(0) if len(queue) > 1 else queue[0]


class MockHardware:
    """Fake hardware: scripted temps, recorded speeds, switchable failures."""

    temps: Temps | None
    zones: tuple[int, ...]
    zone_speeds: dict[int, int]
    fail_safe_calls: int
    initialize_ok: bool
    set_zone_ok: bool
    get_temps_calls: int
    raise_on_get_temps: set[int]
    on_get_temps: dict[int, Callable[[], None]]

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
        self.fail_safe_calls = 0
        self.initialize_ok = True
        self.set_zone_ok = True
        self.get_temps_calls = 0
        self.raise_on_get_temps = set()
        self.on_get_temps = {}

    @property
    def fail_safe_called(self) -> bool:
        return self.fail_safe_calls > 0

    def initialize(self) -> bool:
        return self.initialize_ok

    def get_temps(self) -> Temps | None:
        self.get_temps_calls += 1
        if self.get_temps_calls in self.raise_on_get_temps:
            raise RuntimeError("sensor read failed")
        if (hook := self.on_get_temps.get(self.get_temps_calls)) is not None:
            hook()
        return self.temps

    def get_zones(self) -> tuple[int, ...]:
        return self.zones

    def set_zone_speed(self, zone: int, percent: int) -> bool:
        if not self.set_zone_ok:
            return False
        self.zone_speeds[zone] = percent
        return True

    def set_fail_safe(self) -> bool:
        self.fail_safe_calls += 1
        return True


# Log wording is left to the ``diagnostic-text`` pragma; this checks the rest of each
# call: a str message and the arguments its fields need.
def _logged(caplog: pytest.LogCaptureFixture) -> list[tuple[int, object]]:
    """Return (level, args) per captured record, after proving each one formats."""
    for record in caplog.records:
        assert isinstance(record.msg, str)
        assert record.getMessage()
    return [(record.levelno, record.args) for record in caplog.records]


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def run_cmd() -> FakeRunCmd:
    return FakeRunCmd()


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

    def test_empty_part(self) -> None:
        _, mapping = FanSpeed.Config._parse_speeds("x=40:15,,80:100")
        assert mapping == ((40.0, 15.0, None, None), (80.0, 100.0, None, None))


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
        mapping = _curve((40.0, 15.0), (80.0, 100.0))
        assert m.lookup(30, mapping, current_time=0.0) == (15.0, 40.0, None)

    def test_above_max(self, m: FanSpeedLike) -> None:
        mapping = _curve((40.0, 15.0), (80.0, 100.0))
        assert m.lookup(90, mapping, current_time=0.0) == (100.0, 80.0, None)

    def test_between_thresholds(self, m: FanSpeedLike) -> None:
        mapping = _curve((40.0, 15.0), (80.0, 100.0))
        # Piecewise constant: 60 >= 40, < 80.
        assert m.lookup(60, mapping, current_time=0.0) == (15.0, 40.0, None)

    def test_threshold_is_inclusive(self, m: FanSpeedLike) -> None:
        mapping = _curve((40.0, 15.0), (80.0, 100.0))
        assert m.lookup(80, mapping, current_time=0.0) == (100.0, 80.0, None)

    def test_hysteresis_rising(self, m: FanSpeedLike) -> None:
        mapping = (
            (40.0, 15.0, 5.0, None),
            (70.0, 50.0, 5.0, None),
            (80.0, 100.0, 5.0, None),
        )
        # Rising from below - active at 40, now at 75 -> should go to 70 threshold.
        result = m.lookup(75, mapping, current_time=0.0, active_threshold=40.0)
        assert result == (50.0, 70.0, None)

    def test_hysteresis_falling_stays(self, m: FanSpeedLike) -> None:
        mapping = (
            (40.0, 15.0, 5.0, None),
            (70.0, 50.0, 5.0, None),
            (80.0, 100.0, 5.0, None),
        )
        # Falling from 80 to 68 - stays at 70 (68 >= 70-5=65), not in drop zone.
        result = m.lookup(68, mapping, current_time=0.0, active_threshold=70.0)
        assert result == (50.0, 70.0, None)

    def test_hysteresis_boundary_stays(self, m: FanSpeedLike) -> None:
        mapping = ((40.0, 15.0, 5.0, None), (70.0, 50.0, 5.0, None))
        # Exactly threshold - hysteresis is not below it.
        result = m.lookup(65, mapping, current_time=0.0, active_threshold=70.0)
        assert result == (50.0, 70.0, None)

    def test_hysteresis_falling_drops(self, m: FanSpeedLike) -> None:
        mapping = (
            (40.0, 15.0, 5.0, None),
            (70.0, 50.0, 5.0, None),
            (80.0, 100.0, 5.0, None),
        )
        # Falling from 70 to 64 - drops to 40 (64 < 70-5=65), immediately.
        result = m.lookup(64, mapping, current_time=0.0, active_threshold=70.0)
        assert result == (15.0, 40.0, None)

    def test_unknown_active_threshold_uses_normal(self, m: FanSpeedLike) -> None:
        mapping = _curve((40.0, 15.0), (70.0, 50.0), (80.0, 100.0))
        result = m.lookup(45, mapping, current_time=0.0, active_threshold=55.0)
        assert result == (15.0, 40.0, None)

    def test_same_threshold_resets_timer(self) -> None:
        # A negative global hysteresis puts the active threshold itself in the
        # drop zone; holding the same threshold must not start a timer.
        m = FanSpeed.Config(hysteresis_celsius=-5.0, hysteresis_seconds=30.0).setup()
        mapping = _curve((40.0, 15.0), (70.0, 50.0))
        result = m.lookup(70, mapping, current_time=100.0, active_threshold=70.0)
        assert result == (50.0, 70.0, None)

    def test_point_hysteresis_seconds_overrides_global(self) -> None:
        m = FanSpeed.Config(hysteresis_celsius=0.0, hysteresis_seconds=0.0).setup()
        mapping = ((40.0, 15.0, 0.0, None), (70.0, 50.0, 0.0, 30.0))
        result = m.lookup(
            60,
            mapping,
            current_time=110.0,
            active_threshold=70.0,
            time_in_drop_zone=100.0,
        )
        assert result == (50.0, 70.0, 100.0)

    def test_time_hysteresis_starts_timer(self) -> None:
        """When temp enters drop zone, timer starts and speed stays high."""
        m = FanSpeed(
            FanSpeed.Config(hysteresis_celsius=0.0, hysteresis_seconds=30.0, speeds={}),
        )
        mapping = ((40.0, 15.0, 5.0, 30.0), (70.0, 50.0, 5.0, 30.0))
        # Temp 64 < 70-5=65, enters drop zone, but timer just started.
        result = m.lookup(64, mapping, current_time=100, active_threshold=70.0)
        assert result == (50.0, 70.0, 100)

    def test_time_hysteresis_waiting(self) -> None:
        """While waiting for time hysteresis, stay at high speed."""
        m = FanSpeed(
            FanSpeed.Config(hysteresis_celsius=0.0, hysteresis_seconds=30.0, speeds={}),
        )
        mapping = ((40.0, 15.0, 5.0, 30.0), (70.0, 50.0, 5.0, 30.0))
        # 15 seconds into 30s wait.
        result = m.lookup(
            64,
            mapping,
            current_time=115,
            active_threshold=70.0,
            time_in_drop_zone=100,
        )
        assert result == (50.0, 70.0, 100)

    def test_time_hysteresis_expires(self) -> None:
        """When time hysteresis expires, drop to lower speed."""
        m = FanSpeed(
            FanSpeed.Config(hysteresis_celsius=0.0, hysteresis_seconds=30.0, speeds={}),
        )
        mapping = ((40.0, 15.0, 5.0, 30.0), (70.0, 50.0, 5.0, 30.0))
        # 30+ seconds elapsed.
        result = m.lookup(
            64,
            mapping,
            current_time=130,
            active_threshold=70.0,
            time_in_drop_zone=100,
        )
        assert result == (15.0, 40.0, None)

    def test_time_hysteresis_reset_on_spike(self) -> None:
        """Temp spike resets the timer."""
        m = FanSpeed(
            FanSpeed.Config(hysteresis_celsius=0.0, hysteresis_seconds=30.0, speeds={}),
        )
        mapping = ((40.0, 15.0, 5.0, 30.0), (70.0, 50.0, 5.0, 30.0))
        # Temp goes back above drop zone threshold (66 >= 65)
        result = m.lookup(
            66,
            mapping,
            current_time=115,
            active_threshold=70.0,
            time_in_drop_zone=100,
        )
        assert result == (50.0, 70.0, None)


class TestFanDaemon:
    @pytest.fixture
    def fan_speed(self) -> FanSpeedLike:
        return FanSpeed.Config(
            speeds={
                ("cpu", -1, -1): _curve((0.0, 15.0), (40.0, 15.0), (80.0, 100.0)),
                ("gpu", -1, -1): _curve((0.0, 15.0), (40.0, 15.0), (80.0, 100.0)),
                ("ram", -1, -1): _curve((0.0, 15.0), (40.0, 15.0), (80.0, 100.0)),
                ("hdd", -1, -1): _curve((0.0, 15.0), (25.0, 15.0), (50.0, 100.0)),
                ("nvme", -1, -1): _curve((0.0, 15.0), (35.0, 15.0), (70.0, 100.0)),
            },
            hysteresis_celsius=5.0,
            hysteresis_seconds=0.0,
        ).setup()

    @pytest.fixture
    def hardware(self) -> MockHardware:
        return MockHardware()

    @pytest.fixture
    def daemon(
        self,
        fan_speed: FanSpeedLike,
        hardware: MockHardware,
        clock: FakeClock,
    ) -> FanDaemonLike:
        return FanDaemon.Config().setup(hardware, fan_speed, clock=clock)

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
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        hardware.temps = None
        daemon.control_loop()
        assert hardware.fail_safe_called
        assert _logged(caplog) == [(logging.ERROR, ())]

    def test_hysteresis(self, hardware: MockHardware, clock: FakeClock) -> None:
        # Zone 0 specific keys, with clear thresholds.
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
        daemon = FanDaemon.Config().setup(hardware, fan_speed, clock=clock)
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
        clock: FakeClock,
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
        daemon = FanDaemon.Config().setup(hardware, fan_speed, clock=clock)

        # Both GPUs hot - both at 100%.
        hardware.temps = {"gpu": (85, 85)}
        daemon.control_loop()
        assert hardware.zone_speeds[0] == 100
        assert daemon.active_thresholds[("gpu", 0, 0)] == 80.0
        assert daemon.active_thresholds[("gpu", 1, 0)] == 80.0

        # gpu0 cools to 20C, gpu1 stays hot at 85C.
        hardware.temps = {"gpu": (20, 85)}
        daemon.control_loop()
        assert hardware.zone_speeds[0] == 100  # gpu1 wins.
        # CRITICAL: gpu0's threshold must be updated even though it lost.
        assert daemon.active_thresholds[("gpu", 0, 0)] == 0.0
        assert daemon.active_thresholds[("gpu", 1, 0)] == 80.0

        # Now gpu1 also cools - drops immediately since gpu0 already dropped.
        hardware.temps = {"gpu": (20, 20)}
        daemon.control_loop()
        assert hardware.zone_speeds[0] == 15
        assert daemon.active_thresholds[("gpu", 0, 0)] == 0.0
        assert daemon.active_thresholds[("gpu", 1, 0)] == 0.0

    def test_drop_timer_persists_across_iterations(
        self,
        hardware: MockHardware,
        clock: FakeClock,
    ) -> None:
        hardware.zones = (0,)
        fan_speed = FanSpeed.Config(
            speeds={("cpu", -1, -1): ((0.0, 15.0, 0.0, 30.0), (70.0, 50.0, 0.0, 30.0))},
        ).setup()
        daemon = FanDaemon.Config().setup(hardware, fan_speed, clock=clock)
        speeds: list[int] = []
        for now, temp in ((100.0, 75), (110.0, 60), (139.0, 60), (140.0, 60)):
            clock.now = now
            hardware.temps = {"cpu": (temp,)}
            daemon.control_loop()
            speeds.append(hardware.zone_speeds[0])
            if now == 110.0:
                assert daemon.time_in_drop_zone == {("cpu", 0, 0): 110.0}
        assert speeds == [50, 50, 50, 15]

    def test_one_timestamp_per_iteration(self, hardware: MockHardware) -> None:
        hardware.zones = (0,)
        fan_speed = FanSpeed.Config(
            speeds={("cpu", -1, -1): ((0.0, 15.0, 0.0, 30.0), (70.0, 50.0, 0.0, 30.0))},
        ).setup()
        daemon = FanDaemon.Config().setup(
            hardware,
            fan_speed,
            clock=TickingClock(start=100.0),
        )
        daemon.active_thresholds[("cpu", 0, 0)] = 70.0
        daemon.active_thresholds[("cpu", 1, 0)] = 70.0
        daemon._compute_zone_speeds({"cpu": (60, 60)})
        assert daemon.time_in_drop_zone == {
            ("cpu", 0, 0): 101.0,
            ("cpu", 1, 0): 101.0,
        }

    def test_device_specific_curve_wins(
        self,
        hardware: MockHardware,
        clock: FakeClock,
    ) -> None:
        hardware.zones = (0,)
        fan_speed = FanSpeed.Config(
            speeds={
                ("cpu", 1, 0): _curve((0.0, 15.0), (50.0, 90.0)),
                ("cpu", -1, 0): _curve((0.0, 15.0), (50.0, 20.0)),
            },
            hysteresis_seconds=0.0,
        ).setup()
        daemon = FanDaemon.Config().setup(hardware, fan_speed, clock=clock)
        temps: Temps = {"cpu": (60, 60)}
        zone_speeds = daemon._compute_zone_speeds(temps)
        assert zone_speeds == {0: (90, "CPU1", 60)}
        assert daemon._format_status(zone_speeds, temps) == "\n".join(
            [
                "z0=90%",
                "      cpu0   60C  z0:20%",
                "      cpu1   60C  z0:90%  <-- z0",
            ],
        )

    def test_control_loop_set_zone_speed_failure(
        self,
        daemon: FanDaemonLike,
        hardware: MockHardware,
    ) -> None:
        hardware.set_zone_ok = False
        daemon.control_loop()
        assert hardware.fail_safe_called

    def test_compute_zone_speeds_no_candidates(
        self,
        hardware: MockHardware,
        clock: FakeClock,
    ) -> None:
        hardware.zones = (0,)
        fan_speed = FanSpeed.Config(speeds={}).setup()
        daemon = FanDaemon.Config().setup(hardware, fan_speed, clock=clock)
        assert hardware.temps is not None
        hardware.temps["cpu"] = None
        hardware.temps["gpu"] = None
        temps = hardware.get_temps()
        assert temps is not None
        speeds = daemon._compute_zone_speeds(temps)
        assert speeds[0] == (100, "none", 0)  # fail-safe when no mappings.

    def test_arbitrary_device_key_decoupled(self, clock: FakeClock) -> None:
        """Prove hardware and mapping flags are decoupled.

        Hardware can return any arbitrary key, and a --speeds flag can
        reference that key without any hardcoded coupling in FanDaemon.
        """
        key, mapping = FanSpeed.Config._parse_speeds("custom_sensor-zone0=50:30,80:100")
        assert key == ("custom_sensor", -1, 0)
        assert mapping is not None
        fan_speed = FanSpeed.Config(speeds={key: mapping}).setup()

        hardware = MockHardware(zones=(0,))
        hardware.temps = {
            "custom_sensor": (75,),  # Arbitrary key from hardware.
            "another_sensor": (40,),  # Another arbitrary key, no mapping.
        }
        daemon = FanDaemon.Config().setup(hardware, fan_speed, clock=clock)
        temps = daemon.hardware.get_temps()
        assert temps is not None
        # custom_sensor at 75°C should trigger the 50:30 threshold -> 30%.
        assert daemon._compute_zone_speeds(temps) == {0: (30, "CUSTOM_SENSOR0", 75)}


class TestSupermicroH13:
    """Tests for SupermicroH13 hardware class with fake sensors and commands."""

    @pytest.fixture
    def hw(self, clock: FakeClock, run_cmd: FakeRunCmd) -> SupermicroH13Like:
        return SupermicroH13(
            SupermicroH13.Config(),
            sensor_list=_make_mock_sensors(),
            clock=clock,
            run_cmd=run_cmd,
        )

    @pytest.fixture
    def slow_hw(self, clock: FakeClock, run_cmd: FakeRunCmd) -> SupermicroH13Like:
        return SupermicroH13(
            SupermicroH13.Config(ipmi_ready_timeout_seconds=10.0),
            sensor_list=_make_mock_sensors(),
            clock=clock,
            run_cmd=run_cmd,
        )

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

    @pytest.mark.parametrize(
        ("cpu", "gpu"),
        [(None, (65.0,)), ((), (65.0,)), ((45.0,), None), ((45.0,), ())],
    )
    def test_get_temps_requires_cpu_and_gpu(
        self,
        hw: SupermicroH13Like,
        caplog: pytest.LogCaptureFixture,
        cpu: tuple[float, ...] | None,
        gpu: tuple[float, ...] | None,
    ) -> None:
        hw._sensors = _make_mock_sensors(cpu=cpu, gpu=gpu)
        assert hw.get_temps() is None
        assert _logged(caplog) == [(logging.ERROR, ())]

    def test_set_zone_speed_success(
        self,
        hw: SupermicroH13Like,
        clock: FakeClock,
        run_cmd: FakeRunCmd,
    ) -> None:
        run_cmd.replies = {_SET_ZONE0_50: [""]}
        assert hw.set_zone_speed(0, 50) is True
        assert run_cmd.calls == [_SET_ZONE0_50]
        assert clock.sleeps == [2.0]

    def test_set_zone_speed_skips_if_unchanged(
        self,
        hw: SupermicroH13Like,
        run_cmd: FakeRunCmd,
    ) -> None:
        """Setting same speed twice skips the IPMI call."""
        run_cmd.replies = {_SET_ZONE0_50: [""]}
        assert hw.set_zone_speed(0, 50) is True
        assert hw.set_zone_speed(0, 50) is True
        assert run_cmd.calls == [_SET_ZONE0_50]

    def test_set_zone_speed_failure(
        self,
        hw: SupermicroH13Like,
        clock: FakeClock,
        run_cmd: FakeRunCmd,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        run_cmd.replies = {_SET_ZONE0_50: [None]}
        assert hw.set_zone_speed(0, 50) is False
        # A failed write is not cached, so the next call retries it.
        assert hw.set_zone_speed(0, 50) is False
        assert run_cmd.calls == [_SET_ZONE0_50, _SET_ZONE0_50]
        assert clock.sleeps == []
        assert _logged(caplog) == [
            (logging.ERROR, (0, 50)),
            (logging.ERROR, (0, 50)),
        ]

    @pytest.mark.parametrize(
        ("readback", "warning_args"),
        [(" 32\n", []), ("1e\n", [(0, 50, 30)]), (None, []), ("zz\n", [])],
    )
    def test_set_zone_speed_debug_readback(
        self,
        hw: SupermicroH13Like,
        run_cmd: FakeRunCmd,
        caplog: pytest.LogCaptureFixture,
        readback: str | None,
        warning_args: list[tuple[int, int, int]],
    ) -> None:
        caplog.set_level(logging.DEBUG, logger=_LOG)
        run_cmd.replies = {_SET_ZONE0_50: [""], _GET_ZONE0: [readback]}
        assert hw.set_zone_speed(0, 50) is True
        assert run_cmd.calls == [_SET_ZONE0_50, _GET_ZONE0]
        assert _logged(caplog)[0] == (logging.DEBUG, (0, 50, 50))
        assert [
            r.args for r in caplog.records if r.levelno == logging.WARNING
        ] == warning_args

    def test_set_zone_speed_no_readback_above_debug(
        self,
        hw: SupermicroH13Like,
        run_cmd: FakeRunCmd,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        caplog.set_level(logging.INFO, logger=_LOG)
        run_cmd.replies = {_SET_ZONE0_50: [""]}
        assert hw.set_zone_speed(0, 50) is True
        assert run_cmd.calls == [_SET_ZONE0_50]

    @pytest.mark.parametrize(
        ("reply", "speed"),
        [("64\n", 100), ("0f", 15), (None, None), ("", None), ("na", None)],
    )
    def test_get_zone_speed(
        self,
        hw: SupermicroH13Like,
        run_cmd: FakeRunCmd,
        reply: str | None,
        speed: int | None,
    ) -> None:
        run_cmd.replies = {_GET_ZONE0: [reply]}
        assert hw._get_zone_speed(0) == speed
        assert run_cmd.calls == [_GET_ZONE0]

    def test_set_fail_safe(
        self,
        hw: SupermicroH13Like,
        clock: FakeClock,
        run_cmd: FakeRunCmd,
    ) -> None:
        run_cmd.replies = {_SET_ZONE0_50: [""], _MODE_QUERY: ["01"]}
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
        run_cmd: FakeRunCmd,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        run_cmd.replies = {_MODE_QUERY: [None, "01"], _MODE_SET_FULL: [None]}
        assert hw.set_fail_safe() is True
        assert run_cmd.calls == [_MODE_QUERY, _MODE_SET_FULL, _MODE_QUERY]
        assert clock.sleeps == [5.0]
        assert _logged(caplog) == [
            (logging.ERROR, ()),
            (logging.WARNING, (5.0,)),
        ]

    def test_set_fail_safe_times_out(
        self,
        slow_hw: SupermicroH13Like,
        clock: FakeClock,
        run_cmd: FakeRunCmd,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        run_cmd.replies = {_MODE_QUERY: [None], _MODE_SET_FULL: [None]}
        assert slow_hw.set_fail_safe() is False
        # Attempts at t=0, 5 and 10; the deadline is inclusive.
        assert clock.sleeps == [5.0, 5.0]
        assert len(run_cmd.calls) == 6
        assert _logged(caplog)[-1] == (logging.ERROR, (10.0,))

    def test_initialize(
        self,
        hw: SupermicroH13Like,
        clock: FakeClock,
        run_cmd: FakeRunCmd,
    ) -> None:
        run_cmd.replies = {_MODE_QUERY: ["01"]}
        assert hw.initialize() is True
        assert run_cmd.calls == [_MODE_QUERY]
        assert clock.sleeps == []

    def test_initialize_retries_until_ready(
        self,
        hw: SupermicroH13Like,
        clock: FakeClock,
        run_cmd: FakeRunCmd,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        run_cmd.replies = {_MODE_QUERY: [None, "01"], _MODE_SET_FULL: [None]}
        assert hw.initialize() is True
        assert run_cmd.calls == [_MODE_QUERY, _MODE_SET_FULL, _MODE_QUERY]
        assert clock.sleeps == [5.0]
        assert _logged(caplog)[-1] == (logging.WARNING, (5.0,))

    def test_initialize_times_out(
        self,
        slow_hw: SupermicroH13Like,
        clock: FakeClock,
        run_cmd: FakeRunCmd,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        run_cmd.replies = {_MODE_QUERY: [None], _MODE_SET_FULL: [None]}
        assert slow_hw.initialize() is False
        # Attempts at t=0, 5 and 10; the deadline is inclusive.
        assert clock.sleeps == [5.0, 5.0]
        assert len(run_cmd.calls) == 6
        assert _logged(caplog)[-1] == (logging.ERROR, (10.0,))

    def test_get_zones(self, hw: SupermicroH13Like) -> None:
        assert hw.get_zones() == (0, 1)

    def test_set_full_mode_already_full(
        self,
        hw: SupermicroH13Like,
        clock: FakeClock,
        run_cmd: FakeRunCmd,
    ) -> None:
        run_cmd.replies = {_MODE_QUERY: [" 01\n"]}
        assert hw._set_full_mode() is True
        assert run_cmd.calls == [_MODE_QUERY]
        assert clock.sleeps == []

    def test_set_full_mode_needs_set(
        self,
        hw: SupermicroH13Like,
        clock: FakeClock,
        run_cmd: FakeRunCmd,
    ) -> None:
        run_cmd.replies = {_MODE_QUERY: ["00"], _MODE_SET_FULL: [""]}
        assert hw._set_full_mode() is True
        assert run_cmd.calls == [_MODE_QUERY, _MODE_SET_FULL]
        assert clock.sleeps == [2.0]

    def test_set_full_mode_failure(
        self,
        hw: SupermicroH13Like,
        clock: FakeClock,
        run_cmd: FakeRunCmd,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        run_cmd.replies = {_MODE_QUERY: [None], _MODE_SET_FULL: [None]}
        assert hw._set_full_mode() is False
        assert run_cmd.calls == [_MODE_QUERY, _MODE_SET_FULL]
        assert clock.sleeps == []
        assert _logged(caplog) == [(logging.ERROR, ())]

    # The two setup tests build the real sensors, which only read /sys and /dev.
    def test_setup_with_ipmi_temps_adds_ipmitool(self) -> None:
        config = SupermicroH13.Config(ipmi_temps=True)
        hw = config.setup()
        assert hw.config is config
        assert [type(s) for s in hw._sensors] == [
            sensors.K10Temp,
            sensors.Nvidiasmi,
            sensors.Smartctl,
            sensors.Nvmecli,
            sensors.Ipmitool,
        ]

    def test_setup_without_ipmi_temps(self) -> None:
        hw = SupermicroH13.Config(ipmi_temps=False).setup()
        assert [type(s) for s in hw._sensors] == [
            sensors.K10Temp,
            sensors.Nvidiasmi,
            sensors.Smartctl,
            sensors.Nvmecli,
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
        assert FanSpeed.Config.from_args(argparser, args) == FanSpeed.Config()

    def test_supermicro_h13_config_from_args(self) -> None:
        argparser = argparse.ArgumentParser()
        SupermicroH13.Config.add_args(argparser)
        args = argparser.parse_args([])
        assert SupermicroH13.Config.from_args(args) == SupermicroH13.Config()

    def test_supermicro_h13_config_from_args_ipmi_temps(self) -> None:
        argparser = argparse.ArgumentParser()
        SupermicroH13.Config.add_args(argparser)
        args = argparser.parse_args(["--ipmi-temps"])
        config = SupermicroH13.Config.from_args(args)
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
        assert FanDaemon.Config.from_args(argparser, args) == FanDaemon.Config(
            interval_seconds=5.0,
            heartbeat_seconds=30.0,
        )

    def test_fan_speed_config_from_args_invalid_speeds(self) -> None:
        argparser = argparse.ArgumentParser()
        FanSpeed.Config.add_args(argparser)
        args = argparser.parse_args(["--speeds", "invalid"])
        with pytest.raises(SystemExit):  # argparser.error() calls sys.exit.
            FanSpeed.Config.from_args(argparser, args)

    @pytest.mark.parametrize("interval", ["0", "-5"])
    def test_fan_daemon_config_from_args_bad_interval(self, interval: str) -> None:
        argparser = argparse.ArgumentParser()
        FanDaemon.Config.add_args(argparser)
        args = argparser.parse_args(["--interval_seconds", interval])
        with pytest.raises(SystemExit):  # argparser.error() calls sys.exit.
            FanDaemon.Config.from_args(argparser, args)


class TestFormatStatus:
    """Tests for FanDaemon._format_status."""

    def test_format_status(self, clock: FakeClock) -> None:
        daemon = FanDaemon.Config().setup(
            MockHardware(),
            FanSpeed.Config().setup(),
            clock=clock,
        )
        # (speed, trigger, temp)
        zone_speeds = {0: (50, "GPU0", 70), 1: (30, "CPU0", 45)}
        temps: Temps = {"cpu": (45,), "gpu": (70,), "ram": None}
        assert daemon._format_status(zone_speeds, temps) == "\n".join(
            [
                "z0=50% z1=30%",
                "      cpu0   45C  z0:25%  <-- z1",
                "      gpu0   70C  z0:40%  z1:100%  <-- z0",
            ],
        )

    def test_informational_sensors_follow_curves(self, clock: FakeClock) -> None:
        """Sensors without speed curves (gpu_ipmi, vrm_cpu) appear last."""
        fan_speed = FanSpeed.Config(
            speeds={("gpu", -1, -1): _curve((0.0, 15.0), (80.0, 100.0))},
        ).setup()
        daemon = FanDaemon.Config().setup(MockHardware(), fan_speed, clock=clock)
        temps: Temps = {"vrm_cpu": (45,), "gpu": (70,), "gpu_ipmi": (72,)}
        assert daemon._format_status({0: (50, "GPU0", 70)}, temps) == "\n".join(
            [
                "z0=50%",
                "      gpu0        70C  z*:15%  <-- z0",
                "      vrm_cpu0    45C",
                "      gpu_ipmi0   72C",
            ],
        )

    def test_zone_specific_and_device_specific_curves_count(
        self,
        clock: FakeClock,
    ) -> None:
        fan_speed = FanSpeed.Config(
            speeds={("cpu", 1, 0): _curve((0.0, 15.0), (80.0, 100.0))},
        ).setup()
        daemon = FanDaemon.Config().setup(
            MockHardware(zones=(0,)),
            fan_speed,
            clock=clock,
        )
        temps: Temps = {"vrm": (40,), "cpu": (50, 60)}
        assert daemon._format_status({0: (15, "CPU1", 60)}, temps) == "\n".join(
            [
                "z0=15%",
                "      cpu1   60C  z0:15%  <-- z0",
                "      vrm0   40C",
                "      cpu0   50C",
            ],
        )

    def test_single_zone_wildcard(self, clock: FakeClock) -> None:
        fan_speed = FanSpeed.Config(
            speeds={("gpu", -1, -1): _curve((0.0, 15.0), (80.0, 100.0))},
        ).setup()
        daemon = FanDaemon.Config().setup(
            MockHardware(zones=(0,)),
            fan_speed,
            clock=clock,
        )
        status = daemon._format_status({0: (15, "GPU0", 70)}, {"gpu": (70,)})
        assert status == "z0=15%\n      gpu0   70C  z*:15%  <-- z0"

    def test_wildcard_split_by_hysteresis(self, clock: FakeClock) -> None:
        """One wildcard curve shows per-zone speeds when hysteresis holds one zone."""
        fan_speed = FanSpeed.Config(
            speeds={("gpu", -1, -1): _curve((0.0, 15.0), (80.0, 100.0))},
            hysteresis_celsius=5.0,
        ).setup()
        daemon = FanDaemon.Config().setup(MockHardware(), fan_speed, clock=clock)
        daemon.active_thresholds[("gpu", 0, 0)] = 80.0
        status = daemon._format_status(
            {0: (100, "GPU0", 78), 1: (15, "GPU0", 78)},
            {"gpu": (78,)},
        )
        assert status == "z0=100% z1=15%\n      gpu0   78C  z0:100%  z1:15%  <-- z0,z1"

    def test_expired_drop_timer_shows_dropped_speed(self, clock: FakeClock) -> None:
        fan_speed = FanSpeed.Config(
            speeds={("cpu", -1, -1): ((0.0, 15.0, 0.0, 30.0), (70.0, 50.0, 0.0, 30.0))},
        ).setup()
        daemon = FanDaemon.Config().setup(
            MockHardware(zones=(0,)),
            fan_speed,
            clock=clock,
        )
        daemon.active_thresholds[("cpu", 0, 0)] = 70.0
        daemon.time_in_drop_zone[("cpu", 0, 0)] = 100.0
        clock.now = 200.0
        status = daemon._format_status({0: (50, "CPU0", 60)}, {"cpu": (60,)})
        assert status == "z0=50%\n      cpu0   60C  z*:15%  <-- z0"

    def test_no_devices(self, clock: FakeClock) -> None:
        daemon = FanDaemon.Config().setup(
            MockHardware(zones=(0,)),
            FanSpeed.Config().setup(),
            clock=clock,
        )
        assert daemon._format_status({0: (100, "none", 0)}, {"cpu": None}) == "z0=100%"


class TestHeartbeat:
    """Tests for FanDaemon.control_loop logging and heartbeat."""

    def test_heartbeat_logging(
        self,
        caplog: pytest.LogCaptureFixture,
        clock: FakeClock,
    ) -> None:
        caplog.set_level(logging.INFO, logger=_LOG)
        daemon = FanDaemon.Config(heartbeat_seconds=30.0).setup(
            MockHardware(),
            FanSpeed.Config().setup(),
            clock=clock,
        )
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

    def test_first_heartbeat_counts_from_zero(
        self,
        caplog: pytest.LogCaptureFixture,
        clock: FakeClock,
    ) -> None:
        caplog.set_level(logging.INFO, logger=_LOG)
        hardware = MockHardware(zones=())
        hardware.temps = {"cpu": (50,)}
        daemon = FanDaemon.Config(heartbeat_seconds=30.0).setup(
            hardware,
            FanSpeed.Config(
                speeds={("cpu", -1, -1): _curve((0.0, 15.0), (80.0, 100.0))},
            ).setup(),
            clock=clock,
        )
        clock.now = 30.0
        daemon.control_loop()
        assert caplog.messages == [" (heartbeat)\n      cpu0   50C"]
        assert daemon.last_heartbeat == 30.0

    def test_sub_second_heartbeat(
        self,
        caplog: pytest.LogCaptureFixture,
        clock: FakeClock,
    ) -> None:
        caplog.set_level(logging.INFO, logger=_LOG)
        daemon = FanDaemon.Config(heartbeat_seconds=0.5).setup(
            MockHardware(),
            FanSpeed.Config().setup(),
            clock=clock,
        )
        clock.now = 1000.0
        daemon.control_loop()
        clock.now = 1000.5
        daemon.control_loop()
        assert len(caplog.records) == 2

    def test_heartbeat_disabled(
        self,
        caplog: pytest.LogCaptureFixture,
        clock: FakeClock,
    ) -> None:
        caplog.set_level(logging.INFO, logger=_LOG)
        daemon = FanDaemon.Config(heartbeat_seconds=0.0).setup(
            MockHardware(),
            FanSpeed.Config().setup(),
            clock=clock,
        )
        clock.now = 1000.0
        daemon.control_loop()
        clock.now = 5000.0
        daemon.control_loop()
        assert len(caplog.records) == 1
        assert daemon.last_heartbeat == 1000.0

    def test_speed_change_logs_again(
        self,
        caplog: pytest.LogCaptureFixture,
        clock: FakeClock,
    ) -> None:
        caplog.set_level(logging.INFO, logger=_LOG)
        hardware = MockHardware(zones=(0,))
        fan_speed = FanSpeed.Config(
            speeds={("cpu", -1, -1): _curve((0.0, 15.0), (80.0, 100.0))},
            hysteresis_seconds=0.0,
        ).setup()
        daemon = FanDaemon.Config(heartbeat_seconds=0.0).setup(
            hardware,
            fan_speed,
            clock=clock,
        )
        for temp in (50, 90):
            hardware.temps = {"cpu": (temp,)}
            daemon.control_loop()
        assert [m.partition("\n")[0] for m in caplog.messages] == ["z0=15%", "z0=100%"]

    def test_unchanged_status_logs_at_debug(
        self,
        caplog: pytest.LogCaptureFixture,
        clock: FakeClock,
    ) -> None:
        caplog.set_level(logging.DEBUG, logger=_LOG)
        daemon = FanDaemon.Config(heartbeat_seconds=0.0).setup(
            MockHardware(),
            FanSpeed.Config().setup(),
            clock=clock,
        )
        daemon.control_loop()
        daemon.control_loop()
        status = caplog.messages[0]
        assert caplog.record_tuples == [
            (_LOG, logging.INFO, status),
            (_LOG, logging.DEBUG, status),
        ]


class TestFanDaemonRun:
    """Tests for FanDaemon.run() and shutdown()."""

    @pytest.fixture
    def hardware(self) -> MockHardware:
        return MockHardware()

    @pytest.fixture
    def daemon(self, hardware: MockHardware, clock: FakeClock) -> FanDaemonLike:
        return FanDaemon.Config(interval_seconds=0.05).setup(
            hardware,
            FanSpeed.Config().setup(),
            clock=clock,
        )

    def test_run_loops_until_stopped(
        self,
        daemon: FanDaemonLike,
        hardware: MockHardware,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        caplog.set_level(logging.INFO, logger=_LOG)
        # Calls 1 and 2 are loop iterations, with one interval between them.
        # A real wait never returns early, so the elapsed time bounds it from
        # below.
        hardware.on_get_temps[2] = daemon.stop_requested.set
        start = time.monotonic()
        daemon.run()
        assert time.monotonic() - start >= daemon.config.interval_seconds
        assert hardware.get_temps_calls == 2
        assert hardware.zone_speeds == {0: 50, 1: 100}
        assert hardware.fail_safe_calls == 1  # On exit.
        assert _logged(caplog)[0] == (logging.INFO, ([0, 1],))

    def test_run_control_loop_exception_sets_fail_safe(
        self,
        daemon: FanDaemonLike,
        hardware: MockHardware,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        hardware.raise_on_get_temps = {1}
        hardware.on_get_temps[2] = daemon.stop_requested.set
        daemon.run()
        # Once for the error, once on exit.
        assert hardware.fail_safe_calls == 2
        assert _logged(caplog) == [(logging.ERROR, ())]
        assert caplog.records[0].exc_info is not None

    def test_run_sets_fail_safe_when_already_stopped(
        self,
        daemon: FanDaemonLike,
        hardware: MockHardware,
    ) -> None:
        daemon.stop_requested.set()
        daemon.run()
        assert hardware.zone_speeds == {}
        assert hardware.fail_safe_calls == 1

    def test_run_exits_if_initialize_fails(
        self,
        daemon: FanDaemonLike,
        hardware: MockHardware,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        hardware.initialize_ok = False
        with pytest.raises(SystemExit) as exc_info:
            daemon.run()
        assert exc_info.value.code == 1
        assert _logged(caplog) == [(logging.ERROR, ())]

    def test_run_recovers_when_temps_unreadable_at_startup(
        self,
        daemon: FanDaemonLike,
        hardware: MockHardware,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        temps = hardware.temps
        hardware.temps = None

        def recover() -> None:
            hardware.temps = temps

        hardware.on_get_temps[3] = recover
        hardware.on_get_temps[4] = daemon.stop_requested.set
        daemon.run()
        assert hardware.get_temps_calls == 4
        assert hardware.zone_speeds == {0: 50, 1: 100}
        # Once per unreadable iteration, once on exit.
        assert hardware.fail_safe_calls == 3
        assert _logged(caplog) == [(logging.ERROR, ()), (logging.ERROR, ())]

    def test_run_exits_if_mapping_references_missing_sensor(
        self,
        hardware: MockHardware,
        clock: FakeClock,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        temps: Temps = {"cpu": (45,), "gpu": (60,)}
        hardware.temps = None

        def recover() -> None:
            hardware.temps = temps

        # The check waits for the first readable temps.
        hardware.on_get_temps[2] = recover
        fan_speed = FanSpeed.Config(
            speeds={
                ("nonexistent", -1, -1): _curve((0.0, 15.0), (80.0, 100.0)),
                ("cpu", -1, -1): _curve((0.0, 15.0), (80.0, 100.0)),
                ("disabled", -1, -1): None,
                ("absent", 0, 1): _curve((0.0, 15.0), (80.0, 100.0)),
            },
        ).setup()
        daemon = FanDaemon.Config(interval_seconds=0.05).setup(
            hardware,
            fan_speed,
            clock=clock,
        )
        with pytest.raises(SystemExit) as exc_info:
            daemon.run()
        assert exc_info.value.code == 1
        assert hardware.get_temps_calls == 2
        assert hardware.zone_speeds == {}
        assert _logged(caplog) == [
            (logging.ERROR, ()),
            (logging.ERROR, ("absent, nonexistent",)),
            (logging.ERROR, ("cpu, gpu",)),
        ]

    @pytest.mark.parametrize(("signum", "logged"), [(15, 15), (None, 0)])
    def test_shutdown_requests_stop(
        self,
        daemon: FanDaemonLike,
        hardware: MockHardware,
        caplog: pytest.LogCaptureFixture,
        signum: int | None,
        logged: int,
    ) -> None:
        caplog.set_level(logging.INFO, logger=_LOG)
        daemon.shutdown(signum=signum)
        assert daemon.stop_requested.is_set()
        assert hardware.fail_safe_calls == 0  # ``run`` does it as its loop ends.
        assert _logged(caplog) == [(logging.INFO, (logged,))]


def _sigterm_reached_test(signum: int, frame: object) -> None:
    """Fail the test: ``main`` should have replaced this SIGTERM handler."""
    del frame
    raise AssertionError(signum)


@pytest.fixture
def process_state() -> Iterator[None]:
    """Restore the signal handlers and root logging that ``main`` installs.

    Until ``main`` installs its own, SIGTERM raises in the test instead of
    killing the pytest process.
    """
    handlers = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT)}
    root = logging.getLogger()
    root_handlers, root_level = root.handlers[:], root.level
    _ = signal.signal(signal.SIGTERM, _sigterm_reached_test)
    yield
    for signum, handler in handlers.items():
        signal.signal(signum, handler)
    root.handlers[:] = root_handlers
    root.setLevel(root_level)


class TestMain:
    """Tests for the command-line entry point, end to end with fake hardware."""

    @pytest.mark.usefixtures("process_state")
    def test_main_runs_until_sigterm(self) -> None:
        hardware = MockHardware()
        built: list[argparse.Namespace] = []

        def make_hardware(flags: argparse.Namespace) -> MockHardware:
            built.append(flags)
            return hardware

        # The first loop iteration sends SIGTERM.
        hardware.on_get_temps[1] = lambda: os.kill(os.getpid(), signal.SIGTERM)
        assert (
            main(
                [
                    "--ipmi-temps",
                    "--speeds",
                    "hdd=",
                    "--interval_seconds",
                    "0.001",
                    "--log-level",
                    "DEBUG",
                ],
                make_hardware=make_hardware,
            )
            == 0
        )
        assert hardware.get_temps_calls == 1
        assert hardware.fail_safe_calls == 1
        (flags,) = built
        assert cast(bool, flags.ipmi_temps) is True

        handler = signal.getsignal(signal.SIGTERM)
        assert isinstance(handler, MethodType)
        assert handler.__func__ is FanDaemon.shutdown
        assert signal.getsignal(signal.SIGINT) == handler

        root = logging.getLogger()
        assert root.level == logging.DEBUG
        record = logging.LogRecord(_LOG, logging.INFO, __file__, 1, "hi", None, None)
        assert [h.format(record) for h in root.handlers] == ["INFO: hi"]

    @pytest.mark.usefixtures("process_state")
    def test_main_defaults(self) -> None:
        hardware = MockHardware()
        hardware.initialize_ok = False
        with pytest.raises(SystemExit) as exc_info:
            main([], make_hardware=lambda _: hardware)
        assert exc_info.value.code == 1
        assert logging.getLogger().level == logging.INFO

    @pytest.mark.parametrize(
        ("argv", "error"),
        [
            (["--speeds", "bad"], "Invalid mapping spec (missing '='): bad"),
            (["--interval_seconds", "0"], "--interval_seconds must be > 0"),
            (["--log-level", "info"], "argument --log-level: invalid choice: 'info'"),
        ],
    )
    @pytest.mark.usefixtures("process_state")
    def test_main_rejects_bad_flags(
        self,
        capsys: pytest.CaptureFixture[str],
        argv: list[str],
        error: str,
    ) -> None:
        with pytest.raises(SystemExit) as exc_info:
            main(argv, make_hardware=lambda _: MockHardware())
        assert exc_info.value.code == 2
        assert f"error: {error}" in capsys.readouterr().err

    @pytest.mark.parametrize("level", ["DEBUG", "INFO", "WARNING", "ERROR"])
    def test_log_level_choices(self, level: str) -> None:
        parser = argparse.ArgumentParser()
        _add_arguments(parser)
        flags = parser.parse_args(["--log-level", level])
        assert cast(str, flags.log_level) == level

    def test_supermicro_h13_builds_from_flags(self) -> None:
        parser = argparse.ArgumentParser()
        _add_arguments(parser)
        hw = supermicro_h13(parser.parse_args(["--ipmi-temps"]))
        assert hw.config == SupermicroH13.Config(ipmi_temps=True)

    def test_help_examples_parse(self) -> None:
        parser = _parser()
        assert parser.description is not None
        assert parser.description
        assert parser.epilog is not None
        examples = cast(list[str], re.findall(r"--speeds (\S+)", parser.epilog))
        assert len(examples) == 7
        for spec in examples:
            FanSpeed.Config._parse_speeds(spec)


if __name__ == "__main__":
    from codedoctor.lib.testing.runner import test_main

    test_main(__file__)
