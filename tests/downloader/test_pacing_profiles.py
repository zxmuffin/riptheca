from __future__ import annotations

from unittest import mock

import pytest

from downloader import pacing_profiles as pacing
from infra.config import DEFAULTS, HARD_MAX_CONCURRENT_DOWNLOADS


def test_profiles_cover_the_same_keys():
    for name, table in pacing.PROFILES.items():
        assert set(table) == set(pacing.PROFILE_KEYS), name


def test_profile_keys_exist_in_defaults():
    assert all(key in DEFAULTS for key in pacing.PROFILE_KEYS)


def test_high_profile_is_the_defaults():
    assert pacing.PROFILES["high"] == {
        key: DEFAULTS[key] for key in pacing.PROFILE_KEYS
    }


@pytest.mark.parametrize("name", sorted(pacing.PROFILES))
def test_profile_values_are_internally_consistent(name):
    table = pacing.PROFILES[name]
    assert table["fragment_budget"] >= table["max_concurrent_downloads"]
    assert (
        table["audio_max_sleep_interval"]
        >= table["audio_min_sleep_interval"]
    )
    assert table["max_sleep_interval"] >= table["min_sleep_interval"]
    assert (
        1
        <= table["max_concurrent_downloads"]
        <= HARD_MAX_CONCURRENT_DOWNLOADS
    )
    assert 1 <= table["release_group_window"] <= 8
    for key in ("rate_limit_cooldown_minutes", "bot_cooldown_minutes"):
        rungs = [float(part) for part in table[key].split(",")]
        assert 1 <= len(rungs) <= 4
        assert all(rung > 0 for rung in rungs)


def test_ring_wraps_in_both_directions():
    assert pacing.step("config", 1) == "low"
    assert pacing.step("low", 1) == "medium"
    assert pacing.step("medium", 1) == "high"
    assert pacing.step("high", 1) == "config"
    assert pacing.step("config", -1) == "high"
    assert pacing.step("high", -1) == "medium"


def test_unknown_state_starts_from_config():
    assert pacing.step("bogus", 1) == "low"


def test_overrides_are_empty_for_config_and_copied():
    assert pacing.overrides("config") == {}
    table = pacing.overrides("low")
    table["max_downloads_per_hour"] = 99999
    assert pacing.PROFILES["low"]["max_downloads_per_hour"] == 300


def test_switcher_starts_on_low_and_cycles():
    config = mock.Mock()
    downloader = mock.Mock()
    progress = mock.Mock()
    switcher = pacing.ProfileSwitcher(config, downloader, progress)

    assert switcher.hint() == "F4/F5 Pacing [low]"
    config.set_session_overrides.assert_called_once_with(
        pacing.PROFILES["low"]
    )
    downloader.refresh_pacing.assert_called_once()
    progress.log.assert_not_called()

    switcher.cycle(1)

    config.set_session_overrides.assert_called_with(
        pacing.PROFILES["medium"]
    )
    progress.set_hotkey_hint.assert_called_with(
        "f4", "F4/F5 Pacing [medium]"
    )
    progress.log.assert_called_with(
        "milestone", "Pacing profile: medium"
    )
    assert switcher.hint() == "F4/F5 Pacing [medium]"

    switcher.cycle(-1)
    switcher.cycle(-1)

    config.clear_session_overrides.assert_called_once()
    assert switcher.hint() == "F4/F5 Pacing [config]"
