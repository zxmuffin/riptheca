
from __future__ import annotations

import re
import threading
import time
from collections import deque
from io import StringIO

from rich.console import Console
from rich.text import Text

from infra.progress import (
    NullReporter,
    RichReporter,
    _TASKS_VISIBLE,
    _TITLE_CAP,
)


def _make_reporter() -> tuple[RichReporter, StringIO]:
    stream = StringIO()
    reporter = RichReporter(console=Console(file=stream, force_terminal=False))
    return reporter, stream


def _task_by_id(reporter: RichReporter, task_id: int):
    """Scope-block row by TaskID: scope rows have their own widget."""
    return next(
        task
        for task in reporter._scope_progress.tasks
        if task.id == task_id
    )


def test_log_writes_console_logger(mocker):
    reporter, _ = _make_reporter()
    info = mocker.patch.object(reporter._console_logger, "info")
    try:
        reporter.log("info", "hello")
    finally:
        reporter.stop()
    info.assert_called_once_with("hello")


def test_null_reporter_noop():
    reporter = NullReporter()
    reporter.start_task("a", "title")
    reporter.update_task("a", 50.0)
    reporter.finish_task("a")
    reporter.log("info", "message")


def test_rich_reporter_start_stop():
    reporter, _ = _make_reporter()
    reporter.start()
    reporter.start()
    assert reporter._started is True
    reporter.stop()
    reporter.stop()
    assert reporter._started is False


def _make_live_reporter() -> tuple[RichReporter, StringIO]:
    stream = StringIO()
    console = Console(
        file=stream,
        force_terminal=True,
        width=100,
        height=30,
    )
    reporter = RichReporter(
        console=console,
        initial_info=[("#60b4b4", "INIT_MARKER")],
    )
    return reporter, stream


def test_start_renders_frame(mocker):
    mocker.patch("infra.progress.theme.paint_background", return_value=True)
    reporter, stream = _make_live_reporter()
    try:
        reporter.start()
        reporter.log("warning", "HELLO_MARKER")
        frame = stream.getvalue()
    finally:
        reporter.stop()
    assert "INIT_MARKER" in frame
    assert "HELLO_MARKER" in frame


def test_start_renders_footer_hint(mocker):
    mocker.patch("infra.progress.theme.paint_background", return_value=True)
    reporter, stream = _make_live_reporter()
    try:
        reporter.register_hotkey(
            "f2", "F2 Folder", lambda: None, priority=40
        )
        reporter.start()
        frame = stream.getvalue()
    finally:
        reporter.stop()
    plain = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", frame)
    assert "F2 Folder" in plain


def _has_background(params: str) -> bool:
    if "48;2;" in params or "48;5;" in params:
        return True
    for part in params.split(";"):
        if part.isdigit():
            value = int(part)
            if 40 <= value <= 47 or 100 <= value <= 107:
                return True
    return False


def _painted_chars(output: str) -> tuple[int, int]:
    """Count characters written while some background colour is active."""
    painted = total = 0
    active = False
    for line in output.split("\n"):
        cursor = 0
        for match in re.finditer(r"\x1b\[([0-9;]*)m", line):
            chunk = line[cursor:match.start()]
            total += len(chunk)
            painted += len(chunk) if active else 0
            params = match.group(1)
            active = False if params in ("0", "") else _has_background(params)
            cursor = match.end()
        chunk = line[cursor:]
        total += len(chunk)
        painted += len(chunk) if active else 0
    return painted, total


def test_footer_paints_background_across_width():
    reporter, _ = _make_live_reporter()
    reporter.register_hotkey("f2", "F2 Folder", lambda: None, priority=40)
    reporter.set_footer_status("PAUSED")
    stream = StringIO()
    console = Console(
        file=stream,
        force_terminal=True,
        width=40,
        color_system="truecolor",
    )
    console.print(reporter._footer_renderable())
    painted, total = _painted_chars(stream.getvalue())
    assert total == 40
    assert painted == total, repr(stream.getvalue())


def test_start_task_adds_waiting_state():
    reporter, _ = _make_reporter()
    try:
        reporter.start_task("t1", "track")
        assert "t1" in reporter._tasks
        assert reporter._task_states["t1"] == "waiting"
    finally:
        reporter.stop()


def test_update_task_switches_to_running():
    reporter, _ = _make_reporter()
    try:
        reporter.start_task("t1", "track")
        reporter.update_task("t1", 25.0)
        assert reporter._task_states["t1"] == "running"
    finally:
        reporter.stop()


def test_finish_task_hides_the_lane():
    reporter, _ = _make_reporter()
    try:
        reporter.start_task("t1", "track")
        reporter.update_task("t1", 100.0)
        row_id = reporter._tasks["t1"]
        reporter.finish_task("t1")
        assert "t1" not in reporter._tasks
        assert "t1" not in reporter._task_states
        row = next(
            t for t in reporter._progress.tasks if t.id == row_id
        )
        assert row.visible is False
    finally:
        reporter.stop()


def test_trim_tasks_removes_only_finished():
    reporter, _ = _make_reporter()
    reporter._tasks = {
        f"t{i}": reporter._progress.add_task("x", total=100)
        for i in range(6)
    }
    reporter._task_states = {f"t{i}": "finished" for i in range(6)}
    reporter._task_titles = {f"t{i}": "x" for i in range(6)}
    reporter._task_progress = {f"t{i}": 50.0 for i in range(6)}
    reporter._trim_tasks(3)
    assert len(reporter._tasks) == 3
    assert all(s == "finished" for s in reporter._task_states.values())
    assert len(reporter._task_progress) == 3
    assert all(tid in reporter._tasks for tid in reporter._task_progress)


def test_trim_evicts_waiting_before_running():
    reporter, _ = _make_reporter()
    reporter._tasks = {
        f"t{i}": reporter._progress.add_task("x", total=None)
        for i in range(4)
    }
    reporter._task_states = {
        "t0": "waiting",
        "t1": "running",
        "t2": "paused",
        "t3": "waiting",
    }
    reporter._task_titles = {f"t{i}": "x" for i in range(4)}
    reporter._task_started_at = {
        "t0": 1.0, "t2": 3.0, "t3": 4.0
    }
    reporter._trim_tasks(2)
    assert set(reporter._tasks) == {"t1", "t3"}


def test_log_appends_to_info_lines():
    reporter, _ = _make_reporter()
    try:
        reporter._info_lines.clear()
        reporter.log("info", "test")
        assert len(reporter._info_lines) == 1
        assert "test" in reporter._info_lines[0].message
    finally:
        reporter.stop()


def _math_bold_italic(text: str) -> str:
    """Render ASCII capitals as Mathematical Sans-Serif Bold Italic."""
    return "".join(
        chr(0x1D63C + ord(char) - ord("A")) if "A" <= char <= "Z" else char
        for char in text
    )


def test_info_panel_folds_unrenderable_glyphs(mocker):
    reporter, _ = _make_reporter()
    raw = f"{_math_bold_italic('HEAVENLY')} \uff5c edit"
    info = mocker.patch.object(reporter._console_logger, "info")
    try:
        reporter._info_lines.clear()
        reporter.log("info", raw)
        rendered = reporter._render_info_text()
    finally:
        reporter.stop()
    assert "HEAVENLY | edit" in rendered.plain
    assert "\uff5c" not in rendered.plain
    assert all(ord(char) < 0x2500 for char in rendered.plain)
    # Log files stay byte-exact: only the panel is folded.
    info.assert_called_once_with(raw)


def test_start_task_title_folds_and_fits():
    reporter, _ = _make_reporter()
    title = _math_bold_italic("HEAVENLYJUMPSTYLE" * 4)
    try:
        reporter.start_task("t1", title)
        stored = reporter._task_titles["t1"]
    finally:
        reporter.stop()
    assert len(stored) <= _TITLE_CAP
    assert stored.startswith("HEAVENLYJUMPSTYLE")
    assert stored.endswith("YLE")
    assert all(ord(char) < 0x2500 for char in stored)


def test_start_task_title_caps_at_limit():
    reporter, _ = _make_reporter()
    try:
        reporter.start_task("t1", "Z" * 300)
        stored = reporter._task_titles["t1"]
    finally:
        reporter.stop()
    assert len(stored) <= _TITLE_CAP
    assert stored.endswith("...")


def test_log_respects_maxlen():
    reporter, _ = _make_reporter()
    try:
        reporter._info_lines = deque(reporter._info_lines, maxlen=5)
        for i in range(10):
            reporter.log("info", f"msg{i}")
        assert len(reporter._info_lines) == 5
    finally:
        reporter.stop()


def test_resize_rebuilds_layout(monkeypatch):
    reporter, _ = _make_reporter()
    try:
        reporter.start_task("t1", "track")
        reporter._last_height = 30
        reporter._last_resize_check = 0.0
        monkeypatch.setattr(
            Console, "height", property(lambda self: 15)
        )
        reporter._check_resize()
        assert reporter._max_lines() == 8
        assert reporter._last_height == 15
        assert "t1" in reporter._tasks
    finally:
        reporter.stop()


def test_progress_title_shows_counts():
    reporter, _ = _make_reporter()
    try:
        reporter.set_stats(planned=3, done=1, failed=0)
        reporter.start_task("t1", "a")
        reporter.start_task("t2", "b")
        reporter.start_task("t3", "c")
        reporter.update_task("t1", 10.0)
        reporter.update_task("t2", 10.0)
        reporter.finish_task("t3")
        title = reporter._progress_panel.title
        assert "2 active" in title.plain
        assert "1 finished" in title.plain
        assert "3 total" in title.plain
    finally:
        reporter.stop()


def test_set_stats_updates_title():
    reporter, _ = _make_reporter()
    try:
        reporter.set_stats(planned=61, done=1, failed=1)
        title = reporter._progress_panel.title
        assert "61 total" in title.plain
        assert "1 finished" in title.plain
        assert "1 failed" in title.plain
    finally:
        reporter.stop()


def test_progress_title_has_no_task_counter():
    reporter, _ = _make_reporter()
    try:
        reporter.set_stats(planned=4, done=0, failed=0)
        reporter.begin_scope("s1", "Album", total=4)
        plain = reporter._progress_title().plain
        assert "task" not in plain
        assert plain.startswith("[ 4 queued"), plain
    finally:
        reporter.stop()


def test_progress_title_has_no_hidden_files_suffix():
    reporter, _ = _make_reporter()
    try:
        reporter.set_stats(planned=12, done=0, failed=0)
        for index in range(12):
            reporter.start_task(f"t{index}", f"t{index}")
        plain = reporter._progress_title().plain
        assert "· +" not in plain
        assert not hasattr(reporter, "_trimmed_files")
    finally:
        reporter.stop()


def test_paused_row_still_counts_as_active():
    reporter, _ = _make_reporter()
    try:
        reporter.set_stats(planned=4, done=0, failed=0)
        reporter.start_task("running", "a")
        reporter.update_task("running", 25.0)
        reporter.start_task("waiting", "b")
        reporter.set_paused(True)
        plain = reporter._progress_title().plain
        assert "2 active" in plain
        assert "2 queued" in plain
        reporter.finish_task("running")
        plain = reporter._progress_title().plain
        assert "1 active" in plain
        assert "3 queued" in plain
    finally:
        reporter.stop()


def test_progress_title_queued_calculation():
    from infra import themes as theme

    reporter, _ = _make_reporter()
    try:
        reporter.set_stats(planned=10, done=3, failed=1)
        reporter.start_task("t1", "a")
        reporter.start_task("t2", "b")
        reporter.update_task("t1", 10.0)
        reporter.update_task("t2", 10.0)
        title = reporter._progress_panel.title
        assert "4 queued" in title.plain
        assert "2 active" in title.plain
        queued_span = next(
            s for s in title.spans if "4 queued" in title.plain[s.start:s.end]
        )
        assert queued_span.style == theme.COUNTER_QUEUED_STYLE
    finally:
        reporter.stop()


def test_progress_title_counts_every_row_in_flight():
    reporter, _ = _make_reporter()
    try:
        reporter.set_stats(planned=16, done=0, failed=0)
        for index in range(16):
            reporter.start_task(f"t{index}", f"t{index}")
        in_flight = len(reporter._task_states)
        plain = reporter._progress_title().plain
        assert f"{in_flight} active" in plain
        assert f"{16 - in_flight} queued" in plain
        reporter.finish_task(next(iter(reporter._tasks)))
        plain = reporter._progress_title().plain
        assert f"{in_flight - 1} active" in plain
    finally:
        reporter.stop()


def test_finished_row_leaves_the_panel_at_once():
    reporter, _ = _make_reporter()
    try:
        reporter.start_task("t1", "a")
        row_id = reporter._tasks["t1"]
        reporter.finish_task("t1")
        assert "t1" not in reporter._tasks
        row = next(
            t for t in reporter._progress.tasks if t.id == row_id
        )
        assert row.visible is False
    finally:
        reporter.stop()


def test_failed_row_leaves_the_panel_at_once():
    reporter, _ = _make_reporter()
    try:
        reporter.start_task("f1", "a")
        reporter.finish_task("f1", outcome="failed")
        assert "f1" not in reporter._tasks
    finally:
        reporter.stop()


def test_finish_frees_the_lane_for_the_next_file():
    reporter, _ = _make_reporter()
    try:
        reporter.start_task("f1", "a")
        first = reporter._tasks["f1"]
        reporter.start_task("f2", "b")
        second = reporter._tasks["f2"]
        assert first != second
        reporter.finish_task("f1")
        reporter.start_task("f3", "c")
        assert reporter._tasks["f3"] == first
    finally:
        reporter.stop()


def test_overflow_row_shows_the_extra_downloads():
    reporter, _ = _make_reporter()
    try:
        # 25-row window: 10 content rows = 5 task rows + 4 lanes + overflow
        lanes = 4
        for index in range(lanes + 3):
            reporter.start_task(f"t{index}", f"t{index}")
        row = next(
            t
            for t in reporter._progress.tasks
            if t.id == reporter._overflow_row
        )
        assert row.visible is True
        assert row.description == "+ 3 more"
        assert row.fields["kind"] == "files-more"
        assert len(reporter._tasks) == lanes
    finally:
        reporter.stop()


def test_overflow_row_hides_when_the_extra_finishes():
    reporter, _ = _make_reporter()
    try:
        lanes = 4
        for index in range(lanes + 1):
            reporter.start_task(f"t{index}", f"t{index}")
        reporter.finish_task(f"t{lanes}")
        row = next(
            t
            for t in reporter._progress.tasks
            if t.id == reporter._overflow_row
        )
        assert row.visible is False
    finally:
        reporter.stop()


def test_hidden_file_rows_are_not_counted_in_title():
    reporter, _ = _make_reporter()
    try:
        for index in range(_TASKS_VISIBLE + 1):
            reporter.start_task(f"t{index}", f"t{index}")
        plain = reporter._progress_panel.title.plain
        assert "· +" not in plain
        assert plain.endswith(" total ]")
    finally:
        reporter.stop()


def test_placeholder_text_is_never_filled():
    reporter, _ = _make_reporter()
    try:
        reporter.start_task("t1", "a")
        reporter._update_progress_title()
        assert reporter._placeholder_text.plain == ""
        for index in range(_TASKS_VISIBLE + 1):
            reporter.begin_scope(
                f"s{index}", f"s{index}", total=5
            )
        assert reporter._placeholder_text.plain == ""
    finally:
        reporter.stop()


def test_fourth_scope_keeps_a_header_row():
    reporter, _ = _make_reporter()
    try:
        for index in range(4):
            reporter.begin_scope(
                f"s{index}", f"s{index}", total=5
            )
        assert reporter._scopes.visible_rows() == 4
        assert reporter._scopes.hidden_summary() == (0, 0, 0)
        assert reporter._scopes._summary_row_id is None
    finally:
        reporter.stop()


def test_ten_scopes_leave_rows_for_files():
    reporter, _ = _make_reporter()
    try:
        reporter.start_task("f1", "new")
        for index in range(_TASKS_VISIBLE):
            reporter.begin_scope(
                f"s{index}", f"s{index}", total=5
            )
        assert reporter._scopes.visible_rows() == _TASKS_VISIBLE - 2
        assert reporter._scopes._summary_row_id is not None
        assert "f1" in reporter._tasks
    finally:
        reporter.stop()


def test_tasks_keep_a_floor_of_five_rows():
    reporter, _ = _make_reporter()
    try:
        for index in range(6):
            reporter.begin_scope(
                f"s{index}", f"s{index}", total=5
            )
        for index in range(10):
            reporter.start_task(
                f"f{index}", f"track {index}", scope_id="s0"
            )
        assert reporter._scopes._header_cap() == 5
        assert reporter._scopes.visible_rows() == 4
        assert reporter._scopes._summary_row_id is not None
        assert reporter._panel_size() == 12
    finally:
        reporter.stop()


def test_scope_block_renders_above_the_file_block():
    reporter, _ = _make_reporter()
    try:
        reporter.begin_scope("s1", "Artist · 10 releases", total=100)
        reporter.start_task("f1", "track", scope_id="s1")
        panel = reporter._progress_panel.renderable
        children = list(panel.renderables)
        assert children[0] is reporter._scope_progress
        assert children[1] is reporter._progress
        assert [
            t.fields.get("kind")
            for t in reporter._scope_progress.tasks
        ] == ["task"]
        assert [
            t.fields.get("kind")
            for t in reporter._progress.tasks
            if t.visible
        ] == ["file"]
    finally:
        reporter.stop()


def test_evicted_file_row_releases_scope_bookkeeping():
    reporter, _ = _make_reporter()
    try:
        reporter.begin_scope("s0", "Artist · 10 releases", total=100)
        for index in range(16):
            reporter.start_task(
                f"f{index}", f"track {index}", scope_id="s0"
            )
        # live jobs keep their scope entry even without a lane
        assert len(reporter._scopes._file_scope) == len(
            reporter._task_states
        )
        for index in range(16):
            reporter.finish_task(f"f{index}")
        scope = reporter._scopes.state("s0")
        assert scope is not None and scope.active == 0
        assert reporter._scopes._file_scope == {}
    finally:
        reporter.stop()


def test_trim_evicts_oldest_waiting_row_when_nothing_finished():
    reporter, _ = _make_reporter()
    reporter._tasks = {
        f"t{i}": reporter._progress.add_task("x", total=None)
        for i in range(3)
    }
    reporter._task_states = {
        f"t{i}": "waiting" for i in range(3)
    }
    reporter._task_titles = {f"t{i}": "x" for i in range(3)}
    reporter._task_started_at = {f"t{i}": float(i) for i in range(3)}
    reporter._trim_tasks(2)
    assert set(reporter._tasks) == {"t1", "t2"}


def test_render_info_text_multiple_lines():
    reporter, _ = _make_reporter()
    try:
        reporter._info_lines.clear()
        reporter.log("info", "first")
        reporter.log("warning", "second")
        reporter.log("error", "third")
        text = reporter._render_info_text()
        assert text.plain.count("\n") == 2
        assert "first" in text.plain
        assert "second" in text.plain
        assert "third" in text.plain
    finally:
        reporter.stop()


def test_rebuild_for_resize_preserves_progress():
    reporter, _ = _make_reporter()
    try:
        reporter.start_task("t1", "x")
        reporter.update_task("t1", 73.0)
        reporter._rebuild_for_resize(reporter._max_lines())
        assert reporter._task_states["t1"] == "running"
        assert reporter._task_progress["t1"] == 73.0
        prog_id = reporter._tasks["t1"]
        assert reporter._progress.tasks[prog_id].completed == 73.0
    finally:
        reporter.stop()


def test_check_resize_called_in_update_task(monkeypatch):
    reporter, _ = _make_reporter()
    try:
        reporter.start_task("t1", "x")
        calls: list[int] = []
        monkeypatch.setattr(
            reporter, "_check_resize", lambda: calls.append(1)
        )
        reporter.update_task("t1", 10.0)
        assert calls == [1]
    finally:
        reporter.stop()


def test_log_includes_timestamp():
    reporter, _ = _make_reporter()
    try:
        reporter._info_lines.clear()
        reporter.log("info", "test")
        info = reporter._info_lines[0]
        assert ":" in info.prefix
        assert "test" in info.message
    finally:
        reporter.stop()


def test_start_idempotent_under_concurrency(mocker):
    reporter, _ = _make_reporter()
    live_cls = mocker.patch("infra.progress.Live")
    barrier = threading.Barrier(2)

    def worker() -> None:
        barrier.wait()
        reporter._ensure_started()

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert live_cls.call_count == 1
    assert reporter._started is True
    assert reporter._live is live_cls.return_value


def test_start_task_concurrent_initializes_live_once(mocker):
    reporter, _ = _make_reporter()
    live_cls = mocker.patch("infra.progress.Live")
    barrier = threading.Barrier(2)

    def worker(task_id: str) -> None:
        barrier.wait()
        reporter.start_task(task_id, task_id)

    threads = [
        threading.Thread(target=worker, args=(tid,))
        for tid in ("a", "b")
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    try:
        assert live_cls.call_count == 1
        assert "a" in reporter._tasks
        assert "b" in reporter._tasks
    finally:
        reporter.stop()


def test_start_and_stop_thread_safe(mocker):
    reporter, _ = _make_reporter()
    live_cls = mocker.patch("infra.progress.Live")
    barrier = threading.Barrier(2)

    def worker() -> None:
        barrier.wait()
        reporter.start()
        reporter.stop()

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert reporter._started is False
    assert live_cls.return_value.stop.call_count >= 1


def test_progress_has_auto_refresh_disabled():
    reporter, _ = _make_reporter()
    assert reporter._progress.live.auto_refresh is False


def test_fetching_uses_distinct_pulse_style():
    from rich.progress import BarColumn

    from infra import themes as theme

    reporter, _ = _make_reporter()
    bar_columns = [
        column
        for column in reporter._progress.columns
        if isinstance(column, BarColumn)
    ]
    assert len(bar_columns) == 1
    bar = bar_columns[0]
    assert bar.pulse_style == theme.PROGRESS_BAR_FETCH_STYLE
    assert bar.complete_style == theme.PROGRESS_BAR_ACTIVE_STYLE
    assert bar.finished_style == theme.PROGRESS_BAR_FINISHED_STYLE
    assert theme.PROGRESS_BAR_FETCH_STYLE != theme.PROGRESS_BAR_ACTIVE_STYLE


def test_log_truncates_long_message():
    reporter, _ = _make_reporter()
    try:
        reporter._info_lines.clear()
        reporter.log("info", "x" * 300)
        
        # _info_lines stores prefix + full message
        info = reporter._info_lines[0]
        assert len(info.prefix) + len(info.message) == 306
        
        # _render_info_text sets native Rich overflow attributes
        rendered = reporter._render_info_text()
        assert rendered.no_wrap is True
        assert rendered.overflow == "ellipsis"
        
        # Verify actual truncation by rendering through a narrow console
        from rich.console import Console
        test_console = Console(width=20, force_terminal=False)
        lines = test_console.render_lines(rendered)
        assert len(lines) == 1
        # Rich pads to the width, so we check the start and the ellipsis
        line_text = "".join(seg.text for seg in lines[0])
        import re
        assert re.match(r"\d{2}:\d{2} ", line_text)
        assert "…" in line_text
    finally:
        reporter.stop()


def test_log_short_message_not_truncated():
    reporter, _ = _make_reporter()
    try:
        reporter._info_lines.clear()
        reporter.log("info", "hello")
        message = reporter._info_lines[0].message
        assert "hello" in message
        assert not message.endswith("…")
    finally:
        reporter.stop()


def test_panels_have_no_fixed_height():
    reporter, _ = _make_reporter()
    assert reporter._info_panel.height is None
    assert reporter._progress_panel.height is None


def test_spinner_column_styled():
    from rich.progress import SpinnerColumn

    from infra import themes as theme

    reporter, _ = _make_reporter()
    spinner_columns = [
        column
        for column in reporter._progress.columns
        if isinstance(column, SpinnerColumn)
    ]
    assert len(spinner_columns) == 1
    spinner = spinner_columns[0]
    assert spinner.spinner.style == theme.SPINNER_STYLE
    assert spinner.finished_text.plain == " "


def test_task_progress_column_styled():
    from infra import themes as theme
    from infra.progress import _StyledTaskProgressColumn


    reporter, _ = _make_reporter()
    try:
        column = _StyledTaskProgressColumn()
        active_id = reporter._progress.add_task("x", total=100)
        reporter._progress.update(active_id, completed=25)
        active_task = reporter._progress.tasks[active_id]
        assert active_task.finished is False
        active_text = column.render(active_task)
        assert theme.PROGRESS_ACTIVE_STYLE in [
            s.style for s in active_text.spans
        ]

        done_id = reporter._progress.add_task("y", total=100)
        reporter._progress.update(done_id, completed=100)
        done_task = reporter._progress.tasks[done_id]
        assert done_task.finished is True
        done_text = column.render(done_task)
        assert theme.PROGRESS_FINISHED_STYLE in [
            s.style for s in done_text.spans
        ]
    finally:
        reporter.stop()


def test_time_remaining_column_styled_finished():
    from infra import themes as theme
    from infra.progress import _StyledTimeRemainingColumn


    reporter, _ = _make_reporter()
    column = _StyledTimeRemainingColumn()
    prog_id = reporter._progress.add_task("x", total=100)
    reporter._progress.update(prog_id, completed=100)
    task = reporter._progress.tasks[prog_id]
    assert task.finished is True
    rendered = column.render(task)
    assert rendered.plain == "-:--:--"
    assert rendered.style == theme.TIME_FINISHED_STYLE


def test_time_remaining_column_styled_running():
    from rich.progress import Progress

    from infra import themes as theme
    from infra.progress import _StyledTimeRemainingColumn


    clock = [0.0]
    progress = Progress(get_time=lambda: clock[0])
    column = _StyledTimeRemainingColumn()
    prog_id = progress.add_task("x", total=100)
    clock[0] = 5.0
    progress.update(prog_id, completed=25)
    clock[0] = 10.0
    progress.update(prog_id, completed=50)
    task = progress.tasks[prog_id]
    assert task.speed is not None
    rendered = column.render(task)
    assert rendered.plain != "-:--:--"
    assert theme.TIME_ACTIVE_STYLE in [
        span.style for span in rendered.spans
    ]


def test_panels_have_white_border():
    from infra import themes as theme

    reporter, _ = _make_reporter()
    assert reporter._info_panel.border_style == theme.BORDER_STYLE
    assert reporter._progress_panel.border_style == theme.BORDER_STYLE


def test_cursor_shown_after_stop(mocker):
    reporter, _ = _make_reporter()
    show_cursor = mocker.patch.object(
        reporter._console, "show_cursor"
    )
    reporter.start()
    reporter.stop()
    show_cursor.assert_called_with(True)


def test_live_uses_vertical_overflow_crop():
    reporter, _ = _make_reporter()
    try:
        reporter.start()
        assert reporter._live.vertical_overflow == "crop"
    finally:
        reporter.stop()


def test_rebuild_keeps_live_lane_rows():
    reporter, _ = _make_reporter()
    try:
        reporter.start_task("t1", "x")
        reporter.update_task("t1", 73.0)
        reporter._rebuild_for_resize(reporter._max_lines())
        row = next(
            t
            for t in reporter._progress.tasks
            if t.id == reporter._tasks["t1"]
        )
        assert row.visible is True
    finally:
        reporter.stop()


def test_initial_info_populates_lines():
    reporter = RichReporter(
        console=Console(file=StringIO(), force_terminal=False),
        initial_info=["a", "b", "c"],
    )
    assert [line.message for line in reporter._info_lines] == [
        "a",
        "b",
        "c",
    ]
    rendered = reporter._render_info_text().plain
    assert "a" in rendered
    assert "b" in rendered
    assert "c" in rendered


def test_initial_info_none_keeps_empty():
    reporter = RichReporter(
        console=Console(file=StringIO(), force_terminal=False)
    )
    assert len(reporter._info_lines) == 0
    assert reporter._render_info_text().plain == "Waiting for tasks..."


def test_initial_info_respects_maxlen():
    probe = RichReporter(
        console=Console(file=StringIO(), force_terminal=False)
    )
    limit = probe._max_lines()
    lines = [f"line{i}" for i in range(limit + 7)]
    reporter = RichReporter(
        console=Console(file=StringIO(), force_terminal=False),
        initial_info=lines,
    )
    assert len(reporter._info_lines) == limit
    assert [line.message for line in reporter._info_lines] == lines[-limit:]


def test_live_uses_screen_true(mocker):
    reporter, _ = _make_reporter()
    live_cls = mocker.patch("infra.progress.Live")
    try:
        reporter.start()
        assert live_cls.call_args.kwargs["screen"] is True
    finally:
        reporter.stop()


def test_live_refresh_per_second_fifteen():
    reporter, _ = _make_reporter()
    try:
        reporter.start()
        assert reporter._live.refresh_per_second == 15
    finally:
        reporter.stop()


def test_cursor_keeper_started_after_live(mocker):
    reporter, _ = _make_reporter()
    mocker.patch("infra.progress.Live")
    try:
        reporter.start()
        assert reporter._cursor_thread is not None
        assert reporter._cursor_thread.daemon is True
    finally:
        reporter.stop()


def test_stop_prints_info_snapshot(mocker):
    reporter = RichReporter(
        console=Console(file=StringIO(), force_terminal=False),
        initial_info=["line1", "line2"],
    )
    mocker.patch("infra.progress.Live")
    print_mock = mocker.patch.object(reporter._console, "print")
    reporter.start()
    reporter.stop()
    print_mock.assert_called_once()
    printed = print_mock.call_args.args[0]
    assert "line1" in printed.plain
    assert "line2" in printed.plain


def test_stop_no_print_when_empty(mocker):
    reporter, _ = _make_reporter()
    mocker.patch("infra.progress.Live")
    print_mock = mocker.patch.object(reporter._console, "print")
    reporter.start()
    reporter.stop()
    print_mock.assert_not_called()


def test_cursor_keeper_hides_cursor_while_running(mocker):
    reporter, _ = _make_reporter()
    mocker.patch("infra.progress.Live")
    show_cursor = mocker.patch.object(
        reporter._console, "show_cursor"
    )
    try:
        reporter.start()
        time.sleep(0.3)
        show_cursor.assert_any_call(False)
    finally:
        reporter.stop()


def test_cursor_keeper_stops_on_stop(mocker):
    reporter, _ = _make_reporter()
    mocker.patch("infra.progress.Live")
    show_cursor = mocker.patch.object(
        reporter._console, "show_cursor"
    )
    reporter.start()
    time.sleep(0.3)
    reporter.stop()
    assert reporter._cursor_thread is None
    assert reporter._cursor_stop is None
    count_after_stop = show_cursor.call_count
    time.sleep(0.3)
    assert show_cursor.call_count == count_after_stop


def test_stop_idempotent_with_cursor_keeper(mocker):
    reporter, _ = _make_reporter()
    mocker.patch("infra.progress.Live")
    reporter.start()
    reporter.stop()
    reporter.stop()
    assert reporter._started is False


def test_stop_joins_cursor_thread(mocker):
    reporter, _ = _make_reporter()
    mocker.patch("infra.progress.Live")
    reporter.start()
    thread = reporter._cursor_thread
    thread_mock = mocker.patch.object(thread, "join")
    reporter.stop()
    thread_mock.assert_called_once()








def test_ask_yn_logs_question_with_prompt_style(mocker):
    reporter = RichReporter(
        console=Console(file=StringIO(), force_terminal=False)
    )
    logged = []
    waited = []

    reporter.log = (
        lambda level, message, style=None: logged.append(
            (level, message, style)
        )
    )
    reporter.wait_for_yn = (
        lambda _event, default=False: waited.append(True) or True
    )
    mocker.patch("infra.progress.play_attention_sound")
    mocker.patch("infra.progress.flash_taskbar")
    mocker.patch("infra.progress.stop_flashing")

    from infra import themes as theme

    assert reporter.ask_yn("Test?", threading.Event()) is True
    assert logged == [
        (
            "warning",
            "Test? [Enter = No / Esc = No]",
            theme.PROMPT_INPUT_STYLE,
        )
    ]
    assert waited == [True]


def test_ask_yn_propagates_wait_result(mocker):
    reporter = RichReporter(
        console=Console(file=StringIO(), force_terminal=False)
    )
    reporter.log = lambda *args, **kwargs: None
    reporter.wait_for_yn = lambda _event, default=False: False
    mocker.patch("infra.progress.play_attention_sound")
    mocker.patch("infra.progress.flash_taskbar")
    mocker.patch("infra.progress.stop_flashing")

    assert reporter.ask_yn("?", threading.Event()) is False


def test_ask_yn_replaces_question_with_confirmed_receipt(mocker):
    reporter, _ = _make_reporter()
    reporter.wait_for_yn = lambda _event, default=False: True
    mocker.patch("infra.progress.play_attention_sound")
    mocker.patch("infra.progress.flash_taskbar")
    mocker.patch("infra.progress.stop_flashing")

    from infra import themes as theme

    assert (
        reporter.ask_yn(
            "Retry 2 failed items?",
            threading.Event(),
            default=True,
            hint="[Enter = Retry / Esc = Discard]",
            ack="Retry",
        )
        is True
    )
    assert len(reporter._info_lines) == 1
    receipt = reporter._info_lines[0]
    assert re.fullmatch(r"\d\d:\d\d ", receipt.prefix)
    assert receipt.message.plain == "Retry > Confirmed"
    assert (
        receipt.message.spans[1].style
        == theme.PROMPT_ACK_CONFIRMED_STYLE
    )
    stamped = reporter._render_info_text()
    assert stamped.spans[0].style == theme.TIMESTAMP_STYLE
    assert stamped.plain.startswith(receipt.prefix)


def test_ask_yn_replaces_question_with_discarded_receipt(mocker):
    reporter, _ = _make_reporter()
    reporter.wait_for_yn = lambda _event, default=False: False
    mocker.patch("infra.progress.play_attention_sound")
    mocker.patch("infra.progress.flash_taskbar")
    mocker.patch("infra.progress.stop_flashing")

    from infra import themes as theme

    assert (
        reporter.ask_yn(
            "Resume 1 unfinished item from the previous session?",
            threading.Event(),
            default=True,
            hint="[Enter = Resume / Esc = Discard]",
            ack="Resume",
        )
        is False
    )
    receipt = reporter._info_lines[-1]
    assert re.fullmatch(r"\d\d:\d\d ", receipt.prefix)
    assert receipt.message.plain == "Resume > Discarded"
    assert (
        receipt.message.spans[1].style
        == theme.PROMPT_ACK_DISCARDED_STYLE
    )


def test_null_reporter_log_accepts_style():
    NullReporter().log("info", "x", style="PROMPT_INPUT_STYLE")


class _ScriptedKeys:
    """msvcrt stub: the first kbhit() is the drain probe."""

    def __init__(self, keys):
        self.keys = list(keys)
        self.armed = False

    def kbhit(self):
        if not self.armed:
            self.armed = True
            return False
        return bool(self.keys)

    def getch(self):
        return self.keys.pop(0)


def _wait_with(reporter, monkeypatch, keys, default):
    import sys

    monkeypatch.setitem(sys.modules, "msvcrt", _ScriptedKeys(keys))
    return reporter.wait_for_yn(threading.Event(), default=default)


def test_wait_for_yn_enter_uses_default(monkeypatch):
    reporter, _ = _make_reporter()
    assert _wait_with(reporter, monkeypatch, [b"\r"], True) is True
    assert _wait_with(reporter, monkeypatch, [b"\r"], False) is False


def test_wait_for_yn_escape_means_no(monkeypatch):
    reporter, _ = _make_reporter()
    assert _wait_with(reporter, monkeypatch, [b"\x1b"], True) is False


def test_wait_for_yn_polling_ignores_yn_keys(monkeypatch):
    reporter, _ = _make_reporter()
    assert (
        _wait_with(reporter, monkeypatch, [b"y", b"\x1b"], True)
        is False
    )
    assert (
        _wait_with(reporter, monkeypatch, [b"n", b"\r"], True)
        is True
    )


def test_wait_for_yn_queue_ignores_yn_tokens():
    reporter, _ = _make_reporter()
    reporter._listener_active = True
    reporter._prompt_queue.put("y")
    reporter._prompt_queue.put("esc")
    assert (
        reporter.wait_for_yn(
            threading.Event(), default=True
        )
        is False
    )


def test_ask_yn_appends_default_hint(mocker):
    reporter, _ = _make_reporter()
    logged = []
    reporter.log = (
        lambda level, message, style=None: logged.append(
            (level, message, style)
        )
    )
    reporter.wait_for_yn = lambda _event, default=False: default
    mocker.patch("infra.progress.play_attention_sound")
    mocker.patch("infra.progress.flash_taskbar")
    mocker.patch("infra.progress.stop_flashing")

    assert (
        reporter.ask_yn(
            "Retry?", threading.Event(), default=True
        )
        is True
    )
    assert (
        reporter.ask_yn(
            "Clear?", threading.Event(), default=False
        )
        is False
    )

    assert logged[0][1] == "Retry? [Enter = Yes / Esc = No]"
    assert logged[1][1] == "Clear? [Enter = No / Esc = No]"


def test_ask_yn_uses_explicit_hint(mocker):
    reporter, _ = _make_reporter()
    logged = []
    reporter.log = (
        lambda level, message, style=None: logged.append(
            (level, message, style)
        )
    )
    reporter.wait_for_yn = (
        lambda _event, default=False: default
    )
    mocker.patch("infra.progress.play_attention_sound")
    mocker.patch("infra.progress.flash_taskbar")
    mocker.patch("infra.progress.stop_flashing")

    reporter.ask_yn(
        "Resume 1 unfinished item from the previous session?",
        threading.Event(),
        default=True,
        hint="[Enter = Resume / Esc = Discard]",
    )

    assert logged[0][1] == (
        "Resume 1 unfinished item from the previous session? "
        "[Enter = Resume / Esc = Discard]"
    )


def test_ask_yn_sets_waiting_title_and_restores(mocker):
    reporter, _ = _make_reporter()
    titles = []
    mocker.patch(
        "infra.progress.set_console_title",
        side_effect=titles.append,
    )
    mocker.patch("infra.progress.play_attention_sound")
    mocker.patch("infra.progress.flash_taskbar")
    stop = mocker.patch("infra.progress.stop_flashing")
    reporter.log = lambda *args, **kwargs: None
    reporter.wait_for_yn = lambda _event, default=False: True

    assert reporter.ask_yn("Test?", threading.Event()) is True

    assert "Riptheca - Waiting for input" in titles
    assert titles[-1] == "Riptheca"
    stop.assert_called_once_with()


def test_window_title_shows_percent_and_failed(mocker):
    reporter, _ = _make_reporter()
    calls = []
    mocker.patch(
        "infra.progress.set_console_title",
        side_effect=calls.append,
    )

    reporter.set_stats(planned=4, done=1, failed=1)

    assert calls[-1] == "Riptheca - 50% | 1 failed"


def test_window_title_updates_only_on_integer_change(mocker):
    reporter, _ = _make_reporter()
    calls = []
    mocker.patch(
        "infra.progress.set_console_title",
        side_effect=calls.append,
    )

    reporter.set_stats(planned=400, done=1, failed=0)
    reporter.set_stats(done=3)
    reporter.set_stats(done=4)

    assert calls == ["Riptheca - 0%", "Riptheca - 1%"]


def test_window_title_forces_100_when_batch_settled(mocker):
    reporter, _ = _make_reporter()
    calls = []
    mocker.patch(
        "infra.progress.set_console_title",
        side_effect=calls.append,
    )

    reporter.set_stats(planned=4, done=3, failed=0)
    reporter.set_stats(active=0)

    assert calls[-1] == "Riptheca - 100%"


def test_window_title_resets_to_riptheca_on_new_batch(mocker):
    reporter, _ = _make_reporter()
    calls = []
    mocker.patch(
        "infra.progress.set_console_title",
        side_effect=calls.append,
    )

    reporter.set_stats(planned=4, done=3, failed=0)
    reporter.set_stats(active=0)
    reporter.set_stats(planned=0, done=0, failed=0)

    assert calls[-1] == "Riptheca"


def test_pause_overrides_window_title_and_restores(mocker):
    reporter, _ = _make_reporter()
    calls = []
    mocker.patch(
        "infra.progress.set_console_title",
        side_effect=calls.append,
    )

    reporter.set_paused(True)
    assert calls[-1] == "Riptheca - Paused"
    reporter.set_paused(False)
    assert calls[-1] == "Riptheca"


def test_signal_completion_plays_sound_and_flashes(mocker):
    reporter, _ = _make_reporter()
    sound = mocker.patch("infra.progress.play_success_sound")
    flash = mocker.patch("infra.progress.flash_taskbar")

    reporter.signal_completion()

    sound.assert_called_once_with()
    flash.assert_called_once_with()


def test_null_reporter_signal_completion_is_noop():
    NullReporter().signal_completion()


def test_null_reporter_ask_yn_returns_false():
    assert NullReporter().ask_yn("?", threading.Event()) is False








def test_waiting_style():
    from infra import themes as theme

    reporter, _ = _make_reporter()
    reporter._info_lines.clear()
    text = reporter._render_info_text()
    assert text.style == theme.WAITING_STYLE
    assert "Waiting for tasks..." in text.plain


def test_log_timestamp_styled_base0():
    from infra import themes as theme

    reporter, _ = _make_reporter()
    try:
        reporter._info_lines.clear()
        reporter.log("info", "x")
        stamped = reporter._render_info_text()
        assert stamped.spans
        first = stamped.spans[0]
        assert first.style == theme.TIMESTAMP_STYLE
        assert ":" in stamped.plain[first.start:first.end]
    finally:
        reporter.stop()


def test_initial_info_accepts_text():
    from infra import themes as theme

    reporter = RichReporter(
        console=Console(file=StringIO(), force_terminal=False),
        initial_info=[Text("a", style="bold"), "plain"],
    )
    first = reporter._info_lines[0]
    assert first.style == ""
    assert first.message.plain == "a"
    assert first.message.style == "bold"
    second = reporter._info_lines[1]
    assert second.style == theme.LOG_LEVEL_STYLES["info"]
    assert second.message == "plain"


def test_initial_info_plain_str_still_works():
    from infra import themes as theme

    reporter = RichReporter(
        console=Console(file=StringIO(), force_terminal=False),
        initial_info=["line1"],
    )
    assert (
        reporter._info_lines[0].style
        == theme.LOG_LEVEL_STYLES["info"]
    )
    assert reporter._info_lines[0].message == "line1"


def test_initial_info_tuple_style():
    from infra import themes as theme

    reporter = RichReporter(
        console=Console(file=StringIO(), force_terminal=False),
        initial_info=[(theme.INIT_LINE1_STYLE, "hi")],
    )
    first = reporter._info_lines[0]
    assert first.style == theme.INIT_LINE1_STYLE
    assert first.message == "hi"


def test_layout_progress_panel_size():
    from infra.progress import _MIN_PANEL, _TASKS_VISIBLE

    reporter, _ = _make_reporter()
    assert reporter._layout["progress"].size == _MIN_PANEL
    assert _MIN_PANEL == 5
    assert _TASKS_VISIBLE == 10


def test_max_lines_includes_progress_panel(monkeypatch):
    from infra.progress import _FOOTER_HEIGHT, _MIN_PANEL

    reporter, _ = _make_reporter()
    monkeypatch.setattr(Console, "height", property(lambda self: 24))
    assert (
        reporter._max_lines()
        == 24 - _MIN_PANEL - _FOOTER_HEIGHT - 2
    )
    assert reporter._max_lines() == 16

    monkeypatch.setattr(Console, "height", property(lambda self: 12))
    assert reporter._max_lines() == 5


def test_max_tasks_constant():
    from infra.progress import _TASKS_VISIBLE

    reporter, _ = _make_reporter()
    assert reporter._max_tasks() == _TASKS_VISIBLE
    assert _TASKS_VISIBLE == 10


def test_panel_size_follows_the_content(monkeypatch):
    reporter, _ = _make_reporter()
    try:
        assert reporter._panel_size() == 5
        for index in range(3):
            reporter.begin_scope(
                f"s{index}", f"s{index}", total=5
            )
        reporter.start_task("f1", "track", scope_id="s0")
        assert reporter._panel_size() == 6
        monkeypatch.setattr(
            Console, "height", property(lambda self: 40)
        )
        assert reporter._max_tasks() == 18
        assert reporter._panel_size() == 6
    finally:
        reporter.stop()


def test_panel_never_starves_the_info_block(monkeypatch):
    from infra.progress import MIN_BLOCK_LINES

    reporter, _ = _make_reporter()
    try:
        monkeypatch.setattr(
            Console, "height", property(lambda self: 14)
        )
        for index in range(5):
            reporter.begin_scope(
                f"s{index}", f"s{index}", total=5
            )
        for index in range(5):
            reporter.start_task(
                f"f{index}", f"f{index}", scope_id="s0"
            )
        assert reporter._panel_size() == 7
        assert reporter._max_lines() == MIN_BLOCK_LINES
    finally:
        reporter.stop()


def test_resize_grows_the_row_quota(monkeypatch):
    reporter, _ = _make_reporter()
    try:
        reporter.begin_scope("s0", "Artist · 10 releases", total=100)
        reporter.start_task("f1", "track", scope_id="s0")
        monkeypatch.setattr(
            Console, "height", property(lambda self: 40)
        )
        reporter._last_resize_check = 0.0
        reporter._check_resize()
        assert reporter._max_tasks() == 18
        assert reporter._scopes._header_cap() == 17
        assert "f1" in reporter._tasks
    finally:
        reporter.stop()


def test_start_task_trims_finished_at_limit():
    from infra.progress import _TASKS_VISIBLE

    reporter, _ = _make_reporter()
    reporter._tasks = {
        f"t{i}": reporter._progress.add_task(
            "x", total=100, completed=100
        )
        for i in range(_TASKS_VISIBLE)
    }
    reporter._task_states = {
        f"t{i}": "finished" for i in range(_TASKS_VISIBLE)
    }
    reporter._task_titles = {
        f"t{i}": "x" for i in range(_TASKS_VISIBLE)
    }
    reporter._task_progress = {
        f"t{i}": 100.0 for i in range(_TASKS_VISIBLE)
    }
    try:
        reporter.start_task("new", "new title")
        assert len(reporter._tasks) == _TASKS_VISIBLE
        assert "new" in reporter._tasks
        assert "t0" not in reporter._tasks
    finally:
        reporter.stop()


def test_update_task_uses_latest():
    reporter, _ = _make_reporter()
    try:
        reporter.start_task("t1", "x")
        reporter.update_task("t1", 35.0)
        reporter.update_task("t1", 32.0)
        assert reporter._task_progress["t1"] == 32.0
        reporter.update_task("t1", 47.0)
        assert reporter._task_progress["t1"] == 47.0
    finally:
        reporter.stop()


def test_update_task_caps_display_below_finish():
    reporter, _ = _make_reporter()
    try:
        reporter.start_task("t1", "x")
        reporter.update_task("t1", 105.0)
        assert reporter._task_progress["t1"] == 99.0
        task = reporter._progress.tasks[reporter._tasks["t1"]]
        assert task.fields.get("postprocess") is not True
    finally:
        reporter.stop()


def test_start_task_resets_existing():
    reporter, _ = _make_reporter()
    try:
        reporter.start_task("t1", "x")
        reporter.update_task("t1", 50.0)
        assert reporter._task_states["t1"] == "running"
        reporter.start_task("t1", "x")
        assert reporter._task_states["t1"] == "waiting"
        assert reporter._task_progress.get("t1") is None
    finally:
        reporter.stop()


def test_trim_tasks_removes_finished_in_middle():
    reporter, _ = _make_reporter()
    reporter._tasks = {
        f"t{i}": reporter._progress.add_task("x", total=100)
        for i in range(4)
    }
    reporter._task_states = {
        "t0": "finished",
        "t1": "running",
        "t2": "finished",
        "t3": "running",
    }
    reporter._task_titles = {f"t{i}": "x" for i in range(4)}
    reporter._task_progress = {f"t{i}": 50.0 for i in range(4)}
    reporter._trim_tasks(2)
    assert set(reporter._tasks) == {"t1", "t3"}


def test_trim_tasks_keeps_running_when_no_room():
    reporter, _ = _make_reporter()
    reporter._tasks = {
        f"t{i}": reporter._progress.add_task("x", total=None)
        for i in range(3)
    }
    reporter._task_states = {f"t{i}": "running" for i in range(3)}
    reporter._task_titles = {f"t{i}": "x" for i in range(3)}
    reporter._trim_tasks(1)
    assert len(reporter._tasks) == 3




def test_log_timestamp_is_hh_mm():
    reporter, _ = _make_reporter()
    try:
        reporter._info_lines.clear()
        reporter.log("info", "hello")
        plain = reporter._info_lines[0].prefix
        assert plain[:2].isdigit()
        assert plain[2] == ":"
        assert plain[3:5].isdigit()
        assert plain[5] == " "
    finally:
        reporter.stop()


def test_log_no_prefix():
    reporter, _ = _make_reporter()
    try:
        reporter._info_lines.clear()
        reporter.log("info", "hello")
        assert "[i]" not in reporter._info_lines[0].message
        reporter.log("warning", "warn")
        assert "[!]" not in reporter._info_lines[1].message
    finally:
        reporter.stop()


def test_log_shortens_url():
    reporter, _ = _make_reporter()
    try:
        reporter._info_lines.clear()
        reporter.log(
            "info", "Resolving: https://www.youtube.com/watch?v=X"
        )
        message = reporter._info_lines[0].message
        assert "https://" not in message
        assert "www." not in message
        assert "youtube.com/watch?v=X" in message
    finally:
        reporter.stop()


def test_log_milestone_style():
    from infra import themes as theme

    reporter, _ = _make_reporter()
    try:
        reporter._info_lines.clear()
        reporter.log("milestone", "Resolved 61 tracks")
        text = reporter._render_info_text()
        message_start = text.plain.index("Resolved")
        span = next(
            s for s in text.spans if s.start == message_start
        )
        assert theme.LOG_LEVEL_STYLES["milestone"] in span.style
    finally:
        reporter.stop()


def test_panels_have_padding():
    reporter, _ = _make_reporter()
    assert reporter._info_panel.padding == (0, 1)
    assert reporter._progress_panel.padding == (0, 1)


def test_separator_uses_box_drawing():
    from rich.progress import TextColumn

    reporter, _ = _make_reporter()
    seps = [
        column.text_format
        for column in reporter._progress.columns
        if isinstance(column, TextColumn)
        and "│" in getattr(column, "text_format", "")
    ]
    assert len(seps) >= 1


def test_info_lines_store_infoline_not_text():
    from infra import themes as theme

    reporter, _ = _make_reporter()
    try:
        reporter._info_lines.clear()
        reporter.log("info", "hello")
        info = reporter._info_lines[-1]
        assert info.style == theme.LOG_LEVEL_STYLES["info"]
        assert info.message == "hello"
    finally:
        reporter.stop()




def test_log_with_raw_style_resolves_on_render():
    reporter, _ = _make_reporter()
    try:
        reporter.log("error", "x", style="reverse MAGENTA")
        assert reporter._info_lines[-1].style == "reverse MAGENTA"
        rendered = reporter._render_info_text()
        assert any(
            span.style == "reverse MAGENTA"
            for span in rendered.spans
        )
    finally:
        reporter.stop()




def test_initial_info_text_backward_compat():
    reporter = RichReporter(
        console=Console(file=StringIO(), force_terminal=False),
        initial_info=[Text("plain", style="#ff0000")],
    )
    assert reporter._info_lines[0].style == ""


def test_register_hotkey_renders_footer_hint():
    from infra import themes as theme

    reporter, _ = _make_reporter()
    reporter.register_hotkey(
        "f2", "F2 Folder", lambda: None, priority=40
    )
    hints = reporter._footer_hints_text()
    assert "F2 Folder" in hints.plain
    key_span = next(
        span
        for span in hints.spans
        if hints.plain[span.start:span.end] == "F2"
    )
    assert key_span.style == theme.FOOTER_KEY_STYLE


def test_dispatch_token_invokes_hotkey_callback():
    reporter, _ = _make_reporter()
    calls: list[int] = []
    reporter.register_hotkey(
        "f2", "F2 Folder", lambda: calls.append(1)
    )
    reporter._dispatch_token("f2")
    assert calls == [1]


def test_function_key_scan_codes_map_f2():
    from infra.progress import _FKEY_SCANCODES

    assert _FKEY_SCANCODES[0x3C] == "f2"


def test_footer_hidden_on_short_console(monkeypatch):
    reporter, _ = _make_reporter()
    monkeypatch.setattr(Console, "height", property(lambda self: 15))
    reporter._rebuild_for_resize(reporter._max_lines())
    assert reporter._root_layout["footer"].visible is False
    monkeypatch.setattr(Console, "height", property(lambda self: 24))
    reporter._rebuild_for_resize(reporter._max_lines())
    assert reporter._root_layout["footer"].visible is True


def test_wait_for_yn_uses_queue_when_listener_active():
    reporter, _ = _make_reporter()
    reporter._listener_active = True
    reporter._prompt_queue.put("enter")
    assert (
        reporter.wait_for_yn(
            threading.Event(), default=True
        )
        is True
    )


def test_wait_for_yn_queue_escape_means_no():
    reporter, _ = _make_reporter()
    reporter._listener_active = True
    reporter._prompt_queue.put("esc")
    assert (
        reporter.wait_for_yn(
            threading.Event(), default=True
        )
        is False
    )


def test_wait_for_yn_queue_ctrl_c_sets_shutdown():
    reporter, _ = _make_reporter()
    reporter._listener_active = True
    reporter._prompt_queue.put("ctrl-c")
    event = threading.Event()
    assert reporter.wait_for_yn(event, default=True) is False
    assert event.is_set()


def test_start_listener_noop_without_msvcrt(monkeypatch):
    import infra.progress as progress_module

    reporter, _ = _make_reporter()
    monkeypatch.setattr(progress_module, "_msvcrt", None)
    reporter.start_listener()
    assert reporter._listener_thread is None
    assert reporter._listener_active is False


def test_pause_does_not_mark_downloading_rows_paused():
    reporter, _ = _make_reporter()
    reporter.start_task("running", "a")
    reporter.update_task("running", 25.0)
    reporter.start_task("waiting", "b")
    reporter.set_paused(True)
    assert reporter._task_states["running"] == "running"
    assert reporter._task_states["waiting"] == "waiting"
    waiting = reporter._progress.tasks[
        reporter._tasks["waiting"]
    ]
    assert not waiting.fields.get("paused")
    assert reporter._footer_status == "PAUSED"


def test_resume_keeps_rows_waiting():
    reporter, _ = _make_reporter()
    reporter.start_task("waiting", "b")
    reporter.set_paused(True)
    reporter.set_paused(False)
    assert reporter._task_states["waiting"] == "waiting"
    task = reporter._progress.tasks[
        reporter._tasks["waiting"]
    ]
    assert not task.fields.get("paused")
    reporter.update_task("waiting", 5.0)
    assert reporter._task_states["waiting"] == "running"
    assert reporter._footer_status == ""


def test_pause_sets_alert_border_and_badge():
    from infra import themes as theme

    reporter, _ = _make_reporter()
    reporter.set_paused(True)
    assert (
        reporter._progress_panel.border_style
        == theme.BORDER_STYLE_ALERT
    )
    assert reporter._footer_status == "PAUSED"
    reporter.set_paused(False)
    assert reporter._progress_panel.border_style == theme.BORDER_STYLE


def test_pause_blink_toggles_badge_style():
    reporter, _ = _make_reporter()
    reporter.set_paused(True)
    reporter._blink_last = 0.0
    reporter._tick_pause_blink()
    assert reporter._blink_on is False
    reporter._blink_last = 0.0
    reporter._tick_pause_blink()
    assert reporter._blink_on is True


def test_pause_does_not_freeze_the_bar_clock():
    reporter, _ = _make_reporter()
    try:
        reporter.begin_scope("s0", "Artist · 10 releases", total=100)
        reporter.start_task("f1", "downloading", scope_id="s0")
        row = reporter._progress.tasks[0]
        reporter.set_paused(True)
        first = row.get_time()
        time.sleep(0.02)
        assert row.get_time() > first
    finally:
        reporter.stop()


def test_keeper_tick_runs_with_no_finished_rows():
    reporter, _ = _make_reporter()
    try:
        reporter.begin_scope("s0", "Artist · 10 releases", total=100)
        reporter.start_task("f1", "done file", scope_id="s0")
        reporter.set_paused(True)
        reporter.finish_task("f1")
        assert "f1" not in reporter._tasks
        reporter._keeper_tick()
        assert "f1" not in reporter._tasks
    finally:
        reporter.stop()


def test_keeper_tick_relayouts_after_a_shrink(monkeypatch):
    from infra.progress import MIN_BLOCK_LINES

    reporter, _ = _make_reporter()
    try:
        reporter.start_task("t1", "track")
        monkeypatch.setattr(
            Console, "height", property(lambda self: 20)
        )
        reporter._last_resize_check = 0.0
        reporter._keeper_tick()
        size = reporter._layout["progress"].size
        assert size == reporter._panel_size() == 5
        assert reporter._max_lines() >= MIN_BLOCK_LINES
    finally:
        reporter.stop()


def test_headers_expand_while_rows_are_free():
    reporter, _ = _make_reporter()
    try:
        for index in range(9):
            reporter.begin_scope(
                f"s{index}", f"s{index}", total=5
            )
        assert reporter._scopes.visible_rows() == 9
        assert reporter._scopes._summary_row_id is None
        assert reporter._panel_size() == 11
    finally:
        reporter.stop()


def test_panel_never_grows_past_half_the_window(monkeypatch):
    reporter, _ = _make_reporter()
    try:
        monkeypatch.setattr(
            Console, "height", property(lambda self: 30)
        )
        for index in range(20):
            reporter.begin_scope(
                f"s{index}", f"s{index}", total=5
            )
        for index in range(12):
            reporter.start_task(
                f"f{index}", f"f{index}", scope_id="s0"
            )
        assert reporter._panel_size() == 15
        assert reporter._scopes._summary_row_id is not None
    finally:
        reporter.stop()


def test_alert_hint_uses_yellow_styles():
    from infra import themes as theme

    reporter, _ = _make_reporter()
    reporter.register_hotkey("f3", "F3 Pause", lambda: None)
    reporter.set_hotkey_hint("f3", "F3 Resume", alert=True)
    hints = reporter._footer_hints_text()
    key_span = next(
        span
        for span in hints.spans
        if hints.plain[span.start:span.end] == "F3"
    )
    assert key_span.style == theme.FOOTER_KEY_STYLE_ALERT


def test_start_task_while_paused_stays_waiting():
    reporter, _ = _make_reporter()
    reporter.set_paused(True)
    reporter.start_task("t1", "a")
    assert reporter._task_states["t1"] == "waiting"


def test_update_task_after_paused_start_turns_running():
    reporter, _ = _make_reporter()
    reporter.set_paused(True)
    reporter.start_task("t1", "a")
    reporter.update_task("t1", 10.0)
    assert reporter._task_states["t1"] == "running"
    task = reporter._progress.tasks[reporter._tasks["t1"]]
    assert not task.fields.get("paused")


def test_set_hotkey_hint_replaces_footer_text():
    reporter, _ = _make_reporter()
    reporter.register_hotkey(
        "f3", "F3 Pause", lambda: None
    )
    reporter.set_hotkey_hint("f3", "F3 Resume")
    assert "F3 Resume" in reporter._footer_hints_text().plain


def test_empty_hotkey_hint_is_hidden():
    reporter, _ = _make_reporter()
    reporter.register_hotkey(
        "f4", "F4/F5 Concurrency 4", lambda: None
    )
    reporter.register_hotkey("f5", "", lambda: None)
    assert (
        reporter._footer_hints_text().plain.count("F4/F5")
        == 1
    )


def test_set_footer_status_ignores_non_paused_text():
    reporter, _ = _make_reporter()
    reporter.set_footer_status(
        "Finishing active downloads…"
    )
    assert reporter._footer_status == ""
    reporter.set_footer_status("PAUSED")
    assert reporter._footer_status == "PAUSED"


def _narrow_reporter(width: int) -> RichReporter:
    stream = StringIO()
    console = Console(
        file=stream, force_terminal=False, width=width
    )
    return RichReporter(console=console)


def test_function_key_scan_codes_map_f6_f7():
    from infra.progress import _FKEY_SCANCODES

    assert _FKEY_SCANCODES[0x40] == "f6"
    assert _FKEY_SCANCODES[0x41] == "f7"


def test_dim_hint_uses_muted_styles():
    from infra import themes as theme

    reporter, _ = _make_reporter()
    reporter.register_hotkey(
        "f6", "F6/F7 Audio/Video Scan", lambda: None
    )
    reporter.set_hotkey_hint(
        "f6", "F6/F7 Audio/Video Scan", dim=True
    )
    hints = reporter._footer_hints_text()
    key_span = next(
        span
        for span in hints.spans
        if hints.plain[span.start:span.end] == "F6/F7"
    )
    assert key_span.style == theme.FOOTER_KEY_STYLE_DIM


def test_alert_hint_replaces_dim_state():
    from infra import themes as theme

    reporter, _ = _make_reporter()
    reporter.register_hotkey(
        "f6", "F6/F7 Audio/Video Scan", lambda: None
    )
    reporter.set_hotkey_hint(
        "f6", "F6/F7 Audio/Video Scan", dim=True
    )
    reporter.set_hotkey_hint("f6", "F6/F7 Abort scan", alert=True)
    hints = reporter._footer_hints_text()
    key_span = next(
        span
        for span in hints.spans
        if hints.plain[span.start:span.end] == "F6/F7"
    )
    assert key_span.style == theme.FOOTER_KEY_STYLE_ALERT
    assert "F6/F7 Abort scan" in hints.plain


def test_footer_truncation_marker_sits_at_dropped_group():
    reporter = _narrow_reporter(40)
    reporter.register_hotkey(
        "f2", "F2 Open Folder", lambda: None, priority=40
    )
    reporter.register_hotkey(
        "f6", "F6/F7 Audio/Video Scan", lambda: None, priority=45
    )
    reporter.register_hotkey(
        "f10", "F10 Quit", lambda: None, priority=20
    )
    plain = reporter._footer_hints_text().plain
    assert "F6/F7" not in plain
    assert plain == "F2 Open Folder   …   F10 Quit"


def test_footer_truncation_marker_is_dim():
    from infra import themes as theme

    reporter = _narrow_reporter(40)
    reporter.register_hotkey(
        "f2", "F2 Open Folder", lambda: None, priority=40
    )
    reporter.register_hotkey(
        "f6", "F6/F7 Audio/Video Scan", lambda: None, priority=45
    )
    reporter.register_hotkey(
        "f10", "F10 Quit", lambda: None, priority=20
    )
    hints = reporter._footer_hints_text()
    marker = hints.plain.index("…")
    span = next(
        span
        for span in hints.spans
        if span.start <= marker < span.end
    )
    assert span.style == theme.FOOTER_TEXT_STYLE_DIM


def test_scanning_badge_wins_over_paused():
    from infra import themes as theme

    reporter, _ = _make_reporter()
    reporter.set_paused(True)
    assert reporter._footer_status == "PAUSED"
    reporter.set_scanning(True)
    assert reporter._footer_status == "SCANNING"
    assert (
        reporter._progress_panel.border_style
        == theme.BORDER_STYLE_ALERT
    )
    reporter.set_scanning(False)
    assert reporter._footer_status == "PAUSED"
    reporter.set_paused(False)
    assert reporter._footer_status == ""


def test_scanning_badge_blinks():
    reporter, _ = _make_reporter()
    reporter.set_scanning(True)
    reporter._blink_on = True
    reporter._blink_last = 0.0
    reporter._tick_pause_blink()
    assert reporter._blink_on is False


def test_set_footer_status_accepts_scanning():
    reporter, _ = _make_reporter()
    reporter.set_footer_status("SCANNING")
    assert reporter._footer_status == "SCANNING"


def test_scope_header_tracks_done_and_total():
    reporter, _ = _make_reporter()
    try:
        reporter.begin_scope(
            "s1", "Discovery (album)", total=300
        )
        reporter.update_scope("s1", done=137, failed=2)
        scope = reporter._scopes.state("s1")
        assert scope is not None and scope.header_visible
        task = reporter._scope_progress.tasks[scope.row_id]
        assert task.total == 300
        assert task.completed == 137
        assert task.fields["kind"] == "task"
    finally:
        reporter.stop()


def test_single_item_scope_has_no_header_row():
    reporter, _ = _make_reporter()
    try:
        reporter.begin_scope("s2", "Get Lucky", total=1)
        reporter.start_task(
            "f1", "Get Lucky", scope_id="s2"
        )
        scope = reporter._scopes.state("s2")
        assert scope is not None and not scope.header_visible
        task = reporter._progress.tasks[
            reporter._tasks["f1"]
        ]
        assert task.fields["kind"] == "file"
        assert task.fields["scope_id"] == "s2"
        assert task.fields["marker"].plain == "[1]"
    finally:
        reporter.stop()


def test_failed_file_outcome_tracks_scope_active():
    reporter, _ = _make_reporter()
    try:
        reporter.begin_scope("s3", "Album", total=4)
        reporter.start_task("f1", "Track 1", scope_id="s3")
        scope = reporter._scopes.state("s3")
        assert scope is not None and scope.active == 1
        reporter.finish_task("f1", outcome="failed")
        assert "f1" not in reporter._tasks
        assert scope.active == 0
        assert reporter._scopes.for_file("f1") is None
    finally:
        reporter.stop()


def test_retire_finished_drops_finished_scopes_and_file_rows():
    reporter, _ = _make_reporter()
    try:
        reporter.begin_scope("s1", "Album", total=4)
        reporter.start_task("f1", "Track 1", scope_id="s1")
        reporter.finish_task("f1", outcome="failed")
        reporter.end_scope("s1", failed=1, phase="done")
        assert reporter._scopes.state("s1").header_visible

        reporter.retire_finished()

        scope = reporter._scopes.state("s1")
        assert scope.dismissed is True
        assert scope.retired is True
        assert scope.header_visible is False
        assert reporter._tasks == {}
        assert reporter._scopes.hidden_summary() == (0, 0, 0)
    finally:
        reporter.stop()


def test_scanning_scope_keeps_header_with_single_item():
    reporter, _ = _make_reporter()
    try:
        reporter.begin_scope(
            "integrity-scan", "Video integrity scan", total=1
        )
        reporter.update_scope(
            "integrity-scan", done=0, phase="scanning"
        )
        scope = reporter._scopes.state("integrity-scan")
        assert scope is not None and scope.header_visible
    finally:
        reporter.stop()


def test_retired_scope_id_is_reopened_by_begin():
    reporter, _ = _make_reporter()
    try:
        reporter.begin_scope(
            "integrity-scan", "Audio integrity scan", total=9
        )
        reporter.update_scope("integrity-scan", done=9)
        reporter.end_scope("integrity-scan", phase="done")
        reporter.retire_finished()
        reporter.begin_scope(
            "integrity-scan", "Video integrity scan", total=4
        )
        reporter.update_scope(
            "integrity-scan", done=0, phase="scanning"
        )
        scope = reporter._scopes.state("integrity-scan")
        assert scope is not None
        assert scope.dismissed is False
        assert scope.retired is False
        assert scope.done == 0
        assert scope.header_visible is True
    finally:
        reporter.stop()


def test_retire_finished_keeps_running_scope():
    reporter, _ = _make_reporter()
    try:
        reporter.begin_scope("s1", "Album", total=4)
        reporter.end_scope("s1", failed=3, phase="cancelled")
        reporter.begin_scope("s2", "Next", total=4)

        reporter.retire_finished()

        assert reporter._scopes.state("s1").retired is True
        alive = reporter._scopes.state("s2")
        assert alive.retired is False
        assert alive.dismissed is False
        assert alive.header_visible is True
    finally:
        reporter.stop()


def test_scope_row_drops_active_counter():
    from rich.progress import Progress

    from infra.progress_scope import MixedDescriptionColumn

    progress = Progress()
    row = progress.add_task(
        "Album", total=4, kind="task", active=2, failed=1
    )
    plain = MixedDescriptionColumn("x").render(
        progress.tasks[row]
    ).plain
    assert "active" not in plain
    assert "1 failed" in plain


def test_long_title_is_not_pre_truncated():
    reporter, _ = _make_reporter()
    try:
        title = "T" * 80
        reporter.start_task("t1", title)
        assert reporter._task_titles["t1"] == title
        shown = reporter._progress.tasks[
            reporter._tasks["t1"]
        ].description
        assert len(shown) == 80
    finally:
        reporter.stop()


def test_progress_row_uses_full_width():
    stream = StringIO()
    reporter = RichReporter(
        console=Console(
            file=stream, force_terminal=False, width=200
        )
    )
    try:
        reporter.begin_scope("s1", "Album", total=4)
        reporter.start_task("f1", "Track", scope_id="s1")
        reporter._console.print(
            reporter._progress.get_renderable()
        )
        widest = max(
            len(line) for line in stream.getvalue().splitlines()
        )
        assert widest > 150
    finally:
        reporter.stop()


def test_finish_task_records_scope_duration():
    reporter, _ = _make_reporter()
    now = [100.0]
    reporter._clock = lambda: now[0]
    try:
        reporter.begin_scope("s1", "Album", total=2)
        reporter.start_task("f1", "Track", scope_id="s1")
        now[0] = 112.0
        reporter.finish_task("f1")
        scope = reporter._scopes.state("s1")
        assert scope is not None
        assert scope.durations == [12.0]
    finally:
        reporter.stop()


def test_set_concurrency_provider_forwards_to_scopes():
    reporter, _ = _make_reporter()
    provider = lambda: 3
    try:
        reporter.set_concurrency_provider(provider)
        assert reporter._scopes._concurrency is provider
    finally:
        reporter.stop()


def test_update_task_feeds_scope_progress():
    reporter, _ = _make_reporter()
    try:
        reporter.begin_scope("s1", "Album", total=4)
        reporter.start_task("f1", "Track", scope_id="s1")
        reporter.update_task("f1", 50.0)
        scope = reporter._scopes.state("s1")
        assert scope is not None
        assert scope.active_pct["f1"] == 50.0
        task = reporter._scope_progress.tasks[scope.row_id]
        assert task.completed == 0.5
        assert task.fields["done"] == 0
        reporter.update_task("f1", 5.0)
        assert scope.active_pct["f1"] == 5.0
        assert task.completed == 0.05
    finally:
        reporter.stop()


def test_scope_columns_show_percent_then_done_counter():
    from rich.progress import Progress

    from infra.progress_scope import (
        MixedTimeColumn,
        MixedValueColumn,
    )

    progress = Progress()
    row = progress.add_task(
        "Album",
        total=10,
        completed=3.7,
        done=3,
        kind="task",
    )
    task = progress.tasks[row]
    assert MixedValueColumn().render(task).plain == "37%"
    assert MixedTimeColumn().render(task).plain == "3/10"


def test_eleven_scopes_reserve_the_summary_row():
    reporter, _ = _make_reporter()
    try:
        for index in range(_TASKS_VISIBLE + 1):
            reporter.begin_scope(
                f"s{index}", f"s{index}", total=5
            )
        hidden = _TASKS_VISIBLE + 1 - (_TASKS_VISIBLE - 1)
        assert reporter._scopes.visible_rows() == _TASKS_VISIBLE - 1
        row = _task_by_id(
            reporter, reporter._scopes._summary_row_id
        )
        assert row.description == f"+ {hidden} tasks"
        assert row.total == hidden * 5
        assert row.fields["kind"] == "summary"
        assert "time_mode" not in row.fields
    finally:
        reporter.stop()


def test_hidden_failure_shows_in_summary_row():
    reporter, _ = _make_reporter()
    try:
        for index in range(_TASKS_VISIBLE + 1):
            reporter.begin_scope(
                f"s{index}", f"s{index}", total=5
            )
        reporter.end_scope(
            f"s{_TASKS_VISIBLE}", failed=1, phase="failed"
        )
        hidden = _TASKS_VISIBLE + 1 - (_TASKS_VISIBLE - 1)
        row = _task_by_id(
            reporter, reporter._scopes._summary_row_id
        )
        assert (
            row.description
            == f"+ {hidden} tasks · 1 failed item"
        )
    finally:
        reporter.stop()


def test_summary_row_unknown_total_shows_ellipsis():
    from infra.progress_scope import MixedValueColumn

    reporter, _ = _make_reporter()
    try:
        for index in range(_TASKS_VISIBLE):
            reporter.begin_scope(
                f"s{index}", f"s{index}", total=5
            )
        reporter.begin_scope("open", "open", total=None)
        row = _task_by_id(
            reporter, reporter._scopes._summary_row_id
        )
        assert row.total is None
        assert MixedValueColumn().render(row).plain == "…"
    finally:
        reporter.stop()


def test_countdown_format_uses_hh_mm_ss():
    from infra.progress import _format_countdown

    assert _format_countdown(65.0) == "00:01:05"
    assert _format_countdown(3661.0) == "01:01:01"
    assert _format_countdown(0.0) == "00:00:00"


def test_timed_pause_shows_countdown_badge():
    from infra import themes as theme

    reporter, _ = _make_reporter()
    reporter.set_pause_deadline(time.time() + 66)
    assert reporter._footer_status == "PAUSED"
    assert (
        reporter._progress_panel.border_style
        == theme.BORDER_STYLE_ALERT
    )
    # Pin the deadline: the badge floors seconds, so 65.5 s
    # must read 00:01:05 regardless of clock resolution.
    reporter._pause_deadline = time.monotonic() + 65.5
    assert reporter._badge_display() == "00:01:05"
    reporter.set_pause_deadline(None)
    assert reporter._badge_display() == ""
    assert reporter._footer_status == ""
    assert reporter._progress_panel.border_style == theme.BORDER_STYLE


def test_timed_pause_expires_in_the_tick():
    from infra import themes as theme

    reporter, _ = _make_reporter()
    reporter.set_pause_deadline(time.time() + 5)
    reporter._pause_deadline = time.monotonic() - 1.0
    reporter._tick_pause_blink()
    assert reporter._badge_display() == ""
    assert reporter._footer_status == ""
    assert reporter._progress_panel.border_style == theme.BORDER_STYLE


def test_user_pause_wins_over_the_countdown():
    reporter, _ = _make_reporter()
    reporter.set_paused(True)
    reporter.set_pause_deadline(time.time() + 30)
    assert reporter._badge_display() == "PAUSED"
    assert reporter._footer_status == "PAUSED"


def test_scanning_badge_wins_over_the_countdown():
    reporter, _ = _make_reporter()
    reporter.set_pause_deadline(time.time() + 30)
    reporter.set_scanning(True)
    assert reporter._badge_display() == "SCANNING"


def test_marker_column_has_a_fixed_width():
    reporter, _ = _make_reporter()
    column = reporter._scope_progress.columns[0].get_table_column()
    assert (column.min_width, column.max_width) == (4, 4)
    assert column.justify == "right"


def test_value_columns_are_right_aligned():
    reporter, _ = _make_reporter()
    value = reporter._progress.columns[5].get_table_column()
    timer = reporter._progress.columns[6].get_table_column()
    assert value.justify == "right"
    assert timer.justify == "right"


def test_reused_lane_returns_to_the_fetching_state():
    reporter, _ = _make_reporter()
    try:
        reporter.start_task("a", "A")
        reporter.update_task("a", 42.0)
        reporter.finish_task("a")
        reporter.start_task("b", "B")
        row = reporter._progress.tasks[reporter._tasks["b"]]
        assert row.total is None
        assert row.finished is False
        assert row.completed == 0
        reporter.update_task("b", 5.0)
        assert row.total == 100
    finally:
        reporter.stop()


def test_zero_percent_update_keeps_the_fetching_state():
    reporter, _ = _make_reporter()
    try:
        reporter.start_task("b", "B")
        reporter.update_task("b", 0.0)
        row = reporter._progress.tasks[reporter._tasks["b"]]
        assert row.total is None
        assert reporter._task_states["b"] == "waiting"
    finally:
        reporter.stop()


def test_summary_row_stays_after_the_visible_headers():
    reporter, _ = _make_reporter()
    try:
        for index in range(_TASKS_VISIBLE + 1):
            reporter.begin_scope(
                f"s{index}", f"s{index}", total=5
            )
        reporter.start_task("f1", "t", scope_id="s0")
        reporter.start_task("f2", "t", scope_id="s0")
        reporter.finish_task("f1")
        reporter.finish_task("f2")
        visible = [
            task.id
            for task in reporter._scope_progress.tasks
            if task.visible
        ]
        assert visible[-1] == reporter._scopes._summary_row_id
    finally:
        reporter.stop()


def test_header_window_reserves_the_concurrency_slots():
    reporter, _ = _make_reporter()
    try:
        reporter.set_concurrency_provider(lambda: 4)
        for index in range(10):
            reporter.begin_scope(
                f"s{index}", f"s{index}", total=5
            )
        reporter.start_task("f1", "t", scope_id="s0")
        assert reporter._scopes._header_cap() == 6
        reporter.finish_task("f1")
        assert reporter._scopes._header_cap() == 10
    finally:
        reporter.stop()


def test_tasks_keep_their_floor_on_high_pacing(monkeypatch):
    reporter, _ = _make_reporter()
    try:
        monkeypatch.setattr(
            Console, "height", property(lambda self: 20)
        )
        reporter.set_concurrency_provider(lambda: 12)
        for index in range(10):
            reporter.begin_scope(
                f"s{index}", f"s{index}", total=5
            )
        for index in range(12):
            reporter.start_task(
                f"f{index}", f"f{index}", scope_id="s0"
            )
        assert reporter._scopes._header_cap() == 5
        assert reporter._scopes.visible_rows() == 4
        assert reporter._panel_size() == 10
    finally:
        reporter.stop()


def test_spinner_only_on_rows_holding_slots():
    reporter, _ = _make_reporter()
    try:
        reporter.begin_scope("s0", "Artist · 10 releases", total=100)
        reporter.begin_scope("s1", "Artist · 5 releases", total=50)
        reporter.start_task("f1", "track", scope_id="s0")
        column = reporter._scope_progress.columns[3]
        busy = _task_by_id(
            reporter, reporter._scopes.state("s0").row_id
        )
        idle = _task_by_id(
            reporter, reporter._scopes.state("s1").row_id
        )
        assert column.render(idle).plain.strip() == ""
        assert column.render(busy).plain in ("-", "\\", "|", "/")
        file_row = reporter._progress.tasks[reporter._tasks["f1"]]
        assert column.render(file_row).plain in (
            "-", "\\", "|", "/"
        )
    finally:
        reporter.stop()


def test_overflow_row_trails_the_file_lanes():
    reporter, _ = _make_reporter()
    try:
        for index in range(6):
            reporter.start_task(f"f{index}", f"f{index}")
        visible = [
            task.id
            for task in reporter._progress.tasks
            if task.visible
        ]
        assert visible[-1] == reporter._overflow_row
    finally:
        reporter.stop()


def test_every_active_download_gets_a_row_when_it_fits(monkeypatch):
    reporter, _ = _make_reporter()
    try:
        monkeypatch.setattr(
            Console, "height", property(lambda self: 28)
        )
        reporter.set_concurrency_provider(lambda: 6)
        reporter.begin_scope("s0", "Artist · 10 releases", total=100)
        for index in range(6):
            reporter.start_task(
                f"f{index}", f"f{index}", scope_id="s0"
            )
        row = next(
            t
            for t in reporter._progress.tasks
            if t.id == reporter._overflow_row
        )
        assert len(reporter._tasks) == 6
        assert row.visible is False
    finally:
        reporter.stop()


def test_overflow_tasks_are_seated_when_a_lane_frees_up(monkeypatch):
    reporter, _ = _make_reporter()
    try:
        reporter.set_concurrency_provider(lambda: 6)
        for index in range(6):
            reporter.start_task(f"f{index}", f"f{index}")
        assert len(reporter._tasks) == 4
        monkeypatch.setattr(
            Console, "height", property(lambda self: 28)
        )
        reporter._update_progress_title()
        row = next(
            t
            for t in reporter._progress.tasks
            if t.id == reporter._overflow_row
        )
        assert len(reporter._tasks) == 6
        assert row.visible is False
    finally:
        reporter.stop()
