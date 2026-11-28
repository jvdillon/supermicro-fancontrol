"""Standalone sensor classes for reading temperatures from various sources.

Each sensor implements get() -> dict[str, tuple[float, ...] | None]
"""

from __future__ import annotations

from pathlib import Path
from typing import Protocol

import logging
import subprocess


log = logging.getLogger(__name__)

# Type alias for sensor return values.
SensorResult = dict[str, tuple[float, ...] | None]


class Sensor(Protocol):
    """Protocol for temperature sensors."""

    def get(self) -> SensorResult:
        """Read temperatures. Returns {device_type: (temps...) | None}."""
        ...


class K10Temp:
    """AMD CPU temperature sensor via k10temp hwmon."""

    def __init__(self) -> None:
        self._hwmon_path: Path | None = next(
            (
                hwmon
                for hwmon in Path("/sys/class/hwmon").iterdir()
                if (name_file := hwmon / "name").exists()
                and name_file.read_text().strip() == "k10temp"
            ),
            None,
        )
        if self._hwmon_path is None:
            log.warning("k10temp hwmon not found")

    def get(self) -> SensorResult:
        """Read CPU temps from k10temp hwmon.

        Returns:
            temps: ``{"cpu": temps}``; ``None`` when no valid reading exists.

        """
        if self._hwmon_path is None:
            return {"cpu": None}

        temps: list[float] = []
        for temp_input in sorted(self._hwmon_path.glob("temp*_input")):
            try:
                millidegrees = int(temp_input.read_text())
                temp = _valid_temp(millidegrees / 1000.0)
                if temp is not None:
                    temps.append(temp)
            except (ValueError, OSError):
                pass

        return {"cpu": tuple(temps) if temps else None}


class Nvidiasmi:
    """NVIDIA GPU temperature sensor via nvidia-smi."""

    def get(self) -> SensorResult:
        """Read GPU temps from nvidia-smi.

        Returns:
            temps: ``{"gpu": temps}``; ``None`` when any reading is invalid.

        """
        out = run_cmd(
            [
                "nvidia-smi",
                "--query-gpu=temperature.gpu",
                "--format=csv,noheader,nounits",
            ],
        )
        if out is None:
            return {"gpu": None}

        temps: list[float] = []
        for line in out.strip().splitlines():
            try:
                temp = _valid_temp(float(line))
                if temp is not None:
                    temps.append(temp)
                else:
                    return {"gpu": None}
            except ValueError:
                return {"gpu": None}

        return {"gpu": tuple(temps) if temps else None}


class Smartctl:
    """HDD temperature sensor via smartctl."""

    _devices: tuple[str, ...]

    def __init__(self) -> None:
        # Auto-detect HDDs (rotational disks)
        hdds: list[str] = []
        for block in Path("/sys/block").iterdir():
            if not block.name.startswith("sd"):
                continue
            rotational = block / "queue" / "rotational"
            if rotational.exists() and rotational.read_text().strip() == "1":
                hdds.append(f"/dev/{block.name}")
        self._devices = tuple(sorted(hdds))
        if self._devices:
            log.info("HDDs: %s", ", ".join(self._devices))

    def get(self) -> SensorResult:
        """Read HDD temps via smartctl.

        Returns:
            temps: ``{"hdd": temps}``; ``None`` when no valid reading exists.

        """
        if not self._devices:
            return {"hdd": None}

        temps: list[float] = []
        for dev in self._devices:
            out = run_cmd(["smartctl", "-A", dev])
            if out is None:
                log.warning("Failed to read HDD temp from %s", dev)
                continue
            for line in out.splitlines():
                if (
                    "Temperature_Celsius" not in line
                    and "Airflow_Temperature" not in line
                ):
                    continue
                parts = line.split()
                if len(parts) < 10:
                    continue
                try:
                    temp = _valid_temp(float(parts[9]))
                    if temp is not None:
                        temps.append(temp)
                except ValueError:
                    pass

        return {"hdd": tuple(temps) if temps else None}


class Nvmecli:
    """NVMe temperature sensor via nvme-cli."""

    _devices: tuple[str, ...]

    def __init__(self) -> None:
        self._devices = tuple(sorted(str(dev) for dev in Path("/dev").glob("nvme*n1")))
        if self._devices:
            log.info("NVMe: %s", ", ".join(self._devices))

    def get(self) -> SensorResult:
        """Read NVMe temps via nvme-cli.

        Returns:
            temps: ``{"nvme": temps}``, the first valid reading per device;
                ``None`` when no valid reading exists.

        """
        if not self._devices:
            return {"nvme": None}

        temps: list[float] = []
        for dev in self._devices:
            out = run_cmd(["nvme", "smart-log", dev])
            if out is None:
                log.warning("Failed to read NVMe temp from %s", dev)
                continue
            for line in out.splitlines():
                if not line.strip().lower().startswith("temperature"):
                    continue
                try:
                    temp = _valid_temp(
                        float(line.split(":")[1].split()[0].replace(",", "")),
                    )
                    if temp is not None:
                        temps.append(temp)
                        break  # Only first temperature line per device.
                except (ValueError, IndexError):
                    pass

        return {"nvme": tuple(temps) if temps else None}


class Ipmitool:
    """IPMI temperature sensors via ipmitool."""

    _sensor_map: dict[str, str]

    def __init__(self, sensor_map: dict[str, str]) -> None:
        """Initialize with sensor name to key mapping.

        Args:
            sensor_map: Mapping of IPMI sensor names to result keys.
                e.g., {"CPU Temp": "cpu", "DIMMA~F Temp": "ram"}

        """
        self._sensor_map = sensor_map

    def get(self) -> SensorResult:
        """Read temps from ipmitool sensor.

        Returns:
            temps: One entry per mapped key; ``None`` when it has no valid reading.

        """
        temps: dict[str, list[float]] = {key: [] for key in self._sensor_map.values()}
        out = run_cmd(["ipmitool", "sensor"])
        if out is None:
            log.error("Failed to run ipmitool sensor")
        else:
            for line in out.splitlines():
                parts = line.split("|")
                if len(parts) < 2:
                    continue
                sensor_name = parts[0].strip()
                if sensor_name not in self._sensor_map:
                    continue
                try:
                    temp = _valid_temp(float(parts[1]))
                    if temp is not None:
                        temps[self._sensor_map[sensor_name]].append(temp)
                except ValueError:
                    pass  # "na" or other non-numeric.

        return {k: tuple(v) if v else None for k, v in temps.items()}


def run_cmd(cmd: list[str], timeout: float = 5.0) -> str | None:
    """Run a command with a timeout.

    Args:
        cmd: Program and arguments, run without a shell.
        timeout: Seconds before the command is abandoned.

    Returns:
        stdout: Captured stdout on exit 0; ``None`` on failure or timeout.

    """
    try:
        r = subprocess.run(  # noqa: S603 -- Callers pass fixed tool argv lists, no shell.
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return r.stdout if r.returncode == 0 else None
    except (subprocess.TimeoutExpired, OSError):
        return None


def _valid_temp(value: float) -> float | None:
    """Return value if in valid range (0-120C), else None."""
    if 0 <= value <= 120:
        return value
    return None
