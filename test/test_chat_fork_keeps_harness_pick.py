"""A fork runs on the harness its parent was created on.

``session_create(backend=...)`` stores the harness a chat runs on as
``slot.backend`` and publishes it to the selection's pick table, and every
allocation of that chat hands it to the selection gate as ``backend_override``.
A fork copies the parent's agent, model and effort, which were judged against
that harness, so the child carries the pick too, through its birth save, or its
first turn starts on the default harness with a model picked for another one.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state

from kiro_crew import members
from kiro_crew.agent_sdk.backends import backend_from_stored
from kiro_crew.dashboard.chat_turn.model_fallback import _slot_backend_allocation_kwargs
from kiro_crew.dashboard.chat_utils import effective_session_key


def _seeded_state(tmp_path, monkeypatch, *, backend: str):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("parent")
    slot.append("user", "investigate the flaky test", "msg msg-u")
    slot.append("assistant", "found it: a shared temp dir", "msg msg-a")
    slot._resumed_count = len(slot.messages)
    slot._disk_window_len = len(slot.messages)
    slot._dirty = False
    if backend:
        # The two writes session_create(backend=...) makes for an accepted pick.
        slot.backend = backend
        members.note_session_backend_pick(slot.key, backend)
    return state


async def _fork(state) -> str:
    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post("/api/chat/slots/parent/fork", json={})
        body = await resp.json()
    assert resp.status == 200, body
    return body["key"]


@pytest.mark.asyncio
@pytest.mark.parametrize("stored", ["kiro", "claude", "codex"])
async def test_the_fork_allocates_on_the_parents_harness(tmp_path, monkeypatch, stored) -> None:
    """Every stored spelling, Kiro CLI's ``"kiro"`` (runtime id ``""``) included."""
    state = _seeded_state(tmp_path, monkeypatch, backend=stored)

    child = state._slots[await _fork(state)]

    runtime_id = backend_from_stored(stored)
    assert isinstance(runtime_id, str)
    assert child.backend == stored
    assert _slot_backend_allocation_kwargs(child) == {"backend_override": runtime_id}
    assert members.session_backend_pick(effective_session_key(child)) == runtime_id


@pytest.mark.asyncio
async def test_the_harness_is_in_the_birth_save(tmp_path, monkeypatch) -> None:
    """A restart that rehydrates the fork from disk still runs it on the parent's harness."""
    from kiro_crew.dashboard.chat_persistence import _rehydrate_slot_from_history

    state = _seeded_state(tmp_path, monkeypatch, backend="claude")
    key = await _fork(state)
    del state._slots[key]
    members.note_session_backend_pick(key, "")  # a restart starts with an empty table

    child = _rehydrate_slot_from_history(state, key)

    assert child is not None
    assert child.backend == "claude"
    pick = members.session_backend_pick(effective_session_key(child))
    assert pick == backend_from_stored("claude")


@pytest.mark.asyncio
async def test_a_parent_with_no_pick_forks_with_none(tmp_path, monkeypatch) -> None:
    state = _seeded_state(tmp_path, monkeypatch, backend="")

    child = state._slots[await _fork(state)]

    assert child.backend == ""
    assert _slot_backend_allocation_kwargs(child) == {}
    assert members.session_backend_pick(effective_session_key(child)) is None


@pytest.mark.asyncio
async def test_a_failed_fork_takes_its_pick_back(tmp_path, monkeypatch) -> None:
    """A fork answered with a failure after the shape leaves no pick under the child's key."""
    from kiro_crew.dashboard import chat_fork

    state = _seeded_state(tmp_path, monkeypatch, backend="claude")
    monkeypatch.setattr(chat_fork, "sel", lambda: MagicMock())
    minted: list = []

    def failing_stamp_for(_source_slot):
        def stamp(child):
            minted.append(child)
            raise RuntimeError("stamp failed")

        return stamp

    monkeypatch.setattr(chat_fork, "_inherit_pin", failing_stamp_for)
    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post("/api/chat/slots/parent/fork", json={})
    assert resp.status == 500

    assert len(minted) == 1
    # Positive control: the shape ran and gave the child the pick.
    assert minted[0].backend == "claude"
    assert members.session_backend_pick(effective_session_key(minted[0])) is None
    assert members.session_backend_pick("parent") == backend_from_stored("claude")
