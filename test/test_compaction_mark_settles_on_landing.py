"""A dashboard turn that landed its re-injected copy pays the persisted mark.

A dashboard turn whose completion arrived with a stop the backend keeps (a
success, or a turn cut at its token or step cap) does not give the in-memory
flag back, so the record sends no second copy. The persisted copy of the mark
must agree with that verdict; otherwise the next session record (a gateway
restart, an idle resume) reads the stale mark and sends the whole
post-compaction block again into a provider context that already holds it. A
refusal, an error or a turn with no completion keeps the copy owed in both.
"""

from __future__ import annotations

import itertools
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from chat_runner_coverage_helpers import (
    _coding_tool_call,
    _coding_tool_result,
    _complete,
    _drive,
    _quiet_sel,
    _runner_state,
    _set_stream,
    _settle,
    _slot,
)
from session_helpers import (  # noqa: F401 -- the fixture is requested by name
    _mock_provider_factory,
    cfg_fixture,
)

from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard.chat_turn import recovery
from kiro_crew.messaging.dispatch import rearm_reinjection
from kiro_crew.session import SessionManager
from kiro_crew.session_map import COMPACTED_FLAG

pytestmark = pytest.mark.usefixtures("ample_host_free_memory")

KEY = "thread1"


def _new_record(mgr: SessionManager) -> None:
    """What a restart leaves on a resumed record: no in-memory mark, nothing taken."""
    mgr._sessions[KEY].needs_context_reinjection = False
    mgr._sessions[KEY].compaction_mark_taken = False


async def _land_dashboard_turn(
    mgr: SessionManager,
    monkeypatch,
    stop_reason: str,
    *,
    saw_terminal: bool = True,
    empty_verdict: bool = False,
    session_reset: bool = False,
) -> None:
    """Settle one dashboard turn the way the runner does: usage, then debts."""
    monkeypatch.setattr(chat_runner, "_context_usage_payload", lambda *a: {})
    monkeypatch.setattr(chat_runner, "record_interaction_event", lambda *a: None)
    monkeypatch.setattr(mgr, "check_context_usage", lambda *a, **k: None)
    state = MagicMock()
    state.sessions = mgr
    turn = SimpleNamespace(
        _escalation=MagicMock(),
        _responsive_owner=object(),
        _responsive_turn=SimpleNamespace(owner=None, interrupted=False),
        client=SimpleNamespace(context_usage_pct=lambda: 1.0, last_prompt_stats=None),
        session_key=KEY,
        slot=SimpleNamespace(key="s1", messages=[], _turn_reply_mids=None),
        state=state,
        _turn_lands=True,
        _stop_reason=stop_reason,
        _saw_terminal_event=saw_terminal,
        _had_empty_response_verdict=empty_verdict,
        # An empty verdict here is a give-up that did no work (see the runner tests).
        _empty_verdict_left_prompt_unanswered=empty_verdict,
        _terminal_synthetic=False,
        needs_conversation_discard=False,
        needs_session_reset=session_reset,
        assistant_text="ok",
        _reply_mids_snapshot=None,
        _compaction_notice_chunks=[],
    )
    await chat_runner._turn_context_usage(turn)
    assert turn._turn_landed is True
    # ``_turn_settle_debts``: the re-arm reads the copy's own verdict.
    rearm_reinjection(mgr, KEY, consumed=True, landed=chat_runner._copy_landed(turn))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "stop_reason",
    [chat_runner.STOP_REASON_END_TURN, chat_runner.STOP_REASON_MAX_TURN_REQUESTS, "max_tokens", ""],
    ids=["end_turn", "max_turn_requests", "max_tokens", "absent"],
)
async def test_one_copy_per_compaction_across_a_restart(cfg, monkeypatch, stop_reason):
    mgr = SessionManager(cfg, provider_factory=_mock_provider_factory())
    try:
        await mgr.get_or_create(KEY)
        mgr.release(KEY)
        mgr.mark_needs_reinjection(KEY)  # one compaction
        copies = 0

        _new_record(mgr)  # the restart that followed it
        copies += mgr.consume_needs_reinjection(KEY)
        await _land_dashboard_turn(mgr, monkeypatch, stop_reason)
        assert mgr.consume_needs_reinjection(KEY) is False, "the record sends one copy"

        _new_record(mgr)  # the next restart; no compaction since the landed copy
        copies += mgr.consume_needs_reinjection(KEY)

        assert copies == 1
        assert mgr._session_map.get_flag(KEY, COMPACTED_FLAG) is False
    finally:
        await mgr.close_all()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("stop_reason", "saw_terminal", "empty_verdict", "session_reset"),
    [
        ("refusal", True, False, False),
        ("error: boom", True, False, False),
        ("", False, False, False),
        ("end_turn", True, True, False),
        ("max_turn_requests", True, False, True),
    ],
    ids=["refusal", "error", "no_completion", "empty_response_given_up", "capped_then_reset"],
)
async def test_a_dashboard_turn_whose_copy_was_not_kept_still_owes_it(
    cfg, monkeypatch, stop_reason, saw_terminal, empty_verdict, session_reset
):
    """The dashboard counts these turns landed, but the copy they carried stays owed."""
    mgr = SessionManager(cfg, provider_factory=_mock_provider_factory())
    try:
        await mgr.get_or_create(KEY)
        mgr.release(KEY)
        mgr.mark_needs_reinjection(KEY)
        _new_record(mgr)
        assert mgr.consume_needs_reinjection(KEY) is True
        await _land_dashboard_turn(
            mgr,
            monkeypatch,
            stop_reason,
            saw_terminal=saw_terminal,
            empty_verdict=empty_verdict,
            session_reset=session_reset,
        )
        assert mgr._session_map.get_flag(KEY, COMPACTED_FLAG) is True
        _new_record(mgr)
        assert mgr.consume_needs_reinjection(KEY) is True
    finally:
        await mgr.close_all()


@pytest.mark.asyncio
async def test_a_turn_that_did_not_land_still_owes_the_copy(cfg):
    """The at-least-once half: the fix must not skip a copy the model needs."""
    mgr = SessionManager(cfg, provider_factory=_mock_provider_factory())
    try:
        await mgr.get_or_create(KEY)
        mgr.release(KEY)
        mgr.mark_needs_reinjection(KEY)
        _new_record(mgr)
        assert mgr.consume_needs_reinjection(KEY) is True
        rearm_reinjection(mgr, KEY, consumed=True, landed=False)
        _new_record(mgr)
        assert mgr.consume_needs_reinjection(KEY) is True
    finally:
        await mgr.close_all()


@pytest.mark.asyncio
async def test_a_compaction_during_the_landed_turn_keeps_the_mark(cfg):
    mgr = SessionManager(cfg, provider_factory=_mock_provider_factory())
    try:
        await mgr.get_or_create(KEY)
        mgr.release(KEY)
        mgr.mark_needs_reinjection(KEY)
        _new_record(mgr)
        assert mgr.consume_needs_reinjection(KEY) is True
        rearm_reinjection(mgr, KEY, consumed=True, landed=True, compacted=True)
        _new_record(mgr)
        assert mgr.consume_needs_reinjection(KEY) is True
    finally:
        await mgr.close_all()


# --- Through the real runner -------------------------------------------------
#
# The settle reads the runner's own empty-response verdict, so these drive
# ``_run_chat`` with a scripted stream and record the ``landed=`` the re-arm gets.
# ``_drive`` pre-spends the empty-response retries: an empty reply ends on the
# give-up rung, the one that lets a turn land with nothing in its last segment.


def _tool_work() -> list:
    return [_coding_tool_call(), _coding_tool_result()]


async def _rearm_verdict(tmp_path, events, *, retries_spent: bool = True) -> bool:
    """Run one turn that took the re-injected copy; return whether the re-arm settled it.

    The real ``rearm_reinjection`` runs against the session stand-in: a landed copy
    settles the mark (``note_reinjection_landed``), an unlanded one re-arms it
    (``mark_needs_reinjection``). Only the first turn takes the copy, so a
    continuation the runner queued cannot answer for it.
    """
    builder = MagicMock()
    builder.ensure_store = AsyncMock(return_value=object())
    builder.build_message.return_value = ("fixture context", None)
    state, client = _runner_state(tmp_path, context_builder=builder)
    state.sessions.consume_needs_reinjection = MagicMock(
        side_effect=itertools.chain([True], itertools.repeat(False))
    )
    _set_stream(client, events)
    slot = _slot()
    if retries_spent:
        await _drive(state, slot)
    else:
        with _quiet_sel():
            await chat_runner._run_chat(state, slot, "hello")
        await _settle(slot)
    settled = state.sessions.note_reinjection_landed.call_count
    rearmed = state.sessions.mark_needs_reinjection.call_count
    assert (settled, rearmed) in {(1, 0), (0, 1)}, (settled, rearmed)
    return settled == 1


@pytest.mark.asyncio
async def test_a_turn_that_ran_tools_and_closed_without_text_keeps_its_copy(tmp_path, monkeypatch):
    """Tools ran, then ``end_turn`` with no closing text: the copy is in the conversation.

    The runner gives the empty verdict to any turn whose last segment is empty, but
    a turn that did work keeps it apart (``_empty_verdict_left_prompt_unanswered``
    is False). Re-arming on the bare verdict would send the whole block again.
    """
    monkeypatch.setattr(recovery, "_empty_auto_continue_enabled", lambda: False)
    landed = await _rearm_verdict(tmp_path, [*_tool_work(), _complete("end_turn")])
    assert landed is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("events", "expected"),
    [
        pytest.param([_complete("end_turn")], False, id="empty_give_up_with_no_work"),
        pytest.param(_tool_work(), False, id="never_completed"),
        pytest.param([*_tool_work(), _complete("max_tokens")], True, id="capped_after_work"),
        pytest.param(
            [*_tool_work(), _complete("max_turn_requests")], True, id="request_cap_after_work"
        ),
    ],
)
async def test_the_runner_verdict_next_to_it(tmp_path, monkeypatch, events, expected):
    """A give-up that did nothing and a turn with no completion still owe the copy;
    a capped turn keeps it."""
    monkeypatch.setattr(recovery, "_empty_auto_continue_enabled", lambda: False)
    assert await _rearm_verdict(tmp_path, events) is expected


@pytest.mark.asyncio
async def test_with_auto_continue_on_the_continued_turn_still_owes_it(tmp_path, monkeypatch):
    """The productive empty turn queues a continuation and does not land, so the
    copy rides the continuation: one extra copy at most, never a lost one."""
    monkeypatch.setattr(recovery, "_empty_auto_continue_enabled", lambda: True)
    events = [*_tool_work(), _complete("end_turn")]
    assert await _rearm_verdict(tmp_path, events, retries_spent=False) is False
