"""A conductor's ledger read fits the tool-result cut of the engine its session runs on.

KAS saves a tool result of 30,000 characters or more to a file and shows the model
only its first and last 500. The read route names a smaller budget for a caller on
KAS, and ``work_ledger_read`` trims the reply to it the way it trims any read over
budget, saying so. A caller on kiro-cli is fitted to kiro-cli's own cut, which a
board this size is under, so its reply is the whole board.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from chat_test_helpers import _make_state

from kiro_crew import mcp_core, mcp_work
from kiro_crew import work_ledger as wl
from kiro_crew.acp.types import PROVIDER_LABEL_DEFAULT, PROVIDER_LABEL_KAS
from kiro_crew.dashboard.handlers import work_ledger as routes
from kiro_crew.validation import build_tool_response

CONDUCTOR = "chat-1-conductor"


def _delivered(state: Any, monkeypatch: pytest.MonkeyPatch, label: str) -> str:
    """What a model on the engine labelled *label* receives for a compact read."""
    monkeypatch.setattr("kiro_crew.agent_discovery.served_provider_label", lambda served: label)
    app = web.Application()
    app["state"] = state
    request = make_mocked_request(
        "GET", "/api/work-ledger?compact=true", app=app, headers={"X-Session-Key": CONDUCTOR}
    )
    request["internal_auth"] = True
    response = asyncio.run(routes.api_work_ledger_get(request))
    assert response.status == 200, response.text
    monkeypatch.setattr(mcp_work, "_get", lambda *a, **k: json.loads(response.text))
    out = mcp_work._call_tool("work_ledger_read", {"compact": True})
    return build_tool_response(out)["content"][0]["text"]


def test_a_long_compact_read_on_kas_is_trimmed_under_its_cut_and_says_so(tmp_path, monkeypatch):
    async def _recognized(*a: Any, **k: Any) -> None:
        return None

    monkeypatch.setattr(routes, "_recognize_session", _recognized)
    monkeypatch.setattr(routes, "_is_restricted_session", lambda *a: False)
    monkeypatch.setattr(routes, "reaches_a_channel", lambda state, sk: False)
    monkeypatch.setattr(mcp_core, "_resolve_session_key_strict", lambda: CONDUCTOR)
    wl.ensure_conductor(CONDUCTOR, goal="drive the fleet")
    ids = []
    for index in range(64):
        # One stamp per item, so the newest is the last one created.
        stamp = f"2026-12-01T{10 + index // 60:02d}:{index % 60:02d}:00+00:00"
        monkeypatch.setattr(wl, "_now_iso", lambda stamp=stamp: stamp)
        item_id = wl.apply_conductor_action(
            CONDUCTOR,
            "create",
            title=f"item {index} " + "t" * 180,
            acceptance={"kind": "human_approval"},
        )["item"].item_id
        if index < 40:  # an open-item cap applies, so most of a long board is closed
            wl.apply_conductor_action(CONDUCTOR, "close", item_id=item_id, state="abandoned")
        ids.append(item_id)
    state = _make_state(tmp_path)
    state.get_or_create_slot(CONDUCTOR)

    text = _delivered(state, monkeypatch, PROVIDER_LABEL_DEFAULT)
    whole = json.loads(text)
    assert len(text) >= 30_000
    assert sorted(row["item_id"] for row in whole["items"]) == sorted(ids)
    assert "truncated" not in whole and "read_budget" not in whole

    text = _delivered(state, monkeypatch, PROVIDER_LABEL_KAS)
    assert len(text) < 30_000
    doc = json.loads(text)
    assert doc["truncated"] is True and "read_budget" not in doc
    cut = len(doc["omitted_items"])
    assert cut and doc["omitted_items"] == ids[:cut]
    assert sorted(row["item_id"] for row in doc["items"]) == sorted(ids[cut:])


def test_the_route_names_the_budget_from_the_callers_own_engine(tmp_path, monkeypatch):
    """The bound follows the engine of the session that asked, not any other session's."""
    from kiro_crew.skills_body_reads import KAS_SKILL_READ_CAPACITY

    async def _recognized(*a: Any, **k: Any) -> None:
        return None

    monkeypatch.setattr(routes, "_recognize_session", _recognized)
    monkeypatch.setattr(routes, "_is_restricted_session", lambda *a: False)
    monkeypatch.setattr(routes, "reaches_a_channel", lambda state, sk: False)
    wl.ensure_conductor(CONDUCTOR, goal="drive the fleet")
    state = _make_state(tmp_path)
    state.get_or_create_slot(CONDUCTOR)
    on_kas = object()
    state.sessions.get_provider = lambda key: on_kas if key == CONDUCTOR else None
    monkeypatch.setattr(
        "kiro_crew.agent_discovery.served_provider_label",
        lambda served: PROVIDER_LABEL_KAS if served is on_kas else PROVIDER_LABEL_DEFAULT,
    )
    app = web.Application()
    app["state"] = state
    answers = {}
    for key in (CONDUCTOR, "chat-2-other"):
        request = make_mocked_request(
            "GET", "/api/work-ledger?compact=true", app=app, headers={"X-Session-Key": key}
        )
        request["internal_auth"] = True
        response = asyncio.run(routes.api_work_ledger_get(request))
        answers[key] = json.loads(response.text) if response.status == 200 else None
    assert answers[CONDUCTOR]["read_budget"] == KAS_SKILL_READ_CAPACITY
    assert answers["chat-2-other"] is None or "read_budget" not in answers["chat-2-other"]
