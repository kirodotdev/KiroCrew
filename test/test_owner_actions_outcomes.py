"""How a cutover that only staged its checkout, and a tool's outcome, reach the chat.

What is pinned: a staged-only cutover is told as staged, with its manual restart, on the
card and in the notice, and only core's cutover is read that way; the outcome comes before
a tool's own text.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from kiro_crew import change_card_catalog as catalog
from kiro_crew import change_card_owner_action as card_kind
from kiro_crew.apps.owner_actions_sdk import envelope
from kiro_crew.dashboard.handlers import change_cards as card_routes
from kiro_crew.dashboard.handlers import owner_actions as route
from kiro_crew.mcp_tools import app_tools_owner_actions as relay_mod
from kiro_crew.owner_actions import cards, notes
from kiro_crew.owner_actions.model import Actor

BUILD = {
    "name": "main.pull_build",
    "verb": "build",
    "object": "main in its checkout",
    "risk": "low",
    "route": "/owner-actions/pull-build",
    "args": ["checkout"],
    "facts": ["checkout"],
}


class _Store:
    """The card store the perform route reads: the record after this press's admission."""

    def __init__(self, card: dict[str, Any]) -> None:
        self.card = card
        self.results: dict[str, Any] = {}

    def get(self, card_id: str) -> dict[str, Any]:
        return self.card

    def add_result_data(self, card_id: str, key: str, value: Any) -> None:
        self.results[key] = value


async def _press_route(monkeypatch, before: dict[str, Any], answer: dict[str, Any]) -> Any:
    store = _Store({**before, "status": "applying"})
    seen: list[dict[str, Any]] = []

    async def perform_card(state: Any, card: dict, secret: str = "", *, by: Any) -> Any:
        seen.append(card)
        return 200, {"ok": True, "owner_action": answer}

    monkeypatch.setattr("kiro_crew.dashboard.change_cards.card_store_for", lambda state: store)
    monkeypatch.setattr(cards, "perform_card", perform_card)
    app = web.Application()
    app["state"] = SimpleNamespace()
    request = make_mocked_request(
        "POST", route.PERFORM_PATH, headers={card_routes.HEADER_CARD_ID: "card-1"}, app=app
    )
    request[card_routes._REQ_CARD_STEP_RAN] = True
    await route.api_owner_action_perform(request)
    return seen, store


def _staged_answer() -> dict[str, Any]:
    result = {"ok": True, "staged_only": True, "manual_restart": "kirocrew restart"}
    return {"state": "done", "kind": "gateway.cutover", "request_id": "r1", "result": result}


def test_a_late_staged_only_cutover_is_told_as_staged_with_its_restart() -> None:
    req = SimpleNamespace(id="r1", kind="gateway.cutover", line="Fleet asks to switch.")
    text = notes.text_for(req, _staged_answer(), Actor(via="channel:telegram", caller="x"))
    assert "staged" in text and "kirocrew restart" in text and "It was done." not in text


@pytest.mark.asyncio
async def test_a_staged_only_card_summary_names_the_manual_restart(monkeypatch) -> None:
    before = {
        "id": "card-1",
        "kind": card_kind.KIND_OWNER_ACTION,
        "status": "pending",
        "params": {"kind": "gateway.cutover"},
    }
    _seen, store = await _press_route(monkeypatch, before, _staged_answer())
    outcome = store.results[card_kind.OUTCOME]
    assert outcome == {"staged_only": True, "manual_restart": "kirocrew restart"}
    summary = catalog.result_summary(
        card_kind.KIND_OWNER_ACTION,
        {"kind": "gateway.cutover"},
        "applied",
        "Fleet asks to switch.",
        result={card_kind.OUTCOME: outcome},
    )
    assert "staged" in summary and "kirocrew restart" in summary and "it was done" not in summary


def test_the_outcome_survives_the_tools_result_cap(monkeypatch) -> None:
    from kiro_crew.mcp_tools import app_tools

    tool = SimpleNamespace(
        decl=SimpleNamespace(  # flake-ok: a declaration field; nothing here waits on it
            strict_session=False, timeout_seconds=120, result="text", max_result_chars=300
        ),
        third_party=False,
    )

    def post(path: str, body: dict, **kw: Any) -> dict:
        if path == relay_mod.REQUEST_PATH:
            return {"state": "asked", "kind": "host.attach", "request_id": "a1b2c3d4e5f6"}
        return {"text": "p" * 300, **envelope("host.attach", {})}

    monkeypatch.setattr(app_tools, "declared", lambda name: tool)
    monkeypatch.setattr(app_tools.mcp_core, "_post", post)
    monkeypatch.setattr(relay_mod.mcp_core, "require_strict_session_key", lambda r: ("k", ""))
    text = app_tools.app_agent_tool("fleet_attach", {})
    assert '"state": "asked"' in text and "a1b2c3d4e5f6" in text


def test_an_app_kind_result_with_staged_only_is_told_as_done() -> None:
    req = SimpleNamespace(id="r1", kind=BUILD["name"], line="Fleet asks to build.")
    answer = {**_staged_answer(), "kind": BUILD["name"]}
    text = notes.text_for(req, answer, Actor(via="channel:telegram", caller="x"))
    assert text.endswith("It was done.") and "restart it by hand" not in text


@pytest.mark.asyncio
async def test_an_app_kind_card_with_staged_only_is_summarized_as_done(monkeypatch) -> None:
    before = {
        "id": "card-1",
        "kind": card_kind.KIND_OWNER_ACTION,
        "status": "pending",
        "params": {"kind": BUILD["name"]},
    }
    answer = {**_staged_answer(), "kind": BUILD["name"]}
    _seen, store = await _press_route(monkeypatch, before, answer)
    assert card_kind.OUTCOME not in store.results
    summary = catalog.result_summary(
        card_kind.KIND_OWNER_ACTION,
        {"kind": BUILD["name"]},
        "applied",
        "Fleet asks to build.",
        result=dict(store.results),
    )
    assert "it was done" in summary and "restart it by hand" not in summary
