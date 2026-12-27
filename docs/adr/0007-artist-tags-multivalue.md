<!-- doc-class: living -->
# ADR 0007 — Artist tags: multi-value and ID3v2.4

- Status: Accepted

## Context
`DownloadJob.artist` joined the declared artists into a string with `/`; Opus split it back, while MP3 wrote the string as a single value. ID3v2.3 does not distinguish `/` inside a name from a list separator, so `AC/DC` in some readers splits into two artists. An explicit list of values and a format that supports multi-value without data loss are needed.

## Decision
1. `DownloadJob.artists: list[str]` — the declared artists of the track; `artist: str` stays the display/folder string.
2. The key `music_embed_featured_artists` (bool, default `false`) in the "Names and metadata" section, right after `general_embed_metadata`: `false` — primary only, `true` — all declared artists.
3. Primary: `artists[0]` → `album_artist` → `artist`.
4. MP3 is written as ID3v2.4 (UTF-8), multi-value — a NULL separator; `tags.save(..., v2_version=4)` keeps the version deterministic.
5. Opus: `artist` — a list of values; splitting the string by `/` is removed.
6. Artist duplicates are removed preserving order; the yt-dlp string is not parsed.

## Alternatives
- Joining by `/`: does not distinguish `AC/DC` from two artists; rejected.
- A service non-printable separator: leaks into logs and serialization; rejected.
- Primary only, always: loses featured artists; rejected as the default.

## Consequences
- New downloads get honest multi-value tags; old files do not migrate.
- `music_embed_featured_artists=false` changes the previous Opus behavior (previously all artists were written).
- ID3v2.4 compatibility checked: mp3 displays correctly in AIMP, Explorer and mp3tag; Opus `ARTIST` with `/` (`AC/DC`) is shown by Explorer as `AC; DC`, while AIMP and raw tags show it correctly; no fallback is needed.
