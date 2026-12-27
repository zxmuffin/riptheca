"""Tests for resolvers.ytmusic_client."""

from __future__ import annotations

import logging

import pytest
import requests

from core.interfaces import IConfig
from resolvers.ytmusic_client import (
    _collect_browse_ids,
    _continuation_token,
    _detect_category,
    _http_timeout,
    _load_view_all,
    _section_browse_id,
    create_ytmusic_client,
    get_artist_catalog,
)


def make_config(mocker, **values):
    config = mocker.Mock(spec=IConfig)
    config.get.side_effect = lambda key, default=None: values.get(key, default)
    return config


def enable_ytmusic(mocker):
    return mocker.patch("resolvers.ytmusic_client.YTMusic")


def make_client(mocker):
    return mocker.Mock()


def make_section(title, browse_id=None, params=None, items=()):
    header = {
        "musicCarouselShelfBasicHeaderRenderer": {
            "title": {"runs": [{"text": title}]},
        }
    }
    endpoint = {}
    if browse_id:
        endpoint["browseId"] = browse_id
    if params:
        endpoint["params"] = params
    if endpoint:
        header["musicCarouselShelfBasicHeaderRenderer"][
            "moreContentButton"
        ] = {
            "buttonRenderer": {
                "navigationEndpoint": {"browseEndpoint": endpoint}
            }
        }
    return {
        "musicCarouselShelfRenderer": {
            "header": header,
            "contents": [{"browseId": item} for item in items],
        }
    }


def make_sections_response(*sections):
    return {"sectionListRenderer": {"contents": list(sections)}}


def make_items_response(*ids, continuation=None):
    response = {
        "musicShelfRenderer": {
            "contents": [{"browseId": item} for item in ids]
        }
    }
    if continuation:
        response["continuations"] = [{"continuation": continuation}]
    return response


# --- create_ytmusic_client ------------------------------------

def test_create_client_none_mode(mocker):
    fake = enable_ytmusic(mocker)
    config = make_config(mocker, ytmusic_auth="none")
    create_ytmusic_client(config)
    fake.assert_called_once_with(requests_session=mocker.ANY)


def test_create_client_empty_mode(mocker):
    fake = enable_ytmusic(mocker)
    config = make_config(mocker, ytmusic_auth="")
    create_ytmusic_client(config)
    fake.assert_called_once_with(requests_session=mocker.ANY)


def test_create_client_file_mode(mocker):
    fake = enable_ytmusic(mocker)
    config = make_config(
        mocker, ytmusic_auth="file", ytmusic_auth_file="/path/auth.json"
    )
    create_ytmusic_client(config)
    fake.assert_called_once_with(
        "/path/auth.json", requests_session=mocker.ANY
    )


def test_create_client_file_mode_without_path_falls_back(mocker, caplog):
    fake = enable_ytmusic(mocker)
    config = make_config(mocker, ytmusic_auth="file", ytmusic_auth_file="")
    with caplog.at_level(logging.WARNING):
        create_ytmusic_client(config)
    fake.assert_called_once_with(requests_session=mocker.ANY)
    assert "anonymous mode" in caplog.text


def test_create_client_browser_mode_falls_back(mocker, caplog):
    fake = enable_ytmusic(mocker)
    config = make_config(mocker, ytmusic_auth="browser")
    with caplog.at_level(logging.WARNING):
        create_ytmusic_client(config)
    fake.assert_called_once_with(requests_session=mocker.ANY)
    assert "anonymous mode" in caplog.text


def test_create_client_unknown_mode_no_warning(mocker, caplog):
    fake = enable_ytmusic(mocker)
    config = make_config(mocker, ytmusic_auth="unknown")
    with caplog.at_level(logging.WARNING):
        create_ytmusic_client(config)
    fake.assert_called_once_with(requests_session=mocker.ANY)
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_create_client_without_library(mocker):
    mocker.patch("resolvers.ytmusic_client.YTMusic", None)
    config = make_config(mocker, ytmusic_auth="none")
    with pytest.raises(RuntimeError, match="not installed"):
        create_ytmusic_client(config)


# --- _continuation_token --------------------------------------

def test_continuation_token_classic_format():
    response = {
        "continuations": [
            {"nextContinuationData": {"continuation": "tok1"}}
        ]
    }
    assert _continuation_token(response) == "tok1"


def test_continuation_token_command_format():
    response = {
        "continuationItemRenderer": {
            "continuationEndpoint": {
                "continuationCommand": {"token": "tok2"}
            }
        }
    }
    assert _continuation_token(response) == "tok2"


def test_continuation_token_browse_section_list_reload():
    response = {
        "browseSectionListReloadEndpoint": {
            "continuation": {
                "reloadContinuationData": {"continuation": "tok"}
            }
        }
    }
    assert _continuation_token(response) == "tok"


def test_continuation_token_no_continuation():
    assert _continuation_token({"musicShelfRenderer": {}}) is None


def test_continuation_token_empty_string_is_none():
    response = {"continuations": [{"continuation": ""}]}
    assert _continuation_token(response) is None


# --- _collect_browse_ids --------------------------------------

def test_collect_browse_ids_from_music_shelf_renderer():
    node = {
        "musicShelfRenderer": {
            "contents": [
                {
                    "musicResponsiveListItemRenderer": {
                        "navigationEndpoint": {
                            "browseEndpoint": {"browseId": "MPREb_x"}
                        }
                    }
                }
            ]
        }
    }
    assert _collect_browse_ids(node) == ["MPREb_x"]


def test_continuation_token_collects_ids_in_one_walk():
    response = {
        "contents": [
            {"browseId": "MPREb_a"},
            {"browseId": "MPREb_b"},
            {"browseId": "MPREb_a"},
        ],
        "continuationItemRenderer": {
            "continuationEndpoint": {
                "continuationCommand": {"token": "tok"}
            }
        },
    }
    ids = []
    token = _continuation_token(response, ids=ids)
    assert token == "tok"
    assert ids == ["MPREb_a", "MPREb_b"]


# --- _detect_category -----------------------------------------

def test_detect_category_ignores_new_releases():
    assert _detect_category("New releases") is None
    assert _detect_category("Singles & EP") == "singles"
    assert _detect_category("Albums") == "albums"


# --- _load_view_all -------------------------------------------

def test_detect_category_matches_localized_titles():
    assert _detect_category(
        "\u0410\u043b\u044c\u0431\u043e\u043c\u044b"
    ) == "albums"
    assert _detect_category(
        "\u0421\u0438\u043d\u0433\u043b\u044b \u0438 \u0432\u044b\u043f\u0443\u0441\u043a\u0438"
    ) == "singles"

def test_load_view_all_uses_browse_id_and_params(mocker):
    first = make_items_response("MPREb_a", continuation="tok")
    second = make_items_response("MPREb_b")
    client = mocker.Mock()
    client._send_request.side_effect = [first, second]
    items = _load_view_all(client, "MPADUC", "p1", max_pages=1)
    assert items == ["MPREb_a", "MPREb_b"]
    assert client._send_request.call_args_list[0].args[1] == {
        "browseId": "MPADUC",
        "params": "p1",
    }


def test_load_view_all_continuation_is_token_only(mocker):
    first = make_items_response("MPREb_a", continuation="tok")
    second = make_items_response("MPREb_b")
    client = mocker.Mock()
    client._send_request.side_effect = [first, second]
    _load_view_all(client, "MPADUC", "p1", max_pages=1)
    assert client._send_request.call_args_list[1].args[1] == {
        "continuation": "tok"
    }


# --- get_artist_catalog ---------------------------------------

def test_get_artist_catalog_uses_section_sections(mocker):
    enable_ytmusic(mocker)
    sections = make_sections_response(
        make_section("Albums", browse_id="MPADUC_albums", params="p1"),
        make_section(
            "Singles & EP", browse_id="MPADUC_singles", params="p2"
        ),
    )
    responses = {
        "p1": make_items_response("MPREb_a", "MPREb_c"),
        "p2": make_items_response("MPREb_b"),
    }
    client = make_client(mocker)

    def _send_request(endpoint, payload):
        if "params" in payload:
            return responses[payload["params"]]
        return sections

    client._send_request.side_effect = _send_request
    catalog = get_artist_catalog(client, "UCabc")
    assert catalog["channel_id"] == "UCabc"
    assert catalog["albums"]["params"] == "p1"
    assert catalog["albums"]["browse_id"] == "MPADUC_albums"
    assert catalog["albums"]["items"] == ["MPREb_a", "MPREb_c"]
    assert catalog["singles"]["params"] == "p2"
    assert catalog["singles"]["items"] == ["MPREb_b"]
    first_payload = client._send_request.call_args_list[0].args[1]
    assert first_payload == {"browseId": "UCabc"}


def test_get_artist_catalog_uses_section_browse_id(mocker):
    enable_ytmusic(mocker)
    sections = make_sections_response(
        make_section("Albums", browse_id="MPADUC_xyz", params="p1")
    )
    client = make_client(mocker)
    view_all_payloads = []

    def _send_request(endpoint, payload):
        if "params" in payload:
            view_all_payloads.append(payload)
            return make_items_response("MPREb_a")
        return sections

    client._send_request.side_effect = _send_request
    get_artist_catalog(client, "UCabc")
    assert view_all_payloads[0]["browseId"] == "MPADUC_xyz"
    assert view_all_payloads[0]["browseId"] != "UCabc"


def test_get_artist_catalog_handles_continuation(mocker):
    enable_ytmusic(mocker)
    sections = make_sections_response(
        make_section("Albums", browse_id="MPADUC_albums", params="p1")
    )
    client = make_client(mocker)

    def _send_request(endpoint, payload):
        if "continuation" in payload:
            return make_items_response("MPREb_b")
        if "params" in payload:
            return make_items_response("MPREb_a", continuation="tok1")
        return sections

    client._send_request.side_effect = _send_request
    catalog = get_artist_catalog(client, "UCabc")
    assert catalog["albums"]["items"] == ["MPREb_a", "MPREb_b"]


def test_get_artist_catalog_continuation_payload_is_token_only(mocker):
    enable_ytmusic(mocker)
    sections = make_sections_response(
        make_section("Albums", browse_id="MPADUC_albums", params="p1")
    )
    continuation_payloads = []
    client = make_client(mocker)

    def _send_request(endpoint, payload):
        if "continuation" in payload:
            continuation_payloads.append(payload)
            return make_items_response("MPREb_b")
        if "params" in payload:
            return make_items_response("MPREb_a", continuation="tok1")
        return sections

    client._send_request.side_effect = _send_request
    get_artist_catalog(client, "UCabc")
    assert continuation_payloads == [{"continuation": "tok1"}]


def test_get_artist_catalog_section_without_browse_id_falls_back(
    mocker, caplog
):
    enable_ytmusic(mocker)
    sections = make_sections_response(
        make_section("Albums", items=("MPREb_a",))
    )
    client = make_client(mocker)
    client._send_request.return_value = sections
    with caplog.at_level(logging.INFO):
        catalog = get_artist_catalog(client, "UCabc")
    assert client._send_request.call_count == 1
    assert catalog["albums"]["items"] == ["MPREb_a"]
    assert "No browse_id" in caplog.text
    assert not [
        rec for rec in caplog.records if rec.levelno >= logging.WARNING
    ]


def test_get_artist_catalog_no_sections_raises(mocker):
    enable_ytmusic(mocker)
    client = make_client(mocker)
    client._send_request.return_value = {
        "sectionListRenderer": {"contents": []}
    }
    with pytest.raises(ValueError, match="Failed to fetch artist"):
        get_artist_catalog(client, "UCabc")


def test_get_artist_catalog_no_section_list_raises(mocker):
    enable_ytmusic(mocker)
    client = make_client(mocker)
    client._send_request.return_value = {}
    with pytest.raises(ValueError, match="Failed to fetch artist"):
        get_artist_catalog(client, "UCabc")


def test_get_artist_catalog_fallback_on_view_all_error(mocker, caplog):
    enable_ytmusic(mocker)
    mocker.patch(
        "resolvers.ytmusic_client.retry_call",
        side_effect=lambda fn: fn(),
    )
    sections = make_sections_response(
        make_section(
            "Albums",
            browse_id="MPADUC_albums",
            params="p1",
            items=("MPREb_a",),
        )
    )
    client = make_client(mocker)

    def _send_request(endpoint, payload):
        if "params" in payload:
            raise Exception("network boom")
        return sections

    client._send_request.side_effect = _send_request
    with caplog.at_level(logging.WARNING):
        catalog = get_artist_catalog(client, "UCabc")
    assert catalog["albums"]["items"] == ["MPREb_a"]
    assert "View all failed" in caplog.text


def test_http_timeout_default_and_invalid(mocker):
    assert _http_timeout(None) == 10.0
    config = make_config(mocker, ytmusic_http_timeout=15)
    assert _http_timeout(config) == 15.0
    config = make_config(mocker, ytmusic_http_timeout=0)
    assert _http_timeout(config) == 10.0
    config = make_config(mocker, ytmusic_http_timeout="garbage")
    assert _http_timeout(config) == 10.0


def test_create_client_passes_requests_session(mocker):
    fake = enable_ytmusic(mocker)
    config = make_config(mocker, ytmusic_auth="none")
    create_ytmusic_client(config)
    session = fake.call_args.kwargs["requests_session"]
    assert isinstance(session, requests.Session)
    assert session.request.keywords["timeout"] == 10.0


def test_get_artist_catalog_parallel_categories(mocker):
    enable_ytmusic(mocker)
    sections = make_sections_response(
        make_section(
            "Albums", browse_id="MPADUC_albums", params="p1"
        ),
        make_section(
            "Singles & EP",
            browse_id="MPADUC_singles",
            params="p2",
        ),
    )
    client = make_client(mocker)

    def _send_request(endpoint, payload):
        if payload.get("params") == "p1":
            return make_items_response("MPREb_a")
        if payload.get("params") == "p2":
            return make_items_response("MPREb_b")
        return sections

    client._send_request.side_effect = _send_request
    catalog = get_artist_catalog(client, "UCabc")
    assert catalog["albums"]["items"] == ["MPREb_a"]
    assert catalog["singles"]["items"] == ["MPREb_b"]


def test_section_browse_id_direct_fallback():
    assert (
        _section_browse_id({"browseId": "MPADUC_direct"})
        == "MPADUC_direct"
    )
    header_block = {
        "header": {
            "moreContentButton": {
                "buttonRenderer": {
                    "navigationEndpoint": {
                        "browseEndpoint": {
                            "browseId": "MPADUC_header"
                        }
                    }
                }
            }
        }
    }
    assert _section_browse_id(header_block) == "MPADUC_header"


def test_detect_category_latest_episodes_not_singles():
    assert _detect_category("Latest episodes") is None


def test_detect_category_albums_plural():
    assert _detect_category("albums") == "albums"


def test_detect_category_singles_plural():
    assert _detect_category("singles & eps") == "singles"


def test_detect_category_ep_word_boundary():
    assert _detect_category("ep") == "singles"
    assert _detect_category("episodes") is None


def test_load_view_all_breaks_when_no_new_items(mocker):
    first = make_items_response(
        "MPREb_a", "MPREb_b", continuation="tok"
    )
    second = make_items_response(
        "MPREb_a", "MPREb_b", continuation="tok"
    )
    client = mocker.Mock()
    client._send_request.side_effect = [first, second]
    items = _load_view_all(client, "MPADUC", "p1", max_pages=20)
    assert items == ["MPREb_a", "MPREb_b"]
    assert client._send_request.call_count == 2


def test_load_view_all_stops_when_token_is_none(mocker):
    first = make_items_response("MPREb_a", continuation="tok")
    second = make_items_response("MPREb_b")
    client = mocker.Mock()
    client._send_request.side_effect = [first, second]
    items = _load_view_all(client, "MPADUC", "p1", max_pages=20)
    assert items == ["MPREb_a", "MPREb_b"]
    assert client._send_request.call_count == 2
