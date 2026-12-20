<!-- doc-class: living -->
# Riptheca

[![CI](https://github.com/zxmuffin/riptheca/actions/workflows/ci.yml/badge.svg?branch=master)](https://github.com/zxmuffin/riptheca/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/zxmuffin/riptheca?cacheSeconds=60)](https://github.com/zxmuffin/riptheca/releases/latest)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](https://github.com/zxmuffin/riptheca/blob/master/LICENSE)
![Windows 10/11](https://img.shields.io/badge/platform-Windows%2010%2F11-0078D4)
![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-3776AB)

Riptheca saves video and audio from **YouTube** and **YouTube Music** with a single right-click in your browser. It is a thin Windows shell that orchestrates the tools you already trust — `yt-dlp`, `ffmpeg`/`ffprobe`, `node.js` and `ytmusicapi`.

## Why it exists

I wanted a one-click way to download an entire YouTube Music artist page into a neatly organized library. Everything else grew from that.

## How it works

1. **Right-click.** The browser extension posts to the local server (`127.0.0.1:5000`) with the page you are on, the link you clicked and the download mode you picked (video quality or audio format).
2. **Resolve.** Riptheca works out what the link is and builds the download job.
3. **Download and file.** `yt-dlp` fetches the files through `ffmpeg`/`ffprobe`, then Riptheca post-processes them: renames the files, sorts them into folders, writes tags and saves covers.

```text
Browser ──▶ Riptheca (127.0.0.1:5000) ──▶ yt-dlp · ffmpeg · node · ytmusicapi
            │
            ▼
            <Artist>/<Albums|Singles & EP>/<Year> - <Album>/01 - Track.mp3
```

![Riptheca window](screenshot.png)

## Highlights

- **One right-click.** A video, a single track, an album, a playlist or a whole artist catalog — straight from the browser context menu.
- **Whole catalogs.** On a YouTube Music artist page Riptheca resolves every album and single and queues them all in one go — not just the link you right-clicked.
- **A real library.** Music is filed as `Artist / Albums / 2021 - Album / 01 - Track.mp3`, with one `cover.png` per release.
- **Quality, your way.** Pick a ceiling (`BESTp`…`144p`) and rank formats by compression, bitrate or FPS; video is remuxed to `mkv`, `mp4` or `webm`.
- **Tunable naming.** Prefix video names with the release date (`2021.08.10 - Video.mkv`), strip `(Official Video)` / `[Remastered]` from music titles, fold Unicode.
- **Player-friendly files.** ID3/Opus tags, artist sort tags, embedded covers (mp3/opus), 1:1 cover crop, embedded video chapters.
- **31 settings in a text file.** `config.cfg` next to the exe is plain `key=value` you edit by hand; `extend_config=true` unlocks 31 more (timeouts, caches, pools, pauses).
- **Built for real YouTube.** 12 parallel downloads, adjustable on the fly with `F4`/`F5`, adaptive fragment budget, automatic retries on `403`/`429`/timeouts, cookies from your browser or a `cookies.txt`, and a queue that survives restarts and offers resume.
- **Private & portable.** Runs locally, no account, no cloud, no telemetry: a single `Riptheca.exe` with settings, logs and cache files kept right next to it.

## Requirements

- **Windows 10 or 11.**
- **Firefox** (recommended) for starting downloads from the browser.
- **Internet access** on first launch so Riptheca can download its helper tools.

A Chrome version of the extension is included, but it is untested and best treated as experimental.

## First launch

1. Put `Riptheca.exe` in a dedicated folder, such as `C:\Riptheca`.
2. Double-click it. On first launch, Riptheca asks to download its required components; confirm and wait a moment.
3. Once `Components ready.` appears, it is ready for downloads, showing a log at the top and a progress panel below (`queued / active / finished / failed / total`).

On first run, Riptheca also creates an `extensions/` folder for the browser add-on and a `config.cfg` file for settings.

**Keyboard shortcuts in the Riptheca window:**

- `F2` — open the download folder.
- `F3` — pause or resume.
- `F4` / `F5` — lower or raise the concurrent download limit.
- `F10` — safe quit: lets active downloads finish and saves unfinished ones for next time (press again to exit right away).
- `Ctrl+C` — quit immediately.

## Installing the browser extension

### Firefox

1. Open `about:debugging#/runtime/this-firefox`.
2. Click **Load Temporary Add-on…**.
3. Pick `manifest.json` inside `extensions/firefox/` next to `Riptheca.exe`.

Temporary add-ons stay loaded until Firefox restarts. Permanent installation requires a signed extension, which is not provided.

### Chrome (untested)

Open `chrome://extensions`, turn on **Developer mode**, click **Load unpacked**, and select `extensions/chrome/`.

## How to use

### Video

Right-click a video link or page → **Riptheca** → pick **Video (Compression)**, **Video (Bitrate)** or **Video (FPS)** → choose a quality ceiling (`BESTp` for the best available, down to `144p`). The three Video entries set how yt-dlp ranks formats inside that ceiling: Compression keeps its default ranking, Bitrate prefers the highest bitrate, FPS prefers the highest frame rate when one exists. The quality is a ceiling, not an exact height — if the chosen one is not available, yt-dlp takes the next best below it.

### Music: track, album, playlist

**!!! IMPORTANT NOTE !!!**
YouTube Music replaces the context menu.
In this scenario you need to use SHIFT + Right-click combination in order to access the standard browser context menu.

SHIFT + Right-click → **Riptheca** → **Audio** → `mp3` or `opus`.

- A track link queues that single song.
- An album or playlist link queues every item in it.

### Full artist catalog

1. Open the artist page on YouTube Music (for example, `music.youtube.com/@artist`).
2. SHIFT + Right-click anywhere → **Riptheca** → **Audio** → `mp3` or `opus`.

Riptheca gathers the artist's albums and singles and queues them for download.

## Where files are saved

By default, files go under `download_folder` (`~/Downloads`, typically `C:\Users\<user>\Downloads`):

```
<download_folder>/
  mp3/                          (if separate_formats=true)
    <Artist>/
      <Albums|Singles & EP>/
        <Year> - <Album>/
          01 - Track.mp3
          02 - Track.mp3
          cover.png
  <Playlist Name>/              (regular YouTube playlist)
    01 - Video.mp4
    02 - Video.mp4
```

YouTube Music releases are grouped by artist, release type, and year. Regular playlists get their own folder, standalone files land directly in `download_folder`, and each release gets one `cover.png`.

## Settings

Settings live in `config.cfg` next to `Riptheca.exe` as 31 `key=value` entries designed for manual editing. Saving rewrites the file, so generated headers stay and custom comments are removed. Stop Riptheca before editing, as several options only take effect on restart.

Booleans accept `true`/`false` (as well as `1`/`0`, `yes`/`no`, and `on`/`off`), and numbers can be decimals. Unknown keys are skipped with a warning in the log.

Keys below follow the order in the default `config.cfg`.

### Paths and layout

- **`download_folder`** — base folder for downloads (default `~/Downloads`). Set something like `D:\Music` to separate your library.
- **`separate_formats`** — sort files into `mp3/`, `opus/`, and `video/` folders (default `true`). Set to `false` to keep the artist layout without format folders.
- **`overwrite`** — behavior for existing files: `continue` resumes partial downloads (default), `overwrite` replaces them, and `no_overwrite` saves a new copy with `_1`, `_2`, and so on.

### Video

- **`video_remux`** — output container for videos: `mkv` (default), `mp4`, or `webm`.

### Names and metadata

- **`filenames_include_release_date`** — prefix video filenames with the release date (`2021.08.10 - Video.mkv`, default `false`; regular YouTube only). Comes handy for podcasts, streams, news and stuff.
- **`filenames_clean_music_titles`** — remove extras like `(Official Video)` or `[Remastered]` from YouTube Music video titles (default `true`).
- **`filenames_sanitize`** — normalize filenames by swapping `< > : / \ | ? *` for similar characters, tidying quotes and spaces, and capping length at 200 characters (default `true`). `false` only replaces forbidden characters with `_`.
- **`filenames_force_unicode`** — normalize filenames to a consistent Unicode form (default `true`).
- **`filenames_article_to_end`** — move a leading `The` to the end of the artist folder name (`The Sheepdogs` → `Sheepdogs, The`, default `false`). Existing folders on disk are not renamed.
- **`embed_metadata`** — write artist, album, year, and track numbers into audio files (default `true`).
- **`embed_featured_artists`** — keep only the primary artist in `ARTIST` (`false`, default) or include featured artists (`true`).
- **`embed_sort_tags`** — write sort tags (`TSOP`/`TSO2` for MP3, `ARTISTSORT`/`ALBUMARTISTSORT` for Opus) so players file `The Sheepdogs` under S without changing the visible artist name (default `false`).
- **`embed_thumbnail_mp3`** — embed cover art in MP3 files (default `true`); turning it off skips cover downloads.
- **`embed_thumbnail_opus`** — embed cover art in Opus files (default `false`, since some players might not work with such files).
- **`embed_chapters`** — include chapters in video files (default `true`).
- **`crop_thumbnail`** — crop covers to 1:1 (default `true`). This option comes in handy when you download audio files from YouTube Video pages, where thumbnails are in 16:9 ratio. YouTube Music links are always cropped.

### YouTube access

Helpful when YouTube asks you to sign in or prove you are not a bot:

- **`ytdlp_cookies_source`** — cookie source: `""` (default), `browser`, or `file`.
- **`ytdlp_cookies_browser`** — browser name to pull cookies from (`firefox`, `chrome`, `edge`, and so on; blank by default).
- **`ytdlp_cookies_file`** — path to `cookies.txt` when using `file`.
- **`youtube_client`** — default client profile for resolving links and falling back (`default`).
- **`youtube_audio_client`** — client profile for audio downloads (`default`; blank falls back to `youtube_client`).
- **`youtube_video_client`** — client profile for video downloads (`default`; blank falls back to `youtube_client`).
- **`max_downloads_per_hour`** — hourly download budget (default `1250`; `0` turns the budget off). Paces the queue so a long artist run does not trip YouTube's request-rate limit; each start counts, retries included.

### Speed and concurrency

- **`max_concurrent_downloads`** — global limit on simultaneous downloads (`1`–`16`, default `12`; adjustable live with `F4`/`F5`). Higher values can slow throughput, and `8`–`10` often helps with `403`/`429` responses.
- **`fragment_budget`** — shared connection budget across active video downloads (`3`–`48`, default `36`). Per-file fragments are derived from this budget and `max_fragments_per_file`.
- **`max_fragments_per_file`** — max parallel fragments per video (`1`–`16`, default `8`). Pushing past `16` risks rate limits.
- **`playlist_max_tracks`** — track cap for dynamic mixes (`list=RD...`, default `50`). Use `0` or a negative value for no cap; regular playlists and albums are unaffected.

Audio always downloads as a single stream to avoid extra rate-limit risk.

### Updates and components

- **`ytdlp_check_for_updates`** — check for `yt-dlp` updates at startup (default `true`).
- **`ytdlp_last_check`** — internal timestamp of the last update check.

### Logs and console

- **`extend_config`** — create and use `config_extended.cfg` for tuning options (default `false`).
- **`debug`** — write extra diagnostic logs (default `false`).

## Advanced settings (`config_extended.cfg`)

Less common tuning knobs (timeouts, pauses, retries, cache lifetimes) live in `config_extended.cfg`. Enable `extend_config=true` to generate it next to `config.cfg` (31 keys).

When `extend_config=false`, the file is ignored even if present, and startup notes that it was skipped. Disable the flag or delete the file to reset.

Keys below follow the generated `config_extended.cfg` order.

### Names and metadata

- **`cache_thumbnail`** — reuse cached covers instead of re-downloading them (default `true`).

### YouTube access

- **`geo_bypass`** — attempt to bypass regional blocks (default `true`).
- **`ytmusic_auth`** — `none` (default) or `file`. `browser` resets to `none` with a warning.
- **`ytmusic_auth_file`** — path to your auth file when `ytmusic_auth=file`.

### Speed and concurrency

- **`resolve_concurrency`** — parallel album lookups inside a catalog (`1`–`16`, default `4`).
- **`max_concurrent_resolves`** — parallel link or catalog resolutions (`1`–`8`, default `2`).
- **`group_window`** — releases processed together in one pass (`1`–`4`, default `2`).

### Pauses and retries

- **`download_stall_timeout`** — seconds of inactivity before a download is treated as stalled (default `120`; `0` disables it). Startup (60 s) and postprocessing (900 s) have separate timers.
- **`sleep_requests`** — delay between requests in seconds (default `0.5`).
- **`min_sleep_interval`** / **`max_sleep_interval`** — random delay range between downloads in seconds (defaults `1` and `5`; if the min exceeds the max, the min wins).
- **`album_sleep_interval`** — pause between albums in a catalog, in seconds (default `3`; negatives count as `0`).
- **`retry_403_attempts`** — extra retries after `403`, `429`, or timeout (`0`–`5`, default `1`).
- **`retry_403_sleep_seconds`** — wait time before a `403`/timeout retry (`0`–`60`, default `8.0`).
- **`retry_failed_pass`** — retry failed items at the end of a batch (default `true`).
- **`retry_failed_attempts`** — number of end-of-batch retry passes (`0`–`3`, default `0`; `0` when `retry_failed_pass=false`).
- **`extractor_retries`** — metadata extraction retries (default `2`).
- **`retry_sleep`** — delay between download retries in seconds (default `5`).
- **`resolve_timeout`** — timeout in seconds for resolving a link or catalog (default `120`, must be positive).

### Cache and catalog

- **`cache_ttl_minutes`** — in-memory cache lifetime in minutes (default `60`; `0` disables memory caching while keeping disk cache).
- **`cache_catalog_ttl_hours`** — disk catalog cache lifetime in hours (default `24`).
- **`cache_albums_ttl_days`** — disk album cache lifetime in days (default `7`).
- **`ytmusic_http_timeout`** — YouTube Music request timeout in seconds (default `10`).
- **`catalog_max_pages`** — maximum catalog pages to scan (default `20`).

### Updates and components

- **`update_interval_hours`** — hours between update checks (default `24`).
- **`download_retry_attempts`** — retries when fetching components (`1`–`5`, default `3`).
- **`download_retry_sleep_seconds`** — pause between component download retries (`0`–`60`, default `2.0`).
- **`component_checksum_timeout`** — timeout in seconds for verifying component checksums (`1`–`300`, default `30`).

### Logs and console

- **`console_quick_edit`** — allow mouse selection in the console window (default `false`, since accidental selection can pause downloads).
- **`clean_logs_on_start`** — clear active logs on startup while keeping rotated copies `*.1`–`*.3` (default `true`).

### Service state

- **`task_ttl_minutes`** — minutes to keep completed tasks in memory (default `60`; negatives count as `0`).

## Logs

Riptheca writes three log files next to `Riptheca.exe`:

- **`riptheca.log`** — full event log.
- **`riptheca_console.log`** — output shown in the app window.
- **`yt-dlp.log`** — detailed downloader log (the best place to check first for `403`/`429` issues).

With `clean_logs_on_start=true`, active logs reset on launch and rotate around 1 MB (`*.1`–`*.3`). Turn on `debug=true` when troubleshooting.

## Troubleshooting

Riptheca handles brief hiccups on its own: `403` errors, `429` responses, and timeouts get extra tries with a pause. When a batch finishes, it lists failures and asks `Retry N failed items? [Enter = Retry / Esc = Not now]` — pressing `Esc` keeps them in `retry_candidates.json` for later. On startup, it checks past failures first, then unfinished sessions (pressing `Esc` permanently removes the saved state). Permanent failures, like a broken stream that cannot be converted, go straight to the failure list. Delete `retry_candidates.json` to clear the retry queue.

| Symptom | What to try |
|---|---|
| Extension does nothing | Make sure Riptheca is running. `http://127.0.0.1:5000/test` should return `{"status":"ok"}`. |
| Won't open a second window | Expected: a second launch exits with code `0` and focuses the running window. |
| Stuck on "Preparing components…" | Check your connection, or install the tools manually (below). |
| `requires cookies` / `not a bot` | Set `ytdlp_cookies_source=browser` and `ytdlp_cookies_browser` to the browser where you're signed in. |
| Occasional `403` / `429` / timeout | Usually normal; if it keeps happening, add cookies or lower `max_concurrent_downloads`. |
| Widespread `403` on fragments | Step down `fragment_budget` (`36` → `24` → `12`), set `max_fragments_per_file` to `4`, then lower `max_concurrent_downloads` to `8`. |
| `429 Too Many Requests` | Increase pauses (`sleep_requests=1.5`, `album_sleep_interval=10`), drop concurrency to `6`, and wait 15–30 minutes. |
| `requested format is not available` / `Only images are available` | Try cookies, switch between `mp3` and `opus`, lower video quality, or test `youtube_client=android`. |
| `audio conversion failed` / "Conversion failed!" | Likely a bad source stream on YouTube; try another format, quality, or source. |
| `JS runtime failed` or empty formats | Confirm `node.exe` is in `bin/` and can reach `npm`/CDN. |
| Window looks frozen | You may have selected text in the console; keep `console_quick_edit=false`. |
| Downloads time out | Raise `download_stall_timeout` to `300` and lower `fragment_budget` and `max_concurrent_downloads`. |
| Still stuck | Set `debug=true`, reproduce the issue, and grab `yt-dlp.log` before the next launch clears it. |

## Manual component installation

If automatic downloads fail, drop these files into `bin/` next to `Riptheca.exe`:

- **yt-dlp.exe** — https://github.com/yt-dlp/yt-dlp/releases/latest
- **ffmpeg.exe** and **ffprobe.exe** — https://www.gyan.dev/ffmpeg/builds/ (`bin/` inside `ffmpeg-release-essentials.zip`)
- **node.exe** — https://nodejs.org/ (portable ZIP)

## Updating ytmusicapi

`ytmusicapi` is bundled in the app rather than downloaded with the binaries in `bin/` (`yt-dlp`, `ffmpeg`/`ffprobe`, `node`).

- **From source**: update the pin in `requirements.txt`, run `setup_venv.bat` (or `.venv\Scripts\python.exe -m pip install -U ytmusicapi`), and restart `main.py`.
- **EXE build**: `Riptheca.spec` packages `ytmusicapi` into `Riptheca.exe`, so update `requirements.txt`, run `setup_venv.bat`, and rebuild with `build_exe.bat` (or push a release tag).

**Compatibility note.** Riptheca calls ytmusicapi's private `_send_request` helper in `resolvers/ytmusic_client.py`, which minor updates can break. Always verify bumps with `pytest tests/resolvers/` and `pytest tests/`, which is why the version is pinned (`ytmusicapi==1.12.4`).

## Running from source

- `setup_venv.bat` — creates `.venv` if needed, upgrades `pip`, installs/updates dependencies from `requirements.txt`, and prints versions.
- `.venv\Scripts\python.exe main.py` — starts the app on `127.0.0.1:5000` (first run downloads helper binaries into `bin/`).
- `.venv\Scripts\python.exe -m pytest tests/ -q` — runs the test suite without network calls or real binaries.
- `build_exe.bat` — builds `dist\Riptheca.exe` via PyInstaller and `Riptheca.spec`.

## Disclaimer

- The code was written by an AI assistant.
- Product scope, interface layout, and design decisions were set and reviewed by a human.