"""What ``find_ui``'s catalogue says to do with a ``guide_ref`` / ``find_ref`` works.

``find_ui`` hands out ``guide_ref`` and ``find_ref`` as ``{action_id, params}``.
``guide_start`` takes actions as ``{id, params, note?}`` (``additionalProperties:
false``), and the gateway's catalog (``guide_catalog.validate_actions``) refuses
any other field. The catalogue (``mcp_guide_tool_list``) is the only place the
Bot learns how one becomes the other, so it must name that rename, never say
"as-is".
"""

from __future__ import annotations

import json
import re
from typing import Any

import jsonschema
import pytest

from kiro_crew import guide_app_show, guide_catalog, mcp_guide, ui_index
from kiro_crew.mcp_guide_tool_list import _tool_definitions
from kiro_crew.ui_index_match import INDEX_PATH

#: One result of each ref find_ui builds itself (a planned ui.show walk, a
#: setting's settings.show, a ui.find of a control with no planned walk), and
#: one location whose own binding it hands out unchanged (mcp.open_add, no params).
_INDEX_CASES = [
    ("older sessions", "chat.older-sessions", "guide_ref"),
    ("response verbosity", "setting:chat.response-verbosity", "guide_ref"),
    ("add custom mcp server", "mcp.add-custom", "guide_ref"),
    ("add schedule", "schedule.add-job", "find_ref"),
]

#: An installed app's declared guide target, for the app.show ref.
_APP = "some-app"
_APP_TARGETS = {"export": {"label": "Export", "page": "/reports"}}


def _tools() -> dict[str, dict[str, Any]]:
    return {t["name"]: t for t in _tool_definitions()}


def _index_ref(query: str, location_id: str, kind: str) -> dict[str, Any]:
    hit = next(r for r in ui_index.find_ui(query, "en")["results"] if r["id"] == location_id)
    ref: dict[str, Any] = hit[kind]
    return ref


def _app_ref() -> dict[str, Any]:
    (row,) = guide_app_show.matching_targets(_APP, _APP_TARGETS, [re.compile("export")])
    ref: dict[str, Any] = row["guide_ref"]
    return ref


def _packaged_bindings() -> list[dict[str, Any]]:
    """Every location's own guide_ref in the packaged index, as find_ui hands it out."""
    index = json.loads(INDEX_PATH.read_text(encoding="utf-8"))
    return [loc["guide_ref"] for loc in index["locations"] if "guide_ref" in loc]


def _refs() -> list[dict[str, Any]]:
    return [_index_ref(*case) for case in _INDEX_CASES] + _packaged_bindings() + [_app_ref()]


def _validate(actions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The gateway's own catalog check, with the app's targets declared."""
    return guide_catalog.validate_actions(
        actions, app_targets=lambda name: _APP_TARGETS if name == _APP else None
    )


def _as_the_catalogue_says(ref: dict[str, Any]) -> dict[str, Any]:
    """The action find_ui's description tells a Bot to build from a ref."""
    action: dict[str, Any] = {"id": ref["action_id"]}
    if "params" in ref:
        action["params"] = ref["params"]
    return action


def test_every_ref_is_an_action_id_with_params() -> None:
    assert _packaged_bindings(), "the packaged index holds no binding to check"
    for ref in _refs():
        assert isinstance(ref.get("action_id"), str) and set(ref) <= {"action_id", "params"}, ref


def test_a_ref_passed_as_is_is_refused_by_the_gateway_catalog() -> None:
    """The premise: the gateway refuses a ref passed unchanged."""
    for ref in _refs():
        with pytest.raises(guide_catalog.GuideCatalogError, match="unknown field 'action_id'"):
            _validate([ref])


def _ref_sentences(text: str) -> list[str]:
    """The sentences and clauses of *text* that tell the agent what to do with a ref."""
    parts = re.split(r"(?<=[.;])\s+", text)
    return [p for p in parts if "guide_start" in p and ("guide_ref" in p or "find_ref" in p)]


def test_the_catalogue_names_the_rename_for_each_ref_and_never_says_as_is() -> None:
    tools = _tools()
    told = _ref_sentences(tools["find_ui"]["description"])
    for ref_name in ("a guide_ref is", "find_ref: a ui.find action"):
        (said,) = [p for p in told if ref_name in p]
        assert "{id: its action_id, params: its params}" in said, said
    for said in told:
        assert "as-is" not in said, "find_ui says to pass a ref unchanged; guide_start refuses it"
    item = tools["guide_start"]["inputSchema"]["properties"]["actions"]["items"]
    assert "action_id" in item["properties"]["id"]["description"]


def test_the_action_the_catalogue_describes_is_accepted_by_the_gateway_catalog() -> None:
    schema = _tools()["guide_start"]["inputSchema"]
    for ref in _refs():
        action = _as_the_catalogue_says(ref)
        jsonschema.Draft202012Validator(schema).validate({"actions": [action]})
        (record,) = _validate([action])
        assert record["id"] == ref["action_id"]


@pytest.fixture
def gateway(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """``POST /api/guide/agent/start`` answered by the gateway's own catalog check."""
    sent: list[dict[str, Any]] = []

    def post(path: str, body: dict[str, Any], **_kw: Any) -> dict[str, Any]:
        assert path == "/api/guide/agent/start"
        sent.append(body)
        try:
            _validate(body["actions"])
        except guide_catalog.GuideCatalogError as exc:
            return {"error": exc.message, "code": exc.code}
        return {"guide_id": "g_test", "status": "offered", "delivered_clients": 1}

    monkeypatch.setattr(mcp_guide, "_strict_session_key", lambda: ("sk-test", ""))
    monkeypatch.setattr(mcp_guide, "_post", post)
    monkeypatch.setattr(mcp_guide, "_dashboard_ui_lang", lambda: None)
    return sent


@pytest.mark.parametrize(("query", "location_id", "kind"), _INDEX_CASES)
def test_guide_start_shows_no_card_for_a_ref_as_is_and_offers_the_described_action(
    query: str, location_id: str, kind: str, gateway: list[dict[str, Any]]
) -> None:
    ref = _index_ref(query, location_id, kind)
    refused = mcp_guide._call_tool_inner("guide_start", {"actions": [ref]})
    assert refused.startswith("Error: action 0: unknown field 'action_id'")
    assert mcp_guide.GUIDE_NOT_SHOWN_NOTE in refused
    out = json.loads(
        mcp_guide._call_tool_inner("guide_start", {"actions": [_as_the_catalogue_says(ref)]})
    )
    assert out["guide_id"] == "g_test"
    assert gateway[-1]["actions"][0]["id"] == ref["action_id"]
