"""A fork runs on the harness its parent was created on.

``session_create(backend=...)`` stores the harness a chat runs on as
``slot.backend`` and in the selection's pick table, and every allocation of that
chat hands it to the selection gate as ``backend_override``. A fork copies the
parent's agent, model and effort, which were judged against that harness, so the
child must carry the pick too, through the birth save, or its first turn starts
on the default harness with a model picked for another one.
"""

from __future__ import annotations

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state

from kiro_crew import members
from kiro_crew.agent_sdk.backends import (
    BASELINE_SELECTABLE_BACKENDS,
    backend_to_stored,
)
from kiro_crew.dashboard.chat_utils import effective_session_key


def _seeded_state(tmp_path, *, backend: str):
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("parent")
    slot.append("user", "investigate the flaky test", "msg msg-u")
    slot.append("assistant", "found it: a shared temp dir", "msg msg-a")
    slot._resumed_count = len(slot.messages)
    slot._disk_window_len = len(slot.messages)
    slot._dirty = False
    if backend:
        # What session_create(backend=...) writes for an accepted pick.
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
@pytest.mark.parametrize("runtime_id", sorted(BASELINE_SELECTABLE_BACKENDS), ids=backend_to_stored)
async def test_the_fork_allocates_on_the_parents_harness(tmp_path, monkeypatch, runtime_id) -> None:
    """Every selectable harness, Kiro CLI's stored ``"kiro"`` pick included."""
    from kiro_crew.dashboard.chat_runner import _slot_backend_allocation_kwargs

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    stored = backend_to_stored(runtime_id)
    state = _seeded_state(tmp_path, backend=stored)

    key = await _fork(state)
    child = state._slots[key]

    assert child.backend == stored
    assert _slot_backend_allocation_kwargs(child) == {"backend_override": runtime_id}
    assert members.session_backend_pick(effective_session_key(child)) == runtime_id


@pytest.mark.asyncio
async def test_the_harness_is_in_the_birth_save(tmp_path, monkeypatch) -> None:
    """A restart that rehydrates the fork from disk still runs it on the parent's harness."""
    from kiro_crew.dashboard.chat_persistence import _rehydrate_slot_from_history

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _seeded_state(tmp_path, backend="claude")

    key = await _fork(state)
    del state._slots[key]
    members.note_session_backend_pick(key, "")  # a restart starts with an empty table

    child = _rehydrate_slot_from_history(state, key)

    assert child is not None
    assert child.backend == "claude"
    assert members.session_backend_pick(effective_session_key(child)) == "claude"


@pytest.mark.asyncio
async def test_a_parent_with_no_pick_forks_with_none(tmp_path, monkeypatch) -> None:
    from kiro_crew.dashboard.chat_runner import _slot_backend_allocation_kwargs

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _seeded_state(tmp_path, backend="")

    key = await _fork(state)
    child = state._slots[key]

    assert child.backend == ""
    assert _slot_backend_allocation_kwargs(child) == {}
    assert members.session_backend_pick(effective_session_key(child)) is None


@pytest.mark.asyncio
async def test_a_failed_fork_leaves_no_pick_behind(tmp_path, monkeypatch) -> None:
    """A fork answered with a failure after the shape withdraws the child's pick too."""
    from unittest.mock import MagicMock

    from kiro_crew.dashboard import chat_fork

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr(chat_fork, "sel", lambda: MagicMock())
    state = _seeded_state(tmp_path, backend="claude")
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
    # Positive control: the shape ran and handed the child the pick.
    assert minted[0].backend == "claude"
    assert members.session_backend_pick(minted[0].key) is None
    assert members.session_backend_pick("parent") == "claude"
