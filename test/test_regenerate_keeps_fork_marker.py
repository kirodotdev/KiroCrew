"""Regenerating a fork child's title keeps the fork's marker in front of the new name.

A fork child's title leads with ``chat_title.FORK_TITLE_MARKER`` (``↳ Fork of <parent>``),
the only thing that marks its sidebar row as a fork, and the background refresh keeps it
in front of a name it replaces. The sidebar's "Regenerate title" route and the
``session_generate_title`` verb share ``generate_manual_title``, so the name it returns
keeps the marker too, and a ticket key behind the marker stays the session's label.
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

_NEW_NAME = "Database failover drill"

_MESSAGES = [
    {"role": "user", "content": "plan the canary deploy for the API"},
    {"role": "assistant", "content": "here is a plan"},
    {"role": "user", "content": "now write the database failover drill"},
    {"role": "assistant", "content": "drill written"},
]


def _titled(slot: _ChatSlot, title: str) -> _ChatSlot:
    slot.messages = [dict(m) for m in _MESSAGES]
    slot.title = title
    slot._titled = True
    slot._title_origin = _TITLE_ORIGIN_AUTO
    return slot


@pytest.fixture
def model(monkeypatch) -> list[str]:
    """Only the titling model is stubbed: it answers one name and records each prompt."""
    prompts: list[str] = []

    async def _oneliner(_sessions, prompt, **_kw):
        prompts.append(prompt)
        return _NEW_NAME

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
    slot = _titled(_ChatSlot("chat-1-2"), current)
    state = _fake_state(slot)
    request = MagicMock()
    request.get.return_value = ""
    request.app = {"state": state}
    request.match_info = {"slot": slot.key}

    response = asyncio.run(chat_title.api_chat_slot_generate_title(request))

    want = f"{FORK_TITLE_MARKER}{_NEW_NAME}"
    assert response.status == 200
    assert json.loads(response.body.decode()) == {"ok": True, "title": want}
    assert slot.title == want
    assert len(model) == 1


def test_session_generate_title_keeps_the_fork_marker(tmp_path, model, _floor_monkeypatch):
    _floor_monkeypatch.setattr(sc, "session_control_enabled", lambda: True)
    create_rate_limit.reset_for_tests()
    try:
        state = _make_state(tmp_path)
        caller = state.get_or_create_slot("chat-1")
        target = _titled(
            state.get_or_create_slot("chat-2"), f"{FORK_TITLE_MARKER}Fork of Canary deploy plan"
        )
        target._created_by = caller.key

        out = asyncio.run(
            sc.generate_title_target(
                state, caller_session_key=slot_history_key(caller), target="chat-2"
            )
        )
    finally:
        create_rate_limit.reset_for_tests()

    want = f"{FORK_TITLE_MARKER}{_NEW_NAME}"
    assert out == {"ok": True, "target": "chat-2", "title": want, "changed": True}
    assert target.title == want


def test_regenerate_keeps_the_ticket_key_behind_the_fork_marker(model, monkeypatch):
    monkeypatch.setattr(chat_title, "_title_ticket_prefix_enabled", lambda: True)
    slot = _titled(_ChatSlot("chat-1-2"), f"{FORK_TITLE_MARKER}OPS-4411: Canary deploy plan")

    title = asyncio.run(chat_title.generate_manual_title(_fake_state(slot), slot))

    assert title == f"{FORK_TITLE_MARKER}OPS-4411: {_NEW_NAME}"


def test_the_fallback_name_keeps_the_fork_marker(monkeypatch):
    async def _unavailable(*_a, **_kw):
        raise RuntimeError("titling model unavailable")

    monkeypatch.setattr(chat_title, "_generate_title_via_kiro", _unavailable)
    slot = _titled(_ChatSlot("chat-1-2"), f"{FORK_TITLE_MARKER}Fork of Canary deploy plan")
    fallback = chat_title._fallback_title_from_messages(slot.messages, slack=False)
    assert fallback and fallback != chat_title.NEW_SESSION_TITLE

    title = asyncio.run(chat_title.generate_manual_title(_fake_state(slot), slot))

    assert title == f"{FORK_TITLE_MARKER}{fallback}"


def test_a_session_that_is_not_a_fork_gets_no_marker(model):
    slot = _titled(_ChatSlot("chat-1-2"), "Canary deploy plan")

    assert asyncio.run(chat_title.generate_manual_title(_fake_state(slot), slot)) == _NEW_NAME
