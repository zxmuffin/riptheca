"""Tests for the YT Music playlist path of resolvers.ytmusic_resolver."""

from __future__ import annotations

import tempfile

import pytest

from core.interfaces import IConfig
from core.models import DownloadMode, ReleaseType
from resolvers.ytmusic_resolver import YTMusicResolver


@pytest.fixture(autouse=True)
def _mock_html_fetch(mocker):
    """Keep @handle resolution off the network."""
    response = mocker.Mock()
    response.text = ""
    response.raise_for_status.return_value = None
    get = mocker.patch("resolvers.ytmusic_resolver.requests.get")
    get.return_value = response
    return get


def make_resolver(mocker, config_values=None):
    client = mocker.Mock()
    if config_values is None:
        config = None
    else:
        config = mocker.Mock(spec=IConfig)
        config.get.side_effect = (
            lambda key, default=None: config_values.get(key, default)
        )
    resolver = YTMusicResolver(
        client,
        config=config,
        cache_base_dir=tempfile.mkdtemp(prefix="riptheca-cache-"),
    )
    return resolver, client


def make_playlist(**overrides):
    playlist = {
        "title": "Brazilian Phonk (slowed)",
        "author": {"name": "Phonk Channel"},
        "tracks": [
            {
                "videoId": "vid00000001",
                "title": "HEAVENLY JUMPSTYLE (Ultra Slowed)",
                "artists": [{"name": "Innxcence"}, {"name": "TWXNY"}],
                "videoType": "MUSIC_VIDEO_TYPE_UGC",
            }
        ],
        "thumbnails": [{"url": "small"}, {"url": "big"}],
    }
    playlist.update(overrides)
    return playlist


def test_extract_playlist_reads_list_param():
    url = "https://music.youtube.com/playlist?list=PLabc123_-x"
    assert YTMusicResolver._extract_playlist(url) == "PLabc123_-x"


def test_extract_playlist_ignores_watch_url():
    url = "https://music.youtube.com/watch?v=vid00000001"
    assert YTMusicResolver._extract_playlist(url) is None


def test_extract_playlist_accepts_radio_id():
    # ytmusicapi resolves RD ids to music-level titles; a rejected id
    # raises ValueError and Router falls back to the flat yt-dlp listing.
    url = "https://music.youtube.com/playlist?list=RDCLAK5uy_n38QBvlkETFzw"
    assert YTMusicResolver._extract_playlist(url) == (
        "RDCLAK5uy_n38QBvlkETFzw"
    )


def test_resolve_dispatches_music_playlist(mocker):
    resolver, _client = make_resolver(mocker)
    resolver._resolve_playlist = mocker.Mock(return_value="GRP")
    result = resolver.resolve(
        "https://music.youtube.com/playlist?list=PLabc",
        DownloadMode.AUDIO,
        "opus",
    )
    assert result == ["GRP"]
    resolver._resolve_playlist.assert_called_once()


def test_resolve_playlist_builds_music_metadata(mocker):
    resolver, client = make_resolver(
        mocker, {"filenames_clean_music_titles": True}
    )
    client.get_playlist.return_value = make_playlist()
    group = resolver._resolve_playlist(
        "PLabc", DownloadMode.AUDIO, "opus"
    )
    assert group.type == ReleaseType.VARIOUS
    assert group.title == "Brazilian Phonk (slowed)"
    assert group.artist == "Phonk Channel"
    assert len(group.jobs) == 1
    job = group.jobs[0]
    assert job.title == "HEAVENLY JUMPSTYLE (Ultra Slowed)"
    assert job.artist == "Innxcence/TWXNY"
    assert job.artists == ["Innxcence", "TWXNY"]
    assert job.album == "Brazilian Phonk (slowed)"
    assert job.album_artist == "Phonk Channel"
    assert job.track_number == 1
    assert job.url == "https://music.youtube.com/watch?v=vid00000001"


def test_resolve_playlist_uses_index_when_track_number_missing(mocker):
    resolver, client = make_resolver(mocker)
    playlist = make_playlist()
    playlist["tracks"].append(
        {
            "videoId": "vid00000002",
            "title": "Second",
            "artists": [{"name": "Someone"}],
        }
    )
    client.get_playlist.return_value = playlist
    group = resolver._resolve_playlist(
        "PLabc", DownloadMode.AUDIO, "opus"
    )
    assert group.jobs[1].track_number == 2


def test_resolve_playlist_rejects_empty(mocker):
    resolver, client = make_resolver(mocker)
    client.get_playlist.return_value = {"title": "Empty", "tracks": []}
    with pytest.raises(ValueError):
        resolver._resolve_playlist(
            "PLabc", DownloadMode.AUDIO, "opus"
        )


def _playlist_with(count):
    tracks = [
        {
            "videoId": f"vid{i:08d}",
            "title": f"Track {i}",
            "artists": [{"name": "Someone"}],
        }
        for i in range(count)
    ]
    return make_playlist(tracks=tracks)


def test_dynamic_playlist_is_capped(mocker, caplog):
    resolver, client = make_resolver(
        mocker, {"playlist_max_tracks": 2}
    )
    client.get_playlist.return_value = _playlist_with(5)
    with caplog.at_level("WARNING"):
        group = resolver._resolve_playlist(
            "RDCLAK5uy_abc", DownloadMode.AUDIO, "opus"
        )
    assert len(group.jobs) == 2
    client.get_playlist.assert_called_once_with(
        "RDCLAK5uy_abc", limit=2
    )
    assert any(
        "dynamic playlist" in record.message.lower()
        for record in caplog.records
    )


def test_static_playlist_is_not_capped(mocker):
    resolver, client = make_resolver(
        mocker, {"playlist_max_tracks": 2}
    )
    client.get_playlist.return_value = _playlist_with(5)
    group = resolver._resolve_playlist(
        "PLabc", DownloadMode.AUDIO, "opus"
    )
    assert len(group.jobs) == 5
    client.get_playlist.assert_called_once_with("PLabc")


def test_zero_limit_disables_dynamic_cap(mocker):
    resolver, client = make_resolver(
        mocker, {"playlist_max_tracks": 0}
    )
    client.get_playlist.return_value = _playlist_with(5)
    group = resolver._resolve_playlist(
        "RDCLAK5uy_abc", DownloadMode.AUDIO, "opus"
    )
    assert len(group.jobs) == 5
    client.get_playlist.assert_called_once_with(
        "RDCLAK5uy_abc"
    )


def test_invalid_limit_raises_before_fetch(mocker):
    resolver, client = make_resolver(
        mocker, {"playlist_max_tracks": "garbage"}
    )
    with pytest.raises(ValueError, match="playlist_max_tracks"):
        resolver._resolve_playlist(
            "RDCLAK5uy_abc", DownloadMode.AUDIO, "opus"
        )
    client.get_playlist.assert_not_called()
