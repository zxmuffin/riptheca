from __future__ import annotations

import infra.binaries as binaries


def test_windows_adds_exe(monkeypatch):
    monkeypatch.setattr(binaries.sys, "platform", "win32")
    assert binaries.binary_name("yt-dlp") == "yt-dlp.exe"


def test_linux_keeps_base(monkeypatch):
    monkeypatch.setattr(binaries.sys, "platform", "linux")
    assert binaries.binary_name("yt-dlp") == "yt-dlp"


def test_darwin_keeps_base(monkeypatch):
    monkeypatch.setattr(binaries.sys, "platform", "darwin")
    assert binaries.binary_name("yt-dlp") == "yt-dlp"
