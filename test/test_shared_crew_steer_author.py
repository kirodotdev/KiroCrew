"""A teammate's steer names them, on the row, the live push and a requeue.

A send that lands while the session's turn runs is steered into that turn. The
plain send and the queued send carry the server-named Shared Crew author; the
steer must too, or a teammate's mid-turn message draws as the viewer's own,
with no name, for every other reader.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from chat_test_helpers import _make_state
from steer_requeue_helpers import _running_slot

from kiro_crew.dashboard.chat_delivery import STEER_STEERED, steer_into_running_turn
from kiro_crew.shared_crew.attribution import author_stamp
from kiro_crew.shared_crew.contracts import MESSAGE_AUTHOR_META_KEY

AUTHOR = {"id": "kiro_relay:u-7", "kind": "human", "display": {"name": "teammate@example.com"}}


def _steer_client():
    client = MagicMock()
    client.supports_steer = True
    client.steer = AsyncMock(return_value=True)
    return client


@pytest.mark.asyncio
async def test_a_teammates_steer_row_and_push_name_the_teammate(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    slot = _running_slot(state)
    slot._acp_client = _steer_client()

    outcome = await steer_into_running_turn(
        state, slot, "B here, mid-turn", user_origin=True, admission={}, author=AUTHOR
    )

    assert outcome == STEER_STEERED
    row = next(m for m in slot.messages if m.get("content") == "B here, mid-turn")
    assert row["meta"][MESSAGE_AUTHOR_META_KEY] == AUTHOR
    pushes = [c.args[1] for c in state.broadcast_ws.call_args_list if c.args[0] == "steer_push"]
    assert pushes and pushes[-1]["meta"][MESSAGE_AUTHOR_META_KEY] == AUTHOR
    # Held for the requeue, so a steer the turn never takes drains with its author.
    assert slot._steer_attachment_meta["B here, mid-turn"][MESSAGE_AUTHOR_META_KEY] == AUTHOR


@pytest.mark.asyncio
async def test_a_steer_with_no_author_keeps_its_old_shape(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    slot = _running_slot(state)
    slot._acp_client = _steer_client()

    await steer_into_running_turn(state, slot, "owner text", user_origin=True, admission={})

    row = next(m for m in slot.messages if m.get("content") == "owner text")
    assert MESSAGE_AUTHOR_META_KEY not in row["meta"]
    assert "owner text" not in slot._steer_attachment_meta


class _PanelSteerReq(dict):
    """``POST .../crew-workers/{worker}/steer`` as the route reads it."""

    def __init__(self, state, message: str) -> None:
        super().__init__()
        self.app = {"state": state}
        self.match_info = {"slot": "chat-1-root", "worker": "chat-2-worker"}
        self._body = {"message": message}

    async def json(self):
        return self._body


@pytest.mark.asyncio
@pytest.mark.parametrize("running", [True, False], ids=["running", "idle"])
async def test_a_teammates_crew_panel_steer_names_the_teammate(tmp_path, monkeypatch, running):
    """The Crew panel's steer into a worker is the person's send, so it carries their
    author as the worker's own composer does: on the live push and the requeue hold
    of a running worker, and on the queue entry an idle worker's drain reads."""
    from teammate_caller import TEAMMATE_ALIAS, TEAMMATE_INVITE, publish_teammate

    from kiro_crew import crew_mode
    from kiro_crew.dashboard import chat_handlers, chat_runner, session_control
    from kiro_crew.dashboard.handlers import crew_workers
    from kiro_crew.shared_crew.identity import ssm_principal

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    if running:
        slot = _running_slot(state, "chat-2-worker")
        slot._acp_client = _steer_client()
    else:
        slot = state.get_or_create_slot("chat-2-worker")

    async def nothing(*_a, **_k):
        return None

    async def no_rows(_state):
        return []

    monkeypatch.setattr(crew_workers, "_gate", nothing)
    monkeypatch.setattr(crew_workers, "_load_window", nothing)
    monkeypatch.setattr(crew_workers, "_stamped_rows", no_rows)
    monkeypatch.setattr(crew_workers, "_root_row", lambda _r, _k: {"key": "chat-1-root"})
    monkeypatch.setattr(crew_mode, "workers_of", lambda _r, _k: [{"key": "chat-2-worker"}])
    monkeypatch.setattr(session_control, "containment_meta", lambda *_a, **_k: {})
    monkeypatch.setattr(chat_handlers, "_HELD_CREW_STEERS", {})
    # The idle worker's entry stays queued, where the drain would read its stamp.
    monkeypatch.setattr(chat_runner, "_start_next_queued_turn", nothing)
    request = _PanelSteerReq(state, "B here")
    publish_teammate(request)

    resp = await crew_workers.api_crew_worker_steer(request)  # type: ignore[arg-type]

    assert resp.status == 200, resp.text
    teammate = author_stamp(ssm_principal(TEAMMATE_INVITE, TEAMMATE_ALIAS))
    if running:
        pushes = [c.args[1] for c in state.broadcast_ws.call_args_list if c.args[0] == "steer_push"]
        assert pushes and pushes[-1].get("meta", {}).get(MESSAGE_AUTHOR_META_KEY) == teammate
        held = slot._steer_attachment_meta.get("B here", {})
        assert held.get(MESSAGE_AUTHOR_META_KEY) == teammate
    else:
        (entry,) = slot._queue
        assert entry.get("meta", {}).get(MESSAGE_AUTHOR_META_KEY) == teammate
