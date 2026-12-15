"""Tests for infra.atomic."""

from __future__ import annotations

import os

import pytest

from infra.atomic import replace_with_retry, write_bytes_atomic


def test_write_creates_file(tmp_path):
    target = tmp_path / "a.bin"

    write_bytes_atomic(target, b"hello")

    assert target.read_bytes() == b"hello"


def test_write_replaces_existing(tmp_path):
    target = tmp_path / "a.bin"
    target.write_bytes(b"old")

    write_bytes_atomic(target, b"new")

    assert target.read_bytes() == b"new"


def test_write_leaves_no_tmp_files(tmp_path):
    target = tmp_path / "a.bin"

    write_bytes_atomic(target, b"hello")

    assert list(tmp_path.iterdir()) == [target]


def test_write_retries_permission_error(tmp_path, mocker):
    target = tmp_path / "a.bin"
    real_replace = os.replace
    calls = []

    def flaky_replace(src, dst):
        calls.append((str(src), str(dst)))
        if len(calls) == 1:
            raise PermissionError("locked")
        return real_replace(src, dst)

    mocker.patch(
        "infra.atomic.os.replace", side_effect=flaky_replace
    )

    write_bytes_atomic(target, b"hello", sleep=lambda _s: None)

    assert len(calls) == 2
    assert target.read_bytes() == b"hello"
    assert list(tmp_path.iterdir()) == [target]


def test_write_cleans_tmp_on_failure(tmp_path, mocker):
    target = tmp_path / "a.bin"
    mocker.patch(
        "infra.atomic.os.replace",
        side_effect=PermissionError("locked"),
    )

    with pytest.raises(PermissionError):
        write_bytes_atomic(
            target, b"hello", sleep=lambda _s: None
        )

    assert not target.exists()
    assert list(tmp_path.iterdir()) == []


def test_replace_with_retry_raises_after_attempts(tmp_path, mocker):
    src = tmp_path / "staged.bin"
    src.write_bytes(b"x")
    dst = tmp_path / "final.bin"
    replace = mocker.patch(
        "infra.atomic.os.replace",
        side_effect=PermissionError("locked"),
    )

    with pytest.raises(PermissionError):
        replace_with_retry(
            str(src), dst, attempts=2, sleep=lambda _s: None
        )

    assert replace.call_count == 2
    assert src.exists()
    assert not dst.exists()
