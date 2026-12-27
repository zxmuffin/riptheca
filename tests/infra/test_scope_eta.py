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


def _active(registry, progress, active=1):
    """Park a file in flight so the scope is not shown as waiting."""
    registry.state("s1").active = active
    registry.update(progress, "s1")


def _render(progress, registry):
    state = registry.state("s1")
    column = MixedTimeColumn()
    return column.render(progress.tasks[state.row_id]).plain


def test_no_eta_before_elapsed_window():
    registry, progress, clock = _rig(10)
    clock.advance(1.0)
    registry.update(progress, "s1", done=1)
    assert registry.state("s1").eta is None
    assert _render(progress, registry) == "1/10"


def test_eta_from_aggregate_rate():
    state = ScopeState(
        id="s", label="x", ordinal=1, color="red", total=10
    )
    state.active = 4
    state.note_progress(100.0, 0.0)
    state.active_pct = {
        "a": 100.0,
        "b": 100.0,
        "c": 100.0,
        "d": 100.0,
    }
    state.note_progress(110.0, state.progress_units())
    assert state.eta_seconds(now=110.0) == 15.0


def test_waiting_scope_has_no_eta():
    state = ScopeState(
        id="s", label="x", ordinal=1, color="red", total=10
    )
    state.done = 4
    state.active = 0
    state.note_progress(100.0, 0.0)
    state.note_progress(110.0, 4.0)
    assert state.eta_seconds(concurrency=2, now=115.0) is None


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
    _active(registry, progress)
    # median 10 s, 6 items left
    assert registry.state("s1").eta == 60.0
    assert _render(progress, registry) == "4/10"


def test_eta_ignores_single_slow_item():
    registry, progress, clock = _rig(10)
    for wait in (10, 10, 60, 10):
        _done_one(registry, progress, clock, wait)
    _active(registry, progress)
    # intervals 10/10/60/10 -> median 10 -> 60 s left
    assert registry.state("s1").eta == 60.0
    assert _render(progress, registry) == "4/10"


def test_long_eta_is_kept_in_the_model():
    registry, progress, clock = _rig(10)
    for _ in range(2):
        _done_one(registry, progress, clock, 10000)
    _active(registry, progress)
    assert registry.state("s1").eta > 2 * 3600
    assert _render(progress, registry) == "2/10"


def test_no_eta_when_total_unknown():
    clock = _Clock()
    registry = ScopeRegistry(clock=clock)
    progress = Progress(get_time=clock)
    registry.begin(progress, "s1", "Issues", None)
    assert registry.state("s1").eta is None
    assert _render(progress, registry) == "…"


def test_finished_scope_keeps_its_counter():
    registry, progress, clock = _rig(3)
    for _ in range(3):
        _done_one(registry, progress, clock, 5)
    assert _render(progress, registry) == "3/3"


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


def test_eta_ignores_item_durations():
    registry, _, _ = _rig(10)
    state = registry.state("s1")
    state.durations = [1.0, 1.0, 1.0, 1.0]
    state.done = 4
    state.active = 1
    state.done_at = [0.0, 10.0, 20.0, 30.0, 40.0]
    assert state.eta_seconds(concurrency=2) == 60.0


def test_eta_tail_counts_each_remaining_item():
    registry, _, _ = _rig(10)
    state = registry.state("s1")
    state.done = 9
    state.active = 1
    state.done_at = [0.0, 10.0, 20.0, 30.0]
    assert state.eta_seconds(concurrency=4) == 10.0


def test_eta_never_divides_by_concurrency():
    registry, _, _ = _rig(10)
    state = registry.state("s1")
    state.done = 4
    state.active = 1
    state.done_at = [0.0, 10.0, 20.0, 30.0, 40.0]
    narrow = state.eta_seconds(concurrency=1)
    wide = state.eta_seconds(concurrency=12)
    assert narrow == wide == 60.0


def test_eta_uses_intervals_only():
    registry, _, _ = _rig(10)
    state = registry.state("s1")
    state.done = 4
    state.active = 1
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


def test_waiting_scope_keeps_its_counter():
    registry, progress, clock = _rig(10)
    for _ in range(4):
        _done_one(registry, progress, clock, 10)
    # no file in flight: the scope waits for a slot
    assert _render(progress, registry) == "4/10"


def test_long_wait_between_completions_keeps_the_rate_eta():
    state = ScopeState(
        id="s", label="x", ordinal=1, color="red", total=10
    )
    state.active = 1
    state.done_at = [96.0, 136.0]
    state.note_progress(130.0, 0.0)
    state.note_progress(136.0, 0.5)
    state.note_progress(142.0, 0.5)
    assert state.eta_seconds(now=142.0) is not None


def test_scope_row_renders_percent_then_counter():
    from infra.progress_scope import MixedValueColumn

    clock = _Clock()
    registry = ScopeRegistry(clock=clock)
    progress = Progress(get_time=clock)
    registry.begin(progress, "s1", "One", total=4)
    registry.begin(progress, "s2", "Two", total=4)
    registry.update(progress, "s1", done=1)
    state = registry.state("s1")
    row = progress.tasks[state.row_id]
    assert "time_mode" not in row.fields
    assert MixedValueColumn().render(row).plain == "25%"
    assert MixedTimeColumn().render(row).plain == "1/4"


def test_single_live_scope_shows_no_eta():
    from infra.progress_scope import MixedValueColumn

    registry, progress, clock = _rig(4)
    registry.update(progress, "s1", done=1)
    state = registry.state("s1")
    row = progress.tasks[state.row_id]
    assert "time_mode" not in row.fields
    assert MixedValueColumn().render(row).plain == "25%"
    assert MixedTimeColumn().render(row).plain == "1/4"


def test_other_scope_finishing_keeps_percent_and_counter():
    from infra.progress_scope import MixedValueColumn

    clock = _Clock()
    registry = ScopeRegistry(clock=clock)
    progress = Progress(get_time=clock)
    registry.begin(progress, "s1", "One", total=4)
    registry.begin(progress, "s2", "Two", total=4)
    registry.update(progress, "s1", done=1)
    registry.end(progress, "s2", phase="done")
    state = registry.state("s1")
    row = progress.tasks[state.row_id]
    assert MixedValueColumn().render(row).plain == "25%"
    assert MixedTimeColumn().render(row).plain == "1/4"


def test_scanning_scope_has_eta_without_active_files():
    state = ScopeState(
        id="s",
        label="x",
        ordinal=1,
        color="red",
        total=10,
        phase="scanning",
    )
    state.done = 3
    state.done_at = [0.0, 10.0, 20.0]
    assert state.eta_seconds(now=20.0) == 70.0


def test_unknown_total_keeps_placeholders():
    from rich.progress import Progress

    from infra.progress_scope import MixedValueColumn

    progress = Progress()
    row = progress.add_task("One", total=None, kind="task")
    task = progress.tasks[row]
    assert MixedValueColumn().render(task).plain == "…"
    assert MixedTimeColumn().render(task).plain == "…"


def test_scope_percent_shares_the_counter_colour():
    from infra import themes as theme
    from infra.progress_scope import MixedValueColumn

    registry, progress, _clock = _rig(4)
    registry.update(progress, "s1", done=1)
    row = progress.tasks[registry.state("s1").row_id]
    assert (
        MixedValueColumn().render(row).spans[0].style
        == theme.TASK_BAR_ACTIVE_STYLE
    )
    assert (
        MixedTimeColumn().render(row).spans[0].style
        == theme.TASK_BAR_ACTIVE_STYLE
    )
    registry.update(progress, "s1", done=4)
    registry.end(progress, "s1", phase="done")
    done_row = progress.tasks[registry.state("s1").row_id]
    assert done_row.finished
    assert (
        MixedValueColumn().render(done_row).spans[0].style
        == theme.TASK_BAR_FINISHED_STYLE
    )
    assert (
        MixedTimeColumn().render(done_row).spans[0].style
        == theme.TASK_BAR_FINISHED_STYLE
    )
