"""A Bot chat send steered into the running reply keeps its paste and knowledge marks.

A Bot's chat sends every message with ``responsive: true``. While the Bot is
answering, ``responsive_chat.accept`` steers the message into that reply
(``_steer_first`` -> ``chat_delivery.steer_into_running_turn``), and the steer
writes the person's user row itself. A dispatched send's row keeps the send's
``meta.pastes`` (the composer's ``[ Paste #N ]`` blocks) and its knowledge mark, and
a queued send's row keeps both through the queue entry (``queue_for_next_turn``).
The steered row must keep them too, or a reload, another tab or another device
draws the whole pasted text and the whole ``[KNOWLEDGE CONTEXT ...]`` block as if
the person had typed it. When the reply ends before it reads the steer, the
teardown requeues the text and the drain writes the row from the entry, so the
entry must carry the blocks as well; so must the entry a take-back to the queue
writes.

Each case counts the paste blocks and knowledge marks on what the real code wrote.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from chat_test_helpers import _make_state

from kiro_crew.config import KiroCrewConfig
from kiro_crew.config.sections import KiroCrewAgentConfig
from kiro_crew.dashboard import chat_handlers, chat_runner
from kiro_crew.dashboard import responsive_chat as rc
from kiro_crew.dashboard import steer_retract
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_PASTED = "| a | b |\n| - | - |\n| 1 | 2 |\n- item one\n- item two"
_BLOCK = {"id": "p1", "seq": 1, "lines": 5, "content": _PASTED}
_MARK = {"len": 40, "hash": "1abc2de"}
_MESSAGE = f"{_PASTED}\nalso check this one"


def _send_meta():
    return {"sendId": "s-paste-1", "pastes": [_BLOCK], "knowledge": {"envelope": dict(_MARK)}}


_SENT_BLOCKS = len(_send_meta()["pastes"])


@pytest.fixture
def bot_chat(tmp_path, monkeypatch):
    state = _make_state(tmp_path)
    state.owner_id = ""
    state.broadcast_ws = MagicMock()
    slot = state.get_or_create_slot("member-default", agent="default", mode="member")
    slot._titled = True
    state.sessions.is_compacting = lambda key: False
    monkeypatch.setattr("kiro_crew.dashboard.chat_delivery.start_queue_persist", lambda *a: None)
    monkeypatch.setattr(chat_runner, "_gateway_shutdown_requested", lambda state: False)
    monkeypatch.setattr(chat_runner, "_memory_preparation_pending", lambda state: False)
    cfg = KiroCrewConfig()
    cfg.agents = {"default": KiroCrewAgentConfig()}
    monkeypatch.setattr(KiroCrewConfig, "load", lambda: cfg)
    binding = {"member": "default", "slot_key": slot.key, "memory_store": ""}
    monkeypatch.setattr(chat_handlers.members_mod, "read_dm_binding_for_slot", lambda key: binding)
    request = MagicMock()
    request.app = {"state": state}
    request.query = {"ws": "1"}
    claims = {"user": "local-app", "app": ""}
    request.get = lambda key, default=None: claims.get(key, default)
    request.__contains__.side_effect = claims.__contains__
    request.__getitem__.side_effect = claims.__getitem__
    yield state, slot, request
    if slot.task is not None:
        slot.task.cancel()


def _answering(slot, wires):
    """The Bot is mid-reply on a steer-capable client."""
    slot.task = asyncio.get_running_loop().create_future()
    rc.begin_turn(slot, protected=False)
    slot._active_turn_session_key = rc.effective_session_key(slot)

    async def steer(message, **_kw):
        wires.append(message)
        return True

    slot._acp_client = SimpleNamespace(
        awaiting_permission=False,
        has_active_turn=lambda: True,
        supports_steer=True,
        steer=steer,
    )
    slot.append("user", "Summarise the table I sent")


def _frames(state, kind):
    return [c.args[1] for c in state.broadcast_ws.call_args_list if c.args[0] == kind]


def _steer_rows(slot):
    return [m for m in slot.messages if (m.get("meta") or {}).get("steer")]


@pytest.mark.asyncio
async def test_a_steered_bot_send_keeps_its_paste_blocks_and_knowledge_mark(bot_chat):
    state, slot, request = bot_chat
    wires: list[str] = []
    _answering(slot, wires)

    response = await rc.accept(request, slot, _MESSAGE, _send_meta())

    assert b'"steered": true' in response.body, "precondition: the send took the steer arm"
    assert len(wires) == 1
    rows = _steer_rows(slot)
    assert len(rows) == 1
    meta = rows[0]["meta"]
    assert len(meta.get("pastes") or []) == _SENT_BLOCKS, "the steered row lost the paste blocks"
    assert meta.get("knowledgeEnvelope") == _MARK, "the steered row lost the knowledge mark"
    (push,) = _frames(state, "steer_push")
    assert len((push.get("meta") or {}).get("pastes") or []) == _SENT_BLOCKS
    assert (push.get("meta") or {}).get("knowledgeEnvelope") == _MARK


@pytest.mark.asyncio
async def test_a_steer_the_reply_never_read_keeps_its_paste_blocks_on_the_drained_row(
    bot_chat, monkeypatch
):
    state, slot, request = bot_chat
    wires: list[str] = []
    _answering(slot, wires)
    await rc.accept(request, slot, _MESSAGE, _send_meta())

    # The reply ends before kiro-cli echoes the steer: the teardown requeues it.
    chat_runner._requeue_unconsumed_steers(state, slot)
    assert len(slot._queue) == 1
    entry_meta = slot._queue[0]["meta"]
    assert (
        len(entry_meta.get("pastes") or []) == _SENT_BLOCKS
    ), "the requeued entry lost the send's paste blocks"
    assert entry_meta.get("knowledgeEnvelope") == _MARK

    async def run(*_a, **_k):
        return None

    monkeypatch.setattr(chat_runner, "_run_chat", run)
    slot.task.cancel()
    slot.task = None
    assert await chat_runner._start_next_queued_turn(state, slot)
    await asyncio.wait_for(slot.task, timeout=FALLBACK_TIMEOUT_SECS)
    # A Bot chat's drain reuses the row the steer wrote (``responsive_chat``), and
    # an ordinary chat's drain writes one from the entry: either way exactly one
    # row stands for the message, and it must keep the blocks.
    rows = [
        m
        for m in slot.messages
        if m.get("role") == "user"
        and m.get("content") == _MESSAGE
        and (m.get("meta") or {}).get("steerState") != "superseded"
    ]
    assert len(rows) == 1
    assert (
        len(rows[0]["meta"].get("pastes") or []) == _SENT_BLOCKS
    ), "the row of a requeued steer lost the paste blocks"


@pytest.mark.asyncio
async def test_a_steer_taken_back_to_the_queue_keeps_its_paste_blocks(bot_chat):
    state, slot, request = bot_chat
    wires: list[str] = []
    _answering(slot, wires)
    await rc.accept(request, slot, _MESSAGE, _send_meta())
    (row,) = _steer_rows(slot)

    record = steer_retract.SteerRetract(
        message=_MESSAGE,
        mid=row["meta"]["mid"],
        action=steer_retract.RETRACT_QUEUE,
        turn=slot.task,
    )
    steer_retract.take_back(state, slot, record)

    assert len(slot._queue) == 1
    entry_meta = slot._queue[0]["meta"]
    assert (
        len(entry_meta.get("pastes") or []) == _SENT_BLOCKS
    ), "the queued take-back lost the send's paste blocks"
    assert entry_meta.get("knowledgeEnvelope") == _MARK
