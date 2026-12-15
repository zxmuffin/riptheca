"""Tests for infra.windows_notify best-effort helpers."""

from __future__ import annotations

import infra.windows_notify as notify


def test_helpers_are_safe_off_windows(monkeypatch):
    monkeypatch.setattr(notify.sys, "platform", "linux")

    assert notify.set_console_title("Riptheca") is False
    assert notify.flash_taskbar() is False
    assert notify.stop_flashing() is False
    assert notify.play_success_sound() is False
