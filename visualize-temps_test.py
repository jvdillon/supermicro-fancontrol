"""Unit tests for visualize-temps.py."""

from __future__ import annotations

from datetime import UTC, datetime
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
from subprocess import CompletedProcess
from typing import TYPE_CHECKING, Final, Protocol, cast

import argparse
import itertools
import re
import struct
import sys
import time

from matplotlib import (
    dates as mdates,
    pyplot as plt,
)

import numpy as np
import pytest


_CWD: Final[Path] = Path(__file__).resolve().parent

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from matplotlib.figure import Figure
    from numpy.typing import NDArray

type Arrays = dict[str, NDArray[np.float64]]


class _Run(Protocol):
    def __call__(
        self,
        args: list[str],
        *,
        capture_output: bool,
        text: bool,
        check: bool,
    ) -> CompletedProcess[str]: ...


class _Plot(Protocol):
    def __call__(
        self,
        data: Arrays,
        path: Path,
        since: float | None = None,
    ) -> Figure | None: ...


class _Flags(Protocol):
    since: str | None
    all: bool
    npz: Path | None
    output: Path
    png: Path
    plot: bool


class _VisualizeTemps(Protocol):
    """The visualize-temps.py API these tests exercise."""

    def main(
        self,
        argv: list[str] | None = None,
        *,
        run: _Run = ...,
        now: Callable[[], float] = ...,
        plot: _Plot | None = None,
    ) -> int: ...
    def parse_flexible_datetime(
        self,
        s: str,
        *,
        now: Callable[[], float] = ...,
    ) -> float: ...
    def get_service_start_time(self, *, run: _Run = ...) -> float | None: ...
    def parse_journalctl(
        self,
        since: float | None = None,
        *,
        run: _Run = ...,
    ) -> dict[str, list[float]]: ...
    def parse_logs(self, log_text: str) -> dict[str, list[float]]: ...
    def align_data(self, data: dict[str, list[float]]) -> Arrays: ...
    def load_npz(self, path: Path) -> Arrays: ...
    def save_npz(self, data: Arrays, path: Path) -> None: ...
    def plot_data(
        self,
        data: Arrays,
        path: Path,
        since: float | None = None,
    ) -> Figure | None: ...
    def _parser(self, doc: str | None) -> argparse.ArgumentParser: ...
    def _parse_args(
        self,
        parser: argparse.ArgumentParser,
        argv: list[str] | None = None,
    ) -> _Flags: ...


_spec = spec_from_loader(
    "visualize-temps",
    SourceFileLoader("visualize-temps", str(_CWD / "visualize-temps.py")),
)
assert _spec is not None
_module = module_from_spec(_spec)
sys.modules["visualize-temps"] = _module
assert _spec.loader is not None
_spec.loader.exec_module(_module)
vt = cast(_VisualizeTemps, _module)

plt.switch_backend("Agg")

# 2024-01-04T10:08:06-08:00.
_T0 = 1_704_391_686.0
_SYSTEMCTL = [
    "/usr/bin/systemctl",
    "show",
    "fan-daemon",
    "--property=ActiveEnterTimestamp",
]
_JOURNALCTL = [
    "/usr/bin/journalctl",
    "-u",
    "fan-daemon",
    "--no-pager",
    "--output=short-iso",
]


def _local(timestamp: float) -> str:
    """Format ``timestamp`` as local wall-clock time."""
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(timestamp))


def _mktime(fields: tuple[int, int, int, int, int, int]) -> float:
    """Interpret (Y, M, D, h, m, s) as local wall-clock time."""
    year, month, day, hour, minute, second = fields
    return time.mktime((year, month, day, hour, minute, second, 0, 0, -1))


def _num_local(x: float) -> str:
    """Format a matplotlib date number (UTC days since 1970) as its naive wall time."""
    return datetime.fromtimestamp(round(x * 86_400), tz=UTC).strftime(
        "%Y-%m-%d %H:%M:%S",
    )


def _done(
    stdout: str = "",
    returncode: int = 0,
    stderr: str = "",
) -> CompletedProcess[str]:
    return CompletedProcess(
        args=[],
        returncode=returncode,
        stdout=stdout,
        stderr=stderr,
    )


class FakeRun:
    """Stand-in for ``subprocess.run``: replies by program, records each call."""

    def __init__(self, **replies: CompletedProcess[str]) -> None:
        self.replies = replies
        self.calls: list[list[str]] = []

    def __call__(
        self,
        args: list[str],
        *,
        capture_output: bool,
        text: bool,
        check: bool,
    ) -> CompletedProcess[str]:
        assert (capture_output, text, check) == (True, True, False)
        self.calls.append(args)
        return self.replies[Path(args[0]).name]


class FakePlot:
    """Stand-in for ``plot_data``: records each call."""

    def __init__(self) -> None:
        self.calls: list[tuple[Arrays, Path, float | None]] = []

    def __call__(
        self,
        data: Arrays,
        path: Path,
        since: float | None = None,
    ) -> Figure | None:
        self.calls.append((data, path, since))
        return None


def _log(iso: str, msg: str, unit: str = "fan-daemon") -> str:
    return f"{iso} host {unit}[123]: {msg}"


# Two journal samples: z0=10% at _T0, z0=20% at _T0 + 10.
_JOURNAL = (
    _log("2024-01-04T10:08:06-08:00", "z0=10%")
    + "\n"
    + _log("2024-01-04T10:08:16-08:00", "z0=20%")
    + "\n"
)


def _arrays(**columns: list[float]) -> Arrays:
    return {k: np.array(v, dtype=np.float64) for k, v in columns.items()}


@pytest.fixture(autouse=True)
def close_figures() -> Iterator[None]:
    yield
    plt.close("all")


class TestParseFlexibleDatetime:
    """Tests for parse_flexible_datetime."""

    @pytest.mark.parametrize(
        ("text", "delta"),
        [
            ("2h", 7200),
            ("2 hour", 7200),
            (" 2 HOURS ", 7200),
            ("3m", 180),
            ("3 min", 180),
            ("3mins", 180),
            ("3 minute", 180),
            ("3 minutes", 180),
            ("1d", 86_400),
            ("1 day", 86_400),
            ("2 days", 172_800),
            ("5s", 5),
            ("5 sec", 5),
            ("5 secs", 5),
            ("5 second", 5),
            ("5 seconds", 5),
        ],
    )
    def test_relative(self, text: str, delta: int) -> None:
        result = vt.parse_flexible_datetime(text, now=lambda: 1_000_000.0)
        assert result == 1_000_000.0 - delta

    def test_relative_default_clock_is_wall_time(self) -> None:
        before = time.time()
        result = vt.parse_flexible_datetime("1h")
        assert before - 3600 <= result <= time.time() - 3600

    @pytest.mark.parametrize(
        ("text", "fields"),
        [
            ("2026-01-04 10:30:00", (2026, 1, 4, 10, 30, 0)),
            ("26/01/04T10.30.05", (2026, 1, 4, 10, 30, 5)),
            ("99-12-31 23:59:59", (2099, 12, 31, 23, 59, 59)),
            ("100-01-02 00:00:00", (100, 1, 2, 0, 0, 0)),
        ],
    )
    def test_absolute(
        self,
        text: str,
        fields: tuple[int, int, int, int, int, int],
    ) -> None:
        assert vt.parse_flexible_datetime(text) == _mktime(fields)

    @pytest.mark.parametrize("text", ["2 fortnights", "2026-01-04 10:30", ""])
    def test_invalid(self, text: str) -> None:
        message = (
            "Expected 6 components (YYYY MM DD HH MM SS) or relative time"
            f" (e.g., '2 hours'), got: {text}"
        )
        with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
            _ = vt.parse_flexible_datetime(text)


class TestGetServiceStartTime:
    """Tests for get_service_start_time."""

    def test_parses_systemd_timestamp(self) -> None:
        run = FakeRun(
            systemctl=_done("ActiveEnterTimestamp=Sun 2026-01-04 08:30:00 UTC\n"),
        )
        result = vt.get_service_start_time(run=run)
        assert result == _mktime((2026, 1, 4, 8, 30, 0))
        assert run.calls == [_SYSTEMCTL]

    @pytest.mark.parametrize(
        "done",
        [
            _done("ActiveEnterTimestamp=Sun 2026-01-04 08:30:00 UTC\n", returncode=1),
            _done("no equals sign\n"),
            _done("ActiveEnterTimestamp=\n"),
            _done("ActiveEnterTimestamp=yesterday\n"),
            _done("ActiveEnterTimestamp=junk=Sun 2026-01-04 08:30:00 UTC\n"),
        ],
    )
    def test_unknown_returns_none(self, done: CompletedProcess[str]) -> None:
        assert vt.get_service_start_time(run=FakeRun(systemctl=done)) is None


class TestParseJournalctl:
    """Tests for parse_journalctl."""

    @pytest.mark.parametrize(
        ("since", "extra"),
        [
            (None, []),
            (0.0, []),
            (1.0, ["--since", "@1"]),
            (1234.9, ["--since", "@1234"]),
        ],
    )
    def test_command(self, since: float | None, extra: list[str]) -> None:
        run = FakeRun(journalctl=_done())
        assert vt.parse_journalctl(since=since, run=run) == {"timestamps": []}
        assert run.calls == [_JOURNALCTL + extra]

    def test_default_since_is_all(self) -> None:
        run = FakeRun(journalctl=_done())
        _ = vt.parse_journalctl(run=run)
        assert run.calls == [_JOURNALCTL]

    def test_parses_stdout(self) -> None:
        out = _log("2024-01-04T10:08:06-08:00", "z0=15%") + "\n"
        result = vt.parse_journalctl(run=FakeRun(journalctl=_done(out)))
        assert result == {"timestamps": [_T0], "z0": [15.0]}

    def test_failure_reports_stderr(self, capsys: pytest.CaptureFixture[str]) -> None:
        done = _done("ignored", returncode=1, stderr="No journal files")
        assert vt.parse_journalctl(run=FakeRun(journalctl=done)) == {}
        assert capsys.readouterr() == ("", "journalctl failed: No journal files\n")


class TestParseLogs:
    """Tests for parse_logs and its sample assembly."""

    def test_samples_with_nan_fill(self) -> None:
        text = "\n".join(
            [
                _log("2024-01-04T10:08:06-08:00", "INFO: z0=15% z1=40%"),
                _log("2024-01-04T10:08:06-08:00", "cpu0    33C  z0:15%"),
                _log("2024-01-04T10:08:06-08:00", "gpu12 40C"),
                "garbage",
                _log("2024-01-04T10:08:16-08:00", "z0=99%", unit="sshd"),
                _log("2024-13-04T10:08:16-08:00", "z0=1%"),
                _log("2024-01-04T10:08:16-08:00", "z0=20% z2=50%"),
                _log("2024-01-04T10:08:16-08:00", "Starting"),
                _log("2024-01-04T10:08:16-08:00", "cpu 50C"),
                _log("2024-01-04T10:08:16-08:00", "hdd0 41 C"),
                _log("2024-01-04T10:08:16-08:00", "cpu0 35C"),
            ],
        )
        nan = float("nan")
        np.testing.assert_equal(
            vt.parse_logs(text),
            {
                "timestamps": [_T0, _T0 + 10],
                "z0": [15.0, 20.0],
                "z1": [40.0, nan],
                "z2": [nan, 50.0],
                "cpu0": [33.0, 35.0],
                "gpu12": [40.0, nan],
            },
        )

    def test_repeated_header_same_timestamp_merges(self) -> None:
        text = "\n".join(
            [
                _log("2024-01-04T10:08:06-08:00", "z0=10%"),
                _log("2024-01-04T10:08:06-08:00", "cpu0 30C"),
                _log("2024-01-04T10:08:06-08:00", "z0=12%"),
                _log("2024-01-04T10:08:06-08:00", "gpu0 50C"),
            ],
        )
        assert vt.parse_logs(text) == {
            "timestamps": [_T0],
            "z0": [12.0],
            "cpu0": [30.0],
            "gpu0": [50.0],
        }

    def test_device_lines_before_first_header_join_it(self) -> None:
        text = "\n".join(
            [
                _log("2024-01-04T10:08:06-08:00", "cpu0 30C"),
                _log("2024-01-04T10:08:06-08:00", "z0=10%"),
            ],
        )
        assert vt.parse_logs(text) == {
            "timestamps": [_T0],
            "z0": [10.0],
            "cpu0": [30.0],
        }

    def test_device_lines_without_header_are_dropped(self) -> None:
        text = _log("2024-01-04T10:08:06-08:00", "cpu0 30C")
        assert vt.parse_logs(text) == {"timestamps": []}


class TestAlignData:
    """Tests for align_data."""

    @pytest.mark.parametrize("data", [{}, {"timestamps": []}])
    def test_empty(self, data: dict[str, list[float]]) -> None:
        assert vt.align_data(data) == {}

    def test_arrays(self) -> None:
        result = vt.align_data({"timestamps": [1.0, 2.0], "z0": [10, 20]})
        assert sorted(result) == ["timestamps", "z0"]
        assert all(v.dtype == np.float64 for v in result.values())
        np.testing.assert_equal(result, _arrays(timestamps=[1.0, 2.0], z0=[10.0, 20.0]))


class TestNpz:
    """Tests for save_npz and load_npz."""

    def test_round_trip(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        path = tmp_path / "a" / "b" / "temps.npz"
        data = _arrays(timestamps=[1.0, 2.0], z0=[10.0, float("nan")])
        vt.save_npz(data, path)
        assert capsys.readouterr().out == f"Saved {path} (2 samples)\n"
        loaded = vt.load_npz(path)
        assert sorted(loaded) == ["timestamps", "z0"]
        np.testing.assert_equal(loaded, data)

    def test_save_into_existing_dir_without_timestamps(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        path = tmp_path / "temps.npz"
        vt.save_npz(_arrays(z0=[1.0]), path)
        assert capsys.readouterr().out == f"Saved {path} (0 samples)\n"
        np.testing.assert_equal(vt.load_npz(path), _arrays(z0=[1.0]))

    def test_save_rejects_object_arrays(self, tmp_path: Path) -> None:
        data = {"timestamps": np.array([object()], dtype=object)}
        with pytest.raises(ValueError, match="allow_pickle=False"):
            vt.save_npz(cast(Arrays, data), tmp_path / "temps.npz")

    def test_load_missing(self, tmp_path: Path) -> None:
        assert vt.load_npz(tmp_path / "missing.npz") == {}


def _plot(data: Arrays, path: Path, since: float | None = None) -> Figure:
    """Run plot_data; return its figure after proving pyplot released it."""
    fig = vt.plot_data(data, path, since=since)
    assert fig is not None
    assert plt.get_fignums() == []
    return fig


class TestPlotData:
    """Tests for plot_data."""

    def test_full_plot(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        nan = float("nan")
        data = _arrays(
            timestamps=[_T0 + 600, _T0, _T0 + 300],
            cpu0=[40.0, 30.0, 35.0],
            gpu0=[50.0, 60.0, 55.0],
            nvme0=[45.0, 41.0, 110.0],
            zfoo=[2.0, 1.0, 1.5],
            z0=[20.0, 10.0, 15.0],
            z1=[nan, nan, nan],
            hdd0=[nan, nan, nan],
        )
        path = tmp_path / "a" / "b" / "temps.png"
        fig = _plot(data, path)
        assert capsys.readouterr().out == f"Saved {path}\n"
        assert struct.unpack(">II", path.read_bytes()[16:24]) == (2100, 1050)
        ax1, ax2 = fig.axes
        position = ax1.get_position()
        assert (position.width > 0.8, position.height > 0.8) == (True, True)
        cmap = plt.get_cmap("tab10")
        dates = [_local(_T0), _local(_T0 + 300), _local(_T0 + 600)]
        ydatas = {
            "cpu0": [30.0, 35.0, 40.0],
            "gpu0": [60.0, 55.0, 50.0],
            "nvme0": [41.0, 110.0, 45.0],
            "zfoo": [1.0, 1.5, 2.0],
        }

        assert [line.get_label() for line in ax1.get_lines()] == list(ydatas)
        for i, (line, ydata) in enumerate(
            zip(ax1.get_lines(), ydatas.values(), strict=True),
        ):
            assert [str(d) for d in cast(list[datetime], line.get_xdata())] == dates
            assert list(cast(list[float], line.get_ydata())) == ydata
            assert line.get_color() == cmap(i / 4)
            assert line.get_alpha() == 0.8
            assert line.get_linewidth() == 0.8
        (zone,) = ax2.get_lines()
        assert zone.get_label() == "z0"
        assert [str(d) for d in cast(list[datetime], zone.get_xdata())] == dates
        assert list(cast(list[float], zone.get_ydata())) == [10.0, 15.0, 20.0]
        assert zone.get_color() == "red"
        assert zone.get_linestyle() == "--"
        assert zone.get_linewidth() == 1

        assert ax1.get_xlabel() == "Time"
        assert ax1.get_ylabel() == "Temperature (C)"
        assert ax2.get_ylabel() == "Fan Speed (%)"
        assert ax2.get_title() == "Fan Daemon: Temperatures and Fan Speeds"
        assert ax1.get_title() == ""
        for ax in (ax1, ax2):
            assert ax.get_ylim() == (0.0, 100.0)
            ticks = cast(list[float], ax.get_yticks().tolist())
            visible = [t for t in ticks if 0 <= t <= 100]
            assert visible == list(range(0, 101, 10))
        gridline = ax1.yaxis.get_gridlines()[0]
        assert gridline.get_visible()
        assert gridline.get_alpha() == 0.3
        assert [_num_local(x) for x in ax1.get_xlim()] == [dates[0], dates[-1]]
        formatter = ax1.xaxis.get_major_formatter()
        assert isinstance(formatter, mdates.DateFormatter)
        sample = datetime(2026, 1, 4, 10, 30, 59, tzinfo=UTC).timestamp() / 86_400
        assert formatter(sample) == "01-04 10:30"
        labels = ax1.get_xticklabels()
        assert labels
        assert all(label.get_rotation() == 30 for label in labels)
        assert all(label.get_horizontalalignment() == "right" for label in labels)
        legend = ax1.get_legend()
        assert legend is not None
        texts = legend.get_texts()
        assert [text.get_text() for text in texts] == [*ydatas, "z0"]
        assert all(text.get_fontsize() == 8 for text in texts)
        box, axes_box = legend.get_window_extent(), ax1.get_window_extent()
        assert box.x0 - axes_box.x0 < axes_box.width / 10
        assert axes_box.y1 - box.y1 < axes_box.height / 10

    def test_zone_colors_cycle(self, tmp_path: Path) -> None:
        zones = {f"z{i}": [float(i)] * 2 for i in range(5)}
        fig = _plot(_arrays(timestamps=[_T0, _T0 + 60], **zones), tmp_path / "t.png")
        assert fig.axes[0].get_lines() == []
        assert [line.get_color() for line in fig.axes[1].get_lines()] == [
            "red",
            "darkred",
            "firebrick",
            "indianred",
            "red",
        ]

    @pytest.mark.parametrize(
        ("since", "left"),
        [(_T0 - 3600, _T0), (_T0 + 300, _T0 + 300)],
    )
    def test_since_clamps_left_xlim(
        self,
        tmp_path: Path,
        since: float,
        left: float,
    ) -> None:
        data = _arrays(timestamps=[_T0, _T0 + 600], cpu0=[30.0, 40.0])
        fig = _plot(data, tmp_path / "t.png", since=since)
        assert [_num_local(x) for x in fig.axes[0].get_xlim()] == [
            _local(left),
            _local(_T0 + 600),
        ]

    @pytest.mark.parametrize(
        ("ideal_minutes", "hours", "minutes"),
        [
            (0.5, None, 5),
            (7.4, None, 5),
            (10.0, None, 10),
            (15.0, None, 15),
            (30.0, None, 30),
            (45.4, 1, None),
            (90.4, 2, None),
            (150.4, 3, None),
            (270.4, 6, None),
            (540.4, 12, None),
            (1080.4, 24, None),
        ],
    )
    def test_tick_interval(
        self,
        tmp_path: Path,
        ideal_minutes: float,
        hours: int | None,
        minutes: int | None,
    ) -> None:
        data = _arrays(timestamps=[_T0, _T0 + ideal_minutes * 18 * 60], cpu0=[1.0, 2.0])
        fig = _plot(data, tmp_path / "t.png")
        locator = fig.axes[0].xaxis.get_major_locator()
        assert isinstance(
            locator,
            mdates.MinuteLocator if hours is None else mdates.HourLocator,
        )
        ticks = cast(list[float], fig.axes[0].get_xticks().tolist())
        assert len(ticks) >= 2
        step = minutes if hours is None else hours * 60
        assert {round((b - a) * 1440) for a, b in itertools.pairwise(ticks)} == {step}

    @pytest.mark.parametrize(
        ("data", "message"),
        [
            (_arrays(z0=[1.0]), "No data to plot\n"),
            (_arrays(timestamps=[]), "No samples to plot\n"),
        ],
    )
    def test_nothing_to_plot(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
        data: Arrays,
        message: str,
    ) -> None:
        assert vt.plot_data(data, tmp_path / "t.png") is None
        assert plt.get_fignums() == []
        assert list(tmp_path.iterdir()) == []
        assert capsys.readouterr() == ("", message)


class TestMain:
    """Tests for the CLI entry point."""

    def test_help(self, capsys: pytest.CaptureFixture[str]) -> None:
        with pytest.raises(SystemExit) as exc:
            _ = vt.main(["--help"])
        assert exc.value.code == 0
        out = capsys.readouterr().out
        assert "exec uv" not in out
        assert "\nVisualize fan-daemon temperature logs from journalctl.\n" in out
        assert (
            '\n    ./visualize-temps.py --since "2 hours"  # scrape last 2 hours (relative)\n'
            in out
        )
        # Argparse wraps help at hyphens and spaces, so compare without whitespace.
        compact = "".join(out.split())
        for name in ("npz", "png"):
            assert f"Output{name}path(default:{_CWD}/results/temps.{name})." in compact

    def test_help_without_docstring(self) -> None:
        parser = vt._parser(None)
        assert parser.description is None
        assert "Visualize" not in parser.format_help()

    def test_defaults(self) -> None:
        flags = vt._parse_args(argparse.ArgumentParser(), [])
        results = _CWD / "results"
        assert (flags.since, flags.all, flags.npz) == (None, False, None)
        assert (flags.output, flags.png, flags.plot) == (
            results / "temps.npz",
            results / "temps.png",
            True,
        )

    def test_all_saves_and_plots(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        npz, png = tmp_path / "t.npz", tmp_path / "t.png"
        run, plot = FakeRun(journalctl=_done(_JOURNAL)), FakePlot()
        argv = ["--all", "--output", str(npz), "--png", str(png)]
        assert vt.main(argv, run=run, plot=plot) == 0
        assert run.calls == [_JOURNALCTL]
        expected = _arrays(timestamps=[_T0, _T0 + 10], z0=[10.0, 20.0])
        np.testing.assert_equal(vt.load_npz(npz), expected)
        ((data, path, since),) = plot.calls
        np.testing.assert_equal(data, expected)
        assert (path, since) == (png, None)
        assert (
            capsys.readouterr().out
            == f"Scraping all history\nSaved {npz} (2 samples)\n"
        )

    def test_default_plotter_writes_png(self, tmp_path: Path) -> None:
        npz, png = tmp_path / "t.npz", tmp_path / "t.png"
        run = FakeRun(journalctl=_done(_JOURNAL))
        assert vt.main(["--all", "--output", str(npz), "--png", str(png)], run=run) == 0
        assert png.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"

    def test_since(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        npz = tmp_path / "t.npz"
        run, plot = FakeRun(journalctl=_done(_JOURNAL)), FakePlot()
        argv = ["--since", "2h", "--output", str(npz)]
        assert vt.main(argv, run=run, now=lambda: _T0 + 7200, plot=plot) == 0
        assert run.calls == [[*_JOURNALCTL, "--since", f"@{int(_T0)}"]]
        assert [since for _, _, since in plot.calls] == [_T0]
        assert capsys.readouterr().out == (
            f"Scraping since {_local(_T0)}\nSaved {npz} (2 samples)\n"
        )

    def test_service_start(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        npz = tmp_path / "t.npz"
        run = FakeRun(
            systemctl=_done("ActiveEnterTimestamp=Thu 2024-01-04 18:08:06 UTC\n"),
            journalctl=_done(_JOURNAL),
        )
        plot = FakePlot()
        assert vt.main(["--no-plot", "--output", str(npz)], run=run, plot=plot) == 0
        start = _mktime((2024, 1, 4, 18, 8, 6))
        assert run.calls == [
            _SYSTEMCTL,
            [*_JOURNALCTL, "--since", f"@{int(start)}"],
        ]
        assert plot.calls == []
        assert capsys.readouterr().out == (
            f"Scraping since service start ({_local(start)})\nSaved {npz} (2 samples)\n"
        )

    def test_no_service_start(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        npz = tmp_path / "t.npz"
        run = FakeRun(systemctl=_done(returncode=1), journalctl=_done(_JOURNAL))
        assert vt.main(["--no-plot", "--output", str(npz)], run=run) == 0
        assert run.calls == [_SYSTEMCTL, _JOURNALCTL]
        assert capsys.readouterr().out == (
            f"Could not get service start time, scraping all\nSaved {npz} (2 samples)\n"
        )

    def test_no_data(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        npz = tmp_path / "t.npz"
        run, plot = FakeRun(journalctl=_done()), FakePlot()
        assert vt.main(["--all", "--output", str(npz)], run=run, plot=plot) == 1
        assert plot.calls == []
        assert not npz.exists()
        assert capsys.readouterr() == ("Scraping all history\n", "No data found\n")

    def test_npz_loads_and_plots_with_since(self, tmp_path: Path) -> None:
        npz, png = tmp_path / "in.npz", tmp_path / "t.png"
        data = _arrays(timestamps=[_T0], z0=[10.0])
        np.savez(npz, timestamps=data["timestamps"], z0=data["z0"])
        run, plot = FakeRun(), FakePlot()
        argv = ["--npz", str(npz), "--png", str(png), "--since", "1m"]
        assert vt.main(argv, run=run, now=lambda: _T0 + 60, plot=plot) == 0
        assert run.calls == []
        ((loaded, path, since),) = plot.calls
        np.testing.assert_equal(loaded, data)
        assert (path, since) == (png, _T0)

    def test_npz_missing(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        npz = tmp_path / "missing.npz"
        plot = FakePlot()
        assert vt.main(["--npz", str(npz)], plot=plot) == 1
        assert plot.calls == []
        assert capsys.readouterr() == ("", f"Failed to load {npz}\n")

    def test_bad_since(self, capsys: pytest.CaptureFixture[str]) -> None:
        run = FakeRun()
        with pytest.raises(SystemExit) as exc:
            _ = vt.main(["--since", "soon"], run=run)
        assert exc.value.code == 2
        assert run.calls == []
        assert capsys.readouterr().err.endswith(
            "error: Expected 6 components (YYYY MM DD HH MM SS) or relative time"
            " (e.g., '2 hours'), got: soon\n",
        )


if __name__ == "__main__":
    from codedoctor.lib.testing.runner import test_main

    test_main(__file__)
