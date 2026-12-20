# SPDX-License-Identifier: Apache-2.0
"""A fork of a worker keeps the trigger list its conductor chose.

``session_create(skills=[...])`` sets ``slot.trigger_skills`` on a
``kirocrew-worker`` (or a Bot's own worker) and the turn matches over those keys
only (``worker_trigger_skills.listed_for``). A fork copies the parent's agent, so
the child runs the same worker template; without the list it runs no trigger
matching at all, since the worker is not a default agent. The list is set once at
birth like the harness pick (``slot.backend``), which the fork already carries.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state

from kiro_crew.agent_files import WORKER_AGENT_FILENAME
from kiro_crew.worker_trigger_skills import listed_for

WORKER = Path(WORKER_AGENT_FILENAME).stem


def _worker_parent(tmp_path, monkeypatch, *, listed):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("parent")
    slot.agent = WORKER
    slot.append("user", "open the release PR", "msg msg-u")
    slot.append("assistant", "branch pushed", "msg msg-a")
    slot._resumed_count = len(slot.messages)
    slot._disk_window_len = len(slot.messages)
    slot._dirty = False
    # What session_create(skills=[...]) leaves on an accepted worker.
    slot.trigger_skills = listed
    return state


async def _fork(state) -> str:
    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post("/api/chat/slots/parent/fork", json={})
        body = await resp.json()
    assert resp.status == 200, body
    return body["key"]


@pytest.mark.asyncio
async def test_the_fork_matches_over_the_parents_list(tmp_path, monkeypatch) -> None:
    state = _worker_parent(tmp_path, monkeypatch, listed=("pr-procedure", "cr-procedure"))

    child = state._slots[await _fork(state)]

    assert child.agent == WORKER  # positive control: the fork runs the same worker
    assert child.trigger_skills == ("pr-procedure", "cr-procedure")
    assert listed_for(child.agent, child.trigger_skills) == ("pr-procedure", "cr-procedure")


@pytest.mark.asyncio
async def test_the_list_is_in_the_forks_birth_save(tmp_path, monkeypatch) -> None:
    """A restart that rehydrates the fork from disk still gives it the list."""
    from kiro_crew.dashboard.chat_persistence import _rehydrate_slot_from_history

    state = _worker_parent(tmp_path, monkeypatch, listed=("pr-procedure",))
    key = await _fork(state)
    del state._slots[key]

    child = _rehydrate_slot_from_history(state, key)

    assert child is not None
    assert child.trigger_skills == ("pr-procedure",)


@pytest.mark.asyncio
async def test_a_worker_with_no_list_forks_with_none(tmp_path, monkeypatch) -> None:
    state = _worker_parent(tmp_path, monkeypatch, listed=None)

    child = state._slots[await _fork(state)]

    assert child.trigger_skills is None
