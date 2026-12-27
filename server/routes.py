"""Flask route registration for the Riptheca HTTP server."""

from __future__ import annotations

from urllib.parse import urlsplit

from flask import jsonify, request

from core.models import DownloadMode

_EXTENSION_ORIGIN_PREFIXES = ("chrome-extension://", "moz-extension://")
_VALID_VIDEO_SORTS = frozenset({None, "res,br", "res,fps"})
# ReleaseType values an artist request may narrow to (ADR 0018).
_VALID_RELEASE_FILTERS = frozenset({None, "album", "ep", "single"})
# Advisory only: one WARNING per pending burst, no request is rejected.
_PENDING_WARN_THRESHOLD = 100


def _is_allowed_origin(origin: str) -> bool:
    """Return True when the browser origin is trusted.

    Trust boundary (ADR 0009): the side-loaded extension is the only
    browser client; web pages (including YouTube) get no CORS grant.
    """
    if not origin:
        return False
    return origin.startswith(_EXTENSION_ORIGIN_PREFIXES)


def register_routes(app, server) -> None:
    """Attach after_request + /test, /download, /status(es) to app."""

    @app.after_request
    def add_cors_headers(response):
        origin = request.headers.get("Origin", "")
        if _is_allowed_origin(origin):
            response.headers["Access-Control-Allow-Origin"] = origin
            response.headers["Access-Control-Allow-Headers"] = "Content-Type"
            response.headers["Access-Control-Allow-Methods"] = "POST, OPTIONS, GET"
            response.headers["Vary"] = "Origin"
        return response

    @app.route("/test", methods=["POST", "GET", "OPTIONS"])
    def test():
        return jsonify({"status": "ok"}), 200

    @app.route("/download", methods=["POST", "OPTIONS"])
    def download():
        if request.method == "OPTIONS":
            return "", 200

        # None (empty/malformed body) or non-object JSON -> invalid.
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify({"error": "Invalid JSON"}), 400

        url = data.get("url")
        if not isinstance(url, str) or not url.strip():
            return jsonify({"error": "URL is required"}), 400
        url = url.strip()
        parsed = urlsplit(url)
        if (
            parsed.scheme.lower() not in ("http", "https")
            or not parsed.netloc
        ):
            return jsonify({"error": "Invalid URL"}), 400

        context_artist = data.get("context_artist")
        if (
            not isinstance(context_artist, str)
            or not context_artist.strip()
        ):
            context_artist = None
        else:
            context_artist = context_artist.strip()

        mode_str = data.get("mode", "audio")
        try:
            mode = DownloadMode(str(mode_str).lower())
        except ValueError:
            return (
                jsonify({"error": f"Invalid mode: {mode_str}"}),
                400,
            )

        quality = data.get("quality")
        if not quality:
            quality = (
                "mp3" if mode == DownloadMode.AUDIO else "BESTp"
            )
        if not isinstance(quality, str):
            return (
                jsonify({"error": f"Invalid quality: {quality}"}),
                400,
            )

        video_sort = data.get("video_sort")
        if video_sort is not None and not isinstance(video_sort, str):
            return (
                jsonify(
                    {"error": f"Invalid video_sort: {video_sort}"}
                ),
                400,
            )
        if video_sort not in _VALID_VIDEO_SORTS:
            return (
                jsonify(
                    {"error": f"Invalid video_sort: {video_sort}"}
                ),
                400,
            )

        release_filter = data.get("release_filter")
        if release_filter is not None and not isinstance(
            release_filter, str
        ):
            return (
                jsonify(
                    {
                        "error": f"Invalid release_filter: "
                        f"{release_filter}"
                    }
                ),
                400,
            )
        if isinstance(release_filter, str):
            release_filter = release_filter.strip().lower() or None
        if release_filter not in _VALID_RELEASE_FILTERS:
            return (
                jsonify(
                    {"error": f"Invalid release_filter: {release_filter}"}
                ),
                400,
            )

        if server._shutdown_event.is_set():
            return (
                jsonify({"error": "Server is shutting down"}),
                503,
            )

        if server._has_active_prompt() or server.is_scanning():
            queued_for_scan = (
                server.is_scanning()
                and not server._has_active_prompt()
            )
            overflow = False
            with server._pending_lock:
                server._pending_tasks.append(
                    (
                        url, mode, quality, video_sort,
                        context_artist, release_filter,
                    )
                )
                overflow = (
                    len(server._pending_tasks)
                    == _PENDING_WARN_THRESHOLD + 1
                )
            if overflow:
                server.progress.log(
                    "warning",
                    "More than "
                    f"{_PENDING_WARN_THRESHOLD} requests are queued — "
                    "is a prompt waiting for an answer?",
                )
            # Prompt or scan may have resolved between check and append.
            if (
                not server._has_active_prompt()
                and not server.is_scanning()
            ):
                server.flush_pending_tasks()
            message = (
                "Queued pending scan"
                if queued_for_scan
                else "Queued pending user input"
            )
            return (
                jsonify(
                    {
                        "status": "accepted",
                        "message": message,
                    }
                ),
                202,
            )

        task = server._submit_download(
            url, mode, quality, video_sort, context_artist,
            release_filter,
        )
        return (
            jsonify(
                {
                    "status": "accepted",
                    "task_id": task.id,
                    "message": "Download started",
                }
            ),
            202,
        )

    @app.route("/status", methods=["GET"])
    def status_all():
        return jsonify({"tasks": server.tasks.snapshot()}), 200

    @app.route("/status/<task_id>", methods=["GET"])
    def status_one(task_id: str):
        snapshot = server.tasks.get_snapshot(task_id)
        if snapshot is None:
            return (
                jsonify({"error": f"Unknown task: {task_id}"}),
                404,
            )
        return jsonify(snapshot), 200
