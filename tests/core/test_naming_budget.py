"""Tests for the filename path budget in core.naming."""

from core.naming import MAX_PATH_CHARS, fit_filename

# The real failing case: 84-char folder + 180-char track name.
FOLDER = (
    "C:\\Users\\zxgav\\Downloads\\opus\\P.O.D\\Albums\\"
    "2006 - Greatest Hits (The Atlantic Years)"
)
LONG_TITLE = (
    "13 - Truly Amazing (from The Passion of the Christ - Songs) "
    "[Original Songs Inspired by the Film] "
    "(from The Passion of the Christ - Songs; "
    "Original Songs Inspired by the Film)"
)


def test_short_name_is_unchanged():
    name = "13 - Will You.opus"
    assert fit_filename(FOLDER, name) == name


def test_long_name_fits_the_budget():
    name = f"{LONG_TITLE}.opus"
    result = fit_filename(FOLDER, name)
    assert len(FOLDER) + 1 + len(result) <= MAX_PATH_CHARS - 3


def test_long_name_keeps_track_prefix_and_extension():
    result = fit_filename(FOLDER, f"{LONG_TITLE}.opus")
    assert result.startswith("13 - ")
    assert result.endswith(".opus")


def test_long_name_truncation_is_deterministic():
    name = f"{LONG_TITLE}.opus"
    assert fit_filename(FOLDER, name) == fit_filename(FOLDER, name)


def test_truncated_name_has_no_trailing_dot_or_space():
    name = f"{LONG_TITLE}.  .opus"
    result = fit_filename(FOLDER, name)
    stem = result[:-len(".opus")]
    assert not stem.endswith((" ", "."))


def test_name_without_extension_is_truncated():
    long_title = "x" * 400
    result = fit_filename(FOLDER, long_title)
    assert len(FOLDER) + 1 + len(result) <= MAX_PATH_CHARS - 3


def test_impossible_budget_still_returns_a_name():
    result = fit_filename("C:\\" + "d" * 300, "13 - Song.opus")
    assert result
    assert result.endswith(".opus")


def test_date_prefix_is_preserved():
    name = "2021.10.05 - Very Long Song Title.opus"
    folder = "C:\\" + "d" * 200
    result = fit_filename(folder, name)
    assert result.startswith("2021.10.05 - ")
    assert result.endswith(".opus")


def test_impossible_budget_uses_track_hash_fallback():
    result = fit_filename("C:\\" + "d" * 300, "13 - Song.opus")
    assert result.startswith("track-")
    assert result.endswith(".opus")
    assert len(result) == len("track-") + 8 + len(".opus")


def test_impossible_budget_without_extension_uses_hash_fallback():
    result = fit_filename("C:\\" + "d" * 300, "13 - Song")
    assert result.startswith("track-")
    assert len(result) == len("track-") + 8


def test_overwrite_reserve_covers_three_digit_suffix():
    from core.naming import _OVERWRITE_RESERVE

    assert _OVERWRITE_RESERVE == 4
