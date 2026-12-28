"""A reaped subagent is reported exactly once and frees exactly one slot.

Two paths finish a subagent, ``_force_reap`` and ``_run``'s ``finally``, and they share four
separate one-time concerns, each with its own guard:

* ``info.reaped``: classification (a deliberate reap). It must precede the intentional
  cancel or an unexpected-cancel respawn fires.
* ``if not info.done``: the terminal record (error/stat/tombstone/cost), first arrival wins.
* ``_release_slot``: slot accounting, a one-shot token so ``_running_count`` drops once.
* ``_claim_finalize``: report ownership (``subagent_done`` + ``_on_done``), independent of
  ``done`` and run under ``asyncio.shield`` so an interrupted claimer cannot strand it.
"""

from __future__ import annotations

import asyncio
import time
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.subagent import (
    SubagentInfo,
    SubagentManager,
)
from kiro_crew.testing.wait import await_until


def _make_manager(max_concurrent: int = 4) -> SubagentManager:
    mgr = SubagentManager(
        sessions=MagicMock(), ctx_builder=MagicMock(), max_concurrent=max_concurrent
    )
    mgr._fire_event = AsyncMock()
    mgr._write_tombstone = MagicMock()
    mgr._record_cost = MagicMock()
    mgr._on_done = AsyncMock()
    return mgr


def _info(**overrides) -> SubagentInfo:
    info = SubagentInfo(id="a1b2c3d4", task="t", agent="")
    for k, v in overrides.items():
        setattr(info, k, v)
    return info


def _done_events(mgr: SubagentManager) -> list:
    """The `subagent_done` fire_event calls only — `_fire_event` carries others."""
    return [c for c in mgr._fire_event.call_args_list if c.args and c.args[0] == "subagent_done"]


async def _noop_reset(session_key, **_):
    await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_reap_settles_credits_before_a_cancelled_state_writer_drains(monkeypatch):
    from kiro_crew.acp.types import AcpPromptStats

    mgr = _make_manager()
    mgr._sessions.reset = AsyncMock()
    mgr._running_count = 1
    info = _info(credits=1.25)
    mgr._agents[info.id] = info
    provider = MagicMock()
    provider.last_prompt_stats = AcpPromptStats(credits=9.0)
    entered = asyncio.Event()
    draining = asyncio.Event()
    released = asyncio.Event()
    workers = []
    persisted = []
    tombstoned = []
    delivered = []
    original_wait = asyncio.wait
    original_to_thread = asyncio.to_thread

    async def blocked_write(func, *args, **fields):
        # Only the manager's off-loop state writes carry keyword ``fields``
        # (``turns=`` for the diagnostics write, other keys for plain
        # persistence). ``asyncio.to_thread`` is patched on the module object,
        # so it is process-wide for the test's lifetime: any OTHER coroutine
        # that reaches ``asyncio.to_thread`` (with a bare callable and no state
        # fields) must run for real rather than be swallowed here — delegating
        # keeps the patch scoped to the state-writer seam this test drives.
        if not fields:
            return await original_to_thread(func, *args)
        if "turns" in fields:
            workers.append(asyncio.current_task())
            entered.set()
            await released.wait()
        else:
            persisted.append(fields)
        return True

    async def observe_drain(futures, **kwargs):
        if info._state_drain_active:
            draining.set()
        return await original_wait(futures, **kwargs)

    async def billed_consumer(self, run, session_key, usage):
        usage.begin(provider)
        provider.last_prompt_stats = AcpPromptStats(credits=0.75)
        await mgr._write_state_off_loop(run, "diagnostics", turns=1)

    async def on_done(run):
        delivered.append(run.credits)

    mgr._on_done = on_done
    mgr._write_tombstone = MagicMock(side_effect=lambda run, cause: tombstoned.append(run.credits))
    monkeypatch.setattr(type(mgr._run_events), "_run_inner_impl", billed_consumer)
    monkeypatch.setattr("kiro_crew.subagent.asyncio.to_thread", blocked_write)
    monkeypatch.setattr("kiro_crew.subagent.asyncio.wait", observe_drain)
    task = asyncio.create_task(mgr._run_inner(info, f"subagent:{info.id}"))
    mgr._tasks[info.id] = task
    try:
        await await_until(entered)
        task.cancel()
        await await_until(draining)
        await await_until(
            asyncio.ensure_future(mgr._force_reap(info.id, info, 12.5, reason="deadline"))
        )
        assert info._state_drain_active, "test must report before the worker drains"
        assert not task.done()
        assert _done_events(mgr)[0].args[2]["credits"] == 2.0
        assert persisted == []
        assert tombstoned == [2.0]
        assert delivered == [2.0]
    finally:
        released.set()
        task.cancel()
        await await_until(
            asyncio.ensure_future(
                asyncio.gather(task, *workers, *mgr._report_tasks, return_exceptions=True)
            )
        )
    assert info.credits == 2.0, "the outer finally must not count the attempt twice"
    assert info._credit_accounting is None


async def _schedule_recovery(mgr: SubagentManager, info: SubagentInfo) -> None:
    """Arm cancel-recovery and let it run to completion.

    `_schedule_cancel_recovery` captures ``asyncio.current_task()`` and its
    respawn waits for that task's teardown to finish, so it must be armed from a
    task that then EXITS — arming it from the test body would sit through the
    real ``_RESET_TIMEOUT + 60`` handshake.
    """

    async def _arm() -> None:
        mgr._schedule_cancel_recovery(info)

    await asyncio.create_task(_arm())
    for _ in range(4):
        await asyncio.gather(*list(mgr._tasks.values()), return_exceptions=True)
        await asyncio.sleep(0)


# ── the claim and the slot token in isolation ────────────────────────


def test_report_claim_granted_exactly_once():
    mgr = _make_manager()
    info = _info()
    assert mgr._claim_finalize(info) is True
    assert mgr._claim_finalize(info) is False


def test_report_claim_ignores_done():
    """The round-5 defect: gating the claim on `done` let both paths decline."""
    mgr = _make_manager()
    assert mgr._claim_finalize(_info(done=True)) is True


def test_report_claim_withheld_but_open_while_recovering():
    mgr = _make_manager()
    info = _info(_recovering=True)
    assert mgr._claim_finalize(info) is False
    assert info._finalized is False, "claim must stay OPEN for the respawn"
    info._recovering = False
    assert mgr._claim_finalize(info) is True


def test_slot_token_granted_exactly_once():
    mgr = _make_manager()
    info = _info()
    assert mgr._release_slot(info) is True
    assert mgr._release_slot(info) is False


def test_slot_token_independent_of_reaped_and_done():
    mgr = _make_manager()
    assert mgr._release_slot(_info(reaped=True, done=True)) is True


# ── done set mid-teardown ────────────────────────────────────────────


@pytest.mark.asyncio
async def test_done_set_during_reap_teardown_still_reports_and_frees_one_slot():
    """``done`` set during the reap teardown still reports once and frees one slot.

    A reaper gated on ``not info.done`` would decline the claim, set ``reaped``, and let
    ``_run``'s finally skip both its claim and its slot decrement.
    """
    mgr = _make_manager()
    info = _info(_session_sharing=False)
    mgr._running_count = 1

    async def _reset_then_finish(session_key, **_):
        # A concurrently-finishing _run_inner marking the record terminal.
        info.done = True
        await asyncio.sleep(0)

    mgr._sessions.reset = _reset_then_finish

    await mgr._force_reap("a1b2c3d4", info, elapsed=1.0, reason="reaped")

    assert len(_done_events(mgr)) == 1, "outcome was not reported exactly once"
    assert mgr._on_done.await_count == 1, "completion never reached the parent"
    assert (
        mgr._running_count == 0
    ), f"slot not freed exactly once (_running_count={mgr._running_count})"


@pytest.mark.asyncio
async def test_reap_after_run_released_slot_does_not_double_decrement():
    """Reverse order: `_run` already freed the slot; the reap must not re-free."""
    mgr = _make_manager()
    info = _info(_session_sharing=False)
    mgr._running_count = 2
    # Stand in for _run's finally having already released.
    assert mgr._release_slot(info) is True
    mgr._running_count -= 1

    mgr._sessions.reset = _noop_reset
    await mgr._force_reap("a1b2c3d4", info, elapsed=1.0, reason="reaped")

    assert mgr._running_count == 1, "slot double-decremented"


# ── exactly-once reporting across the racing paths ───────────────────


@pytest.mark.asyncio
async def test_run_claiming_during_reap_teardown_yields_one_report():
    """A `_run` finishing inside the reap's teardown window claims first."""
    mgr = _make_manager()
    info = _info(_session_sharing=False)
    mgr._running_count = 1
    reports: list[str] = []

    async def _reset_with_race(session_key, **_):
        if mgr._claim_finalize(info):
            reports.append("run")
        await asyncio.sleep(0)

    mgr._sessions.reset = _reset_with_race

    await mgr._force_reap("a1b2c3d4", info, elapsed=1.0, reason="reaped")

    assert reports == ["run"]
    # The reap lost the claim, so it must not have reported.
    assert len(_done_events(mgr)) == 0
    assert mgr._on_done.await_count == 0


@pytest.mark.asyncio
async def test_uncontested_reap_reports_once():
    mgr = _make_manager()
    info = _info(_session_sharing=False)
    mgr._running_count = 1
    mgr._sessions.reset = _noop_reset

    await mgr._force_reap("a1b2c3d4", info, elapsed=1.0, reason="reaped")

    assert len(_done_events(mgr)) == 1
    assert mgr._on_done.await_count == 1
    assert info.done is True and info.reaped is True
    mgr._write_tombstone.assert_called_once()


# ── the shield: an interrupted claimer still delivers ────────────────


@pytest.mark.asyncio
async def test_cancel_during_subagent_done_still_delivers_once():
    """Cancelling the claimer while it fires `subagent_done` still delivers once.

    The report runs on a shielded task, so the test asserts it completes: a cancelled
    injection is invoked but never completes, so checking invocation alone pins nothing.
    """
    mgr = _make_manager()
    info = _info(_session_sharing=False)
    mgr._running_count = 1
    mgr._sessions.reset = _noop_reset
    delivered: list[str] = []

    # Deterministic rendezvous instead of a wall-clock bet: `entered` tells the
    # test exactly when the shielded report is in flight (so cancelling before
    # that would race a step that hasn't started, and cancelling after it
    # completes wouldn't be a cancel-mid-flight at all), and `release` lets the
    # test decide exactly when the shielded report is allowed to finish, so its
    # completion can be asserted separately from the awaiter's cancellation.
    entered = asyncio.Event()
    release = asyncio.Event()

    async def _slow_event(name, _info, _payload=None):
        if name == "subagent_done":
            entered.set()
            await release.wait()

    async def _record_delivery(_info):
        delivered.append("done")

    mgr._fire_event = AsyncMock(side_effect=_slow_event)
    mgr._on_done = AsyncMock(side_effect=_record_delivery)

    task = asyncio.ensure_future(mgr._force_reap("a1b2c3d4", info, elapsed=1.0, reason="reaped"))
    await await_until(entered)  # now inside the shielded report
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    # The shielded report survives its awaiter's cancellation -- release it
    # and confirm it still completes delivery.
    release.set()
    await await_until(
        asyncio.ensure_future(asyncio.gather(*[t for t in mgr._report_tasks if not t.done()]))
    )
    assert delivered == ["done"], "shielded report did not complete delivery"


@pytest.mark.asyncio
async def test_cancel_during_on_done_produces_no_second_delivery():
    mgr = _make_manager()
    info = _info(_session_sharing=False)
    mgr._running_count = 1
    mgr._sessions.reset = _noop_reset
    calls: list[str] = []
    entered = asyncio.Event()

    async def _slow_on_done(_info):
        calls.append("start")
        entered.set()
        await asyncio.sleep(0.05)
        calls.append("end")

    mgr._on_done = AsyncMock(side_effect=_slow_on_done)

    task = asyncio.ensure_future(mgr._force_reap("a1b2c3d4", info, elapsed=1.0, reason="reaped"))
    # Wait until _on_done is actually executing before cancelling — avoids a
    # race under heavy xdist load where asyncio.sleep(0.01) could expire after
    # _force_reap already completed, so the cancel would be a no-op.
    await await_until(entered)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await await_until(
        asyncio.ensure_future(asyncio.gather(*[t for t in mgr._report_tasks if not t.done()]))
    )

    # Exactly one injection, and the claim is consumed so no other path retries.
    assert calls == ["start", "end"]
    assert info._finalized is True


# ── the classification contract is untouched ─────────────────────────


@pytest.mark.asyncio
async def test_reaped_precedes_intentional_cancel():
    """A cancel seen with `reaped is False` is read as an UNEXPECTED external
    cancel and the run is respawned — so the marker must still be set first."""
    mgr = _make_manager()
    info = _info(_session_sharing=False)
    mgr._running_count = 1
    mgr._sessions.reset = _noop_reset
    seen: dict[str, bool] = {}

    async def _never():
        await asyncio.sleep(3600)

    task = asyncio.ensure_future(_never())
    mgr._tasks["a1b2c3d4"] = task
    real_cancel = mgr._cancel_task_intentionally

    def _spy(t, i, *, reason=""):
        seen["reaped_at_cancel"] = i.reaped
        return real_cancel(t, i, reason=reason)

    mgr._cancel_task_intentionally = _spy

    await mgr._force_reap("a1b2c3d4", info, elapsed=1.0, reason="reaped")

    assert seen["reaped_at_cancel"] is True
    task.cancel()


# ── reap during _recovering must not strand the outcome ──────────────


@pytest.mark.asyncio
async def test_reap_during_recovering_still_reports_and_supersedes_respawn():
    """A reap inside the cancel-recovery window still reports.

    `_claim_finalize` withholds the claim while `_recovering`, but a reap is terminal and
    `_resume`'s `reaped` abort path bare-returns, so the reap itself must report.
    """
    mgr = _make_manager()
    info = _info(_session_sharing=False, _recovering=True)
    mgr._running_count = 1
    mgr._sessions.reset = _noop_reset

    await mgr._force_reap("a1b2c3d4", info, elapsed=1.0, reason="reaped")

    assert len(_done_events(mgr)) == 1, "reap during recovery reported nothing"
    assert mgr._on_done.await_count == 1, "completion never reached the parent"
    assert info._recovering is False, "a killed agent must not stay pending a respawn"
    assert info.done is True
    assert mgr._running_count == 0


@pytest.mark.asyncio
async def test_reap_cancels_pending_recovery_task():
    """The superseded respawn task is cancelled, not left in its ~90s wait."""
    mgr = _make_manager()
    info = _info(_session_sharing=False, _recovering=True)
    mgr._running_count = 1
    mgr._sessions.reset = _noop_reset

    async def _long_wait():
        await asyncio.sleep(3600)

    recovery = asyncio.ensure_future(_long_wait())
    mgr._tasks["a1b2c3d4:recovery"] = recovery

    await mgr._force_reap("a1b2c3d4", info, elapsed=1.0, reason="reaped")

    assert recovery.cancelled() or recovery.done(), "recovery task left running"
    assert "a1b2c3d4:recovery" not in mgr._tasks


@pytest.mark.asyncio
async def test_run_path_claim_still_withheld_during_recovering():
    """The override is scoped to terminal callers only — `_run`'s finally must
    still leave the claim OPEN for the respawned run."""
    mgr = _make_manager()
    info = _info(_recovering=True)
    assert mgr._claim_finalize(info) is False
    assert info._finalized is False
    assert info._recovering is True, "the non-terminal path must not clear it"


# ── terminal report outcomes must reach parent settlement ────────────


@pytest.mark.asyncio
async def test_parent_pending_work_includes_live_followup_watcher():
    """A parent-owned follow-up watcher holds stage settlement open."""
    manager = _make_manager()
    parent = "dashboard:parent"
    info = _info(id="followup", done=True, parent_session_key=parent)
    release = asyncio.Event()
    watcher = asyncio.create_task(release.wait())
    manager._agents = {info.id: info}
    manager._followup_watchers = {info.id: watcher}
    manager._followup_watcher_parents = {info.id: parent}
    manager._queued_depth = MagicMock(return_value=0)
    manager._queued_depth_async = AsyncMock(return_value=0)

    try:
        assert manager.has_pending_work_for(parent) is True
        assert await manager.has_pending_work_for_async(parent) is True
        assert manager.has_pending_work_for("dashboard:other") is False
    finally:
        release.set()
        await watcher


@pytest.mark.asyncio
async def test_settle_before_delete_waits_for_inflight_terminal_report():
    """Deletion cannot remove a run while its claimed report is still active."""
    manager = _make_manager()
    info = _info(
        id="delete-reporting",
        done=True,
        parent_session_key="dashboard:delete-reporting",
    )
    manager._agents[info.id] = info
    manager._tasks[info.id] = MagicMock()
    started = asyncio.Event()
    release = asyncio.Event()

    async def _report(*_args, **_kwargs) -> bool:
        started.set()
        await release.wait()
        return True

    manager._report_terminal = AsyncMock(side_effect=_report)
    report = manager._spawn_terminal_report(
        info,
        source="test",
        injection_timeout_reason="test",
        mark_delivered_on_success=False,
    )
    await started.wait()
    deletion = asyncio.create_task(manager.settle_before_delete(info.id))
    await asyncio.sleep(0)
    waited = not deletion.done()
    stayed_registered = manager._agents.get(info.id) is info

    release.set()
    assert await report is True
    assert await deletion == "delivered"
    assert waited is True
    assert stayed_registered is True
    assert info.id not in manager._agents
    assert info.id not in manager._tasks


# ── the shutdown drain must not abandon stragglers ───────────────────


@pytest.mark.asyncio
async def test_cancel_all_cancels_reports_that_exceed_the_drain_timeout(monkeypatch):
    """`asyncio.wait` returns on timeout WITHOUT touching pending tasks.

    Leaving them pending is worse than not shielding: shutdown proceeds while
    they keep invoking `_on_done` against tearing-down state, then they die when
    the loop closes. They must be cancelled and gathered.
    """
    import kiro_crew.subagent as mod

    monkeypatch.setattr(mod, "_REPORT_DRAIN_TIMEOUT", 0.05)
    mgr = _make_manager()

    started = asyncio.Event()

    async def _hangs_forever():
        started.set()
        await asyncio.sleep(3600)

    task = asyncio.ensure_future(_hangs_forever())
    mgr._report_tasks.add(task)
    await started.wait()

    await mgr.cancel_all()

    assert task.done(), "straggler report was abandoned, not cancelled"
    assert task.cancelled(), "straggler should have been cancelled"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("owner_queued", "off_loop_cause", "should_clear"),
    [
        (False, "completed", True),
        (False, None, True),
        (False, "queued_stop", False),
        (True, None, False),
    ],
)
async def test_cancel_all_checks_tombstone_off_loop_before_readmission(
    monkeypatch, owner_queued, off_loop_cause, should_clear
):
    """Queued owners and readable queued-stop causes preserve the marker off-loop."""
    import kiro_crew.subagent as mod
    from kiro_crew.subagent_manager.admission.types import (
        QUEUED_STOP_TOMBSTONE_CAUSE,
    )

    monkeypatch.setattr(mod, "_REPORT_DRAIN_TIMEOUT", 0.05)
    mgr = _make_manager()
    info = _info(queued=owner_queued)
    reads: list[tuple[str, bool]] = []
    cleared: list[tuple[str, bool]] = []

    def _read(agent_id: str):
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            off_loop = True
        else:
            off_loop = False
        reads.append((agent_id, off_loop))
        if not off_loop or off_loop_cause is None:
            return None
        cause = QUEUED_STOP_TOMBSTONE_CAUSE if off_loop_cause == "queued_stop" else off_loop_cause
        return {"cause": cause}

    def _clear(agent_id: str) -> bool:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            off_loop = True
        else:
            off_loop = False
        cleared.append((agent_id, off_loop))
        return True

    monkeypatch.setattr(mod, "read_tombstone", _read)
    monkeypatch.setattr(mod, "clear_tombstone", _clear)
    started = asyncio.Event()

    async def _wedged_delivery(_info):
        started.set()
        await asyncio.sleep(3600)

    mgr._on_done = AsyncMock(side_effect=_wedged_delivery)
    assert mgr._claim_finalize(info) is True
    task = mgr._spawn_terminal_report(
        info,
        source="test",
        injection_timeout_reason="r",
        mark_delivered_on_success=True,
    )
    await started.wait()

    await mgr.cancel_all()

    assert task.cancelled(), "straggler should have been cancelled"
    assert reads == [(info.id, True)], "cause was not read once on the worker"
    assert cleared == ([(info.id, True)] if should_clear else [])


@pytest.mark.asyncio
async def test_cancel_all_keeps_the_tombstone_when_delivery_already_happened(monkeypatch):
    """A report whose `_on_done` has returned is never re-admitted.

    Only `_reported_to_parent == False` may be re-admitted; else the next start injects
    the completion twice.

    The teardown gate never opens, so the report waits `_RESET_TIMEOUT +
    _TEARDOWN_REPORT_GRACE` before it publishes. Both are pinned small: at shipped values
    (30 s + 30 s) the test would spend 60 s in that wait.
    """
    import kiro_crew.subagent as mod

    monkeypatch.setattr(mod, "_REPORT_DRAIN_TIMEOUT", 0.05)
    monkeypatch.setattr(mod, "_RESET_TIMEOUT", 0.05)
    monkeypatch.setattr(mod, "_TEARDOWN_REPORT_GRACE", 0.05)
    mgr = _make_manager()
    info = _info()
    cleared: list[str] = []
    monkeypatch.setattr(mod, "clear_tombstone", lambda aid: (cleared.append(aid), True)[1])

    delivered = asyncio.Event()

    async def _on_done(_info):
        delivered.set()

    mgr._on_done = AsyncMock(side_effect=_on_done)
    # A teardown gate that never opens: the report's pre-publish wait for it runs
    # out (see the docstring) and the delivery goes ahead with the kill named
    # undecided. `cancel_all` then meets a report whose delivery already happened.
    never = asyncio.Event()
    assert mgr._claim_finalize(info) is True
    mgr._spawn_terminal_report(
        info,
        source="test",
        injection_timeout_reason="r",
        mark_delivered_on_success=True,
        teardown_done=never,
    )
    await delivered.wait()
    await asyncio.sleep(0)

    await mgr.cancel_all()

    assert info._reported_to_parent is True, "delivery marker not set after _on_done"
    assert cleared == [], "a delivered completion was re-admitted — restart will duplicate it"


# ── every reporter goes through the claim, including recovery failure ─


@pytest.mark.asyncio
async def test_recovery_failure_reports_through_the_claim():
    """A failed cancel-recovery respawn reports only via `_claim_finalize`.

    The claim is already spent here (as a reaper leaves it), so a compliant site stays
    silent instead of firing `subagent_done` and `_on_done` directly.
    """
    mgr = _make_manager()
    info = _info(_session_sharing=False)
    # Someone (the reaper) already owns and completed the report.
    assert mgr._claim_finalize(info) is True

    def _boom(_info):
        raise RuntimeError("respawn failed")

    mgr._run = _boom  # type: ignore[assignment]
    await _schedule_recovery(mgr, info)

    assert _done_events(mgr) == [], "recovery failure reported over a spent claim"
    assert mgr._on_done.await_count == 0, "duplicate delivery reached the parent"


@pytest.mark.asyncio
async def test_recovery_failure_still_reports_when_it_owns_the_claim():
    """The converse: with the claim OPEN the failure must still be delivered.

    Guards against 'fixing' the duplicate above by making this path silent —
    the UI must never be left on a running card.
    """
    mgr = _make_manager()
    # Pin `started` into the past: on Windows `time.time()` has ~16ms
    # granularity, so a same-tick elapsed computes to exactly 0.0 and a bare
    # `> 0` assertion is a false failure rather than a real signal.
    info = _info(_session_sharing=False, started=time.time() - 5.0)

    def _boom(_info):
        raise RuntimeError("respawn failed")

    mgr._run = _boom  # type: ignore[assignment]
    await _schedule_recovery(mgr, info)

    assert len(_done_events(mgr)) == 1, "recovery failure never reported"
    assert mgr._on_done.await_count == 1, "parent never heard about the failure"
    assert info.done is True
    assert info.elapsed >= 5.0, "report carried no elapsed"
    assert info._recovering is False


@pytest.mark.asyncio
async def test_reap_suppression_marker_is_set_before_the_teardown_await():
    """The respawn-suppression marker is visible during the teardown await.

    Set after the session reset, a recovery task whose handshake expired in that window
    respawns the run being killed. The marker is `_reap_started`, not `reaped`; see
    `test_run_woken_by_reaper_reset_still_synthesizes_its_error`.
    """
    mgr = _make_manager()
    info = _info(_session_sharing=False)
    mgr._running_count = 1
    seen: dict[str, bool] = {}

    async def _observing_reset(session_key, **_):
        seen["suppression_during_teardown"] = info._reap_started
        # `.cancelled()` only flips once the task runs, so assert the
        # observable that ordering guarantees: it is already de-registered
        # (popped + cancel requested) before teardown suspends.
        seen["recovery_deregistered"] = "a1b2c3d4:recovery" not in mgr._tasks
        await asyncio.sleep(0)

    async def _long_wait():
        await asyncio.sleep(3600)

    recovery = asyncio.ensure_future(_long_wait())
    mgr._tasks["a1b2c3d4:recovery"] = recovery
    mgr._sessions.reset = _observing_reset

    await mgr._force_reap("a1b2c3d4", info, elapsed=1.0, reason="reaped")

    assert seen["suppression_during_teardown"] is True, (
        "respawn suppression was not set while teardown was suspended — a "
        "recovery handshake expiring here would respawn the run being killed"
    )
    assert (
        seen["recovery_deregistered"] is True
    ), "recovery task was still registered while teardown was suspended"
    await asyncio.sleep(0)
    assert recovery.cancelled(), "recovery task was never actually cancelled"


@pytest.mark.asyncio
async def test_recovery_respawn_releases_its_fresh_slot():
    """The respawn's slot token is re-armed, and then actually spent.

    The interrupted run's `finally` used the one-shot token, so without
    `info._slot_released = False` the respawn's release no-ops and `_running_count`
    stays inflated.
    """
    mgr = _make_manager()
    info = _info(_session_sharing=False)
    # State the interrupted run leaves behind: its finally already released.
    assert mgr._release_slot(info) is True
    mgr._running_count = 0

    ran = asyncio.Event()

    async def _fake_run(_info):
        ran.set()
        # Whatever the respawned run does, its finally releases the slot.
        if mgr._release_slot(_info):
            mgr._running_count = max(0, mgr._running_count - 1)

    mgr._run = _fake_run  # type: ignore[assignment]
    await _schedule_recovery(mgr, info)

    assert ran.is_set(), "respawn never ran"
    assert mgr._running_count == 0, (
        "slot token was not re-armed for the respawn — `_running_count` "
        f"permanently inflated at {mgr._running_count}"
    )


@pytest.mark.asyncio
async def test_recovery_respawn_is_priced_as_a_fresh_process():
    """A respawn is a new process; the dead one's RSS readings must not settle it.

    The respawn reuses the record, so without a reset the spawn guard would price the
    fresh process at ~zero for its first unmeasured sweep. The peak stays (a high-water
    mark); the sample count and last reading start over.
    """
    from kiro_crew.subagent import _startup_memory_reserve_gb

    mgr = _make_manager()
    info = _info(_session_sharing=False)
    info._rss_samples = 2
    info.last_rss_gb = 5.8
    info.peak_rss_gb = 6.0
    assert mgr._release_slot(info) is True
    mgr._running_count = 0
    seen: dict[str, object] = {}

    async def _fake_run(_info):
        seen["samples"] = _info._rss_samples
        seen["last"] = _info.last_rss_gb
        seen["peak"] = _info.peak_rss_gb
        # The guard's view at the moment the fresh process is launched: the
        # next start (6) plus this warming worker holding nothing yet (6).
        seen["reserve"] = _startup_memory_reserve_gb(
            [_info], running_count=mgr._running_count, cost_gb=6.0
        )
        if mgr._release_slot(_info):
            mgr._running_count = max(0, mgr._running_count - 1)

    mgr._run = _fake_run  # type: ignore[assignment]
    await _schedule_recovery(mgr, info)

    assert seen == {"samples": 0, "last": 0.0, "peak": 6.0, "reserve": pytest.approx(12.0)}


# ── the reap marker is split: early for respawn, late for records ────


@pytest.mark.asyncio
async def test_run_woken_by_reaper_reset_still_synthesizes_its_error():
    """A run woken by the reaper's own session reset must not report success.

    `reaped` cannot serve both needs: recovery needs a marker before the teardown awaits,
    but `_run` skips its error synthesis when `reaped` is set. So `_reap_started` is set
    early (respawn suppression) and `reaped` late (record/teardown ownership).
    """
    mgr = _make_manager()
    info = _info(_session_sharing=False, started=time.time() - 5.0)
    mgr._running_count = 1
    observed: dict[str, bool] = {}

    async def _reset_wakes_the_run(session_key, **_):
        # Exactly the window under test: the reap is in flight and suspended in
        # teardown. A run waking here must still see `reaped == False`.
        observed["reaped"] = info.reaped
        observed["reap_started"] = info._reap_started
        await asyncio.sleep(0)

    mgr._sessions.reset = _reset_wakes_the_run

    await mgr._force_reap("a1b2c3d4", info, elapsed=1.0, reason="timeout")

    assert observed["reap_started"] is True, (
        "recovery suppression marker not set before teardown — a pending "
        "respawn would relaunch the run being killed"
    )
    assert observed["reaped"] is False, (
        "`reaped` was already set while the reaper was still tearing down: a run "
        "woken by this very reset would skip error synthesis and report success"
    )
    # And the reap still owns the record by the time it writes one.
    assert info.reaped is True
    assert info.error, "reaped agent recorded no error"


@pytest.mark.asyncio
async def test_cancelled_teardown_still_releases_slot_and_gate():
    """A cancellation at a teardown await must not skip the bookkeeping.

    `CancelledError` escapes the `except Exception` arms, so it would skip the slot
    release, the task pop and the teardown gate: a leaked slot and an injected result
    left unmarked for restart reconciliation to re-inject.
    """
    mgr = _make_manager()
    info = _info(_session_sharing=False)
    mgr._running_count = 1
    info._slot_released = False  # the run owns an unspent slot token

    async def _cancelled_teardown(_info, _key):
        raise asyncio.CancelledError()

    mgr._teardown_run_session = _cancelled_teardown  # type: ignore[assignment]

    async def _run_inner_ok(_info, _key):
        _info.result = "done"

    mgr._run_inner = _run_inner_ok  # type: ignore[assignment]

    task = asyncio.ensure_future(mgr._run(info))
    with pytest.raises(asyncio.CancelledError):
        await task

    assert (
        mgr._running_count == 0
    ), f"cancelled teardown leaked the slot (_running_count={mgr._running_count})"
    assert "a1b2c3d4" not in mgr._tasks, "cancelled teardown left the task registered"


@pytest.mark.asyncio
async def test_run_does_not_block_on_its_report_during_shutdown():
    """`_run` hands its report to the bounded drain once shutting down.

    `_run`'s `CancelledError` arm does not re-raise, so the cancellation is consumed by
    `_await_report`; `shield` would wait out `_ON_DONE_TIMEOUT` and hold `cancel_all()`.
    """
    mgr = _make_manager()
    info = _info(_session_sharing=False)
    mgr._running_count = 1
    mgr._shutting_down = True

    async def _run_inner_ok(_info, _key):
        _info.result = "done"

    async def _noop_teardown(_info, _key):
        await asyncio.sleep(0)

    mgr._run_inner = _run_inner_ok  # type: ignore[assignment]
    mgr._teardown_run_session = _noop_teardown  # type: ignore[assignment]

    wedged = asyncio.Event()

    async def _wedged_on_done(_info):
        wedged.set()
        await asyncio.sleep(3600)

    mgr._on_done = _wedged_on_done

    try:
        # Must return promptly even though the injection is wedged.
        await await_until(asyncio.ensure_future(mgr._run(info)))
        # The independent report may still be persisting terminal usage when
        # the run returns; synchronize with its callback rather than scheduling.
        await await_until(wedged)
        assert wedged.is_set(), "report never started"
        pending = [t for t in mgr._report_tasks if not t.done()]
        assert pending, "report should still be pending, owned by cancel_all's drain"
    finally:
        pending = list(mgr._report_tasks)
        for t in pending:
            t.cancel()
        await asyncio.gather(*pending, return_exceptions=True)


@pytest.mark.asyncio
async def test_user_stop_during_pending_recovery_is_not_recorded_as_failure():
    """A neutral user Stop is not persisted as a failure by the recovery arm.

    `_force_reap` cancels recovery before setting `reaped`, so `_resume_guarded`'s
    CancelledError arm must consult `_reap_started` or it writes `error="cancelled"`.
    """
    mgr = _make_manager()
    info = _info(_session_sharing=False, user_stopped=True, started=time.time() - 5.0)
    mgr._running_count = 1
    mgr._sessions.reset = _noop_reset

    failures: list[int] = []

    async def _arm() -> None:
        mgr._schedule_cancel_recovery(info)

    await asyncio.create_task(_arm())
    recovery = mgr._tasks.get("a1b2c3d4:recovery")
    assert recovery is not None, "recovery task was not registered"

    import kiro_crew.subagent as mod

    class _Stats:
        def inc_subagent_failed(self):
            failures.append(1)

    orig = mod.Stats
    mod.Stats = lambda: _Stats()  # type: ignore[assignment]
    try:
        await mgr._force_reap("a1b2c3d4", info, elapsed=1.0, reason="user_stop")
        await asyncio.gather(recovery, return_exceptions=True)
    finally:
        mod.Stats = orig  # type: ignore[assignment]

    assert failures == [], (
        "a neutral user Stop was counted as a subagent failure by the " "cancelled-recovery arm"
    )
    assert info.error == "", f"user stop synthesized an error: {info.error!r}"


@pytest.mark.asyncio
async def test_stop_during_pending_spawn_approval_reports_and_releases_once():
    """A Stop during a pending spawn approval reports and releases once.

    The approval rejection path is a terminal site too, and a human prompt has no
    deadline, so a reap can land first; both must go through the one-shot tokens.
    """
    mgr = _make_manager()
    info = _info(_session_sharing=False, started=time.time() - 5.0)
    mgr._agents["a1b2c3d4"] = info
    mgr._running_count = 1
    mgr._sessions.reset = _noop_reset

    announced: list[str] = []

    async def _safe_announce(_info):
        announced.append(_info.id)

    mgr._safe_announce = _safe_announce  # type: ignore[assignment]

    release_stop = asyncio.Event()

    async def _pending_then_denied(_rid, _preview, _parent):
        await release_stop.wait()
        return False

    mgr._on_spawn_approval = _pending_then_denied  # type: ignore[assignment]

    approval_task = asyncio.ensure_future(mgr._spawn_with_approval(info))
    await asyncio.sleep(0)

    # User Stop lands while the approval is still outstanding.
    await mgr._force_reap("a1b2c3d4", info, elapsed=1.0, reason="user_stop")
    release_stop.set()
    await approval_task

    assert mgr._running_count == 0, (
        f"slot released twice (_running_count={mgr._running_count}); a negative "
        "count permanently inflates apparent capacity"
    )
    total_reports = len(_done_events(mgr)) + len(announced)
    assert (
        total_reports == 1
    ), f"terminal outcome delivered {total_reports} times, expected exactly once"
