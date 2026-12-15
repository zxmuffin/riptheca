"""Shared Rich progress column subclasses (D2-6 consolidation).

The six columns below are verbatim copies of the former private
classes in infra/progress.py and infra/updater.py; they differ only
in which theme styles they apply, so no logic is unified here.
"""

from __future__ import annotations

from rich.progress import (
    BarColumn,
    SpinnerColumn,
    TaskProgressColumn,
    TimeRemainingColumn,
)
from rich.text import Text

from infra import themes as theme


class PausedSpinnerColumn(SpinnerColumn):
    """SpinnerColumn that renders a static cell for paused tasks."""

    def render(self, task):
        if task.fields.get("paused"):
            return Text("·", style=theme.SPINNER_STYLE_PAUSED)
        return super().render(task)


class StyledBarColumn(BarColumn):
    """BarColumn preconfigured with themed fetch/active/finished styles."""

    def __init__(self, **kwargs):
        kwargs.setdefault("pulse_style", theme.PROGRESS_BAR_FETCH_STYLE)
        kwargs.setdefault("complete_style", theme.PROGRESS_BAR_ACTIVE_STYLE)
        kwargs.setdefault("finished_style", theme.PROGRESS_BAR_FINISHED_STYLE)
        super().__init__(**kwargs)

    def render(self, task):
        if task.total is None:  # fetch/pulse
            bg = theme.PROGRESS_BAR_BG_FETCH_STYLE
            style = bg[len("on "):] if bg.startswith("on ") else bg
        else:  # active/finished
            style = theme.PROGRESS_BAR_BG_ACTIVE_STYLE  # keep "on ..."
        old = self.style
        self.style = style
        try:
            return super().render(task)
        finally:
            self.style = old


class StyledUpdaterBarColumn(BarColumn):
    """BarColumn whose gradient rests at the panel bg colour (BP47)."""

    def render(self, task):
        if task.total is None:
            bg = theme.PROGRESS_BAR_BG_FETCH_STYLE
            style = bg[len("on "):] if bg.startswith("on ") else bg
        else:
            style = theme.PROGRESS_BAR_BG_ACTIVE_STYLE
        old = self.style
        self.style = style
        try:
            return super().render(task)
        finally:
            self.style = old


class StyledTaskProgressColumn(TaskProgressColumn):
    """TaskProgressColumn using PROGRESS_ACTIVE/FINISHED styles."""

    def render(self, task):
        text = super().render(task)
        style = (
            theme.PROGRESS_FINISHED_STYLE
            if task.finished
            else theme.PROGRESS_ACTIVE_STYLE
        )
        text.stylize(style)
        return text


class StyledUpdaterProgressColumn(TaskProgressColumn):
    """TaskProgressColumn that applies value style with panel bg."""

    def render(self, task):
        text = super().render(task)
        bg = theme.PANEL_BG_STYLE
        style = (
            f"{theme.PROGRESS_VALUE_FINISHED_STYLE} {bg}"
            if task.finished
            else f"{theme.PROGRESS_VALUE_ACTIVE_STYLE} {bg}"
        )
        text.stylize(style)
        return text


class StyledTimeRemainingColumn(TimeRemainingColumn):
    """TimeRemainingColumn with a finished placeholder and timer style."""

    def render(self, task):
        if task.fields.get("paused"):
            return Text("--:--:--", style=theme.TIME_FINISHED_STYLE)
        if task.fields.get("postprocess"):
            return Text("--:--:--", style=theme.TIME_ACTIVE_STYLE)
        if task.finished:
            return Text("-:--:--", style=theme.TIME_FINISHED_STYLE)
        text = super().render(task)
        text.stylize(theme.TIME_ACTIVE_STYLE)
        return text


class UpdaterTimeColumn(TimeRemainingColumn):
    """TimeRemainingColumn that paints with the active timer style."""

    def render(self, task):
        text = super().render(task)
        bg = theme.PANEL_BG_STYLE
        text.stylize(f"{theme.TIME_ACTIVE_STYLE} {bg}")
        return text
