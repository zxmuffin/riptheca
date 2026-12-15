"""Tests for core.thumbnails."""

from __future__ import annotations

import pytest

from core.thumbnails import pick_thumbnail


@pytest.mark.parametrize(
    "source,expected",
    [
        ({"thumbnail": "https://x"}, "https://x"),
        (
            {"thumbnail": "https://x", "thumbnails": [{"url": "a"}]},
            "https://x",
        ),
        (
            {
                "thumbnail": "",
                "thumbnails": [{"url": "a"}, {"url": "b"}],
            },
            "b",
        ),
        (
            {"thumbnail": None, "thumbnails": [{"url": "a"}]},
            "a",
        ),
        ({"thumbnails": [{"url": "a"}, {"url": "b"}]}, "b"),
        ({"thumbnails": [None, {"url": "a"}]}, "a"),
        ({"thumbnails": [{"url": ""}, {"url": "b"}]}, "b"),
        ({"thumbnails": []}, None),
        ({}, None),
        (None, None),
    ],
)
def test_pick_thumbnail(source, expected):
    assert pick_thumbnail(source) == expected
