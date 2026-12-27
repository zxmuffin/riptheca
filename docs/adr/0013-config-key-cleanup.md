<!-- doc-class: living -->
# ADR 0013 — Config hygiene: hardcode internal keys, drop Service state, order SCHEMA by section

- Status: Accepted (amended by ADR 0017)

## Context
- The config surface had 68 keys: 33 visible (`config.cfg`) and 35 extended (`config_extended.cfg` behind `extend_config`), per ADR 0012.
- Eight extended keys were internal plumbing (pool widths, scheduler window, checksum timeout, retention TTL, updater download retry settings) with no user-observable symptom.
- SCHEMA order was not alphabetical, a network timeout key sat in `Cache and catalog`, and a `Service state` section existed for exactly one internal key.

## Options
| # | Option | Consequence |
|---|---|---|
| 1 | Remove the internal keys, hardcode constants, ignore stale lines, order SCHEMA, drop the Service state section, move the network timeout to `Pauses and retries` | Fewer actionable knobs; user files rewritten once |
| 2 | Remove only the retention TTL plus the first group, keep the rest | Three same-class internal knobs remain |
| 3 | Keep all keys, only re-sort SCHEMA | Navigation improves, non-actionable knobs stay |
| 4 | Do nothing | Status quo |

## Decision
Option 1. The config exposes only levers a user can reason about; internal widths/timeouts and duplicate levers are hardcoded.
- Eight internal keys became constants. After ADR 0017, two of them returned to config as `release_group_window` and `ytdlp_extractor_retries`; the remaining constants are `TASK_TTL_MINUTES = 60` and `_RESOLVE_POOL_SIZE = 2` in `server/app.py`, `_COMPONENT_CHECKSUM_TIMEOUT = 30.0`, `_DOWNLOAD_RETRY_SLEEP_SECONDS = 2.0` and `_DOWNLOAD_RETRY_ATTEMPTS = 3` in `infra/updater.py`, and `_RESOLVE_CONCURRENCY = 4` in `resolvers/ytmusic_resolver.py`. Seam methods stay and return the constant.
- Stale lines of removed keys are handled like unknown keys (ADR 0015): one warning, a validation issue, the file rewritten without the line. `ConfigManager.set()` on a removed key raises `KeyError`.
- `SCHEMA` is the source of truth for section and key order and `DEFAULTS` mirrors its flattened order (`list(DEFAULTS) == schema_keys`); the pin is in `tests/infra/test_config.py`.
- The `Service state` section is removed; `ytmusic_http_timeout` moved to `Pauses and retries`.

## Rejected
- Option 2: leaves three borderline keys of the same class.
- Option 3: keeps eight non-actionable knobs in the extended file; the navigation problem remains.
- Option 4: status quo.

## Consequences
- The extended key list shrinks; the remaining extended keys are the user-tunable levers.
- Both generated config files change layout once on first save; loading is key-based, so no functional risk.
- Fixed values: task TTL always 60 min (0 = never-clean mode disappears); resolve lane always 2 workers; component fetch always 3 attempts x 2 s and a 30 s checksum timeout; catalog album lookup always 4 workers. (The extractor retry count became configurable again under ADR 0017 as `ytdlp_extractor_retries`.)
- `TaskRegistry(ttl_minutes: int = 60)`, `DEFAULT_STALE_TIMEOUT_SECONDS = 4200` and progress `_FINISHED_TTL_SECONDS` are unchanged.
