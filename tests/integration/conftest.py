"""Fixtures wiring the real Riptheca pipeline with mocked outer boundaries."""

from __future__ import annotations

from unittest.mock import MagicMock, Mock

import pytest

from downloader.ytdlp_downloader import YTDLPDownloader
from infra.binaries import binary_name
from infra.config import ConfigManager
from infra.progress import NullReporter
from postprocessing.metadata_injector import MetadataInjector
from postprocessing.post_processor import PostProcessor
from postprocessing.thumbnail_manager import ThumbnailManager
from resolvers.router import Router
from resolvers.ytdlp_resolver import YTDLPResolver
from resolvers.ytmusic_resolver import YTMusicResolver
from server.app import RipthecaServer
from sorter.sorter import Sorter

from tests.integration.helpers import fake_png_bytes


@pytest.fixture
def tmp_dirs(tmp_path):
    download = tmp_path / "downloads"
    download.mkdir()
    cache = tmp_path / "cache"
    cache.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("yt-dlp", "ffmpeg", "ffprobe"):
        (bin_dir / binary_name(name)).write_text("")
    return {
        "download": str(download),
        "cache": str(cache),
        "bin_dir": str(bin_dir),
        "tmp": tmp_path,
    }


@pytest.fixture
def config(tmp_dirs):
    manager = ConfigManager(
        config_dict={
            "download_folder": tmp_dirs["download"],
            "debug": False,
            # Keep the transient-failure backoff out of the test wall
            # clock: the default 8s matches wait_for_task's 8s budget.
            "job_retry_sleep_seconds": 0,
        },
        path=tmp_dirs["tmp"] / "config.cfg",
    )
    manager.set("debug", False)
    return manager


@pytest.fixture
def pipeline(config, tmp_dirs, mocker):
    ytmusic_client = Mock()
    ytdlp_resolver = YTDLPResolver(bin_dir=tmp_dirs["bin_dir"], config=config)
    ytmusic_resolver = YTMusicResolver(
        client=ytmusic_client,
        config=config,
        bin_dir=tmp_dirs["bin_dir"],
        cache_base_dir=tmp_dirs["tmp"] / "disk_cache",
    )
    resolver = Router(
        ytmusic_resolver=ytmusic_resolver, ytdlp_resolver=ytdlp_resolver
    )
    sorter = Sorter(config)
    downloader = YTDLPDownloader(
        bin_dir=tmp_dirs["bin_dir"],
        config=config,
        sleep_fn=lambda _x: None,
        integrity_index_path=str(
            tmp_dirs["tmp"] / "integrity_index.json"
        ),
    )
    # The inline integrity check would run real ffprobe/ffmpeg over the
    # faked media bytes and placeholder binaries: stub it out.
    mocker.patch("infra.integrity.check_file", return_value=[])
    injector = MetadataInjector()
    thumbnails = ThumbnailManager(config, cache_dir=tmp_dirs["cache"])
    post_processor = PostProcessor(
        injector=injector, thumbnails=thumbnails, config=config
    )
    server = RipthecaServer(
        resolver=resolver,
        downloader=downloader,
        sorter=sorter,
        config=config,
        progress=NullReporter(),
        post_processor=post_processor,
        integrity_index_path=tmp_dirs["tmp"] / "integrity_index.json",
    )
    # Isolate the retry queue: never touch app_dir/retry_candidates.json.
    server._retry_path = str(tmp_dirs["tmp"] / "retry_candidates.json")

    png = fake_png_bytes()
    urlopen_cm = MagicMock()
    urlopen_cm.__enter__.return_value.read.return_value = png
    urlopen_cm.__exit__.return_value = False
    mocker.patch(
        "postprocessing.thumbnail_manager.urlopen", return_value=urlopen_cm
    )

    mocks = {
        "server": server,
        "config": config,
        "downloader": downloader,
        "ytmusic_client": ytmusic_client,
        "png": png,
        "tmp_dirs": tmp_dirs,
        "client": server.app.test_client(),
    }
    yield mocks
    server.shutdown()
