"""A Bot's side of decision cards: its own list, the answer it reads, and what the owner sees.

The gateway half is driven on the real routes and the real ``POST /api/chat``; the
``kirocrew-mate`` tools are driven with a fake gateway post.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from aiohttp.test_utils import TestClient, TestServer
from test_decision_cards import (  # noqa: F401 - ``env`` and ``bot_session`` are fixtures
    OPEN,
    _answer,
    _bot,
    _decision_rows,
    _open,
    _store,
    bot_session,
    env,
)

from kiro_crew import edition_locks, mcp_mate, mcp_mate_decision_cards
from kiro_crew.agent_parts.spec_grants import _MATE_AUTO_GRANTS
from kiro_crew.dashboard import decision_cards
from kiro_crew.mcp_mate_tool_list import DECISION_CARDS_PREVIEW, _list_tools
from kiro_crew.testing.clock import ManualClock
from kiro_crew.validation_parts.opt_in_server_schemas import MCP_MATE_SCHEMAS

# ── the gateway: the Bot's own list ──


@pytest.mark.asyncio
async def test_a_bot_lists_only_its_own_cards_with_age_and_expiry(
    env, bot_session, tmp_path  # noqa: F811
):
    state, slot, other, _, _, app = env
    app.middlewares.append(bot_session)
    clock = ManualClock()
    state._decision_card_store = _store(tmp_path, clock)
    mine = await _open(state, slot)
    await _open(state, other)
    clock.advance(90)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/agent-decision/list", headers=_bot())
        assert resp.status == 200
        (card,) = (await resp.json())["cards"]
    assert card["card_id"] == mine["card_id"]
    assert card["title"] == "Which page?" and card["status"] == decision_cards.STATUS_OPEN
    assert card["age_secs"] == 90
    assert card["expires_at"] and card["created_at"]


@pytest.mark.asyncio
async def test_the_list_route_needs_a_bots_attested_thread(env, bot_session):  # noqa: F811
    state, slot, _, _, _, app = env
    app.middlewares.append(bot_session)
    async with TestClient(TestServer(app)) as client:
        plain = await client.post("/api/agent-decision/list")
        assert plain.status == 403
        assert (await plain.json())["code"] == "session_unattested"


# ── the answer the Bot reads ──


@pytest.mark.asyncio
async def test_the_answer_names_its_card_by_its_title(env):  # noqa: F811
    state, slot, _, turns, _, app = env
    rec = await _open(state, slot, title="Ship [v0.15] tonight?")
    async with TestClient(TestServer(app)) as client:
        assert (await client.post("/api/chat?ws=1", json=_answer(slot, rec))).status == 200
        await asyncio.sleep(0)
    (row,) = _decision_rows(slot)
    # The Bot's own title, its brackets made round so it cannot close the tag.
    assert row["content"] == "[Decision card: Ship (v0.15) tonight?] Go with B"
    assert turns[0][0] == row["content"]


@pytest.mark.asyncio
async def test_a_card_an_old_store_copy_brings_back_is_not_answered_twice(
    env, tmp_path  # noqa: F811
):
    """An old signed copy of the store brings an answered card back open: pressing it
    again settles it instead of writing a second answer into the chat."""
    state, slot, _, turns, _, app = env
    rec = await _open(state, slot)
    await decision_cards.store_for(state).flush()
    old_copy = (tmp_path / "decision_cards.json").read_bytes()
    async with TestClient(TestServer(app)) as client:
        assert (await client.post("/api/chat?ws=1", json=_answer(slot, rec))).status == 200
        await asyncio.sleep(0)
        state.flush_slot_now(slot)
        assert await decision_cards.settle_sending(state) is False
        # The old copy is put back and read as if after a restart.
        (tmp_path / "decision_cards.json").write_bytes(old_copy)
        state._decision_card_store = _store(tmp_path)
        listed = await (await client.get("/api/decision-cards")).json()
        assert [c["card_id"] for c in listed["cards"]] == [rec["card_id"]]
        again = await client.post("/api/chat?ws=1", json=_answer(slot, rec, "a"))
        assert again.status == 409
        assert (await again.json())["code"] == "decision_card_answered"
        listed = await (await client.get("/api/decision-cards")).json()
        assert listed["cards"] == []
    assert len(_decision_rows(slot)) == 1 and len(turns) == 1


# ── what the owner sees before pressing ──


@pytest.mark.asyncio
async def test_the_owner_sees_what_every_answer_will_send(env, bot_session):  # noqa: F811
    state, slot, _, _, frames, app = env
    app.middlewares.append(bot_session)
    body = {
        **OPEN,
        "answers": [
            {"id": "yes", "label": "Ship it", "send": "Ship v0.15 tonight"},
            {"id": "no", "label": "Hold", "send": "Hold v0.15 until Monday"},
        ],
    }
    async with TestClient(TestServer(app)) as client:
        assert (
            await client.post("/api/agent-decision/open", json=body, headers=_bot())
        ).status == 200
        (card,) = (await (await client.get("/api/decision-cards")).json())["cards"]
    pushed = frames[-1][1]["cards"][0]
    for shown in (card, pushed):
        assert [(a["label"], a["send"]) for a in shown["answers"]] == [
            ("Ship it", "Ship v0.15 tonight"),
            ("Hold", "Hold v0.15 until Monday"),
        ]


# ── the kirocrew-mate tools ──


def test_the_tool_limits_are_the_gateways():
    assert DECISION_CARDS_PREVIEW == decision_cards.PREVIEW
    assert mcp_mate_decision_cards.TITLE_MAX_CHARS == decision_cards.TITLE_MAX_CHARS
    assert mcp_mate_decision_cards.SUBTITLE_MAX_CHARS == decision_cards.SUBTITLE_MAX_CHARS
    assert mcp_mate_decision_cards.LABEL_MAX_CHARS == decision_cards.LABEL_MAX_CHARS
    assert mcp_mate_decision_cards.MAX_ANSWERS == decision_cards.MAX_ANSWERS
    assert mcp_mate_decision_cards.BODY_MAX_BYTES == decision_cards.BODY_MAX_BYTES
    assert set(mcp_mate_decision_cards.KINDS) == decision_cards.KINDS
    assert set(mcp_mate_decision_cards.LOOKS) == decision_cards.LOOKS


def test_the_schema_literals_are_the_tools_limits():
    """The schemas name the limits as literals so a list with the preview off loads nothing
    of decision cards; they stay equal to the tool module's."""
    dc = mcp_mate_decision_cards
    assert mcp_mate._DECISION_CARD_TOOLS == dc.NAMES
    fields = {f.name: f for f in MCP_MATE_SCHEMAS[dc.OPEN].fields}
    assert fields["title"].max_len == dc.TITLE_MAX_CHARS
    assert fields["subtitle"].max_len == dc.SUBTITLE_MAX_CHARS
    assert fields["kind"].allowed == frozenset(dc.KINDS)
    assert fields["answers"].max_items == dc.MAX_ANSWERS
    assert fields["later_send"].max_len == dc.SEND_MAX_CHARS
    assert fields["body_html"].max_len == dc.BODY_MAX_BYTES
    assert fields["look"].allowed == frozenset(dc.LOOKS)


@pytest.mark.parametrize("on", [False, True])
def test_the_tools_are_listed_only_while_the_preview_is_on(monkeypatch, on):
    monkeypatch.setattr(edition_locks, "preview_on", lambda name, cfg=None: on)
    names = {t["name"] for t in _list_tools()}
    assert (mcp_mate_decision_cards.NAMES <= names) is on
    assert not on or names & mcp_mate_decision_cards.NAMES == mcp_mate_decision_cards.NAMES
    if not on:
        assert names.isdisjoint(mcp_mate_decision_cards.NAMES)


def test_every_tool_has_a_schema_and_runs_without_a_prompt():
    for name in mcp_mate_decision_cards.NAMES:
        assert name in MCP_MATE_SCHEMAS
        assert f"@kirocrew-mate/{name}" in _MATE_AUTO_GRANTS


class _Gateway:
    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls: list[tuple[str, dict]] = []

    def __call__(self, path, body, *, session_key):
        assert session_key == "dashboard:member-ada"
        self.calls.append((path, dict(body)))
        return self.answers.pop(0)


def _call(name, args, gateway):
    return mcp_mate_decision_cards.call(
        name, args, "dashboard:member-ada", gateway, lambda n, r: f"OFF {n}: {r}"
    )


CARD = {
    "title": "Ship it?",
    "kind": "go",
    "answers": [{"id": "yes", "label": "Ship it", "send": "Ship it"}],
}


def test_an_open_tells_the_bot_how_the_answer_will_arrive():
    gw = _Gateway({"card_id": "a" * 32})
    text = _call("decision_card", CARD, gw)
    assert ("a" * 32) in text and "[Decision card: Ship it?]" in text
    ((path, body),) = gw.calls
    assert path == "/api/agent-decision/open" and len(body["card_id"]) == 32


def test_a_retried_open_after_a_transport_error_is_the_same_card():
    gw = _Gateway({"error": "reset", "transport_error": True}, {"card_id": "b" * 32})
    _call("decision_card", CARD, gw)
    assert gw.calls[0][1]["card_id"] == gw.calls[1][1]["card_id"]


@pytest.mark.parametrize(
    ("code", "step"),
    [
        ("decision_card_limit", "Withdraw a card that no longer matters"),
        ("decision_card_bot_limit", "Withdraw one of your own cards"),
        ("invalid_card", "Fix that field"),
        ("checkpoint_failed", "Call decision_card again"),
        ("decision_cards_preview_off", "Ask your question in this chat instead"),
    ],
)
def test_a_refused_open_says_what_to_do_next(code, step):
    text = _call("decision_card", CARD, _Gateway({"error": "refused", "code": code}))
    assert text.startswith("Error: refused") and code in text and step in text


def test_a_call_from_outside_a_bots_own_chat_gets_the_off_dashboard_line():
    gw = _Gateway({"error": "no", "code": "not_a_bot_thread"})
    assert _call("decision_card_list", {}, gw).startswith("OFF decision_card_list")


def test_withdraw_and_list():
    gw = _Gateway({"withdrawn": True}, {"withdrawn": False}, {"cards": [{"card_id": "c"}]})
    assert _call("decision_card_withdraw", {"card_id": "c" * 32}, gw).startswith("Withdrew")
    assert "is not open" in _call("decision_card_withdraw", {"card_id": "c" * 32}, gw)
    assert json.loads(_call("decision_card_list", {}, gw)) == {"cards": [{"card_id": "c"}]}
    assert gw.calls[0][0] == f"/api/agent-decision/{'c' * 32}/withdraw"
    assert gw.calls[2][0] == "/api/agent-decision/list"
