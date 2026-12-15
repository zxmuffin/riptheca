from __future__ import annotations

import re

import pytest

from infra.version import APP_BUILD_DATE, APP_VERSION, version_parts


def test_version_constants_present():
    assert isinstance(APP_VERSION, str) and APP_VERSION
    assert isinstance(APP_BUILD_DATE, str) and APP_BUILD_DATE
    assert re.match(r"^\d+\.\d+\.\d+$", APP_VERSION)


def test_version_parts_pads_to_four_ints():
    assert version_parts("1.0.0") == (1, 0, 0, 0)
    assert version_parts("3.4") == (3, 4, 0, 0)
    assert version_parts("1.2.3.4") == (1, 2, 3, 4)


def test_version_parts_rejects_invalid():
    with pytest.raises(ValueError):
        version_parts("1.2.x")
    with pytest.raises(ValueError):
        version_parts("1.2.3.4.5")
