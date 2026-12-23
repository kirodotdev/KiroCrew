"""A History resume checks the record's grant before the revived slot is published.

Driven through the real close and resume paths; the check itself is pinned in
``test_work_grant_mcp``.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

import pytest
from chat_test_helpers import _make_state, close_before_resume

from kiro_crew import execution_context
from kiro_crew.dashboard.chat_handlers import close_slot, resume_slot_from_history
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.dashboard.handlers import work_grant_mcp as grant
from kiro_crew.history import ConversationLog

# The grant check on resume is the runtime fabric's: it runs only with the switch on.
pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("runtime_fabric_on")]


async def _archived(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.autonudge._INSTANCE", None)
    state = _make_state(tmp_path)
    state.conversation_log = ConversationLog()
    state.sessions.get_provider.return_value = None
    state.sessions.remove = AsyncMock()
    slot = state.get_or_create_slot("archived")
    key = slot_history_key(slot)
    slot.messages.extend(
        [{"role": "user", "content": "m0"}, {"role": "assistant", "content": "m1"}]
    )
    slot._dirty = True
    await close_slot(state, slot, slot.key)
    await asyncio.to_thread(close_before_resume, state.conversation_log, key)
    return state, slot, key


async def test_a_history_resume_checks_the_grant_before_the_slot_is_published(
    tmp_path, monkeypatch
):
    state, slot, key = await _archived(tmp_path, monkeypatch)
    seen: list[tuple[str, str, bool]] = []
    monkeypatch.setattr(
        grant,
        "drop_closed_grant",
        lambda name, record: seen.append((name, record, state.get_slot(name) is None)),
    )

    outcome = await resume_slot_from_history(state, name=slot.key, history_key=key)

    assert outcome.refusal is None and outcome.slot is not None
    assert seen == [(slot.key, key, True)]


async def test_a_resume_goes_on_when_the_grant_check_and_its_drop_both_fail(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    state, slot, key = await _archived(tmp_path, monkeypatch)
    real = execution_context.read_session_execution

    def failing(session_key, **kw):
        if session_key == key:
            raise RuntimeError("unreadable")
        return real(session_key, **kw)

    monkeypatch.setattr(execution_context, "read_session_execution", failing)

    outcome = await resume_slot_from_history(state, name=slot.key, history_key=key)

    assert outcome.refusal is None and outcome.slot is not None


def _granted_record_for_a_closed_item(key: str, worker: str):
    from kiro_crew import work_ledger as wl
    from kiro_crew.execution_context import ExecutionContext, MemoryStoreRef

    wl.ensure_conductor("chat-d-conductor", depth=0, parent_item=None)
    created = wl.apply_conductor_action(
        "chat-d-conductor", "create", title="t", acceptance={"kind": "human_approval"}
    )
    item_id = created["item"].item_id
    wl.apply_conductor_action(
        "chat-d-conductor", "bind", item_id=item_id, worker_session_key=worker
    )
    wl.apply_conductor_action("chat-d-conductor", "close", item_id=item_id, state="abandoned")
    record = ExecutionContext(
        None,
        MemoryStoreRef("default"),
        "template",
        "kirocrew-worker",
        mcp_selection=("kirocrew-core",),
        mcp_granted=("slack",),
    )
    execution_context.bind_session_execution(key, record, replace_existing=True)


async def test_a_resume_whose_drop_write_loses_goes_on(tmp_path, monkeypatch):
    from kiro_crew.worker_mcp_selection import session_scope

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    state, slot, key = await _archived(tmp_path, monkeypatch)
    _granted_record_for_a_closed_item(key, slot.key)
    real = execution_context.bind_session_execution
    lost: list[str] = []

    def losing(session_key, execution, **kw):
        if session_key == key:
            lost.append(session_key)
            raise ValueError("session changed during admission")
        return real(session_key, execution, **kw)

    monkeypatch.setattr(execution_context, "bind_session_execution", losing)

    outcome = await resume_slot_from_history(state, name=slot.key, history_key=key)

    assert outcome.refusal is None and outcome.slot is not None
    granted = "slack" in (session_scope(key)[0] or ())
    assert granted and lost == [key, key]  # read again once: the next revive tries again


async def test_a_withdrawn_grants_queued_notice_leaves_the_workers_queue(tmp_path, monkeypatch):
    """The item closed before the busy worker's queue drained: nothing tells it to go on."""
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("worker")
    slot._turn_admission_reserved = True
    slot.queue_append("a person's message")
    grant._tell(state, slot, grant.granted_text(["slack"]))
    grant._tell(state, slot, "another notice")
    monkeypatch.setattr(grant, "_live_worker", lambda *_a: (slot, slot_history_key(slot)))
    monkeypatch.setattr(grant, "_clear", lambda *_a: None)

    await grant.drop_grants(state, slot.key)

    assert [entry["content"] for entry in slot._queue] == [
        "a person's message",
        "[Automation notice] another notice",
    ]
