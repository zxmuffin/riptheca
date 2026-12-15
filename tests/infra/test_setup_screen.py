from __future__ import annotations

import io

from rich.console import Console

import infra.setup_screen as setup_screen
from infra import themes
from infra.rich_widgets import StyledUpdaterBarColumn
from infra.setup_screen import (
    FETCHING,
    FINISHED,
    INSTALLING,
    SetupScreen,
)


def _console(width: int = 100, height: int = 40) -> Console:
    return Console(file=io.StringIO(), width=width, height=height)


def _screen(console: Console, labels=("yt-dlp",)) -> SetupScreen:
    return SetupScreen(
        console, list(labels), header="Riptheca | Preparing"
    )


def test_render_fills_viewport_with_panel_bg():
    console = _console()
    screen = _screen(console)
    lines = console.render_lines(
        screen.render(), console.options
    )
    assert len(lines) == 40
    width = sum(segment.cell_length for segment in lines[0])
    bg = sum(
        segment.cell_length
        for line in lines
        for segment in line
        if getattr(segment.style, "bgcolor", None)
    )
    # legacy_windows shaves one column off the requested width.
    assert width >= 99
    assert bg == width * 40


def test_bar_columns_carry_panel_bg():
    console = _console()
    screen = _screen(console)
    bar = next(
        column
        for column in screen._progress.columns
        if isinstance(column, StyledUpdaterBarColumn)
    )
    assert bar.style == themes.PROGRESS_BAR_BG_ACTIVE_STYLE
    assert themes.PANEL_BG_STYLE in bar.complete_style
    assert themes.PANEL_BG_STYLE in bar.pulse_style
    assert themes.PANEL_BG_STYLE in bar.finished_style
    assert (
        themes.PROGRESS_BAR_FETCH_STYLE in bar.pulse_style
    )


def test_queued_rows_are_not_started():
    console = _console()
    screen = _screen(console, labels=("yt-dlp", "node.js"))
    assert [
        task.started for task in screen._progress.tasks
    ] == [False, False]


def test_fetching_makes_the_bar_indeterminate():
    console = _console()
    screen = _screen(console)
    screen.set_phase("yt-dlp", FETCHING)
    task = screen._progress.tasks[0]
    assert task.started is True
    assert task.total is None


def test_total_and_advance_track_received_bytes():
    console = _console()
    screen = _screen(console)
    screen.set_phase("yt-dlp", FETCHING)
    screen.set_total("yt-dlp", 200)
    screen.advance("yt-dlp", 50)
    task = screen._progress.tasks[0]
    assert task.total == 200
    assert task.completed == 50


def test_unknown_size_keeps_the_bar_indeterminate():
    console = _console()
    screen = _screen(console)
    screen.set_phase("yt-dlp", FETCHING)
    screen.set_total("yt-dlp", 0)
    assert screen._progress.tasks[0].total is None


def test_installing_then_finished_completes_the_row():
    console = _console()
    screen = _screen(console)
    screen.set_phase("yt-dlp", FETCHING)
    screen.set_total("yt-dlp", 100)
    screen.advance("yt-dlp", 10)
    assert screen._progress.tasks[0].finished is False
    screen.set_phase("yt-dlp", INSTALLING)
    assert screen._progress.tasks[0].finished is True
    screen.set_phase("yt-dlp", FINISHED)
    assert screen._progress.tasks[0].finished is True


def test_unknown_label_is_ignored():
    console = _console()
    screen = _screen(console)
    screen.set_phase("missing", FETCHING)
    screen.set_total("missing", 10)
    screen.advance("missing", 5)


def test_start_is_inert_without_a_terminal():
    console = _console()
    screen = _screen(console)
    with screen:
        screen.set_phase("yt-dlp", FETCHING)
    assert screen._live is None


def test_start_opens_a_full_screen_live(monkeypatch):
    created = {}

    class _FakeLive:
        def __init__(self, renderable, **kwargs):
            created["kwargs"] = kwargs
            created["started"] = False
            created["stopped"] = False
            created["updates"] = 0

        def start(self, refresh: bool = False) -> None:
            created["started"] = True

        def stop(self) -> None:
            created["stopped"] = True

        def update(self, renderable, refresh: bool = False) -> None:
            created["updates"] += 1

    monkeypatch.setattr(setup_screen, "Live", _FakeLive)
    console = Console(
        file=io.StringIO(),
        force_terminal=True,
        color_system="truecolor",
        width=100,
        height=40,
    )
    screen = _screen(console)
    screen.start()
    assert created["started"] is True
    assert created["kwargs"]["screen"] is True
    assert created["kwargs"]["vertical_overflow"] == "crop"
    assert created["kwargs"]["refresh_per_second"] == 10
    screen.set_phase("yt-dlp", FETCHING)
    assert created["updates"] == 1
    screen.stop()
    assert created["stopped"] is True
    assert screen._live is None
