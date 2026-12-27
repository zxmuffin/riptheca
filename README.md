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
            <Artist>/<Year> - <Album>/01 - Track.mp3
            (EPs/Singles under <Artist>/EPs|Singles/; subfolder_albums=true adds <Artist>/Albums/)
```

![Riptheca window](screenshot.png)

## Highlights

- **One right-click.** A video, a single track, an album, a playlist or a whole artist catalog — straight from the browser context menu.
- **Whole catalogs.** On a YouTube Music artist page Riptheca resolves every album and single and queues them all in one go — not just the link you right-clicked.
- **A real library.** Music is filed as `Artist / 2021 - Album / 01 - Track.mp3`, with `EPs/` and `Singles/` folders for those release types and one `cover.png` per release.
- **Quality, your way.** Pick a ceiling (`BESTp`…`144p`) and rank formats by compression, bitrate or FPS; video is remuxed to `mkv`, `mp4` or `webm`.
- **Player-friendly files.** ID3/Opus tags, artist sort tags, embedded covers (mp3/opus), 1:1 cover crop, embedded video chapters.
- **37 settings in a text file.** `config.cfg` next to the exe is plain `key=value` you edit by hand; `extend_config=true` unlocks 36 more (timeouts, caches, pools, pauses, pacing).
- **Built for real YouTube.** Starts on the conservative `low` pacing profile, switchable on the fly with `F4`/`F5` (`low` → `medium` → `high` → your own config values), adaptive fragment budget, automatic retries on `403`/`429`/timeouts, cookies from your browser or a `cookies.txt`, and a queue that survives restarts and offers resume.
- **Private & portable.** Runs locally, no account, no cloud, no telemetry: a single `Riptheca.exe` with settings, logs and cache files kept right next to it.

## Requirements

- **Windows 10 or 11.**
- **Firefox** (recommended) for starting downloads from the browser.
- **Internet access** on first launch so Riptheca can download its helper tools.

A Chrome version of the extension is included, but it is untested and best treated as experimental.

## First launch

1. Put `Riptheca.exe` in a dedicated folder, such as `C:\Riptheca`.
2. Double-click it. On first launch, Riptheca asks to download its required components; confirm and wait a moment.

On first run, Riptheca also creates an `extensions/` folder for the browser add-on and a `config.cfg` file for settings.

**Keyboard shortcuts in the Riptheca window:**

- `F2` — open the download folder.
- `F3` — pause or resume.
- `F4` / `F5` — switch the pacing profile. The app starts on `low` and the ring goes `config` → `low` → `medium` → `high` (`F4` steps back, `F5` forward); `config` means the values from your own config files. The choice is never written to them, so a restart returns to `low`.
- `F6` / `F7` — scan the download folder for broken audio (`F6`) or video (`F7`) files; available only when nothing is downloading. Press either key again to stop a running scan.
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

Right-click a video link or page → **Riptheca** → pick **Video (Compression)**, **Video (Bitrate)** or **Video (FPS)** → choose a quality ceiling (`BESTp` for the best available, down to `144p`). The three Video entries set how yt-dlp ranks formats inside that ceiling: Compression keeps its default ranking, Bitrate prefers the highest bitrate (might increase the file size and doesn't always provide a better visual experience, but sometimes the difference is night and day), FPS prefers the highest frame rate for a given resolution (when one exists). The quality is a ceiling, not an exact height — if the chosen one is not available, yt-dlp takes the next best below it.

### Music: track, album, playlist

**!!! IMPORTANT NOTE !!!**
YouTube Music web-interface replaces the context menu in the browser.
In this scenario you need to use SHIFT + Right-click combination in order to access the standard browser context menu.

SHIFT + Right-click → **Riptheca** → **Audio** → `mp3` or `opus`.

- A track link queues that single song.
- An album or playlist link queues every item in it.

### Full artist catalog

1. Open the artist page on YouTube Music (for example, `music.youtube.com/@artist`).
2. SHIFT + Right-click on an empty spot of the page → **Riptheca** → **Audio of choice** → `mp3` or `opus` → **Albums only**, **EPs only** or **Singles only**.

`Audio of choice` appears on YouTube Music artist pages only and only on the page background — a right-click on a link or a cover gives the ordinary **Audio** entry. It queues just the chosen release type; the ordinary **Audio** entry on the artist page queues every release type. The choice is made per click and is not stored in the config.

## Where files are saved

By default, files go under `download_folder` (`~/Downloads`, typically `C:\Users\<user>\Downloads`):

```
<download_folder>/
  mp3/                          (if subfolder_formats=true)
    <Artist>/
      <Year> - <Album>/           (albums: subfolder_albums=false by default)
        01 - Track.mp3
        02 - Track.mp3
        cover.png
      EPs/                        (if subfolder_eps=true)
        2019 - Short/
      Singles/                    (if subfolder_singles=true)
        2020 - Hit/
  <Playlist Name>/              (regular YouTube playlist)
    2021.08.10 - Video.mp4
    2021.09.12 - Video.mp4
```

YouTube Music releases are grouped by artist and year; EPs and singles get their own `EPs/` / `Singles/` folder inside the artist folder (`subfolder_eps`, `subfolder_singles`), while albums sit directly in it (`subfolder_albums=false` by default — set it to `true` for an `Albums/` level). Regular playlists get their own folder, standalone files land directly in `download_folder`, and each release gets one `cover.png`. Video channel uploads and standalone videos carry no number in the name — YouTube playlists use the publication date instead, and only YouTube Music playlists keep `01 - `, `02 - ` numbering.

If a file is already in the folder, Riptheca does not download it again: a file whose name matches the new name without its number or date prefix is renamed to the current name, and the panel reports `N already on disk, M new`.

## Integrity check

Riptheca watches what it downloads and can also check the library on disk:

- **During downloads.** Once a file is saved, Riptheca verifies it with `ffprobe` and compares its length with the duration from the download itself. A broken file is re-downloaded once with overwrite; if it still fails, the track is listed as `broken file` instead of `unknown`.
- **Manual scan.** `F6` checks audio files (`mp3`, `opus`), `F7` checks video files (`mkv`, `mp4`, `webm`). Both decode the whole file and compare durations with the values recorded at download time, so they are thorough but slow. The scan runs only when nothing is downloading — otherwise the hint is dimmed. Press `F6` or `F7` again to abort it; downloads you queue meanwhile start right after the scan finishes.

## Settings

Settings live in `config.cfg` next to `Riptheca.exe` as 36 `key=value` entries designed for manual editing. Saving rewrites the file, so generated headers stay and custom comments are removed. Stop Riptheca before editing, as several options only take effect on restart.

Booleans accept `true`/`false` (as well as `1`/`0`, `yes`/`no`, and `on`/`off`), and numbers can be decimals. Unknown keys are skipped with a warning in the log.

Keys below follow the order in the default `config.cfg`.

### Paths and layout

- **`download_folder`** — base folder for downloads (default `~/Downloads`). Set something like `D:\Music` to separate your library.
- **`overwrite`** — behavior for existing files: `continue` resumes partial downloads (default), `overwrite` replaces them, and `no_overwrite` saves a new copy with a suffix `_1`, `_2`, and so on.
- **`overwrite_broken`** — when a downloaded file fails the integrity check, re-download it once with overwrite (default `true`). Set to `false` to keep the file as is and only report the failure.
- **`subfolder_formats`** — sort files into `mp3/`, `opus/`, and `video/` folders (default `true`). Set to `false` to keep the artist layout without format folders.
- **`subfolder_albums`** — put albums into an `Albums/` subfolder inside the artist folder (default `false`: albums sit directly in the artist folder). The `<Year> - <Album>` folder exists either way.
- **`subfolder_eps`** — put EPs into an `EPs/` subfolder inside the artist folder (default `true`). Set to `false` to keep them directly in the artist folder.
- **`subfolder_singles`** — put singles into a `Singles/` subfolder inside the artist folder (default `true`). Set to `false` to keep them directly in the artist folder.

### Video

- **`video_remux`** — output container for videos: `mkv` (default), `mp4`, or `webm`.

### Names and metadata

- **`folder_article_to_end`** — move a leading `The` to the end of the artist folder name (`The Sheepdogs` → `Sheepdogs, The`, default `false`). Existing folders on disk are not renamed.
- **`general_embed_metadata`** — write artist, album, year, and track numbers into audio files and embed metadata into video files (default `true`).
- **`general_force_unicode`** — normalize filenames to a consistent Unicode form (default `true`).
- **`general_sanitize_names`** — normalize filenames by swapping `< > : / \ | ? *` for similar characters, tidying quotes and spaces, and capping length at 200 characters (default `true`). `false` only replaces forbidden characters with `_`.
- **`music_clean_titles`** — remove extras like `(Official Video)` or `[Remastered]` from YouTube Music video titles (default `true`).
- **`music_embed_featured_artists`** — keep only the primary artist in `ARTIST` (`false`, default) or include featured artists (`true`).
- **`music_embed_sort_tags`** — write sort tags (`TSOP`/`TSO2` for MP3, `ARTISTSORT`/`ALBUMARTISTSORT` for Opus) so players file `The Sheepdogs` under S without changing the visible artist name (default `false`).
- **`music_embed_thumbnail_mp3`** — embed cover art in MP3 files (default `true`); turning it off skips cover downloads.
- **`music_embed_thumbnail_opus`** — embed cover art in Opus files (default `false`, since some players might not work with such files).
- **`video_date_prefix_playlist`** — prefix YouTube playlist items with the publication date (`2021.08.10 - Video.mkv`, default `true`) so playlist order survives without numbering; `false` saves plain names.
- **`video_date_prefix_standalone`** — prefix single videos and channel uploads with the publication date (`2021.08.10 - Video.mkv`, default `false`). Channel uploads and single videos carry no number in the name either way.
- **`video_embed_chapters`** — include chapters in video files (default `true`).
- **`video_to_audio_crop_thumbnail`** — crop covers to 1:1 for audio downloaded from YouTube video pages (default `true`), where thumbnails are 16:9. YouTube Music covers are always cropped.

### YouTube access

Helpful when YouTube asks you to sign in or prove you are not a bot:

- **`ytdlp_cookies_source`** — cookie source: `""` (default), `browser`, or `file`.
- **`ytdlp_cookies_browser`** — browser name to pull cookies from (`firefox`, `chrome`, `edge`, and so on; blank by default).
- **`ytdlp_cookies_file`** — path to `cookies.txt` when using `file`.
- **`youtube_client`** — default client profile for resolving links and falling back (`default`).
- **`youtube_video_client`** — client profile for video downloads (`default`; blank falls back to `youtube_client`).
- **`youtube_audio_client`** — client profile for audio downloads (`default`; blank falls back to `youtube_client`).
- **`max_downloads_per_hour`** — hourly download budget (default `1250`; `0` turns the budget off). Paces the queue so a long artist run does not trip YouTube's request-rate limit; each start counts, retries included.

### Speed and concurrency

- **`fragment_budget`** — shared connection budget across active video downloads (`3`–`48`, default `36`). Per-file fragments are derived from this budget and `max_fragments_per_file`.
- **`max_concurrent_downloads`** — global limit on simultaneous downloads (`1`–`16`, default `12`). An active pacing profile overrides it (`low` 2, `medium` 6, `high` 12); the value here applies in the `config` profile. Higher values can slow throughput, and `8`–`10` often helps with `403`/`429` responses.
- **`max_fragments_per_file`** — max parallel fragments per video (`1`–`16`, default `8`). Pushing past `12` risks rate limits.
- **`playlist_max_tracks`** — track cap for dynamic mixes (`list=RD...`, default `50`). Use `0` or a negative value for no cap; regular playlists and albums are unaffected.

Audio always downloads as a single stream to avoid extra rate-limit risk.

### Updates and components

- **`ytdlp_check_for_updates`** — check for `yt-dlp` updates at startup (default `true`).
- **`ytdlp_last_check`** — internal timestamp of the last update check.

### Logs and console

- **`extend_config`** — create and use `config_extended.cfg` for tuning options (default `false`).
- **`debug`** — write extra diagnostic logs (default `false`).

## Advanced settings (`config_extended.cfg`)

Less common tuning knobs (timeouts, pauses, retries, cache lifetimes) live in `config_extended.cfg`. Enable `extend_config=true` to generate it next to `config.cfg` (36 keys).

When `extend_config=false`, the file is ignored even if present, and startup notes that it was skipped.

### YouTube access

- **`geo_bypass`** — attempt to bypass regional blocks (default `true`).
- **`download_burst_minutes`** — how many minutes of the hourly budget may start at once (`1`–`60`, default `10`; at `1250`/h that is a burst of ≈208 starts). Lower it to smooth a large queue instead of firing it in one wave.
- **`ytmusic_auth`** — `none` (default) or `file`. `browser` resets to `none` with a warning.
- **`ytmusic_auth_file`** — path to your auth file when `ytmusic_auth=file`.

### Speed and concurrency

- **`release_group_window`** — releases submitted in one gate pass (`1`–`8`, default `2`; `1` restores the per-release barrier). A bigger window fills idle slots across a short album but aborts more tracks at once on a bot wall.

### Pauses and retries

- **`resolve_timeout`** — timeout in seconds for resolving a link or catalog (default `120`, must be positive).
- **`ytmusic_http_timeout`** — YouTube Music request timeout in seconds (default `10`).
- **`download_stall_timeout`** — seconds of inactivity before a download is treated as stalled (default `120`; `0` disables it). Startup (60 s) and postprocessing (900 s) have separate timers.
- **`job_retries`** — extra retries of a failed job inside the download itself (`0`–`5`, default `1`; covers `403`, `429`, timeout and a stall).
- **`job_retry_sleep_seconds`** — wait before a job retry, in seconds (`0`–`60`, default `8`).
- **`ytdlp_retry_sleep_seconds`** — delay between yt-dlp's own retries, in seconds (`0`–`60`, default `5`).
- **`batch_retry_passes`** — number of end-of-batch retry passes over the failed items (`0`–`3`, default `0`; `0` disables the pass).
- **`min_sleep_interval`** — lower bound of the random delay between downloads in seconds (default `1`).
- **`max_sleep_interval`** — upper bound of the random delay between downloads in seconds (default `5`; if the min exceeds the max, the min wins).
- **`sleep_requests`** — delay between requests in seconds (default `0.5`).
- **`album_sleep_interval`** — pause between albums in a catalog, in seconds (default `3`; negatives count as `0`).
- **`audio_sleep_requests`** — delay between requests in seconds while audio is on its initial profile (default `0.5`; `0`–`10`).
- **`audio_min_sleep_interval`** — lower bound of the random delay between audio downloads on that profile (`0`–`60`, default `1`).
- **`audio_max_sleep_interval`** — upper bound of that delay (`0`–`60`, default `2`; raised to the min when set lower).
- **`rate_limit_cooldown_minutes`** — comma-separated cooldown ladder for a YouTube rate limit, in minutes (default `20,40,60`; 1–4 positive rungs, the last one repeats).
- **`bot_cooldown_minutes`** — comma-separated pause ladder after bot detection, in minutes (default `1,5,15`; one rung per wave).
- **`ytdlp_retries`** — yt-dlp `--retries` per file (`0`–`10`, default `3`; `0` disables file retries).
- **`ytdlp_fragment_retries`** — yt-dlp `--fragment-retries` per fragment (`0`–`10`, default `3`).
- **`ytdlp_extractor_retries`** — yt-dlp `--extractor-retries` for one extraction chain (`0`–`10`, default `2`).

### Cache and catalog

- **`cache_memory_ttl_minutes`** — in-memory (L1) cache lifetime in minutes (default `60`; `0` disables memory caching while keeping the disk cache). The effective L1 TTL of a namespace is clamped to that namespace's disk TTL.
- **`cache_resolve_ttl_minutes`** — resolved-plan cache lifetime in minutes (default `10`; `0` disables the `Router` resolve cache).
- **`cache_catalog_ttl_hours`** — disk artist-catalog cache lifetime in hours (default `24`; `0` disables).
- **`cache_album_metadata_ttl_days`** — disk album and album-id cache lifetime in days (default `30`; `0` disables).
- **`cache_playlists_ttl_days`** — disk playlist cache lifetime in days (default `1`; `0` disables).
- **`cache_songs_ttl_days`** — disk `get_song` enrichment cache lifetime in days (default `30`; `0` disables).
- **`catalog_max_pages`** — maximum catalog pages to scan (default `20`).
- **`cache_thumbnail`** — reuse cached covers instead of re-downloading them (default `true`).
- **`cache_thumbnail_max_mb`** — thumbnail cache size cap in MB (default `200`; `0` disables size eviction).

### Updates and components

- **`update_interval_hours`** — hours between update checks (default `24`).

### Logs and console

- **`clean_logs_on_start`** — clear active logs on startup while keeping rotated copies `*.1`–`*.3` (default `true`).
- **`console_quick_edit`** — allow mouse selection in the console window (default `false`, since accidental selection can pause downloads).

## Logs

Riptheca writes its logs into the `logs/` folder next to `Riptheca.exe`:

- **`logs/riptheca.log`** — full event log.
- **`logs/riptheca_console.log`** — output shown in the app window.
- **`logs/yt-dlp.log`** — detailed downloader log (the best place to check first for `403`/`429` issues).
- **`logs/integrity_scan.log`** — report of the last manual `F6`/`F7` integrity scan.

With `clean_logs_on_start=true`, the three active logs reset on launch and rotate around 1 MB (`*.1`–`*.3`); `integrity_scan.log` is only overwritten by the next manual scan. Turn on `debug=true` when troubleshooting.

## Troubleshooting

Riptheca handles brief hiccups on its own: `403` errors, `429` responses, and timeouts get extra tries with a pause. When a batch finishes, it lists failures and asks `Retry N failed items? [Enter = Retry / Esc = Not now]` — pressing `Esc` keeps them in `retry_candidates.json` for later. On startup, it checks past failures first, then unfinished sessions (pressing `Esc` permanently removes the saved state). Permanent failures, like a broken stream that cannot be converted, go straight to the failure list. Delete `retry_candidates.json` to clear the retry queue.

Before editing any setting by hand, use the pacing profile: press `F4`/`F5` until the hint in the window reads `Pacing [low]`. One keystroke retunes concurrency, the fragment budget, all pauses, the retry counts and both cooldown ladders at once, and it is never written to your config files — `low` is also the state a restart returns to. If `low` is not enough, move to the `config` position in the same ring (`F4` from `low`) and edit your own values, which is when the settings below apply.

| Symptom | What to try |
|---|---|
| Extension does nothing | Make sure Riptheca is running. `http://127.0.0.1:5000/test` should return `{"status":"ok"}`. |
| Won't open a second window | Expected: a second launch exits with code `0` and focuses the running window. |
| Stuck on "Preparing components…" | Check your connection, or install the tools manually (below). |
| `cookies required` / `not a bot` | Set `ytdlp_cookies_source=browser` and `ytdlp_cookies_browser` to the browser where you're signed in. |
| Occasional `403` / `429` / timeout | Usually normal; if it keeps happening, step the pacing down to `low` (`F4`), and add cookies for the next attempt. |
| Widespread `403` on fragments | Step the pacing down to `low` (`F4`): it drops `fragment_budget` to `18` and `max_concurrent_downloads` to `2`. If `403` still spreads on `low`, switch to the `config` ring position and lower `max_fragments_per_file` (`8` → `4`), then `fragment_budget` (`18` → `12`). |
| `429 Too Many Requests` | Step the pacing down to `low` (`F4`): pauses become `2` s between requests and `10` s between albums, concurrency `2`, budget `300` per hour, and the cooldown ladder `60,120,240` minutes. Then wait 15–30 minutes — the badge slot counts the cooldown down. Only if `429` persists on `low`, switch to `config` and raise `sleep_requests` / `album_sleep_interval` yourself. |
| `Sign in to confirm you're not a bot` | The batch stops at the first hit and new downloads pause for 1, 5, then 15 minutes (`low` widens the ladder to 5, 15, 60 and lowers the budget to `300` per hour). Sign in to youtube.com in the browser again (or refresh `cookies.txt`): the flag lives in the session cookies, so switching VPN does not help. |
| `requested format is not available` / `Only images are available` | Try cookies, switch between `mp3` and `opus`, lower video quality, or test `youtube_client=android`. |
| `audio conversion failed` / "Conversion failed!" | Likely a bad source stream on YouTube; try another format, quality, or source. |
| `JS challenge failed` or empty formats | Confirm `node.exe` is in `bin/` and can reach `npm`/CDN. |
| Window looks frozen | You may have selected text in the console; keep `console_quick_edit=false`. |
| Downloads time out | Step the pacing down to `low` (`F4`) first — it lowers `fragment_budget` and `max_concurrent_downloads` together. If timeouts continue on `low`, raise `download_stall_timeout` to `300`; that key is not part of any pacing profile, so it is edited by hand. |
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