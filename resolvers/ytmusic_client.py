"""YouTube Music client factory and artist catalog resolver."""

from __future__ import annotations

import functools
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from typing import Any, List, Optional, Set

import requests

from core.interfaces import IConfig
from infra.config import read_float, read_int
from infra.retry import retry_call

try:
    from ytmusicapi import YTMusic
except ImportError:  # pragma: no cover - optional dependency
    YTMusic = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

DEFAULT_CATALOG_MAX_PAGES = 20

# Section title matchers. Localized (Cyrillic) shelf titles are
# kept as \u escapes so the source stays ASCII: "album",
# "singles", "singles and releases", "mini-album". The localized
# "new releases" root is intentionally omitted so that shelf does
# not match the singles matchers. Word boundaries keep "episodes"
# from matching "ep".
_ALBUM_RE = re.compile(
    r"\b(album|\u0430\u043b\u044c\u0431\u043e\u043c)\w*", re.IGNORECASE
)
_SINGLE_RE = re.compile(
    r"\b(single|singles|ep|eps|\u0441\u0438\u043d\u0433\u043b|"
    r"\u0441\u0438\u043d\u0433\u043b\u044b|"
    r"\u043c\u0438\u043d\u0438-\u0430\u043b\u044c\u0431\u043e\u043c)\b",
    re.IGNORECASE,
)

_SECTION_RENDERER_KEYS = (
    "musicCarouselShelfRenderer",
    "musicShelfRenderer",
    "gridRenderer",
)


def _http_timeout(config: Optional[IConfig]) -> float:
    """Return the ytmusicapi HTTP timeout in seconds (default 10)."""
    value = read_float(config, "ytmusic_http_timeout", 10.0)
    return value if value > 0 else 10.0


def _make_session(config: Optional[IConfig]) -> Any:
    """Create a Session whose request() always carries a timeout."""
    timeout = _http_timeout(config)
    session = requests.Session()
    session.request = functools.partial(
        session.request, timeout=timeout
    )
    return session


def create_ytmusic_client(config: IConfig) -> Any:
    """Build a YTMusic client from the configured auth mode."""
    if YTMusic is None:
        raise RuntimeError("ytmusicapi not installed")

    session = _make_session(config)
    auth_mode = str(
        config.get("ytmusic_auth", "none") or "none"
    ).lower().strip()

    if auth_mode == "file":
        auth_file = str(
            config.get("ytmusic_auth_file", "") or ""
        ).strip()
        if auth_file:
            return YTMusic(auth_file, requests_session=session)
        logger.warning(
            "ytmusic_auth=file but ytmusic_auth_file is empty; "
            "using anonymous mode"
        )
        return YTMusic(requests_session=session)

    if auth_mode == "browser":
        logger.warning(
            "ytmusic_auth=browser is not supported by ytmusicapi; "
            "using anonymous mode"
        )
        return YTMusic(requests_session=session)

    return YTMusic(requests_session=session)


def _catalog_max_pages(config: Optional[IConfig]) -> int:
    """Return the max number of continuation pages for a catalog."""
    pages = read_int(
        config, "catalog_max_pages", DEFAULT_CATALOG_MAX_PAGES
    )
    return pages if pages > 0 else DEFAULT_CATALOG_MAX_PAGES


def _locate(node: Any, key: str) -> Any:
    """Return the first truthy value stored under ``key`` in a nested tree."""
    if isinstance(node, dict):
        if key in node and node[key]:
            return node[key]
        for value in node.values():
            found = _locate(value, key)
            if found:
                return found
    elif isinstance(node, list):
        for value in node:
            found = _locate(value, key)
            if found:
                return found
    return None


def _continuation_token(response: Any) -> Optional[str]:
    """Return the first non-empty continuation token, if any.

    A single tree walk recognises the three known layouts so the response
    is not traversed three times. Priority is preserved: classic
    ``continuations[].continuation`` → ``continuationCommand.token`` →
    ``browseSectionListReloadEndpoint.continuation.reloadContinuationData
    .continuation``.
    """
    found: dict[str, str] = {}

    def walk(node: Any, in_classic: bool = False) -> None:
        if isinstance(node, dict):
            if in_classic and "classic" not in found:
                token = node.get("continuation")
                if isinstance(token, str) and token:
                    found["classic"] = token
            if "command" not in found:
                command = node.get("continuationCommand")
                if isinstance(command, dict):
                    token = command.get("token")
                    if isinstance(token, str) and token:
                        found["command"] = token
            if "reload" not in found:
                reload = node.get("browseSectionListReloadEndpoint")
                if isinstance(reload, dict):
                    inner = reload.get("continuation")
                    if isinstance(inner, dict):
                        token = inner.get(
                            "reloadContinuationData", {}
                        ).get("continuation")
                        if isinstance(token, str) and token:
                            found["reload"] = token
            continuations = node.get("continuations")
            if isinstance(continuations, list):
                for entry in continuations:
                    walk(entry, True)
            for key, value in node.items():
                if key == "continuations":
                    continue
                walk(value, in_classic)
        elif isinstance(node, list):
            for value in node:
                walk(value, in_classic)

    walk(response)
    return (
        found.get("classic")
        or found.get("command")
        or found.get("reload")
        or None
    )


def _collect_browse_ids(node: Any) -> List[str]:
    """Recursively collect unique ``MPREb_*`` ids from any JSON node."""
    found: List[str] = []
    seen: Set[str] = set()

    def walk(current: Any) -> None:
        if isinstance(current, dict):
            browse_id = current.get("browseId")
            if (
                isinstance(browse_id, str)
                and browse_id.startswith("MPREb_")
                and browse_id not in seen
            ):
                seen.add(browse_id)
                found.append(browse_id)
            for value in current.values():
                walk(value)
        elif isinstance(current, list):
            for value in current:
                walk(value)

    walk(node)
    return found


def _extend_unique(target: List[str], extra: Any) -> None:
    """Append items from ``extra`` to ``target`` without duplicates."""
    if not extra:
        return
    for item in extra:
        if item and item not in target:
            target.append(item)


def _extract_text(node: Any) -> str:
    """Return plain text from an InnerTube text node."""
    if isinstance(node, str):
        return node
    if isinstance(node, dict):
        simple = node.get("simpleText")
        if isinstance(simple, str) and simple:
            return simple
        runs = node.get("runs")
        if isinstance(runs, list):
            return "".join(
                run.get("text", "")
                for run in runs
                if isinstance(run, dict)
            )
    return ""


def _header_title(block: Any) -> str:
    """Return the shelf title text, or an empty string."""
    if not isinstance(block, dict):
        return ""
    header = _locate(block, "header")
    if isinstance(header, dict):
        for key in (
            "musicCarouselShelfBasicHeaderRenderer",
            "gridHeaderRenderer",
        ):
            holder = header.get(key)
            if isinstance(holder, dict):
                text = _extract_text(holder.get("title"))
                if text:
                    return text
        text = _extract_text(header.get("title"))
        if text:
            return text
    return _extract_text(block.get("title"))


def _section_block(section: Any) -> Optional[dict]:
    """Return the shelf renderer dict from a section list entry."""
    if not isinstance(section, dict):
        return None
    for key in _SECTION_RENDERER_KEYS:
        block = section.get(key)
        if isinstance(block, dict):
            return block
    return None


def _more_browse_endpoint(block: Any) -> Optional[dict]:
    """Return the shelf's view-all ``browseEndpoint``, if present."""
    if not isinstance(block, dict):
        return None
    header = _locate(block, "header")
    if not isinstance(header, dict):
        return None
    more = _locate(header, "moreContentButton")
    if not isinstance(more, dict):
        return None
    endpoint = _locate(more, "browseEndpoint")
    return endpoint if isinstance(endpoint, dict) else None


def _section_browse_id(block: Any) -> Optional[str]:
    """Return the section ``browseId`` (direct or from its header)."""
    if isinstance(block, dict):
        direct = block.get("browseId")
        if isinstance(direct, str) and direct:
            return direct
    endpoint = _more_browse_endpoint(block)
    if endpoint is None:
        return None
    browse_id = endpoint.get("browseId")
    return browse_id if isinstance(browse_id, str) and browse_id else None


def _section_params(block: Any) -> Optional[str]:
    """Return the section ``params`` from the block or its header."""
    if isinstance(block, dict):
        params = block.get("params")
        if isinstance(params, str) and params:
            return params
    endpoint = _more_browse_endpoint(block)
    if endpoint is None:
        return None
    params = endpoint.get("params")
    return params if isinstance(params, str) and params else None


def _detect_category(title: str) -> Optional[str]:
    """Map a shelf title to ``albums``/``singles`` or ``None``."""
    if _ALBUM_RE.search(title or ""):
        return "albums"
    if _SINGLE_RE.search(title or ""):
        return "singles"
    return None


def _load_view_all(
    client: Any,
    section_browse_id: str,
    params: Optional[str],
    max_pages: int,
) -> List[str]:
    """Load a full artist shelf via _send_request and continuations.

    The first request carries the section ``browseId`` (for example
    ``MPADUC...``) plus ``params``; every continuation request carries
    only ``{"continuation": token}``.
    """
    items: List[str] = []
    first_payload: dict = {"browseId": section_browse_id}
    if params:
        first_payload["params"] = params
    response = retry_call(
        lambda: client._send_request("browse", first_payload)
    )
    _extend_unique(items, _collect_browse_ids(response))
    token = _continuation_token(response)
    page_index = 1
    logger.info(
        "view-all %s: page %d → %d items, continuation=%s",
        section_browse_id,
        page_index,
        len(items),
        "yes" if token else "no",
    )

    while token and page_index <= max_pages:
        prev_size = len(items)
        payload = {"continuation": token}
        response = retry_call(
            lambda: client._send_request("browse", payload)
        )
        _extend_unique(items, _collect_browse_ids(response))
        token = _continuation_token(response)
        page_index += 1
        logger.info(
            "view-all %s: page %d → %d items, continuation=%s",
            section_browse_id,
            page_index,
            len(items),
            "yes" if token else "no",
        )
        if len(items) == prev_size:
            logger.info(
                "view-all %s: no new items, stopping",
                section_browse_id,
            )
            break

    return items


def get_artist_catalog(
    client: Any,
    channel_id: str,
    config: Optional[IConfig] = None,
) -> dict:
    """Return the full album and single catalog of an artist.

    The first browse request goes without ``params`` and returns a
    ``sectionListRenderer`` with all sections. For each section the
    title is classified into ``albums``/``singles``, and the section
    ``browseId`` is taken from the carousel title
    (``moreContentButton``). The full release list is then loaded via
    ``_load_view_all`` with continuation.
    """
    if YTMusic is None:
        raise RuntimeError("ytmusicapi not installed")

    response = retry_call(
        lambda: client._send_request(
            "browse", {"browseId": channel_id}
        )
    )
    section_list = _locate(response, "sectionListRenderer")
    if not isinstance(section_list, dict):
        raise ValueError(f"Failed to fetch artist: {channel_id}")

    sections = section_list.get("contents") or []
    if not isinstance(sections, list) or not sections:
        raise ValueError(f"Failed to fetch artist: {channel_id}")

    catalog = {
        "channel_id": channel_id,
        "albums": {"params": None, "browse_id": None, "items": []},
        "singles": {"params": None, "browse_id": None, "items": []},
    }
    max_pages = _catalog_max_pages(config)

    tasks: List[tuple] = []
    fallback_blocks: dict = {}

    for section in sections:
        block = _section_block(section)
        if block is None:
            continue
        title = _header_title(block)
        category = _detect_category(title)
        if category is None:
            continue
        params = _section_params(block)
        browse_id = _section_browse_id(block)
        logger.info(
            "artist section: title=%r, category=%s, browse_id=%r, params=%s",
            title,
            category,
            browse_id,
            "yes" if params else "no",
        )

        if not browse_id:
            # Absence of moreContentButton means "everything fits the
            # carousel" as often as it means "parse failed"; a warning
            # here cries wolf on every small catalogue.
            logger.info(
                "No browse_id for %s/%s; using visible results only",
                channel_id,
                category,
            )
            fallback_blocks.setdefault(category, []).append(block)
            continue

        if params:
            catalog[category]["params"] = params
        if not catalog[category]["browse_id"]:
            catalog[category]["browse_id"] = browse_id
        tasks.append((category, browse_id, params, block))

    def _load_one(task: tuple) -> tuple:
        category, browse_id, params, block = task
        try:
            items = _load_view_all(
                client, browse_id, params, max_pages=max_pages
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "View all failed for %s/%s: %s",
                channel_id,
                category,
                exc,
            )
            items = _collect_browse_ids(block)
        return category, items

    if len(tasks) <= 1:
        results = [_load_one(task) for task in tasks]
    else:
        with ThreadPoolExecutor(
            max_workers=2, thread_name_prefix="riptheca-catalog"
        ) as executor:
            futures = [
                executor.submit(_load_one, task) for task in tasks
            ]
            results = [future.result() for future in futures]

    for category, items in results:
        _extend_unique(catalog[category]["items"], items)

    for category, blocks in fallback_blocks.items():
        for block in blocks:
            _extend_unique(
                catalog[category]["items"],
                _collect_browse_ids(block),
            )

    return catalog


def get_playlist_tracks(
    client: Any,
    playlist_id: str,
    limit: Optional[int] = None,
) -> dict:
    """Return music-level track metadata for a YT Music playlist.

    ``get_playlist`` yields the music records (title, artists,
    videoType) for every entry, which is what filenames must be
    built from; the flat yt-dlp listing exposes YouTube video
    titles instead. ``limit`` is forwarded to ytmusicapi so a
    dynamic mix stops paging at the cap the flat path uses.
    """
    if YTMusic is None:
        raise RuntimeError("ytmusicapi not installed")
    extra = {"limit": limit} if limit else {}
    data = retry_call(
        lambda: client.get_playlist(playlist_id, **extra)
    )
    if not isinstance(data, dict) or not data.get("tracks"):
        raise ValueError(
            f"Playlist not found or empty: {playlist_id}"
        )
    return data
