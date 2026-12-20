"""File-backed configuration: DEFAULTS schema, typed coercion, validation and peek_flags."""

from __future__ import annotations

import logging
import os
import tempfile
import threading
from pathlib import Path
from typing import Any, Dict

from core.interfaces import IConfig

logger = logging.getLogger(__name__)

HARD_MAX_CONCURRENT_DOWNLOADS = 16

DEFAULTS: Dict[str, Any] = {
    # strings
    "download_folder": "~/Downloads",
    "video_remux": "mkv",
    "overwrite": "continue",
    "ytdlp_cookies_source": "",
    "ytdlp_cookies_browser": "",
    "ytdlp_cookies_file": "",
    # web_embedded is served SABR-only (m3u8 only, 403 on fragments)
    # and visionos is dropped as soon as cookies are on; "default"
    # exposes DASH audio (format 251 webm/opus).
    "youtube_client": "default",
    "youtube_audio_client": "default",
    "youtube_video_client": "default",
    "ytmusic_auth": "none",
    "ytmusic_auth_file": "",
    "ytdlp_last_check": "",
    # booleans
    "extend_config": False,
    "separate_formats": True,
    "filenames_sanitize": True,
    "filenames_include_release_date": False,
    # "The Toasters" -> "Toasters, The" in the artist folder only
    "filenames_article_to_end": False,
    "embed_metadata": True,
    "embed_featured_artists": False,
    # artist sort tags: TSOP/TSO2 (mp3), ARTISTSORT/ALBUMARTISTSORT (opus)
    "embed_sort_tags": False,
    "embed_thumbnail_mp3": True,
    "embed_thumbnail_opus": False,
    "embed_chapters": True,
    "cache_thumbnail": True,
    "crop_thumbnail": True,
    "filenames_clean_music_titles": True,
    "geo_bypass": True,
    "debug": False,
    "console_quick_edit": False,
    "ytdlp_check_for_updates": True,
    "clean_logs_on_start": True,
    "retry_failed_pass": True,
    # read by Sorter.resolve (NFKC fold of on-disk names)
    "filenames_force_unicode": True,
    # integers
    "min_sleep_interval": 1,
    "max_sleep_interval": 5,
    "album_sleep_interval": 3,
    "extractor_retries": 2,
    "fragment_budget": 36,
    "max_fragments_per_file": 8,
    "max_concurrent_downloads": 12,
    # read by YTDLPDownloader._downloads_per_hour (0 = off)
    "max_downloads_per_hour": 1250,
    # read by RipthecaServer._resolve_pool_size (resolve lane)
    "max_concurrent_resolves": 2,
    # releases downloaded in one gate pass (server/task_runner.py)
    "group_window": 2,
    "download_stall_timeout": 120,
    "resolve_timeout": 120,
    "playlist_max_tracks": 50,
    "resolve_concurrency": 4,
    "cache_ttl_minutes": 60,
    "cache_catalog_ttl_hours": 24,
    "cache_albums_ttl_days": 7,
    "ytmusic_http_timeout": 10,
    "retry_403_attempts": 1,
    "retry_failed_attempts": 0,
    "download_retry_attempts": 3,
    "component_checksum_timeout": 30,
    # read by get_artist_catalog (continuation-loop gate)
    "catalog_max_pages": 20,
    # read by Updater._recently_checked
    "update_interval_hours": 24,
    # read by RipthecaServer.__init__
    "task_ttl_minutes": 60,
    # read by YTDLPDownloader._common_args (--retry-sleep)
    "retry_sleep": 5,
    # floats
    "sleep_requests": 0.5,
    "retry_403_sleep_seconds": 8.0,
    "download_retry_sleep_seconds": 2.0,
}

# ``DEFAULTS`` keeps values and types; ``SCHEMA`` keeps the section order
# used when generating files; ``EXTENDED_KEYS`` marks keys that live in
# ``config_extended.cfg`` behind ``extend_config``.
SCHEMA: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Paths and layout", ("download_folder", "separate_formats", "overwrite")),
    ("Video", ("video_remux",)),
    (
        "Names and metadata",
        (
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
            "cache_thumbnail",
        ),
    ),
    (
        "YouTube access",
        (
            "ytdlp_cookies_source",
            "ytdlp_cookies_browser",
            "ytdlp_cookies_file",
            "youtube_client",
            "youtube_audio_client",
            "youtube_video_client",
            "geo_bypass",
            "ytmusic_auth",
            "ytmusic_auth_file",
            "max_downloads_per_hour",
        ),
    ),
    (
        "Speed and concurrency",
        (
            "max_concurrent_downloads",
            "fragment_budget",
            "max_fragments_per_file",
            "playlist_max_tracks",
            "resolve_concurrency",
            "max_concurrent_resolves",
            "group_window",
        ),
    ),
    (
        "Pauses and retries",
        (
            "download_stall_timeout",
            "sleep_requests",
            "min_sleep_interval",
            "max_sleep_interval",
            "album_sleep_interval",
            "retry_403_attempts",
            "retry_403_sleep_seconds",
            "retry_failed_pass",
            "retry_failed_attempts",
            "extractor_retries",
            "retry_sleep",
            "resolve_timeout",
        ),
    ),
    (
        "Cache and catalog",
        (
            "cache_ttl_minutes",
            "cache_catalog_ttl_hours",
            "cache_albums_ttl_days",
            "ytmusic_http_timeout",
            "catalog_max_pages",
        ),
    ),
    (
        "Updates and components",
        (
            "ytdlp_check_for_updates",
            "ytdlp_last_check",
            "update_interval_hours",
            "download_retry_attempts",
            "download_retry_sleep_seconds",
            "component_checksum_timeout",
        ),
    ),
    (
        "Logs and console",
        (
            "extend_config",
            "debug",
            "console_quick_edit",
            "clean_logs_on_start",
        ),
    ),
    ("Service state", ("task_ttl_minutes",)),
)

EXTENDED_KEYS: frozenset[str] = frozenset(
    {
        "cache_thumbnail",
        "geo_bypass",
        "ytmusic_auth",
        "ytmusic_auth_file",
        "resolve_concurrency",
        "max_concurrent_resolves",
        "group_window",
        "download_stall_timeout",
        "sleep_requests",
        "min_sleep_interval",
        "max_sleep_interval",
        "album_sleep_interval",
        "retry_403_attempts",
        "retry_403_sleep_seconds",
        "retry_failed_pass",
        "retry_failed_attempts",
        "extractor_retries",
        "retry_sleep",
        "resolve_timeout",
        "cache_ttl_minutes",
        "cache_catalog_ttl_hours",
        "cache_albums_ttl_days",
        "ytmusic_http_timeout",
        "catalog_max_pages",
        "update_interval_hours",
        "download_retry_attempts",
        "download_retry_sleep_seconds",
        "component_checksum_timeout",
        "console_quick_edit",
        "clean_logs_on_start",
        "task_ttl_minutes",
    }
)

VISIBLE_KEYS: tuple[str, ...] = tuple(
    key
    for _section, keys in SCHEMA
    for key in keys
    if key not in EXTENDED_KEYS
)

_LEGACY_KEYS = {
    "cookies_source": "ytdlp_cookies_source",
    "cookies_browser": "ytdlp_cookies_browser",
    "cookies_file": "ytdlp_cookies_file",
}


def _safe_int(raw: Any, default: int) -> int:
    """Coerce *raw* to int, falling back to *default* on failure."""
    try:
        return int(raw)
    except (TypeError, ValueError):
        return default


def _safe_float(raw: Any, default: float) -> float:
    """Coerce *raw* to float, falling back to *default* on failure."""
    try:
        return float(raw)
    except (TypeError, ValueError):
        return default


def read_int(
    config: IConfig | None,
    key: str,
    default: int,
    *,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int:
    """Read an int config value with fallback to *default* on failure.

    ``config=None`` or an unparsable value yields *default*; no
    exception is raised. Clamping applies only when *minimum* /
    *maximum* are given.
    """
    if config is None:
        value = default
    else:
        value = _safe_int(config.get(key, default), default)
    if minimum is not None:
        value = max(minimum, value)
    if maximum is not None:
        value = min(maximum, value)
    return value


def read_float(
    config: IConfig | None,
    key: str,
    default: float,
    *,
    minimum: float | None = None,
    maximum: float | None = None,
) -> float:
    """Read a float config value with fallback to *default* on failure.

    ``config=None`` or an unparsable value yields *default*; no
    exception is raised. Clamping applies only when *minimum* /
    *maximum* are given.
    """
    if config is None:
        value = default
    else:
        value = _safe_float(config.get(key, default), default)
    if minimum is not None:
        value = max(minimum, value)
    if maximum is not None:
        value = min(maximum, value)
    return value


class ConfigManager(IConfig):
    """File-backed configuration store with typed coercion."""

    def __init__(
        self,
        config_dict: Dict[str, Any] | None = None,
        path: str | Path | None = None,
    ) -> None:
        self._path = Path(path) if path is not None else Path("config.cfg")
        self._ext_path = self._path.with_name("config_extended.cfg")
        self._data: Dict[str, Any] = dict(DEFAULTS)
        self._validation_issues: list[str] = []
        self._lock = threading.RLock()
        self._load()
        if config_dict:
            for key, value in config_dict.items():
                if key not in DEFAULTS:
                    logger.warning("Ignoring unknown config key: %r", key)
                    continue
                self._data[key] = self._coerce(key, value)

    def get(self, key: str, default: Any = None) -> Any:
        return self._data.get(key, default)

    def set(
        self, key: str, value: Any, *, save: bool = True
    ) -> None:
        if key not in DEFAULTS:
            raise KeyError(f"Unknown config key: {key}")
        with self._lock:
            self._data[key] = self._coerce(key, value)
            if save:
                self._save()

    def flush(self) -> None:
        """Persist the current in-memory values to disk."""
        with self._lock:
            self._save()

    def get_validation_issues(self) -> list[str]:
        """Return a copy of config-load validation warnings."""
        return list(self._validation_issues)

    def _load(self) -> None:
        existed = self._path.is_file()
        seen: set[str] = set()
        raw_values: Dict[str, str] = {}
        if existed:
            try:
                content = self._path.read_text(encoding="utf-8")
            except OSError:
                content = ""
            for raw in content.splitlines():
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                key, value = key.strip(), value.strip()
                raw_values[key] = value
                if key not in DEFAULTS:
                    continue
                seen.add(key)
                try:
                    self._data[key] = self._coerce(key, value)
                except ValueError:
                    logger.warning(
                        "Invalid value for %r: %r; keeping default", key, value
                    )
                    default = DEFAULTS[key]
                    self._validation_issues.append(
                        f"config.cfg: invalid '{key}' value {value!r}; "
                        f"using default {default!r}"
                    )
        changed = self._migrate_legacy(raw_values)
        if "theme" in raw_values:
            logger.warning(
                "Config key 'theme' is deprecated; multi-theme support removed"
            )
        if any(key not in seen for key in VISIBLE_KEYS):
            changed = True
        self._load_extended(seen)
        self._validate_semantics()
        if changed or not existed:
            self._save()

    def _migrate_legacy(self, raw_values: Dict[str, str]) -> bool:
        changed = False
        for old_key, new_key in _LEGACY_KEYS.items():
            if old_key not in raw_values:
                continue
            try:
                self._data[new_key] = self._coerce(new_key, raw_values[old_key])
            except ValueError:
                logger.warning("Discarding invalid legacy key %r", old_key)
            logger.warning(
                "Config key %r is deprecated; migrated to %r", old_key, new_key
            )
            changed = True
        if self._data.get("ytmusic_auth") == "browser":
            self._data["ytmusic_auth"] = "none"
            logger.warning("ytmusic_auth 'browser' is unsupported; reset to 'none'")
            self._validation_issues.append(
                "config.cfg: ytmusic_auth='browser' unsupported; "
                "reset to 'none'"
            )
            changed = True
        return changed

    def _validate_semantics(self) -> None:
        source = str(self._data.get("ytdlp_cookies_source", ""))
        if source == "browser":
            if not str(self._data.get("ytdlp_cookies_browser", "")).strip():
                self._validation_issues.append(
                    "config.cfg: ytdlp_cookies_source='browser' but "
                    "ytdlp_cookies_browser is empty; cookies will not be used"
                )
        elif source == "file":
            if not str(self._data.get("ytdlp_cookies_file", "")).strip():
                self._validation_issues.append(
                    "config.cfg: ytdlp_cookies_source='file' but "
                    "ytdlp_cookies_file is empty; cookies will not be used"
                )
        elif source and source not in ("browser", "file"):
            self._validation_issues.append(
                f"config.cfg: invalid ytdlp_cookies_source={source!r}; "
                f"cookies will not be used"
            )
        overwrite = str(self._data.get("overwrite", ""))
        if overwrite and overwrite not in {
            "overwrite",
            "no_overwrite",
            "continue",
        }:
            fallback = DEFAULTS["overwrite"]
            self._data["overwrite"] = fallback
            self._validation_issues.append(
                f"config.cfg: invalid overwrite={overwrite!r}; "
                f"using {fallback!r}"
            )
        stall_raw = self._data.get("download_stall_timeout", 120)
        try:
            stall_val = float(stall_raw)
        except (TypeError, ValueError):
            stall_val = 120.0
        if stall_val < 0:
            self._validation_issues.append(
                f"config.cfg: invalid download_stall_timeout="
                f"{stall_raw!r}; must be >= 0 (0 disables the watchdog)"
            )
        elif 0 < stall_val < 30:
            self._validation_issues.append(
                f"config.cfg: download_stall_timeout={stall_val}s is "
                f"very low; slow connections will be killed mid-download"
            )
        budget_raw = self._data.get("fragment_budget", 36)
        ceiling_raw = self._data.get("max_fragments_per_file", 8)
        try:
            budget_val = int(budget_raw)
            ceiling_val = int(ceiling_raw)
        except (TypeError, ValueError):
            budget_val, ceiling_val = 36, 8
        if ceiling_val > budget_val:
            self._validation_issues.append(
                f"config.cfg: max_fragments_per_file={ceiling_val} exceeds "
                f"fragment_budget={budget_val}; the ceiling has no effect"
            )
        try:
            slots_val = int(self._data.get("max_concurrent_downloads", 12))
        except (TypeError, ValueError):
            slots_val = 12
        if budget_val < slots_val:
            self._validation_issues.append(
                f"config.cfg: fragment_budget={budget_val} is below "
                f"max_concurrent_downloads={slots_val}; every download gets "
                f"one fragment, the budget is inert"
            )
        if ceiling_val > 16:
            self._validation_issues.append(
                f"config.cfg: max_fragments_per_file={ceiling_val} concentrates "
                f"many requests on one video; rate limits become likely"
            )
        clients = " ".join(
            str(self._data.get(key, ""))
            for key in (
                "youtube_client",
                "youtube_audio_client",
                "youtube_video_client",
            )
        )
        if "web_embedded" in clients:
            self._validation_issues.append(
                "config.cfg: youtube_*_client contains 'web_embedded'; "
                "YouTube serves it SABR-only (no DASH audio, m3u8 "
                "fragments return 403) — use 'default'"
            )
        if "visionos" in clients:
            self._validation_issues.append(
                "config.cfg: youtube_*_client contains 'visionos'; it "
                "is skipped whenever cookies are used — use 'default'"
            )

    def _save(self) -> None:
        with self._lock:
            self._write()

    def _write(self) -> None:
        self._write_file(self._path, VISIBLE_KEYS)
        if bool(self._data.get("extend_config")):
            self._write_file(self._ext_path, tuple(EXTENDED_KEYS))

    def _write_file(self, path: Path, allowed: tuple[str, ...]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        allowed_set = set(allowed)
        blocks: list[str] = []
        for section, keys in SCHEMA:
            lines = [
                f"{key}={self._format(self._data[key])}"
                for key in keys
                if key in allowed_set
            ]
            if lines:
                blocks.append("# " + section + "\n" + "\n".join(lines))
        content = "\n\n".join(blocks) + "\n" if blocks else ""
        fd, tmp_name = tempfile.mkstemp(
            dir=str(path.parent),
            prefix=f".{path.name}.",
            suffix=".tmp",
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(content)
            os.replace(tmp_name, path)
        except OSError:
            Path(tmp_name).unlink(missing_ok=True)
            raise

    def _load_extended(self, main_keys: set[str]) -> None:
        if not bool(self._data.get("extend_config")):
            if self._ext_path.is_file():
                logger.warning(
                    "%s found but extend_config=false; ignored",
                    self._ext_path.name,
                )
                self._validation_issues.append(
                    f"{self._ext_path.name}: found but extend_config=false; "
                    f"file ignored"
                )
            return
        if not self._ext_path.is_file():
            self._write_file(self._ext_path, tuple(EXTENDED_KEYS))
            logger.info(
                "extended config: active, 0 overrides (%s created)",
                self._ext_path.name,
            )
            return
        try:
            content = self._ext_path.read_text(encoding="utf-8")
        except OSError:
            content = ""
        applied = 0
        for raw in content.splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key, value = key.strip(), value.strip()
            if key in main_keys:
                logger.warning(
                    "%s: %r is set in config.cfg; main config wins",
                    self._ext_path.name,
                    key,
                )
                continue
            if key not in EXTENDED_KEYS:
                if key in DEFAULTS:
                    logger.warning(
                        "%s: %r belongs to config.cfg; main config wins",
                        self._ext_path.name,
                        key,
                    )
                else:
                    logger.warning(
                        "Ignoring unknown config key in %s: %r",
                        self._ext_path.name,
                        key,
                    )
                continue
            try:
                self._data[key] = self._coerce(key, value)
            except ValueError:
                self._validation_issues.append(
                    f"{self._ext_path.name}: invalid '{key}' value "
                    f"{value!r}; using default {DEFAULTS[key]!r}"
                )
                continue
            applied += 1
        logger.info("extended config: active, %d overrides", applied)

    @staticmethod
    def _coerce(key: str, value: Any) -> Any:
        default = DEFAULTS[key]
        if isinstance(default, bool):
            if isinstance(value, bool):
                return value
            text = str(value).strip().lower()
            if text in ("1", "true", "yes", "on"):
                return True
            if text in ("0", "false", "no", "off"):
                return False
            raise ValueError(f"Invalid boolean for '{key}': {value!r}")
        if isinstance(default, int):
            try:
                return int(value)
            except (TypeError, ValueError) as exc:
                raise ValueError(
                    f"Invalid integer for '{key}': {value!r}"
                ) from exc
        if isinstance(default, float):
            try:
                return float(value)
            except (TypeError, ValueError) as exc:
                raise ValueError(
                    f"Invalid float for '{key}': {value!r}"
                ) from exc
        return str(value)

    @staticmethod
    def _format(value: Any) -> str:
        if isinstance(value, bool):
            return "true" if value else "false"
        return str(value)


_PEEK_KEYS = ("debug", "clean_logs_on_start", "extend_config")


def peek_flags(path: str | Path = "config.cfg") -> Dict[str, bool]:
    """Read boolean flags from *path* without building a ConfigManager.

    ``main.py`` needs ``debug`` and ``clean_logs_on_start`` before logging
    exists, so the file is parsed once more with the same coercion rules as
    the manager. Unknown keys and invalid values fall back to the defaults.
    """
    flags: Dict[str, bool] = {key: bool(DEFAULTS[key]) for key in _PEEK_KEYS}
    target = Path(path)
    if not target.is_file():
        return flags
    try:
        content = target.read_text(encoding="utf-8")
    except OSError:
        return flags
    for raw in content.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key not in flags:
            continue
        try:
            flags[key] = bool(ConfigManager._coerce(key, value.strip()))
        except ValueError:
            continue
    return flags
