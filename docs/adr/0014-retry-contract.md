<!-- doc-class: living -->
# ADR 0014 — Retry family contract — layer-prefixed keys, integer job pause, shared yt-dlp retry flags

- Status: Accepted (partially superseded by ADR 0015 and ADR 0017)

## Context
Retries live in five layers, and their keys did not say which layer they own:
- L1 job wrapper — a 403-named attempts key and a float sleep (used as `range(attempts + 1)`); the name said 403 but it also covers 429, timeout and the stall watchdog.
- L2 end-of-batch pass — a bool pass key plus an integer attempts key; `false` was exactly `attempts=0`, so two keys encoded one control.
- L3 yt-dlp internals — hardcoded `--retries 3`, `--fragment-retries 3` and extractor retries 2 in `_common_args()`, plus `--retry-sleep` read raw from config; `--extractor-retries` retries the network extraction chain (webpage/player/JS), the most expensive attempt per quota (~3 counted requests per track) and the stage that raises bot detection. The resolver passed no retry flags and ran on yt-dlp defaults 10/10/3 while the downloader used 3/3/2.
- L4 infra helpers — `retry_call(attempts=3, base_delay=0.5)` and updater download retry constants: not exposed.
- L5 cross-session — `retry_candidates.json` + prompt (not a counter).

The family had no owner namespace prefix although ADR 0008/0013 namespace every other key; `attempts` meant total tries in `retry_call` and extra retries in the job wrapper; defaults and code fallbacks disagreed; the resolver ran on yt-dlp defaults.

## Options
| # | Option | Consequence |
|---|---|---|
| 1 | Full contract: renames + pair merge + integer job pause + shared yt-dlp retry args in `ytdlp_cli` + `DEFAULTS` as the only default source | Every retry key says its layer and its unit; one concept = one key; resolver aligned to 3/3/2 |
| 2 | Minimal: keep names, only align code fallbacks to `DEFAULTS` and name the yt-dlp literals | Fixes the silent drift, leaves misleading names and the bool+int pair |
| 3 | Renames only, no pair merge, no resolver alignment | Layer prefixes done, but the redundant pair and the resolver 10/10/3 debt remain |
| 4 | Renames + merge + new config keys for the yt-dlp flags | Reverses ADR 0013's hardcoding of extractor retries; more promises for a bounded failure mode |

## Decision
Option 1.
- D1 No new keys at this step. The yt-dlp trio and infra constants stay hardcoded (ADR 0013 removed extractor retries and updater download retry keys on purpose).
- D2 The retry keys become: `job_retries` (int, 1, clamp 0..5); `job_retry_sleep_seconds` (int, 8, clamp 0..60); `ytdlp_retry_sleep_seconds` (int, 5, clamp 0..60).
- D3 Merge: `batch_retry_passes` (int, 0 = off, clamp 0..3), matching the user-facing `pass 1/2` text in `ReleaseTaskRunner._run_retry_passes`.
- D4 `job_retry_sleep_seconds` is int: the reader uses `read_int`; `sleep_requests` is the only float key in the schema; integration tests use 0 instead of 0.05.
- D5 yt-dlp numbers stay at 3/3/2 — the invariant `2 (extractor) < 3 (retries) = 3 (fragments)` mirrors the cost per attempt: extractor retries multiply by 1 but are the dearest (quota + bot detection), `--retries` by file, `--fragment-retries` by fragment.
- D6 Hardening, not exposure: the trio becomes a `retry_args()` helper in `infra/ytdlp_cli.py`, used by the downloader and `YTDLPResolver`; `--retry-sleep` is read with `read_int(..., DEFAULTS["ytdlp_retry_sleep_seconds"], minimum=0, maximum=60)` and stays downloader-only. The resolver is aligned to extractor retries 2.
- D7 Single source of defaults: every retry reader passes `DEFAULTS[key]` instead of a literal.
- D8 Legacy migration — superseded by ADR 0015: retired names are ordinary unknown keys on load (one warning, a validation issue, the owning file rewritten without the line).

ADR 0017 later returned the yt-dlp retry trio to config as `ytdlp_retries`, `ytdlp_fragment_retries` and `ytdlp_extractor_retries` (defaults 3/3/2), so D1's hardcoding for those three is superseded; `retry_args(config)` reads the config values.

## Rejected
- Option 2: leaves the misleading names and the hidden bool+int interaction.
- Option 3: the pair stays two keys for one value, and the resolver keeps burning 10 retries inside a 120 s `resolve_timeout`.
- Option 4: reverses ADR 0013 and adds keys for a failure mode already bounded by the hardcodes.
- Reusing the updater's binary download retry names: they would revive stale extended-config lines with a different meaning.
- Unifying yt-dlp numbers to 3/3/3 or 2/2/2: one costs ~3 more counted quota requests before bot detection, the other saves requests at the cost of a transient CDN retry that needs a full process restart.
- Deferring the resolver alignment: the resolver was the one layer still running on yt-dlp defaults.
- Exposing the yt-dlp trio as config keys: rejected at this step (later reversed by ADR 0017).

## Consequences
- A key name answers "which layer" and "what is counted"; `job_retries=0` + `batch_retry_passes=0` is an honest "no retries from us".
- `job_retry_sleep_seconds` loses sub-second granularity (int) — tests that needed 0.05 now use 0; the float count in the schema drops to one key.
- The resolver runs with the shared trio (extractor retries 3 -> 2); playlist/album integration tests must stay green.
- Out of scope: resolver pacing flags, `retry_call` parameter rename, `_validate_semantics` literals (120/36/8), retry queue format.
