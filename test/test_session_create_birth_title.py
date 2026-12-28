"""An idle ``session_create`` child keeps its title state across a restart.

For a child nobody has typed into, the birth metadata line is the only record on
disk. An untitled slot holds its own key as ``title``, and the restore reads any
title on the line as a set one, so the line carries a title only when the caller
gave one. Otherwise the child comes back named by its key and its first message
never titles it.
"""

from __future__ import annotations

import asyncio
import json

from chat_test_helpers import _make_state
from session_control_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _enabled_fixture,
    _fresh_create_budget,
    _fresh_stop_windows,
    _key,
    _slot,
)

from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard.chat_persistence import restore_open_slots
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.dashboard.state_parts.chat_slot import NEW_SESSION_TITLE


def _create(state, caller, **kwargs):
    created = asyncio.run(sc.create_session(state, caller_session_key=_key(caller), **kwargs))
    return state.get_slot(created["target"])


def _restart(home, key: str):
    """A gateway restart with *key* among the open tabs it restores."""
    (home / "open_slots.json").write_text(json.dumps({"keys": [key], "ts": 0.0}), encoding="utf-8")
    state = _make_state(home / "sessions")
    assert restore_open_slots(state) == 1
    return state._slots[key]


def test_an_untitled_idle_child_comes_back_untitled(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    state = _make_state(tmp_path / "sessions")
    child = _create(state, _slot(state, "chat-1"))
    assert child._titled is False

    meta = state.conversation_log.get_metadata(slot_history_key(child))
    assert meta.get("title") == ""

    restored = _restart(tmp_path, child.key)
    assert restored._titled is False
    assert restored.display_title == NEW_SESSION_TITLE


def test_a_titled_idle_child_keeps_its_title(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    state = _make_state(tmp_path / "sessions")
    child = _create(state, _slot(state, "chat-1"), title="Fix the flaky test")

    meta = state.conversation_log.get_metadata(slot_history_key(child))
    assert meta.get("title") == "Fix the flaky test"

    restored = _restart(tmp_path, child.key)
    assert restored._titled is True
    assert restored.title == "Fix the flaky test"
