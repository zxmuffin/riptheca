"""Helpers shared by integration-test modules."""

from __future__ import annotations

import io
import json
import time
from pathlib import Path
from unittest.mock import Mock

import pytest

from server.task_registry import TaskStatus


def arg_value(args, flag):
    """Return the token following ``flag`` in ``args`` or None."""
    try:
        return args[args.index(flag) + 1]
    except (ValueError, IndexError):
        return None


def print_pairs(args):
    """Return (field, path) pairs parsed from --print-to-file arguments."""
    pairs = []
    for index, token in enumerate(args):
        if token == "--print-to-file" and index + 2 < len(args):
            pairs.append((args[index + 1], args[index + 2]))
    return pairs


def fake_png_bytes():
    """Return a tiny valid PNG as bytes."""
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (2, 2), color=(200, 30, 30)).save(buffer, format="PNG")
    return buffer.getvalue()


def _date_for(dates, out_path):
    if not out_path:
        return "NA"
    name = Path(out_path).name
    for marker, value in (dates or {}).items():
        if marker in name:
            return value
    return "NA"


def install_popen(
    mocker,
    *,
    returncode=0,
    stdout_lines=None,
    dates=None,
    wait_event=None,
    wait_seconds=None,
    raise_on_call=None,
    on_call=None,
):
    """Patch subprocess.Popen used by the downloader; return the mock."""
    lines = list(stdout_lines or [])

    def _side_effect(args, **kwargs):
        if raise_on_call is not None:
            raise raise_on_call
        out_path = arg_value(args, "-o")
        if out_path:
            target = Path(out_path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"fake audio")
        for field, target_path in print_pairs(args):
            if field == "after_move:filepath":
                value = out_path or "NA"
            elif field == "upload_date":
                value = _date_for(dates, out_path)
            else:
                value = "NA"
            try:
                Path(target_path).write_text(value, encoding="utf-8")
            except OSError:
                pass
        proc = Mock()
        proc.stdout = iter(lines)
        proc.returncode = returncode
        proc.kill = Mock()
        if wait_event is not None:
            proc.wait = Mock(side_effect=lambda: wait_event.wait(10))
        elif wait_seconds is not None:
            proc.wait = Mock(side_effect=lambda: time.sleep(wait_seconds))
        else:
            proc.wait = Mock(return_value=None)
        if on_call is not None:
            on_call(proc)
        return proc

    return mocker.patch(
        "downloader.ytdlp_downloader.subprocess.Popen",
        side_effect=_side_effect,
    )


def install_run(mocker, *, data=None, exc=None):
    """Patch subprocess.run used by resolvers; return the mock."""
    if exc is not None:
        return mocker.patch("subprocess.run", side_effect=exc)
    stdout = json.dumps(data) if isinstance(data, dict) else (data or "")
    result = Mock()
    result.stdout = stdout
    result.returncode = 0
    result.stderr = ""
    return mocker.patch("subprocess.run", return_value=result)


def wait_for_task(registry, task_id, timeout=8.0):
    """Block until the task reaches a terminal state; fail on timeout."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        record = registry.get(task_id)
        if record is not None and record.status in (
            TaskStatus.COMPLETED,
            TaskStatus.FAILED,
        ):
            return record
        time.sleep(0.02)
    pytest.fail(f"task {task_id} did not finish within {timeout}s")


def wait_until(predicate, timeout=5.0, message="condition was not met"):
    """Poll ``predicate`` until it returns truthy; fail on timeout."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    pytest.fail(message)


def post_download(client, url, mode="audio", quality="mp3"):
    """POST /download and return the Flask response."""
    return client.post(
        "/download", json={"url": url, "mode": mode, "quality": quality}
    )


def start_download(client, url, mode="audio", quality="mp3"):
    """POST /download, assert 202, return the task id."""
    response = post_download(client, url, mode=mode, quality=quality)
    assert response.status_code == 202, response.get_data(as_text=True)
    return response.get_json()["task_id"]


def make_album_browse(
    browse_id,
    title,
    artist,
    *,
    year="2021",
    tracks=None,
    release_type="Album",
    thumbnail="https://x/cover.png",
):
    """Build a ytmusicapi-style album payload."""
    return {
        "title": title,
        "artists": [{"name": artist}],
        "year": year,
        "type": release_type,
        "thumbnails": [{"url": thumbnail, "width": 500}],
        "tracks": list(tracks or []),
    }


def make_track(video_id, title, number):
    return {"videoId": video_id, "title": title, "trackNumber": number}


def make_artist_catalog_response(browse_ids, *, title="Albums"):
    """Build a browse response exposing ``MPREb_*`` album ids."""
    contents = [
        {
            "musicCarouselShelfRenderer": {
                "header": {
                    "musicCarouselShelfBasicHeaderRenderer": {
                        "title": {"runs": [{"text": title}]}
                    }
                },
                "contents": [
                    {
                        "musicTwoRowItemRenderer": {
                            "navigationEndpoint": {
                                "browseEndpoint": {"browseId": bid}
                            }
                        }
                    }
                    for bid in browse_ids
                ],
            }
        }
    ]
    return {
        "contents": {
            "singleColumnBrowseResultsRenderer": {
                "tabs": [
                    {
                        "tabRenderer": {
                            "content": {
                                "sectionListRenderer": {
                                    "contents": contents
                                }
                            }
                        }
                    }
                ]
            }
        }
    }


def make_playlist_payload(title, uploader, entries):
    """Build a yt-dlp --dump-single-json playlist payload."""
    return {
        "_type": "playlist",
        "title": title,
        "uploader": uploader,
        "entries": entries,
    }


def make_video_payload(url, title, uploader="Uploader", upload_date=None):
    payload = {
        "_type": "video",
        "webpage_url": url,
        "title": title,
        "uploader": uploader,
    }
    if upload_date is not None:
        payload["upload_date"] = upload_date
    return payload
