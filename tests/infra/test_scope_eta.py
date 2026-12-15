"""Scope ETA: rolling window, honest silence, cap, paused clock."""

from __future__ import annotations

import io

from rich.console import Console
from rich.progress import Progress

from infra.progress import RichReporter
from infra.progress_scope import (
    MixedTimeColumn,
    ScopeRegistry,
    ScopeState,
)


class _Clock:
    def __init__(self, start: float = 100.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _rig(total):
    clock = _Clock()
    registry = ScopeRegistry(clock=clock)
    progress = Progress(get_time=clock)
    registry.begin(progress, "s1", "Issues", total)
    return registry, progress, clock


def _done_one(registry, progress, clock, wait):
    clock.advance(wait)
    state = registry.state("s1")
    registry.update(progress, "s1", done=state.done + 1)


def _render(progress, registry):
    state = registry.state("s1")
    column = MixedTimeColumn()
    return column.render(progress.tasks[state.row_id]).plain


def test_no_eta_before_elapsed_window():
    registry, progress, clock = _rig(10)
    clock.advance(1.0)
    registry.update(progress, "s1", done=1)
    assert _render(progress, registry) == "-:--:--"


def test_eta_from_aggregate_rate():
    state = ScopeState(
        id="s", label="x", ordinal=1, color="red", total=10
    )
    state.note_progress(100.0, 0.0)
    state.active_pct = {
        "a": 100.0,
        "b": 100.0,
        "c": 100.0,
        "d": 100.0,
    }
    state.note_progress(110.0, state.progress_units())
    assert state.eta_seconds(now=110.0) == 15.0


def test_eta_stalls_to_duration_fallback():
    state = ScopeState(
        id="s", label="x", ordinal=1, color="red", total=10
    )
    state.done = 4
    state.durations = [10.0]
    state.note_progress(100.0, 0.0)
    state.note_progress(110.0, 4.0)
    assert state.eta_seconds(concurrency=2, now=115.0) == 30.0


def test_progress_units_include_active_percent():
    state = ScopeState(
        id="s",
        label="x",
        ordinal=1,
        color="red",
        total=10,
        done=2,
    )
    state.active_pct = {"a": 50.0, "b": 25.0}
    assert state.progress_units() == 2.75


def test_finish_file_holds_percent_until_done_increment():
    registry, progress, clock = _rig(10)
    state = registry.state("s1")
    assert state is not None
    registry.register_file(progress, "f1", "s1")
    registry.update_file_progress(progress, "f1", 99.0)
    assert state.progress_units() == 0.99
    registry.finish_file(progress, "f1", "done")
    assert state.progress_units() == 0.99
    registry.update(progress, "s1", done=1)
    assert state.progress_units() == 1.0


def test_eta_uses_median_interval():
    registry, progress, clock = _rig(10)
    for _ in range(4):
        _done_one(registry, progress, clock, 10)
    # median 10 s, 6 items left
    assert _render(progress, registry) == "0:01:00"


def test_eta_ignores_single_slow_item():
    registry, progress, clock = _rig(10)
    for wait in (10, 10, 60, 10):
        _done_one(registry, progress, clock, wait)
    # intervals 10/10/60/10 -> median 10 -> 0:01:00
    assert _render(progress, registry) == "0:01:00"


def test_eta_is_capped_above_two_hours():
    registry, progress, clock = _rig(10)
    for _ in range(2):
        _done_one(registry, progress, clock, 10000)
    assert _render(progress, registry) == ">2h"


def test_no_eta_when_total_unknown():
    clock = _Clock()
    registry = ScopeRegistry(clock=clock)
    progress = Progress(get_time=clock)
    registry.begin(progress, "s1", "Issues", None)
    assert _render(progress, registry) == "-:--:--"


def test_finished_scope_shows_placeholder():
    registry, progress, clock = _rig(3)
    for _ in range(3):
        _done_one(registry, progress, clock, 5)
    assert _render(progress, registry) == "-:--:--"


def test_paused_clock_freezes(monkeypatch):
    import infra.progress as progress_module

    clock = [500.0]
    monkeypatch.setattr(
        progress_module.time, "monotonic", lambda: clock[0]
    )
    reporter = RichReporter(
        console=Console(
            file=io.StringIO(), force_terminal=False
        )
    )
    reporter._build_components()
    started = reporter._clock()
    reporter.set_paused(True)
    clock[0] += 30.0
    assert reporter._clock() == started
    reporter.set_paused(False)
    clock[0] += 5.0
    assert reporter._clock() == started + 5.0


def test_eta_uses_item_durations_when_available():
    registry, _, _ = _rig(10)
    state = registry.state("s1")
    state.durations = [10.0, 10.0, 10.0, 10.0]
    state.done = 4
    assert state.eta_seconds(concurrency=2) == 30.0


def test_eta_tail_takes_one_wave():
    registry, _, _ = _rig(10)
    state = registry.state("s1")
    state.durations = [10.0, 10.0, 10.0, 10.0]
    state.done = 9
    assert state.eta_seconds(concurrency=4) == 10.0


def test_eta_burst_intervals_do_not_collapse_estimate():
    registry, _, _ = _rig(10)
    state = registry.state("s1")
    state.done = 4
    state.done_at = [0.0, 0.01, 0.02, 0.03, 0.04]
    state.durations = [10.0, 10.1, 9.9, 10.0]
    eta = state.eta_seconds(concurrency=4)
    assert eta is not None and eta >= 10.0


def test_eta_falls_back_to_intervals_without_durations():
    registry, _, _ = _rig(10)
    state = registry.state("s1")
    state.done = 4
    state.done_at = [0.0, 10.0, 20.0, 30.0, 40.0]
    assert state.eta_seconds(concurrency=4) == 60.0


def test_finish_file_records_only_done_durations():
    registry, progress, _ = _rig(4)
    state = registry.state("s1")
    assert state is not None
    registry.register_file(progress, "f1", "s1")
    registry.finish_file(progress, "f1", "done", duration=12.5)
    assert state.durations == [12.5]
    registry.register_file(progress, "f2", "s1")
    registry.finish_file(progress, "f2", "failed", duration=1.0)
    assert state.durations == [12.5]
