<!-- doc-class: living -->
# ADR 0017 — Workload pacing profile as config keys

- Status: Accepted (amends ADR 0013)

## Context
- The per-session request profile was code-only: audio pre-escalation profile (0.5/1/2) in `_sleep_args()`, burst divisor 6.0, bot ladder (1,5,15), rate-limit ladder (20,40,60) in `downloader/pacing.py`, the yt-dlp retry trio 3/3/2 in `infra/ytdlp_cli.py`, gate batch width 2 in `server/app.py`.
- A real session ended with a forced YouTube sign-out (LOGIN_INFO dropped, 598 -> 448 cookies) after 1250 downloads/h at 12 concurrent; the only way to back off was to edit code and rebuild.
- ADR 0013 turned 8 keys into constants; two of them are workload levers, the other six stay internal by its own criterion.
- Extended config (`config_extended.cfg` behind `extend_config=true`) is the documented home for tuning keys outside the visible surface.

## Options
| # | Option | Consequence |
|---|---|---|
| 1 | 10 self-explanatory keys in extended config; defaults equal the existing constants | Profile tunable without a rebuild; visible surface unchanged |
| 2 | Pacing keys only: skip `release_group_window` and `ytdlp_extractor_retries` | The two workload levers (batch size, dearest retry wave) stay hardcoded |
| 3 | One preset key | Hides numbers, no per-knob tuning, every new preset is code |
| 4 | Do nothing | Every profile change needs a rebuild |

## Decision
Option 1. A user-tunable lever needs a name the user can reason about and a default that reproduces the previous behavior exactly; everything else stays code. Defaults reproduce the previous argv byte-for-byte, so behaviour changes only when the user sets values.

| key (all extended) | SCHEMA section | type | default | range |
|---|---|---|---|---|
| `download_burst_minutes` | YouTube access | int | 10 | 1..60 |
| `release_group_window` | Speed and concurrency | int | 2 | 1..8 |
| `audio_sleep_requests` | Pauses and retries | float | 0.5 | 0..10 |
| `audio_min_sleep_interval` | Pauses and retries | int | 1 | 0..60 |
| `audio_max_sleep_interval` | Pauses and retries | int | 2 | 0..60 |
| `rate_limit_cooldown_minutes` | Pauses and retries | str CSV | `20,40,60` | 1..4 positive rungs |
| `bot_cooldown_minutes` | Pauses and retries | str CSV | `1,5,15` | 1..4 positive rungs |
| `ytdlp_retries` | Pauses and retries | int | 3 | 0..10 |
| `ytdlp_fragment_retries` | Pauses and retries | int | 3 | 0..10 |
| `ytdlp_extractor_retries` | Pauses and retries | int | 2 | 0..10 |

- Ladders are comma-separated minutes parsed by the shared helper `read_minute_list(config, key)` in `infra/config.py`: returns a tuple of seconds, garbage yields the `DEFAULTS` ladder plus a validation issue, the last rung saturates, more than 4 rungs is invalid.
- The cooldown ladders stop being imported constants and become per-downloader values read through that helper; the burst becomes `set_budget(downloads_per_hour, burst_minutes=...)` where burst = `max(1, downloads_per_hour * burst_minutes / 60)`.
- `ytdlp_cli.retry_args()` becomes `retry_args(config: IConfig | None = None)`; the downloader and `resolvers/ytdlp_resolver.py` pass their config, so one source feeds both paths.
- Audio keeps two profiles: `audio_*` until escalation, then the existing generic `sleep_requests` / `min_sleep_interval` / `max_sleep_interval` trio.
- ADR 0013 is amended, not superseded: `release_group_window` and `ytdlp_extractor_retries` return to config; `TASK_TTL_MINUTES`, `_RESOLVE_POOL_SIZE`, `_RESOLVE_CONCURRENCY`, `_COMPONENT_CHECKSUM_TIMEOUT`, `_DOWNLOAD_RETRY_ATTEMPTS`, `_DOWNLOAD_RETRY_SLEEP_SECONDS` stay constants.
- `release_group_window` is a new name; the previous name stays an ordinary unknown key (ADR 0015 — no alias, no migration).

## Rejected
- Option 2: leaves the batch width and the dearest retry wave hardcoded — exactly the two levers a bot wall makes relevant.
- Option 3: a preset key cannot be validated per knob and forces code for every new profile.
- Option 4: status quo — every tuning needs a rebuild.

## Consequences
- The new keys apply only with `extend_config=true` (the shipped `config.cfg` has it `false`); the conservative profile needs that flag first.
- Defaults equal the previous constants, so `--retries 3 --fragment-retries 3 --extractor-retries 2`, the 0.5/1/2 audio argv and burst 208 at 1250/h stay identical.
- `_validate_semantics` gains: CSV rungs must be 1..4 positive ints; `audio_max_sleep_interval >= audio_min_sleep_interval`; `release_group_window >= 1`.
- Out of scope: no conservative values are written to any config file; the resolve-lane width and updater constants stay hardcoded.
