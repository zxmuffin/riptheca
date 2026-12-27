"""Tests for postprocessing.thumbnail_manager."""

from __future__ import annotations

import base64
import io
import os
import threading

import pytest
from PIL import Image

from core.exceptions import ThumbnailProcessingError
from core.interfaces import IConfig
from postprocessing.thumbnail_manager import ThumbnailManager


MODULE = "postprocessing.thumbnail_manager"


class FakeConfig(IConfig):
    def __init__(self, values=None):
        self._values = dict(values or {})

    def get(self, key, default=None):
        return self._values.get(key, default)

    def set(self, key, value):
        self._values[key] = value


def make_image(width=64, height=48, color=(200, 10, 10)):
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), color).save(buffer, format="PNG")
    return buffer.getvalue()


def fake_retry(func, *, attempts=3, **kwargs):
    last = None
    for _ in range(attempts):
        try:
            return func()
        except Exception as exc:  # noqa: BLE001
            last = exc
    raise last


@pytest.fixture()
def manager(tmp_path):
    return ThumbnailManager(FakeConfig({}), cache_dir=str(tmp_path / "cache"))


def test_fetch_and_cache_raw(manager, mocker):
    mocker.patch.object(manager, "_download", return_value=make_image())
    mocker.patch(f"{MODULE}.retry_call", side_effect=fake_retry)

    result = manager.get_or_fetch("https://example.com/t.jpg")

    assert result is not None
    raw_path = manager._cache_path("https://example.com/t.jpg", False)
    assert raw_path.is_file()
    assert raw_path.read_bytes() == result


def test_download_sends_user_agent(mocker):
    captured = {}

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return b"png"

    def fake_urlopen(request, timeout=None):
        captured["request"] = request
        captured["timeout"] = timeout
        return FakeResponse()

    mocker.patch(f"{MODULE}.urlopen", side_effect=fake_urlopen)
    assert ThumbnailManager._download(
        "https://example.com/t.jpg"
    ) == b"png"
    request = captured["request"]
    assert request.get_header("User-agent") == "Riptheca/3.0"
    assert captured["timeout"] == 15


def test_fetch_crop_and_cache(manager, mocker):
    mocker.patch.object(manager, "_download", return_value=make_image())
    mocker.patch(f"{MODULE}.retry_call", side_effect=fake_retry)

    result = manager.get_or_fetch("https://example.com/t.jpg", force_crop=True)

    assert result is not None
    assert manager._cache_path("https://example.com/t.jpg", False).is_file()
    assert manager._cache_path("https://example.com/t.jpg", True).is_file()


def test_cached_raw_reused_for_crop(manager, mocker):
    url = "https://example.com/t.jpg"
    raw_path = manager._cache_path(url, False)
    raw_path.parent.mkdir(parents=True, exist_ok=True)
    raw_path.write_bytes(make_image())
    retry = mocker.patch(f"{MODULE}.retry_call", side_effect=fake_retry)

    result = manager.get_or_fetch(url, force_crop=True)

    assert result is not None
    retry.assert_not_called()
    assert manager._cache_path(url, True).is_file()


def test_cached_crop_returned_without_network(manager, mocker):
    url = "https://example.com/t.jpg"
    crop_path = manager._cache_path(url, True)
    crop_path.parent.mkdir(parents=True, exist_ok=True)
    payload = make_image()
    crop_path.write_bytes(payload)
    retry = mocker.patch(f"{MODULE}.retry_call", side_effect=fake_retry)

    assert manager.get_or_fetch(url, force_crop=True) == payload
    retry.assert_not_called()


def test_network_error_retries_three_times_then_none(manager, mocker):
    download = mocker.patch.object(
        manager, "_download", side_effect=OSError("boom")
    )
    mocker.patch(f"{MODULE}.retry_call", side_effect=fake_retry)

    assert manager.get_or_fetch("https://example.com/t.jpg") is None
    assert download.call_count == 3


def test_broken_image_returns_none(manager, mocker):
    mocker.patch.object(manager, "_download", return_value=b"not-an-image")
    mocker.patch(f"{MODULE}.retry_call", side_effect=fake_retry)

    assert manager.get_or_fetch("https://example.com/t.jpg") is None


def test_embed_mp3_adds_apic(manager, mocker):
    tags = mocker.patch(f"{MODULE}.ID3").return_value
    apic = mocker.patch(f"{MODULE}.APIC")

    manager.embed_into_file("song.mp3", b"img-bytes")

    apic.assert_called_once_with(
        encoding=3,
        mime="image/png",
        type=3,
        desc="Cover",
        data=b"img-bytes",
    )
    tags.add.assert_called_once_with(apic.return_value)
    tags.save.assert_called_once_with("song.mp3")


def test_embed_opus_sets_picture(manager, mocker):
    audio = mocker.patch(f"{MODULE}.OggOpus").return_value
    audio.tags = {}
    picture = mocker.patch(f"{MODULE}.Picture").return_value
    picture.write.return_value = b"binary-picture"
    expected = base64.b64encode(b"binary-picture").decode("ascii")

    manager.embed_into_file("song.opus", b"img-bytes")

    assert picture.type == 3
    assert picture.mime == "image/png"
    assert picture.desc == "Cover"
    assert picture.data == b"img-bytes"
    audio.__setitem__.assert_called_once_with(
        "metadata_block_picture", [expected]
    )
    audio.save.assert_called_once_with()


def test_embed_opus_adds_tags_when_missing(manager, mocker):
    audio = mocker.patch(f"{MODULE}.OggOpus").return_value
    audio.tags = None
    picture = mocker.patch(f"{MODULE}.Picture").return_value
    picture.write.return_value = b"binary"

    manager.embed_into_file("song.opus", b"img")

    audio.add_tags.assert_called_once_with()


@pytest.mark.parametrize("filename", ["clip.mkv", "clip.mp4", "clip.webm"])
def test_embed_video_containers_noop(manager, mocker, filename):
    id3 = mocker.patch(f"{MODULE}.ID3")
    ogg = mocker.patch(f"{MODULE}.OggOpus")

    manager.embed_into_file(filename, b"img")

    id3.assert_not_called()
    ogg.assert_not_called()


def test_embed_unknown_extension_raises(manager):
    with pytest.raises(ValueError):
        manager.embed_into_file("song.flac", b"img")


def test_save_as_png_is_atomic(manager, tmp_path):
    payload = make_image()
    directory = tmp_path / "cover"

    result = manager.save_as_png(str(directory), payload)

    assert result == str((directory / "cover.png").resolve())
    assert (directory / "cover.png").read_bytes() == payload
    assert list(directory.glob(".cover-*.tmp")) == []


def test_write_cache_is_atomic(manager):
    payload = make_image()
    path = manager._cache_path("https://example.com/atomic.jpg", False)

    manager._write_cache(path, payload)

    assert path.read_bytes() == payload
    assert not path.with_name(path.name + ".tmp").exists()


def test_write_cache_cleans_tmp_on_error(manager, mocker):
    payload = make_image()
    path = manager._cache_path("https://example.com/fail.jpg", False)
    mocker.patch(
        f"{MODULE}.os.replace", side_effect=OSError("disk full")
    )

    manager._write_cache(path, payload)

    assert not path.exists()
    assert not path.with_name(path.name + ".tmp").exists()


def test_save_as_png_cleans_tmp_on_error(manager, tmp_path, mocker):
    directory = tmp_path / "cover"
    mocker.patch(f"{MODULE}.os.replace", side_effect=OSError("disk full"))

    with pytest.raises(OSError):
        manager.save_as_png(str(directory), make_image())

    assert list(directory.glob(".cover-*.tmp")) == []


def test_cleanup_cache_evicts_oldest(manager):
    manager.cache_dir.mkdir(parents=True, exist_ok=True)
    old = manager.cache_dir / "old.png"
    new = manager.cache_dir / "new.png"
    old.write_bytes(b"x" * 700_000)
    new.write_bytes(b"x" * 700_000)
    os.utime(old, (1000, 1000))
    os.utime(new, (2000, 2000))

    manager.cleanup_cache(max_size_mb=1)

    assert not old.exists()
    assert new.exists()


def test_cleanup_cache_reads_config_limit(tmp_path):
    manager = ThumbnailManager(
        FakeConfig({"cache_thumbnail_max_mb": 1}),
        cache_dir=str(tmp_path / "cache"),
    )
    manager.cache_dir.mkdir(parents=True, exist_ok=True)
    big = manager.cache_dir / "big.png"
    big.write_bytes(b"x" * 1_100_000)

    manager.cleanup_cache()

    assert not big.exists()


def test_cleanup_cache_zero_config_disables_eviction(tmp_path):
    manager = ThumbnailManager(
        FakeConfig({"cache_thumbnail_max_mb": 0}),
        cache_dir=str(tmp_path / "cache"),
    )
    manager.cache_dir.mkdir(parents=True, exist_ok=True)
    big = manager.cache_dir / "big.png"
    big.write_bytes(b"x" * 1_100_000)

    manager.cleanup_cache()

    assert big.exists()


def test_cleanup_cache_skips_unlink_errors(manager, mocker):
    manager.cache_dir.mkdir(parents=True, exist_ok=True)
    (manager.cache_dir / "a.png").write_bytes(b"x" * 1_100_000)
    mocker.patch(
        f"{MODULE}.Path.unlink", side_effect=OSError("busy")
    )

    manager.cleanup_cache(max_size_mb=1)
    assert (manager.cache_dir / "a.png").exists()


def test_cache_hit_refreshes_mtime(manager, mocker):
    url = "https://example.com/hit.jpg"
    raw_path = manager._cache_path(url, False)
    raw_path.parent.mkdir(parents=True, exist_ok=True)
    raw_path.write_bytes(make_image())
    os.utime(raw_path, (1000, 1000))
    mocker.patch.object(
        manager,
        "_download",
        side_effect=AssertionError("network"),
    )

    result = manager.get_or_fetch(url)

    assert result is not None
    assert raw_path.stat().st_mtime > 1000


def test_cleanup_cache_evicts_by_mtime_not_atime(manager):
    manager.cache_dir.mkdir(parents=True, exist_ok=True)
    recent = manager.cache_dir / "recent.png"
    stale = manager.cache_dir / "stale.png"
    recent.write_bytes(b"x" * 700_000)
    stale.write_bytes(b"x" * 700_000)
    os.utime(recent, (500, 2000))
    os.utime(stale, (9000, 1000))

    manager.cleanup_cache(max_size_mb=1)

    assert recent.exists()
    assert not stale.exists()


def test_convert_to_png_error(manager):
    with pytest.raises(ThumbnailProcessingError):
        manager.convert_to_png(b"garbage")


def test_crop_to_square_error(manager):
    with pytest.raises(ThumbnailProcessingError):
        manager.crop_to_square(b"garbage")


def test_crop_to_square_already_square_returns_same_bytes(manager):
    payload = make_image(100, 100)
    result = manager.crop_to_square(payload)
    assert result is payload


def test_crop_to_square_rectangular_crops(manager):
    payload = make_image(100, 80)
    result = manager.crop_to_square(payload)
    assert result != payload
    with Image.open(io.BytesIO(result)) as image:
        assert image.size == (80, 80)


def test_get_or_fetch_square_writes_only_raw(manager, mocker):
    url = "https://example.com/square.jpg"
    mocker.patch.object(manager, "_download", return_value=make_image(100, 100))
    mocker.patch(f"{MODULE}.retry_call", side_effect=fake_retry)

    result = manager.get_or_fetch(url, force_crop=True)

    assert result is not None
    assert manager._cache_path(url, False).is_file()
    assert not manager._cache_path(url, True).is_file()


def test_get_or_fetch_rectangular_writes_both(manager, mocker):
    url = "https://example.com/rect.jpg"
    mocker.patch.object(manager, "_download", return_value=make_image(100, 80))
    mocker.patch(f"{MODULE}.retry_call", side_effect=fake_retry)

    result = manager.get_or_fetch(url, force_crop=True)

    assert result is not None
    assert manager._cache_path(url, False).is_file()
    assert manager._cache_path(url, True).is_file()


def test_get_or_fetch_square_crop_cache_hit(manager, mocker):
    url = "https://example.com/square.jpg"
    download = mocker.patch.object(
        manager, "_download", return_value=make_image(100, 100)
    )
    mocker.patch(f"{MODULE}.retry_call", side_effect=fake_retry)

    first = manager.get_or_fetch(url, force_crop=True)
    download.reset_mock()
    second = manager.get_or_fetch(url, force_crop=True)

    download.assert_not_called()
    assert second == first


def test_write_cache_atomic_failure_leaves_no_file(manager, mocker):
    payload = b"\x89PNG\r\n\x1a\nstub"
    target = manager._cache_path("https://example.com/atomic.jpg", False)
    replace = mocker.patch(
        "infra.atomic.os.replace", side_effect=OSError("boom")
    )

    manager._write_cache(target, payload)

    replace.assert_called_once()
    assert not target.exists()
    assert list(target.parent.iterdir()) == []


def test_write_cache_writes_file_without_leftovers(manager):
    payload = b"\x89PNG\r\n\x1a\nstub"
    target = manager._cache_path("https://example.com/ok.jpg", False)

    manager._write_cache(target, payload)

    assert target.read_bytes() == payload
    assert list(target.parent.iterdir()) == [target]


def test_get_or_fetch_shared_url_across_threads(manager, mocker):
    """Regression: album tracks share one cover URL."""
    url = "https://example.com/shared.jpg"
    download = mocker.patch.object(
        manager, "_download", return_value=make_image(100, 80)
    )
    mocker.patch(f"{MODULE}.retry_call", side_effect=fake_retry)
    results = []
    errors = []

    def worker():
        try:
            results.append(manager.get_or_fetch(url, force_crop=True))
        except OSError as exc:  # pragma: no cover - regression guard
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert len(results) == 4
    assert all(result == results[0] for result in results)
    assert download.call_count == 1
