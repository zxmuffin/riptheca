"""Tests for resolvers.router."""

from __future__ import annotations

import pytest

from core.interfaces import IResolver
from core.models import DownloadJob, DownloadMode, ReleaseGroup, ReleaseType
from resolvers.router import Router


def make_group(year=None, album=None):
    job = DownloadJob(
        url="https://www.youtube.com/watch?v=abc",
        mode=DownloadMode.AUDIO,
        title="Song",
        year=year,
        album=album,
    )
    return ReleaseGroup(
        type=ReleaseType.SINGLE, title="Song", artist="Artist", jobs=[job]
    )


def make_router(mocker):
    ytmusic = mocker.Mock(spec=IResolver)
    ytdlp = mocker.Mock(spec=IResolver)
    ytdlp.resolve.return_value = []
    router = Router(ytmusic, ytdlp)
    return router, ytmusic, ytdlp


def test_watch_url_uses_ytdlp(mocker):
    router, ytmusic, ytdlp = make_router(mocker)
    router.resolve(
        "https://www.youtube.com/watch?v=abc", DownloadMode.AUDIO, "mp3"
    )
    ytdlp.resolve.assert_called_once()
    ytmusic.resolve.assert_not_called()


def test_watch_with_album_list_uses_ytdlp(mocker):
    router, ytmusic, ytdlp = make_router(mocker)
    router.resolve(
        "https://www.youtube.com/watch?v=abc&list=OLAK5uy_xyz",
        DownloadMode.VIDEO,
        "1080p",
    )
    ytdlp.resolve.assert_called_once()
    ytmusic.resolve.assert_not_called()


@pytest.mark.parametrize(
    "url",
    [
        "https://music.youtube.com/browse/MPREb_xyz",
        "https://music.youtube.com/playlist?list=OLAK5uy_xyz",
        "https://music.youtube.com/browse/MPADUC_xyz",
        "https://music.youtube.com/@handle",
        "https://music.youtube.com/channel/UCabc",
    ],
)
def test_music_urls_use_ytmusic(mocker, url):
    router, ytmusic, ytdlp = make_router(mocker)
    router.resolve(url, DownloadMode.AUDIO, "mp3")
    ytmusic.resolve.assert_called_once()
    ytdlp.resolve.assert_not_called()


def test_playlist_uses_ytdlp_without_enrich(mocker):
    router, ytmusic, ytdlp = make_router(mocker)
    ytdlp.resolve.return_value = [make_group()]
    router.resolve(
        "https://www.youtube.com/playlist?list=PLxyz", DownloadMode.AUDIO, "mp3"
    )
    ytdlp.resolve.assert_called_once()
    ytmusic.enrich_video.assert_not_called()


def test_music_playlist_uses_ytmusic(mocker):
    router, ytmusic, ytdlp = make_router(mocker)
    ytmusic.resolve.return_value = [make_group()]
    result = router.resolve(
        "https://music.youtube.com/playlist?list=PLabc123",
        DownloadMode.AUDIO,
        "opus",
    )
    ytmusic.resolve.assert_called_once()
    ytdlp.resolve.assert_not_called()
    assert len(result) == 1


def test_single_video_enriches(mocker):
    router, ytmusic, ytdlp = make_router(mocker)
    ytdlp.resolve.return_value = [make_group()]
    ytmusic.enrich_video.return_value = {"year": 2020, "album": "X"}
    result = router.resolve(
        "https://www.youtube.com/watch?v=abc", DownloadMode.AUDIO, "mp3"
    )
    assert result[0].jobs[0].year == 2020
    assert result[0].jobs[0].album == "X"
    ytmusic.enrich_video.assert_called_once()


def test_enrich_does_not_mutate_original(mocker):
    router, ytmusic, ytdlp = make_router(mocker)
    group = make_group()
    ytdlp.resolve.return_value = [group]
    ytmusic.enrich_video.return_value = {"year": 2020, "album": "X"}
    result = router.resolve(
        "https://www.youtube.com/watch?v=abc", DownloadMode.AUDIO, "mp3"
    )
    assert group.jobs[0].year is None
    assert group.jobs[0].album is None
    assert result[0] is not group


def test_enrich_empty_returns_original(mocker):
    router, ytmusic, ytdlp = make_router(mocker)
    group = make_group()
    ytdlp.resolve.return_value = [group]
    ytmusic.enrich_video.return_value = {}
    result = router.resolve(
        "https://www.youtube.com/watch?v=abc", DownloadMode.AUDIO, "mp3"
    )
    assert result[0] is group


def test_enrich_error_returns_original_and_logs(mocker):
    router, ytmusic, ytdlp = make_router(mocker)
    group = make_group()
    ytdlp.resolve.return_value = [group]
    ytmusic.enrich_video.side_effect = RuntimeError("boom")
    mock_logger = mocker.patch("resolvers.router.logger")
    result = router.resolve(
        "https://www.youtube.com/watch?v=abc", DownloadMode.AUDIO, "mp3"
    )
    assert result[0] is group
    mock_logger.warning.assert_called_once()


def test_non_watch_does_not_enrich(mocker):
    router, ytmusic, ytdlp = make_router(mocker)
    ytdlp.resolve.return_value = [make_group()]
    router.resolve(
        "https://www.youtube.com/playlist?list=PLxyz", DownloadMode.AUDIO, "mp3"
    )
    ytmusic.enrich_video.assert_not_called()


def test_empty_groups_no_enrich(mocker):
    router, ytmusic, ytdlp = make_router(mocker)
    ytdlp.resolve.return_value = []
    result = router.resolve(
        "https://www.youtube.com/watch?v=abc", DownloadMode.AUDIO, "mp3"
    )
    assert result == []
    ytmusic.enrich_video.assert_not_called()


@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://www.youtube.com/watch?v=abc", False),
        ("https://www.youtube.com/watch?v=abc&list=OLAK5uy_xyz", False),
        ("https://music.youtube.com/browse/MPREb_xyz", True),
        ("https://music.youtube.com/playlist?list=OLAK5uy_xyz", True),
        ("https://music.youtube.com/browse/MPADUC_xyz", True),
        ("https://music.youtube.com/@handle", True),
        ("https://music.youtube.com/channel/UCabc", True),
        ("https://www.youtube.com/playlist?list=PLxyz", False),
        ("https://music.youtube.com/playlist?list=PLabc123", True),
        ("https://music.youtube.com/watch?v=abc", False),
        ("https://www.youtube.com/@handle", False),
        ("https://www.youtube.com/channel/UCabc", False),
    ],
)
def test_is_ytmusic_url(url, expected):
    assert Router._is_ytmusic_url(url) is expected


def test_www_channel_pages_stay_on_ytdlp(mocker):
    router, ytmusic, ytdlp = make_router(mocker)
    ytdlp.resolve.return_value = [make_group()]
    for url in (
        "https://www.youtube.com/@MaphraMusic",
        "https://www.youtube.com/channel/UCabc",
    ):
        router.resolve(url, DownloadMode.VIDEO, "360p")
    assert ytdlp.resolve.call_count == 2
    ytmusic.resolve.assert_not_called()


# --- ytmusic -> ytdlp fallback ---------------------------------

def test_ytmusic_runtime_error_falls_back_to_ytdlp(mocker):
    router, ytmusic, ytdlp = make_router(mocker)
    ytmusic.resolve.side_effect = RuntimeError("boom")
    ytdlp.resolve.return_value = [make_group()]
    mock_logger = mocker.patch("resolvers.router.logger")
    result = router.resolve(
        "https://music.youtube.com/browse/MPREb_xyz",
        DownloadMode.AUDIO,
        "mp3",
    )
    ytdlp.resolve.assert_called_once()
    mock_logger.warning.assert_called_once()
    assert result[0].jobs[0].title == "Song"


def test_ytmusic_value_error_falls_back_to_ytdlp(mocker):
    router, ytmusic, ytdlp = make_router(mocker)
    ytmusic.resolve.side_effect = ValueError("bad")
    ytdlp.resolve.return_value = [make_group()]
    mock_logger = mocker.patch("resolvers.router.logger")
    result = router.resolve(
        "https://music.youtube.com/browse/MPREb_xyz",
        DownloadMode.AUDIO,
        "mp3",
    )
    ytdlp.resolve.assert_called_once()
    mock_logger.warning.assert_called_once()
    assert result[0].jobs[0].title == "Song"


def test_ytmusic_generic_error_propagates(mocker):
    router, ytmusic, ytdlp = make_router(mocker)
    ytmusic.resolve.side_effect = KeyError("boom")
    with pytest.raises(KeyError):
        router.resolve(
            "https://music.youtube.com/browse/MPREb_xyz",
            DownloadMode.AUDIO,
            "mp3",
        )
    ytdlp.resolve.assert_not_called()


def test_ytmusic_success_does_not_call_ytdlp(mocker):
    router, ytmusic, ytdlp = make_router(mocker)
    ytmusic.resolve.return_value = [make_group()]
    result = router.resolve(
        "https://music.youtube.com/browse/MPREb_xyz",
        DownloadMode.AUDIO,
        "mp3",
    )
    ytmusic.resolve.assert_called_once()
    ytdlp.resolve.assert_not_called()
    assert len(result) == 1


def test_fallback_enriches_watch_url(mocker):
    router, ytmusic, ytdlp = make_router(mocker)
    ytmusic.resolve.side_effect = RuntimeError("boom")
    ytdlp.resolve.return_value = [make_group()]
    ytmusic.enrich_video.return_value = {"year": 2021, "album": "X"}
    mocker.patch.object(router, "_is_ytmusic_url", return_value=True)
    result = router.resolve(
        "https://www.youtube.com/watch?v=abc",
        DownloadMode.AUDIO,
        "mp3",
    )
    ytmusic.enrich_video.assert_called_once()
    assert result[0].jobs[0].year == 2021


# --- artist pages: no ytdlp fallback ---------------------------

@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://music.youtube.com/@handle", True),
        ("https://music.youtube.com/channel/UCabc", True),
        ("https://music.youtube.com/browse/MPADUC_xyz", True),
        ("https://music.youtube.com/browse/MPREb_xyz", False),
        (
            "https://music.youtube.com/playlist?list=OLAK5uy_xyz",
            False,
        ),
        ("https://www.youtube.com/@handle", False),
        ("https://www.youtube.com/channel/UCabc", False),
        ("https://www.youtube.com/watch?v=abc", False),
    ],
)
def test_is_artist_page(url, expected):
    assert Router._is_artist_page(url) is expected


def test_router_no_fallback_for_artist_page(mocker):
    router, ytmusic, ytdlp = make_router(mocker)
    ytmusic.resolve.side_effect = ValueError("channelId failed")
    mock_logger = mocker.patch("resolvers.router.logger")
    with pytest.raises(ValueError, match="channelId failed"):
        router.resolve(
            "https://music.youtube.com/@handle",
            DownloadMode.AUDIO,
            "mp3",
        )
    ytdlp.resolve.assert_not_called()
    mock_logger.error.assert_called_once()
    mock_logger.warning.assert_not_called()


def test_router_fallback_for_album(mocker):
    router, ytmusic, ytdlp = make_router(mocker)
    ytmusic.resolve.side_effect = ValueError("bad")
    ytdlp.resolve.return_value = [make_group()]
    result = router.resolve(
        "https://music.youtube.com/browse/MPREb_xyz",
        DownloadMode.AUDIO,
        "mp3",
    )
    ytdlp.resolve.assert_called_once()
    assert result[0].jobs[0].title == "Song"


def test_router_no_fallback_for_channel_page(mocker):
    router, ytmusic, ytdlp = make_router(mocker)
    ytmusic.resolve.side_effect = RuntimeError("boom")
    mock_logger = mocker.patch("resolvers.router.logger")
    with pytest.raises(RuntimeError):
        router.resolve(
            "https://music.youtube.com/channel/UCxyz",
            DownloadMode.AUDIO,
            "mp3",
        )
    ytdlp.resolve.assert_not_called()
    mock_logger.error.assert_called_once()


def test_router_no_fallback_for_mpaduc(mocker):
    router, ytmusic, ytdlp = make_router(mocker)
    ytmusic.resolve.side_effect = ValueError("no channel id")
    mocker.patch("resolvers.router.logger")
    with pytest.raises(ValueError, match="no channel id"):
        router.resolve(
            "https://music.youtube.com/browse/MPADUCxyz",
            DownloadMode.AUDIO,
            "mp3",
        )
    ytdlp.resolve.assert_not_called()


def _make_cached_router(mocker, tmp_path):
    ytmusic = mocker.Mock(spec=IResolver)
    ytdlp = mocker.Mock(spec=IResolver)
    ytdlp.resolve.return_value = [make_group()]
    ytmusic.enrich_video.return_value = {}
    router = Router(
        ytmusic,
        ytdlp,
        cache_dir=tmp_path,
        cache_ttl_seconds=60,
    )
    return router, ytmusic, ytdlp


def test_resolve_cache_hit_skips_resolver(mocker, tmp_path):
    router, _, ytdlp = _make_cached_router(mocker, tmp_path)
    url = "https://www.youtube.com/watch?v=abc"
    first = router.resolve(url, DownloadMode.AUDIO, "mp3")
    second = router.resolve(url, DownloadMode.AUDIO, "mp3")
    ytdlp.resolve.assert_called_once()
    assert [j.title for g in second for j in g.jobs] == ["Song"]
    assert first[0].jobs[0].url == second[0].jobs[0].url


def test_resolve_cache_key_includes_arguments(mocker, tmp_path):
    router, _, ytdlp = _make_cached_router(mocker, tmp_path)
    url = "https://www.youtube.com/watch?v=abc"
    router.resolve(url, DownloadMode.AUDIO, "mp3")
    router.resolve(url, DownloadMode.AUDIO, "opus")
    router.resolve(
        url, DownloadMode.AUDIO, "mp3", video_sort="res,br"
    )
    router.resolve(
        url, DownloadMode.AUDIO, "mp3",
        context_artist="Artist",
    )
    router.resolve(
        url, DownloadMode.AUDIO, "mp3",
        release_filter="ep",
    )
    assert ytdlp.resolve.call_count == 5


def test_resolve_cache_disk_survives_router_instances(
    mocker, tmp_path,
):
    url = "https://www.youtube.com/watch?v=abc"
    first, _, _ = _make_cached_router(mocker, tmp_path)
    first.resolve(url, DownloadMode.AUDIO, "mp3")
    second, _, ytdlp2 = _make_cached_router(mocker, tmp_path)
    second.resolve(url, DownloadMode.AUDIO, "mp3")
    ytdlp2.resolve.assert_not_called()


def test_resolve_cache_skips_empty_results(mocker, tmp_path):
    router, ytmusic, ytdlp = _make_cached_router(
        mocker, tmp_path
    )
    ytdlp.resolve.return_value = []
    url = "https://www.youtube.com/watch?v=abc"
    router.resolve(url, DownloadMode.AUDIO, "mp3")
    router.resolve(url, DownloadMode.AUDIO, "mp3")
    assert ytdlp.resolve.call_count == 2
    ytmusic.enrich_video.assert_not_called()


def test_router_cleans_resolve_cache_on_start(mocker, tmp_path):
    cleanup = mocker.patch("resolvers.router.DiskCache.cleanup")
    _make_cached_router(mocker, tmp_path)
    cleanup.assert_called_once_with()


def test_router_cleanup_failure_is_non_fatal(mocker, tmp_path):
    mocker.patch(
        "resolvers.router.DiskCache.cleanup",
        side_effect=OSError("locked"),
    )
    router, _, _ = _make_cached_router(mocker, tmp_path)
    assert router._disk is not None


def test_resolve_memo_capped(mocker, tmp_path, monkeypatch):
    monkeypatch.setattr("resolvers.router._MEMO_MAX_ENTRIES", 2)
    router, _, _ = _make_cached_router(mocker, tmp_path)
    for index in range(3):
        url = f"https://www.youtube.com/watch?v={index:011d}"
        router.resolve(url, DownloadMode.AUDIO, "mp3")
    assert len(router._memo) == 2


def test_resolve_cache_disabled_when_ttl_zero(mocker, tmp_path):
    ytmusic = mocker.Mock(spec=IResolver)
    ytdlp = mocker.Mock(spec=IResolver)
    ytdlp.resolve.return_value = [make_group()]
    ytmusic.enrich_video.return_value = {}
    router = Router(
        ytmusic,
        ytdlp,
        cache_dir=tmp_path,
        cache_ttl_seconds=0,
    )
    url = "https://www.youtube.com/watch?v=abc"
    router.resolve(url, DownloadMode.AUDIO, "mp3")
    router.resolve(url, DownloadMode.AUDIO, "mp3")
    assert ytdlp.resolve.call_count == 2
    assert router._disk is None
    assert router._memo == {}
