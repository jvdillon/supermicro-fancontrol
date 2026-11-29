#!/bin/sh
# ruff: noqa: EXE003, D300, D205, T201 -- Polyglot shell/Python script.
# fmt: off
'''' 2>/dev/null #
exec uv --quiet --project "$(dirname "$0")" run --frozen --no-sync python3 -P "$0" "$@"
Visualize fan-daemon temperature logs from journalctl.

Parses logs, stores data in npz, generates plots.

Usage:
    ./visualize-temps.py                    # scrape since fan-daemon last started
    ./visualize-temps.py --all              # scrape all history
    ./visualize-temps.py --since "2 hours"  # scrape last 2 hours (relative)
    ./visualize-temps.py --since "2026-01-04 10:30:00"  # scrape since time (absolute)
    ./visualize-temps.py --npz data.npz     # load existing npz, skip collection
    ./visualize-temps.py --no-plot          # scrape and save, skip plot
'''
# fmt: on

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Final, Protocol, cast

import argparse
import math
import re
import subprocess
import sys
import time

from numpy.lib.npyio import NpzFile

import numpy as np


if TYPE_CHECKING:
    from collections.abc import Callable

    from matplotlib import (
        dates as mdates,
        figure,
        pyplot as plt,
        ticker,
    )
    from matplotlib.figure import Figure
    from numpy.typing import NDArray
else:
    from wrapt import lazy_import

    mdates = lazy_import("matplotlib.dates")
    figure = lazy_import("matplotlib.figure")
    plt = lazy_import("matplotlib.pyplot")
    ticker = lazy_import("matplotlib.ticker")


_CWD: Final[Path] = Path(__file__).resolve().parent

RESULTS_DIR = _CWD / Path("results")
DEFAULT_NPZ = RESULTS_DIR / "temps.npz"
DEFAULT_PNG = RESULTS_DIR / "temps.png"


class Run(Protocol):
    """The subset of ``subprocess.run`` this script relies on."""

    def __call__(
        self,
        args: list[str],
        *,
        capture_output: bool,
        text: bool,
        check: bool,
    ) -> subprocess.CompletedProcess[str]:
        """Run ``args`` and return the completed process."""
        ...


class Plot(Protocol):
    """Signature of ``plot_data``."""

    def __call__(
        self,
        data: dict[str, NDArray[np.float64]],
        path: Path,
        since: float | None = None,
    ) -> Figure | None:
        """Render ``data`` to ``path``."""
        ...


def main(
    argv: list[str] | None = None,
    *,
    run: Run = subprocess.run,
    now: Callable[[], float] = time.time,
    plot: Plot | None = None,
) -> int:
    """Scrape, save, and plot fan-daemon temperatures.

    Args:
        argv: Command-line arguments; ``sys.argv[1:]`` when omitted.
        run: Process launcher for systemctl and journalctl.
        now: Wall clock for relative ``--since`` values.
        plot: Plot renderer; ``plot_data`` when omitted.

    Returns:
        exit_code: 0 on success, 1 when no data was found or loaded.

    """
    parser = _parser(__doc__)
    flags = _parse_args(parser, argv)

    # Parse --since if provided (used for both scraping and plot xlim)
    since_ts: float | None = None
    if flags.since is not None:
        try:
            since_ts = parse_flexible_datetime(flags.since, now=now)
        except ValueError as e:
            parser.error(str(e))

    if flags.npz:
        # Load existing npz, skip collection.
        data = load_npz(flags.npz)
        if not data:
            print(f"Failed to load {flags.npz}", file=sys.stderr)
            return 1
    else:
        # Scrape from journalctl.
        if flags.all:
            print("Scraping all history")
            logs = parse_journalctl(run=run)
        elif since_ts is not None:
            print(f"Scraping since {_wall_clock(since_ts)}")
            logs = parse_journalctl(since=since_ts, run=run)
        else:
            # Default: since fan-daemon last started.
            start_time = get_service_start_time(run=run)
            if start_time is not None:
                print(f"Scraping since service start ({_wall_clock(start_time)})")
                logs = parse_journalctl(since=start_time, run=run)
            else:
                print("Could not get service start time, scraping all")
                logs = parse_journalctl(run=run)

        data = align_data(logs)

        if not data:
            print("No data found", file=sys.stderr)
            return 1

        save_npz(data, flags.output)

    # Generate plot (since_ts sets xlim if provided)
    if flags.plot:
        _ = (plot or plot_data)(data, flags.png, since=since_ts)
    return 0


class Flags(Protocol):
    """Parsed command-line flags."""

    since: str | None
    all: bool
    npz: Path | None
    output: Path
    png: Path
    plot: bool


def parse_flexible_datetime(s: str, *, now: Callable[[], float] = time.time) -> float:
    """Parse datetime or relative time.

    Supports:
    - Absolute: "YYYY-MM-DD HH:MM:SS" (flexible delimiters, 2 or 4 digit year)
    - Relative: "2 hours", "30 minutes", "1 day", "2h", "30m", "1d"

    Args:
        s: Absolute local time or a relative duration before now.
        now: Wall clock that relative durations count back from.

    Returns:
        timestamp: Unix timestamp of the parsed time.

    Raises:
        ValueError: If ``s`` is neither form.

    """
    s = s.strip().lower()

    # Try relative time first.
    relative_match = re.match(
        r"^(\d+)\s*(h|hour|hours|m|min|mins|minute|minutes|d|day|days|s|sec|secs|second|seconds)$",
        s,
    )
    if relative_match:
        value = int(relative_match.group(1))
        unit = relative_match.group(2)
        if unit in ("h", "hour", "hours"):
            delta = value * 3600
        elif unit in ("m", "min", "mins", "minute", "minutes"):
            delta = value * 60
        elif unit in ("d", "day", "days"):
            delta = value * 86_400
        else:  # Seconds.
            delta = value
        return now() - delta

    # Fall back to absolute datetime.
    parts = [p for p in re.split(r"\D+", s) if p]
    if len(parts) != 6:
        raise ValueError(
            f"Expected 6 components (YYYY MM DD HH MM SS) or relative time (e.g., '2 hours'), got: {s}",
        )
    year, month, day, hour, minute, second = (int(p) for p in parts)
    if year < 100:
        year += 2000
    return datetime(year, month, day, hour, minute, second).astimezone().timestamp()


def get_service_start_time(*, run: Run = subprocess.run) -> float | None:
    """Get the timestamp when fan-daemon service last started.

    Args:
        run: Process launcher for systemctl.

    Returns:
        timestamp: Unix timestamp of the last start, or None if unknown.

    """
    result = run(
        ["/usr/bin/systemctl", "show", "fan-daemon", "--property=ActiveEnterTimestamp"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        return None
    # Output: "ActiveEnterTimestamp=Sat 2026-01-04 08:30:00 PST"
    timestamp_str = result.stdout.partition("=")[2].strip()
    try:
        return (
            datetime.strptime(timestamp_str, "%a %Y-%m-%d %H:%M:%S %Z")
            .astimezone()
            .timestamp()
        )
    except ValueError:
        return None


def parse_journalctl(
    since: float | None = None,
    *,
    run: Run = subprocess.run,
) -> dict[str, list[float]]:
    """Parse journalctl output for fan-daemon logs.

    Args:
        since: Unix timestamp to start from, or None for all.
        run: Process launcher for journalctl.

    Returns:
        data: 'timestamps' and device/zone keys mapping to per-sample values.

    """
    cmd = [
        "/usr/bin/journalctl",
        "-u",
        "fan-daemon",
        "--no-pager",
        "--output=short-iso",
    ]
    if since is not None and since > 0:
        cmd.extend(["--since", f"@{int(since)}"])

    result = run(
        cmd,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        print(f"journalctl failed: {result.stderr}", file=sys.stderr)
        return {}

    return parse_logs(result.stdout)


def parse_logs(log_text: str) -> dict[str, list[float]]:
    """Parse log text into data structure.

    Args:
        log_text: journalctl ``short-iso`` output.

    Returns:
        data: 'timestamps' and device/zone keys mapping to per-sample values,
            NaN where a sample lacks the key.

    """
    data: dict[str, list[float]] = {"timestamps": []}

    header: tuple[float, dict[str, int]] | None = None
    current_temps: dict[str, int] = {}

    # Pattern: "2024-01-04T10:08:06-08:00 host fan-daemon[123]: MSG"
    line_pattern = re.compile(
        r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{2}:\d{2})\s+\S+\s+fan-daemon\[\d+\]:\s*(.*)",
    )
    # Header: "INFO: z0=15% z1=40%" or "z0=15% z1=40%"
    zone_pattern = re.compile(r"z(\d+)=(\d+)%")
    # Device: "cpu0    33C  z0:15%" (whitespace stripped by line_pattern)
    device_pattern = re.compile(r"^(\w+?)(\d+)\s+(\d+)C")

    for line in log_text.splitlines():
        match = line_pattern.match(line)
        if not match:
            continue

        timestamp_str, msg = match.groups()

        # Parse ISO timestamp to epoch.
        try:
            timestamp = datetime.fromisoformat(timestamp_str).timestamp()
        except ValueError:
            continue

        # Check if this is a header line (contains z0=N%)
        zone_matches = cast(list[tuple[str, str]], zone_pattern.findall(msg))
        if zone_matches:
            # New sample starting - flush previous.
            if header is not None and timestamp != header[0]:
                _append_sample(data, *header, current_temps)
                current_temps = {}
            header = (timestamp, {z: int(pct) for z, pct in zone_matches})
            continue

        # Check if this is a device line.
        device_match = device_pattern.match(msg)
        if device_match:
            device_type, idx, temp = device_match.groups()
            current_temps[f"{device_type}{idx}"] = int(temp)

    if header is not None:
        _append_sample(data, *header, current_temps)

    return data


def align_data(data: dict[str, list[float]]) -> dict[str, NDArray[np.float64]]:
    """Convert lists to numpy arrays (alignment already handled in parse_logs).

    Args:
        data: Output of `parse_logs`.

    Returns:
        arrays: Same keys as float64 arrays, or empty when there are no samples.

    """
    if "timestamps" not in data or not data["timestamps"]:
        return {}

    return {key: np.array(values, dtype=np.float64) for key, values in data.items()}


def load_npz(path: Path) -> dict[str, NDArray[np.float64]]:
    """Load data from npz file; empty when the file does not exist."""
    if not path.exists():
        return {}
    with cast(NpzFile[np.float64], np.load(path)) as npz:
        return {k: npz[k] for k in npz.files}


def save_npz(data: dict[str, NDArray[np.float64]], path: Path) -> None:
    """Save data to npz file.

    Args:
      data: Arrays to store, keyed by series name.
      path: Destination ``.npz`` file; parent directories are created.

    """
    path.parent.mkdir(parents=True, exist_ok=True)
    np.savez(
        path,
        allow_pickle=False,  # pragma: no mutate[truthiness] -- None and False both refuse pickles.
        **data,
    )
    print(f"Saved {path} ({len(data.get('timestamps', []))} samples)")


def plot_data(
    data: dict[str, NDArray[np.float64]],
    path: Path,
    since: float | None = None,
) -> Figure | None:
    """Generate plot with temps and fan speeds.

    Args:
        data: Dict with numpy arrays.
        path: Output path for PNG.
        since: If provided, only show data from this timestamp onwards.

    Returns:
        fig: The saved figure, never registered with pyplot; None when there
            was nothing to plot.

    """
    if "timestamps" not in data:
        print("No data to plot", file=sys.stderr)
        return None

    timestamps = data["timestamps"]
    if len(timestamps) == 0:
        print("No samples to plot", file=sys.stderr)
        return None

    # Sort all data by timestamp.
    # Indexing by the sort order also makes every array timestamps-length:
    # a shorter one raises IndexError, a longer one is truncated.
    sort_idx = np.argsort(timestamps)
    data = {k: v[sort_idx] for k, v in data.items()}

    dates = [_wall_clock(t) for t in cast(list[float], data["timestamps"].tolist())]

    # Separate zones (fan speeds) from devices (temps), dropping all-NaN series.
    zones = {
        k: v
        for k, v in data.items()
        if k.startswith("z") and k[1:].isdigit() and not np.isnan(v).all()
    }
    devices = {
        k: v
        for k, v in data.items()
        if k not in zones and k != "timestamps" and not np.isnan(v).all()
    }

    # A bare Figure, not pyplot's: nothing global to register or close.
    fig = figure.Figure(figsize=(14, 7))
    ax1 = fig.add_subplot(1, 1, 1)

    # Plot temps on left y-axis.
    cmap = plt.get_cmap("tab10")
    for i, (name, temps) in enumerate(sorted(devices.items())):
        color = cmap(i / len(devices))
        ax1.plot(dates, temps, label=name, color=color, alpha=0.8, linewidth=0.8)

    ax1.set_xlabel("Time")
    ax1.set_ylabel("Temperature (C)")
    ax1.set_ylim(0, 100)
    ax1.yaxis.set_major_locator(ticker.MultipleLocator(10))
    ax1.grid(alpha=0.3)

    # Plot fan speeds on right y-axis.
    ax2 = ax1.twinx()
    colors_zone = ["red", "darkred", "firebrick", "indianred"]
    for i, (name, speeds) in enumerate(sorted(zones.items())):
        color = colors_zone[i % len(colors_zone)]
        ax2.plot(dates, speeds, label=name, color=color, linestyle="--", linewidth=1)

    ax2.set_ylabel("Fan Speed (%)")
    ax2.set_ylim(0, 100)
    ax2.yaxis.set_major_locator(ticker.MultipleLocator(10))

    # Set x-axis limits and ticks (only go as far back as data exists)
    if since is not None:
        xlim_left = max(_wall_clock(since), dates[0])
    else:
        xlim_left = dates[0]
    xlim_right = dates[-1]
    ax1.set_xlim(xlim_left, xlim_right)

    # Choose tick interval to get ~18 ticks with nice round minutes.
    range_minutes = (xlim_right - xlim_left).total_seconds() / 60
    ideal_interval = range_minutes / 18
    # Round to nearest "nice" interval.
    nice_intervals = [5, 10, 15, 30, 60, 120, 180, 360, 720, 1440]
    interval = min(nice_intervals, key=lambda x: abs(x - ideal_interval))
    if interval >= 60:
        ax1.xaxis.set_major_locator(mdates.HourLocator(interval=interval // 60))
    else:
        ax1.xaxis.set_major_locator(mdates.MinuteLocator(interval=interval))
    ax1.xaxis.set_major_formatter(mdates.DateFormatter("%m-%d %H:%M"))
    # Same label treatment as `Figure.autofmt_xdate`, which the stubs omit.
    for label in ax1.get_xticklabels():
        label.set_horizontalalignment("right")
        label.set_rotation(30)

    # Combined legend.
    lines1, labels1 = ax1.get_legend_handles_labels()
    lines2, labels2 = ax2.get_legend_handles_labels()
    ax1.legend(lines1 + lines2, labels1 + labels2, loc="upper left", fontsize=8)

    # On ax2: `twinx` made it the current axes, where `plt.title` used to land.
    ax2.set_title("Fan Daemon: Temperatures and Fan Speeds")
    fig.tight_layout()

    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path, dpi=150)
    print(f"Saved {path}")
    return fig


def _parser(doc: str | None) -> argparse.ArgumentParser:
    """Build the CLI parser; ``doc`` is the polyglot module docstring."""
    return argparse.ArgumentParser(
        description=doc.split("\n", 2)[2] if doc is not None else None,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )


def _parse_args(
    parser: argparse.ArgumentParser,
    argv: list[str] | None = None,
) -> Flags:
    """Register flags on ``parser`` and parse ``argv``."""
    _add_arguments(parser)
    return cast(Flags, parser.parse_args(argv))


def _add_arguments(parser: argparse.ArgumentParser) -> None:
    """Register flags on ``parser``."""
    parser.add_argument(
        "--since",
        default=None,
        help="Scrape logs since time: relative ('2 hours', '30m') or absolute ('2026-01-04 10:30:00').",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="Scrape all history (default: since service start).",
    )
    parser.add_argument(
        "--npz",
        type=Path,
        default=None,
        help="Load from this npz file (skips collection, just plots).",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_NPZ,
        help="Output npz path (default: %(default)s).",
    )
    parser.add_argument(
        "--png",
        type=Path,
        default=DEFAULT_PNG,
        help="Output png path (default: %(default)s).",
    )
    parser.add_argument(
        "--no-plot",
        dest="plot",
        action="store_false",
        help="Skip plot generation (just scrape and save data).",
    )


def _append_sample(
    data: dict[str, list[float]],
    timestamp: float,
    zones: dict[str, int],
    temps: dict[str, int],
) -> None:
    """Append one sample to ``data``, NaN-filling keys absent on either side."""
    data["timestamps"].append(timestamp)
    sample_values: dict[str, float] = {
        f"z{zone}": speed for zone, speed in zones.items()
    }
    sample_values.update(temps)
    previous = len(data["timestamps"]) - 1
    for key in sample_values.keys() - data.keys():
        data[key] = [math.nan] * previous
    for key, values in data.items():
        if key != "timestamps":
            values.append(sample_values.get(key, math.nan))


def _wall_clock(timestamp: float) -> datetime:
    """Return local wall-clock time, naive so matplotlib plots it unshifted."""
    return datetime.fromtimestamp(timestamp).astimezone().replace(tzinfo=None)


if __name__ == "__main__":
    raise SystemExit(main())
# vim: ft=python
