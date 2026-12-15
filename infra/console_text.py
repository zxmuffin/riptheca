"""Console-safe text normalization for the Rich UI layer.

Downloaded titles are arbitrary user data: fullwidth punctuation,
mathematical alphanumeric glyphs, zero-width marks, control bytes.
Rich measures such text with ``rich.cells`` wcwidth tables, while the
terminal font may advance those glyphs differently, so a line Rich
believes fits the console can still be wrapped by the terminal and
push the fixed-size layout around. Every string that reaches a panel
therefore passes through ``display_text`` first.
"""

from __future__ import annotations

import unicodedata

from rich.cells import cell_len

# Control, format, surrogate, private-use and unassigned code points
# have no printable advance: the terminal draws tofu or moves the
# cursor, which desynchronises the layout.
_DROPPED_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Co", "Cn"})

# A single-line panel entry must not contain line breaks.
_WHITESPACE_MAP = str.maketrans({"\n": " ", "\r": " ", "\t": " "})

ELLIPSIS = "..."


def display_text(value: object) -> str:
    """Return ``value`` folded to glyphs a terminal renders predictably.

    Applies NFKC, which maps mathematical alphanumerics
    (``U+1D643`` -> ``H``), fullwidth punctuation (``U+FF5C`` -> ``|``)
    and other compatibility variants onto their canonical forms, then
    drops code points with no printable advance and collapses
    whitespace runs to one space. Idempotent: applying it twice yields
    the same string.
    """
    text = unicodedata.normalize("NFKC", str(value))
    text = text.translate(_WHITESPACE_MAP)
    kept = [
        char
        for char in text
        if unicodedata.category(char) not in _DROPPED_CATEGORIES
    ]
    return " ".join("".join(kept).split())


def fit_display(value: object, max_cells: int) -> str:
    """Return ``value`` as display text no wider than ``max_cells`` cells.

    Truncation is measured with ``rich.cells.cell_len``, the same metric
    Rich uses for its own layout arithmetic, so the result cannot be
    wider than Rich believes it is. Wide characters are never split.
    """
    text = display_text(value)
    if max_cells <= 0:
        return ""
    if cell_len(text) <= max_cells:
        return text
    if max_cells <= len(ELLIPSIS):
        return ELLIPSIS[:max_cells]
    budget = max_cells - len(ELLIPSIS)
    used = 0
    kept: list[str] = []
    for char in text:
        width = cell_len(char)
        if used + width > budget:
            break
        kept.append(char)
        used += width
    return "".join(kept) + ELLIPSIS
