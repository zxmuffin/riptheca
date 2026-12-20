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
    assert len(DEFAULTS) == 62
    strings = sum(isinstance(v, str) for v in DEFAULTS.values())
    booleans = sum(isinstance(v, bool) for v in DEFAULTS.values())
    floats = sum(
        isinstance(v, float) and not isinstance(v, bool) for v in DEFAULTS.values()
    )
    ints = sum(
        isinstance(v, int) and not isinstance(v, bool) for v in DEFAULTS.values()
    )
    assert (strings, booleans, floats, ints) == (12, 21, 3, 26)
    assert len(VISIBLE_KEYS) == 31
    assert len(EXTENDED_KEYS) == 31
    assert DEFAULTS["max_downloads_per_hour"] == 1250
    assert DEFAULTS["embed_featured_artists"] is False
    assert DEFAULTS["filenames_article_to_end"] is False
    assert DEFAULTS["embed_sort_tags"] is False
    assert isinstance(DEFAULTS["sleep_requests"], float)
    assert DEFAULTS["clean_logs_on_start"] is True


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


def test_validation_issues_legacy_migration_silent(tmp_path):
    manager = _make_manager(
        tmp_path, "cookies_source=file\ncookies_file=/x\n"
    )
    assert manager.get("ytdlp_cookies_source") == "file"
    assert manager.get("ytdlp_cookies_file") == "/x"
    assert manager.get_validation_issues() == []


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


def test_theme_key_deprecated_and_ignored(tmp_path):
    manager = _make_manager(tmp_path, "theme=dark\n")
    assert manager.get_validation_issues() == []
    assert manager.get("debug") is False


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


def test_max_concurrent_resolves_default():
    assert DEFAULTS["max_concurrent_resolves"] == 2
    assert isinstance(DEFAULTS["max_concurrent_resolves"], int)
    assert ConfigManager._coerce("max_concurrent_resolves", "3") == 3


def test_removed_concurrency_keys():
    assert "concurrent_downloads" not in DEFAULTS
    assert "download_concurrency" not in DEFAULTS


def test_youtube_client_defaults():
    assert DEFAULTS["youtube_client"] == "default"
    assert DEFAULTS["youtube_audio_client"] == "default"
    assert DEFAULTS["youtube_video_client"] == "default"


def test_retry_403_attempts_default():
    assert DEFAULTS["retry_403_attempts"] == 1
    assert isinstance(DEFAULTS["retry_403_attempts"], int)
    assert ConfigManager._coerce("retry_403_attempts", "3") == 3


def test_extractor_retries_default():
    assert DEFAULTS["extractor_retries"] == 2
    assert isinstance(DEFAULTS["extractor_retries"], int)


def test_retry_403_sleep_seconds_default():
    assert DEFAULTS["retry_403_sleep_seconds"] == 8.0
    assert isinstance(DEFAULTS["retry_403_sleep_seconds"], float)
    assert ConfigManager._coerce("retry_403_sleep_seconds", "2.5") == 2.5


def test_retry_failed_defaults():
    assert DEFAULTS["retry_failed_pass"] is True
    assert isinstance(DEFAULTS["retry_failed_pass"], bool)
    assert DEFAULTS["retry_failed_attempts"] == 0
    assert isinstance(DEFAULTS["retry_failed_attempts"], int)
    assert ConfigManager._coerce("retry_failed_attempts", "2") == 2


def test_download_retry_defaults():
    assert DEFAULTS["download_retry_attempts"] == 3
    assert isinstance(DEFAULTS["download_retry_attempts"], int)
    assert ConfigManager._coerce("download_retry_attempts", "4") == 4
    assert DEFAULTS["download_retry_sleep_seconds"] == 2.0
    assert isinstance(DEFAULTS["download_retry_sleep_seconds"], float)
    assert (
        ConfigManager._coerce("download_retry_sleep_seconds", "1.5")
        == 1.5
    )
    assert DEFAULTS["component_checksum_timeout"] == 30
    assert isinstance(DEFAULTS["component_checksum_timeout"], int)
    assert ConfigManager._coerce("component_checksum_timeout", "45") == 45


def test_resolve_concurrency_default():
    assert DEFAULTS["resolve_concurrency"] == 4
    assert ConfigManager._coerce("resolve_concurrency", "8") == 8


def test_cache_ttl_minutes_default():
    assert DEFAULTS["cache_ttl_minutes"] == 60
    assert ConfigManager._coerce("cache_ttl_minutes", "30") == 30


def test_cache_catalog_ttl_hours_default():
    assert DEFAULTS["cache_catalog_ttl_hours"] == 24
    assert ConfigManager._coerce(
        "cache_catalog_ttl_hours", "48"
    ) == 48


def test_cache_albums_ttl_days_default():
    assert DEFAULTS["cache_albums_ttl_days"] == 7
    assert ConfigManager._coerce(
        "cache_albums_ttl_days", "14"
    ) == 14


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
        assert ConfigManager._coerce("retry_sleep", "7") == 7
        assert ConfigManager._coerce("retry_sleep", 7) == 7

    def test_int_invalid(self):
        with pytest.raises(ValueError, match="Invalid integer"):
            ConfigManager._coerce("retry_sleep", "abc")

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

    @pytest.mark.parametrize(
        "legacy, new_key, expected",
        [
            ("cookies_source=browser", "ytdlp_cookies_source", "browser"),
            ("cookies_browser=firefox", "ytdlp_cookies_browser", "firefox"),
            ("cookies_file=/path/cookies.txt", "ytdlp_cookies_file", "/path/cookies.txt"),
        ],
    )
    def test_legacy_cookie_migration(self, tmp_path, caplog, legacy, new_key, expected):
        with caplog.at_level(logging.WARNING, logger="infra.config"):
            manager = _make_manager(tmp_path, legacy + "\n")
        assert manager.get(new_key) == expected
        assert any(
            "deprecated" in record.getMessage() for record in caplog.records
        )
        lines = (tmp_path / "config.cfg").read_text(encoding="utf-8").splitlines()
        assert legacy not in lines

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
        "retry_sleep=9\nmax_concurrent_downloads=5\n",
        encoding="utf-8",
    )
    with caplog.at_level(logging.WARNING, logger="infra.config"):
        manager = _make_manager(
            tmp_path, "extend_config=true\nretry_sleep=7\n"
        )
    assert manager.get("retry_sleep") == 7
    assert manager.get("max_concurrent_downloads") == 12
    assert any(
        "main config wins" in record.getMessage()
        for record in caplog.records
    )


def test_extended_file_created_when_enabled(tmp_path):
    _make_manager(tmp_path, "extend_config=true\n")
    ext = tmp_path / "config_extended.cfg"
    assert ext.is_file()
    assert "task_ttl_minutes=60" in ext.read_text(encoding="utf-8")


def test_renamed_keys_present_and_old_names_absent():
    for key in (
        "filenames_include_release_date",
        "filenames_clean_music_titles",
        "filenames_sanitize",
        "filenames_force_unicode",
        "embed_thumbnail_mp3",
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
    ):
        assert key not in DEFAULTS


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
