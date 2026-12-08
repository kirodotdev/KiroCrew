"""A Slack Stop button takes the ⏳ off the queued messages its stop drops.

``_mark_queued`` puts ⏳ on a message that waits behind a running turn. It comes off
when the message's own turn starts (``_dispatch_queued``) or when a ``!stop`` drops
it (the stop hold's settle, ``test_slack_stop_clears_queued_reaction.py``). The
confirm Stop and the inline Stop drop the presser's queued messages, and Kill Now
drops everybody's, through ``stop_turn``'s own pre-cancel clear, which reaches
neither, so every message they drop kept its ⏳ for good.

Driven against a REAL ``SessionManager``: a soft stop (the provider acks the cancel)
and an escalated one (it does not, so ``stop_turn`` resets the session, and the reset
parks the other member's entry for the successor, whose ⏳ must stay).
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from compaction_stop_declined_helpers import _clear_channel_decline_markers  # noqa: F401
from test_slack_stop_clears_queued_reaction import _HOURGLASS, _FakeOrch, _FakeSlack

from kiro_crew.config import KiroCrewConfig
from kiro_crew.session import SessionManager
from kiro_crew.slack import events as slack_events
from kiro_crew.slack import interactions
from kiro_crew.slack.events_queue import _mark_queued, _queue_tags
from kiro_crew.testing.wait import finished

_THREAD = "100.0"
_ALICE = ("U_ALICE", "101.0")
_BOB = ("U_BOB", "102.0")
_ALICE_SHOWN = {("C1", _ALICE[1], _HOURGLASS)}
_BOTH_SHOWN = {("C1", _ALICE[1], _HOURGLASS), ("C1", _BOB[1], _HOURGLASS)}


class _Slack(_FakeSlack):
    """Shows reactions as Slack does, and takes the notices a stop posts."""

    def __init__(self) -> None:
        super().__init__()
        self.post_message = AsyncMock(return_value="200.0")
        self.update_message = AsyncMock()
        self.post_ephemeral = AsyncMock()


class _RunningTurn:
    """The turn the router registered on the thread, still running at the press."""

    def done(self) -> bool:
        return False

    def cancel(self) -> None:
        pass


def _provider(cancel: str) -> Any:
    """A live turn whose cancel answers *cancel*: ``acked`` is soft, ``timeout`` escalates."""
    provider = AsyncMock()
    provider.cwd = ""
    provider.disown_work_dir = MagicMock()
    provider.memory_mode = "persistent"
    provider.is_process_alive = lambda: True
    provider.context_usage_pct = lambda: 10.0
    provider.context_usage_unknown = lambda: False
    provider.context_window_tokens = lambda: 0
    provider.has_active_turn = lambda: True
    provider.runtime_info = lambda: (None, None)
    provider.cancel = AsyncMock(return_value=cancel)
    return provider


@dataclass
class _After:
    """What Bob's press left: the reactions shown, the queue, and what went on to run."""

    shown: set[tuple[str, str, str]]
    queued: list[str]
    dispatched: list[str]
    #: Providers started: more than one once a reset brought up a successor.
    providers: int

    @property
    def kept(self) -> list[str]:
        """The entries not dropped: still queued, on the session or its successor, or run."""
        return sorted(self.queued + self.dispatched)


async def _spawned_work_done(orch: Any, mgr: SessionManager) -> None:
    """The reaction removals the stop spawned, and a hard stop's successor start."""
    while pending := [t for t in (*orch._handler_tasks, *mgr._background_tasks) if not t.done()]:
        await asyncio.gather(*pending)


def _press(
    surface: str,
    *,
    cancel: str = "acked",
    shared: bool = False,
    compacting: bool = False,
    presses: int = 1,
) -> _After:
    """Alice and Bob each queued one message behind the running turn; Bob presses *surface*."""
    dispatched: list[str] = []
    providers: list[Any] = []

    async def _dispatch(_orch: Any, _key: str, ts: str, *_a: Any, **_kw: Any) -> None:
        dispatched.append(ts)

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
        orch = _FakeOrch(_Slack())
        orch.sessions = mgr
        orch._session_tasks[_THREAD] = _RunningTurn()
        for user, ts in (_ALICE, _BOB):
            # The fields the Slack router queues a message with.
            tags = {"channel": "C1", "thread_ts": _THREAD, "sender_id": user}
            mgr.enqueue(_THREAD, ts, f"{user} asked", force=True, **tags, **_queue_tags(user, "C1"))
            await _mark_queued(orch, "C1", ts)
        assert orch.slack.shown == _BOTH_SHOWN
        if compacting:
            mgr._compacting.add(_THREAD)
        payload = {"message": {"thread_ts": _THREAD}, "response_url": ""}
        action = {"value": _THREAD}
        with (
            patch.object(interactions, "_orch", orch),
            patch.object(interactions, "is_allowed_user", return_value=True),
            patch.object(interactions, "is_owner", return_value=not shared),
            patch.object(interactions, "is_shared_listed", return_value=shared),
            patch.object(interactions, "sel", return_value=MagicMock()),
            patch.object(slack_events, "_dispatch_queued", new=_dispatch),
        ):
            for _ in range(presses):
                if surface == "confirm":
                    await interactions._handle_stop_confirm(payload, "C1", "m1", "U_BOB")
                elif surface == "inline":
                    await interactions._handle_inline_stop(payload, action, "C1", "m1", "U_BOB")
                else:
                    await interactions._handle_stop_kill_now(payload, action, "C1", "m1", "U_BOB")
                await finished(_spawned_work_done(orch, mgr), "the stop's spawned work")
        session = mgr._sessions.get(mgr._fold_key(_THREAD))
        queued = [entry[0] for entry in session.queue] if session else []
        return _After(set(orch.slack.shown), queued, dispatched, len(providers))

    return asyncio.run(scenario())


class TestAStopButtonTakesTheHourglassOffWhatItDrops:
    @pytest.mark.parametrize("surface", ["confirm", "inline"])
    @pytest.mark.parametrize("cancel", ["acked", "timeout"], ids=["soft", "escalated"])
    def test_a_stop_takes_off_only_the_pressers_hourglass(self, surface: str, cancel: str) -> None:
        after = _press(surface, cancel=cancel)

        # Escalated, the reset parked Alice's entry for the successor: still owed an answer.
        assert (after.providers > 1) == (cancel == "timeout"), "only the escalation resets"
        assert after.kept == [_ALICE[1]], "Alice's message is kept; Bob's was dropped"
        assert after.shown == _ALICE_SHOWN

    def test_kill_now_takes_off_every_hourglass_it_drops(self) -> None:
        after = _press("kill")

        assert after.kept == []
        assert after.shown == set()


class TestWhatAStopKeepsKeepsItsHourglass:
    def test_a_shared_users_kill_now_keeps_every_entry_and_its_hourglass(self) -> None:
        after = _press("kill", shared=True)

        assert after.kept == [_ALICE[1], _BOB[1]]
        assert after.shown == _BOTH_SHOWN

    @pytest.mark.parametrize("surface", ["confirm", "inline"])
    def test_a_stop_declined_on_a_compacting_session_keeps_every_hourglass(
        self, surface: str
    ) -> None:
        after = _press(surface, compacting=True)

        assert after.providers == 1, "declined: nothing was reset"
        assert after.kept == [_ALICE[1], _BOB[1]]
        assert after.shown == _BOTH_SHOWN

    @pytest.mark.parametrize("surface", ["confirm", "inline"])
    def test_the_forced_repeat_keeps_every_entry_for_the_successor_and_its_hourglass(
        self, surface: str
    ) -> None:
        # The second press while the session still compacts forces a reset that
        # carries the whole queue to the successor.
        after = _press(surface, compacting=True, presses=2)

        assert after.providers > 1, "the repeat forced a reset and a successor"
        assert after.kept == [_ALICE[1], _BOB[1]]
        assert after.shown == _BOTH_SHOWN
