"""Terminal progress reporters: NullReporter and the two-panel RichReporter with scoped rows and hotkeys."""

from __future__ import annotations

import logging
import re
import unicodedata
import threading
import time
from collections import deque
from collections.abc import Callable, Sequence
from queue import Empty, Queue
from typing import NamedTuple

from rich.console import Console, Group
from rich.layout import Layout
from rich.live import Live
from rich.padding import Padding
from rich.panel import Panel
from rich.progress import Progress, TextColumn
from rich.table import Column, Table
from rich.text import Text

from core.interfaces import IProgressReporter
from infra import themes as theme
from infra.console_text import display_text, fit_display
from infra.progress_scope import (
    ScopeRegistry,
    build_scoped_columns,
)
from infra.rich_widgets import (
    PausedSpinnerColumn as _PausedSpinnerColumn,
    StyledBarColumn as _StyledBarColumn,
    StyledTaskProgressColumn as _StyledTaskProgressColumn,
    StyledTimeRemainingColumn as _StyledTimeRemainingColumn,
)
from infra.riptheca_logging import CONSOLE_LOGGER_NAME, get_logger
from infra.version import APP_NAME
from infra.windows_notify import (
    flash_taskbar,
    play_attention_sound,
    play_success_sound,
    set_console_title,
    stop_flashing,
)

try:  # pragma: no cover - Windows-only
    import msvcrt as _msvcrt
except ImportError:  # pragma: no cover - non-Windows
    _msvcrt = None

MIN_BLOCK_LINES = 5
_MIN_PANEL = 5
MIN_VISIBLE_TASKS = 5
_TASKS_VISIBLE = 10
# Styles are read dynamically via theme.X (BP26) — no module-level aliases.
RESIZE_CHECK_INTERVAL = 1.0
_FINISHED_TTL_SECONDS = 6.0
_FILE_PCT_CEIL = 99.0
# Guard only: the description column ellipsises to its real width.
_TITLE_CAP = 200
_FOOTER_HEIGHT = 1
_FOOTER_MIN_HEIGHT = 20
_PAUSED_BADGE = "PAUSED"
_SCAN_BADGE = "SCANNING"
_HINT_TRUNCATION = "…"
_PAUSED_TITLE = f"{APP_NAME} - Paused"
_BLINK_INTERVAL = 0.5
_FKEY_PREFIXES = {b"\x00", b"\xe0"}
_FKEY_SCANCODES = {
    0x3C: "f2",
    0x3D: "f3",
    0x3E: "f4",
    0x3F: "f5",
    0x40: "f6",
    0x41: "f7",
    0x44: "f10",
}
_PROMPT_TOKENS = frozenset(
    {"enter", "esc", "ctrl-c"}
)

# Diagnostics only: the row budget is the suspect behind rows that never
# leave the "fetching" pulse. Written at DEBUG, i.e. only with debug=true.
_logger = get_logger("progress")


def _format_countdown(seconds: float) -> str:
    """hh:mm:ss countdown for the cooldown badge."""
    total = max(0, int(seconds))
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


class _InfoLine(NamedTuple):
    style: str
    prefix: str
    message: str | Text


class _Hotkey(NamedTuple):
    key: str
    hint: str
    callback: Callable[[], None]
    priority: int
    alert: bool = False
    dim: bool = False


class NullReporter(IProgressReporter):
    """Progress reporter that discards every event."""

    def start_task(
        self, task_id: str, title: str,
        *, scope_id: str | None = None,
    ) -> None:
        pass

    def update_task(self, task_id: str, percent: float) -> None:
        pass

    def finish_task(
        self, task_id: str, *, outcome: str = "done",
    ) -> None:
        pass

    def log(
        self,
        level: str,
        message: str,
        style: str | None = None,
    ) -> None:
        pass

    def ask_yn(
        self,
        question: str,
        shutdown_event,
        default: bool = False,
        hint: str | None = None,
        ack: str | None = None,
    ) -> bool:
        return False


class RichReporter(IProgressReporter):
    """Two-panel Rich reporter: info log on top, download progress below."""

    def __init__(
        self,
        console: Console | None = None,
        initial_info: (
            Sequence[tuple[str, str] | str | Text] | None
        ) = None,
    ) -> None:
        self._console = console if console is not None else Console()
        self._lock = threading.RLock()
        self._started = False
        self._paused_since: float | None = None
        self._paused_seconds = 0.0
        self._tasks: dict[str, int] = {}
        self._task_states: dict[str, str] = {}
        self._task_titles: dict[str, str] = {}
        self._task_progress: dict[str, float] = {}
        self._task_outcome: dict[str, str] = {}
        self._task_finished_at: dict[str, float] = {}
        self._task_started_at: dict[str, float] = {}
        self._lane_rows: list[int] = []
        self._lane_owner: dict[int, str] = {}
        self._overflow_row: int | None = None
        self._concurrency: Callable[[], int] = lambda: 1
        self._scopes = ScopeRegistry(
            clock=self._clock, row_budget=_TASKS_VISIBLE
        )
        maxlen = self._max_lines()
        self._info_lines: deque[_InfoLine] = deque(maxlen=maxlen)
        if initial_info:
            for entry in initial_info:
                if isinstance(entry, Text):
                    self._info_lines.append(_InfoLine("", "", entry))
                elif isinstance(entry, tuple):
                    style_spec, message = entry
                    self._info_lines.append(
                        _InfoLine(style_spec, "", message)
                    )
                else:
                    self._info_lines.append(
                        _InfoLine(
                            theme.LOG_LEVEL_STYLES["info"], "", entry
                        )
                    )
        self._last_height: int = self._console.height or 24
        self._last_width: int = self._console.width or 80
        self._last_resize_check: float = time.monotonic()
        self._console_logger = logging.getLogger(CONSOLE_LOGGER_NAME)
        self._cursor_stop: threading.Event | None = None
        self._cursor_thread: threading.Thread | None = None
        self._planned_stats: int = 0
        self._completed_stats: int = 0
        self._failed_stats: int = 0
        self._active_stats: int | None = None
        self._window_title_last: str = ""
        self._title_override: str | None = None
        self._placeholder_text: Text = Text("")
        self._hotkeys: dict[str, _Hotkey] = {}
        self._prompt_queue: Queue[str] = Queue()
        self._listener_lock = threading.Lock()
        self._listener_stop: threading.Event | None = None
        self._listener_thread: threading.Thread | None = None
        self._listener_active = False
        self._paused = False
        self._scanning = False
        self._pause_deadline: float | None = None
        self._footer_status = ""
        self._blink_on = True
        self._blink_last = 0.0
        self._build_components()

    def set_concurrency_provider(
        self, provider: Callable[[], int]
    ) -> None:
        """Forward the live download limit to the scope ETA."""
        with self._lock:
            self._concurrency = provider
            self._scopes.set_concurrency_provider(provider)

    def _footer_visible(self) -> bool:
        height = self._console.height or 24
        return height >= _FOOTER_MIN_HEIGHT

    def _panel_bounds(self) -> tuple[int, int]:
        """(cap, content rows) the window grants the progress panel."""
        height = self._console.height or 24
        footer = _FOOTER_HEIGHT if self._footer_visible() else 0
        cap = max(
            _MIN_PANEL,
            min(height // 2, height - footer - MIN_BLOCK_LINES - 2),
        )
        return cap, max(1, cap - 2)

    def _layout_plan(self) -> tuple[int, int, int]:
        """(panel height, header budget, lane capacity) for content."""
        cap, rows = self._panel_bounds()
        pending = len(self._task_states)
        live = len(self._tasks)
        overflow = 1 if pending > live else 0
        drawn = live + overflow
        # Task rows keep a floor: at a short window the download
        # budget would otherwise swallow every header. One slot
        # stays for `+ N more`, so the block never overflows.
        keep_tasks = min(MIN_VISIBLE_TASKS, max(1, rows - 1))
        slots = max(1, rows - keep_tasks)
        # Window-only pool: rows are never removed from the widget,
        # so ids stay list indices and `+ N more` can be created
        # once, after the last lane. One slot is always kept for
        # it, so the block never overflows the panel.
        lanes = max(1, slots - 1)
        # Reserve file rows for the whole download budget: the live
        # count flaps with every finished file and would otherwise
        # collapse and restore headers, making `+ N tasks` blink.
        reserved = min(self._concurrency(), slots) if pending else 0
        files = min(max(drawn, reserved), slots)
        header_budget = max(keep_tasks, rows - files)
        headers = self._scopes.projected_rows(header_budget)
        panel = max(_MIN_PANEL, min(headers + drawn + 2, cap))
        return panel, header_budget, lanes

    def _lane_capacity(self) -> int:
        return self._layout_plan()[2]

    def _panel_size(self) -> int:
        """Progress panel height: its content, capped by the window."""
        return self._layout_plan()[0]

    def _max_lines(self) -> int:
        height = self._console.height or 24
        footer = _FOOTER_HEIGHT if self._footer_visible() else 0
        return max(
            MIN_BLOCK_LINES,
            height - self._panel_size() - footer - 2,
        )

    def _max_tasks(self) -> int:
        """Content rows the panel may hold, headers included."""
        return self._panel_bounds()[1]

    def _ensure_lanes(self) -> None:
        """Permanent hidden rows: file lanes plus the overflow row."""
        capacity = self._lane_capacity()
        while len(self._lane_rows) < capacity:
            self._lane_rows.append(
                self._progress.add_task("", visible=False)
            )
        if self._overflow_row is None:
            self._overflow_row = self._progress.add_task(
                "", visible=False
            )

    def _refresh_overflow(self) -> None:
        """Show `+ N more` when live downloads outnumber the lanes."""
        if self._overflow_row is None:
            return
        extra = [
            task_id
            for task_id in self._task_states
            if task_id not in self._tasks
        ]
        if not extra:
            self._progress.update(self._overflow_row, visible=False)
            return
        percent = sum(
            self._task_progress.get(task_id, 0.0)
            for task_id in extra
        )
        self._progress.update(
            self._overflow_row,
            description=f"+ {len(extra)} more",
            total=len(extra),
            completed=percent / 100.0,
            visible=True,
            kind="files-more",
            marker=Text(""),
        )

    def _free_lane(self) -> int | None:
        """Lowest free lane inside the current cap, or None."""
        self._ensure_lanes()
        limit = min(len(self._lane_rows), self._lane_capacity())
        for index in range(limit):
            if index not in self._lane_owner:
                return index
        return None

    def _seat_overflow_tasks(self) -> None:
        """Give a free lane to a task that missed one at start."""
        for task_id, state in list(self._task_states.items()):
            if task_id in self._tasks:
                continue
            lane = self._free_lane()
            if lane is None:
                return
            self._seat_row(task_id, state, lane)

    def _seat_row(self, task_id: str, state: str, lane: int) -> None:
        """Bind a pending task to a lane row and restore its look."""
        prog_id = self._lane_rows[lane]
        self._lane_owner[lane] = task_id
        title = self._task_titles.get(task_id, "task")
        scoped = self._scopes.for_file(task_id) is not None
        display = f"  {title}" if scoped else title
        completed = self._task_progress.get(task_id, 0.0)
        if state in ("waiting", "paused") or completed <= 0.0:
            self._progress.update(
                prog_id,
                description=display,
                total=None,
                completed=0,
                visible=True,
                paused=False,
            )
            self._reset_lane_row(prog_id)
        else:
            self._progress.update(
                prog_id,
                description=display,
                total=100,
                completed=completed,
                visible=True,
                paused=False,
            )
        self._tasks[task_id] = prog_id
        self._scopes.restore_file(
            self._progress, task_id, prog_id
        )
        self._task_states[task_id] = state

    def _release_lane(self, task_id: str) -> None:
        for index, owner in list(self._lane_owner.items()):
            if owner == task_id:
                del self._lane_owner[index]

    def _reset_lane_row(self, prog_id: int) -> None:
        """Return a pooled row to the fetching state.

        Rich reads ``update(total=None)`` as "keep" and clears
        ``finished_time`` only when the total changes, so a lane
        reused by the next download would keep the previous 100%
        total and look finished: blank spinner, dead bar.
        """
        row = self._progress.tasks[prog_id]
        row.total = None
        row.completed = 0
        row.finished_time = None
        row.finished_speed = None

    def _tick(self) -> None:
        """Lazy housekeeping: expire rows, then react to resizes."""
        self._expire_finished(time.monotonic())
        self._check_resize()

    def _drop_task(self, task_id: str) -> None:
        """Remove one file row and every dict that shadows it."""
        prog_id = self._tasks.pop(task_id, None)
        if prog_id is not None:
            self._release_lane(task_id)
            self._progress.update(prog_id, visible=False)
            # The row is gone: release the scope bookkeeping too, or
            # the scope keeps the file in flight forever.
            self._scopes.finish_file(
                self._scope_progress,
                task_id,
                self._task_outcome.get(task_id, "done"),
            )
        self._task_states.pop(task_id, None)
        self._task_titles.pop(task_id, None)
        self._task_progress.pop(task_id, None)
        self._task_outcome.pop(task_id, None)
        self._task_finished_at.pop(task_id, None)
        self._task_started_at.pop(task_id, None)

    def _eviction_order(self) -> list[str]:
        """Finished rows by eviction priority, then by age."""
        priority = {"done": 0, "cancelled": 1}
        finished = [
            task_id
            for task_id, state in self._task_states.items()
            if state == "finished"
        ]
        return sorted(
            finished,
            key=lambda task_id: (
                priority.get(
                    self._task_outcome.get(task_id, "done"), 2
                ),
                self._task_finished_at.get(task_id, 0.0),
            ),
        )

    def _expire_finished(self, now: float) -> None:
        """Drop `done` rows that outlived the visibility TTL."""
        for task_id in list(self._tasks):
            if self._task_states.get(task_id) != "finished":
                continue
            if self._task_outcome.get(task_id, "done") != "done":
                continue
            finished_at = self._task_finished_at.get(task_id, now)
            if now - finished_at >= _FINISHED_TTL_SECONDS:
                self._drop_task(task_id)

    def _render_info_text(self) -> Text:
        if not self._info_lines:
            return Text("Waiting for tasks...", style=theme.WAITING_STYLE)
        result = Text(no_wrap=True, overflow="ellipsis")
        for i, info in enumerate(self._info_lines):
            if i > 0:
                result.append("\n")
            if info.prefix:
                result.append(info.prefix, style=theme.TIMESTAMP_STYLE)
            # Network titles reach the panel as plain strings and are
            # folded here; prebuilt Text objects keep their own spans
            # and are never given an outer style (Rich rejects it).
            if isinstance(info.message, Text):
                result.append(info.message)
            elif info.style:
                result.append(display_text(info.message), style=info.style)
            else:
                result.append(display_text(info.message))
        return result

    def register_hotkey(
        self,
        key: str,
        hint: str,
        callback: Callable[[], None],
        *,
        priority: int = 100,
    ) -> None:
        """Register a hotkey; the footer renders hints in order."""
        with self._lock:
            self._hotkeys[key.lower()] = _Hotkey(
                key.lower(), hint, callback, priority
            )
            self._refresh_footer()

    def _footer_hints_text(self) -> Text:
        entries: list[_Hotkey | None] = [
            entry for entry in self._hotkeys.values() if entry.hint
        ]
        width = max(10, (self._console.width or 80) - 4)
        while entries and len(self._plain_hints(entries)) > width:
            candidates = [
                index
                for index, entry in enumerate(entries)
                if entry is not None
            ]
            if not candidates:
                break
            drop = max(
                candidates,
                key=lambda index: entries[index].priority,
            )
            entries[drop] = None
        if not any(entry is not None for entry in entries):
            return Text(no_wrap=True)
        text = Text(no_wrap=True)
        first = True
        gap_open = False
        for entry in entries:
            if entry is None:
                if gap_open:
                    continue
                if not first:
                    text.append("   ", style=theme.FOOTER_TEXT_STYLE)
                text.append(
                    _HINT_TRUNCATION,
                    style=theme.FOOTER_TEXT_STYLE_DIM,
                )
                first = False
                gap_open = True
                continue
            if not first:
                text.append("   ", style=theme.FOOTER_TEXT_STYLE)
            first = False
            gap_open = False
            token, _, label = entry.hint.partition(" ")
            if entry.alert:
                key_style = theme.FOOTER_KEY_STYLE_ALERT
                text_style = theme.FOOTER_TEXT_STYLE_ALERT
            elif entry.dim:
                key_style = theme.FOOTER_KEY_STYLE_DIM
                text_style = theme.FOOTER_TEXT_STYLE_DIM
            else:
                key_style = theme.FOOTER_KEY_STYLE
                text_style = theme.FOOTER_TEXT_STYLE
            text.append(token, style=key_style)
            if label:
                text.append(f" {label}", style=text_style)
        return text

    @staticmethod
    def _plain_hints(entries: Sequence[_Hotkey | None]) -> str:
        parts: list[str] = []
        for entry in entries:
            if entry is None:
                if not parts or parts[-1] != _HINT_TRUNCATION:
                    parts.append(_HINT_TRUNCATION)
                continue
            parts.append(entry.hint)
        return "   ".join(parts)

    def _footer_renderable(self) -> Table:
        # Background must sit on the columns: Table.style never reaches
        # cell content, so the strip would stay unpainted.
        table = Table.grid(expand=True, padding=(0, 2), pad_edge=True)
        table.add_column(ratio=1, style=theme.FOOTER_BG_STYLE)
        table.add_column(
            justify="right", style=theme.FOOTER_BG_STYLE
        )
        badge_style = theme.FOOTER_ALERT_STYLE
        if self._badge_text() and not self._blink_on:
            badge_style = theme.FOOTER_TEXT_STYLE_ALERT
        display = self._badge_display()
        badge = Text(display, style=badge_style)
        if display:
            # Text trims trailing spaces, so the reverse-mode air must be
            # painted by Padding: plain ASCII spaces, no glyphs involved.
            badge = Padding(badge, (0, 1), style=badge_style)
        table.add_row(
            self._footer_hints_text(),
            badge,
        )
        return table

    def _refresh_footer(self) -> None:
        self._footer_panel = self._footer_renderable()
        self._root_layout["footer"].update(self._footer_panel)
        if self._started:
            self._live.update(self._root, refresh=True)

    def _clock(self) -> float:
        """Monotonic clock that does not advance while paused."""
        offset = self._paused_seconds
        if self._paused_since is not None:
            offset += time.monotonic() - self._paused_since
        return time.monotonic() - offset

    def _track_pause(self, paused: bool) -> None:
        if paused and self._paused_since is None:
            self._paused_since = time.monotonic()
        elif not paused and self._paused_since is not None:
            self._paused_seconds += (
                time.monotonic() - self._paused_since
            )
            self._paused_since = None

    def set_paused(self, paused: bool) -> None:
        """Mirror the downloader pause state in footer and tasks."""
        with self._lock:
            self._paused = bool(paused)
            self._track_pause(self._paused)
            # File rows are never marked paused: a row exists only while
            # its job holds a download slot, and a paused gate lets the
            # in-flight downloads finish — their rows keep moving.
            self._scopes.set_paused(self._scope_progress, self._paused)
            self._footer_status = self._badge_text()
            self._apply_border_style()
            self._blink_on = True
            self._blink_last = time.monotonic()
            if paused:
                self._title_override = _PAUSED_TITLE
            elif self._title_override == _PAUSED_TITLE:
                self._title_override = None
            self._apply_window_title()
            self._update_progress_title()
            self._refresh_footer()

    def set_hotkey_hint(
        self,
        key: str,
        hint: str,
        *,
        alert: bool = False,
        dim: bool = False,
    ) -> None:
        """Replace a registered hint, e.g. Pause -> Resume."""
        with self._lock:
            entry = self._hotkeys.get(key.lower())
            if entry is None:
                return
            self._hotkeys[key.lower()] = entry._replace(
                hint=hint, alert=alert, dim=dim
            )
            self._refresh_footer()

    def set_footer_status(self, text: str) -> None:
        """Footer carries only the PAUSED / SCANNING badges; others ignored.

        Draining and other lifecycle notices belong to the Info panel.
        """
        if text not in ("", _PAUSED_BADGE, _SCAN_BADGE):
            return
        with self._lock:
            self._footer_status = text
            self._refresh_footer()

    def _badge_text(self) -> str:
        """Base badge name: SCANNING, PAUSED or empty."""
        if self._scanning:
            return _SCAN_BADGE
        if self._paused or self._pause_deadline is not None:
            return _PAUSED_BADGE
        return ""

    def _pause_remaining(self) -> float | None:
        """Seconds left on the cooldown pause; None when untimed."""
        if self._pause_deadline is None:
            return None
        return max(0.0, self._pause_deadline - time.monotonic())

    def _badge_display(self) -> str:
        """Badge cell: SCANNING, PAUSED or a bare hh:mm:ss countdown."""
        if self._scanning:
            return _SCAN_BADGE
        if self._paused:
            return _PAUSED_BADGE
        remaining = self._pause_remaining()
        if remaining is not None and remaining > 0:
            return _format_countdown(remaining)
        return ""

    def _apply_border_style(self) -> None:
        """Warning border while scanning, paused or cooling down."""
        alert = (
            self._paused
            or self._scanning
            or self._pause_deadline is not None
        )
        self._progress_panel.border_style = (
            theme.BORDER_STYLE_ALERT if alert else theme.BORDER_STYLE
        )

    def set_pause_deadline(self, deadline: float | None) -> None:
        """Show an hh:mm:ss countdown until an epoch cooldown deadline.

        ``None`` or a past deadline clears the timed pause. A user
        pause keeps priority in the badge and SCANNING always wins.
        """
        with self._lock:
            remaining = 0.0
            if deadline is not None:
                remaining = max(0.0, float(deadline) - time.time())
            self._pause_deadline = (
                time.monotonic() + remaining if remaining > 0 else None
            )
            self._footer_status = self._badge_text()
            self._apply_border_style()
            self._blink_on = True
            self._blink_last = time.monotonic()
            self._refresh_footer()
            self._update_progress_title()

    def set_scanning(self, active: bool) -> None:
        """Show the SCANNING badge and alert border; wins over PAUSED."""
        with self._lock:
            self._scanning = bool(active)
            self._footer_status = self._badge_text()
            self._apply_border_style()
            self._blink_on = True
            self._blink_last = time.monotonic()
            self._refresh_footer()

    def start_listener(self) -> None:
        """Start the single stdin owner for hotkeys and prompts."""
        if _msvcrt is None:
            return
        with self._listener_lock:
            if self._listener_thread is not None:
                return
            self._listener_stop = threading.Event()
            self._listener_active = True
            self._listener_thread = threading.Thread(
                target=self._hotkey_loop,
                name="riptheca-keys",
                daemon=True,
            )
            self._listener_thread.start()

    def _stop_listener(self) -> None:
        with self._listener_lock:
            thread = self._listener_thread
            stop = self._listener_stop
            self._listener_thread = None
            self._listener_stop = None
            self._listener_active = False
            if stop is not None:
                stop.set()
        if thread is not None:
            thread.join(timeout=1.0)

    def _hotkey_loop(self) -> None:
        stop = self._listener_stop
        while stop is not None and not stop.is_set():
            try:
                if not _msvcrt.kbhit():
                    stop.wait(0.1)
                    continue
                token = self._read_token()
            except Exception as exc:  # noqa: BLE001 - console
                self._console_logger.warning(
                    "hotkey listener error: %s", exc
                )
                stop.wait(0.1)
                continue
            if token is not None:
                self._dispatch_token(token)

    @staticmethod
    def _read_token() -> str | None:
        assert _msvcrt is not None
        key = _msvcrt.getch()
        if key in _FKEY_PREFIXES:
            if _msvcrt.kbhit():
                return _FKEY_SCANCODES.get(_msvcrt.getch()[0])
            return None
        if key == b"\x1b":
            if _msvcrt.kbhit():
                while _msvcrt.kbhit():
                    _msvcrt.getch()
                return None
            return "esc"
        if key == b"\x03":
            return "ctrl-c"
        if key in (b"\r", b"\n"):
            return "enter"
        return None

    def _dispatch_token(self, token: str) -> None:
        if token in _PROMPT_TOKENS:
            self._prompt_queue.put(token)
            return
        entry = self._hotkeys.get(token)
        if entry is None:
            return
        try:
            entry.callback()
        except Exception as exc:  # noqa: BLE001 - keep loop alive
            self.log(
                "warning",
                f"{entry.key.upper()} didn't work: {exc}",
            )

    def wait_for_yn(
        self, shutdown_event, default: bool = False
    ) -> bool:
        """Wait for Enter/Esc; the listener owns stdin when active."""
        if self._listener_active:
            return self._wait_for_yn_queue(
                shutdown_event, default
            )
        return self._wait_for_yn_polling(
            shutdown_event, default
        )

    def _drain_prompt_queue(self) -> None:
        while True:
            try:
                self._prompt_queue.get_nowait()
            except Empty:
                return

    def _wait_for_yn_queue(
        self, shutdown_event, default: bool = False
    ) -> bool:
        while not shutdown_event.is_set():
            try:
                token = self._prompt_queue.get(timeout=0.1)
            except Empty:
                continue
            if token == "ctrl-c":
                shutdown_event.set()
                return False
            if token == "esc":
                return False
            if token == "enter":
                return default
        return False

    def _progress_title(self) -> Text:
        # A file row is created at the download slot, so every row
        # that is not finished owns a live slot: `waiting` (no
        # progress event yet) and `paused` count as active.
        active = sum(
            1
            for s in self._task_states.values()
            if s != "finished"
        )
        done = self._completed_stats
        failed = self._failed_stats
        planned = self._planned_stats
        queued = max(0, planned - done - failed - active)
        dim = theme.COUNTER_DECOR_STYLE
        title = Text(no_wrap=True)
        title.append("[ ", style=dim)
        title.append(f"{queued} queued", style=theme.COUNTER_QUEUED_STYLE)
        title.append(" / ", style=dim)
        title.append(f"{active} active", style=theme.COUNTER_ACTIVE_STYLE)
        title.append(" / ", style=dim)
        title.append(f"{done} finished", style=theme.COUNTER_FINISHED_STYLE)
        title.append(" / ", style=dim)
        title.append(
            f"{failed} failed",
            style=theme.COUNTER_FAILED_STYLE,
        )
        title.append(" / ", style=dim)
        title.append(
            f"{planned} total", style=theme.COUNTER_TOTAL_STYLE
        )
        title.append(" ]", style=dim)
        return title

    def _window_title_text(self) -> str:
        """Window-title string for the current batch stats.

        Integer-only by construction: the caller compares against the
        last emitted string, so sub-percent changes never touch the
        title. ``active == 0`` forces 100% so a batch with items that
        never reported completion (cancelled) cannot stick at 97%.
        """
        if self._title_override is not None:
            return self._title_override
        planned = self._planned_stats
        failed = self._failed_stats
        if planned <= 0:
            return APP_NAME
        if self._active_stats == 0:
            percent = 100
        else:
            percent = int(
                100 * (self._completed_stats + failed) / planned
            )
        percent = max(0, min(100, percent))
        title = f"{APP_NAME} - {percent}%"
        if failed > 0:
            title += f" | {failed} failed"
        return title

    def _apply_window_title(self) -> None:
        """Push the window title only when its rendered form changes."""
        title = self._window_title_text()
        if title == self._window_title_last:
            return
        self._window_title_last = title
        set_console_title(title)

    def _build_components(self) -> None:
        self._info_panel = Panel(
            self._render_info_text(),
            style=theme.PANEL_BG_STYLE,
            border_style=theme.BORDER_STYLE,
            padding=(0, 1),
        )
        # Two widgets, rendered top to bottom: the scope block can
        # never be pushed off the panel by file rows. Wall clock on
        # purpose — `_clock` freezes on pause and would freeze the
        # bar pulse of a download that is still finishing.
        self._scope_progress = Progress(
            *build_scoped_columns(),
            console=self._console,
            transient=False,
            auto_refresh=False,
            expand=True,
            get_time=time.monotonic,
        )
        self._progress = Progress(
            *build_scoped_columns(),
            console=self._console,
            transient=False,
            auto_refresh=False,
            expand=True,
            get_time=time.monotonic,
        )
        self._lane_rows = []
        self._lane_owner = {}
        self._overflow_row = None
        panel, header_budget, _ = self._layout_plan()
        self._ensure_lanes()
        self._scopes.set_row_budget(header_budget)
        self._scopes.rebuild(self._scope_progress)
        self._placeholder_text = Text("")
        self._progress_panel = Panel(
            Group(
                self._scope_progress,
                self._progress,
                self._placeholder_text,
            ),
            title=self._progress_title(),
            style=theme.PANEL_BG_STYLE,
            border_style=(
                theme.BORDER_STYLE_ALERT
                if self._paused
                or self._scanning
                or self._pause_deadline is not None
                else theme.BORDER_STYLE
            ),
            padding=(0, 1),
        )
        self._layout = Layout()
        self._layout.split_column(
            Layout(name="info", ratio=1),
            Layout(name="progress", size=panel),
        )
        self._layout["info"].update(self._info_panel)
        self._layout["progress"].update(self._progress_panel)
        self._applied_layout = (panel, header_budget, len(self._lane_rows))
        # Footer is full-bleed and borderless: a bare Table in its own
        # row. Rich 15 raises on Panel(box=None), and any real box would
        # consume the single reserved row.
        self._footer_panel = self._footer_renderable()
        self._root_layout = Layout()
        self._root_layout.split_column(
            Layout(name="body", ratio=1),
            Layout(name="footer", size=_FOOTER_HEIGHT),
        )
        self._root_layout["body"].update(
            Padding(
                self._layout,
                (0, 1),
                style=theme.PANEL_BG_STYLE,
                expand=True,
            )
        )
        self._root_layout["footer"].update(self._footer_panel)
        self._root_layout["footer"].visible = self._footer_visible()
        self._root = self._root_layout

    def _refresh_info_panel(self) -> None:
        self._info_panel.renderable = self._render_info_text()
        if self._started:
            self._layout["info"].update(self._info_panel)
            self._live.update(self._root, refresh=True)

    def _apply_layout(self) -> None:
        """Fit the panel to its content; no widget rebuilds."""
        self._seat_overflow_tasks()
        self._refresh_overflow()
        panel, header_budget, lanes = self._layout_plan()
        if (panel, header_budget, lanes) == self._applied_layout:
            return
        self._applied_layout = (panel, header_budget, lanes)
        self._ensure_lanes()
        self._refresh_overflow()
        self._scopes.set_row_budget(header_budget)
        self._scopes.refresh_window(self._scope_progress)
        self._layout["progress"].size = panel
        self._info_lines = deque(
            self._info_lines, maxlen=self._max_lines()
        )

    def _update_progress_title(self) -> None:
        self._progress_panel.title = self._progress_title()
        self._placeholder_text.plain = ""
        # Layout first: `occupied_rows` must reflect the new header
        # budget, or the trim evicts rows the plan just made room for.
        self._apply_layout()
        self._trim_tasks(self._max_tasks())
        if self._started:
            self._layout["progress"].update(self._progress_panel)

    def _check_resize(self) -> None:
        """Event-path hook; the keeper calls `_sync_layout` itself."""
        self._sync_layout()

    def _sync_layout(self) -> None:
        now = time.monotonic()
        if now - self._last_resize_check < RESIZE_CHECK_INTERVAL:
            return
        self._last_resize_check = now
        
        current_height = self._console.height or 24
        current_width = self._console.width or 80
        
        if current_height == self._last_height and current_width == self._last_width:
            return
            
        self._last_height = current_height
        self._last_width = current_width
        
        new_max = self._max_lines()
        self._info_lines = deque(self._info_lines, maxlen=new_max)
        self._trim_tasks(self._max_tasks())
        self._rebuild_for_resize(new_max)

    def _row_state_counts(self) -> dict[str, int]:
        """How many file rows sit in each lifecycle state (diagnostics)."""
        counts: dict[str, int] = {}
        for state in self._task_states.values():
            counts[state] = counts.get(state, 0) + 1
        return counts

    def _trim_tasks(self, limit: int) -> None:
        """Evict finished rows, then the oldest queued one; never a live row."""
        file_limit = max(
            0, limit - self._scopes.occupied_rows()
        )
        while len(self._tasks) > file_limit:
            order = self._eviction_order()
            if not order:
                order = self._queued_eviction_order()
            if not order:
                _logger.debug(
                    "row budget stuck: %d file rows > limit %d "
                    "(limit=%d, header rows=%d, states=%s)",
                    len(self._tasks),
                    file_limit,
                    limit,
                    self._scopes.occupied_rows(),
                    self._row_state_counts(),
                )
                break
            self._drop_task(order[0])

    def _queued_eviction_order(self) -> list[str]:
        """Rows that never reached a slot, oldest first.

        Only ``waiting``/``paused`` rows qualify: a ``running`` row is
        a live download and keeps its row.
        """
        queued = [
            task_id
            for task_id, state in self._task_states.items()
            if state in ("waiting", "paused")
        ]
        return sorted(
            queued,
            key=lambda task_id: self._task_started_at.get(task_id, 0.0),
        )

    def _restore_tasks_from(
        self,
        old_tasks: dict[str, int],
        old_states: dict[str, str],
        old_titles: dict[str, str],
        old_progress: dict[str, float],
    ) -> None:
        for task_id in old_tasks:
            state = old_states.get(task_id, "waiting")
            title = old_titles.get(task_id, "task")
            completed = old_progress.get(task_id, 0.0)
            scoped = self._scopes.for_file(task_id) is not None
            display = f"  {title}" if scoped else title
            lane = self._free_lane()
            if lane is None:
                # No lane left: keep the task so `+ N more` counts it.
                self._task_states[task_id] = state
                self._task_titles[task_id] = title
                self._task_progress[task_id] = completed
                continue
            new_id = self._lane_rows[lane]
            self._lane_owner[lane] = task_id
            if state == "waiting":
                self._progress.update(
                    new_id,
                    description=display,
                    total=None,
                    completed=0,
                    visible=True,
                    paused=False,
                )
                self._reset_lane_row(new_id)
            else:
                self._progress.update(
                    new_id,
                    description=display,
                    total=100,
                    completed=completed,
                    visible=True,
                    paused=False,
                )
            self._tasks[task_id] = new_id
            self._scopes.restore_file(
                self._progress, task_id, new_id
            )
            self._task_states[task_id] = state
            self._task_titles[task_id] = title
            self._task_progress[task_id] = completed

    def _rebuild_for_resize(self, new_max: int) -> None:
        old_tasks = dict(self._tasks)
        old_states = dict(self._task_states)
        old_titles = dict(self._task_titles)
        old_progress = dict(self._task_progress)
        self._build_components()
        self._tasks.clear()
        self._task_states.clear()
        self._task_titles.clear()
        self._task_progress.clear()
        self._restore_tasks_from(
            old_tasks, old_states, old_titles, old_progress
        )
        self._refresh_info_panel()
        self._update_progress_title()
        if self._started:
            self._live.update(self._root, refresh=True)

    def start(self) -> None:
        with self._lock:
            if self._started:
                return
            theme.paint_background()
            self._live = Live(
                self._root,
                console=self._console,
                refresh_per_second=15,
                screen=True,
                transient=False,
                vertical_overflow="crop",
            )
            self._live.start()
            self._cursor_stop = threading.Event()
            self._cursor_thread = threading.Thread(
                target=self._cursor_keeper,
                name="riptheca-cursor",
                daemon=True,
            )
            self._cursor_thread.start()
            self._started = True
            self._apply_window_title()
            self._refresh_info_panel()

    def stop(self) -> None:
        self._stop_listener()
        with self._lock:
            if not self._started:
                return
            if self._cursor_stop is not None:
                self._cursor_stop.set()
            if self._cursor_thread is not None:
                self._cursor_thread.join(timeout=1.0)
            self._cursor_stop = None
            self._cursor_thread = None
            self._live.stop()
            self._console.show_cursor(True)
            self._started = False
            snapshot = self._render_info_text()
            if snapshot.plain and snapshot.plain != "Waiting for tasks...":
                self._console.print(snapshot)

    def _ensure_started(self) -> None:
        self.start()

    def _cursor_keeper(self) -> None:
        """Keep cursor hidden in alt-screen; works around Windows Terminal bug.

        Silent on any console failure.
        """
        stop_event = self._cursor_stop
        if stop_event is None:
            return
        while not stop_event.is_set():
            try:
                self._console.show_cursor(False)
            except Exception:  # noqa: BLE001 - best effort
                pass
            self._keeper_tick()
            stop_event.wait(0.25)

    def _keeper_tick(self) -> None:
        """Expire finished rows and re-fit the panel with no event.

        Paused or stalled downloads emit no progress events, so the
        lazy `_tick` never runs: `done` rows would sit at 100% and a
        window resize would leave the stale panel height that
        squeezes the info block down to zero rows.
        """
        with self._lock:
            self._expire_finished(time.monotonic())
            self._sync_layout()
        self._tick_pause_blink()

    def _tick_pause_blink(self) -> None:
        """Blink the badge and tick the cooldown countdown."""
        timed = self._pause_deadline is not None
        if not (self._paused or self._scanning or timed):
            return
        now = time.monotonic()
        if self._pause_deadline is not None and now >= self._pause_deadline:
            with self._lock:
                self._pause_deadline = None
                self._footer_status = self._badge_text()
                self._apply_border_style()
                if self._started:
                    self._refresh_footer()
            return
        if now - self._blink_last < _BLINK_INTERVAL:
            return
        self._blink_last = now
        with self._lock:
            self._blink_on = not self._blink_on
            if self._started:
                self._refresh_footer()

    def start_task(
        self, task_id: str, title: str,
        *, scope_id: str | None = None,
    ) -> None:
        self._ensure_started()
        with self._lock:
            self._tick()
            self._drop_task(task_id)
            title = fit_display(title, _TITLE_CAP)
            marker, scope = self._scopes.register_file(
                self._scope_progress, task_id, scope_id
            )
            display = f"  {title}" if scope else title
            lane = self._free_lane()
            if lane is not None:
                prog_id = self._lane_rows[lane]
                self._lane_owner[lane] = task_id
                self._progress.update(
                    prog_id,
                    description=display,
                    total=None,
                    completed=0,
                    visible=True,
                    kind="file",
                    marker=marker,
                    scope_id=scope,
                    outcome="done",
                    paused=False,
                )
                self._tasks[task_id] = prog_id
                self._reset_lane_row(prog_id)
            self._task_states[task_id] = "waiting"
            self._task_titles[task_id] = title
            self._refresh_overflow()
            self._task_started_at[task_id] = self._clock()
            _logger.debug(
                "start_task %r: rows=%d headers=%d states=%s",
                task_id,
                len(self._tasks),
                self._scopes.occupied_rows(),
                self._row_state_counts(),
            )
            self._update_progress_title()

    def update_task(self, task_id: str, percent: float) -> None:
        self._ensure_started()
        with self._lock:
            self._tick()
            percent = min(100.0, max(0.0, percent))
            percent = min(percent, _FILE_PCT_CEIL)
            self._task_progress[task_id] = percent
            prog_id = self._tasks.get(task_id)
            if prog_id is None:
                self._refresh_overflow()
                return
            waiting = self._task_states.get(task_id) in (
                "waiting",
                "paused",
            )
            if waiting and percent > 0.0:
                self._progress.update(
                    prog_id,
                    total=100,
                    completed=percent,
                    paused=False,
                )
                self._task_states[task_id] = "running"
            elif not waiting:
                self._progress.update(
                    prog_id,
                    completed=percent,
                )
            self._scopes.update_file_progress(
                self._scope_progress, task_id, percent
            )
            self._update_progress_title()

    def finish_task(
        self, task_id: str, *, outcome: str = "done",
    ) -> None:
        self._ensure_started()
        with self._lock:
            self._tick()
            prog_id = self._tasks.pop(task_id, None)
            started = self._task_started_at.pop(task_id, None)
            if prog_id is not None:
                self._release_lane(task_id)
                self._progress.update(
                    prog_id,
                    completed=100,
                    total=100,
                    paused=False,
                    outcome=outcome,
                    visible=False,
                )
            self._task_states.pop(task_id, None)
            self._task_titles.pop(task_id, None)
            self._task_progress.pop(task_id, None)
            self._task_outcome[task_id] = outcome
            self._refresh_overflow()
            duration = (
                self._clock() - started if started is not None else None
            )
            self._scopes.finish_file(
                self._scope_progress,
                task_id,
                outcome,
                duration=duration,
            )
            self._update_progress_title()

    def begin_scope(
        self,
        scope_id: str,
        label: str,
        total: int | None = None,
    ) -> None:
        with self._lock:
            self._scopes.begin(
                self._scope_progress, scope_id, label, total
            )
            self._update_progress_title()

    def update_scope(
        self,
        scope_id: str,
        *,
        label: str | None = None,
        total: int | None = None,
        done: int | None = None,
        failed: int | None = None,
        phase: str | None = None,
    ) -> None:
        with self._lock:
            self._scopes.update(
                self._scope_progress,
                scope_id,
                label=label,
                total=total,
                done=done,
                failed=failed,
                phase=phase,
            )
            self._update_progress_title()

    def end_scope(
        self,
        scope_id: str,
        *,
        failed: int | None = None,
        phase: str = "done",
    ) -> None:
        with self._lock:
            self._scopes.end(
                self._scope_progress,
                scope_id,
                failed=failed,
                phase=phase,
            )
            self._update_progress_title()

    def retire_finished(self) -> None:
        """Drop finished scope headers and file rows."""
        with self._lock:
            self._scopes.retire_finished(self._scope_progress)
            for task_id in [
                tid
                for tid, state in self._task_states.items()
                if state == "finished"
            ]:
                self._drop_task(task_id)
            self._update_progress_title()

    def log(
        self,
        level: str,
        message: str,
        style: str | None = None,
    ) -> None:
        self._ensure_started()
        with self._lock:
            self._tick()
            timestamp = time.strftime("%H:%M")
            shortened = re.sub(r"https?://(?:www\.)?", "", message)
            shortened = unicodedata.normalize("NFC", shortened)
            resolved = (
                style
                if style is not None
                else theme.LOG_LEVEL_STYLES.get(level, "white")
            )
            info = _InfoLine(resolved, f"{timestamp} ", shortened)
            self._info_lines.append(info)
            self._refresh_info_panel()
        self._console_logger.info(message)

    def ask_yn(
        self,
        question: str,
        shutdown_event,
        default: bool = False,
        hint: str | None = None,
        ack: str | None = None,
    ) -> bool:
        """Log the question, signal attention, then wait for Enter/Esc.

        ``ack`` replaces the question line with a receipt after the
        answer is read, so a silent Esc has visible proof.
        """
        if hint is None:
            suffix = (
                " [Enter = Yes / Esc = No]"
                if default
                else " [Enter = No / Esc = No]"
            )
        else:
            suffix = f" {hint}"
        with self._lock:
            self._title_override = f"{APP_NAME} - Waiting for input"
            self._apply_window_title()
        play_attention_sound()
        flash_taskbar()
        try:
            self.log(
                "warning",
                question + suffix,
                style=theme.PROMPT_INPUT_STYLE,
            )
            with self._lock:
                prompt_line = (
                    self._info_lines[-1] if self._info_lines else None
                )
            self._drain_prompt_queue()
            accepted = self.wait_for_yn(shutdown_event, default=default)
            if ack:
                self._log_prompt_ack(ack, accepted, prompt_line)
            return accepted
        finally:
            with self._lock:
                self._title_override = None
                self._apply_window_title()
                stop_flashing()

    def _log_prompt_ack(
        self,
        label: str,
        accepted: bool,
        prompt_line: _InfoLine | None,
    ) -> None:
        """Replace the prompt line with a one-line answer receipt.

        Emitted by the branch that consumed the answer: a missing
        receipt means the keypress was never read.
        """
        answer = "Confirmed" if accepted else "Discarded"
        style = (
            theme.PROMPT_ACK_CONFIRMED_STYLE
            if accepted
            else theme.PROMPT_ACK_DISCARDED_STYLE
        )
        message = Text()
        message.append(f"{label} > ", style=theme.PROMPT_ACK_LABEL_STYLE)
        message.append(answer, style=style)
        timestamp = time.strftime("%H:%M")
        receipt = _InfoLine("", f"{timestamp} ", message)
        with self._lock:
            for index, info in enumerate(self._info_lines):
                if info is prompt_line:
                    self._info_lines[index] = receipt
                    break
            else:
                self._info_lines.append(receipt)
            self._refresh_info_panel()
        self._console_logger.info(f"{label} > {answer}")

    def _wait_for_yn_polling(
        self, shutdown_event, default: bool = False
    ) -> bool:
        """Poll for an Enter/Esc keypress.

        Enter picks ``default``; Esc always means no; Ctrl+C shuts
        down. Other keys (including y/n) are ignored. Arrow keys
        arrive as Esc plus trailing bytes and are drained instead of
        answering the prompt.
        """
        try:
            import msvcrt
        except ImportError:  # pragma: no cover - non-Windows fallback
            try:
                answer = input().strip()
            except (EOFError, KeyboardInterrupt):
                return False
            if not answer:
                return default
            return False
        while msvcrt.kbhit():
            msvcrt.getch()
        while not shutdown_event.is_set():
            if not msvcrt.kbhit():
                time.sleep(0.1)
                continue
            key = msvcrt.getch()
            if key == b"\x03":  # Ctrl+C
                shutdown_event.set()
                return False
            if key == b"\x1b":
                if msvcrt.kbhit():
                    # Esc + trailing bytes = function key; ignore it.
                    while msvcrt.kbhit():
                        msvcrt.getch()
                    continue
                return False
            if key in (b"\r", b"\n"):
                return default
        return False

    def set_stats(
        self,
        *,
        planned: int | None = None,
        done: int | None = None,
        failed: int | None = None,
        active: int | None = None,
    ) -> None:
        with self._lock:
            if planned is not None:
                self._planned_stats = max(0, int(planned))
            if done is not None:
                self._completed_stats = max(0, int(done))
            if failed is not None:
                self._failed_stats = max(0, int(failed))
            if planned is not None or active is not None:
                self._active_stats = active
            self._update_progress_title()
            self._apply_window_title()

    def signal_completion(self) -> None:
        """Signal an all-done batch: success sound plus taskbar flash."""
        play_success_sound()
        flash_taskbar()
