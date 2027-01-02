"""Shared fixtures and helpers for the decision cards tests.

Builds a gateway store with a fixed MAC key, a dashboard app whose real ``POST /api/chat``
and decision-card routes are mounted (the ``env`` fixture), and a transport that attests a
Bot's own thread (the ``bot_session`` fixture). Every ``test_decision_cards_*.py`` file
imports what it needs from here.
"""

from __future__ import annotations

import json

import pytest
from aiohttp import web
from chat_test_helpers import _make_state
from dashboard_owner_helpers import as_owner

from kiro_crew import platform_compat
from kiro_crew.config import KiroCrewConfig
from kiro_crew.config.sections import KiroCrewAgentConfig
from kiro_crew.dashboard import (
    card_send,
    chat_handlers,
    chat_runner,
    decision_cards,
    decision_cards_log,
)
from kiro_crew.dashboard.chat_utils_slots import slot_history_key
from kiro_crew.dashboard.handlers import agent_panel
from kiro_crew.dashboard.handlers import decision_cards as routes
from kiro_crew.testing.clock import ManualClock

KEY = b"k" * 32
#: The evidence an open must show, on every card a test does not say otherwise about.
BIG = {"name": "Pages a day", "now": "10", "to": "12"}


def _fields(**over):
    body = {
        "kind": "choose",
        "title": "Which page?",
        "answers": [
            {"id": "a", "label": "Go with A"},
            {"id": "b", "label": "Go with B", "recommended": True},
        ],
        "big": BIG,
    }
    body.update(over)
    return decision_cards.validate_open(body)


def _store(tmp_path, clock=None):
    return decision_cards.DecisionCardStore(
        tmp_path / "decision_cards.json",
        clock=(clock or ManualClock()).time,
        key=lambda: KEY,
    )


def _filed_cards(path):
    """The cards a restart reads back from the store file at *path* and its log."""
    text = path.read_text(encoding="utf-8")
    data = decision_cards_log.read(path, decision_cards.STORE_FILE_MAX)
    return decision_cards_log.Files(path).load(text, data, KEY, decision_cards.valid_card_id)


def _tamper_with_malformed_records(tmp_path):
    """Add a record whose MAC is not hex and one holding a lone surrogate to the file."""
    path = tmp_path / "decision_cards.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    good = raw["cards"][0]
    raw["cards"].append({**good, "card_id": "e" * 32, "mac": "\u00e9"})
    raw["cards"].append({**good, "card_id": "f" * 32, "title": "\ud800", "mac": "0" * 64})
    # ensure_ascii writes the surrogate as an escape, which json.loads reads back as one.
    path.write_text(json.dumps(raw), encoding="utf-8")


def _add_routes(app):
    app.router.add_get("/api/decision-cards", routes.api_decision_cards_list)
    app.router.add_get("/api/decision-cards/recent", routes.api_decision_cards_recent)
    app.router.add_get("/api/decision-cards/{card_id}/frame", routes.api_decision_card_frame)
    app.router.add_get(
        "/api/decision-cards/{card_id}/picture/{name}", routes.api_decision_card_picture
    )
    app.router.add_post("/api/agent-decision/open", routes.api_agent_decision_open)
    app.router.add_post(
        "/api/agent-decision/{card_id}/withdraw", routes.api_agent_decision_withdraw
    )
    app.router.add_post("/api/agent-decision/list", routes.api_agent_decision_list)


def _pictures_under(monkeypatch, root):
    """The pictures a Bot is shown first go under *root*.

    Windows cannot write them (``spool_png`` needs a pinned directory), and a card opens
    without: a plain file stands in there, for the tests of what follows a written one.
    """
    monkeypatch.setattr(agent_panel, "_shot_root", lambda: root)
    if platform_compat.IS_POSIX:
        return

    def spool(slug, png):
        file = root / f"{slug}-{len(list(root.glob('*.png')))}.png"
        file.write_bytes(png)
        return str(file)

    monkeypatch.setattr(agent_panel, "spool_png", spool)


@pytest.fixture
def env(tmp_path, monkeypatch, _floor_monkeypatch):
    card_send._reset_rate_limit_for_tests()
    state = _make_state(tmp_path)
    state.owner_id = ""
    slot = state.get_or_create_slot("member-ada", agent="ada", mode="member")
    other = state.get_or_create_slot("member-bob", agent="bob", mode="member")
    for s in (slot, other):
        s._titled = True
        s._auto_tagged = True
        # On disk, as a thread whose Bot has asked something is: an answer pressed while
        # the Bot is busy is saved there before it is taken.
        assert state.conversation_log is not None
        state.conversation_log.update_metadata(slot_history_key(s), {"title": "t"})
    cfg = KiroCrewConfig()
    # The feature's own switch is on: test_decision_cards_preview.py covers it off.
    cfg.dashboard.feature_previews = {decision_cards.PREVIEW: True}
    # One-click sends stay OFF: a decision card's buttons are the host's, not a page's.
    cfg.agents = {"ada": KiroCrewAgentConfig(), "bob": KiroCrewAgentConfig()}
    monkeypatch.setattr(KiroCrewConfig, "load", lambda: cfg)
    bindings = {
        slot.key: {"member": "ada", "slot_key": slot.key, "memory_store": ""},
        other.key: {"member": "bob", "slot_key": other.key, "memory_store": ""},
    }
    monkeypatch.setattr(
        chat_handlers.members_mod, "read_dm_binding_for_slot", lambda key: bindings.get(key)
    )
    # Through the patcher of the files that put the real write back over this: with two, the
    # stub is what one of them puts back at the end, and it stays for every later test.
    _floor_monkeypatch.setattr(
        "kiro_crew.dashboard.chat_delivery.start_queue_persist", lambda *a: None
    )
    monkeypatch.setattr(chat_runner, "_gateway_shutdown_requested", lambda state: False)
    monkeypatch.setattr(chat_runner, "_memory_preparation_pending", lambda state: False)
    turns: list[tuple[str, dict]] = []

    async def fake_run_chat(state, slot, message, **kwargs):
        turns.append((message, kwargs))

    monkeypatch.setattr(chat_handlers, "_run_chat", fake_run_chat)
    frames: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        state, "broadcast_ws_owners", lambda kind, data: frames.append((kind, data)), raising=False
    )
    state._decision_card_store = _store(tmp_path)
    app = as_owner(web.Application())
    app["state"] = state
    app.router.add_post("/api/chat", chat_handlers.api_chat)
    _add_routes(app)
    return state, slot, other, turns, frames, app


async def _locked(store, change, *args, **kwargs):
    """A direct store change, made inside the store's lock as every production path is."""
    async with store.changing():
        return change(*args, **kwargs)


async def _open(state, slot, **over):
    store = decision_cards.store_for(state)
    rec, _ = await _locked(
        store,
        store.open_card,
        slot_key=slot.key,
        owner_kind="bot",
        owner_name=slot.agent,
        session_key=f"dashboard:{slot.key}",
        fields=_fields(**over),
    )
    return rec


def _answer(slot, rec, answer_id="b", **extra):
    return {
        "slot": slot.key,
        "origin": decision_cards.ANSWER_ORIGIN,
        "decision": {
            "card_id": rec["card_id"],
            "answer_id": answer_id,
            "open_id": rec.get("open_id"),
        },
        **extra,
    }


def _user_rows(slot):
    return [r for r in slot.messages if r["role"] == "user"]


def _stored_status(tmp_path):
    filed = _filed_cards(tmp_path / "decision_cards.json")
    return {cid: rec["status"] for cid, rec in filed.items()}


def _decision_rows(slot):
    return [r for r in _user_rows(slot) if r["content"].startswith("[Decision card")]


@pytest.fixture
def bot_session(monkeypatch, env):
    """The transport attests ``dashboard:member-ada`` as Bot ``ada``'s own thread.

    The thread is on disk, as one whose Bot is in a turn is: a card names its transcript.
    """
    for thread in (env[1], env[2]):
        thread.append("assistant", "On it.")
        assert env[0].flush_slot_now(thread)

    @web.middleware
    async def internal(request, handler):
        request["internal_auth"] = request.headers.get("X-Test-Internal") == "1"
        return await handler(request)

    monkeypatch.setattr(
        routes, "session_key_is_attested", lambda request, key: key.startswith("dashboard:")
    )

    def identity(key):
        slot = key.split(":", 1)[-1]
        if not slot.startswith("member-"):
            return None
        return {"slug": slot[len("member-") :], "name": slot[len("member-") :]}

    monkeypatch.setattr("kiro_crew.members_parts.dm_bindings.member_identity_for_session", identity)
    return internal


def _bot(key="dashboard:member-ada"):
    return {"X-Session-Key": key, "X-Test-Internal": "1"}


OPEN = {
    "kind": "go",
    "title": "Ship it?",
    "answers": [{"id": "yes", "label": "Ship it"}],
    "body_html": "<p>green</p>",
    "big": BIG,
}
