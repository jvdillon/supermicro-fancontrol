"""Unit tests for sensors.py."""

from __future__ import annotations

from pathlib import Path
from subprocess import CompletedProcess, TimeoutExpired
from unittest.mock import patch

import logging
import subprocess

import pytest

import sensors


_SMART_LINE = "194 Temperature_Celsius  0x0022  100  100  000  Old_age  Always  -"
_NVME_LINE = "temperature                             :"
_IPMI_UNITS = "| degrees C  | ok"


def _k10temp(hwmons: list[Path]) -> sensors.K10Temp:
    """Build a K10Temp whose hwmon scan yields ``hwmons``."""
    with patch.object(Path, "iterdir", autospec=True, return_value=hwmons) as iterdir:
        sensor = sensors.K10Temp()
    iterdir.assert_called_once_with(Path("/sys/class/hwmon"))
    return sensor


def _hwmon(root: Path, name: str, temps: dict[str, str]) -> Path:
    """Create a k10temp-named hwmon dir holding ``temps`` files."""
    hwmon = root / name
    hwmon.mkdir()
    (hwmon / "name").write_text("k10temp\n")
    for filename, text in temps.items():
        (hwmon / filename).write_text(text)
    return hwmon


def _smartctl(blocks: list[Path]) -> sensors.Smartctl:
    """Build a Smartctl whose block-device scan yields ``blocks``."""
    with patch.object(Path, "iterdir", autospec=True, return_value=blocks) as iterdir:
        sensor = sensors.Smartctl()
    iterdir.assert_called_once_with(Path("/sys/block"))
    return sensor


def _block(root: Path, name: str, rotational: str | None) -> Path:
    """Create a block dir; ``rotational=None`` omits the queue file."""
    block = root / name
    (block / "queue").mkdir(parents=True)
    if rotational is not None:
        (block / "queue" / "rotational").write_text(rotational)
    return block


def _nvmecli(devices: list[Path]) -> sensors.Nvmecli:
    """Build an Nvmecli whose /dev glob yields ``devices``."""
    with patch.object(Path, "glob", autospec=True, return_value=devices) as glob:
        sensor = sensors.Nvmecli()
    glob.assert_called_once_with(Path("/dev"), "nvme*n1")
    return sensor


class TestRunCmd:
    """Tests for run_cmd helper function."""

    def test_success_returns_stdout(self) -> None:
        done = CompletedProcess(args=["tool"], returncode=0, stdout="hello\n")
        with patch.object(subprocess, "run", return_value=done) as run:
            result = sensors.run_cmd(["tool", "arg"])
        assert result == "hello\n"
        run.assert_called_once_with(
            ["tool", "arg"],
            capture_output=True,
            text=True,
            timeout=5.0,
            check=False,
        )

    def test_explicit_timeout_is_forwarded(self) -> None:
        done = CompletedProcess(args=["tool"], returncode=0, stdout="")
        with patch.object(subprocess, "run", return_value=done) as run:
            _ = sensors.run_cmd(["tool"], timeout=0.5)
        run.assert_called_once_with(
            ["tool"],
            capture_output=True,
            text=True,
            timeout=0.5,
            check=False,
        )

    def test_nonzero_exit_returns_none(self) -> None:
        done = CompletedProcess(args=["tool"], returncode=1, stdout="partial")
        with patch.object(subprocess, "run", return_value=done):
            assert sensors.run_cmd(["tool"]) is None

    def test_timeout_returns_none(self) -> None:
        with patch.object(subprocess, "run", side_effect=TimeoutExpired("tool", 5.0)):
            assert sensors.run_cmd(["tool"]) is None

    def test_os_error_returns_none(self) -> None:
        with patch.object(subprocess, "run", side_effect=FileNotFoundError("tool")):
            assert sensors.run_cmd(["tool"]) is None


class TestK10Temp:
    """Tests for K10Temp CPU sensor."""

    def test_init_picks_first_k10temp_hwmon(self, tmp_path: Path) -> None:
        other = tmp_path / "hwmon0"
        other.mkdir()
        (other / "name").write_text("nvme\n")
        (other / "temp1_input").write_text("99000\n")
        unnamed = tmp_path / "hwmon1"
        unnamed.mkdir()
        first = _hwmon(tmp_path, "hwmon2", {"temp1_input": "45000\n"})
        second = _hwmon(tmp_path, "hwmon3", {"temp1_input": "50000\n"})
        sensor = _k10temp([other, unnamed, first, second])
        assert sensor.get() == {"cpu": (45.0,)}

    def test_init_without_k10temp_warns(
        self,
        tmp_path: Path,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        other = tmp_path / "hwmon0"
        other.mkdir()
        (other / "name").write_text("nvme\n")
        with caplog.at_level(logging.INFO):
            sensor = _k10temp([other])
        assert caplog.record_tuples == [
            ("sensors", logging.WARNING, "k10temp hwmon not found"),
        ]
        assert sensor.get() == {"cpu": None}

    def test_init_with_k10temp_is_silent(
        self,
        tmp_path: Path,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        hwmon = _hwmon(tmp_path, "hwmon0", {})
        with caplog.at_level(logging.INFO):
            _ = _k10temp([hwmon])
        assert caplog.record_tuples == []

    def test_get_reads_sorted_millidegrees(self, tmp_path: Path) -> None:
        hwmon = _hwmon(
            tmp_path,
            "hwmon0",
            {"temp2_input": "50000\n", "temp1_input": "65500\n", "temp1_max": "1"},
        )
        assert _k10temp([hwmon]).get() == {"cpu": (65.5, 50.0)}

    def test_get_without_temp_files(self, tmp_path: Path) -> None:
        hwmon = _hwmon(tmp_path, "hwmon0", {})
        assert _k10temp([hwmon]).get() == {"cpu": None}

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
        assert _k10temp([hwmon]).get() == {"cpu": (45.0,)}

    def test_get_all_malformed_returns_none(self, tmp_path: Path) -> None:
        hwmon = _hwmon(tmp_path, "hwmon0", {"temp1_input": "not a number\n"})
        assert _k10temp([hwmon]).get() == {"cpu": None}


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
        with patch.object(sensors, "run_cmd", return_value=out) as run_cmd:
            result = sensors.Nvidiasmi().get()
        assert result == {"gpu": expected}
        run_cmd.assert_called_once_with(
            [
                "nvidia-smi",
                "--query-gpu=temperature.gpu",
                "--format=csv,noheader,nounits",
            ],
        )


class TestSmartctl:
    """Tests for Smartctl HDD sensor."""

    def test_init_detects_rotational_sd_disks(
        self,
        tmp_path: Path,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        blocks = [
            _block(tmp_path, "loop0", "0\n"),
            _block(tmp_path, "sdb", "1\n"),
            _block(tmp_path, "sda", "1\n"),
            _block(tmp_path, "sdc", "0\n"),
            _block(tmp_path, "sdd", None),
            _block(tmp_path, "nvme0n1", "1\n"),
        ]
        with caplog.at_level(logging.INFO):
            sensor = _smartctl(blocks)
        assert caplog.record_tuples == [
            ("sensors", logging.INFO, "HDDs: /dev/sda, /dev/sdb"),
        ]
        with patch.object(sensors, "run_cmd", return_value="") as run_cmd:
            assert sensor.get() == {"hdd": None}
        assert [call.args for call in run_cmd.call_args_list] == [
            (["smartctl", "-A", "/dev/sda"],),
            (["smartctl", "-A", "/dev/sdb"],),
        ]

    def test_no_devices(
        self,
        tmp_path: Path,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        with caplog.at_level(logging.INFO):
            sensor = _smartctl([_block(tmp_path, "sda", "0\n")])
        assert caplog.record_tuples == []
        with patch.object(sensors, "run_cmd") as run_cmd:
            assert sensor.get() == {"hdd": None}
        run_cmd.assert_not_called()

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
        sensor = _smartctl([_block(tmp_path, "sda", "1\n")])
        with patch.object(sensors, "run_cmd", return_value=out):
            assert sensor.get() == {"hdd": expected}

    def test_get_partial_failure_warns(
        self,
        tmp_path: Path,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        sensor = _smartctl(
            [_block(tmp_path, "sda", "1\n"), _block(tmp_path, "sdb", "1\n")],
        )
        with (
            caplog.at_level(logging.INFO),
            patch.object(sensors, "run_cmd", side_effect=[None, f"{_SMART_LINE} 40\n"]),
        ):
            result = sensor.get()
        assert result == {"hdd": (40.0,)}
        assert caplog.record_tuples == [
            ("sensors", logging.WARNING, "Failed to read HDD temp from /dev/sda"),
        ]


class TestNvmecli:
    """Tests for Nvmecli NVMe sensor."""

    def test_init_detects_sorted_devices(
        self,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        with caplog.at_level(logging.INFO):
            sensor = _nvmecli([Path("/dev/nvme1n1"), Path("/dev/nvme0n1")])
        assert caplog.record_tuples == [
            ("sensors", logging.INFO, "NVMe: /dev/nvme0n1, /dev/nvme1n1"),
        ]
        with patch.object(sensors, "run_cmd", return_value="") as run_cmd:
            assert sensor.get() == {"nvme": None}
        assert [call.args for call in run_cmd.call_args_list] == [
            (["nvme", "smart-log", "/dev/nvme0n1"],),
            (["nvme", "smart-log", "/dev/nvme1n1"],),
        ]

    def test_no_devices(self, caplog: pytest.LogCaptureFixture) -> None:
        with caplog.at_level(logging.INFO):
            sensor = _nvmecli([])
        assert caplog.record_tuples == []
        with patch.object(sensors, "run_cmd") as run_cmd:
            assert sensor.get() == {"nvme": None}
        run_cmd.assert_not_called()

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
    def test_get_parses(self, out: str, expected: tuple[float, ...] | None) -> None:
        sensor = _nvmecli([Path("/dev/nvme0n1")])
        with patch.object(sensors, "run_cmd", return_value=out):
            assert sensor.get() == {"nvme": expected}

    def test_get_partial_failure_warns(
        self,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        sensor = _nvmecli([Path("/dev/nvme0n1"), Path("/dev/nvme1n1")])
        with (
            caplog.at_level(logging.INFO),
            patch.object(
                sensors,
                "run_cmd",
                side_effect=[None, f"{_NVME_LINE} 42 C\n"],
            ),
        ):
            result = sensor.get()
        assert result == {"nvme": (42.0,)}
        assert caplog.record_tuples == [
            ("sensors", logging.WARNING, "Failed to read NVMe temp from /dev/nvme0n1"),
        ]


class TestIpmitool:
    """Tests for Ipmitool IPMI sensor."""

    @pytest.fixture
    def sensor(self) -> sensors.Ipmitool:
        return sensors.Ipmitool(
            {
                "CPU Temp": "cpu",
                "DIMMA~F Temp": "ram",
                "DIMMG~L Temp": "ram",
                "GPU1 Temp": "gpu",
            },
        )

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
    def test_get_parses(
        self,
        sensor: sensors.Ipmitool,
        out: str,
        expected: sensors.SensorResult,
    ) -> None:
        with patch.object(sensors, "run_cmd", return_value=out) as run_cmd:
            assert sensor.get() == expected
        run_cmd.assert_called_once_with(["ipmitool", "sensor"])

    def test_get_command_failure_logs_error(
        self,
        sensor: sensors.Ipmitool,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        with (
            caplog.at_level(logging.INFO),
            patch.object(sensors, "run_cmd", return_value=None),
        ):
            result = sensor.get()
        assert result == {"cpu": None, "ram": None, "gpu": None}
        assert caplog.record_tuples == [
            ("sensors", logging.ERROR, "Failed to run ipmitool sensor"),
        ]

    def test_get_empty_sensor_map(self) -> None:
        with patch.object(
            sensors,
            "run_cmd",
            return_value=f"CPU Temp | 45.000 {_IPMI_UNITS}\n",
        ):
            assert sensors.Ipmitool({}).get() == {}


if __name__ == "__main__":
    from codedoctor.lib.testing.runner import test_main

    test_main(__file__)
