""" "Regenerate title" on a fork child keeps the fork marker in front of the new name.

A fork child is born ``↳ Fork of <parent>`` (``chat_fork.fork_slot``). The sidebar
draws no separate fork glyph, so the ``↳ `` marker is how a fork stays recognisable
(``chat_title.FORK_TITLE_MARKER``), and both background paths that replace a fork's
auto title keep it (``maybe_refresh_title``, ``refresh_forked_title``). The sidebar's
"Regenerate title" and the ``session_generate_title`` verb share
``generate_manual_title``; the name it returns must keep the marker too, and the
ticket key the fork's title leads with behind the marker is carried over, as the
refresh carries it.
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import MagicMock

import pytest
from chat_test_helpers import _make_state
from title_refresh_helpers import _fake_state

from kiro_crew.dashboard import chat_title, create_rate_limit
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard.chat_title import _TITLE_ORIGIN_AUTO, FORK_TITLE_MARKER
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.dashboard.state import _ChatSlot

_MESSAGES = [
    {"role": "user", "content": "plan the canary deploy for the API"},
    {"role": "assistant", "content": "here is a plan"},
    {"role": "user", "content": "now write the database failover drill"},
    {"role": "assistant", "content": "drill written"},
]


def _fork_slot(title: str) -> _ChatSlot:
    slot = _ChatSlot("chat-1-2")
    slot.messages = [dict(m) for m in _MESSAGES]
    slot.title = title
    slot._titled = True
    slot._title_origin = _TITLE_ORIGIN_AUTO
    return slot


@pytest.fixture
def model(monkeypatch) -> list[str]:
    """The titling model answers one name; every prompt it was sent is recorded."""
    prompts: list[str] = []

    async def _oneliner(_sessions, prompt, **_kw):
        prompts.append(prompt)
        return "Database failover drill"

    async def _persist(*_a, **_kw):
        return True

    monkeypatch.setattr(chat_title, "run_bg_oneliner", _oneliner)
    monkeypatch.setattr(chat_title, "_persist_title", _persist)
    monkeypatch.setattr(
        chat_title, "_title_call_settings", lambda: chat_title._UNCONFIGURED_TITLE_CALL
    )
    return prompts


@pytest.mark.parametrize(
    "current",
    [
        f"{FORK_TITLE_MARKER}Fork of Canary deploy plan",
        f"{FORK_TITLE_MARKER}Tail of Canary deploy plan",
        f"{FORK_TITLE_MARKER}Canary deploy plan",
    ],
)
def test_sidebar_regenerate_keeps_the_fork_marker(model, current):
    slot = _fork_slot(current)
    state = _fake_state()
    state._slots = {slot.key: slot}
    request = MagicMock()
    request.get.return_value = ""
    request.app = {"state": state}
    request.match_info = {"slot": slot.key}

    response = asyncio.run(chat_title.api_chat_slot_generate_title(request))

    assert response.status == 200
    want = f"{FORK_TITLE_MARKER}Database failover drill"
    assert json.loads(response.body.decode()) == {"ok": True, "title": want}
    assert slot.title == want
    assert slot._title_origin == _TITLE_ORIGIN_AUTO
    assert len(model) == 1


def test_a_session_that_is_not_a_fork_gets_no_marker(model):
    slot = _fork_slot("Canary deploy plan")
    state = _fake_state()
    state._slots = {slot.key: slot}

    assert asyncio.run(chat_title.generate_manual_title(state, slot)) == "Database failover drill"


def test_session_generate_title_keeps_the_fork_marker(tmp_path, model, _floor_monkeypatch):
    _floor_monkeypatch.setattr(sc, "session_control_enabled", lambda: True)
    create_rate_limit.reset_for_tests()
    try:
        state = _make_state(tmp_path)
        caller = state.get_or_create_slot("chat-1")
        target = state.get_or_create_slot("chat-2")
        target.messages = [dict(m) for m in _MESSAGES]
        target.title = f"{FORK_TITLE_MARKER}Fork of Canary deploy plan"
        target._titled = True
        target._title_origin = _TITLE_ORIGIN_AUTO
        target._created_by = caller.key

        out = asyncio.run(
            sc.generate_title_target(
                state, caller_session_key=slot_history_key(caller), target="chat-2"
            )
        )
    finally:
        create_rate_limit.reset_for_tests()

    want = f"{FORK_TITLE_MARKER}Database failover drill"
    assert out == {"ok": True, "target": "chat-2", "title": want, "changed": True}
    assert target.title == want


def test_regenerate_keeps_the_ticket_key_behind_the_fork_marker(model, monkeypatch):
    """With ``dashboard.title_ticket_prefix`` on, the key a fork's title leads with
    behind the marker is the session's label, as for an unforked title."""
    monkeypatch.setattr(chat_title, "_title_ticket_prefix_enabled", lambda: True)
    slot = _fork_slot(f"{FORK_TITLE_MARKER}OPS-4411: Canary deploy plan")
    state = _fake_state()
    state._slots = {slot.key: slot}

    title = asyncio.run(chat_title.generate_manual_title(state, slot))

    assert title == f"{FORK_TITLE_MARKER}OPS-4411: Database failover drill"


@pytest.mark.parametrize(
    ("current", "lead"),
    [
        (f"{FORK_TITLE_MARKER}Fork of Canary deploy plan", FORK_TITLE_MARKER),
        (f"{FORK_TITLE_MARKER}OPS-4411: Canary deploy plan", f"{FORK_TITLE_MARKER}OPS-4411: "),
        ("OPS-4411: Canary deploy plan", "OPS-4411: "),
    ],
)
def test_regenerate_fallback_keeps_the_fork_marker_and_key(monkeypatch, current, lead):
    """When the titling call fails, the heuristic fallback name keeps the fork
    marker and the ticket key the title led with, as the model's name does."""

    async def _boom(*_a, **_kw):
        raise RuntimeError("titling model unavailable")

    monkeypatch.setattr(chat_title, "_generate_title_via_kiro", _boom)
    monkeypatch.setattr(chat_title, "_title_ticket_prefix_enabled", lambda: True)
    slot = _fork_slot(current)
    state = _fake_state()
    state._slots = {slot.key: slot}
    fallback = chat_title._fallback_title_from_messages(slot.messages, slack=False)
    assert fallback and fallback != chat_title.NEW_SESSION_TITLE

    title = asyncio.run(chat_title.generate_manual_title(state, slot))

    assert title == f"{lead}{fallback}"
