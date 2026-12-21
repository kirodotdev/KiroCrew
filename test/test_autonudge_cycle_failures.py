"""A loop whose own delivered cycles keep FAILING stands down.

The prompt loop stood down on three narrow signals -- a structurally rejected
payload, an unanswered tool approval, a cycle that never got a model session --
but not on the generic case: a cycle that reached a session and dispatched, then
DIED (a backend error after retries were spent, a persistent tool error, a
prompt timeout). Such a loop fired every interval, spent a turn, produced
nothing, and stopped only when ``max_cycles`` happened to run out. These tests
pin the streak, the terminal stand-down, and the clearing on a landed turn --
all driven by recorded evidence, so a loop that recovers is never held back.
"""

from __future__ import annotations

import asyncio
import json
import logging

import pytest

from kiro_crew import autonudge as _an
from kiro_crew.autonudge import (
    CONSECUTIVE_FAILURE_REASON,
    AutoNudgeService,
    NudgeLoop,
)
from kiro_crew.monitoring.models import MonitorState

SLOT = "chat-1-654"


@pytest.fixture(autouse=True)
def _enable(monkeypatch):
    monkeypatch.setenv("KIROCREW_AUTONUDGE", "1")


@pytest.fixture(autouse=True)
def _no_published_service_outlives_the_test():
    """Unpublish the singleton and bound leftover work after every test.

    ``start()`` publishes the service as the module singleton and only ``stop()``
    clears it, so a service left published hands a later test one bound to a store
    it is finished with. Sync on purpose: this suite's pytest-asyncio pin errors
    on async-generator fixtures at setup.
    """
    yield
    svc = _an.get_instance()
    if svc is None:
        return
    try:
        inflight = getattr(svc, "_inflight_adds", None)
        if inflight is not None:
            for task in list(inflight):
                task.cancel()
            inflight.clear()
        svc.stop()
    finally:
        _an._INSTANCE = None


@pytest.fixture
def store_dir(tmp_path_factory):
    """A store directory owned by the SESSION, not by one test.

    ``_persist_locked`` hands ``_write_state`` to a thread and a thread cannot be
    cancelled, so a write that lands late against a per-test ``tmp_path``
    re-creates a directory pytest already removed.
    """
    return tmp_path_factory.mktemp("autonudge-cycle-failures")


@pytest.fixture
def svc(store_dir):
    return AutoNudgeService(base_dir=store_dir)


@pytest.fixture
def _nosleep(monkeypatch):
    """Collapse the timer's idle wait so ``_timer`` runs synchronously."""

    async def _noop(_secs):
        return None

    monkeypatch.setattr(_an.asyncio, "sleep", _noop)


async def _armed(svc, **kwargs) -> NudgeLoop:
    await svc.start()
    loop = await svc.add(slot_key=SLOT, message="go", idle_secs=600, **kwargs)
    await svc._timers[loop.id]
    return loop


async def _stop_and_drain(svc: AutoNudgeService) -> None:
    timers = list(svc._timers.values())
    svc.stop()
    if timers:
        await asyncio.gather(*timers, return_exceptions=True)
    inflight = list(svc._inflight_adds)
    if inflight:
        await asyncio.gather(*inflight, return_exceptions=True)


async def _fail(svc: AutoNudgeService, loop: NudgeLoop) -> None:
    """Charge one failed cycle at the loop's CURRENT id and generation.

    The ordinary case: a cycle that fired under the live loop and generation and
    died. The stale cases (advanced generation, replaced loop) have their own
    tests and pass a mismatched value explicitly.
    """
    await svc.notify_cycle_failed(
        loop.slot_key,
        loop_id=loop.id,
        expected_generation=svc._loops[loop.id].config_generation,
    )


@pytest.mark.asyncio
async def test_the_hook_records_a_streak_without_stopping_the_loop(svc, _nosleep):
    loop = await _armed(svc)

    await _fail(svc, loop)
    await _fail(svc, loop)

    assert svc._loops[loop.id].consecutive_failed_cycles == 2
    assert svc._loops[loop.id].active is True
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_a_landed_turn_clears_the_streak(svc, _nosleep):
    """A turn that completed proves the session can make progress.

    Any landed turn counts, a human's as much as a cycle's: the streak only ever
    stops a loop, so clearing it on broader evidence can only keep a working loop
    running.
    """
    loop = await _armed(svc)
    await _fail(svc, loop)
    await _fail(svc, loop)

    svc.notify_cycle_landed(SLOT)

    assert svc._loops[loop.id].consecutive_failed_cycles == 0
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_a_short_streak_still_fires(svc, _nosleep):
    """Below the stand-down threshold nothing changes: a couple of errors are
    weather, and the loop keeps firing."""
    fired: list[NudgeLoop] = []

    async def on_fire(loop, *_args, **_kwargs):
        fired.append(loop)
        return True

    loop = await _armed(svc)
    svc._on_fire = on_fire
    svc._loops[loop.id].consecutive_failed_cycles = 4

    svc._cancel_timer(loop.id)
    await svc._timer(svc._loops[loop.id])

    assert len(fired) == 1
    assert svc._loops[loop.id].active is True
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_five_failures_stand_the_loop_down(svc, _nosleep):
    """Terminal, in the same shape as the other bounds: deactivate + ``expired``
    and NO fire."""
    fired: list[NudgeLoop] = []

    async def on_fire(loop, *_args, **_kwargs):
        fired.append(loop)
        return True

    events: list[tuple[str, str]] = []
    svc.subscribe(lambda ev, lp: events.append((ev, lp.id if lp else "")))
    loop = await _armed(svc)
    svc._on_fire = on_fire
    svc._loops[loop.id].consecutive_failed_cycles = 5

    svc._cancel_timer(loop.id)
    await svc._timer(svc._loops[loop.id])

    refreshed = svc._loops[loop.id]
    assert refreshed.active is False
    assert refreshed.stopped_reason == CONSECUTIVE_FAILURE_REASON
    assert ("expired", loop.id) in events, f"the stop must be user-visible; got {events}"
    assert fired == []
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_one_spent_usage_limit_stands_the_loop_down_before_its_next_cycle(svc, _nosleep):
    """A spent usage limit fails every cycle until it resets, so ONE such fault
    charges the whole streak: the next tick stands the loop down with the
    user-visible ``expired`` event and spends no turn, where five plain faults
    were needed before."""
    fired: list[NudgeLoop] = []

    async def on_fire(loop, *_args, **_kwargs):
        fired.append(loop)
        return True

    events: list[tuple[str, str]] = []
    svc.subscribe(lambda ev, lp: events.append((ev, lp.id if lp else "")))
    loop = await _armed(svc)
    svc._on_fire = on_fire

    await svc.notify_cycle_failed(
        loop.slot_key,
        loop_id=loop.id,
        expected_generation=svc._loops[loop.id].config_generation,
        spent_limit=True,
    )

    # Recorded, not decided: the stand-down stays with ``_timer``.
    assert svc._loops[loop.id].consecutive_failed_cycles == 5
    assert svc._loops[loop.id].active is True

    svc._cancel_timer(loop.id)
    await svc._timer(svc._loops[loop.id])

    refreshed = svc._loops[loop.id]
    assert refreshed.active is False
    assert refreshed.stopped_reason == CONSECUTIVE_FAILURE_REASON
    assert ("expired", loop.id) in events, f"the stop must be user-visible; got {events}"
    assert fired == [], "a spent limit must not buy one more cycle"
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_a_spent_usage_limit_never_lowers_a_longer_streak(svc, _nosleep):
    """The charge raises the count to the threshold; it never pulls a streak that
    is already past it back down."""
    loop = await _armed(svc)
    svc._loops[loop.id].consecutive_failed_cycles = 7

    await svc.notify_cycle_failed(
        loop.slot_key,
        loop_id=loop.id,
        expected_generation=svc._loops[loop.id].config_generation,
        spent_limit=True,
    )

    assert svc._loops[loop.id].consecutive_failed_cycles == 8
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_a_spent_usage_limit_on_a_stale_generation_charges_nothing(svc, _nosleep):
    """The (id, generation) fence holds for the spent-limit charge too: a stale
    completion of a since-revised loop must not stand the live one down."""
    loop = await _armed(svc)
    stale_gen = svc._loops[loop.id].config_generation
    svc._loops[loop.id].config_generation = stale_gen + 1

    await svc.notify_cycle_failed(
        SLOT, loop_id=loop.id, expected_generation=stale_gen, spent_limit=True
    )

    assert svc._loops[loop.id].consecutive_failed_cycles == 0
    assert svc._loops[loop.id].active is True
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_the_cycle_cap_still_wins(svc, _nosleep):
    """The failure bound must not relabel an existing terminal outcome."""
    loop = await _armed(svc, max_cycles=1)
    svc._loops[loop.id].cycle_count = 1
    svc._loops[loop.id].consecutive_failed_cycles = 9

    svc._cancel_timer(loop.id)
    await svc._timer(svc._loops[loop.id])

    assert svc._loops[loop.id].stopped_reason == "cycle_cap"
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_the_stand_down_is_re_armable(svc, _nosleep):
    """The remedy is external (the backend or tool recovering), so a directive may
    revive the loop -- and the revival starts a fresh run, so the old streak must
    not survive it."""
    loop = await _armed(svc)
    svc._loops[loop.id].consecutive_failed_cycles = 5
    svc._cancel_timer(loop.id)
    await svc._timer(svc._loops[loop.id])
    assert svc._loops[loop.id].active is False

    revived = await svc.update(loop.id, active=True)

    assert revived is not None and revived.active is True
    assert svc._loops[loop.id].consecutive_failed_cycles == 0
    assert svc._loops[loop.id].stopped_reason == ""
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_a_manual_pause_is_not_relabelled_by_the_bound(svc, _nosleep):
    """A user pause that lands first must not be overwritten by the failure bound
    firing on an in-flight cycle -- it is in ``_TERMINAL_BOUND_REASONS`` for
    exactly that no-op protection."""
    loop = await _armed(svc)
    svc._loops[loop.id].consecutive_failed_cycles = 5
    await svc.update(loop.id, active=False)  # manual pause, records "manual"

    svc._cancel_timer(loop.id)
    await svc._timer(svc._loops[loop.id])

    assert svc._loops[loop.id].stopped_reason == "manual"
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_the_hook_ignores_an_inactive_loop(svc, _nosleep):
    """A paused loop is not accruing evidence; recording would stale-stop it."""
    loop = await _armed(svc)
    await svc.update(loop.id, active=False)

    await _fail(svc, loop)

    assert svc._loops[loop.id].consecutive_failed_cycles == 0
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_the_hook_is_silent_for_an_unknown_slot(svc, _nosleep):
    loop = await _armed(svc)

    await svc.notify_cycle_failed("chat-9-nobody", loop_id="nope", expected_generation=0)

    assert svc._loops[loop.id].consecutive_failed_cycles == 0
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_a_matching_generation_charges_the_streak(svc, _nosleep):
    """The charge lands when the fired loop id AND generation still match.

    A fault whose fire-time id and generation equal the live loop's describes the
    current instruction on the current loop, so it counts -- the ordinary case,
    where nothing was revised or replaced between the cycle firing and dying.
    """
    loop = await _armed(svc)
    gen = svc._loops[loop.id].config_generation

    await svc.notify_cycle_failed(SLOT, loop_id=loop.id, expected_generation=gen)

    assert svc._loops[loop.id].consecutive_failed_cycles == 1
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_a_stale_generation_does_not_charge_the_revised_loop(svc, _nosleep):
    """A fault from a now-superseded generation must not stand the loop down.

    A revise (A->B->A) between fire and failure means the fault describes the OLD
    instruction, so the hook is scoped to ``(id, generation)``.
    """
    loop = await _armed(svc)
    stale_gen = svc._loops[loop.id].config_generation
    # Advance the generation the way a revival does, simulating a revise under
    # the in-flight cycle.
    svc._loops[loop.id].config_generation = stale_gen + 1

    await svc.notify_cycle_failed(SLOT, loop_id=loop.id, expected_generation=stale_gen)

    assert svc._loops[loop.id].consecutive_failed_cycles == 0
    assert svc._loops[loop.id].active is True
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_a_charge_for_a_different_loop_id_does_not_touch_the_live_loop(svc, _nosleep):
    """The charge is scoped by loop id, not slot+generation alone.

    A predecessor on the same slot also starts at generation 0, so only the id tells
    its stale fault apart from the live loop's.
    """
    loop = await _armed(svc)
    live_gen = svc._loops[loop.id].config_generation

    # Same slot, same generation, but the id names a DIFFERENT (gone) loop.
    await svc.notify_cycle_failed(
        SLOT, loop_id="a-predecessor-loop-id", expected_generation=live_gen
    )

    assert svc._loops[loop.id].consecutive_failed_cycles == 0
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_the_streak_survives_a_restart(svc, store_dir, _nosleep):
    """The cause that fails a cycle (a wedged backend, a broken tool) routinely
    outlives a restart, so a reload that dropped the streak would restart the
    doomed cycles."""
    loop = await _armed(svc)
    await _fail(svc, loop)
    await _fail(svc, loop)
    await svc._persist_locked()
    await _stop_and_drain(svc)
    _an._INSTANCE = None

    reloaded = AutoNudgeService(base_dir=store_dir)
    await reloaded.start()
    try:
        assert reloaded._loops[loop.id].consecutive_failed_cycles == 2
    finally:
        await _stop_and_drain(reloaded)


@pytest.mark.parametrize("stored", ["3", None, -5, 2.9, float("nan"), 10**400])
@pytest.mark.asyncio
async def test_a_malformed_persisted_streak_is_normalised_at_load(svc, store_dir, stored, _nosleep):
    """The store is agent-writable and the streak is compared with ``>=`` on every
    wake, so a string or ``null`` would raise TypeError inside ``_timer`` and the
    automation would silently never fire again -- surviving every reload."""
    loop = await _armed(svc)
    await svc._persist_locked()
    await _stop_and_drain(svc)
    _an._INSTANCE = None

    raw = json.loads((store_dir / "autonudge.json").read_text(encoding="utf-8"))
    for row in raw["loops"]:
        row["consecutive_failed_cycles"] = stored
    (store_dir / "autonudge.json").write_text(json.dumps(raw), encoding="utf-8")

    reloaded = AutoNudgeService(base_dir=store_dir)
    await reloaded.start()
    try:
        value = reloaded._loops[loop.id].consecutive_failed_cycles
        assert isinstance(value, int) and value >= 0
        # The comparison the guard named must not raise.
        reloaded._cancel_timer(loop.id)
        await reloaded._timer(reloaded._loops[loop.id])
    finally:
        await _stop_and_drain(reloaded)


# The chat_runner-side GATE
# The tests above pin the SERVICE (the streak, the stand-down, the clearing).
# These pin the GATE in chat_runner that decides WHICH terminal turns reach the
# service at all -- the part with the regression risk, called from both terminal
# arms. ``_note_cycle_failure`` is that gate as one tested helper; a double
# standing in for the module singleton records what it is asked to charge.

LOOP_ID = "loop-abc"


class _RecordingSvc:
    # start() publishes the service as the module singleton and the autouse
    # teardown unpublishes whatever is published, so a stand-in has to satisfy
    # that contract (an _inflight_adds set and a stop()) too. The hook is async
    # and awaited by the gate (the terminal arm is async), so the double is too.
    _inflight_adds: set = set()

    def __init__(self) -> None:
        self.charged: list[tuple[str, str, int]] = []
        self.spent_limits: list[bool] = []

    async def notify_cycle_failed(
        self,
        slot_key: str,
        *,
        loop_id: str,
        expected_generation: int,
        spent_limit: bool = False,
    ) -> None:
        self.charged.append((slot_key, loop_id, expected_generation))
        self.spent_limits.append(spent_limit)

    def stop(self) -> None:
        return None


@pytest.mark.asyncio
async def test_the_gate_charges_a_self_wake_dispatched_death(monkeypatch):
    """The generic case the whole bound exists for: a self-wake cycle that reached
    a session and died with a plain error charges the streak, carrying the fired
    loop's id and generation through so the service can scope it."""
    from kiro_crew.dashboard import chat_runner

    svc = _RecordingSvc()
    monkeypatch.setattr(_an, "_INSTANCE", svc, raising=False)

    await chat_runner._note_cycle_failure(
        SLOT,
        RuntimeError("backend 503 after retries"),
        self_wake=True,
        loop_id=LOOP_ID,
        expected_generation=4,
    )

    assert svc.charged == [(SLOT, LOOP_ID, 4)]
    assert svc.spent_limits == [False], "a plain death is not a spent usage limit"


@pytest.mark.asyncio
async def test_the_gate_marks_a_spent_usage_limit(monkeypatch):
    """A self-wake cycle that died on a spent usage limit is charged with
    ``spent_limit``, read from the error's own ``usage_limit`` tag, so the
    service stands the loop down before its next cycle."""
    from kiro_crew.dashboard import chat_runner

    svc = _RecordingSvc()
    monkeypatch.setattr(_an, "_INSTANCE", svc, raising=False)

    exc = RuntimeError("The monthly usage limit has been reached.")
    exc.usage_limit = True  # type: ignore[attr-defined]
    await chat_runner._note_cycle_failure(
        SLOT, exc, self_wake=True, loop_id=LOOP_ID, expected_generation=2
    )

    assert svc.charged == [(SLOT, LOOP_ID, 2)]
    assert svc.spent_limits == [True]


@pytest.mark.asyncio
async def test_the_gate_ignores_a_human_turn_on_a_spent_usage_limit(monkeypatch):
    """The self-wake guard holds for a spent limit too: a person's own turn that
    met the limit on a slot with a loop must not stand that loop down."""
    from kiro_crew.dashboard import chat_runner

    svc = _RecordingSvc()
    monkeypatch.setattr(_an, "_INSTANCE", svc, raising=False)

    exc = RuntimeError("The monthly usage limit has been reached.")
    exc.usage_limit = True  # type: ignore[attr-defined]
    await chat_runner._note_cycle_failure(
        SLOT, exc, self_wake=False, loop_id=LOOP_ID, expected_generation=2
    )

    assert svc.charged == []


@pytest.mark.asyncio
async def test_the_gate_ignores_a_human_turn(monkeypatch):
    """A human turn that happened to error on a slot that also carries a loop must
    not spend the loop's stand-down budget -- the self-wake guard is the whole
    reason a human's failure cannot stop the agent's loop."""
    from kiro_crew.dashboard import chat_runner

    svc = _RecordingSvc()
    monkeypatch.setattr(_an, "_INSTANCE", svc, raising=False)

    await chat_runner._note_cycle_failure(
        SLOT, RuntimeError("boom"), self_wake=False, loop_id=LOOP_ID, expected_generation=1
    )

    assert svc.charged == []


@pytest.mark.asyncio
async def test_the_gate_ignores_a_fire_with_no_loop_identity(monkeypatch):
    """A self-wake with no fired loop id (the non-self-wake default of "") has
    nothing to scope the charge to, so it records nothing rather than guess."""
    from kiro_crew.dashboard import chat_runner

    svc = _RecordingSvc()
    monkeypatch.setattr(_an, "_INSTANCE", svc, raising=False)

    await chat_runner._note_cycle_failure(
        SLOT, RuntimeError("boom"), self_wake=True, loop_id="", expected_generation=1
    )

    assert svc.charged == []


@pytest.mark.asyncio
async def test_the_gate_excludes_a_structural_rejection(monkeypatch):
    """A structurally rejected payload is one deterministic turn with its own
    terminal stop; counting it here would double-charge the same fault."""
    from kiro_crew.dashboard import chat_runner

    svc = _RecordingSvc()
    monkeypatch.setattr(_an, "_INSTANCE", svc, raising=False)

    exc = RuntimeError("malformed request")
    exc.structural_terminal = True  # type: ignore[attr-defined]
    await chat_runner._note_cycle_failure(
        SLOT, exc, self_wake=True, loop_id=LOOP_ID, expected_generation=1
    )

    assert svc.charged == []


@pytest.mark.asyncio
async def test_the_gate_excludes_a_session_start_failure(monkeypatch):
    """A cycle that never obtained a session has its own streak
    (``notify_cycle_start_failed``); the two bounds must not both charge it."""
    from kiro_crew.dashboard import chat_runner

    svc = _RecordingSvc()
    monkeypatch.setattr(_an, "_INSTANCE", svc, raising=False)

    exc = RuntimeError("session/new timed out")
    exc.session_start_failed = True  # type: ignore[attr-defined]
    await chat_runner._note_cycle_failure(
        SLOT, exc, self_wake=True, loop_id=LOOP_ID, expected_generation=1
    )

    assert svc.charged == []


@pytest.mark.parametrize("code", ["memory_unavailable", "materialization_changed"])
@pytest.mark.asyncio
async def test_the_gate_excludes_a_pre_dispatch_fault(monkeypatch, code):
    """The two faults the generic arm resolves that never reached a session: a
    memory store that would not open and a member agent file changed out of band.
    The stand-down (and the operator notice naming a backend/tool/timeout cause)
    must not fire for a turn that never dispatched -- the maintainer's point 1."""
    from kiro_crew.dashboard import chat_runner

    svc = _RecordingSvc()
    monkeypatch.setattr(_an, "_INSTANCE", svc, raising=False)

    await chat_runner._note_cycle_failure(
        SLOT,
        RuntimeError("could not open store"),
        self_wake=True,
        loop_id=LOOP_ID,
        expected_generation=1,
        err_meta={"code": code},
    )

    assert svc.charged == []


@pytest.mark.asyncio
async def test_the_gate_still_charges_a_plain_internal_bug_with_meta(monkeypatch):
    """A plain internal bug is NOT a pre-dispatch class: a self-wake cycle that
    dispatches and raises the same bug every interval is the no-progress waste the
    bound ends, so a row meta that is not one of the two excluded codes charges."""
    from kiro_crew.dashboard import chat_runner

    svc = _RecordingSvc()
    monkeypatch.setattr(_an, "_INSTANCE", svc, raising=False)

    await chat_runner._note_cycle_failure(
        SLOT,
        RuntimeError("unexpected KeyError in a tool"),
        self_wake=True,
        loop_id=LOOP_ID,
        expected_generation=2,
        err_meta={"code": "rejected_model"},
    )

    assert svc.charged == [(SLOT, LOOP_ID, 2)]


@pytest.mark.asyncio
async def test_the_gate_charges_the_timeout_family_that_lands_in_the_generic_arm(monkeypatch):
    """A prompt timeout and a wedged session descend from ``AcpRuntimeError``, not
    ``AcpError``, so they reach the generic terminal arm. A bare prompt timeout
    DID reach a session and then died, so it charges; a SESSION-START timeout
    carries ``session_start_failed`` (set in its ``__init__``) and the
    start-failure bound owns it instead."""
    from kiro_crew.acp.runtime import AcpSessionStartTimeout
    from kiro_crew.acp.session_handle import AcpRequestTimeout
    from kiro_crew.dashboard import chat_runner

    svc = _RecordingSvc()
    monkeypatch.setattr(_an, "_INSTANCE", svc, raising=False)

    # A dispatched prompt that timed out: no start tag -> charges.
    prompt_timeout = AcpRequestTimeout("prompt timed out")
    assert getattr(prompt_timeout, "session_start_failed", False) is False
    await chat_runner._note_cycle_failure(
        SLOT, prompt_timeout, self_wake=True, loop_id=LOOP_ID, expected_generation=3
    )
    assert svc.charged == [(SLOT, LOOP_ID, 3)]

    # A session-start timeout tags itself -> excluded (the start bound owns it).
    svc.charged.clear()
    start_timeout = AcpSessionStartTimeout("session/new timed out", collector=None)
    assert start_timeout.session_start_failed is True
    await chat_runner._note_cycle_failure(
        SLOT, start_timeout, self_wake=True, loop_id=LOOP_ID, expected_generation=3
    )
    assert svc.charged == []


@pytest.mark.asyncio
async def test_the_gate_is_silent_when_no_service_is_published(monkeypatch):
    """Best-effort: a monitoring convenience never changes how the turn is reported,
    so a missing singleton is swallowed, not raised, out of the terminal arm."""
    from kiro_crew.dashboard import chat_runner

    monkeypatch.setattr(_an, "_INSTANCE", None, raising=False)

    await chat_runner._note_cycle_failure(
        SLOT, RuntimeError("boom"), self_wake=True, loop_id=LOOP_ID, expected_generation=1
    )


@pytest.mark.asyncio
async def test_a_structured_monitor_loop_fault_is_not_charged(svc, _nosleep):
    """A structured monitor loop's ``_timer`` returns at its own
    ``is_structured_monitor_loop`` guard before the only reader of
    ``consecutive_failed_cycles`` (the consecutive-failure stand-down), so
    charging one would grow a write-only counter no bound can act on. The hook
    must skip it -- monitor faults are bounded by the monitor's own
    ``consecutive_provider_errors`` budget, not this stand-down.
    """
    loop = await _armed(svc)
    # Mark the live loop a structured monitor: ``monitor`` set, ``gate`` false
    # is exactly what ``is_structured_monitor_loop`` keys on.
    svc._loops[loop.id].monitor = MonitorState(
        kind="github_pull_request",
        target="owner/repo#123",
        objective="review_ready",
        created_ts=1_000.0,
    )
    svc._loops[loop.id].gate = False

    await _fail(svc, loop)
    await _fail(svc, loop)

    # Skipped, not charged -- the counter stays at its initial zero.
    assert svc._loops[loop.id].consecutive_failed_cycles == 0
    assert svc._loops[loop.id].active is True
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_a_failed_durable_write_rolls_the_increment_back(svc, _nosleep):
    """Persist before you publish: the live count never leads the store.

    The increment is staged and the durable write awaited under the lock; if the
    write raises, the hook rolls ``consecutive_failed_cycles`` back to what the
    store last accepted and re-raises. A near-threshold streak the store never
    saw must not survive in memory to stand the loop down early.
    """
    loop = await _armed(svc)
    await _fail(svc, loop)
    assert svc._loops[loop.id].consecutive_failed_cycles == 1  # one durable charge

    class _WriteBoom(RuntimeError):
        pass

    async def _boom(payload=None, **_kwargs):
        raise _WriteBoom

    svc._write_monitor_snapshot_locked = _boom  # type: ignore[method-assign]

    with pytest.raises(_WriteBoom):
        await _fail(svc, loop)

    # Rolled back to the last durably-accepted value, not left at 2.
    assert svc._loops[loop.id].consecutive_failed_cycles == 1
    assert svc._loops[loop.id].active is True
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_a_cancel_during_the_committed_write_keeps_the_increment(svc, _nosleep):
    """A cancellation whose write already landed must NOT erase the charge.

    ``_write_monitor_snapshot_locked`` re-raises ``CancelledError`` only after its
    write settled, so the increment is durable and must stand. A real write error
    rolls back because nothing landed.
    """
    loop = await _armed(svc)
    await _fail(svc, loop)
    assert svc._loops[loop.id].consecutive_failed_cycles == 1

    async def _write_then_cancel(payload=None, **_kwargs):
        # Mirror the real writer's post-settle re-raise: the write is observed
        # as complete, THEN the cancellation surfaces.
        raise asyncio.CancelledError

    svc._write_monitor_snapshot_locked = _write_then_cancel  # type: ignore[method-assign]

    with pytest.raises(asyncio.CancelledError):
        await _fail(svc, loop)

    # The committed increment stands at 2 -- the cancel did not undo it.
    assert svc._loops[loop.id].consecutive_failed_cycles == 2
    assert svc._loops[loop.id].active is True
    await _stop_and_drain(svc)


# -- A work-ledger patrol whose board has open items backs off instead -------------


@pytest.fixture
def _watched_board(monkeypatch):
    """Every loop reads as a work-ledger watch; the board's open state is the test's."""
    from kiro_crew.autonudge_service import firing

    board = {"open": True}
    monkeypatch.setattr(AutoNudgeService, "_observes_work_ledger", lambda self, loop: True)
    monkeypatch.setattr(firing, "_ledger_has_open_items", lambda _key: board["open"])
    return board


@pytest.fixture
def ledger_patrol(_watched_board, runtime_fabric_on):
    """:func:`_watched_board` with the runtime fabric on, the only place the patrol backs off."""
    return _watched_board


def _recorded(svc: AutoNudgeService) -> tuple[list[float], list[tuple[str, str]], list[NudgeLoop]]:
    """Record each re-arm's delay, each emitted event, and each fire, without running them."""
    delays: list[float] = []
    events: list[tuple[str, str]] = []
    fired: list[NudgeLoop] = []

    def arm(loop, delay=None, **_kwargs):
        delays.append(delay)

    async def on_fire(loop, *_args, **_kwargs):
        fired.append(loop)
        return True

    svc._arm_timer = arm  # type: ignore[method-assign]
    svc._on_fire = on_fire
    svc.subscribe(lambda ev, lp: events.append((ev, lp.id if lp else "")))
    return delays, events, fired


async def _tick(svc: AutoNudgeService, loop: NudgeLoop) -> None:
    await svc._timer(svc._loops[loop.id])


@pytest.mark.asyncio
async def test_a_ledger_patrol_with_open_items_backs_off_instead_of_standing_down(
    svc, _nosleep, ledger_patrol
):
    loop = await _armed(svc)
    svc._cancel_timer(loop.id)
    delays, events, fired = _recorded(svc)
    svc._loops[loop.id].consecutive_failed_cycles = 5

    await _tick(svc, loop)  # the bound: deferred by one interval, one notice
    assert svc._loops[loop.id].active is True
    assert delays == [600] and fired == []
    await _tick(svc, loop)  # that count paid its deferral: the cycle fires
    assert len(fired) == 1
    await _fail(svc, loop)  # it failed again: six in a row
    await _tick(svc, loop)
    assert delays == [600, 1200] and len(fired) == 1
    svc._loops[loop.id].consecutive_failed_cycles = 12
    await _tick(svc, loop)
    assert delays == [600, 1200, 3600]

    assert [ev for ev, _id in events if ev == "backing_off"] == ["backing_off"]
    assert svc._loops[loop.id].stopped_reason == ""
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_a_landed_cycle_clears_the_streak_and_the_next_streak_tells_again(
    svc, _nosleep, ledger_patrol
):
    loop = await _armed(svc)
    svc._cancel_timer(loop.id)
    delays, events, fired = _recorded(svc)
    svc._loops[loop.id].consecutive_failed_cycles = 5
    await _tick(svc, loop)
    assert delays == [600]

    svc.notify_cycle_landed(SLOT)  # a cycle completed
    assert svc._loops[loop.id].consecutive_failed_cycles == 0
    await _tick(svc, loop)  # back on its interval: fires at once, no deferral
    assert len(fired) == 1 and delays == [600]

    svc._loops[loop.id].consecutive_failed_cycles = 5  # a new streak reaches the bound
    await _tick(svc, loop)
    assert delays == [600, 600]
    assert [ev for ev, _id in events if ev == "backing_off"] == ["backing_off", "backing_off"]
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_a_ledger_patrol_with_no_open_item_still_stands_down(svc, _nosleep, ledger_patrol):
    ledger_patrol["open"] = False
    loop = await _armed(svc)
    svc._cancel_timer(loop.id)
    _delays, events, fired = _recorded(svc)
    svc._loops[loop.id].consecutive_failed_cycles = 5

    await _tick(svc, loop)

    assert svc._loops[loop.id].active is False
    assert svc._loops[loop.id].stopped_reason == CONSECUTIVE_FAILURE_REASON
    assert ("expired", loop.id) in events and fired == []
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_a_backing_off_patrol_gives_way_to_a_person_stop(svc, _nosleep, ledger_patrol):
    loop = await _armed(svc)
    svc._cancel_timer(loop.id)
    _delays, _events, fired = _recorded(svc)
    svc._loops[loop.id].consecutive_failed_cycles = 5
    await _tick(svc, loop)

    await svc.update(loop.id, active=False)
    await _tick(svc, loop)

    assert svc._loops[loop.id].active is False and fired == []
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_a_hundred_worker_reports_in_one_back_off_do_not_become_a_hundred_turns(
    svc, _nosleep, ledger_patrol
):
    """A worker's report pulls the patrol forward (``fire_now`` with a batching window).
    While the patrol backs off, that push is refused, so the back-off's own tick is
    the next try and reads every report at once."""
    loop = await _armed(svc)
    svc._cancel_timer(loop.id)
    delays, _events, fired = _recorded(svc)
    svc._loops[loop.id].consecutive_failed_cycles = 5
    await _tick(svc, loop)  # backing off
    assert delays == [600]

    refusals = []
    for _report in range(100):  # each worker report is the crew-log wake's push
        armed, _why, status = await svc.fire_now(loop.id, defer_if_firing=True, delay=5.0)
        refusals.append((armed, status))
    assert refusals == [(None, 409)] * 100 and fired == [] and delays == [600]

    await _tick(svc, loop)  # the back-off's own tick: one try, reading every report
    assert len(fired) == 1
    manual, _why, status = await svc.fire_now(loop.id)  # a person's Fire now still works
    assert manual is not None and status == 200
    assert svc._loops[loop.id].active is True
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_after_a_restart_a_streak_over_the_bound_waits_one_more_back_off(
    svc, _nosleep, ledger_patrol
):
    """The paid record is in memory only; the streak is persisted. A fresh service
    with seven failures in a row waits the back-off for that count, and stays on."""
    loop = await _armed(svc)
    svc._cancel_timer(loop.id)
    delays, events, fired = _recorded(svc)
    svc._loops[loop.id].consecutive_failed_cycles = 7
    assert svc._ledger_backoff_paid == {}

    await _tick(svc, loop)

    assert svc._loops[loop.id].active is True and fired == []
    assert delays == [2400]  # 600 s doubled twice past the bound
    assert [ev for ev, _id in events if ev == "backing_off"] == []  # not the streak's first
    await _stop_and_drain(svc)


@pytest.mark.asyncio
@pytest.mark.parametrize("count, paid", [(5, None), (6, 0)], ids=["fresh-streak", "new-failure"])
async def test_a_persons_fire_now_right_after_a_failure_runs_one_cycle(
    svc, _nosleep, ledger_patrol, count, paid
):
    """A person's press at a failure count whose deferral is not paid yet fires a cycle;
    it pays that count's deferral, so the next scheduled tick does not fire again."""
    loop = await _armed(svc)
    svc._cancel_timer(loop.id)
    delays, events, fired = _recorded(svc)
    svc._loops[loop.id].consecutive_failed_cycles = count
    if paid is not None:
        svc._ledger_backoff_paid[loop.id] = paid

    armed, _why, status = await svc.fire_now(loop.id)
    assert armed is not None and status == 200
    await _tick(svc, loop)  # the tick the press armed

    assert len(fired) == 1
    assert svc._ledger_backoff_paid[loop.id] == count - 5
    assert svc._loops[loop.id].active is True
    notices = [ev for ev, _id in events if ev == "backing_off"]
    assert notices == (["backing_off"] if count == 5 else [])
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_a_report_during_the_paid_cycle_is_pulled_forward_as_before(
    svc, _nosleep, ledger_patrol
):
    """A worker's report that lands while the paid cycle runs meets the "already firing"
    refusal, which remembers it, so a cycle that lands re-arms at once; a report during
    the deferral itself still gets the back-off refusal and buys no cycle."""
    loop = await _armed(svc)
    svc._cancel_timer(loop.id)
    delays, _events, fired = _recorded(svc)
    seen: dict[str, object] = {}

    async def on_fire(lp, *_args, **_kwargs):
        fired.append(lp)
        seen["push"] = (await svc.fire_now(lp.id, defer_if_firing=True, delay=5.0))[1:]
        seen["pulled_forward"] = lp.id in svc._pulled_forward
        svc.notify_cycle_landed(lp.slot_key)  # this cycle completes
        return True

    svc._on_fire = on_fire
    svc._loops[loop.id].consecutive_failed_cycles = 5
    await _tick(svc, loop)  # deferred
    during_deferral = (await svc.fire_now(loop.id, defer_if_firing=True, delay=5.0))[1:]
    await _tick(svc, loop)  # paid: the cycle fires, and a report lands meanwhile

    assert during_deferral == ("loop is backing off after failed cycles", 409)
    assert seen["push"] == ("loop is already firing", 409)
    assert seen["pulled_forward"] is True
    assert len(fired) == 1
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_a_loop_revived_after_a_stop_during_a_back_off_takes_worker_pushes(
    svc, _nosleep, ledger_patrol
):
    loop = await _armed(svc)
    svc._cancel_timer(loop.id)
    _delays, _events, _fired = _recorded(svc)
    svc._loops[loop.id].consecutive_failed_cycles = 5
    await _tick(svc, loop)  # backing off
    await svc.update(loop.id, active=False)  # a person stops it
    await svc.update(loop.id, active=True)  # and revives it: a fresh run

    push = await svc.fire_now(loop.id, defer_if_firing=True, delay=5.0)

    assert push[1:] == ("", 200)
    assert loop.id not in svc._ledger_backoff_paid
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_a_removed_loop_leaves_no_back_off_record(svc, _nosleep, ledger_patrol):
    """The record never holds more keys than the registered loops."""
    loop = await _armed(svc)
    svc._cancel_timer(loop.id)
    _recorded(svc)
    svc._loops[loop.id].consecutive_failed_cycles = 5
    await _tick(svc, loop)
    assert loop.id in svc._ledger_backoff_paid

    await svc.remove(loop.id)

    assert loop.id not in svc._loops
    assert svc._ledger_backoff_paid == {}
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_a_worker_push_after_a_persons_press_leaves_the_press_to_fire(
    svc, _nosleep, ledger_patrol
):
    """A person presses Fire now at a failure count with no deferral paid, and a worker's
    report lands before that press's tick runs: the press's tick stays armed and keeps
    its exemptions, so it fires one cycle."""
    loop = await _armed(svc)
    svc._cancel_timer(loop.id)
    delays, _events, fired = _recorded(svc)
    svc._loops[loop.id].consecutive_failed_cycles = 5

    press = await svc.fire_now(loop.id)
    push = await svc.fire_now(loop.id, defer_if_firing=True, delay=5.0)

    assert press[2] == 200 and push[1:] == ("", 200)
    assert loop.id in svc._manual_ticks and loop.id not in svc._pushed_ticks
    assert delays == [0.0]  # the push armed nothing over the press
    await _tick(svc, loop)  # the press's tick
    assert len(fired) == 1
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_a_hundred_worker_pushes_after_a_persons_press_buy_no_more_cycles(
    svc, _nosleep, ledger_patrol
):
    loop = await _armed(svc)
    svc._cancel_timer(loop.id)
    delays, _events, fired = _recorded(svc)
    svc._loops[loop.id].consecutive_failed_cycles = 5

    await svc.fire_now(loop.id)
    pushes = [
        (await svc.fire_now(loop.id, defer_if_firing=True, delay=5.0))[1:] for _ in range(100)
    ]
    assert pushes == [("", 200)] * 100 and delays == [0.0]
    await _tick(svc, loop)  # the press's tick: its one cycle

    after = [(await svc.fire_now(loop.id, defer_if_firing=True, delay=5.0))[1:] for _ in range(100)]
    assert after == [("loop is backing off after failed cycles", 409)] * 100
    assert len(fired) == 1
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_reports_refused_during_a_back_off_reach_the_next_turn(
    svc, _nosleep, runtime_fabric_on, tmp_path, monkeypatch
):
    """The refusal loses nothing: the back-off's own tick reads the real board through
    the real probe, and the turn it fires names every report made meanwhile."""
    from kiro_crew import work_ledger

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    work_ledger.ensure_conductor(SLOT, goal="ship it")
    items = []
    for n in range(2):
        created = work_ledger.apply_conductor_action(
            SLOT, "create", title=f"item {n}", acceptance={"kind": "human_approval"}
        )
        item_id = str(created["item"].item_id)
        work_ledger.apply_conductor_action(
            SLOT, "bind", item_id=item_id, worker_session_key=f"chat-worker-{n}"
        )
        items.append(item_id)
    loop = await _armed(svc)
    svc._cancel_timer(loop.id)
    delays, _events, fired = _recorded(svc)
    live = svc._loops[loop.id]
    live.monitor = MonitorState(
        kind="work-ledger", target=SLOT, objective="review_ready", created_ts=1_000.0
    )
    live.gate = True
    briefs: list[str] = []

    async def on_fire(lp, *_args, **_kwargs):
        fired.append(lp)
        briefs.append(svc.pending_wake_briefs(lp.id))
        return True

    svc._on_fire = on_fire
    assert await svc._monitor_tick_is_quiet(live) is True  # no report yet
    live.consecutive_failed_cycles = 5
    await _tick(svc, loop)  # backing off
    for item_id, status in zip(items, ("done", "blocked")):
        work_ledger.apply_worker_report(SLOT, item_id, status=status, summary="reported")
        push = await svc.fire_now(loop.id, defer_if_firing=True, delay=5.0)
        assert push[1:] == ("loop is backing off after failed cycles", 409)
    assert fired == [] and delays == [600]

    await _tick(svc, loop)  # the back-off's own tick

    assert len(fired) == 1
    assert f"item={items[0]} status=done" in briefs[0]
    assert f"item={items[1]} status=blocked" in briefs[0]
    await _stop_and_drain(svc)


# -- With the runtime fabric off the patrol stands down and takes pushes as main -----


@pytest.mark.asyncio
@pytest.mark.parametrize("pressed", [False, True], ids=["tick", "fire-now"])
async def test_off_a_watched_patrol_with_open_items_stands_down_as_main(
    svc, _nosleep, _watched_board, caplog, pressed, monkeypatch
):
    """No back-off, no notice, no paid record; a press buys no turn past the bound; and a
    worker's push meets main's refusal, not the back-off's."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    loop = await _armed(svc)
    svc._cancel_timer(loop.id)
    delays, events, fired = _recorded(svc)
    svc._loops[loop.id].consecutive_failed_cycles = 5
    if pressed:
        assert (await svc.fire_now(loop.id))[2] == 200

    with caplog.at_level(logging.WARNING, logger="kiro_crew.autonudge"):
        await _tick(svc, loop)

    assert svc._loops[loop.id].active is False
    assert svc._loops[loop.id].stopped_reason == CONSECUTIVE_FAILURE_REASON
    assert fired == [] and delays == ([0.0] if pressed else [])
    assert [ev for ev, _id in events if ev in ("expired", "backing_off")] == ["expired"]
    assert svc._ledger_backoff_paid == {}
    stood_down = f"AutoNudge: loop {loop.id} stood down — 5 consecutive cycles failed"
    assert [r.levelname for r in caplog.records if r.getMessage().startswith(stood_down)] == [
        "WARNING"
    ]
    push = await svc.fire_now(loop.id, defer_if_firing=True, delay=5.0)
    assert push[1:] == ("loop is not active", 409)
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_off_a_worker_push_after_a_persons_press_re_arms_as_main(
    svc, _nosleep, _watched_board, monkeypatch
):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    loop = await _armed(svc)
    svc._cancel_timer(loop.id)
    delays, _events, _fired = _recorded(svc)

    await svc.fire_now(loop.id)
    push = await svc.fire_now(loop.id, defer_if_firing=True, delay=5.0)

    assert push[1:] == ("", 200)
    assert loop.id in svc._pushed_ticks and len(delays) == 2
    await _stop_and_drain(svc)


# -- A back-off deferral moves the loop's deadline with it ---------------------------


class _FrozenTime:
    """``firing``'s ``time`` module with its wall clock held at one instant."""

    def __init__(self, now: float) -> None:
        self.now = now

    def time(self) -> float:
        return self.now

    def __getattr__(self, name: str):
        import time as real_time

        return getattr(real_time, name)


@pytest.fixture
def frozen_clock(monkeypatch) -> _FrozenTime:
    import time as real_time

    from kiro_crew import fabric_autonudge_firing as firing_fabric
    from kiro_crew.autonudge_service import firing

    clock = _FrozenTime(real_time.time())
    monkeypatch.setattr(firing, "time", clock)
    # The back-off's deadline is set by the fabric's part (``firing_fabric``).
    monkeypatch.setattr(firing_fabric, "time", clock)
    return clock


@pytest.mark.asyncio
async def test_a_deferral_stores_announces_and_persists_the_deadline_it_arms(
    svc, _nosleep, ledger_patrol, frozen_clock, monkeypatch
):
    """The dashboard reads the countdown off ``next_due_ts``: a deferral that left the
    passed deadline in place read as "due" and disabled the person's Fire now."""
    loop = await _armed(svc)
    svc._cancel_timer(loop.id)
    delays, events, _fired = _recorded(svc)
    persists: list[str] = []
    monkeypatch.setattr(svc, "_persist_soon", lambda: persists.append("soon"))
    svc._loops[loop.id].consecutive_failed_cycles = 7  # 600 s doubled twice: 2400 s
    svc._loops[loop.id].next_due_ts = frozen_clock.now - 1  # the deadline that woke it

    await _tick(svc, loop)

    assert delays == [2400]
    assert svc._loops[loop.id].next_due_ts == frozen_clock.now + 2400
    assert persists and ("updated", loop.id) in events
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_a_persons_turn_during_a_back_off_arms_one_interval_and_keeps_the_deadline(
    svc, _nosleep, ledger_patrol, frozen_clock
):
    """A person's turn in the conductor's chat cancels the deferral's timer; its end
    re-arms toward the stored deadline, capped at one interval, and leaves the deadline
    as stored. So the cycle fires up to one interval after that turn, earlier than the
    countdown the popover reads off ``next_due_ts``, and nothing re-announces it."""
    loop = await _armed(svc)
    svc._cancel_timer(loop.id)
    delays, events, fired = _recorded(svc)
    svc._loops[loop.id].consecutive_failed_cycles = 7  # 600 s doubled twice: 2400 s
    svc._loops[loop.id].next_due_ts = frozen_clock.now - 1  # the deadline that woke it
    await _tick(svc, loop)
    assert delays == [2400]
    stored = svc._loops[loop.id].next_due_ts
    assert stored == frozen_clock.now + 2400
    announced = len(events)

    svc.notify_user_input(SLOT, human=True)
    svc.notify_turn_complete(SLOT)

    assert delays == [2400, pytest.approx(600, abs=1)]  # min(remaining, idle_secs)
    assert svc._loops[loop.id].next_due_ts == stored
    assert ("updated", loop.id) not in events[announced:]
    assert fired == []
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_a_restart_during_a_back_off_resumes_on_the_deferred_deadline(
    svc, store_dir, _nosleep, ledger_patrol, frozen_clock
):
    """The stored deadline survives a restart; the boot replay's tick then pays the
    count's deferral again (the paid record is in memory only) and stores that one."""
    loop = await _armed(svc)
    svc._cancel_timer(loop.id)
    delays, _events, _fired = _recorded(svc)
    svc._loops[loop.id].consecutive_failed_cycles = 7
    svc._loops[loop.id].next_due_ts = frozen_clock.now - 1  # the deadline that woke it
    await _tick(svc, loop)
    deferred_to = frozen_clock.now + 2400
    await svc._persist_locked()
    await _stop_and_drain(svc)
    _an._INSTANCE = None

    reloaded = AutoNudgeService(base_dir=store_dir)
    re_delays, _re_events, re_fired = _recorded(reloaded)
    await reloaded.start()
    try:
        assert reloaded._loops[loop.id].next_due_ts == deferred_to
        assert re_delays == [0.0]  # a work-ledger patrol replays at boot
        frozen_clock.now += 60
        await _tick(reloaded, loop)  # the replay's tick
        assert re_delays == [0.0, 2400] and re_fired == []
        assert reloaded._loops[loop.id].next_due_ts == frozen_clock.now + 2400
    finally:
        await _stop_and_drain(reloaded)


@pytest.mark.asyncio
async def test_a_persons_fire_now_during_a_back_off_runs_one_cycle_at_once(
    svc, _nosleep, ledger_patrol, frozen_clock
):
    loop = await _armed(svc)
    svc._cancel_timer(loop.id)
    delays, _events, fired = _recorded(svc)
    svc._loops[loop.id].consecutive_failed_cycles = 5
    svc._loops[loop.id].next_due_ts = frozen_clock.now - 1  # the deadline that woke it
    await _tick(svc, loop)  # backing off
    assert svc._loops[loop.id].next_due_ts > frozen_clock.now  # the popover shows a countdown

    armed, _why, status = await svc.fire_now(loop.id)
    assert armed is not None and status == 200 and delays == [600, 0.0]
    await _tick(svc, loop)  # the press's tick

    assert len(fired) == 1
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_a_hundred_reports_during_a_back_off_with_its_deadline_buy_no_cycle(
    svc, _nosleep, ledger_patrol, frozen_clock
):
    loop = await _armed(svc)
    svc._cancel_timer(loop.id)
    delays, _events, fired = _recorded(svc)
    svc._loops[loop.id].consecutive_failed_cycles = 5
    svc._loops[loop.id].next_due_ts = frozen_clock.now - 1  # the deadline that woke it
    await _tick(svc, loop)
    assert svc._loops[loop.id].next_due_ts == frozen_clock.now + 600

    pushes = [
        (await svc.fire_now(loop.id, defer_if_firing=True, delay=5.0))[1:] for _ in range(100)
    ]

    assert pushes == [("loop is backing off after failed cycles", 409)] * 100
    assert fired == [] and delays == [600]
    await _stop_and_drain(svc)


# -- The paid recovery turn: a worker's report waits for the next tick ---------------


async def _paid_cycle_delivered(svc: AutoNudgeService, loop: NudgeLoop) -> list[NudgeLoop]:
    """Defer at the bound, then run the paid tick: its cycle is delivered and its turn runs."""
    _delays, _events, fired = _recorded(svc)
    svc._loops[loop.id].consecutive_failed_cycles = 5
    await _tick(svc, loop)  # deferred
    await _tick(svc, loop)  # paid: the recovery cycle goes out
    assert len(fired) == 1 and svc._loops[loop.id].next_due_ts == 0.0
    return fired


@pytest.mark.asyncio
async def test_a_report_during_the_paid_recovery_turn_is_refused_and_arms_nothing(
    svc, _nosleep, ledger_patrol
):
    """While a failing patrol's paid recovery turn runs, a worker's push answers 409 and
    arms no tick, records no pull-forward and marks nothing."""
    loop = await _armed(svc)
    svc._cancel_timer(loop.id)
    await _paid_cycle_delivered(svc, loop)
    delays: list[float] = []
    svc._arm_timer = lambda lp, delay=None, **_kw: delays.append(delay)  # type: ignore[method-assign]

    pushes = [
        (await svc.fire_now(loop.id, defer_if_firing=True, delay=5.0))[1:] for _ in range(100)
    ]

    assert pushes == [("loop is backing off after failed cycles", 409)] * 100
    assert delays == []
    assert loop.id not in svc._pushed_ticks and loop.id not in svc._pulled_forward
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_no_report_tick_runs_into_the_paid_recovery_turn_or_after_it_dies(
    svc, ledger_patrol, monkeypatch
):
    """With real timers: a report filed while the paid recovery turn is alive runs no
    tick, so no wake is steered into that turn and none is left to start a turn once it
    dies. The dashboard steers a wake fired at a busy slot into its running turn, and a
    turn that dies re-queues an unconsumed steer as a turn of its own, past the back-off.
    Waits longer than the push window never end here; shorter ones end at once."""
    from kiro_crew.autonudge_service import subject_reads

    never = asyncio.Event()

    async def nap(secs: float, _due: float = 0.0) -> None:
        if secs > 5.0:
            await never.wait()  # cancelled by the service's stop
        await asyncio.sleep(0)

    async def not_quiet(_loop) -> bool:
        return False  # every report moved the board

    monkeypatch.setattr(subject_reads, "_nap", nap)
    monkeypatch.setattr(svc, "_monitor_tick_is_quiet", not_quiet)
    turn = {"alive": False}
    started: list[str] = []
    steered: list[str] = []

    async def on_fire(lp, *_args, **_kwargs):
        if turn["alive"]:
            steered.append(lp.id)  # into the running turn, then re-queued when it dies
        else:
            started.append(lp.id)
            turn["alive"] = True
        return True

    await svc.start()
    loop = await svc.add(slot_key=SLOT, message="go", idle_secs=600)
    svc._cancel_timer(loop.id)
    svc._on_fire = on_fire
    svc._loops[loop.id].consecutive_failed_cycles = 5
    await svc._timer(svc._loops[loop.id], 0.0)  # deferred: its timer waits out the back-off
    svc._cancel_timer(loop.id)
    await svc._timer(svc._loops[loop.id], 0.0)  # paid: the recovery turn starts and stays alive
    assert started == [loop.id] and turn["alive"] is True

    for _report in range(100):
        await svc.fire_now(loop.id, defer_if_firing=True, delay=5.0)
    armed = svc._timers.get(loop.id)
    if armed is not None:
        await asyncio.wait_for(armed, timeout=30)  # a report tick, if one was armed
    assert steered == []

    await _fail(svc, loop)  # the recovery turn dies: six in a row
    turn["alive"] = False
    svc.notify_turn_complete(SLOT)
    await svc._timer(svc._loops[loop.id], 0.0)  # the next try pays the new count's deferral
    assert started == [loop.id] and steered == []
    assert svc._loops[loop.id].next_due_ts > 0
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_after_a_landed_recovery_turn_the_next_tick_reads_the_reports(
    svc, _nosleep, ledger_patrol
):
    """Reports refused during the paid recovery turn are not lost: once that turn lands,
    the loop re-arms one interval out and that tick fires a cycle, which reads the
    board. The bound is one interval of delay for those reports."""
    loop = await _armed(svc)
    svc._cancel_timer(loop.id)
    fired = await _paid_cycle_delivered(svc, loop)
    delays: list[float] = []
    svc._arm_timer = lambda lp, delay=None, **_kw: delays.append(delay)  # type: ignore[method-assign]
    pushes = [
        (await svc.fire_now(loop.id, defer_if_firing=True, delay=5.0))[1:] for _ in range(100)
    ]
    assert pushes == [("loop is backing off after failed cycles", 409)] * 100

    svc.notify_cycle_landed(SLOT)  # the recovery turn landed
    svc.notify_turn_complete(SLOT)
    assert delays == [pytest.approx(600, abs=1)]  # one interval
    await _tick(svc, loop)  # that tick

    assert len(fired) == 2 and loop.id not in svc._ledger_backoff_paid
    await _stop_and_drain(svc)


async def _charge_spent_limit(svc: AutoNudgeService, loop: NudgeLoop) -> None:
    await svc.notify_cycle_failed(
        loop.slot_key,
        loop_id=loop.id,
        expected_generation=svc._loops[loop.id].config_generation,
        spent_limit=True,
    )


@pytest.mark.asyncio
async def test_the_charge_is_written_before_the_live_loop_carries_it(svc, _nosleep):
    """While the write is in flight, the live count is still the old one and the
    payload already holds the charge: a tick reading the loop without the lock
    cannot see a charge the store has not taken."""
    loop = await _armed(svc)
    live = svc._loops[loop.id]
    seen: list[tuple[int, int]] = []
    real = svc._write_monitor_snapshot_locked

    async def _watching(payload=None, **kwargs):
        row = next(r for r in payload["loops"] if r["id"] == loop.id)
        seen.append((live.consecutive_failed_cycles, row["consecutive_failed_cycles"]))
        await real(payload, **kwargs)

    svc._write_monitor_snapshot_locked = _watching  # type: ignore[method-assign]

    await _charge_spent_limit(svc, loop)

    assert seen == [(0, 5)], "live count 0 while the store write carries the charge"
    assert live.consecutive_failed_cycles == 5
    stored = json.loads((svc._base_dir / "autonudge.json").read_text())
    row = next(r for r in stored["loops"] if r["id"] == loop.id)
    assert row["consecutive_failed_cycles"] == 5
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_a_refused_spent_limit_charge_never_stands_the_loop_down(svc, _nosleep):
    """The store refused the charge, so the loop never stops on it: the live count
    stays where the store has it, the next tick fires, and no ``expired`` goes out."""
    fired: list[NudgeLoop] = []

    async def on_fire(loop, *_args, **_kwargs):
        fired.append(loop)
        return True

    events: list[tuple[str, str]] = []
    svc.subscribe(lambda ev, lp: events.append((ev, lp.id if lp else "")))
    loop = await _armed(svc)
    svc._on_fire = on_fire

    class _WriteBoom(RuntimeError):
        pass

    real = svc._write_monitor_snapshot_locked

    async def _boom(payload=None, **_kwargs):
        raise _WriteBoom

    svc._write_monitor_snapshot_locked = _boom  # type: ignore[method-assign]
    with pytest.raises(_WriteBoom):
        await _charge_spent_limit(svc, loop)
    svc._write_monitor_snapshot_locked = real  # type: ignore[method-assign]

    assert svc._loops[loop.id].consecutive_failed_cycles == 0
    svc._cancel_timer(loop.id)
    await svc._timer(svc._loops[loop.id])

    assert len(fired) == 1, "the loop keeps firing on a charge the store refused"
    assert svc._loops[loop.id].active is True
    assert ("expired", loop.id) not in events
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_a_streak_cleared_during_the_charge_write_stays_cleared(svc, _nosleep):
    """``notify_cycle_landed`` takes no lock, so it can clear the streak while the
    charge is being written; the landed turn is newer evidence, so the charge
    does not overwrite the clear when it publishes."""
    loop = await _armed(svc)
    await _fail(svc, loop)
    live = svc._loops[loop.id]
    assert live.consecutive_failed_cycles == 1
    real = svc._write_monitor_snapshot_locked

    async def _turn_lands_mid_write(payload=None, **kwargs):
        await real(payload, **kwargs)
        svc.notify_cycle_landed(SLOT)

    svc._write_monitor_snapshot_locked = _turn_lands_mid_write  # type: ignore[method-assign]

    await _charge_spent_limit(svc, loop)

    assert live.consecutive_failed_cycles == 0
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_the_stop_rechecks_the_streak_under_the_lock(svc, _nosleep):
    """The tick reads the streak without the lock. When it has fallen below the
    threshold by the time the stop takes the lock, the stop is not applied, no
    ``expired`` goes out, and the cycle fires as it would have on a later read."""
    fired: list[NudgeLoop] = []

    async def on_fire(loop, *_args, **_kwargs):
        fired.append(loop)
        return True

    events: list[tuple[str, str]] = []
    svc.subscribe(lambda ev, lp: events.append((ev, lp.id if lp else "")))
    loop = await _armed(svc)
    svc._on_fire = on_fire
    live = svc._loops[loop.id]
    live.consecutive_failed_cycles = 5
    real_update = svc.update

    async def _landed_first(loop_id, **changes):
        # What a turn landing between the tick's read and the stop's lock does.
        svc.notify_cycle_landed(SLOT)
        return await real_update(loop_id, **changes)

    svc.update = _landed_first  # type: ignore[method-assign]
    svc._cancel_timer(loop.id)
    await svc._timer(live)
    svc.update = real_update  # type: ignore[method-assign]

    assert live.active is True
    assert live.stopped_reason == ""
    assert ("expired", loop.id) not in events
    assert len(fired) == 1
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_a_stop_maintenance_refused_ends_the_tick_without_a_notice(svc, _nosleep):
    """A maintenance quiesce refuses the stop's mutation, so no stop committed: the
    tick ends with no ``expired`` (which the notifier would word as a cycle cap the
    loop never reached) and fires no turn, and the loop is left as it was."""
    fired: list[NudgeLoop] = []

    async def on_fire(loop, *_args, **_kwargs):
        fired.append(loop)
        return True

    events: list[tuple[str, str]] = []
    svc.subscribe(lambda ev, lp: events.append((ev, lp.id if lp else "")))
    loop = await _armed(svc)
    svc._on_fire = on_fire
    live = svc._loops[loop.id]
    live.consecutive_failed_cycles = 5
    svc._maintenance_quiescing.add(loop.id)
    try:
        svc._cancel_timer(loop.id)
        await svc._timer(live)
    finally:
        svc._maintenance_quiescing.discard(loop.id)

    assert ("expired", loop.id) not in events, "a refused stop is not announced"
    assert fired == [], "a refused stop does not buy a cycle"
    assert live.active is True
    assert live.stopped_reason == ""
    await _stop_and_drain(svc)


@pytest.mark.asyncio
async def test_a_stop_a_pause_beat_to_the_lock_sends_no_notice(svc, _nosleep):
    """A pause that lands between the tick's read and the stop's lock keeps its own
    reason; the failure stop is not committed, so it sends no ``expired``."""
    events: list[tuple[str, str]] = []
    svc.subscribe(lambda ev, lp: events.append((ev, lp.id if lp else "")))
    loop = await _armed(svc)
    live = svc._loops[loop.id]
    live.consecutive_failed_cycles = 5
    real_update = svc.update

    async def _paused_first(loop_id, **changes):
        await real_update(loop_id, active=False)
        return await real_update(loop_id, **changes)

    svc.update = _paused_first  # type: ignore[method-assign]
    svc._cancel_timer(loop.id)
    await svc._timer(live)
    svc.update = real_update  # type: ignore[method-assign]

    assert (live.active, live.stopped_reason) == (False, "manual")
    assert ("expired", loop.id) not in events
    await _stop_and_drain(svc)
