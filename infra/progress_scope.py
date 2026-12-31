"""Task-scope state and mixed task/file columns for the downloads panel.

A scope is one server task: an album, a playlist, an artist catalog or a
single file.  Scope rows are group headers rendered by the same Progress
widget as file rows; the leading marker column colours both.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Callable

from rich.progress import (
    Progress,
    ProgressColumn,
    TaskProgressColumn,
    TextColumn,
)
from rich.table import Column
from rich.text import Text

from infra import themes as theme
from infra.console_text import fit_display
from infra.rich_widgets import (
    PausedSpinnerColumn,
    StyledBarColumn,
    StyledTimeRemainingColumn,
)

_HEADER_MIN_ITEMS = 3
_DEFAULT_ROW_BUDGET = 10
# Safety cap only: the description column ellipsises to its real
# width (ratio=1, overflow="ellipsis"), so a tight cap just
# chops readable names.
_LABEL_CAP = 200
_FINISHED_PHASES = ("done", "failed", "cancelled")

_ETA_WINDOW = 5
_ETA_RATE_WINDOW = 12.0
_ETA_MIN_ELAPSED = 3.0
_ETA_MIN_SAMPLE_SPAN = 2.0
_ETA_MIN_UNITS = 0.05
_ETA_STALL_SECONDS = 4.0
_ETA_SAMPLE_MAX = 120


def _median(values: list[float]) -> float:
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / 2


class TaskMarkerColumn(ProgressColumn):
    """Task ordinal cell; fixed width so `[10]` cannot shift rows."""

    def __init__(self) -> None:
        super().__init__(
            table_column=Column(
                min_width=4,
                max_width=4,
                no_wrap=True,
                justify="right",
                style=theme.PANEL_BG_STYLE,
            )
        )

    def render(self, task) -> Text:
        marker = task.fields.get("marker")
        if isinstance(marker, Text):
            return marker
        return Text("")


class MixedDescriptionColumn(TextColumn):
    """File title, or a bold scope header with a failed badge."""

    def render(self, task) -> Text:
        kind = task.fields.get("kind")
        if kind in ("summary", "files-more"):
            return Text(task.description, style=theme.TEXT_DIM_STYLE)
        if kind != "task":
            return super().render(task)
        text = Text(
            f"▸ {task.description}",
            style=f"bold {theme.TEXT_COLUMN_STYLE}",
        )
        failed = int(task.fields.get("failed") or 0)
        if failed:
            text.append(
                f" · {failed} failed",
                style=theme.COUNTER_FAILED_STYLE,
            )
        return text


class MixedBarColumn(StyledBarColumn):
    """Themed bar: BLUE for scopes, RED for failed file rows."""

    def _render_with(self, task, complete: str, finished: str):
        old_complete = self.complete_style
        old_finished = self.finished_style
        self.complete_style = complete
        self.finished_style = finished
        try:
            return super().render(task)
        finally:
            self.complete_style = old_complete
            self.finished_style = old_finished

    def render(self, task):
        if task.fields.get("kind") in (
            "task",
            "summary",
            "files-more",
        ):
            return self._render_with(
                task,
                theme.TASK_BAR_ACTIVE_STYLE,
                theme.TASK_BAR_FINISHED_STYLE,
            )
        if task.fields.get("outcome") in ("failed", "cancelled"):
            return self._render_with(
                task,
                theme.TASK_FAILED_STYLE,
                theme.TASK_FAILED_STYLE,
            )
        return super().render(task)


class MixedSpinnerColumn(PausedSpinnerColumn):
    """Spinner only where a download holds a slot."""

    def render(self, task) -> Text:
        kind = task.fields.get("kind")
        if kind in ("summary", "files-more"):
            return Text(" ", style=theme.PANEL_BG_STYLE)
        if kind == "task" and not task.fields.get("active"):
            return Text(" ", style=theme.PANEL_BG_STYLE)
        return super().render(task)


class MixedValueColumn(TaskProgressColumn):
    """`%` for every row; an unknown total shows a placeholder."""

    def render(self, task) -> Text:
        if task.fields.get("kind") in (
            "task",
            "summary",
            "files-more",
        ):
            if task.total is None:
                return Text(
                    "…", style=theme.TASK_BAR_ACTIVE_STYLE
                )
            percent = (
                100.0 * float(task.completed or 0.0)
                / float(task.total)
            )
            percent = max(0.0, min(100.0, percent))
            text = Text(
                f"{int(round(percent))}%", no_wrap=True
            )
            text.stylize(
                theme.TASK_BAR_FINISHED_STYLE
                if task.finished
                else theme.TASK_BAR_ACTIVE_STYLE
            )
            return text
        text = super().render(task)
        outcome = task.fields.get("outcome")
        if outcome == "failed":
            text.stylize(theme.TASK_FAILED_STYLE)
        elif outcome == "cancelled":
            text.stylize(theme.TASK_CANCELLED_STYLE)
        else:
            text.stylize(
                theme.PROGRESS_FINISHED_STYLE
                if task.finished
                else theme.PROGRESS_ACTIVE_STYLE
            )
        return text


class MixedTimeColumn(StyledTimeRemainingColumn):
    """Timer for file rows, `done/total` counter for scope rows."""

    def render(self, task) -> Text:
        if task.fields.get("outcome") in ("failed", "cancelled"):
            return Text(
                "-:--:--", style=theme.TASK_FAILED_STYLE
            )
        if task.fields.get("kind") == "files-more":
            count = int(task.total or 0)
            word = "file" if count == 1 else "files"
            return Text(
                f"{count} {word}",
                style=theme.TASK_BAR_ACTIVE_STYLE,
                no_wrap=True,
            )
        if task.fields.get("kind") not in ("task", "summary"):
            return super().render(task)
        return self._render_counter(task)

    @staticmethod
    def _render_counter(task) -> Text:
        """`done/total` counter; an unknown total shows a placeholder."""
        if task.total is None:
            return Text("…", style=theme.TASK_BAR_ACTIVE_STYLE)
        done_value = task.fields.get("done")
        done = (
            int(done_value)
            if done_value is not None
            else int(task.completed or 0)
        )
        text = Text(f"{done}/{int(task.total)}", no_wrap=True)
        text.stylize(
            theme.TASK_BAR_FINISHED_STYLE
            if task.finished
            else theme.TASK_BAR_ACTIVE_STYLE
        )
        return text


def build_scoped_columns() -> list[ProgressColumn]:
    """Columns for the mixed task/file Progress widget."""
    return [
        TaskMarkerColumn(),
        MixedDescriptionColumn(
            "[progress.description]{task.description}",
            style=theme.TEXT_COLUMN_STYLE,
            table_column=Column(
                min_width=18,
                ratio=1,
                no_wrap=True,
                overflow="ellipsis",
                style=theme.PANEL_BG_STYLE,
            ),
        ),
        TextColumn(" │ ", style=theme.SEPARATOR_STYLE),
        MixedSpinnerColumn(
            spinner_name="line",
            style=theme.SPINNER_STYLE,
            finished_text=" ",
            table_column=Column(
                min_width=1,
                max_width=1,
                no_wrap=True,
                style=theme.PANEL_BG_STYLE,
            ),
        ),
        MixedBarColumn(
            table_column=Column(
                ratio=1,
                no_wrap=True,
                style=theme.PANEL_BG_STYLE,
            ),
        ),
        MixedValueColumn(
            table_column=Column(
                min_width=4,
                max_width=4,
                no_wrap=True,
                justify="right",
                style=theme.PANEL_BG_STYLE,
            )
        ),
        MixedTimeColumn(
            table_column=Column(
                min_width=9,
                max_width=9,
                no_wrap=True,
                justify="right",
                style=theme.PANEL_BG_STYLE,
            )
        ),
    ]


@dataclass
class ScopeState:
    """Display state of one server task."""

    id: str
    label: str
    ordinal: int
    color: str
    phase: str = "downloading"
    total: int | None = None
    done: int = 0
    failed: int = 0
    active: int = 0
    row_id: int | None = None
    header_visible: bool = False
    dismissed: bool = False
    retired: bool = False
    done_at: list[float] = field(default_factory=list)
    durations: list[float] = field(default_factory=list)
    active_pct: dict[str, float] = field(default_factory=dict)
    samples: list[tuple[float, float]] = field(
        default_factory=list
    )
    started_at: float | None = None
    last_units: float = 0.0
    last_move_at: float | None = None
    eta: float | None = None

    def marker(self, *, header: bool) -> Text:
        style = f"bold {self.color}" if header else self.color
        return Text(f"[{self.ordinal}]", style=style)

    def note_done(self, previous: int, now: float) -> None:
        """Record a completion timestamp for the ETA window."""
        if self.total is None or self.done <= previous:
            return
        self.done_at.append(now)
        keep = _ETA_WINDOW + 1
        if len(self.done_at) > keep:
            del self.done_at[: len(self.done_at) - keep]

    def note_duration(self, seconds: float) -> None:
        """Record a per-item wall duration for the ETA window."""
        if seconds <= 0:
            return
        self.durations.append(seconds)
        if len(self.durations) > _ETA_WINDOW:
            del self.durations[: len(self.durations) - _ETA_WINDOW]

    def prune_active(self, live: set[str]) -> None:
        """Drop active percentages for files no longer in flight."""
        for task_id in list(self.active_pct):
            if task_id not in live:
                del self.active_pct[task_id]

    def progress_units(self) -> float:
        """Fractional item count: done plus in-flight percent."""
        if self.total is None:
            return 0.0
        active = sum(self.active_pct.values()) / 100.0
        return min(float(self.total), self.done + active)

    def note_progress(self, now: float, units: float) -> None:
        """Append an aggregate-progress sample for the rate window."""
        if self.started_at is None:
            self.started_at = now
        if units > self.last_units + 0.005:
            self.last_units = units
            self.last_move_at = now
        self.samples.append((now, units))
        cutoff = now - _ETA_RATE_WINDOW
        while len(self.samples) > 2 and self.samples[0][0] < cutoff:
            del self.samples[0]
        if len(self.samples) > _ETA_SAMPLE_MAX:
            del self.samples[: len(self.samples) - _ETA_SAMPLE_MAX]

    def eta_seconds(
        self, concurrency: int = 1, now: float | None = None
    ) -> float | None:
        """Remaining time from measured progress; None while waiting.

        ``concurrency`` is kept for the caller contract and is not
        used: a scope's share of the gate limit is unknown, so no
        estimate may divide by it. Order: rate model, then the
        completion-interval model, then no ETA at all.
        """
        if self.total is None or self.total <= 0:
            return None
        remaining_units = max(
            0.0, self.total - self.progress_units()
        )
        if remaining_units <= 0:
            return 0.0
        if self.active == 0 and self.phase != "scanning":
            return None
        rate_eta = self._rate_eta(remaining_units, now)
        if rate_eta is not None:
            return rate_eta
        return self._interval_eta(max(0, self.total - self.done))

    def _stall_seconds(self) -> float:
        """Stall guard tied to the observed rhythm, not a fixed limit."""
        intervals = self._intervals()
        if not intervals:
            return _ETA_STALL_SECONDS
        return max(_ETA_STALL_SECONDS, 2.0 * _median(intervals))

    def _rate_eta(
        self, remaining_units: float, now: float | None
    ) -> float | None:
        """ETA from the aggregate progress rate, with a stall guard."""
        if len(self.samples) < 2 or self.started_at is None:
            return None
        current = (
            now if now is not None else self.samples[-1][0]
        )
        if current - self.started_at < _ETA_MIN_ELAPSED:
            return None
        if (
            self.last_move_at is None
            or current - self.last_move_at >= self._stall_seconds()
        ):
            return None
        first_at, first_units = self.samples[0]
        last_at, last_units = self.samples[-1]
        span = last_at - first_at
        moved = last_units - first_units
        if span < _ETA_MIN_SAMPLE_SPAN or moved < _ETA_MIN_UNITS:
            return None
        rate = moved / span
        if rate <= 0:
            return None
        return remaining_units / rate

    def _intervals(self) -> list[float]:
        """Completion intervals between consecutive finished items."""
        return [
            later - earlier
            for earlier, later in zip(
                self.done_at, self.done_at[1:]
            )
            if later > earlier
        ]

    def _interval_eta(self, remaining: int) -> float | None:
        """Measured fallback: median completion interval times left."""
        intervals = self._intervals()
        if not intervals:
            return None
        return _median(intervals) * remaining


class ScopeRegistry:
    """Owns scope state; the reporter owns the Progress widget."""

    def __init__(
        self,
        clock: Callable[[], float] = time.monotonic,
        concurrency: Callable[[], int] | None = None,
        row_budget: int = _DEFAULT_ROW_BUDGET,
    ) -> None:
        self._clock = clock
        self._concurrency = concurrency or (lambda: 1)
        self._row_budget = max(1, int(row_budget))
        self._scopes: dict[str, ScopeState] = {}
        self._file_scope: dict[str, str] = {}
        self._file_outcome: dict[str, str] = {}
        self._summary_row_id: int | None = None
        self._next_ordinal = 0

    def set_concurrency_provider(
        self, provider: Callable[[], int]
    ) -> None:
        """Replace the parallelism source used by scope ETA."""
        self._concurrency = provider

    def set_row_budget(self, row_budget: int) -> None:
        """Adopt the header budget; the header window follows.

        One row is legal: it leaves only the `+ N tasks` summary.
        """
        self._row_budget = max(1, int(row_budget))

    def task_count(self) -> int:
        return len(self._scopes)

    def active_task_count(self) -> int:
        """Scopes still in flight; finished ones do not smear the ETA."""
        return sum(
            1
            for state in self._scopes.values()
            if not state.dismissed
            and not state.retired
            and state.phase not in _FINISHED_PHASES
        )

    def visible_rows(self) -> int:
        return sum(
            1
            for state in self._scopes.values()
            if state.header_visible
        )

    def occupied_rows(self) -> int:
        """Panel rows already spent: visible headers plus the summary."""
        return self.visible_rows() + (
            1 if self._summary_row_id is not None else 0
        )

    def projected_rows(self, row_budget: int) -> int:
        """Rows the scope block would take with this budget."""
        return min(len(self._eligible()), max(1, int(row_budget)))

    def hidden_summary(self) -> tuple[int, int, int]:
        """Count, declared items and failures of the hidden tasks."""
        hidden = self._window()[1]
        return (
            len(hidden),
            sum((state.total or 0) for state in hidden),
            sum(state.failed for state in hidden),
        )

    def _eligible(self) -> list[ScopeState]:
        """Scopes that want a header row, in window order."""
        states = [
            state
            for state in self._scopes.values()
            if not state.dismissed
            and not state.retired
            and self._wants_header(state)
        ]
        return sorted(
            states,
            key=lambda item: (
                item.phase in _FINISHED_PHASES,
                item.ordinal,
            ),
        )

    @staticmethod
    def _wants_header(state: ScopeState) -> bool:
        return (
            state.total is None
            or state.total >= _HEADER_MIN_ITEMS
            or state.phase in ("failed", "cancelled")
            or state.phase == "scanning"
        )

    def _header_cap(self) -> int:
        """Panel rows the scope block may take, summary included.

        The reporter reserves the file rows first and hands the
        rest to the scope block, so a task no longer collapses
        into the summary while rows sit unused.
        """
        return max(1, self._row_budget)

    def _window(
        self,
    ) -> tuple[list[ScopeState], list[ScopeState]]:
        """Split eligible scopes into visible headers and hidden ones."""
        eligible = self._eligible()
        cap = self._header_cap()
        if cap <= 0:
            return [], []
        if len(eligible) <= cap:
            return eligible, []
        head = cap - 1
        if head <= 0:
            return [], eligible
        return eligible[:head], eligible[head:]

    def state(self, scope_id: str) -> ScopeState | None:
        return self._scopes.get(scope_id)

    def for_file(self, task_id: str) -> str | None:
        return self._file_scope.get(task_id)

    def begin(
        self,
        progress: Progress,
        scope_id: str,
        label: str,
        total: int | None = None,
        phase: str = "downloading",
    ) -> None:
        state = self._scopes.get(scope_id)
        # A retired scope id is reopened as a fresh attempt: its row
        # is gone and no update may reach the dead state.
        if state is not None and (state.dismissed or state.retired):
            state = None
        if state is None:
            self._next_ordinal += 1
            state = ScopeState(
                id=scope_id,
                label=fit_display(label, _LABEL_CAP),
                ordinal=self._next_ordinal,
                color=theme.TASK_MARKER_STYLES[
                    (self._next_ordinal - 1)
                    % len(theme.TASK_MARKER_STYLES)
                ],
                total=total,
                phase=phase,
            )
            self._scopes[scope_id] = state
        else:
            if label:
                state.label = fit_display(label, _LABEL_CAP)
            if total is not None:
                state.total = total
            state.phase = phase
        self._sync(progress, state)

    def update(
        self,
        progress: Progress,
        scope_id: str,
        *,
        label: str | None = None,
        total: int | None = None,
        done: int | None = None,
        failed: int | None = None,
        phase: str | None = None,
    ) -> None:
        state = self._scopes.get(scope_id)
        if state is None:
            return
        if label:
            state.label = fit_display(label, _LABEL_CAP)
        if total is not None:
            state.total = total
        if done is not None:
            previous = state.done
            state.done = max(0, int(done))
            if state.total is not None:
                state.done = min(state.done, state.total)
            state.note_done(previous, self._clock())
            if state.done > previous:
                state.prune_active(set(self._file_scope))
        if failed is not None:
            state.failed = max(0, int(failed))
        if phase is not None:
            state.phase = phase
        self._sync(progress, state)

    def end(
        self,
        progress: Progress,
        scope_id: str,
        *,
        failed: int | None = None,
        phase: str = "done",
    ) -> None:
        state = self._scopes.get(scope_id)
        if state is None:
            return
        if failed is not None:
            state.failed = max(0, int(failed))
        state.phase = phase
        state.active_pct.clear()
        self._sync(progress, state)

    def retire_finished(self, progress: Progress) -> int:
        """Drop every finished scope row; returns how many were retired.

        A new attempt replaces the picture on screen: finished headers
        leave the panel and stop feeding hidden_summary, while running
        scopes are untouched.
        """
        retired = 0
        for state in self._scopes.values():
            if state.phase not in ("done", "failed", "cancelled"):
                continue
            if state.row_id is not None:
                progress.remove_task(state.row_id)
                state.row_id = None
            state.header_visible = False
            state.dismissed = True
            state.retired = True
            retired += 1
        if retired:
            self._apply_window(progress)
        return retired

    def register_file(
        self,
        progress: Progress,
        task_id: str,
        scope_id: str | None,
    ) -> tuple[Text, str | None]:
        self._file_outcome[task_id] = "done"
        if task_id in self._file_scope:
            scope_id = self._file_scope[task_id]
        state = self._scopes.get(scope_id) if scope_id else None
        if state is None:
            self._file_scope.pop(task_id, None)
            return Text(""), None
        if task_id not in self._file_scope:
            self._file_scope[task_id] = state.id
            state.active += 1
        state.active_pct[task_id] = 0.0
        self._sync(progress, state)
        return state.marker(header=False), state.id

    def update_file_progress(
        self,
        progress: Progress,
        task_id: str,
        percent: float,
    ) -> None:
        """Feed a file's download percent into its scope aggregate."""
        scope_id = self._file_scope.get(task_id)
        state = self._scopes.get(scope_id) if scope_id else None
        if state is None:
            return
        capped = max(0.0, min(99.0, percent))
        state.active_pct[task_id] = capped
        self._sync(progress, state)

    def finish_file(
        self,
        progress: Progress,
        task_id: str,
        outcome: str,
        *,
        duration: float | None = None,
    ) -> None:
        self._file_outcome[task_id] = outcome
        scope_id = self._file_scope.pop(task_id, None)
        if scope_id is None:
            return
        state = self._scopes.get(scope_id)
        if state is None:
            return
        state.active = max(0, state.active - 1)
        if outcome == "done":
            state.active_pct[task_id] = max(
                state.active_pct.get(task_id, 0.0), 99.0
            )
            if duration is not None:
                state.note_duration(duration)
        else:
            state.active_pct.pop(task_id, None)
        self._sync(progress, state)

    def restore_file(
        self,
        progress: Progress,
        task_id: str,
        row_id: int,
    ) -> None:
        scope_id = self._file_scope.get(task_id)
        state = self._scopes.get(scope_id) if scope_id else None
        marker = state.marker(header=False) if state else Text("")
        progress.update(
            row_id,
            kind="file",
            marker=marker,
            scope_id=scope_id,
            outcome=self._file_outcome.get(task_id, "done"),
        )

    def rebuild(self, progress: Progress) -> None:
        self._summary_row_id = None
        for state in self._scopes.values():
            state.row_id = None
            state.header_visible = False
        ordered = sorted(
            self._scopes.values(),
            key=lambda item: (
                item.phase in ("done", "failed", "cancelled"),
                item.ordinal,
            ),
        )
        for state in ordered:
            self._sync(progress, state)

    def refresh_window(self, progress: Progress) -> None:
        """Re-apply the header window after the budget changed."""
        self._apply_window(progress)

    def set_paused(self, progress: Progress, paused: bool) -> None:
        for state in self._scopes.values():
            if state.row_id is None or not state.header_visible:
                continue
            if state.phase in ("downloading", "retrying"):
                progress.update(
                    state.row_id, paused=paused
                )
            else:
                progress.update(state.row_id, paused=False)
        if self._summary_row_id is not None:
            progress.update(self._summary_row_id, paused=paused)

    @staticmethod
    def _summary_label(hidden: list[ScopeState]) -> str:
        """`+ N tasks` / `+ N tasks · K failed item(s)` summary label."""
        count = len(hidden)
        failed = sum(state.failed for state in hidden)
        word = "task" if count == 1 else "tasks"
        label = f"+ {count} {word}"
        if failed:
            item_word = "item" if failed == 1 else "items"
            label += f" · {failed} failed {item_word}"
        return fit_display(label, _LABEL_CAP)

    def _sync(self, progress: Progress, state: ScopeState) -> None:
        if state.dismissed:
            return
        now = self._clock()
        state.note_progress(now, state.progress_units())
        state.eta = state.eta_seconds(self._concurrency(), now)
        self._apply_window(progress)

    def _apply_window(self, progress: Progress) -> None:
        """Own the row budget: headers, then the summary, then files."""
        visible, hidden = self._window()
        visible_ids = {state.id for state in visible}
        changed = False
        for state in self._scopes.values():
            if state.header_visible and state.id not in visible_ids:
                self._drop_header(progress, state)
                changed = True
        for state in visible:
            if state.row_id is None:
                state.row_id = progress.add_task(
                    state.label,
                    total=state.total,
                    completed=state.progress_units(),
                    done=state.done,
                    kind="task",
                    marker=state.marker(header=True),
                    active=state.active,
                    failed=state.failed,
                    phase=state.phase,
                )
                state.header_visible = True
                changed = True
            else:
                progress.update(
                    state.row_id,
                    description=state.label,
                    total=state.total,
                    completed=state.progress_units(),
                    done=state.done,
                    active=state.active,
                    failed=state.failed,
                    phase=state.phase,
                )
        if changed and self._summary_row_id is not None:
            # A header added after the summary would push it up
            # the list: rebuild it so `+ N tasks` stays last.
            progress.remove_task(self._summary_row_id)
            self._summary_row_id = None
        self._update_summary_row(progress, hidden)

    def _drop_header(
        self, progress: Progress, state: ScopeState
    ) -> None:
        """Remove a header row without retiring its scope."""
        if state.row_id is not None:
            progress.remove_task(state.row_id)
            state.row_id = None
        state.header_visible = False

    def _summary_has_total(self, progress: Progress) -> bool:
        """True while the summary row carries a known aggregate total."""
        for task in progress.tasks:
            if task.id == self._summary_row_id:
                return task.total is not None
        return False

    def _update_summary_row(
        self, progress: Progress, hidden: list[ScopeState]
    ) -> None:
        """Render the reserved summary row, or drop it when none hides."""
        if not hidden:
            if self._summary_row_id is not None:
                progress.remove_task(self._summary_row_id)
                self._summary_row_id = None
            return
        failed = sum(state.failed for state in hidden)
        done = sum(state.done for state in hidden)
        completed = sum(state.progress_units() for state in hidden)
        known = [
            state.total
            for state in hidden
            if state.total is not None
        ]
        total = sum(known) if len(known) == len(hidden) else None
        fields = dict(
            kind="summary",
            marker=Text(""),
            done=done,
            failed=failed,
            active=sum(state.active for state in hidden),
            phase="summary",
        )
        label = self._summary_label(hidden)
        if self._summary_row_id is not None and (
            total is None and self._summary_has_total(progress)
        ):
            # Progress.update() reads total=None as "leave unchanged",
            # so a known aggregate cannot be cleared in place: the row
            # is rebuilt once, when the hidden set loses its totals.
            progress.remove_task(self._summary_row_id)
            self._summary_row_id = None
        if self._summary_row_id is None:
            self._summary_row_id = progress.add_task(
                label, total=total, completed=completed, **fields
            )
            return
        progress.update(
            self._summary_row_id,
            description=label,
            total=total,
            completed=completed,
            **fields,
        )
