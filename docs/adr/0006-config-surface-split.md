<!-- doc-class: living -->
# ADR 0006 — Configuration surface: two files, schema sections, stall watchdog

- Status: Accepted

## Context
`config.cfg` contained all configuration keys; `ConfigManager._load()` regenerated the file entirely if at least one key was missing, and `_write()` printed only `key=value` lines, so section headers and comments disappeared on every write. Most keys were never changed by hand (component bootstrap, cache TTLs, internal pool sizes, YouTube client experiments). A previous wall-clock timeout key was armed once per process: progress was parsed but was not a signal, so a live long download was killed near completion and wasted an attempt. The real function of the key is gate slot turnover, not correctness.

## Options
| # | Option | Consequence |
|---|---|---|
| 1 | Keep one schema and one file, tidy only the documentation and sections | The surface stays large, the README does not shrink |
| 2 | Hardcode internal keys into constants | The lever against a YouTube ban wave disappears: fixing requires rebuilding the exe |
| 3 | Two files behind the `extend_config` flag + schema sections + stall watchdog | Visible keys stay in `config.cfg`, tuning keys in `config_extended.cfg`, all levers preserved |
| 4 | `pace` / `speed` profiles instead of numeric pacing and concurrency keys | Fewer keys, but new concepts appear and README emergency recipes are rewritten |

## Decision
Option 3. The lever must survive external invalidation (a YouTube ban wave, a client change) without rebuilding the exe, and the user-facing surface must be readable quickly.
- **Layout.** Visible keys in sections; hidden keys in `config_extended.cfg`. Sections are stored in the schema and `_write()` prints `# <section>` before each group.
- **Flag.** `extend_config=true|false` (default `false`). Reading is two-phase: main, then extended on top. The flag `false` with an existing file gives a warning; the startup log line `extended config: active, N overrides` protects against a typo.
- **Key ownership.** Each key lives in exactly one file; on a duplicate the main file wins with a warning.
- **Removal.** The former force-quit timeout key and the drain deadline are removed: F10 #1 waits as long as needed, F10 #2 interrupts.
- **Watchdog.** `download_stall_timeout=120` (0 = disable) in extended; a heartbeat from the progress parser; window constants 60 s for startup and 900 s for postprocessing; the outcome is a retryable "stalled N s without progress", category `TIMEOUT`.

## Rejected
- Option 1: sections and documentation do not shrink the file.
- Option 2: a constant invalidated by YouTube turns a ban wave into a release.
- Option 4: adds concepts that are not in the code and requires rewriting the README recipes before it is needed.

## Consequences
- `config.cfg` and `config_extended.cfg` are recreated per the schema; old key names are ignored as unknown keys (ADR 0015).
- `extend_config=false` returns hidden keys to their defaults, even if the file exists.
- User comments inside `config.cfg` are not preserved: the file body is generated from the schema.
- After the deadline is removed, the only automatic limiter of a hung process is the watchdog.
