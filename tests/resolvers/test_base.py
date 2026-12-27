"""Tests for resolvers.base."""

from __future__ import annotations

from core.models import AudioFormat, DownloadMode, VideoQuality
from resolvers.base import clean_music_title, make_quality


def test_make_quality_audio_mp3():
    assert make_quality(DownloadMode.AUDIO, "mp3") == (AudioFormat.MP3, None)


def test_make_quality_audio_opus():
    assert make_quality(DownloadMode.AUDIO, "opus") == (AudioFormat.OPUS, None)


def test_make_quality_audio_invalid_falls_back_to_mp3():
    assert make_quality(DownloadMode.AUDIO, "garbage") == (AudioFormat.MP3, None)


def test_make_quality_video_1080p():
    assert make_quality(DownloadMode.VIDEO, "1080p") == (None, VideoQuality.Q1080)


def test_make_quality_video_best():
    assert make_quality(DownloadMode.VIDEO, "BESTp") == (None, VideoQuality.BEST)


def test_make_quality_video_invalid_falls_back_to_best():
    assert make_quality(DownloadMode.VIDEO, "garbage") == (None, VideoQuality.BEST)


def test_clean_official_video():
    assert clean_music_title("Song (Official Video)") == "Song"


def test_clean_official_music_video_brackets():
    assert clean_music_title("Song [Official Music Video]") == "Song"


def test_clean_multiple_suffixes():
    assert clean_music_title("Song (Official Video) (HD)") == "Song"


def test_clean_remastered():
    assert clean_music_title("Song (Remastered)") == "Song"


def test_clean_keeps_live():
    assert clean_music_title("Song (Live)") == "Song (Live)"


def test_clean_empty_string():
    assert clean_music_title("") == ""


def test_clean_none():
    assert clean_music_title(None) is None


def test_clean_plain_title():
    assert clean_music_title("Song Title") == "Song Title"


def test_clean_title_that_is_only_a_suffix_keeps_original():
    assert clean_music_title("(Official Video)") == "(Official Video)"
    assert clean_music_title("(Official Video) (HD)") == "(Official Video) (HD)"
