<!-- doc-class: living -->
# ADR 0018 — Release selection per request and per-type subfolder keys

- Status: Accepted

## Context
- Three visible keys `batch_get_albums`, `batch_get_eps`, `batch_get_singles` (bool, default `true`, `# Paths and layout`) decided which release types a YouTube Music artist page resolved; `separate_release_types` (bool, default `true`) added the `Albums`/`EPs`/`Singles` level inside the artist folder and `separate_formats` (bool, default `true`) the `mp3`/`opus`/`video` level above it.
- The release types worth downloading are chosen per click, not once per session: an artist whose catalog is singles only, or an artist whose albums the user already has, is decided when the link is opened. With a global key the user had to stop the app, edit `config.cfg` and restart.
- The artist shelf pre-filter (`_section_enabled`) rested on `_detect_category()` regexes over shelf titles, so "singles only" depended on YouTube Music never filing a single under the "Albums" shelf.
- The task registry deduplicated active requests by `(url, mode, quality)`, so two requests for the same artist with different release types would have collapsed into one and the second one would have been dropped silently.
- One folded key per layout decision cannot express "albums in the artist folder, EPs and singles in their own folders", which is the layout the user wants.

## Options
| # | Option | Consequence |
|---|---|---|
| 1 | `release_filter` in the request body, `batch_get_*` removed, full artist resolve with a post-filter on `ReleaseGroup.type` | Per-click control; correctness independent of the shelf heuristic; resolve cost no longer depends on the filter |
| 2 | Keep `batch_get_*` and add a request override | Two sources of truth for one decision |
| 3 | Keep a shelf pre-filter per requested type | Correctness depends on the shelf-title heuristic; EP has no shelf of its own |
| 4 | Keep `separate_release_types` and add a per-release relabel ("force to singles" on a release page) | Two mechanisms under one menu item; the folder of an already downloaded release changes on demand |

## Decision
Option 1.
- `POST /download` accepts an optional `release_filter` (`album` | `ep` | `single`, the `ReleaseType` values; absent = every type). It is validated as a closed set (`400 Invalid release_filter`) and applied **only** on the artist branch of the resolver; on any other URL it is ignored with one INFO line, never an error.
- The artist branch resolves **every** release of both catalog shelves and keeps the groups whose `ReleaseGroup.type` matches the filter (`_filter_releases`). The shelf pre-filter and the config reads in the resolver are removed (`_BATCH_GET_FLAGS`, `_batch_get`, `_section_enabled`, `_keep_release`).
- The task registry dedup key becomes `(url, mode, quality, release_filter)`; `TaskRecord` and `DownloadJob` carry `release_filter`, and the retry dedup key, the queued session task and the resume path carry it too.
- `batch_get_albums`, `batch_get_eps`, `batch_get_singles`, `separate_release_types` and `separate_formats` are removed (no migration, ADR 0015). Layout keys become `subfolder_formats` (`true`), `subfolder_albums` (`false`), `subfolder_eps` (`true`), `subfolder_singles` (`true`).
- The browser extension gains `Audio of choice (mp3)` and `Audio of choice (opus)` submenus (`Albums only` / `EPs only` / `Singles only`), declared with `contexts: ["page"]` and `documentUrlPatterns` limited to `*://music.youtube.com/@*`, `*://music.youtube.com/channel/*`, `*://music.youtube.com/browse/MPADUC*`; their menu ids use the `riptheca-choice-` prefix so they cannot be swallowed by the `riptheca-audio-` branch.

## Rejected
- Option 2: the config key and the request field would disagree with no tie-breaker.
- Option 3: EP has no shelf; the shelf title is a heuristic.
- Option 4: "force to singles" on a single-release page is already the resolver's own type, so the lever is nearly a no-op while it doubles the menu semantics.
- `group_*`, `separate_*`, `folder_*` as the new layout prefix: `group` collides with `ReleaseGroup`/`release_group_window`, `separate` names the same act from the wrong side, `folder` is already used by `download_folder` and `folder_article_to_end`.

## Consequences
- The default layout changes: albums land in `<Artist>/<Year> - Album>/`, EPs and singles stay under `<Artist>/EPs|Singles/`. Releases already on disk under `<Artist>/Albums/` are not adopted from the new path, so re-downloading one creates a second copy; `subfolder_albums=true` restores the old layout.
- A user who had `separate_formats=false` gets the default `true` — format folders return.
- The five removed keys are unknown keys from now on: one warning each and a validation issue (ADR 0015).
- Artist pages on `www.youtube.com` keep the plain menu (the patterns are `music.youtube.com` only) while the resolver still resolves them as artists: only "all types" there.
- An extension that predates this change sends no `release_filter`; the artist branch then downloads every type (one line in the log).
- The filter does not reduce resolve work: every artist request resolves the full catalog, and the warm `_album_cache` serves the next filtered request.
- Overlapping filters on the same artist (e.g. "all types" then "EPs only") run as two tasks and can download the same file concurrently; a process-wide in-flight output-path claim registry is a separate follow-up.
- Two clicks with different filters on the same artist produce two tasks with two progress rows (percent instead of ETA while both are active).
- `# Paths and layout` lists the four `subfolder_*` keys as one contiguous level-ordered group — `subfolder_formats` first, then `subfolder_albums`/`subfolder_eps`/`subfolder_singles` — the only exception to the alphabetical `SCHEMA` order of ADR 0013; key order is cosmetic, loading is key-based.
