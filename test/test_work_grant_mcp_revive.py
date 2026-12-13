"""A History resume checks the record's grant before the revived slot is published.

Driven through the real close and resume paths; the check itself is pinned in
``test_work_grant_mcp``.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

import pytest
from chat_test_helpers import _make_state, close_before_resume

from kiro_crew.dashboard.chat_handlers import close_slot, resume_slot_from_history
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.dashboard.handlers import work_grant_mcp as grant
from kiro_crew.history import ConversationLog

pytestmark = pytest.mark.asyncio


async def test_a_history_resume_checks_the_grant_before_the_slot_is_published(
    tmp_path, monkeypatch
):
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
    seen: list[tuple[str, str, bool]] = []
    monkeypatch.setattr(
        grant,
        "drop_closed_grant",
        lambda name, record: seen.append((name, record, state.get_slot(name) is None)),
    )

    outcome = await resume_slot_from_history(state, name=slot.key, history_key=key)

    assert outcome.refusal is None and outcome.slot is not None
    assert seen == [(slot.key, key, True)]
