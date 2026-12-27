"""Tests for resolvers.ytmusic_resolver."""

from __future__ import annotations

import json
import subprocess
import tempfile
import time

import pytest

from core.interfaces import IConfig
from core.models import DownloadMode, ReleaseType
from infra.binaries import binary_name
from infra.cache import DiskCache
from resolvers import ytmusic_resolver
from resolvers.ytmusic_resolver import YTMusicResolver


@pytest.fixture(autouse=True)
def _mock_html_fetch(mocker):
    """Keep @handle resolution off the network.

    Empty HTML means no channelId is found, so the resolver
    falls back to the mocked yt-dlp subprocess.
    """
    response = mocker.Mock()
    response.text = ""
    response.raise_for_status.return_value = None
    get = mocker.patch(
        "resolvers.ytmusic_resolver.requests.get"
    )
    get.return_value = response
    return get


def make_resolver(mocker, config_values=None, cache_base_dir=None):
    client = mocker.Mock()
    if config_values is None:
        config = None
    else:
        config = mocker.Mock(spec=IConfig)
        config.get.side_effect = (
            lambda key, default=None: config_values.get(key, default)
        )
    if cache_base_dir is None:
        cache_base_dir = tempfile.mkdtemp(prefix="riptheca-cache-")
    resolver = YTMusicResolver(
        client, config=config, cache_base_dir=cache_base_dir
    )
    return resolver, client


def test_env_is_utf8(mocker):
    resolver, _client = make_resolver(mocker)
    env = resolver._get_env()
    assert env["PYTHONIOENCODING"] == "utf-8"
    assert env["PYTHONUTF8"] == "1"


def make_album(**overrides):
    album = {
        "title": "Album",
        "artists": [{"name": "Artist"}],
        "year": "2021",
        "type": "Album",
        "tracks": [{"videoId": "vid00000001", "title": "Song"}],
        "thumbnails": [{"url": "small"}, {"url": "big"}],
    }
    album.update(overrides)
    return album


# --- dispatch ---------------------------------------------------

def test_browse_mpreb_dispatches_to_album(mocker):
    resolver, client = make_resolver(mocker)
    resolver._resolve_album = mocker.Mock(return_value="GRP")
    result = resolver.resolve(
        "https://music.youtube.com/browse/MPREb_xyz",
        DownloadMode.AUDIO,
        "mp3",
    )
    resolver._resolve_album.assert_called_once_with(
        "MPREb_xyz", DownloadMode.AUDIO, "mp3", None
    )
    assert result == ["GRP"]


def test_playlist_olak_calls_get_album_browse_id(mocker):
    resolver, client = make_resolver(mocker)
    client.get_album_browse_id.return_value = "MPREb_resolved"
    resolver._resolve_album = mocker.Mock(return_value="GRP")
    result = resolver.resolve(
        "https://music.youtube.com/playlist?list=OLAK5uy_abc",
        DownloadMode.AUDIO,
        "mp3",
    )
    client.get_album_browse_id.assert_called_once_with("OLAK5uy_abc")
    resolver._resolve_album.assert_called_once_with(
        "MPREb_resolved", DownloadMode.AUDIO, "mp3", None
    )
    assert result == ["GRP"]


def test_olak_without_browse_id_raises(mocker):
    resolver, client = make_resolver(mocker)
    client.get_album_browse_id.return_value = None
    with pytest.raises(
        ValueError, match="Album not found by ID"
    ):
        resolver.resolve(
            "https://music.youtube.com/playlist?list=OLAK5uy_abc",
            DownloadMode.AUDIO,
            "mp3",
        )


@pytest.mark.parametrize(
    "url,ref",
    [
        ("https://music.youtube.com/@handle", "@handle"),
        ("https://music.youtube.com/channel/UCxyz", "UCxyz"),
        ("https://music.youtube.com/browse/MPADUC_xyz", "MPADUC_xyz"),
    ],
)
def test_artist_dispatch(mocker, url, ref):
    resolver, client = make_resolver(mocker)
    resolver._resolve_artist = mocker.Mock(return_value=["G"])
    result = resolver.resolve(url, DownloadMode.AUDIO, "mp3")
    resolver._resolve_artist.assert_called_once_with(
        ref, url, DownloadMode.AUDIO, "mp3", None, release_filter=None
    )
    assert result == ["G"]


def test_unknown_url_raises(mocker):
    resolver, client = make_resolver(mocker)
    with pytest.raises(ValueError, match="Unknown YT Music URL"):
        resolver.resolve(
            "https://music.youtube.com/watch?v=abc",
            DownloadMode.AUDIO,
            "mp3",
        )


# --- _extract_artist -------------------------------------------

@pytest.mark.parametrize(
    "url,expected",
    [
        ("music.youtube.com/@handle", "@handle"),
        ("music.youtube.com/channel/UCabc", "UCabc"),
        ("music.youtube.com/browse/MPADUC_xyz", "MPADUC_xyz"),
        ("music.youtube.com/watch?v=abc", None),
        ("youtube.com/@handle", None),
    ],
)
def test_extract_artist(url, expected):
    assert YTMusicResolver._extract_artist(url) == expected


# --- _resolve_album --------------------------------------------

@pytest.mark.parametrize(
    "raw_type,expected",
    [
        ("Album", ReleaseType.ALBUM),
        ("Single", ReleaseType.SINGLE),
        ("EP", ReleaseType.EP),
        ("\u0421\u0438\u043d\u0433\u043b", ReleaseType.SINGLE),
        ("\u041c\u0438\u043d\u0438-\u0430\u043b\u044c\u0431\u043e\u043c", ReleaseType.EP),
        ("", ReleaseType.ALBUM),
    ],
)
def test_release_type_mapping(mocker, raw_type, expected):
    resolver, client = make_resolver(mocker)
    client.get_album.return_value = make_album(type=raw_type)
    group = resolver._resolve_album(
        "MPREb_x", DownloadMode.AUDIO, "mp3"
    )
    assert group.type == expected


def test_album_without_tracks_raises(mocker):
    resolver, client = make_resolver(mocker)
    client.get_album.return_value = make_album(tracks=[])
    with pytest.raises(ValueError, match="Album not found or empty"):
        resolver._resolve_album("MPREb_x", DownloadMode.AUDIO, "mp3")


def test_album_without_artists_uses_unknown(mocker):
    resolver, client = make_resolver(mocker)
    client.get_album.return_value = make_album(artists=[])
    group = resolver._resolve_album(
        "MPREb_x", DownloadMode.AUDIO, "mp3"
    )
    assert group.artist == "Unknown Artist"
    assert group.jobs[0].album_artist == "Unknown Artist"


def test_artist_name_with_comma_not_split(mocker):
    resolver, client = make_resolver(mocker)
    client.get_album.return_value = make_album(
        artists=[{"name": "Tyler, The Creator"}]
    )
    group = resolver._resolve_album(
        "MPREb_x", DownloadMode.AUDIO, "mp3"
    )
    assert group.artist == "Tyler, The Creator"


def test_album_deduplicates_artist_names(mocker):
    resolver, client = make_resolver(mocker)
    client.get_album.return_value = make_album(
        tracks=[{
            "videoId": "vid00000001",
            "title": "Song",
            "artists": [
                {"name": "A"},
                {"name": "A"},
                {"name": "B"},
            ],
        }]
    )
    group = resolver._resolve_album(
        "MPREb_x", DownloadMode.AUDIO, "mp3"
    )
    assert group.jobs[0].artists == ["A", "B"]
    assert group.jobs[0].artist == "A/B"


def test_track_without_videoid_skipped(mocker):
    resolver, client = make_resolver(mocker)
    client.get_album.return_value = make_album(
        tracks=[
            {"title": "No id"},
            {"videoId": "vid00000002", "title": "Yes"},
        ]
    )
    group = resolver._resolve_album(
        "MPREb_x", DownloadMode.AUDIO, "mp3"
    )
    assert len(group.jobs) == 1
    assert group.jobs[0].title == "Yes"


@pytest.mark.parametrize(
    "video_type",
    ["MUSIC_VIDEO_TYPE_OMV", "MUSIC_VIDEO_TYPE_UGC"],
)
def test_clean_title_for_omv_and_ugc(mocker, video_type):
    resolver, client = make_resolver(mocker)
    client.get_album.return_value = make_album(
        tracks=[
            {
                "videoId": "vid00000003",
                "title": "Song (Official Video)",
                "videoType": video_type,
            }
        ]
    )
    group = resolver._resolve_album(
        "MPREb_x", DownloadMode.AUDIO, "mp3"
    )
    assert group.jobs[0].title == "Song"


def test_no_clean_for_atv(mocker):
    resolver, client = make_resolver(mocker)
    client.get_album.return_value = make_album(
        tracks=[
            {
                "videoId": "vid00000003",
                "title": "Song (Official Video)",
                "videoType": "MUSIC_VIDEO_TYPE_ATV",
            }
        ]
    )
    group = resolver._resolve_album(
        "MPREb_x", DownloadMode.AUDIO, "mp3"
    )
    assert group.jobs[0].title == "Song (Official Video)"


def test_no_clean_when_disabled(mocker):
    resolver, client = make_resolver(
        mocker, config_values={"music_clean_titles": False}
    )
    client.get_album.return_value = make_album(
        tracks=[
            {
                "videoId": "vid00000003",
                "title": "Song (Official Video)",
                "videoType": "MUSIC_VIDEO_TYPE_OMV",
            }
        ]
    )
    group = resolver._resolve_album(
        "MPREb_x", DownloadMode.AUDIO, "mp3"
    )
    assert group.jobs[0].title == "Song (Official Video)"


def test_track_number_defaults_to_index(mocker):
    resolver, client = make_resolver(mocker)
    client.get_album.return_value = make_album(
        tracks=[
            {"videoId": "vid00000001", "title": "A"},
            {"videoId": "vid00000002", "title": "B"},
        ]
    )
    group = resolver._resolve_album(
        "MPREb_x", DownloadMode.AUDIO, "mp3"
    )
    assert group.jobs[0].track_number == 1
    assert group.jobs[1].track_number == 2


def test_track_thumbnail_priority(mocker):
    resolver, client = make_resolver(mocker)
    client.get_album.return_value = make_album(
        thumbnails=[{"url": "album-big"}],
        tracks=[
            {
                "videoId": "vid00000001",
                "title": "A",
                "thumbnails": [{"url": "track-thumb"}],
            }
        ],
    )
    group = resolver._resolve_album(
        "MPREb_x", DownloadMode.AUDIO, "mp3"
    )
    assert group.jobs[0].thumbnail_url == "track-thumb"


def test_track_thumbnail_falls_back_to_album(mocker):
    resolver, client = make_resolver(mocker)
    client.get_album.return_value = make_album(
        thumbnails=[{"url": "album-big"}],
        tracks=[{"videoId": "vid00000001", "title": "A"}],
    )
    group = resolver._resolve_album(
        "MPREb_x", DownloadMode.AUDIO, "mp3"
    )
    assert group.jobs[0].thumbnail_url == "album-big"


@pytest.mark.parametrize(
    "year_str,expected",
    [("2021", 2021), ("garbage", None), (None, None)],
)
def test_year_parsing(mocker, year_str, expected):
    resolver, client = make_resolver(mocker)
    client.get_album.return_value = make_album(year=year_str)
    group = resolver._resolve_album(
        "MPREb_x", DownloadMode.AUDIO, "mp3"
    )
    assert group.year == expected


def test_video_sort_propagated(mocker):
    resolver, client = make_resolver(mocker)
    client.get_album.return_value = make_album()
    group = resolver._resolve_album(
        "MPREb_x", DownloadMode.AUDIO, "mp3", "res,br"
    )
    assert all(
        job.video_sort == "res,br" for job in group.jobs
    )


# --- _resolve_artist -------------------------------------------

def test_artist_uses_catalog(mocker):
    resolver, client = make_resolver(mocker)
    resolver._resolve_channel_id = mocker.Mock(return_value="UCxyz")
    resolver._resolve_album = mocker.Mock(return_value="GRP")
    mocker.patch(
        "resolvers.ytmusic_resolver.get_artist_catalog",
        return_value={
            "albums": {"items": ["MPREb_a", "MPREb_b"]},
            "singles": {"items": ["MPREb_c"]},
        },
    )
    groups = resolver._resolve_artist(
        "@handle", "url", DownloadMode.AUDIO, "mp3"
    )
    ytmusic_resolver.get_artist_catalog.assert_called_once_with(
        client, "UCxyz", config=resolver.config
    )
    assert len(groups) == 3


def test_artist_deduplicates(mocker):
    resolver, client = make_resolver(mocker)
    resolver._resolve_channel_id = mocker.Mock(return_value="UCxyz")
    resolver._resolve_album = mocker.Mock(return_value="GRP")
    mocker.patch(
        "resolvers.ytmusic_resolver.get_artist_catalog",
        return_value={
            "albums": {"items": ["MPREb_a", "MPREb_a"]},
            "singles": {"items": ["MPREb_a"]},
        },
    )
    groups = resolver._resolve_artist(
        "@handle", "url", DownloadMode.AUDIO, "mp3"
    )
    assert len(groups) == 1


def test_artist_skips_failing_album(mocker):
    resolver, client = make_resolver(mocker)
    resolver._resolve_channel_id = mocker.Mock(return_value="UCxyz")

    def _resolve_album(browse_id, *args, **kwargs):
        if browse_id == "a":
            raise ValueError("bad")
        return f"G-{browse_id}"

    resolver._resolve_album = mocker.Mock(
        side_effect=_resolve_album
    )
    mocker.patch(
        "resolvers.ytmusic_resolver.get_artist_catalog",
        return_value={
            "albums": {"items": ["a", "b"]},
            "singles": {"items": ["c"]},
        },
    )
    mock_logger = mocker.patch(
        "resolvers.ytmusic_resolver.logger"
    )
    groups = resolver._resolve_artist(
        "@handle", "url", DownloadMode.AUDIO, "mp3"
    )
    assert len(groups) == 2
    mock_logger.warning.assert_called_once()


def test_artist_empty_catalog_raises(mocker):
    resolver, client = make_resolver(mocker)
    resolver._resolve_channel_id = mocker.Mock(return_value="UCxyz")
    mocker.patch(
        "resolvers.ytmusic_resolver.get_artist_catalog",
        return_value={
            "albums": {"items": []},
            "singles": {"items": []},
        },
    )
    with pytest.raises(
        ValueError, match="Artist catalog is empty"
    ):
        resolver._resolve_artist(
            "@handle", "url", DownloadMode.AUDIO, "mp3"
        )


def test_artist_empty_catalog_not_cached(mocker):
    resolver, client = make_resolver(mocker)
    resolver._resolve_channel_id = mocker.Mock(return_value="UCxyz")
    catalog = mocker.patch(
        "resolvers.ytmusic_resolver.get_artist_catalog",
        return_value={
            "albums": {"items": []},
            "singles": {"items": []},
        },
    )
    for _ in range(2):
        with pytest.raises(
            ValueError, match="Artist catalog is empty"
        ):
            resolver._resolve_artist(
                "@handle", "url", DownloadMode.AUDIO, "mp3"
            )
    assert catalog.call_count == 2
    assert resolver._catalog_disk.get("UCxyz") is None
    assert "UCxyz" not in resolver._catalog_cache


def test_poisoned_empty_catalog_entry_dropped(mocker, tmp_path):
    first, _ = make_resolver(mocker, cache_base_dir=tmp_path)
    first._catalog_disk.set(
        "UCpoison",
        {
            "albums": {"items": []},
            "singles": {"items": []},
        },
    )
    resolver, _ = make_resolver(mocker, cache_base_dir=tmp_path)
    resolver._resolve_channel_id = mocker.Mock(return_value="UCpoison")
    resolver._resolve_one = mocker.Mock(return_value=None)
    catalog = mocker.patch(
        "resolvers.ytmusic_resolver.get_artist_catalog",
        return_value={
            "albums": {"items": ["MPREb_a"]},
            "singles": {"items": []},
        },
    )
    resolver._resolve_artist(
        "@handle", "url", DownloadMode.AUDIO, "mp3"
    )
    assert catalog.call_count == 1


# --- _resolve_channel_id ---------------------------------------

def test_channel_id_uc_returns_directly(mocker):
    resolver, client = make_resolver(mocker)
    run = mocker.patch("resolvers.ytmusic_resolver.subprocess.run")
    assert resolver._resolve_channel_id("UCxyz", "url") == "UCxyz"
    run.assert_not_called()


def test_channel_id_subprocess_flags(mocker):
    resolver, client = make_resolver(mocker)
    run = mocker.patch("resolvers.ytmusic_resolver.subprocess.run")
    run.return_value.stdout = json.dumps({"channel_id": "UCxyz"})
    result = resolver._resolve_channel_id(
        "@handle", "https://music.youtube.com/@handle"
    )
    assert result == "UCxyz"
    args = run.call_args.args[0]
    assert "--dump-single-json" in args
    assert "--flat-playlist" in args
    assert "--skip-download" in args
    assert "--no-warnings" in args
    assert "--no-playlist" not in args
    assert "--remote-components" in args
    assert "ejs:npm" in args
    assert "--extractor-args" in args
    assert "youtube:player_client=default" in args
    assert run.call_args.kwargs["timeout"] == 120.0


def test_resolve_channel_id_uses_flat_playlist(mocker):
    resolver, client = make_resolver(mocker)
    run = mocker.patch(
        "resolvers.ytmusic_resolver.subprocess.run"
    )
    run.return_value.stdout = json.dumps(
        {"channel_id": "UCxyz"}
    )
    resolver._resolve_channel_id("@handle", "u")
    args = run.call_args.args[0]
    assert "--flat-playlist" in args
    assert "--no-playlist" not in args


def test_resolve_channel_id_logs_before_subprocess(mocker):
    resolver, client = make_resolver(mocker)
    mock_logger = mocker.patch(
        "resolvers.ytmusic_resolver.logger"
    )
    observed = {}

    def fake_run(*args, **kwargs):
        observed["called"] = mock_logger.info.called
        result = mocker.Mock()
        result.stdout = json.dumps({"channel_id": "UCxyz"})
        return result

    mocker.patch(
        "resolvers.ytmusic_resolver.subprocess.run",
        side_effect=fake_run,
    )
    assert (
        resolver._resolve_channel_id("@handle", "u") == "UCxyz"
    )
    assert observed["called"] is True
    messages = [
        str(call.args[0])
        for call in mock_logger.info.call_args_list
    ]
    assert any(
        "resolving channelId" in msg for msg in messages
    )


def test_resolve_channel_id_includes_stderr_on_failure(mocker):
    resolver, client = make_resolver(mocker)
    run = mocker.patch(
        "resolvers.ytmusic_resolver.subprocess.run"
    )
    run.side_effect = subprocess.CalledProcessError(
        1,
        "cmd",
        stderr=(
            "ERROR: [youtube] @handle: "
            "This channel does not exist"
        ),
    )
    with pytest.raises(ValueError) as excinfo:
        resolver._resolve_channel_id("@handle", "u")
    assert "This channel does not exist" in str(
        excinfo.value
    )


def test_channel_id_adds_js_runtime_when_node_exists(
    mocker, tmp_path
):
    (tmp_path / binary_name("node")).write_text("")
    client = mocker.Mock()
    resolver = YTMusicResolver(
        client,
        config=None,
        bin_dir=str(tmp_path),
        cache_base_dir=tmp_path / "cache",
    )
    run = mocker.patch("resolvers.ytmusic_resolver.subprocess.run")
    run.return_value.stdout = json.dumps({"channel_id": "UCxyz"})
    resolver._resolve_channel_id(
        "@handle", "https://music.youtube.com/@handle"
    )
    args = run.call_args.args[0]
    assert "--js-runtime" in args
    assert "node" in args


def test_channel_id_cookies_browser(mocker):
    resolver, client = make_resolver(
        mocker,
        config_values={
            "ytdlp_cookies_source": "browser",
            "ytdlp_cookies_browser": "firefox",
        },
    )
    run = mocker.patch("resolvers.ytmusic_resolver.subprocess.run")
    run.return_value.stdout = json.dumps({"channel_id": "UCxyz"})
    resolver._resolve_channel_id("@handle", "u")
    args = run.call_args.args[0]
    idx = args.index("--cookies-from-browser")
    assert args[idx + 1] == "firefox"


def test_channel_id_cookies_file(mocker):
    resolver, client = make_resolver(
        mocker,
        config_values={
            "ytdlp_cookies_source": "file",
            "ytdlp_cookies_file": "/path",
        },
    )
    run = mocker.patch("resolvers.ytmusic_resolver.subprocess.run")
    run.return_value.stdout = json.dumps({"channel_id": "UCxyz"})
    resolver._resolve_channel_id("@handle", "u")
    args = run.call_args.args[0]
    idx = args.index("--cookies")
    assert args[idx + 1] == "/path"


def test_channel_id_response_channel_key(mocker):
    resolver, client = make_resolver(mocker)
    run = mocker.patch("resolvers.ytmusic_resolver.subprocess.run")
    run.return_value.stdout = json.dumps({"channel": "UCxyz"})
    assert resolver._resolve_channel_id("@handle", "u") == "UCxyz"


def test_channel_id_missing_raises(mocker):
    resolver, client = make_resolver(mocker)
    run = mocker.patch("resolvers.ytmusic_resolver.subprocess.run")
    run.return_value.stdout = json.dumps({})
    with pytest.raises(
        ValueError, match="Failed to resolve artist channelId"
    ):
        resolver._resolve_channel_id("@handle", "u")


def test_channel_id_called_process_error(mocker):
    resolver, client = make_resolver(mocker)
    run = mocker.patch(
        "resolvers.ytmusic_resolver.subprocess.run"
    )
    run.side_effect = subprocess.CalledProcessError(1, "cmd")
    with pytest.raises(
        ValueError, match="Failed to resolve artist channelId"
    ):
        resolver._resolve_channel_id("@handle", "u")


def test_channel_id_timeout_error(mocker):
    resolver, client = make_resolver(mocker)
    run = mocker.patch(
        "resolvers.ytmusic_resolver.subprocess.run"
    )
    run.side_effect = subprocess.TimeoutExpired("cmd", 1)
    with pytest.raises(
        ValueError, match="Artist channelId resolution timed out"
    ):
        resolver._resolve_channel_id("@handle", "u")


def test_channel_id_json_error(mocker):
    resolver, client = make_resolver(mocker)
    run = mocker.patch("resolvers.ytmusic_resolver.subprocess.run")
    run.return_value.stdout = "not json"
    with pytest.raises(
        ValueError, match="Failed to resolve artist channelId"
    ):
        resolver._resolve_channel_id("@handle", "u")


def test_channel_id_cached(mocker):
    resolver, client = make_resolver(mocker)
    run = mocker.patch("resolvers.ytmusic_resolver.subprocess.run")
    run.return_value.stdout = json.dumps({"channel_id": "UCxyz"})
    resolver._resolve_channel_id("@handle", "u")
    resolver._resolve_channel_id("@handle", "u")
    run.assert_called_once()


def test_resolve_channel_id_handle_uses_www_youtube(mocker):
    resolver, client = make_resolver(mocker)
    run = mocker.patch("resolvers.ytmusic_resolver.subprocess.run")
    run.return_value.stdout = json.dumps({"channel_id": "UCxyz"})
    url = "https://music.youtube.com/@BEXBEXMUSIC"
    result = resolver._resolve_channel_id("@BEXBEXMUSIC", url)
    assert result == "UCxyz"
    args = run.call_args.args[0]
    assert args[-1] == "https://www.youtube.com/@BEXBEXMUSIC"
    assert args[-1] != "https://music.youtube.com/@BEXBEXMUSIC"


def test_resolve_channel_id_handle_caches_by_original_url(mocker):
    resolver, client = make_resolver(mocker)
    run = mocker.patch("resolvers.ytmusic_resolver.subprocess.run")
    run.return_value.stdout = json.dumps({"channel_id": "UCxyz"})
    url = "https://music.youtube.com/@BEXBEXMUSIC"
    resolver._resolve_channel_id("@BEXBEXMUSIC", url)
    resolver._resolve_channel_id("@BEXBEXMUSIC", url)
    run.assert_called_once()
    assert resolver._channel_id_cache[url] == "UCxyz"
    assert (
        resolver._channel_id_cache.get(
            "https://www.youtube.com/@BEXBEXMUSIC"
        )
        is None
    )


def test_resolve_channel_id_mpaduc_unchanged(mocker):
    resolver, client = make_resolver(mocker)
    run = mocker.patch("resolvers.ytmusic_resolver.subprocess.run")
    run.return_value.stdout = json.dumps({"channel_id": "UCxyz"})
    url = "https://music.youtube.com/browse/MPADUCxyz"
    resolver._resolve_channel_id("MPADUCxyz", url)
    args = run.call_args.args[0]
    assert args[-1] == url


# --- enrich_video ----------------------------------------------

def test_enrich_calls_get_song(mocker):
    resolver, client = make_resolver(mocker)
    client.get_song.return_value = {}
    resolver.enrich_video(
        "https://music.youtube.com/watch?v=abc12345678"
    )
    client.get_song.assert_called_once_with("abc12345678")


def test_enrich_returns_album_and_year(mocker):
    resolver, client = make_resolver(mocker)
    client.get_song.return_value = {
        "album": {"year": "2021", "name": "Album"}
    }
    result = resolver.enrich_video(
        "https://music.youtube.com/watch?v=abc12345678"
    )
    assert result == {"year": 2021, "album": "Album"}


def test_enrich_empty_album(mocker):
    resolver, client = make_resolver(mocker)
    client.get_song.return_value = {"album": {}}
    assert (
        resolver.enrich_video(
            "https://music.youtube.com/watch?v=abc12345678"
        )
        == {}
    )


def test_enrich_ignores_non_numeric_year(mocker):
    resolver, client = make_resolver(mocker)
    client.get_song.return_value = {
        "album": {"year": "not-a-year", "name": "Album"}
    }
    result = resolver.enrich_video(
        "https://music.youtube.com/watch?v=abc12345678"
    )
    assert result == {"album": "Album"}


def test_enrich_handles_non_dict_album(mocker):
    resolver, client = make_resolver(mocker)
    client.get_song.return_value = {"album": "unexpected"}
    assert (
        resolver.enrich_video(
            "https://music.youtube.com/watch?v=abc12345678"
        )
        == {}
    )


def test_enrich_no_song(mocker):
    resolver, client = make_resolver(mocker)
    client.get_song.return_value = None
    assert (
        resolver.enrich_video(
            "https://music.youtube.com/watch?v=abc12345678"
        )
        == {}
    )


def test_enrich_non_watch_url(mocker):
    resolver, client = make_resolver(mocker)
    assert (
        resolver.enrich_video(
            "https://music.youtube.com/browse/MPREb_x"
        )
        == {}
    )
    client.get_song.assert_not_called()


def test_enrich_short_id(mocker):
    resolver, client = make_resolver(mocker)
    assert (
        resolver.enrich_video(
            "https://music.youtube.com/watch?v=short"
        )
        == {}
    )
    client.get_song.assert_not_called()


# --- _pick_thumbnail -------------------------------------------

@pytest.mark.parametrize(
    "source,expected",
    [
        ({"thumbnails": [{"url": "a"}, {"url": "b"}]}, "b"),
        ({"thumbnails": []}, None),
        ({}, None),
        (None, None),
    ],
)
def test_pick_thumbnail(source, expected):
    assert YTMusicResolver._pick_thumbnail(source) == expected


# --- _resolve_timeout ------------------------------------------

def test_timeout_default(mocker):
    resolver, client = make_resolver(mocker)
    assert resolver._resolve_timeout() == 120.0


def test_timeout_custom(mocker):
    resolver, client = make_resolver(
        mocker, config_values={"resolve_timeout": 60}
    )
    assert resolver._resolve_timeout() == 60.0


@pytest.mark.parametrize("value", ["garbage", 0, -5])
def test_timeout_invalid(mocker, value):
    resolver, client = make_resolver(
        mocker, config_values={"resolve_timeout": value}
    )
    with pytest.raises(ValueError):
        resolver._resolve_timeout()


# --- _call retry -----------------------------------------------

def test_call_retries_three_times(mocker):
    resolver, client = make_resolver(mocker)
    calls = {"n": 0}

    def flaky(browse_id):
        calls["n"] += 1
        if calls["n"] < 3:
            raise TimeoutError("boom")
        return {"tracks": [{"videoId": "vid00000001", "title": "A"}]}

    client.get_album.side_effect = flaky
    real = ytmusic_resolver.retry_call
    mocker.patch(
        "resolvers.ytmusic_resolver.retry_call",
        side_effect=lambda func: real(func, sleep=lambda _: None),
    )
    resolver._resolve_album("MPREb_x", DownloadMode.AUDIO, "mp3")
    assert client.get_album.call_count == 3


def test_call_does_not_retry_deterministic(mocker):
    resolver, client = make_resolver(mocker)
    client.get_album.side_effect = ValueError("not found")
    real = ytmusic_resolver.retry_call
    mocker.patch(
        "resolvers.ytmusic_resolver.retry_call",
        side_effect=lambda func: real(func, sleep=lambda _: None),
    )
    with pytest.raises(ValueError):
        resolver._call(client.get_album, "MPREb_x")
    assert client.get_album.call_count == 1


def test_resolve_concurrency_is_constant(mocker):
    resolver, _ = make_resolver(mocker)
    assert resolver._resolve_concurrency() == 4


@pytest.mark.parametrize(
    "values,expected",
    [
        ({}, 3600.0),
        ({"cache_memory_ttl_minutes": 30}, 1800.0),
        ({"cache_memory_ttl_minutes": 0}, 0.0),
        ({"cache_memory_ttl_minutes": -5}, 0.0),
        ({"cache_memory_ttl_minutes": "bad"}, 3600.0),
    ],
)
def test_cache_ttl_seconds(mocker, values, expected):
    resolver, _ = make_resolver(mocker, config_values=values)
    assert resolver._cache_ttl_seconds() == expected


class _NullDisk:
    namespace = "null"
    ttl_seconds = None

    def get(self, key):
        return None

    def set(self, key, value):
        return None


def test_cached_zero_ttl_does_not_cache(mocker):
    resolver, _ = make_resolver(
        mocker, config_values={"cache_memory_ttl_minutes": 0}
    )
    cache = {}
    disk = _NullDisk()
    calls = {"n": 0}

    def loader():
        calls["n"] += 1
        return calls["n"]

    assert resolver._cached(cache, disk, "k", loader) == 1
    assert resolver._cached(cache, disk, "k", loader) == 2
    assert cache == {}


def test_album_cache_hit(mocker):
    resolver, client = make_resolver(mocker)
    client.get_album.return_value = make_album()
    resolver._resolve_album(
        "MPREb_x", DownloadMode.AUDIO, "mp3"
    )
    resolver._resolve_album(
        "MPREb_x", DownloadMode.AUDIO, "mp3"
    )
    assert client.get_album.call_count == 1


def test_catalog_cache_hit(mocker):
    resolver, client = make_resolver(mocker)
    resolver._resolve_channel_id = mocker.Mock(
        return_value="UCxyz"
    )
    resolver._resolve_album = mocker.Mock(return_value="GRP")
    catalog_mock = mocker.patch(
        "resolvers.ytmusic_resolver.get_artist_catalog",
        return_value={
            "albums": {"items": ["MPREb_a"]},
            "singles": {"items": []},
        },
    )
    resolver._resolve_artist(
        "@handle", "url", DownloadMode.AUDIO, "mp3"
    )
    resolver._resolve_artist(
        "@handle", "url", DownloadMode.AUDIO, "mp3"
    )
    catalog_mock.assert_called_once()


def test_resolve_artist_preserves_order(mocker):
    resolver, client = make_resolver(mocker)
    resolver._resolve_channel_id = mocker.Mock(
        return_value="UCxyz"
    )

    def _resolve_album(browse_id, *args, **kwargs):
        return f"G-{browse_id}"

    resolver._resolve_album = mocker.Mock(
        side_effect=_resolve_album
    )
    mocker.patch(
        "resolvers.ytmusic_resolver.get_artist_catalog",
        return_value={
            "albums": {"items": ["a", "b", "c"]},
            "singles": {"items": []},
        },
    )
    groups = resolver._resolve_artist(
        "@handle", "url", DownloadMode.AUDIO, "mp3"
    )
    assert groups == ["G-a", "G-b", "G-c"]


# --- _resolve_channel_id InnerTube fast path -------------------

HTML_UC = "UCabc1234567890123456789"


def _html_get(mocker, html):
    response = mocker.Mock()
    response.text = html
    response.raise_for_status.return_value = None
    get = mocker.patch(
        "resolvers.ytmusic_resolver.requests.get"
    )
    get.return_value = response
    return get


def test_resolve_channel_id_handle_via_html_canonical(mocker):
    resolver, _ = make_resolver(mocker)
    run = mocker.patch(
        "resolvers.ytmusic_resolver.subprocess.run"
    )
    _html_get(
        mocker,
        "ytInitialData"
        '<link rel="canonical" href="'
        "https://www.youtube.com/channel/"
        f'{HTML_UC}">',
    )
    url = "https://music.youtube.com/@handle"
    assert resolver._resolve_channel_id("@handle", url) == HTML_UC
    run.assert_not_called()
    assert resolver._channel_id_cache[url] == HTML_UC


def test_resolve_channel_id_handle_via_html_og_url(mocker):
    resolver, _ = make_resolver(mocker)
    run = mocker.patch(
        "resolvers.ytmusic_resolver.subprocess.run"
    )
    _html_get(
        mocker,
        "ytInitialData"
        '<meta property="og:url" content="'
        "https://www.youtube.com/channel/"
        f'{HTML_UC}">',
    )
    assert resolver._resolve_channel_id("@handle", "u") == HTML_UC
    run.assert_not_called()


def test_resolve_channel_id_handle_via_html_channel_id_json(
    mocker,
):
    resolver, _ = make_resolver(mocker)
    run = mocker.patch(
        "resolvers.ytmusic_resolver.subprocess.run"
    )
    _html_get(
        mocker, f'ytInitialData "channelId":"{HTML_UC}"'
    )
    assert resolver._resolve_channel_id("@handle", "u") == HTML_UC
    run.assert_not_called()


def test_resolve_channel_id_handle_html_network_error_falls_back(
    mocker,
):
    resolver, _ = make_resolver(mocker)
    run = mocker.patch(
        "resolvers.ytmusic_resolver.subprocess.run"
    )
    run.return_value.stdout = json.dumps(
        {"channel_id": "UCxyz"}
    )
    get = mocker.patch(
        "resolvers.ytmusic_resolver.requests.get"
    )
    get.side_effect = RuntimeError("boom")
    assert resolver._resolve_channel_id("@handle", "u") == "UCxyz"
    run.assert_called_once()


def test_resolve_channel_id_handle_html_no_match_falls_back(
    mocker,
):
    resolver, _ = make_resolver(mocker)
    run = mocker.patch(
        "resolvers.ytmusic_resolver.subprocess.run"
    )
    run.return_value.stdout = json.dumps(
        {"channel_id": "UCxyz"}
    )
    _html_get(mocker, "<html></html>")
    assert resolver._resolve_channel_id("@handle", "u") == "UCxyz"
    run.assert_called_once()


def test_resolve_channel_id_handle_html_caches(mocker):
    resolver, _ = make_resolver(mocker)
    get = _html_get(
        mocker, f'ytInitialData "channelId":"{HTML_UC}"'
    )
    url = "https://music.youtube.com/@handle"
    resolver._resolve_channel_id("@handle", url)
    resolver._resolve_channel_id("@handle", url)
    get.assert_called_once()
    assert resolver._channel_id_cache[url] == HTML_UC


def test_resolve_channel_id_mpaduc_derives_artist_browse_id(
    mocker,
    _mock_html_fetch,
):
    resolver, _ = make_resolver(mocker)
    run = mocker.patch(
        "resolvers.ytmusic_resolver.subprocess.run"
    )
    url = (
        "https://music.youtube.com/browse/"
        "MPADUCowh5WX6b70SpXxZvfMQE7Q"
    )
    result = resolver._resolve_channel_id(
        "MPADUCowh5WX6b70SpXxZvfMQE7Q", url
    )
    assert result == "UCowh5WX6b70SpXxZvfMQE7Q"
    assert (
        resolver._channel_id_cache[url]
        == "UCowh5WX6b70SpXxZvfMQE7Q"
    )
    run.assert_not_called()
    _mock_html_fetch.assert_not_called()


def test_resolve_channel_id_mpaduc_short_token_falls_back(
    mocker,
    _mock_html_fetch,
):
    resolver, _ = make_resolver(mocker)
    run = mocker.patch(
        "resolvers.ytmusic_resolver.subprocess.run"
    )
    run.return_value.stdout = json.dumps(
        {"channel_id": "UCxyz"}
    )
    url = "https://music.youtube.com/browse/MPADUCxyz"
    assert resolver._resolve_channel_id("MPADUCxyz", url) == "UCxyz"
    _mock_html_fetch.assert_not_called()
    run.assert_called_once()


def test_resolve_channel_id_html_user_agent(mocker):
    resolver, _ = make_resolver(mocker)
    get = _html_get(
        mocker, f'ytInitialData "channelId":"{HTML_UC}"'
    )
    resolver._resolve_channel_id("@handle", "u")
    headers = get.call_args.kwargs["headers"]
    assert "Mozilla" in headers["User-Agent"]
    assert "CONSENT=PENDING+987" in headers["Cookie"]
    assert "SOCS=CAI" in headers["Cookie"]
    assert get.call_args.kwargs["timeout"] == 10


def test_resolve_channel_id_uc_returns_immediately(
    mocker,
    _mock_html_fetch,
):
    resolver, _ = make_resolver(mocker)
    run = mocker.patch(
        "resolvers.ytmusic_resolver.subprocess.run"
    )
    assert resolver._resolve_channel_id("UCabc", "u") == "UCabc"
    _mock_html_fetch.assert_not_called()
    run.assert_not_called()


def test_resolve_channel_id_html_sets_consent_cookie(mocker):
    resolver, _ = make_resolver(mocker)
    get = _html_get(
        mocker, f'ytInitialData "channelId":"{HTML_UC}"'
    )
    resolver._resolve_channel_id("@handle", "u")
    headers = get.call_args.kwargs["headers"]
    assert "CONSENT=" in headers["Cookie"]
    url = get.call_args.args[0]
    assert "?hl=en" in url


def test_resolve_channel_id_html_consent_page_returns_none(mocker):
    _html_get(
        mocker,
        "<html><body><h1>Before you continue to "
        "YouTube</h1><div>We use cookies and data to</div>"
        "<div>Reject all</div></body></html>",
    )
    assert (
        ytmusic_resolver._resolve_channel_id_via_html("@handle")
        is None
    )


def test_resolve_channel_id_html_consent_shell_falls_back(
    mocker,
):
    resolver, _ = make_resolver(mocker)
    run = mocker.patch(
        "resolvers.ytmusic_resolver.subprocess.run"
    )
    run.return_value.stdout = json.dumps(
        {"channel_id": "UCxyz"}
    )
    _html_get(
        mocker,
        "<html><body>Before you continue to "
        "YouTube</body></html>",
    )
    mock_logger = mocker.patch(
        "resolvers.ytmusic_resolver.logger"
    )
    assert (
        resolver._resolve_channel_id("@handle", "u")
        == "UCxyz"
    )
    run.assert_called_once()
    warnings = [
        str(call.args[0])
        for call in mock_logger.warning.call_args_list
    ]
    assert any(
        "consent shell" in msg for msg in warnings
    )


def test_resolve_channel_id_html_cookie_values(mocker):
    get = _html_get(
        mocker, f'ytInitialData "channelId":"{HTML_UC}"'
    )
    ytmusic_resolver._resolve_channel_id_via_html("@handle")
    headers = get.call_args.kwargs["headers"]
    assert headers["Cookie"] == (
        "CONSENT=PENDING+987; SOCS=CAI"
    )


# --- disk cache (L2) -----------------------------------------

def test_catalog_disk_cache_hit_skips_network(mocker, tmp_path):
    first, client = make_resolver(mocker, cache_base_dir=tmp_path)
    first._resolve_channel_id = mocker.Mock(return_value="UCdisk")
    first._resolve_album = mocker.Mock(return_value="GRP")
    catalog_mock = mocker.patch(
        "resolvers.ytmusic_resolver.get_artist_catalog",
        return_value={
            "albums": {"items": ["MPREb_a"]},
            "singles": {"items": []},
        },
    )
    first._resolve_artist(
        "@handle", "url", DownloadMode.AUDIO, "mp3"
    )

    second, _ = make_resolver(mocker, cache_base_dir=tmp_path)
    second._resolve_channel_id = mocker.Mock(return_value="UCdisk")
    second._resolve_album = mocker.Mock(return_value="GRP")
    second._resolve_artist(
        "@handle", "url", DownloadMode.AUDIO, "mp3"
    )

    catalog_mock.assert_called_once()


def test_album_disk_cache_hit_skips_network(mocker, tmp_path):
    first, client = make_resolver(mocker, cache_base_dir=tmp_path)
    client.get_album.return_value = make_album()
    first._resolve_album("MPREb_x", DownloadMode.AUDIO, "mp3")

    second, client2 = make_resolver(
        mocker, cache_base_dir=tmp_path
    )
    second._resolve_album("MPREb_x", DownloadMode.AUDIO, "mp3")

    client2.get_album.assert_not_called()


def test_channel_id_disk_cache_persists_across_instances(
    mocker, tmp_path
):
    url = "https://music.youtube.com/@handle"
    first, _ = make_resolver(mocker, cache_base_dir=tmp_path)
    html = _html_get(
        mocker, f'ytInitialData "channelId":"{HTML_UC}"'
    )
    assert first._resolve_channel_id("@handle", url) == HTML_UC

    run = mocker.patch(
        "resolvers.ytmusic_resolver.subprocess.run"
    )
    second, _ = make_resolver(mocker, cache_base_dir=tmp_path)
    assert second._resolve_channel_id("@handle", url) == HTML_UC

    run.assert_not_called()
    html.assert_called_once()


def test_playlist_disk_cache_hit_skips_network(mocker, tmp_path):
    playlist = {
        "title": "Playlist",
        "author": "Artist",
        "tracks": [
            {"videoId": "vid00000001", "title": "Song"}
        ],
    }
    first, client = make_resolver(
        mocker, cache_base_dir=tmp_path
    )
    client.get_playlist.return_value = playlist
    first._resolve_playlist("PLabc", DownloadMode.AUDIO, "mp3")

    second, client2 = make_resolver(
        mocker, cache_base_dir=tmp_path
    )
    second._resolve_playlist("PLabc", DownloadMode.AUDIO, "mp3")
    client2.get_playlist.assert_not_called()


def test_olak_browse_id_cache_hit_skips_network(mocker):
    resolver, client = make_resolver(mocker)
    client.get_album_browse_id.return_value = "MPREb_resolved"
    resolver._resolve_album = mocker.Mock(return_value="GRP")
    url = "https://music.youtube.com/playlist?list=OLAK5uy_abc"
    resolver.resolve(url, DownloadMode.AUDIO, "mp3")
    resolver.resolve(url, DownloadMode.AUDIO, "mp3")
    client.get_album_browse_id.assert_called_once_with(
        "OLAK5uy_abc"
    )


def test_enrich_video_cache_hit_skips_network(mocker):
    resolver, client = make_resolver(mocker)
    client.get_song.return_value = {
        "album": {"year": "2021", "name": "Album"}
    }
    url = "https://music.youtube.com/watch?v=abc12345678"
    first = resolver.enrich_video(url)
    second = resolver.enrich_video(url)
    assert first == second == {"year": 2021, "album": "Album"}
    client.get_song.assert_called_once_with("abc12345678")


# --- channelId logging symmetry --------------------------------

def test_resolve_channel_id_direct_logs(mocker, caplog):
    resolver, _ = make_resolver(mocker)
    caplog.set_level("INFO", logger="resolvers.ytmusic_resolver")
    assert resolver._resolve_channel_id("UCabc", "u") == "UCabc"
    assert "channelId direct: UCabc" in caplog.text


def test_resolve_channel_id_cache_hit_logs(mocker, caplog):
    resolver, _ = make_resolver(mocker)
    url = "https://music.youtube.com/@handle"
    resolver._channel_id_cache[url] = "UCxyz"
    html_fetch = mocker.patch(
        "resolvers.ytmusic_resolver._resolve_channel_id_via_html"
    )
    caplog.set_level("INFO", logger="resolvers.ytmusic_resolver")
    assert resolver._resolve_channel_id("@handle", url) == "UCxyz"
    assert f"channelId via cache: {url} -> UCxyz" in caplog.text
    html_fetch.assert_not_called()


def test_resolve_channel_id_ytdlp_result_logs(mocker, caplog):
    resolver, _ = make_resolver(mocker)
    run = mocker.patch("resolvers.ytmusic_resolver.subprocess.run")
    run.return_value.stdout = json.dumps({"channel_id": "UCzzz"})
    url = "https://music.youtube.com/@handle"
    caplog.set_level("INFO", logger="resolvers.ytmusic_resolver")
    assert resolver._resolve_channel_id("@handle", url) == "UCzzz"
    assert f"channelId via yt-dlp: {url} -> UCzzz" in caplog.text


def test_resolve_channel_id_html_logs(mocker, caplog):
    resolver, _ = make_resolver(mocker)
    run = mocker.patch("resolvers.ytmusic_resolver.subprocess.run")
    _html_get(mocker, f'ytInitialData "channelId":"{HTML_UC}"')
    caplog.set_level("INFO", logger="resolvers.ytmusic_resolver")
    assert resolver._resolve_channel_id("@handle", "u") == HTML_UC
    assert f"channelId via HTML: @handle -> {HTML_UC}" in caplog.text
    run.assert_not_called()


def test_cached_counts_hits_and_misses(mocker, caplog):
    resolver, _ = make_resolver(mocker)
    cache = {}
    disk = _NullDisk()
    caplog.set_level(
        "DEBUG", logger="resolvers.ytmusic_resolver"
    )

    resolver._cached(cache, disk, "k", lambda: 1)
    resolver._cached(cache, disk, "k", lambda: 2)

    assert resolver.cache_stats() == {
        "null": {"l1": 1, "l2": 0, "miss": 1}
    }
    assert "memory cache hit: null/k" in caplog.text
    assert "cache miss: null/k" in caplog.text


def test_cached_counts_disk_hit(mocker, tmp_path):
    resolver, _ = make_resolver(
        mocker, cache_base_dir=tmp_path
    )
    disk = DiskCache(tmp_path, "albums")
    disk.set("k", "v")
    cache = {}

    assert resolver._cached(
        cache, disk, "k", lambda: "new"
    ) == "v"
    assert resolver._cached(
        cache, disk, "k", lambda: "new"
    ) == "v"

    assert resolver.cache_stats() == {
        "albums": {"l1": 1, "l2": 1, "miss": 0}
    }


def test_cleanup_disk_caches_uses_configured_ttl(
    mocker, tmp_path
):
    albums = DiskCache(
        tmp_path, "albums", ttl_seconds=30 * 86400
    )
    albums.set("old", {"x": 1})
    albums_path = albums._path("old")
    payload = json.loads(
        albums_path.read_text(encoding="utf-8")
    )
    payload["ts"] = time.time() - 31 * 86400
    albums_path.write_text(
        json.dumps(payload), encoding="utf-8"
    )
    channel = DiskCache(
        tmp_path, "channel_ids", ttl_seconds=None
    )
    channel.set("state", {"u": "UC"})
    state_path = channel._path("state")
    payload = json.loads(
        state_path.read_text(encoding="utf-8")
    )
    payload["ts"] = time.time() - 40 * 86400
    state_path.write_text(
        json.dumps(payload), encoding="utf-8"
    )

    make_resolver(mocker, cache_base_dir=tmp_path)

    assert not albums_path.exists()
    assert state_path.exists()


def test_cached_evicts_oldest_l1_entry(mocker, monkeypatch):
    monkeypatch.setattr(
        "resolvers.ytmusic_resolver._L1_MAX_ENTRIES", 2
    )
    resolver, _ = make_resolver(mocker)
    cache = {}
    disk = _NullDisk()

    for key in ("a", "b", "c"):
        resolver._cached(
            cache, disk, key, lambda key=key: key
        )

    assert set(cache) == {"b", "c"}


def test_cached_trim_drops_expired_l1_entries(
    mocker, monkeypatch
):
    monkeypatch.setattr(
        "resolvers.ytmusic_resolver._L1_MAX_ENTRIES", 1
    )
    resolver, _ = make_resolver(mocker)
    cache = {"old": (time.monotonic() - 10_000, "stale")}
    disk = _NullDisk()

    resolver._cached(cache, disk, "new", lambda: "fresh")

    assert set(cache) == {"new"}


def test_disk_ttl_keys_split_playlists_and_songs(mocker):
    resolver, _ = make_resolver(
        mocker,
        config_values={
            "cache_album_metadata_ttl_days": 30,
            "cache_playlists_ttl_days": 1,
            "cache_songs_ttl_days": 7,
        },
    )
    assert resolver._albums_disk.ttl_seconds == 30 * 86400
    assert resolver._album_ids_disk.ttl_seconds == 30 * 86400
    assert resolver._playlists_disk.ttl_seconds == 1 * 86400
    assert resolver._songs_disk.ttl_seconds == 7 * 86400
    assert resolver._channel_ids_disk.ttl_seconds is None


def test_l1_ttl_clamped_to_namespace_ttl(mocker, tmp_path):
    resolver, _ = make_resolver(
        mocker, config_values={"cache_memory_ttl_minutes": 120}
    )
    cache = {"k": (time.monotonic() - 7000, "stale")}
    disk = DiskCache(tmp_path, "playlists", ttl_seconds=3600)

    result = resolver._cached(cache, disk, "k", lambda: "fresh")

    assert result == "fresh"


def test_disabled_namespace_skips_l1_and_disk(mocker, tmp_path):
    resolver, _ = make_resolver(mocker)
    cache = {}
    disk = DiskCache(tmp_path, "playlists", ttl_seconds=0)
    calls = {"n": 0}

    def loader():
        calls["n"] += 1
        return calls["n"]

    assert resolver._cached(cache, disk, "k", loader) == 1
    assert resolver._cached(cache, disk, "k", loader) == 2
    assert cache == {}
    assert not disk._path("k").exists()


def test_memory_ttl_zero_keeps_disk_cache(mocker, tmp_path):
    resolver, _ = make_resolver(
        mocker, config_values={"cache_memory_ttl_minutes": 0}
    )
    cache = {}
    disk = DiskCache(tmp_path, "albums", ttl_seconds=3600)

    assert resolver._cached(cache, disk, "k", lambda: "v") == "v"
    assert resolver._cached(cache, disk, "k", lambda: "new") == "v"
    assert cache == {}
    assert resolver.cache_stats()["albums"] == {
        "l1": 0,
        "l2": 1,
        "miss": 1,
    }


# --- release_filter on the artist branch ------------------------


def _artist_resolver(mocker, config_values=None):
    resolver, client = make_resolver(
        mocker, config_values=config_values
    )
    resolver._resolve_channel_id = mocker.Mock(return_value="UCxyz")
    mocker.patch(
        "resolvers.ytmusic_resolver.get_artist_catalog",
        return_value={
            "albums": {"items": ["MPREb_album"]},
            "singles": {"items": ["MPREb_ep", "MPREb_single"]},
        },
    )
    types = {
        "MPREb_album": "Album",
        "MPREb_ep": "EP",
        "MPREb_single": "Single",
    }
    client.get_album.side_effect = lambda browse_id: make_album(
        title=browse_id, type=types[browse_id]
    )
    return resolver


def test_artist_without_filter_keeps_all_types(mocker):
    resolver = _artist_resolver(mocker)
    groups = resolver._resolve_artist(
        "@handle", "url", DownloadMode.AUDIO, "mp3"
    )
    assert [group.type for group in groups] == [
        ReleaseType.ALBUM,
        ReleaseType.EP,
        ReleaseType.SINGLE,
    ]


def test_artist_filter_keeps_only_albums(mocker):
    resolver = _artist_resolver(mocker)
    groups = resolver._resolve_artist(
        "@handle", "url", DownloadMode.AUDIO, "mp3",
        release_filter="album",
    )
    assert [group.type for group in groups] == [ReleaseType.ALBUM]


def test_artist_filter_keeps_only_eps(mocker):
    resolver = _artist_resolver(mocker)
    groups = resolver._resolve_artist(
        "@handle", "url", DownloadMode.AUDIO, "mp3",
        release_filter="ep",
    )
    assert [group.type for group in groups] == [ReleaseType.EP]


def test_artist_filter_keeps_only_singles(mocker):
    resolver = _artist_resolver(mocker)
    groups = resolver._resolve_artist(
        "@handle", "url", DownloadMode.AUDIO, "mp3",
        release_filter="single",
    )
    assert [group.type for group in groups] == [ReleaseType.SINGLE]


def test_artist_filter_still_resolves_every_release(mocker):
    resolver = _artist_resolver(mocker)
    resolver._resolve_artist(
        "@handle", "url", DownloadMode.AUDIO, "mp3",
        release_filter="single",
    )
    assert resolver.client.get_album.call_count == 3


def test_release_filter_ignored_for_single_release_url(mocker, caplog):
    resolver, client = make_resolver(mocker)
    client.get_album.return_value = make_album(type="Single")
    with caplog.at_level("INFO", logger="resolvers.ytmusic_resolver"):
        groups = resolver.resolve(
            "https://music.youtube.com/browse/MPREb_x",
            DownloadMode.AUDIO,
            "mp3",
            release_filter="album",
        )
    assert [group.type for group in groups] == [ReleaseType.SINGLE]
    assert "release filter ignored" in caplog.text
