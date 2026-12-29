"""An idle ``session_create`` child keeps its model choice across a restart.

For a child nobody has typed into, the birth metadata line is the only record on
disk. The restore reads a line with no ``model`` key as a legacy line and fills in
the model the agent's spec file declares, so the line always carries ``model``:
``""`` for a child that follows the default, the pick for a pinned one.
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

from kiro_crew.dashboard import chat_persistence as cp
from kiro_crew.dashboard import session_control as sc


def test_an_idle_child_comes_back_on_the_model_it_was_created_with(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    # The agent's spec file declares a model; the default-following child must not take it.
    monkeypatch.setattr(cp, "agent_model_map", lambda **kw: {"kirocrew": "spec-file-model"})
    state = _make_state(tmp_path / "sessions")
    caller = _slot(state, "chat-1")
    caller.agent = "kirocrew"

    def create(**kwargs) -> str:
        created = asyncio.run(sc.create_session(state, caller_session_key=_key(caller), **kwargs))
        return created["target"]

    unpinned = create()
    pinned = create(model="claude-sonnet-4.6")
    keys = [unpinned, pinned]

    (tmp_path / "open_slots.json").write_text(
        json.dumps({"keys": keys, "ts": 0.0}), encoding="utf-8"
    )
    restarted = _make_state(tmp_path / "sessions")
    assert cp.restore_open_slots(restarted) == 2

    models = {key: restarted._slots[key].model for key in keys}
    assert models == {unpinned: "", pinned: "claude-sonnet-4.6"}
