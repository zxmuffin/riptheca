<!-- doc-class: living -->
# Riptheca

[![CI](https://github.com/zxmuffin/riptheca/actions/workflows/ci.yml/badge.svg?branch=master)](https://github.com/zxmuffin/riptheca/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/zxmuffin/riptheca?cacheSeconds=60)](https://github.com/zxmuffin/riptheca/releases/latest)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](https://github.com/zxmuffin/riptheca/blob/master/LICENSE)
![Windows 10/11](https://img.shields.io/badge/platform-Windows%2010%2F11-0078D4)
![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-3776AB)

Riptheca is a Windows app that saves video and audio from **YouTube** and **YouTube Music** straight from your browser. Right-click a link or a page, pick a quality or a format — Riptheca downloads it, files it into a tidy media library, and for music writes tags and covers. Everything happens on your computer: no account, no cloud, nothing sent anywhere.

![Riptheca window](screenshot.png)

## Highlights

- **One right-click.** Video, a single track, an album, a playlist or an artist's whole catalog — from the browser context menu.
- **A library, not a downloads folder.** Music is filed as `Artist / Albums / 2021 - Album / 01 - Track.mp3`, with one `cover.png` per release.
- **Music players understand the files.** Artist, album, year and track number tags, optional sort tags, embedded covers — mp3 and opus.
- **Parallel by default.** 12 downloads at once with a live progress panel and `F3` pause/resume.
- **Does not give up.** Transient YouTube errors are retried automatically; failed tracks are remembered and offered again on the next launch.
- **Private.** Local only, no sign-in needed, all work done on your machine.
- **One file.** A portable `Riptheca.exe`, no installer, settings stored next to it.

## Requirements

- **Windows 10 or 11.**
- **Firefox** — you start downloads through it.
- **Internet** — on the first launch the program downloads the required components itself.

A Chrome build of the extension is bundled, but it is not tested — use it at your own risk.

## First launch

1. Put the `Riptheca.exe` file in a convenient folder, for example `C:\Riptheca`.
2. Double-click it. On the first launch Riptheca offers to download the working components — confirm and wait. This happens once.
3. When `Components ready.` appears, the program accepts downloads: a log on top, a progress panel below with colored counters (`queued / active / finished / failed / total`).

Next to the program an `extensions/` folder (the browser extension) and a `config.cfg` file (settings) appear automatically.

**Upgrading from the previous name.** Replace the old exe with `Riptheca.exe` in the same folder: `config.cfg`, `bin/` and the downloaded library stay valid. Delete the old `extensions/` folder next to the exe and load the extension again from the new one — the add-on id is now `riptheca@local`. Do not keep the old exe in a second folder: the two builds do not see each other, and the second one cannot bind port 5000.

**Keys in the Riptheca window:**

- `F2` — open the download folder (`F2 Open Folder`).
- `F3` — pause and resume; the window title changes to `Riptheca - Paused`.
- `F4` / `F5` — decrease or increase simultaneous downloads.
- `F10` — safe quit: current downloads finish, unfinished ones are offered on the next launch. A second press exits immediately.
- `Ctrl+C` — immediate exit.

Only one copy can run at a time. A second launch exits silently with code `0` and brings the running window to the foreground.

## Install the browser extension

### Firefox

1. Open `about:debugging#/runtime/this-firefox`.
2. Click **Load Temporary Add-on…**.
3. Select `manifest.json` inside the `extensions/firefox/` folder next to `Riptheca.exe`.

The extension stays active until Firefox restarts. A permanent installation needs a signed extension, which is not included.

### Chrome (not tested)

Open `chrome://extensions`, enable **Developer mode**, click **Load unpacked** and select the `extensions/chrome/` folder.

## How to use

### Video

Right-click a video link or page → **Riptheca** → **Video** → pick a quality (from `BESTp` to `144p`). The file is saved in that resolution.

### Music: track, album, playlist

Right-click → **Riptheca** → **Audio** → `mp3` or `opus`.

- A single track link downloads one track.
- An album or playlist link downloads everything in it.

### An artist's whole catalog

1. Open the artist page on YouTube Music, for example `music.youtube.com/@artist`.
2. Right-click anywhere → **Riptheca** → **Audio** → `mp3` or `opus`.

Riptheca collects all albums and singles of the artist and queues them.

The extension works only while Riptheca is running. If the program is not running, nothing is downloaded.

## Where files are saved

The library root is the `download_folder` setting (default `~/Downloads`, i.e. `C:\Users\<user>\Downloads`):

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

YouTube Music releases are filed by artist, then release type and year. Regular playlists get a folder named after the playlist. Single files land in the `download_folder` root. The cover is saved once per release.

## Settings

Settings live in `config.cfg` next to `Riptheca.exe` as plain `key=value` lines — 30 keys meant for hand editing. The file is rewritten on save, so section headers are generated and your own comments are not kept. Edit it while Riptheca is stopped: some settings apply only after a restart.

Booleans accept `true`/`false` (also `1`/`0`, `yes`/`no`, `on`/`off`), numbers may be fractional. Unknown keys are ignored with a warning in the log.

The keys below are listed in the same order as in the default `config.cfg`.

### Paths and layout

- **`download_folder`** — library root, default `~/Downloads`. Use `D:\Music` to keep music on another drive.
- **`separate_formats`** — lay downloads out into `mp3/`, `opus/`, `video/` subfolders. Default `true`; `false` keeps the artist structure without the format folder.
- **`overwrite`** — what to do when a file exists: `continue` resumes from the break point (default), `overwrite` replaces it, `no_overwrite` keeps both and adds a `_1`, `_2` suffix.

### Video

- **`video_remux`** — container for video: `mkv` (default), `mp4`, `webm`.

### Names and metadata

- **`filenames_include_release_date`** — add the release date at the start of video file names (`2021.08.10 - Video.mkv`). Default `false`; regular YouTube only.
- **`filenames_clean_music_titles`** — strip service suffixes like `(Official Video)` or `[Remastered]` from track names (YouTube Music music videos). Default `true`.
- **`filenames_sanitize`** — full file-name cleanup: forbidden characters `< > : / \ | ? *` become visually similar ones, quotes and spaces are normalized, the name is trimmed to 200 characters. Default `true`; `false` only replaces forbidden characters with `_`.
- **`filenames_force_unicode`** — bring on-disk names to a single Unicode form. Default `true`.
- **`filenames_article_to_end`** — move a leading `The` to the end of the artist folder (`The Sheepdogs` → `Sheep, The`). Default `false`; only the artist folder changes, folders already on disk are not renamed.
- **`embed_metadata`** — write artist, album, year and track number into audio. Default `true`.
- **`embed_featured_artists`** — `false` (default) keeps the primary artist in the `ARTIST` tag; `true` writes every featured artist.
- **`embed_sort_tags`** — add sort tags so players list `The Sheepdogs` under S: `TSOP`/`TSO2` in mp3, `ARTISTSORT`/`ALBUMARTISTSORT` in opus. Default `false`; the visible artist tag does not change.
- **`embed_thumbnail_mp3`** — embed the cover into mp3. Default `true`; with `false` the cover is not downloaded at all.
- **`embed_thumbnail_opus`** — embed the cover into opus. Default `false`, because some players do not read opus covers.
- **`embed_chapters`** — embed chapters into video. Default `true`.
- **`crop_thumbnail`** — crop covers to a 1:1 square. Default `true`; albums, singles, EPs and `music.youtube.com` links are always cropped.

### YouTube access

Use these when YouTube asks to sign in (`requires cookies`, `not a bot`):

- **`ytdlp_cookies_source`** — `""` (default, no cookies), `browser` or `file`.
- **`ytdlp_cookies_browser`** — browser to take cookies from: `firefox`, `chrome`, `edge`… Default empty; with `browser` and no name cookies are not picked up.
- **`ytdlp_cookies_file`** — path to `cookies.txt` when the source is `file`. Default empty.
- **`youtube_client`** — client used for resolving links and as a fallback. Default `default`.
- **`youtube_audio_client`** — client for audio downloads. Default `default`; empty means `youtube_client`.
- **`youtube_video_client`** — client for video downloads. Default `default`; empty means `youtube_client`.

Do not set `web_embedded` (HLS only, fragments often answer `403`) or `visionos` (skipped when cookies are used); Riptheca warns about both when loading the config. If YouTube starts returning `403` or an empty format list, another set such as `android`, `ios` or `tv` can help — this is a workaround, not a fix.

### Speed and concurrency

- **`max_concurrent_downloads`** — files downloaded at once, one global limit for the whole app. Integer `1`–`16`, default `12`; change it live with `F4`/`F5`. Values above `12` gave fewer tracks per minute on tested machines; with `403`/`429` lower it to `8`–`10`.
- **`fragment_budget`** — total video connections, default `36` (`3`–`48`). Fragments per video are computed at start: `clamp(1, fragment_budget / active downloads, max_fragments_per_file)`.
- **`max_fragments_per_file`** — ceiling of fragments per video, default `8` (`1`–`16`). Above `16` requests concentrate on one video and rate limits become likely.
- **`playlist_max_tracks`** — cap for dynamic mixes (`list=RD...`), default `50`. `0` or a negative value removes the limit. Regular playlists and albums are not limited.

Audio is always downloaded as a single stream: fragmentation gives no speed gain on audio but raises the ban risk.

### Updates and components

- **`ytdlp_check_for_updates`** — check for yt-dlp updates at startup. Default `true`.
- **`ytdlp_last_check`** — service timestamp of the last check, filled automatically.

### Logs and console

- **`extend_config`** — enable `config_extended.cfg` with advanced settings. Default `false`.
- **`debug`** — verbose logging. Default `false`; enable only for diagnostics.

## Advanced settings (`config_extended.cfg`)

Everything that is rarely needed — pauses, retries, cache lifetimes, internal pool sizes — is not in `config.cfg`. Set `extend_config=true` and a `config_extended.cfg` with 31 keys appears next to it; `riptheca.log` confirms with `extended config: active, N overrides`.

With `extend_config=false` the file is not read even if it exists, and the startup panel shows `config_extended.cfg: found but extend_config=false; file ignored`. To reset, set `extend_config=false` or delete the file.

The keys below are listed in the same order as in the generated `config_extended.cfg`.

### Names and metadata

- **`cache_thumbnail`** — reuse already downloaded covers instead of fetching them again. Default `true`.

### YouTube access

- **`geo_bypass`** — try to bypass regional restrictions. Default `true`.
- **`ytmusic_auth`** — `none` (default, anonymous access) or `file` (saved auth file). `browser` is reset to `none` with a warning.
- **`ytmusic_auth_file`** — path to the auth file when `ytmusic_auth=file`. Default empty, which falls back to anonymous access.

### Speed and concurrency

- **`resolve_concurrency`** — albums of a catalog resolved in parallel. Default `4` (`1`–`16`).
- **`max_concurrent_resolves`** — links and catalogs resolved in parallel. Default `2` (`1`–`8`).
- **`group_window`** — releases downloaded in one pass. Default `2` (`1`–`4`).

### Pauses and retries

- **`download_stall_timeout`** — seconds without progress before the process is treated as hung. Default `120`; `0` disables the watchdog. Separate fixed windows apply to startup (60 s until the first line) and postprocessing (900 s); there is no limit for the whole download.
- **`sleep_requests`** — pause between requests, seconds. Default `0.5`.
- **`min_sleep_interval`** / **`max_sleep_interval`** — range of a random pause between downloads, seconds. Defaults `1` and `5`; if the minimum exceeds the maximum, the minimum is used.
- **`album_sleep_interval`** — pause between albums of an artist catalog, seconds. Default `3`; negative values count as `0`.
- **`retry_403_attempts`** — retries of a track after `403` or a timeout. Default `2` (`0`–`5`).
- **`retry_403_sleep_seconds`** — pause before such a retry, seconds. Default `8.0` (`0`–`60`).
- **`retry_failed_pass`** — retry failed tracks at the end of a batch. Default `true`.
- **`retry_failed_attempts`** — how many such passes. Default `1` (`0`–`3`); always `0` when `retry_failed_pass=false`.
- **`extractor_retries`** — retries of information extraction. Default `5`.
- **`retry_sleep`** — pause between download retries, seconds. Default `5`.
- **`resolve_timeout`** — timeout for resolving a link or catalog, seconds. Default `120`; must be positive.

### Cache and catalog

- **`cache_ttl_minutes`** — in-memory cache lifetime, minutes. Default `60`; `0` disables the in-memory cache (the disk cache remains).
- **`cache_catalog_ttl_hours`** — disk catalog cache lifetime, hours. Default `24`.
- **`cache_albums_ttl_days`** — disk album cache lifetime, days. Default `7`.
- **`ytmusic_http_timeout`** — timeout of network requests to YouTube Music, seconds. Default `10`; non-positive values fall back to `10`.
- **`catalog_max_pages`** — page limit of an artist catalog. Default `20`; non-positive values fall back to `20`.

### Updates and components

- **`update_interval_hours`** — interval between update checks, hours. Default `24`.
- **`download_retry_attempts`** — retries when downloading components. Default `3` (`1`–`5`).
- **`download_retry_sleep_seconds`** — pause between such retries, seconds. Default `2.0` (`0`–`60`).
- **`component_checksum_timeout`** — integrity check timeout for downloaded components, seconds. Default `30` (`1`–`300`).

### Logs and console

- **`console_quick_edit`** — mouse text selection in the console window. Default `false`: accidental selection would otherwise "freeze" the download.
- **`clean_logs_on_start`** — truncate logs on every start. Default `true`; rotated copies `*.1`…`*.3` are kept.

### Service state

- **`task_ttl_minutes`** — how long finished tasks stay in memory, minutes. Default `60`; negative values count as `0`.

## Logs

Three log files are created next to `Riptheca.exe`:

- **`riptheca.log`** — all events.
- **`riptheca_console.log`** — what is shown in the Riptheca window.
- **`yt-dlp.log`** — detailed downloader output, the first file to open for `403`/`429` problems.

With `clean_logs_on_start=true` current logs are truncated on every start; at about 1 MB rotation keeps `*.1`…`*.3`. For more detail enable `debug=true`.

## If something goes wrong

Riptheca retries transient errors by itself: `403`, `429` and timeouts are attempted 2 more times with an 8-second pause. At the end of a batch it lists failed tracks and asks `Retry N failed items? [Enter = Retry / Esc = Not now]` — `Esc` keeps them in `retry_candidates.json` for the next launch. On startup it first offers to retry the previous failures, then to resume an unfinished session; `Esc` deletes the corresponding file irrevocably. Deterministic errors, such as a corrupted source that cannot be converted, are not retried automatically and go straight into the failure queue. Delete `retry_candidates.json` to reset the queue completely.

| Symptom | What to do |
|---|---|
| The extension does nothing | Riptheca may not be running. Open `http://127.0.0.1:5000/test` — it should return `{"status":"ok"}`. |
| The program "does not start a second time" | One copy is already running: the second launch exits with code `0` and raises the existing window. |
| Stuck on "Preparing components…" | Components could not be downloaded. Check the internet, then install them manually (see below). |
| `requires cookies` / `not a bot` | Set `ytdlp_cookies_source=browser` and `ytdlp_cookies_browser` to the browser where you are signed in. |
| Occasional `403` / `429` / timeout | Normal; Riptheca retries. If it repeats, configure cookies or lower `max_concurrent_downloads`. |
| Mass `403` on fragments | Lower `fragment_budget` step by step (`36` → `24` → `12`), `max_fragments_per_file` to `4`, then `max_concurrent_downloads` to `8`. |
| `429 Too Many Requests` | Raise pauses: `sleep_requests=1.5`, `album_sleep_interval=10`; lower slots to `6`; wait 15–30 minutes — the limit is per account/IP. |
| `requested format is not available` / `Only images are available` | Try cookies, the other audio format (`mp3` ↔ `opus`), lower video quality, or `youtube_client=android`. Not retried automatically. |
| `audio conversion failed` / "Conversion failed!" | The track is corrupted on the YouTube side. Take another format, quality or source. |
| `JS runtime failed` or an empty format list | `node.exe` must be present in `bin/`; the network must reach `npm`/CDN. |
| The window seems frozen | You probably selected text with the mouse. Keep `console_quick_edit=false`. |
| Downloads abort by timeout | Raise `download_stall_timeout` to `300`, lower `fragment_budget` and `max_concurrent_downloads`. |
| Nothing helps | Enable `debug=true`, repeat the problematic track, open `yt-dlp.log` before the next launch truncates it. |

## Manual component installation

If the automatic download fails, place the components yourself in the `bin/` folder next to `Riptheca.exe`:

- **yt-dlp.exe** — https://github.com/yt-dlp/yt-dlp/releases/latest
- **ffmpeg.exe** and **ffprobe.exe** — https://www.gyan.dev/ffmpeg/builds/ (the `bin` folder of `ffmpeg-release-essentials.zip`)
- **node.exe** — https://nodejs.org/ (portable ZIP)

## Updating ytmusicapi

`ytmusicapi` is the one Python dependency that tracks YouTube Music's internal format. It is
bundled with the code, not downloaded at runtime: `infra/updater.py` refreshes only the binaries
in `bin/` (`yt-dlp`, `ffmpeg`/`ffprobe`, `node`).

- **Run from source**: change the pin in `requirements.txt` and run `setup_venv.bat` (or
  `.venv\Scripts\python.exe -m pip install -U ytmusicapi`), then restart `main.py`.
- **Built exe**: the package is compiled into `Riptheca.exe` by `Riptheca.spec`
  (`collect_data_files` + `collect_submodules`), so an update needs a full rebuild: change the
  pin, run `setup_venv.bat`, then `build_exe.bat` — or push a new tag and let the release
  workflow build it.

**Risk zone.** The code calls ytmusicapi's private `_send_request` helper (see
`resolvers/ytmusic_client.py`). A minor upstream release can change that private API without
notice, so every bump must be checked with `pytest tests/resolvers/` and the full `pytest tests/`.
That is why the version is pinned (`ytmusicapi==1.12.4`) instead of left as a range.

## Run from source

- `setup_venv.bat` — creates `.venv` if missing, upgrades pip, installs or updates everything from
  `requirements.txt`, and prints the installed versions.
- `.venv\Scripts\python.exe main.py` — starts Riptheca on `127.0.0.1:5000`; the first run downloads
  `yt-dlp`, `ffmpeg`/`ffprobe` and `node` into `bin/`.
- `.venv\Scripts\python.exe -m pytest tests/ -q` — the full suite (unit + integration, no network,
  no real binaries).
- `build_exe.bat` — builds `dist\Riptheca.exe` with PyInstaller from `Riptheca.spec`.
