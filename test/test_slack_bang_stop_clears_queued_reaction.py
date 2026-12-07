"""The handler's ``!stop`` takes the ⏳ off the queued messages its stop drops.

``events.py`` intercepts a message that is exactly ``!stop``. One with words after it
(``!stop please``) is not caught there: it waits behind the running turn like any
message, and once it runs, ``_route_bang_command`` maps it by its first word to the
handler's ``!stop`` (``_bang_stop``). That stop drops the sender's queued messages
inside ``stop_turn``'s own pre-cancel clear, which hands the Slack side nothing, so
every message it dropped kept its ⏳ for good. The Stop buttons read what their stop
drops first (``_queued_by``) and take the ⏳ off each (``_unmark_dropped``).

Driven through the real router against a REAL ``SessionManager``: the turn the
``!stop please`` was aimed at has already ended (``no_turn``), a turn still answers
the cancel (``acked``), and one that does not (``timeout``, so ``stop_turn`` resets
the session and parks the other member's entry for the successor, whose ⏳ must stay).
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from compaction_stop_declined_helpers import _clear_channel_decline_markers  # noqa: F401
from test_slack_stop_buttons_clear_queued_reaction import _provider, _RunningTurn, _Slack
from test_slack_stop_clears_queued_reaction import _HOURGLASS, _FakeOrch

from kiro_crew.config import KiroCrewConfig
from kiro_crew.session import SessionManager
from kiro_crew.slack import events as slack_events
from kiro_crew.slack import handler as slack_handler
from kiro_crew.slack import interactions
from kiro_crew.slack.events_queue import _mark_queued, _queue_tags
from kiro_crew.testing.wait import finished

_THREAD = "100.0"
_ALICE = ("U_ALICE", "101.0")
_BOB = ("U_BOB", "102.0")
_ALICE_SHOWN = {("C1", _ALICE[1], _HOURGLASS)}
_BOTH_SHOWN = {("C1", _ALICE[1], _HOURGLASS), ("C1", _BOB[1], _HOURGLASS)}


@dataclass
class _After:
    """What Bob's ``!stop please`` left: the reactions shown and the entries kept."""

    shown: set[tuple[str, str, str]]
    queued: list[str]
    providers: int


async def _spawned_work_done(orch: Any, mgr: SessionManager) -> None:
    """The reaction removals the stop spawned, and a hard stop's successor start."""
    while pending := [t for t in (*orch._handler_tasks, *mgr._background_tasks) if not t.done()]:
        await asyncio.gather(*pending)


def _bang(text: str, *, cancel: str = "no_turn", compacting: bool = False) -> _After:
    """Alice and Bob each queued one message behind the thread's turn; Bob's *text* runs."""
    providers: list[Any] = []

    def _start(*_a: Any, **_kw: Any) -> Any:
        providers.append(_provider(cancel))
        return providers[-1]

    async def scenario() -> _After:
        mgr = SessionManager(KiroCrewConfig(), provider_factory=_start)
        try:
            return await _scenario(mgr)
        finally:
            await mgr.close_all()

    async def _scenario(mgr: SessionManager) -> _After:
        await mgr.get_or_create(_THREAD)
        mgr.release(_THREAD)
        slack = _Slack()
        orch = _FakeOrch(slack)
        orch.sessions = mgr
        # The ``!stop please`` itself runs as the turn the router registered on the key.
        orch._session_tasks[_THREAD] = _RunningTurn()
        for user, ts in (_ALICE, _BOB):
            # The fields the Slack router queues a message with.
            tags = {"channel": "C1", "thread_ts": _THREAD, "sender_id": user}
            mgr.enqueue(_THREAD, ts, f"{user} asked", force=True, **tags, **_queue_tags(user, "C1"))
            await _mark_queued(orch, "C1", ts)
        assert slack.shown == _BOTH_SHOWN
        if compacting:
            mgr._compacting.add(_THREAD)
        with (
            # The orchestrator the Stop buttons read, set by ``interactions.init``.
            patch.object(interactions, "_orch", orch),
            patch.object(slack_handler, "is_owner", return_value=False),
            patch.object(slack_handler, "is_allowed_user", return_value=True),
            patch.object(slack_handler, "is_shared_user", return_value=False),
            patch.object(slack_handler, "is_shared_listed", return_value=False),
            patch.object(slack_handler, "sel", return_value=MagicMock()),
            patch.object(slack_events, "_dispatch_queued", new=AsyncMock()),
        ):
            handled = await slack_handler._route_bang_command(
                text, slack, mgr, "C1", _THREAD, "103.0", _THREAD, "U_BOB", None
            )
            assert handled, "the router answered the command; it never reaches the model"
            await finished(_spawned_work_done(orch, mgr), "the stop's spawned work")
        session = mgr._sessions.get(mgr._fold_key(_THREAD))
        queued = [entry[0] for entry in session.queue] if session else []
        return _After(set(slack.shown), queued, len(providers))

    return asyncio.run(scenario())


class TestTheHandlersStopTakesTheHourglassOffWhatItDrops:
    @pytest.mark.parametrize(
        "cancel", ["no_turn", "acked", "timeout"], ids=["turn-ended", "soft", "escalated"]
    )
    def test_stop_with_words_takes_off_only_the_senders_hourglass(self, cancel: str) -> None:
        after = _bang("!stop please", cancel=cancel)

        assert (after.providers > 1) == (cancel == "timeout"), "only the escalation resets"
        assert _BOB[1] not in after.queued, "Bob's message was dropped"
        assert after.shown == _ALICE_SHOWN


class TestWhatTheHandlersStopKeepsKeepsItsHourglass:
    def test_a_stop_declined_on_a_compacting_session_keeps_every_hourglass(self) -> None:
        after = _bang("!stop please", cancel="acked", compacting=True)

        assert after.providers == 1, "declined: nothing was reset"
        assert after.queued == [_ALICE[1], _BOB[1]]
        assert after.shown == _BOTH_SHOWN
