<!-- doc-class: living -->
# ADR 0008 — Config key namespace prefixes for `# Names and metadata`

- Status: Accepted

## Context
The visible `# Names and metadata` section of `config.cfg` was flat: name sanitizing, folder naming, music tags/covers and video chapters were mixed with no way to tell from the key which domain a switch belongs to. The date-prefix switch was especially misleading: its value was mostly `upload_date` and it wrote a `YYYY.MM.DD - ` prefix. A video-naming change adds a second date key, which makes the flat scheme worse.

## Options
| # | Option | Consequence |
|---|---|---|
| 1 | Rename all 12 keys to namespace names, alphabetize the section, add `video_date_prefix_playlist=true`, no migration | Self-describing `config.cfg`; existing user values for the 12 keys reset to defaults with a loader warning |
| 2 | Keep the old names, add only the new key | One good name next to twelve misleading ones; the readability goal is not met |
| 3 | Rename as in 1 plus an old-to-new alias map in the loader | Old user values survive one release; a dead alias table lives in the code indefinitely |
| 4 | Rename only the date pair (`video_date_prefix_*`) | Two keys fixed, ten others stay mixed |

## Decision
Option 1. The section is read by users directly in `config.cfg`, and the cost of the rename is mechanical, while migration infrastructure buys one release of value retention and then becomes permanent debt. The new key has to match the new scheme from day one.

The visible section now uses namespace prefixes:
- `folder_*`: `folder_article_to_end`
- `general_*`: `general_embed_metadata`, `general_force_unicode`, `general_sanitize_names`
- `music_*`: `music_clean_titles`, `music_embed_featured_artists`, `music_embed_sort_tags`, `music_embed_thumbnail_mp3`, `music_embed_thumbnail_opus`
- `video_*`: `video_date_prefix_playlist`, `video_date_prefix_standalone`, `video_embed_chapters`, `video_to_audio_crop_thumbnail`

## Rejected
- Option 2: leaves the section unreadable and creates a name clash by construction.
- Option 3: a permanent compatibility layer for a single-shot rename.
- Option 4: half the section fixed, half still mixed.
- Splitting `general_embed_metadata` into `music_` + `video_`: one switch still serves both audio tags and video `--embed-metadata`; a split is a behaviour change and out of scope here.
- Alternative prefixes `catalog_article_to_end`, `video_date_prefix_various`, `video_date_prefix_uploads`: `catalog` collides with the artist catalog, `various` with `ReleaseType.VARIOUS`, `uploads` with playlists being uploads too.

## Consequences
- Old key names are unknown keys: loader warning, ignored, defaults apply; no alias, no migration (ADR 0015).
- `general_embed_metadata` keeps driving both audio tags and video `--embed-metadata`; `video_embed_chapters` stays video-only; `music_clean_titles` stays YT Music-only; `folder_article_to_end` stays the artist-folder segment only; `video_to_audio_crop_thumbnail` keeps its meaning (covers of audio taken from a YouTube video; YT Music covers stay square unconditionally).
