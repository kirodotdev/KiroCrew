"""An untitled child ``session_create`` opened keeps reading as untitled across a
gateway restart, so its first message still names it.

An untitled slot's ``title`` holds its own key. Every save writes ``title`` only for
a titled slot (``metadata_codec._if_titled``), and the restore reads a line that
carries a title as titled (``titled=bool(meta.get("title"))``). The birth metadata
line is the only record an idle newborn has, so it must leave the key's title out
the way every other save does.
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock

import pytest
from chat_test_helpers import _make_state
from session_control_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _enabled_fixture,
    _fresh_create_budget,
    _fresh_stop_windows,
    _key,
    _slot,
)

from kiro_crew.dashboard import session_control as sc


def _restart(home, keys):
    """A gateway restart: the open tabs at shutdown are restored from their lines."""
    from kiro_crew.dashboard import chat_persistence as cp

    (home / "open_slots.json").write_text(json.dumps({"keys": keys, "ts": 0.0}), encoding="utf-8")
    state = _make_state(home / "sessions")
    state.sessions.aprepare_cwd_clear = AsyncMock()
    state.sessions.retract_cwd = MagicMock()
    assert asyncio.run(cp.restore_open_slots_async(state)) == len(keys)
    return state


@pytest.mark.parametrize("children", [1, 5, 20])
def test_untitled_idle_children_come_back_untitled(tmp_path, monkeypatch, children):
    from kiro_crew.dashboard.state_parts.chat_slot import NEW_SESSION_TITLE

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    state = _make_state(tmp_path / "sessions")
    caller = _slot(state, "chat-1")
    targets = []
    for _ in range(children):
        created = asyncio.run(sc.create_session(state, caller_session_key=_key(caller)))
        child = state.get_slot(created["target"])
        assert child._titled is False
        assert child.display_title == NEW_SESSION_TITLE
        targets.append(created["target"])

    restarted = _restart(tmp_path, targets)
    named_by_key = {
        t: restarted._slots[t].display_title
        for t in targets
        if restarted._slots[t]._titled or restarted._slots[t].display_title != NEW_SESSION_TITLE
    }
    assert named_by_key == {}, (
        f"{len(named_by_key)} of {children} untitled idle children came back titled "
        f"with their own key, so their first message will not name them: {named_by_key}"
    )


def test_a_titled_idle_child_keeps_its_title(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    state = _make_state(tmp_path / "sessions")
    caller = _slot(state, "chat-1")
    created = asyncio.run(
        sc.create_session(state, caller_session_key=_key(caller), title="Fix the flaky test")
    )

    restarted = _restart(tmp_path, [created["target"]])
    child = restarted._slots[created["target"]]
    assert child.title == "Fix the flaky test"
    assert child._titled is True
