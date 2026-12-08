"""An idle child ``session_create`` opened with no model keeps following its default
across a gateway restart.

The birth metadata line is the only record an idle newborn has. The restore reads a
line with no ``model`` key as a legacy line and pins the agent file's model on the
slot (``metadata_codec._read_model``), so the birth line must carry the key even
when nothing was pinned, as every other save does (``"model": ""``).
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
def test_unpinned_idle_children_come_back_unpinned(tmp_path, monkeypatch, children):
    from kiro_crew.dashboard import chat_persistence as cp

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    # The agent's own spec file declares a model, as a custom or app agent's does.
    monkeypatch.setattr(cp, "agent_model_map", lambda **kw: {"kirocrew": "spec-file-model"})
    state = _make_state(tmp_path / "sessions")
    caller = _slot(state, "chat-1")
    caller.agent = "kirocrew"
    targets = []
    for _ in range(children):
        created = asyncio.run(sc.create_session(state, caller_session_key=_key(caller)))
        assert "model" not in created, "the create pinned no model"
        assert state.get_slot(created["target"]).model == ""
        targets.append(created["target"])

    restarted = _restart(tmp_path, targets)
    pinned = {t: restarted._slots[t].model for t in targets if restarted._slots[t].model}
    assert pinned == {}, (
        f"{len(pinned)} of {children} idle children came back pinned to a model "
        f"nobody picked: {pinned}"
    )


def test_a_pinned_idle_child_keeps_its_pick(tmp_path, monkeypatch):
    from kiro_crew.dashboard import chat_persistence as cp

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setattr(cp, "agent_model_map", lambda **kw: {"kirocrew": "spec-file-model"})
    monkeypatch.setattr(sc, "_model_pin_refusal", lambda name, backend=None: None)
    state = _make_state(tmp_path / "sessions")
    caller = _slot(state, "chat-1")
    caller.agent = "kirocrew"
    created = asyncio.run(
        sc.create_session(state, caller_session_key=_key(caller), model="picked-model")
    )

    restarted = _restart(tmp_path, [created["target"]])
    assert restarted._slots[created["target"]].model == "picked-model"
