"""Fixed color palette and semantic style roles built from it.

Multi-theme support is removed: every semantic role below is composed
from the named PALETTE constants, so a color changes in one place and
is never duplicated as a hex literal. Terminal background is painted
and restored explicitly via paint_background() / restore_background().
"""

from __future__ import annotations

import sys
from typing import TextIO

# ---- PALETTE ----
BASE1 = "#21262c"
BASE2 = "#4b5263"
BASE3 = "#a6acb9"
BASE4 = "#d8dee9"
# Chromatic colours follow the colour wheel from red.
RED = "#ec6066"
ORANGE = "#f97b57"
YELLOW = "#f9ae57"
LIME = "#b9d16b"
GREEN = "#8dc794"
JADE = "#5fc9a0"
CYAN = "#60b4b4"
BLUE = "#6699cc"
INDIGO = "#8b8ff0"
VIOLET = "#b39ddb"
MAGENTA = "#c695c6"
PINK = "#e58bb4"

# ---- TERMINAL & PANELS ----
TERMINAL_BG_STYLE = BASE1
PANEL_BG_STYLE = f"on {BASE1}"
BORDER_STYLE = BASE2
BORDER_STYLE_ALERT = YELLOW

# ---- SEPARATOR LINE ----
SEPARATOR_STYLE = BASE2

# ---- TEXT ----
TEXT_COLUMN_STYLE = BASE3
TEXT_DIM_STYLE = BASE3
WAITING_STYLE = BASE3

# ---- INFO PANEL ----
TIMESTAMP_STYLE = BASE2
LOG_LEVEL_STYLES: dict[str, str] = {
    "info": BASE3,
    "success": GREEN,
    "warning": YELLOW,
    "error": RED,
    "milestone": CYAN,
}

# ---- DOWNLOADS: PROGRESS BAR ----
PROGRESS_BAR_BG_ACTIVE_STYLE = f"{BASE2} on {BASE1}"
PROGRESS_BAR_BG_FETCH_STYLE = f"on {BASE1}"
PROGRESS_BAR_ACTIVE_STYLE = YELLOW
PROGRESS_BAR_FETCH_STYLE = BASE2
PROGRESS_BAR_FINISHED_STYLE = GREEN

# ---- DOWNLOADS: PROGRESS VALUE / TASK PROGRESS ----
PROGRESS_ACTIVE_STYLE = YELLOW
PROGRESS_FINISHED_STYLE = GREEN
PROGRESS_VALUE_ACTIVE_STYLE = YELLOW
PROGRESS_VALUE_FINISHED_STYLE = GREEN

# ---- DOWNLOADS: SPINNER & TIMER ----
SPINNER_STYLE = CYAN
SPINNER_STYLE_PAUSED = BASE2
TIME_ACTIVE_STYLE = CYAN
TIME_FINISHED_STYLE = BASE2

# ---- DOWNLOADS: SEPARATOR COUNTERS ----
COUNTER_DECOR_STYLE = BASE2
COUNTER_QUEUED_STYLE = BASE2
COUNTER_ACTIVE_STYLE = YELLOW
COUNTER_FINISHED_STYLE = GREEN
COUNTER_FAILED_STYLE = RED
COUNTER_TOTAL_STYLE = BASE2

# ---- DOWNLOADS: TASK SCOPES ----
TASK_BAR_ACTIVE_STYLE = BLUE
TASK_BAR_FINISHED_STYLE = GREEN
TASK_FAILED_STYLE = RED
TASK_CANCELLED_STYLE = f"dim {RED}"
TASK_MARKER_STYLES = (
    BLUE, ORANGE, CYAN, MAGENTA, GREEN, YELLOW,
    VIOLET, LIME, PINK, JADE, RED, INDIGO,
)

# ---- STARTUP INFO LINES ----
INIT_LINE1_STYLE = CYAN
INIT_LINE2_STYLE = CYAN
INIT_LINE3_STYLE = GREEN

# ---- INLINE PROMPTS ----
PROMPT_INPUT_STYLE = f"reverse {MAGENTA}"
PROMPT_ACK_LABEL_STYLE = BASE3
PROMPT_ACK_CONFIRMED_STYLE = GREEN
PROMPT_ACK_DISCARDED_STYLE = YELLOW

# ---- FOOTER ----
FOOTER_BG_STYLE = f"on {BASE1}"
FOOTER_TEXT_STYLE = BASE3
FOOTER_KEY_STYLE = BASE4
FOOTER_ALERT_STYLE = f"reverse {YELLOW}"
FOOTER_TEXT_STYLE_ALERT = YELLOW
FOOTER_KEY_STYLE_ALERT = YELLOW
FOOTER_TEXT_STYLE_DIM = BASE2
FOOTER_KEY_STYLE_DIM = BASE2


def paint_background(stream: TextIO | None = None) -> bool:
    """Fill the terminal with TERMINAL_BG_STYLE via SGR 48 + clear.

    Best-effort: returns True on success, False on any I/O error.
    """
    out = stream if stream is not None else sys.stdout
    try:
        r = int(TERMINAL_BG_STYLE[1:3], 16)
        g = int(TERMINAL_BG_STYLE[3:5], 16)
        b = int(TERMINAL_BG_STYLE[5:7], 16)
        out.write(f"\033[48;2;{r};{g};{b}m\033[2J\033[H")
        out.flush()
        return True
    except Exception:  # noqa: BLE001 - terminal quirks are best-effort
        return False


def restore_background(stream: TextIO | None = None) -> None:
    """Reset terminal background via OSC 111 + clear (best-effort)."""
    out = stream if stream is not None else sys.stdout
    try:
        out.write("\033]111\033\\\033[2J\033[H")
        out.flush()
    except Exception:  # noqa: BLE001 - terminal quirks are best-effort
        pass
