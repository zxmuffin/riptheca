from __future__ import annotations

from infra.progress import (
    _StyledBarColumn,
    _StyledTaskProgressColumn,
    _StyledTimeRemainingColumn,
)
from infra.rich_widgets import (
    PausedSpinnerColumn,
    StyledBarColumn,
    StyledTaskProgressColumn,
    StyledTimeRemainingColumn,
    StyledUpdaterBarColumn,
    StyledUpdaterProgressColumn,
    UpdaterTimeColumn,
)
from infra.updater import (
    _StyledUpdaterBarColumn,
    _StyledUpdaterProgressColumn,
    _UpdaterTimeColumn,
)


def test_rich_widgets_reexport_from_progress():
    assert _StyledBarColumn is StyledBarColumn
    assert _StyledTaskProgressColumn is StyledTaskProgressColumn
    assert _StyledTimeRemainingColumn is StyledTimeRemainingColumn


def test_rich_widgets_reexport_from_updater():
    assert _StyledUpdaterBarColumn is StyledUpdaterBarColumn
    assert _StyledUpdaterProgressColumn is StyledUpdaterProgressColumn
    assert _UpdaterTimeColumn is UpdaterTimeColumn


def test_paused_spinner_renders_static_cell():
    from rich.progress import Progress

    column = PausedSpinnerColumn()
    progress = Progress()
    task_id = progress.add_task(
        "x", total=100, completed=10, paused=True
    )
    from infra import themes as theme

    cell = column.render(progress.tasks[task_id])
    assert cell.plain == "·"
    assert cell.style == theme.SPINNER_STYLE_PAUSED
    # Latin-1 only: U+23F8 is absent from console fonts (tofu box).
    assert cell.plain.encode("latin-1")


def test_paused_time_column_renders_frozen_value():
    from rich.progress import Progress

    column = StyledTimeRemainingColumn()
    progress = Progress()
    task_id = progress.add_task(
        "x", total=100, completed=10, paused=True
    )
    assert (
        column.render(progress.tasks[task_id]).plain == "--:--:--"
    )


def test_time_column_marks_postprocess_as_active_unknown():
    from rich.progress import Progress

    from infra import themes as theme

    column = StyledTimeRemainingColumn()
    progress = Progress()
    task_id = progress.add_task(
        "x", total=100, completed=99.9, postprocess=True
    )
    cell = column.render(progress.tasks[task_id])
    assert cell.plain == "--:--:--"
    assert cell.style == theme.TIME_ACTIVE_STYLE
