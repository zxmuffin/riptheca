"""Tests for postprocessing.post_processor."""

from __future__ import annotations

import pytest

from core.exceptions import ThumbnailProcessingError
from core.interfaces import IConfig
from core.models import (
    AudioFormat,
    DownloadJob,
    DownloadMode,
    ReleaseGroup,
    ReleaseType,
)
from postprocessing.post_processor import PostProcessor


THUMB_URL = "https://i.ytimg.com/vi/abc/hq.jpg"


class FakeConfig(IConfig):
    def __init__(self, values=None):
        self._values = dict(values or {})

    def get(self, key, default=None):
        return self._values.get(key, default)

    def set(self, key, value):
        self._values[key] = value


def make_job(**overrides):
    data = {
        "url": "https://www.youtube.com/watch?v=abc",
        "mode": DownloadMode.AUDIO,
        "title": "Song",
        "audio_format": AudioFormat.MP3,
        "thumbnail_url": THUMB_URL,
    }
    data.update(overrides)
    return DownloadJob(**data)


def make_processor(mocker, values=None):
    injector = mocker.Mock()
    thumbnails = mocker.Mock()
    thumbnails.get_or_fetch.return_value = b"thumb"
    config = FakeConfig(values or {})
    return PostProcessor(injector, thumbnails, config), injector, thumbnails, config


def test_video_mode_is_noop(mocker):
    processor, injector, thumbnails, _ = make_processor(mocker)

    processor.process("clip.mkv", make_job(mode=DownloadMode.VIDEO), set())

    injector.inject.assert_not_called()
    thumbnails.get_or_fetch.assert_not_called()
    thumbnails.embed_into_file.assert_not_called()
    thumbnails.save_as_png.assert_not_called()


def test_embed_metadata_disabled_still_embeds_cover(mocker):
    processor, injector, thumbnails, _ = make_processor(
        mocker, {"general_embed_metadata": False}
    )

    processor.process("song.mp3", make_job(), set())

    injector.inject.assert_not_called()
    thumbnails.get_or_fetch.assert_called_once()
    thumbnails.embed_into_file.assert_called_once_with("song.mp3", b"thumb")


def test_embed_thumbnail_disabled_keeps_tags(mocker):
    processor, injector, thumbnails, _ = make_processor(
        mocker, {"music_embed_thumbnail_mp3": False}
    )

    processor.process("song.mp3", make_job(), set())

    injector.inject.assert_called_once_with("song.mp3", mocker.ANY)
    thumbnails.get_or_fetch.assert_not_called()
    thumbnails.embed_into_file.assert_not_called()
    thumbnails.save_as_png.assert_not_called()


def test_missing_thumbnail_url_warns_and_skips_cover(mocker):
    processor, injector, thumbnails, _ = make_processor(mocker)

    processor.process("song.mp3", make_job(thumbnail_url=None), set())

    injector.inject.assert_called_once()
    thumbnails.get_or_fetch.assert_not_called()
    thumbnails.save_as_png.assert_not_called()


def test_should_crop_for_album(mocker):
    processor, *_ = make_processor(mocker, {"video_to_audio_crop_thumbnail": False})
    assert processor._should_crop(make_job(release_type=ReleaseType.ALBUM)) is True


def test_should_crop_for_music_url(mocker):
    processor, *_ = make_processor(mocker, {"video_to_audio_crop_thumbnail": False})
    job = make_job(url="https://music.youtube.com/watch?v=abc")
    assert processor._should_crop(job) is True


def test_should_crop_video_default_true(mocker):
    processor, *_ = make_processor(mocker)
    assert processor._should_crop(make_job()) is True


def test_should_crop_video_disabled(mocker):
    processor, *_ = make_processor(mocker, {"video_to_audio_crop_thumbnail": False})
    assert processor._should_crop(make_job()) is False


def test_should_save_cover_for_album(mocker):
    processor, *_ = make_processor(mocker)
    assert processor._should_save_cover(make_job(release_type=ReleaseType.SINGLE)) is True


def test_should_save_cover_for_music_url(mocker):
    processor, *_ = make_processor(mocker)
    job = make_job(url="https://music.youtube.com/watch?v=abc")
    assert processor._should_save_cover(job) is True


def test_should_not_save_cover_for_regular_video(mocker):
    processor, *_ = make_processor(mocker)
    assert processor._should_save_cover(make_job()) is False


def test_opus_not_embedded_by_default_but_cover_saved(mocker):
    processor, injector, thumbnails, _ = make_processor(mocker)
    saved = set()
    job = make_job(
        audio_format=AudioFormat.OPUS,
        release_type=ReleaseType.ALBUM,
        output_dir="/out",
    )

    processor.process("song.opus", job, saved)

    thumbnails.embed_into_file.assert_not_called()
    thumbnails.save_as_png.assert_called_once_with("/out", b"thumb")
    assert "/out" in saved


def test_opus_embedded_when_enabled(mocker):
    processor, _, thumbnails, _ = make_processor(
        mocker, {"music_embed_thumbnail_opus": True}
    )

    processor.process(
        "song.opus",
        make_job(audio_format=AudioFormat.OPUS),
        set(),
    )

    thumbnails.embed_into_file.assert_called_once_with("song.opus", b"thumb")


def test_saved_covers_dedup_per_output_dir(mocker):
    processor, _, thumbnails, _ = make_processor(mocker)
    saved = set()
    job = make_job(release_type=ReleaseType.ALBUM, output_dir="/album")

    for name in ("01.mp3", "02.mp3", "03.mp3"):
        processor.process(name, job, saved)

    thumbnails.save_as_png.assert_called_once_with("/album", b"thumb")


def test_save_failure_does_not_mark_cover(mocker):
    processor, _, thumbnails, _ = make_processor(mocker)
    thumbnails.save_as_png.side_effect = OSError("disk full")
    saved = set()
    job = make_job(release_type=ReleaseType.ALBUM, output_dir="/album")

    processor.process("01.mp3", job, saved)
    assert "/album" not in saved

    processor.process("02.mp3", job, saved)
    assert thumbnails.save_as_png.call_count == 2


def test_thumbnail_error_skips_cover_but_keeps_tags(mocker):
    processor, injector, thumbnails, _ = make_processor(mocker)
    thumbnails.get_or_fetch.side_effect = ThumbnailProcessingError("bad image")

    processor.process("song.mp3", make_job(), set())

    injector.inject.assert_called_once()
    thumbnails.embed_into_file.assert_not_called()
    thumbnails.save_as_png.assert_not_called()


def test_embed_value_error_propagates(mocker):
    processor, _, thumbnails, _ = make_processor(mocker)
    thumbnails.embed_into_file.side_effect = ValueError("unsupported")

    with pytest.raises(ValueError):
        processor.process("song.mp3", make_job(), set())


def test_cleanup_cache_delegates(mocker):
    processor, _, thumbnails, _ = make_processor(mocker)

    processor.cleanup_cache()

    thumbnails.cleanup_cache.assert_called_once_with()


def make_group(
    jobs, thumbnail_url="https://i.ytimg.com/vi/mix/hq.jpg"
):
    return ReleaseGroup(
        type=ReleaseType.VARIOUS,
        title="Mix",
        artist="Uploader",
        thumbnail_url=thumbnail_url,
        jobs=list(jobs),
    )


def test_group_cover_saved_from_container_art(mocker):
    processor, _, thumbnails, _ = make_processor(mocker)
    job = make_job(
        url="https://music.youtube.com/watch?v=abc",
        release_type=ReleaseType.VARIOUS,
        output_dir="/mix",
    )

    processor.write_group_cover(make_group([job]), "/mix")

    thumbnails.get_or_fetch.assert_called_once_with(
        "https://i.ytimg.com/vi/mix/hq.jpg", force_crop=True
    )
    thumbnails.save_as_png.assert_called_once_with("/mix", b"thumb")


def test_group_cover_absent_writes_nothing(mocker):
    processor, _, thumbnails, _ = make_processor(mocker)

    result = processor.write_group_cover(
        make_group([make_job(output_dir="/mix")], thumbnail_url=None),
        "/mix",
    )

    assert result is None
    thumbnails.get_or_fetch.assert_not_called()
    thumbnails.save_as_png.assert_not_called()


def test_group_cover_skipped_for_video_mode(mocker):
    processor, _, thumbnails, _ = make_processor(mocker)
    job = make_job(mode=DownloadMode.VIDEO, output_dir="/mix")

    processor.write_group_cover(make_group([job]), "/mix")

    thumbnails.get_or_fetch.assert_not_called()


def test_group_cover_error_is_swallowed(mocker):
    processor, _, thumbnails, _ = make_processor(mocker)
    thumbnails.get_or_fetch.side_effect = OSError("disk")
    job = make_job(
        url="https://music.youtube.com/watch?v=abc",
        release_type=ReleaseType.VARIOUS,
        output_dir="/mix",
    )

    assert (
        processor.write_group_cover(make_group([job]), "/mix") is None
    )


def test_group_cover_skipped_when_embedding_disabled(mocker):
    processor, _, thumbnails, _ = make_processor(
        mocker, {"music_embed_thumbnail_mp3": False}
    )
    job = make_job(
        url="https://music.youtube.com/watch?v=abc",
        release_type=ReleaseType.VARIOUS,
        output_dir="/mix",
    )

    processor.write_group_cover(make_group([job]), "/mix")

    thumbnails.get_or_fetch.assert_not_called()
    thumbnails.save_as_png.assert_not_called()


def test_opus_embedded_when_mp3_disabled(mocker):
    processor, _, thumbnails, _ = make_processor(
        mocker,
        {
            "music_embed_thumbnail_mp3": False,
            "music_embed_thumbnail_opus": True,
        },
    )

    processor.process(
        "song.opus",
        make_job(audio_format=AudioFormat.OPUS),
        set(),
    )

    thumbnails.embed_into_file.assert_called_once_with("song.opus", b"thumb")


def test_fetch_thumbnail_opus_enabled_with_mp3_disabled(mocker):
    processor, _, thumbnails, _ = make_processor(
        mocker,
        {
            "music_embed_thumbnail_mp3": False,
            "music_embed_thumbnail_opus": True,
        },
    )

    job = make_job(audio_format=AudioFormat.OPUS)

    assert processor.fetch_thumbnail(job) == b"thumb"
    thumbnails.get_or_fetch.assert_called_once()


def test_fetch_thumbnail_mp3_disabled_skips(mocker):
    processor, _, thumbnails, _ = make_processor(
        mocker, {"music_embed_thumbnail_mp3": False}
    )

    job = make_job(audio_format=AudioFormat.MP3)

    assert processor.fetch_thumbnail(job) is None
    thumbnails.get_or_fetch.assert_not_called()


def test_group_cover_saved_when_only_opus_enabled(mocker):
    processor, _, thumbnails, _ = make_processor(
        mocker,
        {
            "music_embed_thumbnail_mp3": False,
            "music_embed_thumbnail_opus": True,
        },
    )
    job = make_job(
        url="https://music.youtube.com/watch?v=abc",
        release_type=ReleaseType.VARIOUS,
        output_dir="/mix",
        audio_format=AudioFormat.OPUS,
    )

    processor.write_group_cover(make_group([job]), "/mix")

    thumbnails.save_as_png.assert_called_once_with("/mix", b"thumb")
