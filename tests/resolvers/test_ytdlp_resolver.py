"""Tests for resolvers.ytdlp_resolver."""

from __future__ import annotations

import json
import logging
import os
import subprocess

import pytest

from core.interfaces import IConfig
from core.models import DownloadMode, ReleaseType
from resolvers.ytdlp_resolver import YTDLPResolver


def make_config(mocker, **values):
    config = mocker.Mock(spec=IConfig)
    config.get.side_effect = (
        lambda key, default=None: values.get(key, default)
    )
    return config


def make_resolver(
    mocker, *, config=None, stdout=None, side_effect=None
):
    run = mocker.patch("resolvers.ytdlp_resolver.subprocess.run")
    if side_effect is not None:
        run.side_effect = side_effect
    else:
        run.return_value.stdout = (
            stdout
            if stdout is not None
            else json.dumps({"title": "T"})
        )
    resolver = YTDLPResolver(config=config)
    return resolver, run


def args_of(run):
    return run.call_args.args[0]


def playlist_payload(entries, **extra):
    payload = {"_type": "playlist", "title": "Mix"}
    payload["entries"] = entries
    payload.update(extra)
    return json.dumps(payload)


def test_resolver_passes_shared_retry_trio(mocker):
    resolver, run = make_resolver(mocker)
    resolver.resolve(
        "https://www.youtube.com/watch?v=abc",
        DownloadMode.AUDIO,
        "mp3",
    )
    args = args_of(run)
    assert args[args.index("--retries") + 1] == "3"
    assert args[args.index("--fragment-retries") + 1] == "3"
    assert args[args.index("--extractor-retries") + 1] == "2"


# --- command flags -------------------------------------------------

def test_watch_url_uses_no_playlist(mocker):
    resolver, run = make_resolver(mocker)
    resolver.resolve(
        "https://www.youtube.com/watch?v=abc",
        DownloadMode.AUDIO,
        "mp3",
    )
    args = args_of(run)
    assert "--no-playlist" in args
    assert "--flat-playlist" not in args
    assert "--playlist-end" not in args


def test_plain_playlist_uses_flat(mocker):
    resolver, run = make_resolver(mocker)
    resolver.resolve(
        "https://www.youtube.com/playlist?list=PLxyz",
        DownloadMode.AUDIO,
        "mp3",
    )
    args = args_of(run)
    assert "--flat-playlist" in args
    assert "--ignore-errors" in args
    assert "--no-playlist" not in args
    assert "--playlist-end" not in args


def test_watch_with_rd_list_no_playlist(mocker):
    resolver, run = make_resolver(
        mocker, config=make_config(mocker)
    )
    resolver.resolve(
        "https://www.youtube.com/watch?v=abc&list=RDxyz",
        DownloadMode.AUDIO,
        "mp3",
    )
    args = args_of(run)
    assert "--no-playlist" in args
    assert "--playlist-end" not in args


def test_rd_playlist_limited_and_logged(mocker, caplog):
    caplog.set_level(logging.DEBUG)
    resolver, run = make_resolver(
        mocker, config=make_config(mocker)
    )
    with caplog.at_level(logging.DEBUG):
        resolver.resolve(
            "https://www.youtube.com/playlist?list=RDxyz",
            DownloadMode.AUDIO,
            "mp3",
        )
    args = args_of(run)
    idx = args.index("--playlist-end")
    assert args[idx + 1] == "50"
    assert "Limiting dynamic playlist" in caplog.text


def test_rdtmak_playlist_limited(mocker):
    resolver, run = make_resolver(
        mocker, config=make_config(mocker)
    )
    resolver.resolve(
        "https://www.youtube.com/playlist?list=RDTMAK5uy_xyz",
        DownloadMode.AUDIO,
        "mp3",
    )
    assert "--playlist-end" in args_of(run)


def test_olak_playlist_not_limited(mocker):
    resolver, run = make_resolver(
        mocker, config=make_config(mocker)
    )
    resolver.resolve(
        "https://www.youtube.com/playlist?list=OLAK5uy_xyz",
        DownloadMode.AUDIO,
        "mp3",
    )
    assert "--playlist-end" not in args_of(run)


def test_uploader_playlist_not_limited(mocker):
    resolver, run = make_resolver(
        mocker, config=make_config(mocker)
    )
    resolver.resolve(
        "https://www.youtube.com/playlist?list=UUxyz",
        DownloadMode.AUDIO,
        "mp3",
    )
    assert "--playlist-end" not in args_of(run)


def test_zero_limit_disables(mocker):
    resolver, run = make_resolver(
        mocker, config=make_config(mocker, playlist_max_tracks=0)
    )
    resolver.resolve(
        "https://www.youtube.com/playlist?list=RDxyz",
        DownloadMode.AUDIO,
        "mp3",
    )
    assert "--playlist-end" not in args_of(run)


def test_invalid_limit_raises(mocker):
    resolver, run = make_resolver(
        mocker,
        config=make_config(
            mocker, playlist_max_tracks="garbage"
        ),
    )
    with pytest.raises(ValueError):
        resolver.resolve(
            "https://www.youtube.com/playlist?list=RDxyz",
            DownloadMode.AUDIO,
            "mp3",
        )


def test_remote_components_always(mocker):
    resolver, run = make_resolver(mocker)
    resolver.resolve(
        "https://www.youtube.com/watch?v=abc",
        DownloadMode.AUDIO,
        "mp3",
    )
    args = args_of(run)
    idx = args.index("--remote-components")
    assert args[idx + 1] == "ejs:npm"


def test_js_runtime_when_node_present(mocker):
    mocker.patch("pathlib.Path.exists", return_value=True)
    resolver, run = make_resolver(mocker)
    resolver.resolve(
        "https://www.youtube.com/watch?v=abc",
        DownloadMode.AUDIO,
        "mp3",
    )
    args = args_of(run)
    idx = args.index("--js-runtime")
    assert args[idx + 1] == "node"


def test_no_js_runtime_without_node(mocker):
    mocker.patch("pathlib.Path.exists", return_value=False)
    resolver, run = make_resolver(mocker)
    resolver.resolve(
        "https://www.youtube.com/watch?v=abc",
        DownloadMode.AUDIO,
        "mp3",
    )
    assert "--js-runtime" not in args_of(run)


def test_fallback_client_is_default(mocker):
    resolver, run = make_resolver(mocker)
    resolver.resolve(
        "https://www.youtube.com/watch?v=abc",
        DownloadMode.AUDIO,
        "mp3",
    )
    args = args_of(run)
    idx = args.index("--extractor-args")
    assert args[idx + 1] == "youtube:player_client=default"


def test_client_from_config(mocker):
    resolver, run = make_resolver(
        mocker, config=make_config(mocker, youtube_client="android")
    )
    resolver.resolve(
        "https://www.youtube.com/watch?v=abc",
        DownloadMode.AUDIO,
        "mp3",
    )
    args = args_of(run)
    idx = args.index("--extractor-args")
    assert args[idx + 1] == "youtube:player_client=android"


def test_cookies_from_browser(mocker):
    config = make_config(
        mocker,
        ytdlp_cookies_source="browser",
        ytdlp_cookies_browser="firefox",
    )
    resolver, run = make_resolver(mocker, config=config)
    resolver.resolve(
        "https://www.youtube.com/watch?v=abc",
        DownloadMode.AUDIO,
        "mp3",
    )
    args = args_of(run)
    idx = args.index("--cookies-from-browser")
    assert args[idx + 1] == "firefox"


def test_cookies_from_file(mocker):
    config = make_config(
        mocker,
        ytdlp_cookies_source="file",
        ytdlp_cookies_file="/path/cookies.txt",
    )
    resolver, run = make_resolver(mocker, config=config)
    resolver.resolve(
        "https://www.youtube.com/watch?v=abc",
        DownloadMode.AUDIO,
        "mp3",
    )
    args = args_of(run)
    idx = args.index("--cookies")
    assert args[idx + 1] == "/path/cookies.txt"


def test_no_cookies_by_default(mocker):
    resolver, run = make_resolver(
        mocker, config=make_config(mocker)
    )
    resolver.resolve(
        "https://www.youtube.com/watch?v=abc",
        DownloadMode.AUDIO,
        "mp3",
    )
    args = args_of(run)
    assert "--cookies" not in args
    assert "--cookies-from-browser" not in args


# --- timeout -------------------------------------------------------

def test_default_timeout(mocker):
    resolver, run = make_resolver(mocker)
    resolver.resolve(
        "https://www.youtube.com/watch?v=abc",
        DownloadMode.AUDIO,
        "mp3",
    )
    assert run.call_args.kwargs["timeout"] == 120.0


def test_timeout_from_config(mocker):
    resolver, run = make_resolver(
        mocker, config=make_config(mocker, resolve_timeout=60)
    )
    resolver.resolve(
        "https://www.youtube.com/watch?v=abc",
        DownloadMode.AUDIO,
        "mp3",
    )
    assert run.call_args.kwargs["timeout"] == 60.0


def test_invalid_timeout_raises(mocker):
    resolver, run = make_resolver(
        mocker,
        config=make_config(mocker, resolve_timeout="garbage"),
    )
    with pytest.raises(ValueError):
        resolver.resolve(
            "https://www.youtube.com/watch?v=abc",
            DownloadMode.AUDIO,
            "mp3",
        )


def test_zero_timeout_raises(mocker):
    resolver, run = make_resolver(
        mocker, config=make_config(mocker, resolve_timeout=0)
    )
    with pytest.raises(ValueError):
        resolver.resolve(
            "https://www.youtube.com/watch?v=abc",
            DownloadMode.AUDIO,
            "mp3",
        )


def test_timeout_expired_raises_runtime_error(mocker):
    resolver, run = make_resolver(
        mocker,
        side_effect=subprocess.TimeoutExpired(
            cmd="yt-dlp", timeout=120
        ),
    )
    with pytest.raises(RuntimeError, match="timed out"):
        resolver.resolve(
            "https://www.youtube.com/watch?v=abc",
            DownloadMode.AUDIO,
            "mp3",
        )


# --- subprocess errors --------------------------------------------

def test_called_process_error_uses_last_stderr_line(mocker):
    exc = subprocess.CalledProcessError(
        returncode=1, cmd="yt-dlp", stderr="WARN\nERROR: boom\n"
    )
    resolver, run = make_resolver(mocker, side_effect=exc)
    with pytest.raises(RuntimeError, match="yt-dlp failed: ERROR: boom"):
        resolver.resolve(
            "https://www.youtube.com/watch?v=abc",
            DownloadMode.AUDIO,
            "mp3",
        )


def test_called_process_error_empty_stderr(mocker):
    exc = subprocess.CalledProcessError(
        returncode=1, cmd="yt-dlp", stderr=""
    )
    resolver, run = make_resolver(mocker, side_effect=exc)
    with pytest.raises(RuntimeError, match="unknown error"):
        resolver.resolve(
            "https://www.youtube.com/watch?v=abc",
            DownloadMode.AUDIO,
            "mp3",
        )


def test_file_not_found(mocker):
    resolver, run = make_resolver(
        mocker, side_effect=FileNotFoundError()
    )
    with pytest.raises(RuntimeError, match="executable not found"):
        resolver.resolve(
            "https://www.youtube.com/watch?v=abc",
            DownloadMode.AUDIO,
            "mp3",
        )


def test_invalid_json(mocker):
    resolver, run = make_resolver(mocker, stdout="not json")
    with pytest.raises(RuntimeError, match="invalid JSON"):
        resolver.resolve(
            "https://www.youtube.com/watch?v=abc",
            DownloadMode.AUDIO,
            "mp3",
        )


# --- parsing -------------------------------------------------------

def test_single_video_parsed(mocker):
    payload = {
        "title": "Song",
        "webpage_url": "https://www.youtube.com/watch?v=abc",
        "uploader": "Artist",
    }
    resolver, run = make_resolver(
        mocker, stdout=json.dumps(payload)
    )
    groups = resolver.resolve(
        "https://www.youtube.com/watch?v=abc",
        DownloadMode.AUDIO,
        "mp3",
    )
    assert len(groups) == 1
    assert groups[0].type == ReleaseType.VARIOUS
    assert groups[0].jobs[0].release_type is None
    assert groups[0].jobs[0].title == "Song"


def test_playlist_parsed(mocker):
    resolver, run = make_resolver(
        mocker,
        stdout=playlist_payload(
            [
                {
                    "url": "https://www.youtube.com/watch?v=a",
                    "title": "A",
                },
                {"id": "b", "title": "B"},
            ]
        ),
    )
    groups = resolver.resolve(
        "https://www.youtube.com/playlist?list=PLxyz",
        DownloadMode.AUDIO,
        "mp3",
    )
    assert len(groups) == 1
    assert groups[0].type == ReleaseType.VARIOUS
    assert groups[0].jobs[0].release_type == ReleaseType.VARIOUS
    assert groups[0].jobs[0].track_number is None
    assert groups[0].jobs[1].track_number is None
    assert groups[0].jobs[0].is_playlist is True
    assert groups[0].jobs[1].is_playlist is True


def test_channel_listing_is_not_a_playlist(mocker):
    resolver, run = make_resolver(
        mocker,
        stdout=playlist_payload(
            [{"url": "https://www.youtube.com/watch?v=a", "title": "A"}]
        ),
    )
    groups = resolver.resolve(
        "https://www.youtube.com/@MaphraMusic",
        DownloadMode.VIDEO,
        "360p",
    )
    job = groups[0].jobs[0]
    assert job.release_type == ReleaseType.VARIOUS
    assert job.track_number is None
    assert job.is_playlist is False


def test_channel_title_strips_video_suffix(mocker):
    for suffix in (" - Video", " - Videos"):
        resolver, _ = make_resolver(
            mocker,
            stdout=playlist_payload(
                [{"url": "https://www.youtube.com/watch?v=a", "title": "A"}],
                title=f"Maphra{suffix}",
            ),
        )
        groups = resolver.resolve(
            "https://www.youtube.com/@Maphra",
            DownloadMode.VIDEO,
            "360p",
        )
        assert groups[0].title == "Maphra"
        assert groups[0].jobs[0].album == "Maphra"


def test_playlist_title_keeps_video_suffix(mocker):
    resolver, _ = make_resolver(
        mocker,
        stdout=playlist_payload(
            [{"url": "https://www.youtube.com/watch?v=a", "title": "A"}],
            title="Best - Videos",
        ),
    )
    groups = resolver.resolve(
        "https://www.youtube.com/playlist?list=PLxyz",
        DownloadMode.AUDIO,
        "mp3",
    )
    assert groups[0].title == "Best - Videos"


def test_playlist_empty_returns_empty(mocker):
    resolver, run = make_resolver(
        mocker, stdout=playlist_payload([])
    )
    groups = resolver.resolve(
        "https://www.youtube.com/playlist?list=PLxyz",
        DownloadMode.AUDIO,
        "mp3",
    )
    assert groups == []


def test_playlist_skips_none_entry(mocker):
    resolver, run = make_resolver(
        mocker,
        stdout=playlist_payload(
            [None, {"url": "https://x", "title": "A"}]
        ),
    )
    groups = resolver.resolve(
        "https://www.youtube.com/playlist?list=PLxyz",
        DownloadMode.AUDIO,
        "mp3",
    )
    assert len(groups[0].jobs) == 1


def test_playlist_http_url_passthrough(mocker):
    resolver, run = make_resolver(
        mocker,
        stdout=playlist_payload(
            [
                {
                    "url": "https://www.youtube.com/watch?v=abc",
                    "title": "A",
                }
            ]
        ),
    )
    groups = resolver.resolve(
        "https://www.youtube.com/playlist?list=PLxyz",
        DownloadMode.AUDIO,
        "mp3",
    )
    assert (
        groups[0].jobs[0].url
        == "https://www.youtube.com/watch?v=abc"
    )


def test_playlist_bare_id_url(mocker):
    resolver, run = make_resolver(
        mocker,
        stdout=playlist_payload(
            [{"url": "abc123", "title": "A"}]
        ),
    )
    groups = resolver.resolve(
        "https://www.youtube.com/playlist?list=PLxyz",
        DownloadMode.AUDIO,
        "mp3",
    )
    assert (
        groups[0].jobs[0].url
        == "https://www.youtube.com/watch?v=abc123"
    )


def test_playlist_id_without_url(mocker):
    resolver, run = make_resolver(
        mocker,
        stdout=playlist_payload(
            [{"id": "abc123", "title": "A"}]
        ),
    )
    groups = resolver.resolve(
        "https://www.youtube.com/playlist?list=PLxyz",
        DownloadMode.AUDIO,
        "mp3",
    )
    assert (
        groups[0].jobs[0].url
        == "https://www.youtube.com/watch?v=abc123"
    )


def test_parse_playlist_skips_channel_entries(mocker):
    resolver = YTDLPResolver(config=make_config(mocker))
    data = {
        "_type": "playlist",
        "title": "search",
        "entries": [
            {
                "url": (
                    "https://music.youtube.com/browse/"
                    "UC-Iu0Ugjj4BGgMP_Qz3g2kw"
                ),
                "title": "Gorillaz - Topic",
            },
            {
                "url": "https://www.youtube.com/watch?v=abc",
                "title": "Real Track",
            },
            {
                "url": (
                    "https://music.youtube.com/browse/"
                    "VLPLAUrwSVmsjTc"
                ),
                "title": "Setlist",
            },
        ],
    }
    groups = resolver._parse_playlist(
        data, DownloadMode.AUDIO, "opus"
    )
    assert len(groups) == 1
    assert len(groups[0].jobs) == 1
    assert (
        groups[0].jobs[0].url
        == "https://www.youtube.com/watch?v=abc"
    )


def test_parse_playlist_accepts_video_id_entries(mocker):
    resolver = YTDLPResolver(config=make_config(mocker))
    data = {
        "_type": "playlist",
        "entries": [{"url": "abc123", "title": "Track"}],
    }
    groups = resolver._parse_playlist(
        data, DownloadMode.AUDIO, "opus"
    )
    assert (
        groups[0].jobs[0].url
        == "https://www.youtube.com/watch?v=abc123"
    )


def test_parse_playlist_accepts_youtu_be_short_urls(mocker):
    resolver = YTDLPResolver(config=make_config(mocker))
    data = {
        "_type": "playlist",
        "entries": [
            {"url": "https://youtu.be/abc", "title": "Track"}
        ],
    }
    groups = resolver._parse_playlist(
        data, DownloadMode.AUDIO, "opus"
    )
    assert len(groups[0].jobs) == 1


def test_parse_playlist_all_non_track_returns_empty(mocker):
    resolver = YTDLPResolver(config=make_config(mocker))
    data = {
        "_type": "playlist",
        "entries": [
            {
                "url": "https://music.youtube.com/channel/UCabc",
                "title": "Channel",
            },
            {
                "url": "https://www.youtube.com/playlist?list=PLx",
                "title": "PL",
            },
        ],
    }
    groups = resolver._parse_playlist(
        data, DownloadMode.AUDIO, "opus"
    )
    assert groups == []


# --- video_sort ----------------------------------------------------

def test_video_sort_applied_to_all_jobs(mocker):
    resolver, run = make_resolver(
        mocker,
        stdout=playlist_payload(
            [
                {"id": "a", "title": "A"},
                {"id": "b", "title": "B"},
            ]
        ),
    )
    groups = resolver.resolve(
        "https://www.youtube.com/playlist?list=PLxyz",
        DownloadMode.AUDIO,
        "mp3",
        video_sort="res,br",
    )
    assert all(
        job.video_sort == "res,br" for job in groups[0].jobs
    )


def test_video_sort_none_by_default(mocker):
    resolver, run = make_resolver(mocker)
    groups = resolver.resolve(
        "https://www.youtube.com/watch?v=abc",
        DownloadMode.AUDIO,
        "mp3",
    )
    assert groups[0].jobs[0].video_sort is None


# --- thumbnails ----------------------------------------------------

def test_pick_thumbnail_direct():
    assert (
        YTDLPResolver._pick_thumbnail({"thumbnail": "https://x"})
        == "https://x"
    )


def test_pick_thumbnail_last_from_list():
    assert (
        YTDLPResolver._pick_thumbnail(
            {"thumbnails": [{"url": "a"}, {"url": "b"}]}
        )
        == "b"
    )


def test_pick_thumbnail_empty_dict():
    assert YTDLPResolver._pick_thumbnail({}) is None


def test_pick_thumbnail_none():
    assert YTDLPResolver._pick_thumbnail(None) is None


def test_playlist_thumbnail_fallback(mocker):
    resolver, run = make_resolver(
        mocker,
        stdout=playlist_payload(
            [{"id": "a", "title": "A"}],
            thumbnails=[{"url": "pl"}],
        ),
    )
    groups = resolver.resolve(
        "https://www.youtube.com/playlist?list=PLxyz",
        DownloadMode.AUDIO,
        "mp3",
    )
    assert groups[0].jobs[0].thumbnail_url == "pl"


def test_playlist_entry_thumbnail_wins(mocker):
    resolver, run = make_resolver(
        mocker,
        stdout=playlist_payload(
            [
                {
                    "id": "a",
                    "title": "A",
                    "thumbnail": "entrythumb",
                }
            ],
            thumbnails=[{"url": "pl"}],
        ),
    )
    groups = resolver.resolve(
        "https://www.youtube.com/playlist?list=PLxyz",
        DownloadMode.AUDIO,
        "mp3",
    )
    assert groups[0].jobs[0].thumbnail_url == "entrythumb"


# --- year ----------------------------------------------------------

def test_extract_year_dashed():
    assert YTDLPResolver._extract_year("2021-08-10") == 2021


def test_extract_year_compact():
    assert YTDLPResolver._extract_year("20210810") == 2021


def test_extract_year_none():
    assert YTDLPResolver._extract_year(None) is None


def test_extract_year_garbage():
    assert YTDLPResolver._extract_year("garbage") is None


# --- env / inherited ----------------------------------------------

def test_env_contains_bin_dir_first(mocker):
    resolver, run = make_resolver(mocker)
    env = resolver._get_env()
    assert env["PATH"].startswith(
        str(resolver.bin_dir) + os.pathsep
    )
    assert env["PYTHONIOENCODING"] == "utf-8"


def test_enrich_video_inherited_noop():
    assert YTDLPResolver().enrich_video("any") == {}
