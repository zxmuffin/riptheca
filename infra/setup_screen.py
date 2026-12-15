"""Full-screen view for the component bootstrap phase.

The frame is a `rich.screen.Screen` filled with the panel background, so
every `Live` refresh shapes it to the current terminal size: a window
resize needs neither polling nor a repaint. Outside an interactive
terminal the screen is inert - state is still tracked, nothing renders -
which keeps redirected output and the test suite line-oriented.
"""

from __future__ import annotations

from collections.abc import Sequence

from rich.console import Console, Group
from rich.live import Live
from rich.padding import Padding
from rich.progress import Progress, TextColumn
from rich.screen import Screen
from rich.table import Column
from rich.text import Text

from infra import themes as theme
from infra.rich_widgets import (
    StyledUpdaterBarColumn,
    StyledUpdaterProgressColumn,
    UpdaterTimeColumn,
)

FETCHING = "fetching"
INSTALLING = "installing"
FINISHED = "finished"

_HINT = "Components are stored in bin/"
_REFRESH_RATE = 10


class SetupScreen:
    """Owns the viewport while required components are installed."""

    def __init__(
        self,
        console: Console,
        labels: Sequence[str],
        *,
        header: str,
    ) -> None:
        self._console = console
        self._header = header
        self._status = ""
        self._live: Live | None = None
        self._progress = Progress(
            TextColumn(
                "[progress.description]{task.description}",
                style=(
                    f"{theme.LOG_LEVEL_STYLES['info']} "
                    f"{theme.PANEL_BG_STYLE}"
                ),
                table_column=Column(
                    style=theme.PANEL_BG_STYLE,
                    no_wrap=True,
                    overflow="ellipsis",
                    min_width=16,
                ),
            ),
            StyledUpdaterBarColumn(
                complete_style=(
                    f"{theme.PROGRESS_BAR_ACTIVE_STYLE} "
                    f"{theme.PANEL_BG_STYLE}"
                ),
                pulse_style=(
                    f"{theme.PROGRESS_BAR_FETCH_STYLE} "
                    f"{theme.PANEL_BG_STYLE}"
                ),
                finished_style=(
                    f"{theme.PROGRESS_BAR_FINISHED_STYLE} "
                    f"{theme.PANEL_BG_STYLE}"
                ),
                style=theme.PROGRESS_BAR_BG_ACTIVE_STYLE,
                table_column=Column(
                    style=theme.PANEL_BG_STYLE, no_wrap=True
                ),
            ),
            StyledUpdaterProgressColumn(
                table_column=Column(
                    style=theme.PANEL_BG_STYLE, no_wrap=True
                ),
            ),
            UpdaterTimeColumn(
                table_column=Column(
                    style=theme.PANEL_BG_STYLE, no_wrap=True
                ),
            ),
            console=console,
            auto_refresh=False,
        )
        self._tasks = {
            label: self._progress.add_task(
                label, total=1, start=False
            )
            for label in labels
        }

    # -- lifecycle -------------------------------------------
    def start(self) -> None:
        """Open the alt-screen session (no-op without a terminal)."""
        if self._live is not None:
            return
        if (
            not self._console.is_terminal
            or self._console.is_dumb_terminal
        ):
            return
        self._live = Live(
            self.render(),
            console=self._console,
            screen=True,
            refresh_per_second=_REFRESH_RATE,
            vertical_overflow="crop",
        )
        self._live.start(refresh=True)

    def stop(self) -> None:
        """Close the alt-screen session; safe to call twice."""
        if self._live is None:
            return
        self._live.stop()
        self._live = None

    def __enter__(self) -> "SetupScreen":
        self.start()
        return self

    def __exit__(self, *exc_info: object) -> bool:
        self.stop()
        return False

    # -- state -----------------------------------------------
    def set_phase(self, label: str, phase: str) -> None:
        """Move a row into `phase`; unknown labels are ignored."""
        task_id = self._tasks.get(label)
        if task_id is None:
            return
        if phase == FETCHING:
            self._progress.start_task(task_id)
            self._set_total(task_id, 0)
            self._progress.update(task_id, completed=0)
        elif phase == INSTALLING:
            self._progress.update(task_id, total=100, completed=100)
            self._status = f"Installing {label}..."
        elif phase == FINISHED:
            self._progress.update(task_id, total=100, completed=100)
            self._status = ""
        self._sync()

    def set_total(self, label: str, total: int) -> None:
        """Switch a row from pulse to a real bar once size is known."""
        task_id = self._tasks.get(label)
        if task_id is None:
            return
        self._set_total(task_id, total)
        self._sync()

    def advance(self, label: str, amount: int) -> None:
        """Add received bytes; the next Live tick repaints the row."""
        task_id = self._tasks.get(label)
        if task_id is None or amount <= 0:
            return
        self._progress.update(task_id, advance=amount)

    def _set_total(self, task_id: int, total: int) -> None:
        """Set or clear a task total.

        Rich offers no public way to clear ``task.total``:
        ``update(total=None)`` means "keep" and ``reset(total=None)``
        reads None as "use current". Writing the field is the only
        way back to an indeterminate pulse.
        """
        self._progress.tasks[task_id].total = total or None

    # -- rendering -------------------------------------------
    def render(self) -> Screen:
        """Build the full-viewport frame; Screen paints the pad."""
        return Screen(
            Group(
                Padding(
                    Text(
                        self._header,
                        style=theme.LOG_LEVEL_STYLES["info"],
                    ),
                    (1, 2),
                ),
                Padding(self._progress, (0, 2)),
                Padding(
                    Text(
                        self._status,
                        style=theme.TEXT_DIM_STYLE,
                    ),
                    (1, 2),
                ),
                Padding(
                    Text(_HINT, style=theme.TEXT_DIM_STYLE),
                    (0, 2),
                ),
            ),
            style=theme.PANEL_BG_STYLE,
        )

    def _sync(self) -> None:
        if self._live is not None:
            self._live.update(self.render(), refresh=True)
