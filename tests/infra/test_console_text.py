from __future__ import annotations

from rich.cells import cell_len

from infra.console_text import display_text, fit_display


def _math_bold_italic(text: str) -> str:
    """Render ASCII capitals as Mathematical Sans-Serif Bold Italic."""
    return "".join(
        chr(0x1D63C + ord(char) - ord("A")) if "A" <= char <= "Z" else char
        for char in text
    )


def test_display_text_folds_math_alphanumerics():
    assert display_text(_math_bold_italic("HEAVENLY JUMPSTYLE")) == (
        "HEAVENLY JUMPSTYLE"
    )


def test_display_text_folds_fullwidth_punctuation():
    assert display_text("A \uff5c B \uff08slow\uff09") == "A | B (slow)"


def test_display_text_drops_control_and_zero_width():
    assert display_text("a\x07b\u200bc\ufeffd") == "abcd"


def test_display_text_collapses_whitespace_and_newlines():
    assert display_text("a\n\tb   c") == "a b c"


def test_display_text_keeps_cjk_and_emoji():
    assert display_text("\u65e5\u672c\u8a9e \U0001f3b5") == (
        "\u65e5\u672c\u8a9e \U0001f3b5"
    )


def test_display_text_is_idempotent():
    reported = (
        f"{_math_bold_italic('HEAVENLY')} \uff5c "
        f"{_math_bold_italic('TIKTOK')} \uff5c"
    )
    once = display_text(reported)
    assert display_text(once) == once
    assert display_text(reported) == "HEAVENLY | TIKTOK |"


def test_fit_display_keeps_text_that_fits():
    assert fit_display("Song", 50) == "Song"


def test_fit_display_truncates_to_cell_budget():
    result = fit_display(_math_bold_italic("X" * 40), 20)
    assert result.endswith("...")
    assert cell_len(result) <= 20


def test_fit_display_never_splits_a_wide_char():
    result = fit_display("\u65e5\u672c\u8a9e\u65e5\u672c\u8a9e", 8)
    assert result == "\u65e5\u672c..."
    assert cell_len(result) <= 8


def test_fit_display_handles_tiny_budgets():
    assert fit_display("abc", 0) == ""
    assert fit_display("abcdef", 2) == ".."
