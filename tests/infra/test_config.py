from __future__ import annotations

import logging
from pathlib import Path

import pytest

import infra.config as config_module
from infra.config import (
    DEFAULTS,
    EXTENDED_KEYS,
    VISIBLE_KEYS,
    ConfigManager,
)


def _make_manager(tmp_path: Path, content: str | None = None) -> ConfigManager:
    path = tmp_path / "config.cfg"
    if content is not None:
        path.write_text(content, encoding="utf-8")
    return ConfigManager(path=path)


def test_defaults_count_and_types():
    assert len(DEFAULTS) == 73
    strings = sum(isinstance(v, str) for v in DEFAULTS.values())
    booleans = sum(isinstance(v, bool) for v in DEFAULTS.values())
    floats = sum(
        isinstance(v, float) and not isinstance(v, bool) for v in DEFAULTS.values()
    )
    ints = sum(
        isinstance(v, int) and not isinstance(v, bool) for v in DEFAULTS.values()
    )
    assert (strings, booleans, floats, ints) == (14, 26, 2, 31)
    assert len(VISIBLE_KEYS) == 37
    assert len(EXTENDED_KEYS) == 36
    assert DEFAULTS["separate_release_types"] is True
    assert DEFAULTS["batch_get_albums"] is True
    assert DEFAULTS["batch_get_eps"] is True
    assert DEFAULTS["batch_get_singles"] is True
    assert DEFAULTS["download_burst_minutes"] == 10
    assert DEFAULTS["release_group_window"] == 2
    assert DEFAULTS["audio_sleep_requests"] == 0.5
    assert DEFAULTS["audio_min_sleep_interval"] == 1
    assert DEFAULTS["audio_max_sleep_interval"] == 2
    assert DEFAULTS["rate_limit_cooldown_minutes"] == "20,40,60"
    assert DEFAULTS["bot_cooldown_minutes"] == "1,5,15"
    assert DEFAULTS["ytdlp_retries"] == 3
    assert DEFAULTS["ytdlp_fragment_retries"] == 3
    assert DEFAULTS["ytdlp_extractor_retries"] == 2
    assert DEFAULTS["max_downloads_per_hour"] == 1250
    assert DEFAULTS["music_embed_featured_artists"] is False
    assert DEFAULTS["folder_article_to_end"] is False
    assert DEFAULTS["music_embed_sort_tags"] is False
    assert DEFAULTS["video_date_prefix_playlist"] is True
    assert isinstance(DEFAULTS["sleep_requests"], float)
    assert DEFAULTS["clean_logs_on_start"] is True
    assert DEFAULTS["overwrite_broken"] is True


def test_overwrite_broken_follows_overwrite(tmp_path):
    _make_manager(tmp_path)
    lines = (tmp_path / "config.cfg").read_text(encoding="utf-8").splitlines()
    overwrite_at = lines.index("overwrite=continue")
    assert lines[overwrite_at + 1] == "overwrite_broken=true"


def test_validation_issue_for_web_embedded_client(tmp_path):
    manager = _make_manager(tmp_path, "youtube_client=web_embedded\n")
    issues = manager.get_validation_issues()
    assert any("web_embedded" in issue for issue in issues)


def test_validation_issue_for_visionos_client(tmp_path):
    manager = _make_manager(
        tmp_path, "youtube_audio_client=web_embedded,visionos\n"
    )
    issues = manager.get_validation_issues()
    assert any("visionos" in issue for issue in issues)


def test_validation_issues_empty_for_valid_config(tmp_path):
    manager = _make_manager(tmp_path)
    assert manager.get_validation_issues() == []


def test_validation_issues_populated_on_coercion_failure(tmp_path):
    manager = _make_manager(tmp_path, "sleep_requests=xyz\n")
    issues = manager.get_validation_issues()
    assert len(issues) == 1
    assert "sleep_requests" in issues[0]
    assert "xyz" in issues[0]
    assert manager.get("sleep_requests") == 0.5


def test_retired_legacy_keys_are_ignored_as_unknown(tmp_path):
    manager = _make_manager(
        tmp_path, "cookies_source=file\ncookies_file=/x\n"
    )
    assert manager.get("ytdlp_cookies_source") == ""
    assert manager.get("ytdlp_cookies_file") == ""
    issues = manager.get_validation_issues()
    assert any("unknown key 'cookies_source'" in issue for issue in issues)
    assert any("unknown key 'cookies_file'" in issue for issue in issues)


def test_validation_issues_populated_on_ytmusic_auth_reset(tmp_path):
    manager = _make_manager(tmp_path, "ytmusic_auth=browser\n")
    issues = manager.get_validation_issues()
    assert any("ytmusic_auth" in i for i in issues)


def test_validation_issues_cookies_browser_empty(tmp_path):
    manager = _make_manager(tmp_path, "ytdlp_cookies_source=browser\n")
    issues = manager.get_validation_issues()
    assert any("ytdlp_cookies_browser" in i for i in issues)


def test_validation_issues_cookies_file_empty(tmp_path):
    manager = _make_manager(tmp_path, "ytdlp_cookies_source=file\n")
    issues = manager.get_validation_issues()
    assert any("ytdlp_cookies_file" in i for i in issues)


def test_validation_issues_cookies_source_invalid(tmp_path):
    manager = _make_manager(tmp_path, "ytdlp_cookies_source=badvalue\n")
    issues = manager.get_validation_issues()
    assert any("ytdlp_cookies_source" in i for i in issues)


def test_validation_issues_cookies_valid_silent(tmp_path):
    manager = _make_manager(
        tmp_path,
        "ytdlp_cookies_source=browser\n"
        "ytdlp_cookies_browser=firefox\n",
    )
    assert manager.get_validation_issues() == []


def test_theme_key_is_reported_as_unknown(tmp_path):
    manager = _make_manager(tmp_path, "theme=dark\n")
    issues = manager.get_validation_issues()
    assert any(
        "unknown key" in issue and "theme" in issue for issue in issues
    )
    assert manager.get("debug") is False


def test_validation_issue_for_unknown_key(tmp_path):
    manager = _make_manager(
        tmp_path, "ytdlp_cookies_browzer=firefox\n"
    )
    issues = manager.get_validation_issues()
    assert any(
        "unknown key" in issue
        and "ytdlp_cookies_browzer" in issue
        for issue in issues
    )
    assert manager.get("ytdlp_cookies_browzer") is None


def test_invalid_value_issue_wording(tmp_path):
    manager = _make_manager(
        tmp_path, "max_concurrent_downloads=abc\n"
    )
    assert manager.get_validation_issues() == [
        "config.cfg: invalid value max_concurrent_downloads=abc — "
        "default 12 will be used instead"
    ]
    assert manager.get("max_concurrent_downloads") == 12


def test_invalid_video_remux_falls_back_to_default(tmp_path):
    manager = _make_manager(tmp_path, "video_remux=mkvv\n")
    issues = manager.get_validation_issues()
    assert any(
        "video_remux" in issue and "mkv" in issue for issue in issues
    )
    assert manager.get("video_remux") == "mkv"


def test_invalid_semantics_values_are_persisted_as_default(tmp_path):
    _make_manager(tmp_path)
    path = tmp_path / "config.cfg"
    text = path.read_text(encoding="utf-8").replace(
        "overwrite=continue", "overwrite=merge"
    ).replace("video_remux=mkv", "video_remux=mkvv")
    path.write_text(text, encoding="utf-8")
    manager = _make_manager(tmp_path)
    assert manager.get("overwrite") == "continue"
    assert manager.get("video_remux") == "mkv"
    rewritten = path.read_text(encoding="utf-8")
    assert "overwrite=continue" in rewritten
    assert "video_remux=mkv" in rewritten


def test_valid_video_remux_is_silent(tmp_path):
    manager = _make_manager(tmp_path, "video_remux=mp4\n")
    assert manager.get_validation_issues() == []
    assert manager.get("video_remux") == "mp4"


def test_extended_unknown_key_is_reported_as_issue(tmp_path):
    ext = tmp_path / "config_extended.cfg"
    ext.write_text("sleep_request=2.5\n", encoding="utf-8")
    manager = _make_manager(tmp_path, "extend_config=true\n")
    issues = manager.get_validation_issues()
    assert any(
        "config_extended.cfg" in issue
        and "unknown key" in issue
        and "sleep_request" in issue
        for issue in issues
    )


def test_validation_issues_overwrite_invalid(tmp_path):
    manager = _make_manager(tmp_path, "overwrite=merge\n")
    issues = manager.get_validation_issues()
    assert any("overwrite" in i for i in issues)


def test_download_stall_timeout_default():
    assert DEFAULTS["download_stall_timeout"] == 120
    assert isinstance(DEFAULTS["download_stall_timeout"], int)
    assert ConfigManager._coerce("download_stall_timeout", "90") == 90


def test_validation_issue_very_low_stall_timeout(tmp_path):
    manager = _make_manager(tmp_path, "download_stall_timeout=5\n")
    issues = manager.get_validation_issues()
    assert any(
        "download_stall_timeout" in i and "very low" in i
        for i in issues
    )
    # File value wins over DEFAULTS
    assert manager.get("download_stall_timeout") == 5


def test_validation_issue_negative_stall_timeout(tmp_path):
    manager = _make_manager(tmp_path, "download_stall_timeout=-5\n")
    issues = manager.get_validation_issues()
    assert any(
        "download_stall_timeout" in i and "must be >= 0" in i
        for i in issues
    )


def test_validation_no_issue_default_stall_timeout(tmp_path):
    manager = _make_manager(tmp_path)
    assert manager.get("download_stall_timeout") == 120
    issues = manager.get_validation_issues()
    assert not any("download_stall_timeout" in i for i in issues)


def test_validation_no_issue_zero_stall_timeout(tmp_path):
    manager = _make_manager(tmp_path, "download_stall_timeout=0\n")
    issues = manager.get_validation_issues()
    assert not any("download_stall_timeout" in i for i in issues)


def test_validate_semantics_accepts_float_stall_timeout(tmp_path):
    manager = _make_manager(tmp_path)
    manager._validation_issues.clear()
    manager._data["download_stall_timeout"] = 90.5
    manager._validate_semantics()
    assert not any(
        "download_stall_timeout" in i
        for i in manager.get_validation_issues()
    )

    manager._validation_issues.clear()
    manager._data["download_stall_timeout"] = 10.5
    manager._validate_semantics()
    assert any(
        "download_stall_timeout" in i and "very low" in i
        for i in manager.get_validation_issues()
    )


def test_get_validation_issues_returns_copy(tmp_path):
    manager = _make_manager(tmp_path, "sleep_requests=xyz\n")
    first = manager.get_validation_issues()
    first.append("mutated")
    second = manager.get_validation_issues()
    assert "mutated" not in second


def test_max_concurrent_downloads_default():
    assert DEFAULTS["max_concurrent_downloads"] == 12
    assert isinstance(DEFAULTS["max_concurrent_downloads"], int)


def test_fragment_keys_defaults():
    assert DEFAULTS["fragment_budget"] == 36
    assert DEFAULTS["max_fragments_per_file"] == 8
    assert "concurrent_fragments" not in DEFAULTS


def test_fragment_ceiling_above_budget_is_reported(tmp_path):
    issues = _make_manager(
        tmp_path,
        "fragment_budget=6\nmax_fragments_per_file=9\n",
    ).get_validation_issues()
    assert any("ceiling has no effect" in issue for issue in issues)


def test_fragment_budget_below_slots_is_reported(tmp_path):
    issues = _make_manager(
        tmp_path,
        "fragment_budget=3\nmax_concurrent_downloads=12\n",
    ).get_validation_issues()
    assert any("budget is inert" in issue for issue in issues)
    assert ConfigManager._coerce("max_concurrent_downloads", "8") == 8


def test_removed_concurrency_keys():
    assert "concurrent_downloads" not in DEFAULTS
    assert "download_concurrency" not in DEFAULTS


def test_youtube_client_defaults():
    assert DEFAULTS["youtube_client"] == "default"
    assert DEFAULTS["youtube_audio_client"] == "default"
    assert DEFAULTS["youtube_video_client"] == "default"


def test_job_retries_default():
    assert DEFAULTS["job_retries"] == 1
    assert isinstance(DEFAULTS["job_retries"], int)
    assert ConfigManager._coerce("job_retries", "3") == 3


def test_job_retry_sleep_seconds_default():
    assert DEFAULTS["job_retry_sleep_seconds"] == 8
    assert isinstance(DEFAULTS["job_retry_sleep_seconds"], int)
    assert (
        ConfigManager._coerce("job_retry_sleep_seconds", "12") == 12
    )


def test_batch_retry_passes_default():
    assert DEFAULTS["batch_retry_passes"] == 0
    assert isinstance(DEFAULTS["batch_retry_passes"], int)
    assert ConfigManager._coerce("batch_retry_passes", "2") == 2
    assert "retry_failed_pass" not in DEFAULTS


def test_ytdlp_retry_sleep_seconds_default():
    assert DEFAULTS["ytdlp_retry_sleep_seconds"] == 5
    assert isinstance(DEFAULTS["ytdlp_retry_sleep_seconds"], int)


def test_retired_retry_keys_are_ignored_as_unknown(tmp_path, caplog):
    with caplog.at_level(logging.WARNING, logger="infra.config"):
        manager = _make_manager(
            tmp_path,
            "retry_403_attempts=2\nretry_403_sleep_seconds=8.0\n"
            "retry_sleep=7\nretry_failed_attempts=1\n",
        )
    assert manager.get("job_retries") == DEFAULTS["job_retries"]
    assert manager.get("job_retry_sleep_seconds") == DEFAULTS["job_retry_sleep_seconds"]
    assert manager.get("ytdlp_retry_sleep_seconds") == DEFAULTS["ytdlp_retry_sleep_seconds"]
    assert manager.get("batch_retry_passes") == DEFAULTS["batch_retry_passes"]
    text = (tmp_path / "config.cfg").read_text(encoding="utf-8")
    assert "retry_403_attempts" not in text
    assert "retry_sleep=" not in text
    assert any(
        "unknown config key" in record.getMessage()
        for record in caplog.records
    )


def test_retired_retry_keys_raise_validation_issue(tmp_path):
    manager = _make_manager(
        tmp_path,
        "retry_403_attempts=2\nretry_failed_attempts=1\n",
    )
    assert any(
        "unknown key" in issue
        for issue in manager.get_validation_issues()
    )


def test_retired_retry_pass_keys_do_not_migrate(tmp_path):
    manager = _make_manager(
        tmp_path,
        "retry_failed_pass=false\nretry_failed_attempts=2\n",
    )
    assert manager.get("batch_retry_passes") == DEFAULTS["batch_retry_passes"]


def test_cache_memory_ttl_minutes_default():
    assert DEFAULTS["cache_memory_ttl_minutes"] == 60
    assert (
        ConfigManager._coerce("cache_memory_ttl_minutes", "30") == 30
    )


def test_cache_catalog_ttl_hours_default():
    assert DEFAULTS["cache_catalog_ttl_hours"] == 24
    assert ConfigManager._coerce(
        "cache_catalog_ttl_hours", "48"
    ) == 48


def test_cache_album_metadata_ttl_days_default():
    assert DEFAULTS["cache_album_metadata_ttl_days"] == 30
    assert ConfigManager._coerce(
        "cache_album_metadata_ttl_days", "14"
    ) == 14


def test_cache_playlists_ttl_days_default():
    assert DEFAULTS["cache_playlists_ttl_days"] == 1
    assert ConfigManager._coerce(
        "cache_playlists_ttl_days", "2"
    ) == 2


def test_cache_songs_ttl_days_default():
    assert DEFAULTS["cache_songs_ttl_days"] == 30
    assert ConfigManager._coerce(
        "cache_songs_ttl_days", "14"
    ) == 14


def test_cache_resolve_ttl_minutes_default():
    assert DEFAULTS["cache_resolve_ttl_minutes"] == 10
    assert ConfigManager._coerce(
        "cache_resolve_ttl_minutes", "5"
    ) == 5


def test_cache_thumbnail_max_mb_default():
    assert DEFAULTS["cache_thumbnail_max_mb"] == 200
    assert ConfigManager._coerce(
        "cache_thumbnail_max_mb", "100"
    ) == 100


def test_ytmusic_http_timeout_default():
    assert DEFAULTS["ytmusic_http_timeout"] == 10
    assert ConfigManager._coerce("ytmusic_http_timeout", "15") == 15


class TestCoerce:
    @pytest.mark.parametrize("value", ["true", "1", "yes", "on", "True", " YES "])
    def test_bool_true(self, value):
        assert ConfigManager._coerce("debug", value) is True

    @pytest.mark.parametrize("value", ["false", "0", "no", "off", "False", " OFF "])
    def test_bool_false(self, value):
        assert ConfigManager._coerce("debug", value) is False

    def test_bool_passthrough(self):
        assert ConfigManager._coerce("debug", True) is True
        assert ConfigManager._coerce("debug", False) is False

    def test_bool_invalid(self):
        with pytest.raises(ValueError, match="Invalid boolean"):
            ConfigManager._coerce("debug", "garbage")

    def test_int(self):
        assert ConfigManager._coerce("ytdlp_retry_sleep_seconds", "7") == 7
        assert ConfigManager._coerce("ytdlp_retry_sleep_seconds", 7) == 7

    def test_int_invalid(self):
        with pytest.raises(ValueError, match="Invalid integer"):
            ConfigManager._coerce("ytdlp_retry_sleep_seconds", "abc")

    def test_float(self):
        assert ConfigManager._coerce("sleep_requests", "0.25") == 0.25
        assert ConfigManager._coerce("sleep_requests", 0.5) == 0.5

    def test_float_invalid(self):
        with pytest.raises(ValueError, match="Invalid float"):
            ConfigManager._coerce("sleep_requests", "abc")

    def test_str(self):
        assert ConfigManager._coerce("download_folder", 123) == "123"
        assert ConfigManager._coerce("download_folder", "/tmp") == "/tmp"


class TestFormat:
    def test_bool(self):
        assert ConfigManager._format(True) == "true"
        assert ConfigManager._format(False) == "false"

    def test_scalars(self):
        assert ConfigManager._format(5) == "5"
        assert ConfigManager._format(0.5) == "0.5"
        assert ConfigManager._format("abc") == "abc"


class TestLoad:
    def test_missing_file_creates_full_config(self, tmp_path):
        manager = _make_manager(tmp_path)
        path = tmp_path / "config.cfg"
        assert path.is_file()
        assert set(manager._data) == set(DEFAULTS)
        for key, default in DEFAULTS.items():
            assert manager.get(key) == default

    def test_partial_file_is_completed(self, tmp_path):
        manager = _make_manager(tmp_path, "download_folder=/data\n")
        assert manager.get("download_folder") == "/data"
        assert manager.get("debug") is False
        text = (tmp_path / "config.cfg").read_text(encoding="utf-8")
        lines = [
            line
            for line in text.splitlines()
            if line and not line.startswith("#")
        ]
        assert len(lines) == len(VISIBLE_KEYS)

    def test_comments_and_blank_lines_ignored(self, tmp_path):
        manager = _make_manager(
            tmp_path, "# comment\n\ndownload_folder=/x\n"
        )
        assert manager.get("download_folder") == "/x"

    def test_unknown_file_key_ignored(self, tmp_path):
        manager = _make_manager(tmp_path, "unknown_key=1\n")
        assert manager.get("unknown_key") is None

    def test_retired_cookie_keys_are_ignored_not_migrated(self, tmp_path, caplog):
        with caplog.at_level(logging.WARNING, logger="infra.config"):
            manager = _make_manager(tmp_path, "cookies_source=browser\n")
        assert manager.get("ytdlp_cookies_source") == DEFAULTS["ytdlp_cookies_source"]
        assert any(
            "unknown config key" in record.getMessage()
            for record in caplog.records
        )
        lines = (tmp_path / "config.cfg").read_text(encoding="utf-8").splitlines()
        assert "cookies_source=browser" not in lines


    def test_retired_cache_keys_in_extended_file_are_dropped(self, tmp_path, caplog):
        ext = tmp_path / "config_extended.cfg"
        ext.write_text(
            "cache_ttl_minutes=30\ncache_albums_ttl_days=14\n",
            encoding="utf-8",
        )
        with caplog.at_level(logging.WARNING, logger="infra.config"):
            manager = _make_manager(tmp_path, "extend_config=true\n")
        assert manager.get("cache_memory_ttl_minutes") == DEFAULTS["cache_memory_ttl_minutes"]
        assert manager.get("cache_album_metadata_ttl_days") == DEFAULTS["cache_album_metadata_ttl_days"]
        assert any(
            "unknown config key" in record.getMessage()
            for record in caplog.records
        )
        text = ext.read_text(encoding="utf-8")
        assert "cache_ttl_minutes=" not in text
        assert "cache_albums_ttl_days=" not in text


    def test_retired_cache_keys_in_main_config_are_dropped(self, tmp_path):
        manager = _make_manager(
            tmp_path,
            "extend_config=true\ncache_ttl_minutes=30\n",
        )
        assert manager.get("cache_memory_ttl_minutes") == DEFAULTS["cache_memory_ttl_minutes"]
        ext = (tmp_path / "config_extended.cfg").read_text(
            encoding="utf-8"
        )
        assert "cache_memory_ttl_minutes=30" not in ext

    def test_ytmusic_browser_auth_reset(self, tmp_path, caplog):
        with caplog.at_level(logging.WARNING, logger="infra.config"):
            manager = _make_manager(tmp_path, "ytmusic_auth=browser\n")
        assert manager.get("ytmusic_auth") == "none"
        assert any("browser" in record.getMessage() for record in caplog.records)


class TestSave:
    def test_writes_all_visible_defaults(self, tmp_path):
        _make_manager(tmp_path)
        lines = (tmp_path / "config.cfg").read_text(encoding="utf-8").splitlines()
        for key in VISIBLE_KEYS:
            expected = f"{key}={ConfigManager._format(DEFAULTS[key])}"
            assert expected in lines
        for key in EXTENDED_KEYS:
            assert not any(line.startswith(f"{key}=") for line in lines)

    def test_hidden_keys_land_in_extended_file(self, tmp_path):
        _make_manager(tmp_path, "extend_config=true\n")
        ext = tmp_path / "config_extended.cfg"
        assert ext.is_file()
        lines = ext.read_text(encoding="utf-8").splitlines()
        for key in EXTENDED_KEYS:
            expected = f"{key}={ConfigManager._format(DEFAULTS[key])}"
            assert expected in lines
        main = (tmp_path / "config.cfg").read_text(encoding="utf-8")
        assert "sleep_requests=" not in main

    def test_atomic_failure_removes_tmp(self, tmp_path, mocker):
        manager = _make_manager(tmp_path)
        replace = mocker.patch(
            "infra.config.os.replace", side_effect=OSError("disk full")
        )
        unlink = mocker.patch.object(config_module.Path, "unlink")
        with pytest.raises(OSError, match="disk full"):
            manager._save()
        assert replace.called
        assert unlink.called

    def test_save_retries_on_permission_error(self, tmp_path, mocker):
        manager = _make_manager(tmp_path)
        replace = mocker.patch(
            "infra.atomic.os.replace",
            side_effect=[PermissionError("locked"), None],
        )
        mocker.patch("infra.atomic.time.sleep")
        manager.flush()
        assert replace.call_count == 2


class TestSet:
    def test_unknown_key_raises(self, tmp_path):
        manager = _make_manager(tmp_path)
        with pytest.raises(KeyError):
            manager.set("nope", 1)

    def test_valid_key_coerces_and_saves(self, tmp_path, mocker):
        manager = _make_manager(tmp_path)
        save = mocker.patch.object(manager, "_save")
        manager.set("debug", "true")
        assert manager.get("debug") is True
        save.assert_called_once_with()


def test_explicit_path_does_not_touch_cwd_config(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    target = tmp_path / "custom.cfg"
    manager = ConfigManager(path=target)
    assert target.is_file()
    assert not (tmp_path / "config.cfg").exists()
    assert manager.get("download_folder") == "~/Downloads"


class _StubConfig:
    """Minimal IConfig stand-in exposing only ``get`` for helper tests."""

    def __init__(self, values: dict) -> None:
        self._values = dict(values)

    def get(self, key, default=None):
        return self._values.get(key, default)


class TestReadHelpers:
    def test_read_int_default_when_config_none(self):
        assert config_module.read_int(None, "n", 7) == 7

    def test_read_int_default_when_config_invalid(self):
        cfg = _StubConfig({"n": "garbage"})
        assert config_module.read_int(cfg, "n", 7) == 7

    def test_read_int_clamps_minimum(self):
        cfg = _StubConfig({"n": 0})
        assert config_module.read_int(cfg, "n", 7, minimum=1) == 1

    def test_read_int_clamps_maximum(self):
        cfg = _StubConfig({"n": 99})
        assert config_module.read_int(cfg, "n", 7, maximum=16) == 16

    def test_read_int_returns_value_within_bounds(self):
        cfg = _StubConfig({"n": 5})
        assert (
            config_module.read_int(cfg, "n", 7, minimum=1, maximum=16) == 5
        )

    def test_read_float_default_when_config_none(self):
        assert config_module.read_float(None, "f", 2.5) == 2.5

    def test_read_float_default_when_config_invalid(self):
        cfg = _StubConfig({"f": "abc"})
        assert config_module.read_float(cfg, "f", 2.5) == 2.5

    def test_read_float_clamps_minimum(self):
        cfg = _StubConfig({"f": -3.0})
        assert config_module.read_float(cfg, "f", 1.0, minimum=0.0) == 0.0

    def test_read_float_clamps_maximum(self):
        cfg = _StubConfig({"f": 99.0})
        assert config_module.read_float(cfg, "f", 1.0, maximum=60.0) == 60.0


def test_hard_max_concurrent_downloads_constant():
    assert config_module.HARD_MAX_CONCURRENT_DOWNLOADS == 16


def test_set_without_save_defers_disk_write(tmp_path):
    manager = _make_manager(tmp_path)
    path = tmp_path / "config.cfg"
    before = path.read_text(encoding="utf-8")
    manager.set(
        "max_concurrent_downloads", 7, save=False
    )
    assert manager.get("max_concurrent_downloads") == 7
    assert path.read_text(encoding="utf-8") == before
    manager.flush()
    assert "max_concurrent_downloads=7" in path.read_text(
        encoding="utf-8"
    )


def test_file_has_section_headers(tmp_path):
    _make_manager(tmp_path)
    text = (tmp_path / "config.cfg").read_text(encoding="utf-8")
    assert "# Paths and layout" in text
    assert "# Video" in text
    assert "# Names and metadata" in text
    assert "# Logs and console" in text
    assert "# Pauses and retries" not in text


def test_extended_file_ignored_when_disabled(tmp_path, caplog):
    ext = tmp_path / "config_extended.cfg"
    ext.write_text("sleep_requests=2.5\n", encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="infra.config"):
        manager = _make_manager(tmp_path)
    assert manager.get("sleep_requests") == 0.5
    assert any(
        "ignored" in record.getMessage() for record in caplog.records
    )


def test_extended_file_applied_when_enabled(tmp_path):
    ext = tmp_path / "config_extended.cfg"
    ext.write_text("sleep_requests=2.5\n", encoding="utf-8")
    manager = _make_manager(tmp_path, "extend_config=true\n")
    assert manager.get("sleep_requests") == 2.5


def test_main_config_wins_over_extended_duplicate(tmp_path, caplog):
    ext = tmp_path / "config_extended.cfg"
    ext.write_text(
        "ytdlp_retry_sleep_seconds=9\nmax_concurrent_downloads=5\n",
        encoding="utf-8",
    )
    with caplog.at_level(logging.WARNING, logger="infra.config"):
        manager = _make_manager(
            tmp_path, "extend_config=true\nytdlp_retry_sleep_seconds=7\n"
        )
    assert manager.get("ytdlp_retry_sleep_seconds") == 7
    assert manager.get("max_concurrent_downloads") == 12
    assert any(
        "main config wins" in record.getMessage()
        for record in caplog.records
    )


def test_extended_file_created_when_enabled(tmp_path):
    _make_manager(tmp_path, "extend_config=true\n")
    ext = tmp_path / "config_extended.cfg"
    assert ext.is_file()
    assert "sleep_requests=0.5" in ext.read_text(encoding="utf-8")


def test_cache_key_renames_and_new_keys():
    for key in (
        "cache_memory_ttl_minutes",
        "cache_catalog_ttl_hours",
        "cache_album_metadata_ttl_days",
        "cache_playlists_ttl_days",
        "cache_songs_ttl_days",
        "cache_resolve_ttl_minutes",
        "cache_thumbnail",
        "cache_thumbnail_max_mb",
    ):
        assert key in DEFAULTS
    for key in ("cache_ttl_minutes", "cache_albums_ttl_days"):
        assert key not in DEFAULTS


def test_schema_matches_defaults_and_section_order():
    schema_keys = [k for _section, keys in config_module.SCHEMA for k in keys]
    assert len(schema_keys) == len(DEFAULTS)
    assert sorted(schema_keys) == sorted(DEFAULTS)
    # SCHEMA is the source of truth for section and key order;
    # DEFAULTS mirrors the flattened SCHEMA order.
    assert list(DEFAULTS) == schema_keys


def test_removed_key_in_main_config_is_reported_and_dropped(tmp_path):
    manager = _make_manager(tmp_path, "resolve_concurrency=8\n")
    assert any(
        "unknown key 'resolve_concurrency'" in issue
        for issue in manager.get_validation_issues()
    )
    text = (tmp_path / "config.cfg").read_text(encoding="utf-8")
    assert "resolve_concurrency=" not in text


def test_removed_key_in_extended_file_is_reported_and_dropped(tmp_path, caplog):
    ext = tmp_path / "config_extended.cfg"
    ext.write_text("task_ttl_minutes=60\n", encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="infra.config"):
        manager = _make_manager(tmp_path, "extend_config=true\n")
    assert any(
        "unknown key 'task_ttl_minutes'" in issue
        for issue in manager.get_validation_issues()
    )
    assert "task_ttl_minutes" not in ext.read_text(encoding="utf-8")
    assert any(
        "unknown config key" in record.getMessage()
        for record in caplog.records
    )


def test_renamed_keys_present_and_old_names_absent():
    for key in (
        "video_date_prefix_standalone",
        "video_date_prefix_playlist",
        "music_clean_titles",
        "general_sanitize_names",
        "general_force_unicode",
        "music_embed_thumbnail_mp3",
        "ytdlp_check_for_updates",
        "ytdlp_last_check",
        "extend_config",
    ):
        assert key in DEFAULTS
    for key in (
        "include_release_date",
        "clean_music_titles",
        "sanitize_filenames",
        "fold_unicode_names",
        "embed_thumbnail",
        "check_for_updates",
        "last_check",
        "safe_quit_timeout",
        "filenames_include_release_date",
        "filenames_clean_music_titles",
        "filenames_sanitize",
        "filenames_force_unicode",
        "filenames_article_to_end",
        "embed_metadata",
        "embed_featured_artists",
        "embed_sort_tags",
        "embed_thumbnail_mp3",
        "embed_thumbnail_opus",
        "embed_chapters",
        "crop_thumbnail",
    ):
        assert key not in DEFAULTS


def test_names_section_is_alphabetical(tmp_path):
    _make_manager(tmp_path)
    lines = (tmp_path / "config.cfg").read_text(
        encoding="utf-8"
    ).splitlines()
    start = lines.index("# Names and metadata") + 1
    keys = []
    for line in lines[start:]:
        if not line or line.startswith("#"):
            break
        keys.append(line.split("=", 1)[0])
    assert keys == sorted(keys)
    assert keys[0] == "folder_article_to_end"
    assert "video_date_prefix_playlist" in keys


def test_extended_file_ignored_is_reported_as_issue(tmp_path):
    ext = tmp_path / "config_extended.cfg"
    ext.write_text("sleep_requests=2.5\n", encoding="utf-8")
    manager = _make_manager(tmp_path)
    issues = manager.get_validation_issues()
    assert any(
        "config_extended.cfg" in issue
        and "extend_config=false" in issue
        for issue in issues
    )


def test_peek_flags_reads_without_manager(tmp_path):
    path = tmp_path / "config.cfg"
    path.write_text(
        "debug=true\nclean_logs_on_start=false\nextend_config=true\n",
        encoding="utf-8",
    )
    flags = config_module.peek_flags(path)
    assert flags == {
        "debug": True,
        "clean_logs_on_start": False,
        "extend_config": True,
    }


def test_peek_flags_defaults_and_garbage(tmp_path):
    path = tmp_path / "config.cfg"
    assert config_module.peek_flags(path)["debug"] is False
    path.write_text("debug=garbage\n", encoding="utf-8")
    assert config_module.peek_flags(path)["debug"] is False


def test_minute_list_defaults_to_shipped_ladders():
    assert config_module.read_minute_list(
        None, "bot_cooldown_minutes"
    ) == (60.0, 300.0, 900.0)
    config = _StubConfig({})
    assert config_module.read_minute_list(
        config, "rate_limit_cooldown_minutes"
    ) == (1200.0, 2400.0, 3600.0)


def test_minute_list_parses_csv_and_falls_back():
    config = _StubConfig({"bot_cooldown_minutes": "2, 10"})
    assert config_module.read_minute_list(
        config, "bot_cooldown_minutes"
    ) == (120.0, 600.0)
    broken = _StubConfig({"bot_cooldown_minutes": "1,oops"})
    assert config_module.read_minute_list(
        broken, "bot_cooldown_minutes"
    ) == (60.0, 300.0, 900.0)
    too_many = _StubConfig({"bot_cooldown_minutes": "1,2,3,4,5"})
    assert config_module.read_minute_list(
        too_many, "bot_cooldown_minutes"
    ) == (60.0, 300.0, 900.0)


def test_invalid_bot_cooldown_ladder_is_reported(tmp_path):
    ext = tmp_path / "config_extended.cfg"
    ext.write_text("bot_cooldown_minutes=1,oops\n", encoding="utf-8")
    manager = _make_manager(tmp_path, "extend_config=true\n")
    issues = manager.get_validation_issues()
    assert any("bot_cooldown_minutes" in issue for issue in issues)


def test_audio_sleep_bounds_inversion_is_reported(tmp_path):
    ext = tmp_path / "config_extended.cfg"
    ext.write_text(
        "audio_min_sleep_interval=5\naudio_max_sleep_interval=2\n",
        encoding="utf-8",
    )
    manager = _make_manager(tmp_path, "extend_config=true\n")
    issues = manager.get_validation_issues()
    assert any(
        "audio_max_sleep_interval" in issue for issue in issues
    )


def test_release_group_window_below_one_is_reported(tmp_path):
    ext = tmp_path / "config_extended.cfg"
    ext.write_text("release_group_window=0\n", encoding="utf-8")
    manager = _make_manager(tmp_path, "extend_config=true\n")
    issues = manager.get_validation_issues()
    assert any("release_group_window" in issue for issue in issues)


def test_session_overrides_win_without_touching_the_file(tmp_path):
    manager = _make_manager(tmp_path, "max_concurrent_downloads=4\n")
    path = tmp_path / "config.cfg"
    manager.set_session_overrides({"max_concurrent_downloads": 2})
    assert manager.get("max_concurrent_downloads") == 2
    manager.flush()
    assert "max_concurrent_downloads=2" not in path.read_text(
        encoding="utf-8"
    )
    manager.clear_session_overrides()
    assert manager.get("max_concurrent_downloads") == 4


def test_session_overrides_coerce_and_skip_unknown(tmp_path):
    manager = _make_manager(tmp_path, "")
    manager.set_session_overrides(
        {"nope": 1, "audio_sleep_requests": "2.5"}
    )
    assert manager.get("audio_sleep_requests") == 2.5
    assert manager.get("nope") is None
