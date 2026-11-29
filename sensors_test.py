"""Unit tests for sensors.py."""

from __future__ import annotations

from subprocess import CompletedProcess, TimeoutExpired
from typing import TYPE_CHECKING

import logging

import pytest

import sensors


if TYPE_CHECKING:
    from pathlib import Path


_SMART_LINE = "194 Temperature_Celsius  0x0022  100  100  000  Old_age  Always  -"
_NVME_LINE = "temperature                             :"
_IPMI_UNITS = "| degrees C  | ok"


class FakeRun:
    """Stand-in for ``subprocess.run``: records kwargs, replays one outcome."""

    def __init__(self, outcome: CompletedProcess[str] | Exception) -> None:
        self.outcome = outcome
        self.calls: list[tuple[list[str], dict[str, object]]] = []

    def __call__(
        self,
        args: list[str],
        *,
        capture_output: bool,
        text: bool,
        timeout: float,
        check: bool,
    ) -> CompletedProcess[str]:
        self.calls.append(
            (
                args,
                {
                    "capture_output": capture_output,
                    "text": text,
                    "timeout": timeout,
                    "check": check,
                },
            ),
        )
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


class FakeRunCmd:
    """Stand-in for ``sensors.run_cmd``: replays replies in order, records argv."""

    def __init__(self, *replies: str | None) -> None:
        self.replies = list(replies)
        self.calls: list[list[str]] = []

    def __call__(self, cmd: list[str]) -> str | None:
        self.calls.append(cmd)
        return self.replies.pop(0)


def _logged(caplog: pytest.LogCaptureFixture) -> list[tuple[int, object]]:
    """Return (level, args) per captured record, after proving each one formats."""
    for record in caplog.records:
        assert record.name == "sensors"
        assert isinstance(record.msg, str)
        assert record.getMessage()
    return [(record.levelno, record.args) for record in caplog.records]


def _hwmon(root: Path, name: str, temps: dict[str, str]) -> Path:
    """Create a k10temp-named hwmon dir holding ``temps`` files."""
    hwmon = root / name
    hwmon.mkdir()
    (hwmon / "name").write_text("k10temp\n")
    for filename, text in temps.items():
        (hwmon / filename).write_text(text)
    return hwmon


def _block(root: Path, name: str, rotational: str | None) -> Path:
    """Create a block dir; ``rotational=None`` omits the queue file."""
    block = root / name
    (block / "queue").mkdir(parents=True)
    if rotational is not None:
        (block / "queue" / "rotational").write_text(rotational)
    return block


def _nvme_devs(root: Path, *names: str) -> Path:
    """Create ``names`` as files under ``root``; return ``root``."""
    for name in names:
        (root / name).write_text("")
    return root


class TestRunCmd:
    """Tests for run_cmd helper function."""

    def test_success_returns_stdout(self) -> None:
        run = FakeRun(CompletedProcess(args=["tool"], returncode=0, stdout="hello\n"))
        assert sensors.run_cmd(["tool", "arg"], run=run) == "hello\n"
        assert run.calls == [
            (
                ["tool", "arg"],
                {"capture_output": True, "text": True, "timeout": 5.0, "check": False},
            ),
        ]

    def test_explicit_timeout_is_forwarded(self) -> None:
        run = FakeRun(CompletedProcess(args=["tool"], returncode=0, stdout=""))
        _ = sensors.run_cmd(["tool"], timeout=0.5, run=run)
        assert run.calls == [
            (
                ["tool"],
                {"capture_output": True, "text": True, "timeout": 0.5, "check": False},
            ),
        ]

    def test_nonzero_exit_returns_none(self) -> None:
        run = FakeRun(CompletedProcess(args=["tool"], returncode=1, stdout="partial"))
        assert sensors.run_cmd(["tool"], run=run) is None

    def test_timeout_returns_none(self) -> None:
        run = FakeRun(TimeoutExpired("tool", 5.0))
        assert sensors.run_cmd(["tool"], run=run) is None

    def test_os_error_returns_none(self) -> None:
        run = FakeRun(FileNotFoundError("tool"))
        assert sensors.run_cmd(["tool"], run=run) is None

    def test_default_runs_real_process(self, tmp_path: Path) -> None:
        assert sensors.run_cmd([str(tmp_path / "missing-tool")]) is None


class TestK10Temp:
    """Tests for K10Temp CPU sensor."""

    def test_init_skips_non_k10temp(self, tmp_path: Path) -> None:
        other = tmp_path / "hwmon0"
        other.mkdir()
        (other / "name").write_text("nvme\n")
        (other / "temp1_input").write_text("99000\n")
        (tmp_path / "hwmon1").mkdir()
        _ = _hwmon(tmp_path, "hwmon2", {"temp1_input": "45000\n"})
        assert sensors.K10Temp(tmp_path).get() == {"cpu": (45.0,)}

    def test_init_without_k10temp_warns(
        self,
        tmp_path: Path,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        other = tmp_path / "hwmon0"
        other.mkdir()
        (other / "name").write_text("nvme\n")
        with caplog.at_level(logging.INFO):
            sensor = sensors.K10Temp(tmp_path)
        assert _logged(caplog) == [(logging.WARNING, ())]
        assert sensor.get() == {"cpu": None}

    def test_init_with_k10temp_is_silent(
        self,
        tmp_path: Path,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        _ = _hwmon(tmp_path, "hwmon0", {})
        with caplog.at_level(logging.INFO):
            _ = sensors.K10Temp(tmp_path)
        assert caplog.records == []

    def test_get_reads_sorted_millidegrees(self, tmp_path: Path) -> None:
        _ = _hwmon(
            tmp_path,
            "hwmon0",
            {"temp2_input": "50000\n", "temp1_input": "65500\n", "temp1_max": "1"},
        )
        assert sensors.K10Temp(tmp_path).get() == {"cpu": (65.5, 50.0)}

    def test_get_without_temp_files(self, tmp_path: Path) -> None:
        _ = _hwmon(tmp_path, "hwmon0", {})
        assert sensors.K10Temp(tmp_path).get() == {"cpu": None}

    def test_get_skips_bad_readings(self, tmp_path: Path) -> None:
        hwmon = _hwmon(
            tmp_path,
            "hwmon0",
            {
                "temp1_input": "45000\n",
                "temp2_input": "150000\n",
                "temp3_input": "not a number\n",
            },
        )
        (hwmon / "temp4_input").mkdir()
        assert sensors.K10Temp(tmp_path).get() == {"cpu": (45.0,)}

    def test_get_all_malformed_returns_none(self, tmp_path: Path) -> None:
        _ = _hwmon(tmp_path, "hwmon0", {"temp1_input": "not a number\n"})
        assert sensors.K10Temp(tmp_path).get() == {"cpu": None}


class TestNvidiasmi:
    """Tests for Nvidiasmi GPU sensor."""

    @pytest.mark.parametrize(
        ("out", "expected"),
        [
            ("65\n", (65.0,)),
            ("65\n70\n75\n80\n", (65.0, 70.0, 75.0, 80.0)),
            ("\n 65 \n70\n\n", (65.0, 70.0)),
            ("0\n120\n", (0.0, 120.0)),
            (None, None),
            ("", None),
            ("   \n  \n", None),
            ("not a number\n", None),
            ("65\ninvalid\n", None),
            ("65\n\n70\n", None),
            ("120.1\n", None),
            ("-0.1\n", None),
            ("150\n65\n", None),
        ],
    )
    def test_get(self, out: str | None, expected: tuple[float, ...] | None) -> None:
        run_cmd = FakeRunCmd(out)
        assert sensors.Nvidiasmi(run_cmd).get() == {"gpu": expected}
        assert run_cmd.calls == [
            [
                "nvidia-smi",
                "--query-gpu=temperature.gpu",
                "--format=csv,noheader,nounits",
            ],
        ]


class TestSmartctl:
    """Tests for Smartctl HDD sensor."""

    def test_init_detects_rotational_sd_disks(
        self,
        tmp_path: Path,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        _ = _block(tmp_path, "loop0", "0\n")
        _ = _block(tmp_path, "sdb", "1\n")
        _ = _block(tmp_path, "sda", "1\n")
        _ = _block(tmp_path, "sdc", "0\n")
        _ = _block(tmp_path, "sdd", None)
        _ = _block(tmp_path, "nvme0n1", "1\n")
        run_cmd = FakeRunCmd("", "")
        with caplog.at_level(logging.INFO):
            sensor = sensors.Smartctl(tmp_path, run_cmd)
        assert _logged(caplog) == [(logging.INFO, ("/dev/sda, /dev/sdb",))]
        assert sensor.get() == {"hdd": None}
        assert run_cmd.calls == [
            ["smartctl", "-A", "/dev/sda"],
            ["smartctl", "-A", "/dev/sdb"],
        ]

    def test_no_devices(
        self,
        tmp_path: Path,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        _ = _block(tmp_path, "sda", "0\n")
        run_cmd = FakeRunCmd()
        with caplog.at_level(logging.INFO):
            sensor = sensors.Smartctl(tmp_path, run_cmd)
        assert caplog.records == []
        assert sensor.get() == {"hdd": None}
        assert run_cmd.calls == []

    @pytest.mark.parametrize(
        ("out", "expected"),
        [
            (
                (
                    "smartctl 7.4 2023-08-01 r5530\n"
                    "ID# ATTRIBUTE_NAME FLAG VALUE WORST THRESH TYPE UPDATED"
                    " WHEN_FAILED RAW_VALUE\n"
                    f"{_SMART_LINE}       35\n"
                ),
                (35.0,),
            ),
            (
                "190 Airflow_Temperature 0x0022 100 100 000 Old_age Always - 42\n",
                (42.0,),
            ),
            (f"{_SMART_LINE} 35\n{_SMART_LINE} 37 (Min/Max 20/45)\n", (35.0, 37.0)),
            (f"194 Temperature_Celsius short\n{_SMART_LINE} 35\n", (35.0,)),
            ("  1 Raw_Read_Error_Rate     0x002f   100   100   051\n", None),
            ("194 Temperature_Celsius 0x0022 100 100 000 Old_age Always 35\n", None),
            (f"{_SMART_LINE} na\n", None),
            (f"{_SMART_LINE} 150\n", None),
        ],
    )
    def test_get_parses(
        self,
        tmp_path: Path,
        out: str,
        expected: tuple[float, ...] | None,
    ) -> None:
        _ = _block(tmp_path, "sda", "1\n")
        assert sensors.Smartctl(tmp_path, FakeRunCmd(out)).get() == {"hdd": expected}

    def test_get_partial_failure_warns(
        self,
        tmp_path: Path,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        _ = _block(tmp_path, "sda", "1\n")
        _ = _block(tmp_path, "sdb", "1\n")
        sensor = sensors.Smartctl(tmp_path, FakeRunCmd(None, f"{_SMART_LINE} 40\n"))
        with caplog.at_level(logging.WARNING):
            result = sensor.get()
        assert result == {"hdd": (40.0,)}
        assert _logged(caplog) == [(logging.WARNING, ("/dev/sda",))]


class TestNvmecli:
    """Tests for Nvmecli NVMe sensor."""

    def test_init_detects_sorted_devices(
        self,
        tmp_path: Path,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        root = _nvme_devs(tmp_path, "nvme1n1", "nvme0n1", "nvme0n1p1", "nvme0", "sda")
        run_cmd = FakeRunCmd("", "")
        with caplog.at_level(logging.INFO):
            sensor = sensors.Nvmecli(root, run_cmd)
        dev0, dev1 = str(root / "nvme0n1"), str(root / "nvme1n1")
        assert _logged(caplog) == [(logging.INFO, (f"{dev0}, {dev1}",))]
        assert sensor.get() == {"nvme": None}
        assert run_cmd.calls == [
            ["nvme", "smart-log", dev0],
            ["nvme", "smart-log", dev1],
        ]

    def test_no_devices(
        self,
        tmp_path: Path,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        run_cmd = FakeRunCmd()
        with caplog.at_level(logging.INFO):
            sensor = sensors.Nvmecli(tmp_path, run_cmd)
        assert caplog.records == []
        assert sensor.get() == {"nvme": None}
        assert run_cmd.calls == []

    @pytest.mark.parametrize(
        ("out", "expected"),
        [
            (
                (
                    "Smart Log for NVME device:nvme0n1 namespace-id:ffffffff\n"
                    "critical_warning                        : 0\n"
                    f"{_NVME_LINE} 42 C\n"
                    "available_spare                         : 100%\n"
                ),
                (42.0,),
            ),
            (f"{_NVME_LINE} 42 C\nTemperature Sensor 1 : 45 C\n", (42.0,)),
            ("  Temperature Sensor 1 : 45 C\n", (45.0,)),
            (f"{_NVME_LINE} 150 C\nTemperature Sensor 1 : 45 C\n", (45.0,)),
            (f"{_NVME_LINE} 1,1 C\n", (11.0,)),
            (f"{_NVME_LINE} 42,000 C\n", None),
            ("critical_warning : 0\navailable_spare : 100%\n", None),
            ("temperature no colon here\n", None),
            (f"{_NVME_LINE} invalid\n", None),
            (f"{_NVME_LINE}\n", None),
        ],
    )
    def test_get_parses(
        self,
        tmp_path: Path,
        out: str,
        expected: tuple[float, ...] | None,
    ) -> None:
        root = _nvme_devs(tmp_path, "nvme0n1")
        assert sensors.Nvmecli(root, FakeRunCmd(out)).get() == {"nvme": expected}

    def test_get_partial_failure_warns(
        self,
        tmp_path: Path,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        root = _nvme_devs(tmp_path, "nvme0n1", "nvme1n1")
        sensor = sensors.Nvmecli(root, FakeRunCmd(None, f"{_NVME_LINE} 42 C\n"))
        with caplog.at_level(logging.WARNING):
            result = sensor.get()
        assert result == {"nvme": (42.0,)}
        assert _logged(caplog) == [(logging.WARNING, (str(root / "nvme0n1"),))]


_SENSOR_MAP = {
    "CPU Temp": "cpu",
    "DIMMA~F Temp": "ram",
    "DIMMG~L Temp": "ram",
    "GPU1 Temp": "gpu",
}


class TestIpmitool:
    """Tests for Ipmitool IPMI sensor."""

    @pytest.mark.parametrize(
        ("out", "expected"),
        [
            (
                (
                    f"CPU Temp         | 45.000     {_IPMI_UNITS}\n"
                    f"DIMMA~F Temp     | 26.000     {_IPMI_UNITS}\n"
                    f"DIMMG~L Temp     | 28.000     {_IPMI_UNITS}\n"
                    f"GPU1 Temp        | 65.000     {_IPMI_UNITS}\n"
                ),
                {"cpu": (45.0,), "ram": (26.0, 28.0), "gpu": (65.0,)},
            ),
            (
                f"CPU Temp | 45.000 {_IPMI_UNITS}\n",
                {"cpu": (45.0,), "ram": None, "gpu": None},
            ),
            (
                f"CPU Temp | na {_IPMI_UNITS}\nDIMMA~F Temp | 26.000 {_IPMI_UNITS}\n",
                {"cpu": None, "ram": (26.0,), "gpu": None},
            ),
            (
                f"CPU Temp | 45.000 {_IPMI_UNITS}\nCPU Temp\nGPU1 Temp | 65\n",
                {"cpu": (45.0,), "ram": None, "gpu": (65.0,)},
            ),
            (
                (
                    f"Unknown Sensor | 99.000 {_IPMI_UNITS}\n"
                    f"  CPU Temp     | 45.000 {_IPMI_UNITS}\n"
                ),
                {"cpu": (45.0,), "ram": None, "gpu": None},
            ),
            (
                f"CPU Temp | 150.000 {_IPMI_UNITS}\n",
                {"cpu": None, "ram": None, "gpu": None},
            ),
        ],
    )
    def test_get_parses(self, out: str, expected: sensors.SensorResult) -> None:
        run_cmd = FakeRunCmd(out)
        assert sensors.Ipmitool(_SENSOR_MAP, run_cmd).get() == expected
        assert run_cmd.calls == [["ipmitool", "sensor"]]

    def test_get_command_failure_logs_error(
        self,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        sensor = sensors.Ipmitool(_SENSOR_MAP, FakeRunCmd(None))
        with caplog.at_level(logging.INFO):
            result = sensor.get()
        assert result == {"cpu": None, "ram": None, "gpu": None}
        assert _logged(caplog) == [(logging.ERROR, ())]

    def test_get_empty_sensor_map(self) -> None:
        run_cmd = FakeRunCmd(f"CPU Temp | 45.000 {_IPMI_UNITS}\n")
        assert sensors.Ipmitool({}, run_cmd).get() == {}


if __name__ == "__main__":
    from codedoctor.lib.testing.runner import test_main

    test_main(__file__)
