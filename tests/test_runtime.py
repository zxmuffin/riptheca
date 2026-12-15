"""Tests for infra.runtime frozen/dev path helpers."""

from __future__ import annotations

from infra import runtime


def test_app_dir_dev_points_to_project_root():
    assert (runtime.app_dir() / "main.py").is_file()


def test_app_dir_frozen_uses_executable_dir(monkeypatch, tmp_path):
    monkeypatch.setattr(runtime.sys, "frozen", True, raising=False)
    monkeypatch.setattr(
        runtime.sys, "executable", str(tmp_path / "Riptheca.exe")
    )

    assert runtime.app_dir() == tmp_path


def test_bundle_dir_uses_meipass(monkeypatch, tmp_path):
    monkeypatch.setattr(
        runtime.sys, "_MEIPASS", str(tmp_path), raising=False
    )

    assert runtime.bundle_dir() == tmp_path


def test_bundle_dir_falls_back_to_app_dir(monkeypatch):
    monkeypatch.delattr(runtime.sys, "_MEIPASS", raising=False)

    assert runtime.bundle_dir() == runtime.app_dir()


def test_bootstrap_copies_resources_and_skips_gitkeep(monkeypatch, tmp_path):
    bundle = tmp_path / "bundle"
    target = tmp_path / "app"
    chrome = bundle / "extensions" / "chrome"
    chrome.mkdir(parents=True)
    (chrome / "manifest.json").write_text("{}", encoding="utf-8")
    (chrome / ".gitkeep").write_text("", encoding="utf-8")
    (bundle / "README.md").write_text("readme", encoding="utf-8")
    target.mkdir()
    monkeypatch.setattr(runtime, "app_dir", lambda: target)
    monkeypatch.setattr(runtime, "bundle_dir", lambda: bundle)

    runtime.bootstrap_resources()

    assert (target / "extensions" / "chrome" / "manifest.json").is_file()
    assert not (target / "extensions" / "chrome" / ".gitkeep").exists()
    assert (target / "README.md").read_text(encoding="utf-8") == "readme"


def test_bootstrap_is_idempotent(monkeypatch, tmp_path):
    bundle = tmp_path / "bundle"
    target = tmp_path / "app"
    (bundle / "extensions").mkdir(parents=True)
    (bundle / "extensions" / "keep.txt").write_text("x", encoding="utf-8")
    (bundle / "README.md").write_text("new", encoding="utf-8")
    target.mkdir()
    (target / "extensions").mkdir()
    (target / "README.md").write_text("old", encoding="utf-8")
    monkeypatch.setattr(runtime, "app_dir", lambda: target)
    monkeypatch.setattr(runtime, "bundle_dir", lambda: bundle)

    runtime.bootstrap_resources()

    assert (target / "README.md").read_text(encoding="utf-8") == "old"
    assert list((target / "extensions").iterdir()) == []
