"""A person's answer to an approval tells the work ledger; the host's own decline does not.

``_on_permission_prompt`` (chat_turn/permission_prompt.py) calls
``work_ledger.note_approval_answered`` for the slot exactly where it releases
the approval hold: on an answer no host route made. That is what lets a worker's
"waits on an approval" item stop reading "needs you" once the person approves in the
worker's chat (``test_work_ledger_approval_answered`` pins the ledger half). An
approval the gateway declined itself, because nobody answered in time, is not a
person's answer and records nothing.
"""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock, patch

import pytest
from dashboard_approval_helpers import (
    _answer_approval,
    _complete_event,
    _context_builder,
    _drain,
    _make_slot,
    _make_state,
    _patch_stats,
    _permission_event,
    _set_stream,
)

from kiro_crew.dashboard.chat import _run_chat
from kiro_crew.dashboard.handlers import work_ledger
from kiro_crew.dashboard.state_parts.transcript_rows import parse_cls_meta
from kiro_crew.testing.synthetic_credentials import github_classic


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["approved", "rejected_once"])
async def test_a_person_answer_is_noted_for_the_worker_slot(tmp_path, outcome):
    state, client = _make_state(tmp_path, context_builder=_context_builder())
    slot = _make_slot("chat-1-worker")
    _set_stream(client, [_permission_event(), _complete_event()])
    noted = MagicMock()

    answer = asyncio.create_task(_answer_approval(slot, "req-1", outcome))
    try:
        with (
            _patch_stats(),
            patch.object(work_ledger, "note_approval_answered", noted),
        ):
            await _run_chat(state, slot, "hello")
    finally:
        await _drain(answer)

    noted.assert_called_once_with(state, "chat-1-worker")


@pytest.mark.asyncio
async def test_an_approval_nobody_answered_is_not_noted(tmp_path):
    state, client = _make_state(tmp_path, context_builder=_context_builder())
    # The host declines at once: no window left to wait in.
    state.approval_timeout_for = MagicMock(return_value=0)
    slot = _make_slot("chat-1-worker")
    _set_stream(client, [_permission_event(), _complete_event()])
    noted = MagicMock()

    with _patch_stats(), patch.object(work_ledger, "note_approval_answered", noted):
        await _run_chat(state, slot, "hello")

    noted.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("preview", "given", "left_out", "stated_whole", "whole"),
    [
        (True, '{"id": 1}', False, True, True),
        (True, '{"id": 1}', True, True, False),  # an argument was dropped or hidden before
        (True, '{"id": 1}', False, False, False),  # cut by the harness, or only its word for it
        (True, '{"key": "%s"}', False, True, False),
        (False, '{"id": 1}', False, True, False),
    ],
)
async def test_an_input_is_marked_whole_only_when_nothing_was_hidden_or_left_out(
    tmp_path, monkeypatch, preview, given, left_out, stated_whole, whole
):
    monkeypatch.setattr("kiro_crew.dashboard.decision_cards_gate.enabled", lambda cfg=None: preview)
    state, client = _make_state(tmp_path, context_builder=_context_builder())
    slot = _make_slot("chat-1-worker")
    event = _permission_event()
    event.tool_input = given.replace("%s", github_classic())
    event.tool_input_redacted = left_out
    event.raw_params_trusted = stated_whole
    _set_stream(client, [event, _complete_event()])
    shown: list[dict] = []

    def read_card() -> None:
        row = next(m for m in slot.messages if m.get("role") == "permission")
        shown.append(parse_cls_meta(row["cls"]))

    answer = asyncio.create_task(
        _answer_approval(slot, "req-1", "rejected_once", before_answer=read_card)
    )
    try:
        with _patch_stats():
            await _run_chat(state, slot, "hello")
    finally:
        await _drain(answer)

    assert shown[0]["tool_input"]
    assert shown[0].get("input_whole") == ("1" if whole else None)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("marked", "child", "pictured"), [(True, "", True), (True, "sub-1", False), (False, "", False)]
)
async def test_only_the_agents_own_call_shows_the_picture_drawn_for_its_command(
    tmp_path, marked, child, pictured
):
    """A sub-agent's call with the same command text is not the one the Bot drew for."""
    state, client = _make_state(tmp_path, context_builder=_context_builder())
    slot = _make_slot("chat-1-worker")
    slot._command_pictures = {"make deploy": object()}
    event = _permission_event("Bash", "execute")
    event.tool_input = '{"command": "make deploy"}'
    event.is_shell = True
    event.child_calls_marked = marked
    event.sub_session_id = child
    _set_stream(client, [event, _complete_event()])
    shown: list[dict] = []

    def read_card() -> None:
        row = next(m for m in slot.messages if m.get("role") == "permission")
        shown.append(parse_cls_meta(row["cls"]))

    answer = asyncio.create_task(
        _answer_approval(slot, "req-1", "rejected_once", before_answer=read_card)
    )
    try:
        with (
            _patch_stats(),
            patch("kiro_crew.dashboard.command_pictures.match", lambda slot, cmd: "a-picture"),
        ):
            await _run_chat(state, slot, "hello")
    finally:
        await _drain(answer)

    assert shown[0].get("picture") == ("a-picture" if pictured else None)
