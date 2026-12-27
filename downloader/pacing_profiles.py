"""Session-scoped pacing profiles switched with F4/F5.

A profile is a table of config overrides that lives in memory only:
nothing is written to ``config.cfg`` / ``config_extended.cfg``, so a
restart drops the choice and the recorded values apply again. The
``high`` profile is the shipped ``DEFAULTS`` table itself, so the
aggressive profile cannot drift from the defaults.
"""

from __future__ import annotations

from typing import Any

from infra.config import DEFAULTS

CONFIG_STATE = "config"

PROFILE_KEYS: tuple[str, ...] = (
    "max_downloads_per_hour",
    "download_burst_minutes",
    "max_concurrent_downloads",
    "release_group_window",
    "fragment_budget",
    "audio_sleep_requests",
    "audio_min_sleep_interval",
    "audio_max_sleep_interval",
    "sleep_requests",
    "min_sleep_interval",
    "max_sleep_interval",
    "album_sleep_interval",
    "rate_limit_cooldown_minutes",
    "bot_cooldown_minutes",
    "ytdlp_retries",
    "ytdlp_fragment_retries",
    "ytdlp_extractor_retries",
    "ytdlp_retry_sleep_seconds",
    "job_retries",
    "job_retry_sleep_seconds",
)

PROFILES: dict[str, dict[str, Any]] = {
    "low": {
        "max_downloads_per_hour": 300,
        "download_burst_minutes": 5,
        "max_concurrent_downloads": 2,
        "release_group_window": 1,
        "fragment_budget": 18,
        "audio_sleep_requests": 2.0,
        "audio_min_sleep_interval": 3,
        "audio_max_sleep_interval": 8,
        "sleep_requests": 2.0,
        "min_sleep_interval": 3,
        "max_sleep_interval": 10,
        "album_sleep_interval": 10,
        "rate_limit_cooldown_minutes": "60,120,240",
        "bot_cooldown_minutes": "5,15,60",
        "ytdlp_retries": 1,
        "ytdlp_fragment_retries": 1,
        "ytdlp_extractor_retries": 0,
        "ytdlp_retry_sleep_seconds": 15,
        "job_retries": 0,
        "job_retry_sleep_seconds": 20,
    },
    "medium": {
        "max_downloads_per_hour": 700,
        "download_burst_minutes": 10,
        "max_concurrent_downloads": 6,
        "release_group_window": 2,
        "fragment_budget": 28,
        "audio_sleep_requests": 1.0,
        "audio_min_sleep_interval": 2,
        "audio_max_sleep_interval": 5,
        "sleep_requests": 1.0,
        "min_sleep_interval": 2,
        "max_sleep_interval": 6,
        "album_sleep_interval": 6,
        "rate_limit_cooldown_minutes": "30,60,120",
        "bot_cooldown_minutes": "2,10,30",
        "ytdlp_retries": 2,
        "ytdlp_fragment_retries": 2,
        "ytdlp_extractor_retries": 1,
        "ytdlp_retry_sleep_seconds": 8,
        "job_retries": 1,
        "job_retry_sleep_seconds": 10,
    },
    "high": {key: DEFAULTS[key] for key in PROFILE_KEYS},
}

RING: tuple[str, ...] = (CONFIG_STATE, "low", "medium", "high")

# Safe start: the app boots on the conservative profile; the recorded
# config values stay reachable as the ``config`` ring state.
DEFAULT_STATE = "low"


def step(state: str, delta: int) -> str:
    """Move *delta* positions along the ring, wrapping around."""
    if state not in RING:
        state = CONFIG_STATE
    return RING[(RING.index(state) + delta) % len(RING)]


def overrides(state: str) -> dict[str, Any]:
    """Config overrides for *state*; empty for the config state."""
    return dict(PROFILES.get(state, {}))


class ProfileSwitcher:
    """The F4/F5 ring: config -> low -> medium -> high -> config.

    Boots on ``low``: the overrides are pushed from the constructor, so
    the aggressive defaults are opt-in, not the starting point.
    """

    def __init__(self, config: Any, downloader: Any, progress: Any) -> None:
        self._config = config
        self._downloader = downloader
        self._progress = progress
        self._state = DEFAULT_STATE
        self._push()

    def hint(self) -> str:
        return f"F4/F5 Pacing [{self._state}]"

    def cycle(self, delta: int) -> None:
        self._state = step(self._state, delta)
        self._push()
        self._progress.set_hotkey_hint("f4", self.hint())
        self._progress.log(
            "milestone", f"Pacing profile: {self._state}"
        )

    def _push(self) -> None:
        table = overrides(self._state)
        if table:
            self._config.set_session_overrides(table)
        else:
            self._config.clear_session_overrides()
        self._downloader.refresh_pacing()
