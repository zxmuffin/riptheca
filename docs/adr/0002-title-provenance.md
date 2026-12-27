<!-- doc-class: living -->
# ADR 0002 — Title provenance for downloaded media names

- Status: Accepted

## Context
A `music.youtube.com/playlist?list=...` URL matched none of the patterns in `Router._is_ytmusic_url()`, and any `watch?v=` was explicitly forced to yt-dlp, so the YT Music playlist was resolved by `YTDLPResolver._parse_playlist()` with `--flat-playlist`: `title` was the YouTube video title, `track_number` the entry index, and the folder was the playlist title via the `ReleaseType.VARIOUS` branch of `Sorter.resolve()`. The download itself ran with `youtube_audio_client` (`ytdlp_cli.client_args()`), so the fetched record and the tags carried YT Music metadata. Nothing reconciled the two: `MetadataInjector` wrote the resolve-time `job.title`, so the injected title agreed with the wrong filename.

Observed on disk: a track named after the YouTube video title while the page and tags showed the YT Music title; the filename text existed nowhere else after the uploader renamed the video.

## Options
| # | Option | Consequence |
|---|---|---|
| 1 | Warn-only reconciliation: print the actual title after move, log `title mismatch`, keep the resolve-time name | Divergence becomes visible in logs but the misleading name stays on disk forever |
| 2 | Rename after download from the actual fetched metadata, second naming pass through `Sorter` | Names always match the record at write time; needs `no_overwrite` interplay and a defined multi-artifact scope |
| 3 | Route YT Music playlist URLs to `YTMusicResolver` and resolve via `client.get_playlist` | Filenames match what the Music UI showed; plain `youtube.com` sources keep video titles |
| 4 | Two-phase resolve: drop `--flat-playlist` and fetch full metadata for every entry | Accurate at resolve time; multiplies network cost on artist catalogs and still goes stale before the download |
| 5 | NFKC-fold on-disk names (fold first, then forbidden-char map) | Names become searchable and typable; changes the shape of names written from now on |

## Decision
Option 3 as the primary fix, option 2 as the mandatory safety net, option 5 applied to new writes only.

The name on disk must equal the name the user saw at the source at the moment the record was fetched. Routing supplies the correct source (music metadata instead of a video listing); reconciliation guarantees the written name matches the fetched record. Neither alone satisfies the criterion: option 3 still trusts resolve-time data, and option 2 alone still picks the wrong source.

## Rejected
- Option 1: a permanently wrong name is worse than a missing one; the file cannot be found, matched or fixed later, and the warning only helps someone reading logs.
- Option 3 alone: leaves every renamed video and every plain `youtube.com` URL able to diverge silently.
- Option 4: playlist entry counts reach hundreds (mixes are capped by `playlist_max_tracks`, artist catalogs run to thousands), so per-entry metadata multiplies latency and rate-limit risk, and staleness between resolve and download remains.
- Option 5 for existing files: mass-renaming an already written library is irreversible and outside the reported scope.
- Explicitly not changing `watch?v=` routing: music watch URLs keep yt-dlp plus `enrich_video`; widening that belongs to a separate decision.

## Consequences
- A YT Music playlist resolves as `ReleaseType.VARIOUS` with canonical music titles, artists and track numbers; the folder stays the playlist title, so the file layout does not change shape.
- `YTDLPDownloader` gains another `--print-to-file` target alongside the existing `filepath`/`upload_date`/`release_date`/`release_year` pattern; the comparison result reaches the reporter so a mismatch is visible without debug mode.
- `MetadataInjector` no longer silently accepts divergence: it injects the reconciled title, or a mismatch is a warning.
- `Sorter` order becomes fold → forbidden-char map, because NFKC maps `U+FF1A`/`U+FF5C`/`U+29F8` back to Windows-invalid `:`/`|`/`/`.
- A fold flag is exposed through `DEFAULTS`; existing libraries are never migrated.
