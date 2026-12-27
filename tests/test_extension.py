"""Structural tests for the Riptheca browser extension (Firefox + Chrome)."""

from __future__ import annotations

import json
import re
from pathlib import Path

from core.models import AudioFormat, ReleaseType, VideoQuality
from infra.version import APP_VERSION
from resolvers.router import Router
from server.routes import _VALID_VIDEO_SORTS
from server.task_runner import _RELEASE_FILTER_LABELS

EXTENSION_DIR = Path("extension")
FIREFOX_DIR = EXTENSION_DIR / "firefox"
CHROME_DIR = EXTENSION_DIR / "chrome"


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _extract_js_string_array(text: str, name: str) -> set[str]:
    m = re.search(rf"const {name} = \[(.*?)\];", text, re.DOTALL)
    assert m, f"{name} not found in background.js"
    return set(re.findall(r'"([^"]+)"', m.group(1)))


def test_firefox_manifest_is_valid_json():
    assert (FIREFOX_DIR / "manifest.json").exists()
    assert isinstance(_read_json(FIREFOX_DIR / "manifest.json"), dict)


def test_chrome_manifest_is_valid_json():
    assert (CHROME_DIR / "manifest.json").exists()
    assert isinstance(_read_json(CHROME_DIR / "manifest.json"), dict)


def test_firefox_manifest_has_required_fields():
    data = _read_json(FIREFOX_DIR / "manifest.json")
    assert data["manifest_version"] == 3
    assert data["background"]["scripts"] == ["background.js"]
    assert "service_worker" not in data["background"]
    gecko = data["browser_specific_settings"]["gecko"]
    assert gecko["id"] == "riptheca@local"
    assert gecko["strict_min_version"] >= "109.0"
    assert "contextMenus" in data["permissions"]
    assert "activeTab" in data["permissions"]
    assert "http://127.0.0.1:5000/*" in data["host_permissions"]


def test_chrome_manifest_has_required_fields():
    data = _read_json(CHROME_DIR / "manifest.json")
    assert data["manifest_version"] == 3
    assert data["background"]["service_worker"] == "background.js"
    assert "scripts" not in data["background"]
    assert "browser_specific_settings" not in data
    assert "contextMenus" in data["permissions"]


def test_background_js_identical():
    firefox_js = (FIREFOX_DIR / "background.js").read_bytes()
    chrome_js = (CHROME_DIR / "background.js").read_bytes()
    assert firefox_js == chrome_js


def test_background_js_contains_required_constants():
    text = (FIREFOX_DIR / "background.js").read_text(encoding="utf-8")
    for marker in (
        "SERVER_URL",
        "VIDEO_FORMATS",
        "VIDEO_SORTS",
        "AUDIO_FORMATS",
        "contextMenus.removeAll",
    ):
        assert marker in text


def test_firefox_manifest_min_firefox_version():
    data = _read_json(FIREFOX_DIR / "manifest.json")
    assert (
        data["browser_specific_settings"]["gecko"]["strict_min_version"]
        >= "109.0"
    )


def test_no_discography_flag_in_background():
    text = (FIREFOX_DIR / "background.js").read_text(encoding="utf-8")
    assert "discography" not in text.lower()


def test_background_js_no_dom_parsing():
    text = (FIREFOX_DIR / "background.js").read_text(encoding="utf-8")
    assert "ytInitialData" not in text
    assert "ytdNetworkCache" not in text


def test_extension_version_parity_major_minor():
    app_major_minor = ".".join(APP_VERSION.split(".")[:2])
    for ext_dir in (FIREFOX_DIR, CHROME_DIR):
        data = _read_json(ext_dir / "manifest.json")
        ext_major_minor = ".".join(data["version"].split(".")[:2])
        assert ext_major_minor == app_major_minor, (
            f"{ext_dir.name}/manifest.json version {data['version']} "
            f"does not match app {APP_VERSION} at major.minor"
        )


def test_video_formats_parity():
    text = (FIREFOX_DIR / "background.js").read_text(encoding="utf-8")
    js = _extract_js_string_array(text, "VIDEO_FORMATS")
    py = {v.value for v in VideoQuality}
    assert js == py, (
        f"VIDEO_FORMATS drift: JS-only={js - py}, Python-only={py - js}"
    )


def test_audio_formats_parity():
    text = (FIREFOX_DIR / "background.js").read_text(encoding="utf-8")
    js = _extract_js_string_array(text, "AUDIO_FORMATS")
    py = {v.value for v in AudioFormat}
    assert js == py, (
        f"AUDIO_FORMATS drift: JS-only={js - py}, Python-only={py - js}"
    )


def test_video_sorts_parity():
    text = (FIREFOX_DIR / "background.js").read_text(encoding="utf-8")
    m = re.search(r"const VIDEO_SORTS = \[(.*?)\];", text, re.DOTALL)
    assert m, "VIDEO_SORTS not found in background.js"
    js_sorts: set = set()
    for raw in re.findall(r"sort:\s*(null|\"[^\"]*\")", m.group(1)):
        js_sorts.add(None if raw == "null" else raw.strip('"'))
    py_sorts = set(_VALID_VIDEO_SORTS)
    assert js_sorts == py_sorts, (
        f"VIDEO_SORTS drift: JS={js_sorts}, Python={py_sorts}"
    )


def test_artist_markers_parity():
    text = (FIREFOX_DIR / "background.js").read_text(encoding="utf-8")
    js_markers = re.findall(r'tabUrl\.includes\("([^"]+)"\)', text)
    assert js_markers, "no tabUrl.includes markers in background.js"
    for marker in js_markers:
        if marker.startswith("/"):
            url = f"https://music.youtube.com{marker}test"
        else:
            url = f"https://music.youtube.com/{marker}test"
        assert Router._is_artist_page(url), (
            f"JS artist marker {marker!r} not recognized by "
            f"Router._is_artist_page (url={url!r})"
        )


def test_release_filters_parity():
    text = (FIREFOX_DIR / "background.js").read_text(encoding="utf-8")
    m = re.search(r"const RELEASE_FILTERS = \[(.*?)\];", text, re.DOTALL)
    assert m, "RELEASE_FILTERS not found in background.js"
    js_ids = set(re.findall(r'id:\s*"([^"]+)"', m.group(1)))
    py_ids = {v.value for v in ReleaseType} - {ReleaseType.VARIOUS.value}
    assert js_ids == py_ids, (
        f"RELEASE_FILTERS drift: JS={js_ids}, Python={py_ids}"
    )
    assert set(_RELEASE_FILTER_LABELS) == py_ids


def test_artist_url_patterns_cover_artist_pages():
    text = (FIREFOX_DIR / "background.js").read_text(encoding="utf-8")
    m = re.search(
        r"const ARTIST_URL_PATTERNS = \[(.*?)\];", text, re.DOTALL
    )
    assert m, "ARTIST_URL_PATTERNS not found in background.js"
    patterns = re.findall(r'"([^"]+)"', m.group(1))
    assert patterns, "ARTIST_URL_PATTERNS is empty"
    for pattern in patterns:
        assert pattern.startswith("*://music.youtube.com/"), pattern
        path = pattern.split("music.youtube.com", 1)[1].rstrip("*")
        url = f"https://music.youtube.com{path}test"
        assert Router._is_artist_page(url), (
            f"artist pattern {pattern!r} not recognized by "
            f"Router._is_artist_page (url={url!r})"
        )


def test_action_onclicked_listener_removed():
    for ext_dir in (FIREFOX_DIR, CHROME_DIR):
        text = (ext_dir / "background.js").read_text(encoding="utf-8")
        assert "action.onClicked.addListener" not in text


def test_manifests_request_notifications_permission():
    for ext_dir in (FIREFOX_DIR, CHROME_DIR):
        data = _read_json(ext_dir / "manifest.json")
        assert "notifications" in data["permissions"], ext_dir.name


def test_manifest_icon_files_exist():
    for ext_dir in (FIREFOX_DIR, CHROME_DIR):
        data = _read_json(ext_dir / "manifest.json")
        names = set(data["icons"].values())
        names |= set(data.get("action", {}).get("default_icon", {}).values())
        for name in sorted(names):
            assert (ext_dir / name).is_file(), (
                f"{ext_dir.name}: manifest references missing {name}"
            )


def test_manifests_have_matching_icons():
    chrome = _read_json(CHROME_DIR / "manifest.json")
    firefox = _read_json(FIREFOX_DIR / "manifest.json")
    assert chrome["icons"] == firefox["icons"]
    assert chrome["icons"]["96"] == "icon-96.png"
    assert chrome["icons"]["128"] == "icon.png"


def test_background_js_has_notification_helper():
    text = (FIREFOX_DIR / "background.js").read_text(encoding="utf-8")
    assert "NOTIFICATION_TTL_MS" in text
    assert "function announce(" in text
    assert "api.create(id, options)" in text
    assert "Riptheca rejected: " in text


def test_notification_ttl_is_three_seconds():
    for ext_dir in (FIREFOX_DIR, CHROME_DIR):
        text = (ext_dir / "background.js").read_text(
            encoding="utf-8"
        )
        assert (
            "const NOTIFICATION_TTL_MS = 3000;" in text
        ), ext_dir.name


def test_notifications_only_from_send_download():
    text = (FIREFOX_DIR / "background.js").read_text(encoding="utf-8")
    start = text.index("async function sendDownload(")
    end = text.index("async function createMenus()")
    body = text[start:end]
    server_down = (
        'announce("Riptheca server is not running. '
        'Start Riptheca and try again.")'
    )
    assert server_down in body
    assert 'announce("Added to queue (' in body
    assert "announce(detail)" in body
    marker = "browserApi.contextMenus.onClicked.addListener"
    assert "announce(" not in text[text.index(marker) :]
