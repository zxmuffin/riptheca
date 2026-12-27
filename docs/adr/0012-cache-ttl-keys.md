<!-- doc-class: living -->
# ADR 0012 — Self-explanatory cache TTL keys and unified `0` semantics

- Status: Accepted (migration clause superseded by ADR 0015)

## Context
- Cache TTLs live in `config_extended.cfg` behind `extend_config`.
- The previous in-memory TTL key read like a global TTL, while another key covered four namespaces (`albums`, `playlists`, `album_ids`, `songs`) with different change rates.
- `0` meant opposite things: `0` in the memory TTL disabled L1, while `DiskCache(ttl_seconds=0)` meant "never expires" and `DiskCache.cleanup()` fell back to a 30-day cutoff, so a "never expiring" entry could still be deleted.
- The `Router` resolve TTL was hardcoded, the `resolve` namespace was never cleaned at startup, and the memo had no cap; thumbnail cache size was fixed at 200 MB.
- Config key names must be self-explanatory.

## Options
| # | Option | Consequence |
|---|---|---|
| 1 | Self-explanatory renames + new keys + unified `0` semantics (`DiskCache` `None` = never expires, `0` = disabled), L1 clamp to namespace TTL, Router configurable TTL/startup cleanup/memo cap, `cache_thumbnail_max_mb`, drop `channel_ids` 365-day cleanup | Every key says what it controls; one `0` semantics |
| 2 | Minimal new keys only: add `cache_resolve_ttl_minutes` and `cache_playlists_ttl_days`; keep old names and old `0` semantics | No migration, but misleading names remain; L1>L2 and two `0` meanings remain |
| 3 | Rename only the memory TTL key; keep the shared album TTL key for albums/album_ids/songs; add resolve/playlists keys | Fewer keys, but one TTL still mixes albums, album_ids and songs |
| 4 | Full per-namespace split: separate album-ids, albums and songs TTL keys | Maximum control, but the album-id mapping is stable and shares the album metadata lifecycle |
| 5 | Document-only: keep hardcoded TTL, old names, old `0` semantics | L1 can outlive L2, opposite `0` meanings, Router cleanup/memo gap remain |

## Decision
Option 1, with variant B for `album_ids` (shares the album metadata key) and variant A for `songs` (own key). Key matrix:
- `cache_memory_ttl_minutes` (int, default `60`; L1 only; `0` disables L1; effective per-namespace L1 TTL = `min(memory, namespace TTL)`; namespace TTL `0` disables both layers for that namespace).
- `cache_catalog_ttl_hours` (int, default `24`; `0` disables the catalog disk cache).
- `cache_album_metadata_ttl_days` (int, default `30`; covers `albums` + `album_ids`; `0` disables both).
- `cache_playlists_ttl_days` (int, default `1`; namespace `playlists`; `0` disables).
- `cache_songs_ttl_days` (int, default `30`; namespace `songs`; `0` disables).
- `cache_resolve_ttl_minutes` (int, default `10`; Router; wired from `main.py`; `0` disables; startup `cleanup()`; memo cap `512`).
- `cache_thumbnail` (bool) stays the on/off switch; `cache_thumbnail_max_mb` (int, default `200`; `0` = no size cap); both grouped in `Cache and catalog`.
- `DiskCache(ttl_seconds: int | None = None)`: `None` = never expires (internal only), `0` = disabled (`get()` -> `None`, `set()` no-op, `cleanup()` no-op), `>0` = seconds; `cleanup(max_age_days=None)` derives the cutoff only from `ttl_seconds > 0` (no 30-day fallback; explicit `max_age_days` still honored).
- `channel_ids`: no config key; construct with `ttl_seconds=None`; remove `cleanup(max_age_days=365)`; document as never-expiring.
- Migration: none — ADR 0015 removed config-key migration and retired-name tracking; old cache TTL names are ordinary unknown keys: one warning, a validation issue, the owning file rewritten without the line.
- Thumbnail: `cache_thumbnail_max_mb` is passed to `ThumbnailManager.cleanup_cache` when the batch cleanup runs; `cache_thumbnail=false` keeps bypassing cache read/write.
- yt-dlp cache, updater memo, progress/pacing/integrity/session/retry/extension TTLs are unchanged.

## Rejected
- Option 2: leaves misleading names and the two conflicting `0` meanings in place.
- Option 3: one TTL for albums, album_ids and songs means the key name still does not describe what it controls.
- Option 4: a separate album-id knob contradicts the stable `OLAK5uy_` -> `MPREb_` mapping.
- Option 5: no behaviour change; L1/L2 mismatch and Router cache gaps remain.

## Consequences
- Config keys become self-explanatory: `cache_memory_ttl_minutes`, `cache_resolve_ttl_minutes`, `cache_catalog_ttl_hours`, `cache_album_metadata_ttl_days`, `cache_playlists_ttl_days`, `cache_songs_ttl_days`, `cache_thumbnail`, `cache_thumbnail_max_mb`.
- `0` semantics unified: documented as "layer/namespace disabled" for every user-facing TTL; never-expire exists only as the internal `None` sentinel; the implicit 30-day cleanup fallback disappears; `channel_ids` is documented as never-expiring.
- L1/L2 interaction: per-namespace L1 TTL is clamped to the namespace disk TTL, so L1 can no longer serve an entry after the disk TTL expired; `cache_memory_ttl_minutes=0` disables only L1 (disk still works); a namespace TTL of `0` disables both layers for that namespace.
- Router: `cache_resolve_ttl_minutes` drives the L1 memo and the `resolve` `DiskCache`; construction with `0` is a pass-through; startup calls `cleanup()` non-fatally; the memo trims expired then oldest entries above 512.
- Legacy cache TTL names found in a config file are ignored as unknown keys (ADR 0015), logged with one warning, reported as a validation issue; the file is rewritten without the stale lines.
- Thumbnail: `cache_thumbnail_max_mb=0` disables size eviction; `cache_thumbnail` still gates reads/writes; cleanup remains once per completed batch; `.cache/thumbnails` layout unchanged.
- `.cache` JSON payload `{"ts", "value"}` is unchanged; no on-disk migration is needed. Only the `resolve` namespace gains an additive startup cleanup.
