"""A drained turn waiting in admission names the queue ids of the sends it runs.

The dashboard finds those sends' rows by these ids (``queuedAdmissionRow``), so
Start now and Cancel sit on the turn that waits even when the drain re-admitted a
merge under a new work id, which no row names.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from chat_test_helpers import _make_state

from kiro_crew.shared_crew import admission_entry, turn_gate


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    st = _make_state(tmp_path)
    st.broadcast_ws = MagicMock()
    st.push_slots_update = MagicMock()
    return st


class _HeldAdmission:
    """An admission whose turn starts only once ``release`` is set."""

    def __init__(self) -> None:
        self.work = None
        self.release = asyncio.Event()

    async def run(self, turn, *, revalidate):
        await self.release.wait()
        await revalidate()
        return await turn


async def _noop() -> None:
    return None


@pytest.mark.asyncio
async def test_the_slot_row_names_the_drained_sends_until_the_turn_starts(state):
    slot = state.get_or_create_slot("drained")
    admission = _HeldAdmission()
    task = asyncio.ensure_future(
        admission_entry.admitted_chat_turn(
            slot.key,
            admission,
            _noop(),
            still_live=lambda: True,
            on_ended=list,
            queue_ids=("q-b", "q-c"),
        )
    )
    try:
        await asyncio.sleep(0)
        assert slot.to_dict()["admission_queue_ids"] == ["q-b", "q-c"]
        admission.release.set()
        await asyncio.wait_for(task, 30)
        assert slot.to_dict()["admission_queue_ids"] == []
    finally:
        admission.release.set()
        await asyncio.wait_for(task, 30)


@pytest.mark.asyncio
async def test_an_ending_turn_leaves_its_successors_queue_ids(state):
    slot = state.get_or_create_slot("successor")
    first, second = _HeldAdmission(), _HeldAdmission()
    kw = {"still_live": lambda: True, "on_ended": list}
    one = asyncio.ensure_future(
        admission_entry.admitted_chat_turn(slot.key, first, _noop(), queue_ids=("q-a",), **kw)
    )
    await asyncio.sleep(0)
    two = asyncio.ensure_future(
        admission_entry.admitted_chat_turn(slot.key, second, _noop(), queue_ids=("q-b",), **kw)
    )
    try:
        await asyncio.sleep(0)
        first.release.set()
        await asyncio.wait_for(one, 30)
        assert admission_entry.pending_queue_ids(slot.key) == ["q-b"]
    finally:
        first.release.set()
        second.release.set()
        await asyncio.wait_for(asyncio.gather(one, two), 30)
    assert admission_entry.pending_queue_ids(slot.key) == []


@pytest.mark.asyncio
async def test_a_drained_turn_hands_its_entries_queue_ids_to_admission(monkeypatch, state):
    slot = state.get_or_create_slot("gated")
    seen: list[tuple[str, ...]] = []

    async def no_parked(*_a, **_kw):
        return None

    async def admit_turn(**_kw):
        return SimpleNamespace(rejected=False, work=None)

    async def admitted_chat_turn(_key, _admission, turn, **kw):
        seen.append(tuple(kw["queue_ids"]))
        turn.close()

    monkeypatch.setattr(turn_gate, "_start_parked", no_parked)
    monkeypatch.setattr(turn_gate, "admit_turn", admit_turn)
    monkeypatch.setattr(admission_entry, "admitted_chat_turn", admitted_chat_turn)

    async def run():
        raise AssertionError("never runs here")

    entries = [{"id": "q-b", "content": "b"}, {"id": "q-c", "content": "c"}, {"content": "no id"}]
    with turn_gate.queued_work(entries):
        await turn_gate.gate_turn(state, slot, "b\n\nc", {}, run)
    await turn_gate.gate_turn(state, slot, "fresh", {}, run)
    assert seen == [("q-b", "q-c"), ()]
