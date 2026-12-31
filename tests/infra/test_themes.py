from __future__ import annotations

import re
from io import StringIO

from infra import themes

PALETTE_NAMES = (
    "BASE1", "BASE2", "BASE3", "BASE4",
    "YELLOW", "ORANGE", "RED", "MAGENTA", "BLUE", "CYAN", "GREEN",
    "LIME", "JADE", "INDIGO", "VIOLET", "PINK",
)


def test_paint_background_writes_sgr():
    stream = StringIO()
    assert themes.paint_background(stream) is True
    out = stream.getvalue()
    assert "\033[48;2;" in out
    assert "\033[2J\033[H" in out


def test_restore_background_writes_osc111():
    stream = StringIO()
    themes.restore_background(stream)
    assert "\033]111" in stream.getvalue()


def test_paint_background_swallows_io_error():
    class _Boom(StringIO):
        def write(self, _text):
            raise OSError("boom")

    assert themes.paint_background(_Boom()) is False


def test_restore_background_swallows_io_error():
    class _Boom(StringIO):
        def write(self, _text):
            raise OSError("boom")

    themes.restore_background(_Boom())  # must not raise


def test_footer_styles_defined():
    assert themes.FOOTER_BG_STYLE.startswith("on ")
    assert themes.FOOTER_TEXT_STYLE
    assert themes.FOOTER_KEY_STYLE
    assert themes.FOOTER_ALERT_STYLE


def test_footer_background_comes_from_palette():
    assert themes.FOOTER_BG_STYLE == f"on {themes.BASE1}"


def test_pause_alert_styles_defined():
    assert themes.FOOTER_TEXT_STYLE_ALERT == themes.YELLOW
    assert themes.FOOTER_KEY_STYLE_ALERT == themes.YELLOW
    assert themes.BORDER_STYLE_ALERT == themes.YELLOW
    assert themes.SPINNER_STYLE_PAUSED == themes.BASE2


def test_semantic_roles_have_no_hex_literals():
    palette = {getattr(themes, name) for name in PALETTE_NAMES}
    values = {
        name: value
        for name, value in vars(themes).items()
        if name.endswith("_STYLE") and isinstance(value, str)
    }
    values.update(
        {
            f"LOG_LEVEL_STYLES[{key}]": value
            for key, value in themes.LOG_LEVEL_STYLES.items()
        }
    )
    for name, value in values.items():
        for literal in re.findall(r"#[0-9a-fA-F]{6}", value):
            assert literal in palette, (
                f"{name} hardcodes {literal}; use a PALETTE name"
            )


def test_marker_palette_has_twelve_distinct_colors():
    styles = themes.TASK_MARKER_STYLES
    assert len(styles) == 12
    assert len(set(styles)) == 12
    assert set(styles) <= {
        getattr(themes, name) for name in PALETTE_NAMES
    }
