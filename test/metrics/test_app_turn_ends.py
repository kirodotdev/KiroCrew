"""``kirocrew.app.turns`` for turns that end without a completion event."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from kiro_crew.dashboard.chat_turn import turn_entry, turn_failures, turn_reply_seams


@pytest.fixture
def counted(monkeypatch):
    rows: list[tuple] = []

    def record(app, outcome):
        rows.append((app, outcome))

    monkeypatch.setattr("kiro_crew.metrics.feature_usage.record_app_turn", record)
    return rows


class _Stop(Exception):
    pass


def _partial(turn, reason):
    """Run the seam up to the first await, which is all the count needs."""

    async def stop(*_a, **_k):
        raise _Stop

    with pytest.MonkeyPatch.context() as patch:
        patch.setitem(
            turn_reply_seams._persist_partial_reply.__globals__, "_settle_held_notices", stop
        )
        with pytest.raises(_Stop):
            asyncio.run(turn_reply_seams._persist_partial_reply(turn, reason))


def _turn():
    return SimpleNamespace(
        slot=SimpleNamespace(_app="weather"),
        state=None,
        client=SimpleNamespace(owning_app="weather"),
        _app_turn_counted=False,
        _app_turn_pending="",
        _app_turn_replayed=False,
    )


def test_an_abnormal_end_counts_once(counted):
    turn = _turn()
    _partial(turn, "error: auth required")
    _partial(turn, "error: auth required")
    assert counted == []
    turn_entry._count_abnormal_app_turn(turn)
    turn_entry._count_abnormal_app_turn(turn)
    assert counted == [("weather", "error")]


def test_a_turn_whose_replay_was_queued_is_not_counted(counted):
    turn = _turn()
    _partial(turn, "error: process died")
    turn._app_turn_replayed = True
    turn_entry._count_abnormal_app_turn(turn)
    assert counted == []


def test_a_transient_attempt_whose_continue_is_dropped_is_counted(counted):
    turn = _turn()
    _partial(turn, "error: transient attempt")
    turn_entry._count_abnormal_app_turn(turn)
    assert counted == [("weather", "error")]


def test_a_session_that_failed_to_start_is_counted_for_the_slots_app(counted):
    turn = _turn()
    turn.client = None
    turn.slot = SimpleNamespace(_app="weather")
    turn._app_turn_pending = "error"
    turn_entry._count_abnormal_app_turn(turn)
    assert counted == [("weather", "error")]


@pytest.mark.parametrize(("put_back", "replayed"), [(True, True), (False, False)])
def test_a_sign_in_failure_is_replayed_only_when_something_is_queued(put_back, replayed):
    slot = SimpleNamespace(key="s", _queue=[])
    turn = MagicMock(
        slot=slot, _queued_entries=(), _app_turn_replayed=False, _consumed_reported=False
    )

    async def requeue(*_a, **_k):
        if put_back:
            slot._queue.append({})

    def stop(*_a, **_k):
        raise _Stop

    with pytest.MonkeyPatch.context() as patch:
        scope = turn_failures._on_auth_required.__globals__
        patch.setitem(scope, "_requeue_auth_retry", requeue)
        patch.setitem(scope, "mark_signout_retained", stop)
        patch.setitem(scope, "_prompt_hooks_ran", lambda _turn: False)
        patch.setitem(scope, "turn_credit_cap", SimpleNamespace(ends_on_error=lambda _t: False))
        with pytest.raises(_Stop):
            asyncio.run(turn_failures._on_auth_required(turn, RuntimeError("signed out")))
    assert turn._app_turn_replayed is replayed
