"""A dashboard turn that landed its re-injected copy pays the persisted mark.

The dashboard treats any non-cancelled, non-recovering stop as landed for
re-injection (``turn._turn_lands``): the in-memory flag is not given back, so
the record sends no second copy. The persisted copy of the mark must agree with
that verdict; otherwise the next session record (a gateway restart, an idle
resume) reads the stale mark and sends the whole post-compaction block again
into a provider context that already holds it.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from session_helpers import (  # noqa: F401 -- the fixture is requested by name
    _mock_provider_factory,
    cfg_fixture,
)

from kiro_crew.dashboard import chat_runner
from kiro_crew.messaging.dispatch import rearm_reinjection
from kiro_crew.session import SessionManager
from kiro_crew.session_map import COMPACTED_FLAG

pytestmark = pytest.mark.usefixtures("ample_host_free_memory")

KEY = "thread1"


def _new_record(mgr: SessionManager) -> None:
    """What a restart leaves on a resumed record: no in-memory mark, nothing taken."""
    mgr._sessions[KEY].needs_context_reinjection = False
    mgr._sessions[KEY].compaction_mark_taken = False


async def _land_dashboard_turn(mgr: SessionManager, monkeypatch, stop_reason: str) -> None:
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
        assistant_text="ok",
        _reply_mids_snapshot=None,
        _compaction_notice_chunks=[],
    )
    await chat_runner._turn_context_usage(turn)
    assert turn._turn_landed is True
    # ``_turn_settle_debts``: a consumed flag on a landed turn is not given back.
    rearm_reinjection(mgr, KEY, consumed=True, landed=turn._turn_landed)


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
