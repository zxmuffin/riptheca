"""File-backed configuration: DEFAULTS schema, typed coercion, validation and peek_flags."""

from __future__ import annotations

import logging
import os
import tempfile
import threading
from pathlib import Path
from typing import Any, Dict

from core.interfaces import IConfig
from infra.atomic import replace_with_retry

logger = logging.getLogger(__name__)

HARD_MAX_CONCURRENT_DOWNLOADS = 16

# Output containers Sorter and --remux-video actually support.
_VALID_REMUX = frozenset({"mkv", "mp4", "webm"})

DEFAULTS: Dict[str, Any] = {
    # Paths and layout
    # artist page: release types fetched by the batch_get_* keys
    "batch_get_albums": True,
    "batch_get_eps": True,
    "batch_get_singles": True,
    "download_folder": "~/Downloads",
    "overwrite": "continue",
    "overwrite_broken": True,
    "separate_formats": True,
    # artist page: keep the Albums/EPs/Singles subfolder (false — flat)
    "separate_release_types": True,
    # Video
    "video_remux": "mkv",
    # Names and metadata
    # "The Toasters" -> "Toasters, The" in the artist folder only
    "folder_article_to_end": False,
    "general_embed_metadata": True,
    # read by Sorter.resolve (NFKC fold of on-disk names)
    "general_force_unicode": True,
    "general_sanitize_names": True,
    "music_clean_titles": True,
    "music_embed_featured_artists": False,
    # artist sort tags: TSOP/TSO2 (mp3), ARTISTSORT/ALBUMARTISTSORT (opus)
    "music_embed_sort_tags": False,
    "music_embed_thumbnail_mp3": True,
    "music_embed_thumbnail_opus": False,
    "video_date_prefix_playlist": True,
    "video_date_prefix_standalone": False,
    "video_embed_chapters": True,
    "video_to_audio_crop_thumbnail": True,
    # YouTube access
    "geo_bypass": True,
    "ytdlp_cookies_source": "",
    "ytdlp_cookies_browser": "",
    "ytdlp_cookies_file": "",
    # web_embedded is served SABR-only (m3u8 only, 403 on fragments)
    # and visionos is dropped as soon as cookies are on; "default"
    # exposes DASH audio (format 251 webm/opus).
    "youtube_client": "default",
    "youtube_video_client": "default",
    "youtube_audio_client": "default",
    "ytmusic_auth": "none",
    "ytmusic_auth_file": "",
    # read by YTDLPDownloader._downloads_per_hour (0 = off)
    "max_downloads_per_hour": 1250,
    # burst of the hourly budget in minutes (ADR 0017)
    "download_burst_minutes": 10,
    # Speed and concurrency
    "fragment_budget": 36,
    "max_concurrent_downloads": 12,
    "max_fragments_per_file": 8,
    "playlist_max_tracks": 50,
    # releases submitted per gate pass (ADR 0017)
    "release_group_window": 2,
    # Pauses and retries
    "resolve_timeout": 120,
    "ytmusic_http_timeout": 10,
    "download_stall_timeout": 120,
    # read by YTDLPDownloader._retry_attempts (extra retries per job)
    "job_retries": 1,
    # read by YTDLPDownloader._retry_sleep_seconds (pause between job retries)
    "job_retry_sleep_seconds": 8,
    # read by YTDLPDownloader._common_args (--retry-sleep)
    "ytdlp_retry_sleep_seconds": 5,
    # read by RipthecaServer._retry_failed_attempts (end-of-batch passes)
    "batch_retry_passes": 0,
    "min_sleep_interval": 1,
    "max_sleep_interval": 5,
    "sleep_requests": 0.5,
    "album_sleep_interval": 3,
    # audio profile until a 403/429/bot escalates to the trio above
    "audio_sleep_requests": 0.5,
    "audio_min_sleep_interval": 1,
    "audio_max_sleep_interval": 2,
    # cooldown ladders, comma-separated minutes
    "rate_limit_cooldown_minutes": "20,40,60",
    "bot_cooldown_minutes": "1,5,15",
    # yt-dlp retry counts (--retries/--fragment-retries/--extractor-retries)
    "ytdlp_retries": 3,
    "ytdlp_fragment_retries": 3,
    "ytdlp_extractor_retries": 2,
    # Cache and catalog
    "cache_memory_ttl_minutes": 60,
    "cache_resolve_ttl_minutes": 10,
    "cache_catalog_ttl_hours": 24,
    "cache_album_metadata_ttl_days": 30,
    "cache_playlists_ttl_days": 1,
    "cache_songs_ttl_days": 30,
    # read by get_artist_catalog (continuation-loop gate)
    "catalog_max_pages": 20,
    "cache_thumbnail": True,
    "cache_thumbnail_max_mb": 200,
    # Updates and components
    "ytdlp_check_for_updates": True,
    "ytdlp_last_check": "",
    # read by Updater._recently_checked
    "update_interval_hours": 24,
    # Logs and console
    "clean_logs_on_start": True,
    "console_quick_edit": False,
    "extend_config": False,
    "debug": False,
}

# ``DEFAULTS`` keeps values and types; ``SCHEMA`` keeps the section order
# used when generating files; ``EXTENDED_KEYS`` marks keys that live in
# ``config_extended.cfg`` behind ``extend_config``.
SCHEMA: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "Paths and layout",
        (
            "batch_get_albums",
            "batch_get_eps",
            "batch_get_singles",
            "download_folder",
            "overwrite",
            "overwrite_broken",
            "separate_formats",
            "separate_release_types",
        ),
    ),
    ("Video", ("video_remux",)),
    (
        "Names and metadata",
        (
            "folder_article_to_end",
            "general_embed_metadata",
            "general_force_unicode",
            "general_sanitize_names",
            "music_clean_titles",
            "music_embed_featured_artists",
            "music_embed_sort_tags",
            "music_embed_thumbnail_mp3",
            "music_embed_thumbnail_opus",
            "video_date_prefix_playlist",
            "video_date_prefix_standalone",
            "video_embed_chapters",
            "video_to_audio_crop_thumbnail",
        ),
    ),
    (
        "YouTube access",
        (
            "geo_bypass",
            "ytdlp_cookies_source",
            "ytdlp_cookies_browser",
            "ytdlp_cookies_file",
            "youtube_client",
            "youtube_video_client",
            "youtube_audio_client",
            "ytmusic_auth",
            "ytmusic_auth_file",
            "max_downloads_per_hour",
            "download_burst_minutes",
        ),
    ),
    (
        "Speed and concurrency",
        (
            "fragment_budget",
            "max_concurrent_downloads",
            "max_fragments_per_file",
            "playlist_max_tracks",
            "release_group_window",
        ),
    ),
    (
        "Pauses and retries",
        (
            "resolve_timeout",
            "ytmusic_http_timeout",
            "download_stall_timeout",
            "job_retries",
            "job_retry_sleep_seconds",
            "ytdlp_retry_sleep_seconds",
            "batch_retry_passes",
            "min_sleep_interval",
            "max_sleep_interval",
            "sleep_requests",
            "album_sleep_interval",
            "audio_sleep_requests",
            "audio_min_sleep_interval",
            "audio_max_sleep_interval",
            "rate_limit_cooldown_minutes",
            "bot_cooldown_minutes",
            "ytdlp_retries",
            "ytdlp_fragment_retries",
            "ytdlp_extractor_retries",
        ),
    ),
    (
        "Cache and catalog",
        (
            "cache_memory_ttl_minutes",
            "cache_resolve_ttl_minutes",
            "cache_catalog_ttl_hours",
            "cache_album_metadata_ttl_days",
            "cache_playlists_ttl_days",
            "cache_songs_ttl_days",
            "catalog_max_pages",
            "cache_thumbnail",
            "cache_thumbnail_max_mb",
        ),
    ),
    (
        "Updates and components",
        (
            "ytdlp_check_for_updates",
            "ytdlp_last_check",
            "update_interval_hours",
        ),
    ),
    (
        "Logs and console",
        (
            "clean_logs_on_start",
            "console_quick_edit",
            "extend_config",
            "debug",
        ),
    ),
)

EXTENDED_KEYS: frozenset[str] = frozenset(
    {
        "album_sleep_interval",
        "audio_max_sleep_interval",
        "audio_min_sleep_interval",
        "audio_sleep_requests",
        "batch_retry_passes",
        "bot_cooldown_minutes",
        "cache_album_metadata_ttl_days",
        "cache_catalog_ttl_hours",
        "cache_memory_ttl_minutes",
        "cache_playlists_ttl_days",
        "cache_resolve_ttl_minutes",
        "cache_songs_ttl_days",
        "cache_thumbnail",
        "cache_thumbnail_max_mb",
        "catalog_max_pages",
        "clean_logs_on_start",
        "console_quick_edit",
        "download_burst_minutes",
        "download_stall_timeout",
        "geo_bypass",
        "job_retries",
        "job_retry_sleep_seconds",
        "max_sleep_interval",
        "min_sleep_interval",
        "rate_limit_cooldown_minutes",
        "release_group_window",
        "resolve_timeout",
        "sleep_requests",
        "update_interval_hours",
        "ytdlp_extractor_retries",
        "ytdlp_fragment_retries",
        "ytdlp_retries",
        "ytdlp_retry_sleep_seconds",
        "ytmusic_auth",
        "ytmusic_auth_file",
        "ytmusic_http_timeout",
    }
)

VISIBLE_KEYS: tuple[str, ...] = tuple(
    key
    for _section, keys in SCHEMA
    for key in keys
    if key not in EXTENDED_KEYS
)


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


_MAX_LADDER_RUNGS = 4


def _parse_minute_list(raw: Any, maximum_rungs: int) -> tuple[float, ...]:
    """Parse ``"20,40,60"`` minutes into seconds; () on garbage."""
    parts = [part.strip() for part in str(raw).split(",") if part.strip()]
    if not parts or len(parts) > maximum_rungs:
        return ()
    seconds: list[float] = []
    for part in parts:
        try:
            minutes = float(part)
        except ValueError:
            return ()
        if minutes <= 0:
            return ()
        seconds.append(minutes * 60.0)
    return tuple(seconds)


def read_minute_list(
    config: IConfig | None,
    key: str,
    *,
    maximum_rungs: int = _MAX_LADDER_RUNGS,
) -> tuple[float, ...]:
    """Read a comma-separated minute ladder, returned as seconds.

    An unparsable value (or more than *maximum_rungs* rungs) falls
    back to the DEFAULTS entry of *key*, so a typo degrades to the
    shipped ladder instead of raising.
    """
    default_raw = str(DEFAULTS[key])
    raw = default_raw if config is None else config.get(key, default_raw)
    parsed = _parse_minute_list(raw, maximum_rungs)
    if parsed:
        return parsed
    return _parse_minute_list(default_raw, maximum_rungs)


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
        # Session-only overrides (F4/F5 pacing profiles): read by get(),
        # ignored by _save() and never persisted.
        self._session_overrides: Dict[str, Any] = {}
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
        if key in self._session_overrides:
            return self._session_overrides[key]
        return self._data.get(key, default)

    def set_session_overrides(self, overrides: Dict[str, Any]) -> None:
        """Apply in-memory overrides that never reach the files.

        Used by the session pacing profiles (F4/F5): a restart drops
        them and the values on disk apply again.
        """
        with self._lock:
            self._session_overrides = {
                key: self._coerce(key, value)
                for key, value in overrides.items()
                if key in DEFAULTS
            }

    def clear_session_overrides(self) -> None:
        """Drop every session override; the file values apply again."""
        with self._lock:
            self._session_overrides = {}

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
        unknown: set[str] = set()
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
                if key not in DEFAULTS:
                    unknown.add(key)
                    continue
                seen.add(key)
                try:
                    self._data[key] = self._coerce(key, value)
                except ValueError:
                    logger.warning(
                        "Invalid value for %r: %r; keeping default", key, value
                    )
                    self._validation_issues.append(
                        f"config.cfg: invalid value {key}={value} — "
                        f"default {DEFAULTS[key]!r} will be used instead"
                    )
        for key in sorted(unknown):
            logger.warning("Ignoring unknown config key in config.cfg: %r", key)
            self._validation_issues.append(
                f"config.cfg: unknown key {key!r} — ignored"
            )
        changed = self._reset_unsupported_auth() or bool(unknown)
        if any(key not in seen for key in VISIBLE_KEYS):
            changed = True
        main_keys = set(seen)
        self._load_extended(main_keys)
        if self._validate_semantics():
            changed = True
        if changed or not existed:
            self._save()

    def _reset_unsupported_auth(self) -> bool:
        """Reset ``ytmusic_auth=browser`` to ``none``; True when reset."""
        if self._data.get("ytmusic_auth") != "browser":
            return False
        self._data["ytmusic_auth"] = "none"
        logger.warning("ytmusic_auth 'browser' is unsupported; reset to 'none'")
        self._validation_issues.append(
            "config.cfg: ytmusic_auth='browser' unsupported; "
            "reset to 'none'"
        )
        return True

    def _validate_semantics(self) -> bool:
        normalized = False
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
            normalized = True
            self._validation_issues.append(
                f"config.cfg: invalid value overwrite={overwrite} — "
                f"default {fallback!r} will be used instead"
            )
        remux_raw = str(self._data.get("video_remux", ""))
        if remux_raw.strip().lower().lstrip(".") not in _VALID_REMUX:
            fallback = DEFAULTS["video_remux"]
            self._data["video_remux"] = fallback
            normalized = True
            self._validation_issues.append(
                f"config.cfg: invalid value video_remux={remux_raw} — "
                f"expected one of mkv, mp4, webm; default {fallback!r} "
                f"will be used instead"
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
        for ladder_key in (
            "rate_limit_cooldown_minutes",
            "bot_cooldown_minutes",
        ):
            raw_ladder = str(self._data.get(ladder_key, ""))
            if not _parse_minute_list(raw_ladder, _MAX_LADDER_RUNGS):
                self._validation_issues.append(
                    f"config.cfg: invalid {ladder_key}={raw_ladder!r}; "
                    f"expected 1-{_MAX_LADDER_RUNGS} comma-separated "
                    f"positive minutes; default will be used"
                )
        audio_low = _safe_int(
            self._data.get("audio_min_sleep_interval"), 1
        )
        audio_high = _safe_int(
            self._data.get("audio_max_sleep_interval"), 2
        )
        if audio_high < audio_low:
            self._validation_issues.append(
                f"config.cfg: audio_max_sleep_interval={audio_high} is "
                f"below audio_min_sleep_interval={audio_low}; the max "
                f"will be raised to the min"
            )
        window = _safe_int(self._data.get("release_group_window"), 2)
        if window < 1:
            self._validation_issues.append(
                f"config.cfg: invalid release_group_window={window}; "
                f"must be >= 1"
            )
        return normalized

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
            replace_with_retry(tmp_name, path)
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
        dropped = False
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
                    self._validation_issues.append(
                        f"{self._ext_path.name}: unknown key {key!r} — ignored"
                    )
                    dropped = True  # rewrite the file without the stale line
                continue
            try:
                self._data[key] = self._coerce(key, value)
            except ValueError:
                self._validation_issues.append(
                    f"{self._ext_path.name}: invalid value {key}={value} — "
                    f"default {DEFAULTS[key]!r} will be used instead"
                )
                continue
            applied += 1
        logger.info("extended config: active, %d overrides", applied)
        if dropped:
            self._write_file(self._ext_path, tuple(EXTENDED_KEYS))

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
