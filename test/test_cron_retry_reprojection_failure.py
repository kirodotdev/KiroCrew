"""A re-projection that fails inside a held replay gap leaves the gap to its opener.

A cron run's ACP retry holds the key in a replay gap from before its release until
the re-run is done, so a sub-agent completion waiting on the key is injected into the
re-run's session (``test_cron_retry_waiting_completion``). The re-run's own KAS
re-projection runs inside that gap. When its reset or re-claim raises, it must not
close the gap it found open: the re-run's backoff would then leave the key with no
session and no hold, and the waiting completion would take it, find nothing to inject
into and leave its result to the bell. A channel replay holds its gap the same way.

The helper is driven on a real ``SessionManager``'s gap. The cron run is the real
callback on a real ``CronService`` and lease, with the waiting-completion harness.
Every hand-off is an event or an awaited task, bounded by wall clock.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from test_cron_agent_arm_parity import _lost_session, _transient
from test_cron_retry_waiting_completion import _KEY, _poll, _Run

from kiro_crew.agent_sdk import spec_hooks
from kiro_crew.config import KiroCrewConfig
from kiro_crew.session import SessionManager
from kiro_crew.testing.wait import finished


def _always_stale() -> Any:
    async def _stale(_provider: Any, _agent: str) -> bool:
        return True

    return _stale


async def _reproject(sessions: SessionManager, claim: Any) -> spec_hooks.UnattendedClaim:
    token = spec_hooks.make_claim_token(sessions, _KEY)
    return await spec_hooks.reproject_unattended_claim(
        sessions, _KEY, "agent", (object(), False, False), claim, token
    )


async def _bounded(test: Any) -> Any:
    """Run *test* under the lost-run bound. The re-projection is awaited inside it,
    on the same task as any gap the test opens first, as a cron retry's is."""
    return await finished(test, "the test")


def _sessions() -> SessionManager:
    return SessionManager(KiroCrewConfig())


async def _claim_fails() -> Any:
    raise RuntimeError("claim failed")


class TestTheHelpersErrorPath:
    def test_its_own_gap_closes_when_the_claim_raises(self, monkeypatch) -> None:
        monkeypatch.setattr(spec_hooks, "hook_projection_stale", _always_stale())
        sessions = _sessions()

        async def go() -> None:
            with pytest.raises(RuntimeError, match="claim failed"):
                await _reproject(sessions, _claim_fails)

        asyncio.run(_bounded(go()))
        assert not sessions.has_open_replay_gap(_KEY)

    def test_a_gap_this_task_already_held_stays_open(self, monkeypatch) -> None:
        monkeypatch.setattr(spec_hooks, "hook_projection_stale", _always_stale())
        sessions = _sessions()

        async def go() -> bool:
            sessions.open_replay_gap(_KEY)
            with pytest.raises(RuntimeError, match="claim failed"):
                await _reproject(sessions, _claim_fails)
            still_open = sessions.has_open_replay_gap(_KEY)
            # The opener still ends it.
            sessions.close_replay_gap(_KEY)
            return still_open

        assert asyncio.run(_bounded(go())) is True
        assert not sessions.has_open_replay_gap(_KEY)

    def test_a_gap_another_task_holds_stays_open(self, monkeypatch) -> None:
        monkeypatch.setattr(spec_hooks, "hook_projection_stale", _always_stale())
        sessions = _sessions()

        async def go() -> bool:
            opened = asyncio.Event()
            done = asyncio.Event()

            async def holder() -> None:
                sessions.open_replay_gap(_KEY)
                opened.set()
                await done.wait()
                sessions.close_replay_gap(_KEY)

            owner = asyncio.create_task(holder())
            await finished(opened.wait(), "the other task's gap")
            with pytest.raises(RuntimeError, match="claim failed"):
                await _reproject(sessions, _claim_fails)
            still_open = sessions.has_open_replay_gap(_KEY)
            done.set()
            await finished(owner, "the other task")
            return still_open

        assert asyncio.run(_bounded(go())) is True
        assert not sessions.has_open_replay_gap(_KEY)

    def test_a_held_gap_stays_open_when_the_re_projection_succeeds(self, monkeypatch) -> None:
        fresh = object()

        async def _stale(provider: Any, _agent: str) -> bool:
            return provider is not fresh

        monkeypatch.setattr(spec_hooks, "hook_projection_stale", _stale)
        sessions = _sessions()

        async def _claim() -> Any:
            return (fresh, True, False), None

        async def go() -> tuple[spec_hooks.UnattendedClaim, bool]:
            sessions.open_replay_gap(_KEY)
            got = await _reproject(sessions, _claim)
            still_open = sessions.has_open_replay_gap(_KEY)
            sessions.close_replay_gap(_KEY)
            return got, still_open

        got, still_open = asyncio.run(_bounded(go()))
        assert got.claimed == (fresh, True, False) and got.reprojected
        assert still_open


class _ReprojectingRetry(_Run):
    """A fire whose ACP retry claims a stale batch and re-projects it.

    The retry's first claim reads stale, so its re-projection resets it and claims
    again. With *reclaim_error*, that re-claim raises.
    """

    def __init__(self, tmp_path: Path, *, reclaim_error: BaseException | None) -> None:
        super().__init__(tmp_path, _lost_session())
        self.reclaim_error = reclaim_error
        self.acquires = 0
        gw = self.arm.gw
        acquire = gw._acquire_with_model_fallback

        async def _acquire(*args: Any, **kwargs: Any) -> Any:
            self.acquires += 1
            if self.acquires == 3 and self.reclaim_error is not None:
                raise self.reclaim_error
            if self.acquires == 4:
                # The backoff's re-run. Claimed once the waiting completion has
                # either run its course or is held at the gap, never racing it.
                completion = self.completions[0]
                await finished(
                    _poll(lambda: completion.done() or self.sessions.has_open_replay_gap(_KEY)),
                    "the completion settling or waiting at the gap",
                )
            return await acquire(*args, **kwargs)

        gw._acquire_with_model_fallback = _acquire

    async def _stale(self, provider: Any, _agent: str) -> bool:
        # The retry's first claim only: the run's first runtime, then the retry's.
        return len(self.started) >= 2 and provider is self.started[1]

    def fire(self) -> None:
        with patch(
            "kiro_crew.agent_sdk.spec_hooks.hook_projection_stale",
            AsyncMock(side_effect=self._stale),
        ):
            super().fire()


def test_a_failed_re_claim_keeps_the_retrys_hold_for_its_backoff_re_run(tmp_path: Path) -> None:
    run = _ReprojectingRetry(tmp_path, reclaim_error=_transient())
    run.fire()
    assert run.status == "ok"
    assert run.acquires == 4
    first, rerun = run.turns
    assert rerun is not first
    # Injected into the runtime the backoff re-ran on, not left to the bell.
    assert run.injected == {"child-1": rerun}
    # The run's runtime, the retry's stale one, the re-run's: none for the completion.
    assert run.started == [first, run.started[1], rerun]
    assert not run.sessions.has_open_replay_gap(_KEY)


def test_a_re_projection_that_succeeds_inside_the_retry_delivers_into_it(tmp_path: Path) -> None:
    run = _ReprojectingRetry(tmp_path, reclaim_error=None)
    run.fire()
    assert run.status == "ok"
    assert run.acquires == 3
    first, reprojected = run.turns
    assert run.injected == {"child-1": reprojected}
    assert run.started == [first, run.started[1], reprojected]
    assert not run.sessions.has_open_replay_gap(_KEY)


def test_a_re_claim_that_ends_the_retry_still_closes_the_gap(tmp_path: Path) -> None:
    run = _ReprojectingRetry(tmp_path, reclaim_error=RuntimeError("claim failed"))
    run.fire()
    assert run.status == "error"
    assert run.acquires == 3
    # Nothing ran after the failed re-claim, so no run is left to inject into: the
    # completion goes to the bell once the retry's gap closes, instead of waiting.
    assert run.turns[1:] == []
    assert run.injected == {}
    assert all(task.done() for task in run.completions)
    assert not run.sessions.has_open_replay_gap(_KEY)
