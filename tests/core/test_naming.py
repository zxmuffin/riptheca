"""Tests for core.naming."""

import pytest

from core.naming import (
    DATE_PLACEHOLDER,
    DATE_PREFIX_PLACEHOLDER,
    date_prefix,
    format_date,
    match_key,
    move_leading_article_to_end,
    strip_name_prefix,
    titles_differ,
)


def test_strip_name_prefix_drops_number_and_date():
    assert strip_name_prefix("01 - Track") == "Track"
    assert strip_name_prefix("2021.10.05 - Track") == "Track"
    assert strip_name_prefix("0000.00.00 - Track") == "Track"
    assert strip_name_prefix("Track") == "Track"


def test_match_key_folds_case_unicode_and_spaces():
    assert match_key("Song") == match_key(" song ")
    assert match_key("\uff33\uff4f\uff4e\uff47") == "song"
    assert match_key("A  B") == "a b"


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("20211005", "2021.10.05"),
        ("2021-10-05", "2021.10.05"),
        (None, "0000.00.00"),
        ("", "0000.00.00"),
        ("2021", "0000.00.00"),
    ],
)
def test_format_date(raw, expected):
    assert format_date(raw) == expected


def test_format_date_garbage_returns_placeholder():
    assert format_date("garbage") == DATE_PLACEHOLDER


def test_date_prefix_none():
    assert date_prefix(None) == DATE_PREFIX_PLACEHOLDER


def test_date_prefix_value():
    assert date_prefix("20211005") == "2021.10.05 - "


def test_prefix_placeholder_constant_consistency():
    assert DATE_PREFIX_PLACEHOLDER == DATE_PLACEHOLDER + " - "


def test_titles_differ_detects_rewritten_title():
    assert titles_differ(
        "HEAVENLY JUMPSTYLE (Ultra Slowed)",
        "HEAVENLY JUMPSTYLE | CHEL x KOKUSHIBO | TIKTOK EDIT",
    ) is True


def test_titles_differ_tolerates_decorations_and_missing():
    assert titles_differ("Song", "Song (Official Video)") is False
    assert titles_differ("Song", "song") is False
    assert titles_differ("Song", "") is False
    assert titles_differ("Song", None) is False
    assert titles_differ(None, None) is False


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("The Toasters", "Toasters, The"),
        ("the beatles", "beatles, The"),
        ("THE BEATLES", "BEATLES, The"),
        ("The 1975", "1975, The"),
        ("The Band", "Band, The"),
        ("Tina Turner", "Tina Turner"),
        ("Thelonious Monk", "Thelonious Monk"),
        ("Them Crooked Vultures", "Them Crooked Vultures"),
        ("The The", "The The"),
        ("Toasters, The", "Toasters, The"),
        ("", ""),
        (None, ""),
    ],
)
def test_move_leading_article_to_end(raw, expected):
    assert move_leading_article_to_end(raw) == expected
