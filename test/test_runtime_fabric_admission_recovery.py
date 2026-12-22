"""With the runtime fabric off, admission and recovery are main's; with it on, the fabric's.

One test per behaviour the switch gates here (the landing plan's rows 2, 4, 5, 6, 11, 12
and 13, and the broadcast and goal bounds): each off test fails on a build that gates
nothing. The fabric's own suites pin the on side (``runtime_fabric_on``); a test here
asks for it only where no such suite does.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from channel_turn_fakes import FakeSessions, RecordingRenderer
from channel_turns_helpers import _answer, _turns
from chat_test_helpers import _make_state
from session_control_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _agent_resolves,
    _enabled_fixture,
    _fresh_create_budget,
    _fresh_stop_windows,
    _key,
    _slot,
)
from test_channel_turn_resend import _KasScripted, _throttle
from test_session_broadcast import _patched, _Sends
from test_transient_resume import rung  # noqa: F401
from test_transient_resume import _die, _died_slot, _rows, _start_settled  # noqa: F401
from test_transient_resume import _state as _chat_state

from kiro_crew import cpu_lane
from kiro_crew import fabric_session_create as session_create_fabric
from kiro_crew import session_ledger, start_pause
from kiro_crew import work_ledger as wl
from kiro_crew.agent_budget import AGENT_BUDGET
from kiro_crew.config.loader import _invalidate_config_cache
from kiro_crew.dashboard import create_rate_limit as rl
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard import setup_failure_report, worker_recovery
from kiro_crew.dashboard.chat_turn import recovery
from kiro_crew.start_priority import StartPriority
from kiro_crew.testing.wait import default_timeout
from kiro_crew.validation_parts import input_bounds


@pytest.fixture(autouse=True)
def _home(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    _invalidate_config_cache()
    yield
    _invalidate_config_cache()


def _store(tmp_path: Path, document: dict) -> None:
    home = tmp_path / "home"
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.json").write_text(json.dumps(document), encoding="utf-8")
    _invalidate_config_cache()


# ── row 2: the agent budget, and its callers' off paths ────────────────────────


def test_off_a_chat_turns_throttle_reaches_no_budget(monkeypatch):
    """Main reports a throttle to the adaptive controller only; no budget hears it,
    and the fabric's half of the retry is never loaded."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    import sys

    from kiro_crew.taskq import dependency

    heard: list[Any] = []
    monkeypatch.setattr(AGENT_BUDGET, "note_throttle", lambda **kw: heard.append(kw))
    signal = SimpleNamespace(
        retry_at=None, dependency_scope="scope", terminal=False, kind=dependency.KIND_RATE_LIMITED
    )
    monkeypatch.setattr(dependency, "classify_exception", lambda exc: signal)
    monkeypatch.delitem(sys.modules, "kiro_crew.dashboard.chat_recovery_fabric", raising=False)
    recovery._shared_dependency_delay(RuntimeError("429"), 1.0, slot_key="chat-1")
    assert heard == [] and not AGENT_BUDGET.enabled
    assert "kiro_crew.dashboard.chat_recovery_fabric" not in sys.modules


def test_off_every_message_build_reads_resources_fresh(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    from kiro_crew import resource_status
    from kiro_crew.context_assembly import turn

    readings: list[object] = []
    monkeypatch.setattr(resource_status, "probe", lambda: readings.append(object()) or readings[-1])
    for _ in range(2):
        turn.rail_parts(
            project=None,
            context_groups=None,
            board_tags=None,
            minimal_context=False,
            folder_path=None,
            session_key=None,
            agent=None,
            request_prefix_context=None,
        )
    assert len(readings) == 2


# ── row 4: the learned throttle cap ────────────────────────────────────────────


def test_off_the_learned_cap_is_off_whatever_is_stored(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    from kiro_crew.learned_throttle_cap import enabled_now

    _store(tmp_path, {"agent": {}})
    assert enabled_now() is False


@pytest.mark.usefixtures("runtime_fabric_on")
def test_on_the_learned_cap_is_on():
    from kiro_crew.learned_throttle_cap import enabled_now

    assert enabled_now() is True


# ── row 5: recovery ────────────────────────────────────────────────────────────


def _bound_turn(**kw: Any) -> Any:
    bound = worker_recovery.is_bound("chat-w")  # as ``read_bound`` leaves it
    slot = SimpleNamespace(key="chat-w")
    return SimpleNamespace(session_key="chat-w", slot=slot, worker_bound=bound, **kw)


def test_off_a_bound_workers_dead_turn_rings_the_bell(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    monkeypatch.setattr(worker_recovery, "is_bound", lambda _key: True)
    assert worker_recovery.auto_resume_on() is False
    assert (
        worker_recovery.takes_dead_turn(_bound_turn(client=object()), "chat_stopped_error") is False
    )
    assert (
        worker_recovery.retries_start(_bound_turn(died_notice="chat_stopped_error"), "x") is False
    )


def test_off_a_bound_workers_dead_turn_starts_no_recovery_in_a_loop(monkeypatch):
    """Inside the gateway's loop too: no recovery task, no report, the bell rings."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    monkeypatch.setattr(worker_recovery, "is_bound", lambda _key: True)
    turn = _bound_turn(client=object(), state=SimpleNamespace())

    async def die() -> bool:
        return worker_recovery.takes_dead_turn(turn, "chat_stopped_error")

    assert asyncio.run(die()) is False and not hasattr(turn.state, "_worker_recovery")


def test_off_an_unbound_chat_does_not_resume_itself_after_a_throttle(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    from kiro_crew.dashboard import transient_resume

    monkeypatch.setattr(worker_recovery, "is_bound", lambda _key: False)
    turn = _bound_turn(client=object(), ended_on_transient=transient_resume.THROTTLE)
    turn.slot = SimpleNamespace(key="chat-1", messages=[], _app=None)
    turn.state = SimpleNamespace()

    async def die() -> bool:
        return worker_recovery.takes_dead_turn(turn, "chat_stopped_error")

    assert asyncio.run(die()) is False and turn.slot.messages == []
    assert not hasattr(turn.state, "_worker_recovery")


def test_off_a_bound_workers_throttle_wait_stays_in_the_turn(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    monkeypatch.setattr(worker_recovery, "is_bound", lambda _key: True)
    turn = _bound_turn(state=SimpleNamespace())
    assert asyncio.run(worker_recovery.hold_instead_of_sleep(turn, 1.0)) is False
    assert not hasattr(turn.state, "_worker_recovery")


def test_off_a_gateway_start_resumes_reports_and_restarts_nothing(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    from kiro_crew.dashboard import chat_resume_all, work_dispatch_batch

    ran: list[str] = []

    def _note(name: str) -> Any:
        async def _ran(*_a: Any, **_k: Any) -> int:
            ran.append(name)
            return 0

        return _ran

    monkeypatch.setattr(chat_resume_all, "_memory_preparation_settled", _note("prepare"))
    monkeypatch.setattr(chat_resume_all, "collect_interrupted_idle", lambda *_a, **_k: [])
    monkeypatch.setattr(worker_recovery, "report_orphans", _note("orphans"))
    monkeypatch.setattr(work_dispatch_batch, "restart_unstarted", _note("unstarted"))
    state = SimpleNamespace(_slots={}, _background_tasks=set())
    asyncio.run(_start_settled(state))
    # No on run marked this home: nothing runs, not even the memory wait.
    assert ran == [] and not hasattr(state, "_worker_recovery")


def test_off_a_failed_worker_start_files_no_report(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    filed: list[Any] = []

    async def _record(*args: Any) -> str:
        filed.append(args)
        return ""

    monkeypatch.setattr(setup_failure_report, "record_setup_failure", _record)
    turn = _bound_turn(client=None, state=object(), died_notice="chat_stopped_error")

    async def fail() -> None:
        await setup_failure_report.note_turn_failure(turn, "boom")
        await asyncio.sleep(0)

    asyncio.run(fail())
    assert filed == []


def test_off_a_channel_turn_is_not_resent_after_a_throttle(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    from kiro_crew import llm_helpers as be

    for name in ("throttle_retry_delay", "transient_retry_delay"):
        monkeypatch.setattr(be, name, lambda _n: 0.0)
    first = _KasScripted([_throttle()], transient=True)
    _answer(_turns(FakeSessions(first)), renderer=RecordingRenderer())
    assert len(first.prompts) == 1 and first.drops == 0


# ── row 6: workflow transient retries ──────────────────────────────────────────


def test_off_a_workflow_step_keeps_mains_transient_budget(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    from kiro_crew.llm_helpers_parts import backend_errors

    assert backend_errors.wide_fanout_transient_retries() == backend_errors._TRANSIENT_RETRIES == 3


@pytest.mark.usefixtures("runtime_fabric_on")
def test_on_a_workflow_step_takes_the_wide_budget():
    from kiro_crew.llm_helpers_parts import backend_errors

    assert backend_errors.wide_fanout_transient_retries() == 10


# ── row 11: start pacing and the person-first lane ─────────────────────────────


async def _served_order() -> list[str]:
    sem = cpu_lane.PriorityCountingSemaphore(1)
    await sem.acquire()
    order: list[str] = []

    async def waiter(name: str, priority: StartPriority) -> None:
        cpu_lane.PRIORITY.set(priority)
        await sem.acquire()
        order.append(name)
        sem.release()

    tasks = [asyncio.ensure_future(waiter("background", StartPriority.BACKGROUND))]
    await asyncio.sleep(0)
    tasks.append(asyncio.ensure_future(waiter("person", StartPriority.FOREGROUND)))
    await asyncio.sleep(0)
    sem.release()
    await asyncio.wait_for(asyncio.gather(*tasks), default_timeout())
    return order


def test_off_the_build_lanes_serve_first_come_first_served(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    assert asyncio.run(_served_order()) == ["background", "person"]


@pytest.mark.usefixtures("runtime_fabric_on")
def test_on_a_persons_build_is_served_first():
    assert asyncio.run(_served_order()) == ["person", "background"]


def test_off_every_turn_build_embeds_at_the_persons_priority(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    from kiro_crew.embeddings_settings import PRIORITY_INTERACTIVE

    cpu_lane.PRIORITY.set(StartPriority.BACKGROUND)
    assert cpu_lane.embed_priority() == PRIORITY_INTERACTIVE


def test_off_paging_pauses_no_start(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    start_pause.reset_for_tests()
    try:
        start_pause.note_paging()
        assert start_pause._state["until"] == 0.0 and not start_pause.paused()
    finally:
        start_pause.reset_for_tests()


# ── row 12: the session create rate ────────────────────────────────────────────


def _lead(state, monkeypatch):
    caller = _slot(state, "chat-lead")
    caller.agent = "researcher"
    _agent_resolves(monkeypatch, "default")
    return caller


def test_off_the_window_ignores_the_rate_setting(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    _store(tmp_path, {"dashboard": {"session_create_rate": 0}})
    assert all(rl.allow_create(rl.SESSION_CREATE, "c") for _ in range(20))
    assert not rl.allow_create(rl.SESSION_CREATE, "c")


def test_off_a_create_past_the_window_is_refused_and_a_ledger_dispatch_counts(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")

    async def never(*_a, **_k):
        raise AssertionError("a create waited on the window with the runtime fabric off")

    monkeypatch.setattr(rl, "wait_for_create", never)
    state = _make_state(tmp_path)
    lead = _lead(state, monkeypatch)
    conductor = session_ledger.ledger_key(lead.key)
    wl.ensure_conductor(conductor)
    items = [
        wl.apply_conductor_action(
            conductor, "create", title=f"w{i}", acceptance={"kind": "human_approval"}
        )["item"].item_id
        for i in range(rl.MAX_SESSION_CREATES_PER_WINDOW + 1)
    ]

    async def dispatch() -> list[Any]:
        out: list[Any] = []
        for item in items:
            try:
                await sc.create_session(state, caller_session_key=_key(lead), ledger_item_id=item)
                out.append("created")
            except sc.SessionControlError as exc:
                out.append(exc.code)
        try:
            await sc.create_session(state, caller_session_key=_key(lead), dry_run=True)
        except sc.SessionControlError as exc:
            out.append(f"dry:{exc.code}")
        return out

    got = asyncio.run(dispatch())
    assert got == ["created"] * rl.MAX_SESSION_CREATES_PER_WINDOW + [
        "create_rate_limited",
        "dry:create_rate_limited",
    ]
    assert session_create_fabric._LEDGER_EXEMPT_USED == {}


# ── row 13: a workflow's default width ─────────────────────────────────────────


def test_off_a_run_with_no_concurrency_has_mains_pool_and_no_lane(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    from kiro_crew.workflows import service as service_mod
    from kiro_crew.workflows.service import WorkflowService

    pooled: dict = {}
    admitted: dict = {}

    def _pool(*_args, **kwargs):
        pooled.update(kwargs)
        return (lambda *_a, **_k: None), None

    def _admit(agent_fn, *_args, **kwargs):
        admitted.update(kwargs)
        return agent_fn

    monkeypatch.setattr(service_mod, "build_pooled_agent_fn", _pool)
    monkeypatch.setattr(service_mod, "admitted_agent_fn", _admit)
    monkeypatch.setattr(AGENT_BUDGET, "limit", lambda: 7)
    svc = WorkflowService(sessions=SimpleNamespace(), persist=False, pool_agents=True)
    svc._task_admission = SimpleNamespace(in_memory=lambda: svc._task_admission)
    scope = SimpleNamespace(
        execution_context=None, memory_mode="persistent", validate=None, origin="dashboard:x"
    )
    svc._runner("run-w", memory_scope=scope, session_key="dashboard:x", default_agent=None)
    assert (pooled["max_workers"], pooled["max_starting"]) == (4, 2)
    assert admitted["width"] is None


def test_off_a_parallel_call_has_no_entry_bound(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    from kiro_crew.workflows import runner

    runner._refuse_oversized_fanout("parallel", runner.MAX_FANOUT_ENTRIES + 1)


# ── the broadcast audience and the goal concurrency bounds ─────────────────────


def test_off_the_broadcast_bound_is_mains_and_on_the_fabrics(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    assert input_bounds.max_broadcast_targets() == input_bounds.MAX_BROADCAST_TARGETS == 50
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    assert input_bounds.max_broadcast_targets() == input_bounds.FABRIC_MAX_BROADCAST_TARGETS == 256


def test_off_the_fifty_first_target_is_refused_whole_naming_mains_bound(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    sends = _Sends()
    with pytest.raises(sc.SessionControlError) as exc:
        _patched(state, caller, sends, targets=[f"chat-{i}" for i in range(51)])
    assert exc.value.code == "too_many_targets" and "at most 50 sessions" in str(exc.value)
    assert sends.calls == []


@pytest.mark.usefixtures("runtime_fabric_on")
def test_on_a_broadcast_takes_the_fabrics_bound(tmp_path):
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    sends = _Sends()
    out = _patched(state, caller, sends, targets=[f"chat-{i}" for i in range(51)])
    assert out["requested"] == 51
    with pytest.raises(sc.SessionControlError) as exc:
        _patched(state, caller, _Sends(), targets=[f"chat-{i}" for i in range(257)])
    assert "at most 256 sessions" in str(exc.value)


def test_off_a_goal_cap_past_mains_bound_is_refused_whole(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    conductor = "chat-goal"
    wl.ensure_conductor(conductor, goal="g")
    before = wl.read_conductor(conductor)
    with pytest.raises(wl.WorkLedgerError) as exc:
        wl.apply_conductor_action(conductor, "goal", goal="g2", concurrency_cap=33)
    assert "between 1 and 32" in str(exc.value)
    after = wl.read_conductor(conductor)
    assert (after.goal, after.concurrency_cap) == (before.goal, before.concurrency_cap) == ("g", 32)


@pytest.mark.usefixtures("runtime_fabric_on")
def test_on_a_goal_cap_takes_the_fabrics_bound():
    conductor = "chat-goal"
    wl.ensure_conductor(conductor, goal="g")
    assert wl.read_conductor(conductor).concurrency_cap == 256
    wl.apply_conductor_action(conductor, "goal", goal="g", concurrency_cap=1000)
    assert wl.read_conductor(conductor).concurrency_cap == 1000


def test_off_a_background_build_takes_its_place_at_once_and_counts_nothing(monkeypatch):
    """``executors`` asks for a background place before each admission (Part D's file)."""

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")

    async def run() -> int:
        cpu_lane.PRIORITY.set(StartPriority.BACKGROUND)
        cpu_lane._MARKED.set(True)
        gate = cpu_lane._background_gate()
        gate.people = 1  # even with a person counted, nothing is held
        leave = await asyncio.wait_for(cpu_lane.background_place(), default_timeout())
        held = gate.running
        leave()
        return held

    assert asyncio.run(run()) == 0


def test_off_an_admission_slot_holds_nothing_unheld(monkeypatch):
    """``executors._AdmissionSlot`` marks its holder with ``hold_unheld``: off, no mark."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    assert cpu_lane.hold_unheld() is None
    assert cpu_lane._UNHELD.get() is False
    cpu_lane.end_unheld(None)


# ── a pre-warm past its permits (``dashboard/chat_turn/eager_spawn.py``) ────────


async def _third_prewarm(monkeypatch, *, fabric: bool) -> tuple[list[str], int]:
    """Two pre-warms hold both permits; what a third does."""
    from unittest.mock import patch

    from eager_spawn_helpers import _bindings, _cfg
    from test_eager_spawn_shared_runtime import _sessions, _slots

    from kiro_crew.dashboard import chat_eager_spawn_fabric, chat_runner
    from kiro_crew.dashboard.chat_runner import _eager_spawn
    from kiro_crew.start_priority import PrioritySemaphore
    from kiro_crew.testing.wait import async_wait_until

    monkeypatch.setattr(chat_runner, "_EAGER_SPAWN_DEBOUNCE_SECS", 0)
    if fabric:
        sem: Any = PrioritySemaphore(chat_runner._EAGER_SPAWN_MAX_CONCURRENT)
        monkeypatch.setattr(chat_eager_spawn_fabric, "_SEM", sem)
    else:  # main's permit object: a plain asyncio.Semaphore
        sem = asyncio.Semaphore(chat_runner._EAGER_SPAWN_MAX_CONCURRENT)
        monkeypatch.setattr(chat_runner, "_eager_spawn_sem", sem)
    gate = asyncio.Event()
    sessions = _sessions(gate)
    pairs = _slots(3, sessions)
    with (
        patch.object(chat_runner.KiroCrewConfig, "load", _cfg(True)),
        patch.object(chat_runner, "resolve_agent_bindings", return_value=_bindings()),
        patch.object(chat_runner, "_prewarm_allowance", lambda: 10),
        patch.object(chat_runner, "_prewarm_start_allowance", lambda: 10),
    ):
        first = [asyncio.create_task(_eager_spawn(state, slot)) for slot, state in pairs[:2]]
        await async_wait_until(lambda: len(sessions.started) == 2)
        third = asyncio.create_task(_eager_spawn(pairs[2][1], pairs[2][0]))
        await async_wait_until(lambda: third.done() or getattr(sem, "queued", 0) == 1)
        queued = getattr(sem, "queued", 0)
        gate.set()
        await asyncio.wait_for(asyncio.gather(*first, third), default_timeout())
    return sorted(sessions.started), queued


def test_off_a_prewarm_past_both_permits_is_skipped_and_starts_nothing(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    started, queued = asyncio.run(_third_prewarm(monkeypatch, fabric=False))
    assert queued == 0 and started == ["dashboard:t0", "dashboard:t1"]


@pytest.mark.usefixtures("runtime_fabric_on")
def test_on_a_prewarm_past_both_permits_waits_its_turn(monkeypatch):
    started, queued = asyncio.run(_third_prewarm(monkeypatch, fabric=True))
    assert queued == 1 and started == ["dashboard:t0", "dashboard:t1", "dashboard:t2"]


# ── ``/api/spawn/adaptive`` ────────────────────────────────────────────────────


def _adaptive_body() -> dict:
    from unittest.mock import patch

    from kiro_crew.dashboard.handlers import spawn_resume

    with (
        patch("kiro_crew.resource_status.adaptive_state", return_value=None),
        patch("kiro_crew.adaptive.controller.current", return_value=None),
    ):
        response = asyncio.run(spawn_resume.api_spawn_adaptive(None))  # type: ignore[arg-type]
    return json.loads(response.text)


def test_off_the_adaptive_route_answers_mains_body(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    assert set(_adaptive_body()) == {"adaptive", "throttle"}


@pytest.mark.usefixtures("runtime_fabric_on")
def test_on_the_adaptive_route_carries_the_budget():
    assert _adaptive_body()["budget"]["enabled"] is True


def test_off_a_runs_pool_is_mains_no_spare_nothing_ahead_and_mains_reset(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    from kiro_crew.workflows import agent_pool

    _fn, pool = agent_pool.build_pooled_agent_fn(object(), run_id="r", max_workers=16)
    assert (pool._default._prepare_ahead, pool._default._spare) == (False, 0)
    assert pool._default._factory()._fabric is False  # reset: main's ``new_conversation()``


# ── what an on run left, at an off start (``worker_recovery.resume_after_start``) ─


def _on_death(state: Any, slot: Any, monkeypatch) -> None:
    """The chat's turn dies with the fabric on: the real path writes its pending row."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    _die(state, slot)
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    # A restart: what the run held in memory is gone; only the transcript stays.
    del state._worker_recovery
    state._background_tasks = set()


def _home_bytes() -> dict[str, bytes]:
    from kiro_crew.config.paths import config_dir

    home = config_dir()
    home.mkdir(parents=True, exist_ok=True)
    return {p.relative_to(home).as_posix(): p.read_bytes() for p in home.rglob("*") if p.is_file()}


def test_off_a_start_reads_and_writes_nothing_with_on_run_pending_rows(
    rung, monkeypatch  # noqa: F811
):
    """200 interrupted chats, 5 ending in an on run's pending resume: an off start loads
    no window, waits on no memory preparation, and changes no file and no row."""
    from kiro_crew.dashboard import chat_resume_all
    from kiro_crew.dashboard import state as state_mod
    from kiro_crew.dashboard import transient_resume as tr
    from kiro_crew.dashboard.state_parts.transcript_rows import is_turn_interrupted

    slots = [_died_slot(f"chat-{i}") for i in range(200)]
    state = _chat_state(*slots)
    for slot in slots[:5]:
        _on_death(state, slot, monkeypatch)
    assert all(tr._pending_row(slot.messages) is not None for slot in slots[:5])
    asked: list[str] = []

    async def load(_slot: Any) -> None:
        asked.append("window")

    async def settled(_state: Any) -> None:
        asked.append("memory wait")

    monkeypatch.setattr(state_mod, "load_window_off_loop", load)
    monkeypatch.setattr(chat_resume_all, "_memory_preparation_settled", settled)
    from kiro_crew.config.paths import config_dir

    # A file an off start could take as "an on run was here" is read by nothing.
    (config_dir() / "logs").mkdir(parents=True, exist_ok=True)
    (config_dir() / "logs" / "runtime-fabric-ran").touch()
    rows, files = [list(slot.messages) for slot in slots], _home_bytes()
    asyncio.run(_start_settled(state))
    assert asked == [] and rung == [] and not hasattr(state, "_worker_recovery")
    assert [slot.messages for slot in slots] == rows and _home_bytes() == files
    for slot in slots[:5]:  # as main's own in-turn "retrying" row reads after a crash
        assert is_turn_interrupted(slot.messages) and tr._pending_row(slot.messages)


# ── a recovery-written wake_at off, at the read (``work_ledger_rules.quiet_since``) ──


def _due() -> Any:
    from datetime import datetime, timedelta, timezone

    from kiro_crew.work_ledger_records import DEFAULT_STALE_WINDOW_SECS

    return datetime.now(timezone.utc) + timedelta(seconds=DEFAULT_STALE_WINDOW_SECS + 60)


def _reported(summary: str, *, recovery: bool) -> Any:
    from work_ledger_helpers import CONDUCTOR, WORKER, _new_item

    item_id = _new_item()
    wl.apply_conductor_action(CONDUCTOR, "bind", item_id=item_id, worker_session_key=WORKER)
    wake = worker_recovery._iso_in(21600)
    if recovery:
        wl.apply_recovery_report(CONDUCTOR, item_id, summary=summary, wake_at=wake)
    else:
        wl.apply_worker_report(CONDUCTOR, item_id, status="progress", summary=summary, wake_at=wake)
    return wl.read_work_item(CONDUCTOR, item_id)


@pytest.mark.parametrize(
    "summary",
    [f"{worker_recovery.TRACE_PREFIX} 1/6: the agent process stopped", "SIGN_IN"],
    ids=["resume-trace", "sign-in-wait"],
)
def test_a_recovery_wake_at_holds_the_stale_flag_off_as_on_main_and_on(summary, monkeypatch):
    from kiro_crew.dashboard.worker_recovery import RECOVERY_SIGN_IN_WAIT
    from kiro_crew.work_ledger_records import WorkItem
    from kiro_crew.work_ledger_rules import is_stale

    item = _reported(RECOVERY_SIGN_IN_WAIT if summary == "SIGN_IN" else summary, recovery=True)
    assert item.wake_at is not None  # nothing written to clear it
    rebuilt = WorkItem.from_dict(item.to_dict())  # the record a rebuild writes back
    # Off, main honours every wake_at, whoever filed it (MAIN_BASE quiet_since).
    assert not is_stale(item, worker_running=False, now=_due())
    assert not is_stale(rebuilt, worker_running=False, now=_due())
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    assert not is_stale(item, worker_running=False, now=_due())


def test_off_a_workers_own_wake_at_holds_the_stale_flag_as_on_main():
    from kiro_crew.work_ledger_rules import is_stale

    words = "Building; the Auto-resume 1/6: note and Waiting for the Kiro sign-in quoted"
    item = _reported(words, recovery=False)
    assert not is_stale(item, worker_running=False, now=_due())


def test_every_summary_worker_recovery_files_with_a_wake_at_is_a_recovery_trace():
    """Inventory: every ``_trace`` call's summary is ``trace`` (the resume trace) or the
    sign-in wait, and ``trace`` is built from the owned prefix; a new one goes red."""
    import ast
    import inspect

    from kiro_crew.dashboard.worker_recovery import RECOVERY_SIGN_IN_WAIT, is_recovery_trace

    tree = ast.parse(inspect.getsource(worker_recovery))
    calls = [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.Call) and getattr(n.func, "attr", "") == "_trace"
    ]
    assert {ast.unparse(c.args[3]) for c in calls} == {"trace", "RECOVERY_SIGN_IN_WAIT"}
    built = [
        ast.unparse(n.value)
        for n in ast.walk(tree)
        if isinstance(n, ast.Assign) and [ast.unparse(x) for x in n.targets] == ["trace"]
    ]
    assert built == ["f'{TRACE_PREFIX} {attempt}/{cap}: {why}'"]
    assert is_recovery_trace(f"{worker_recovery.TRACE_PREFIX} 2/6: why")
    assert is_recovery_trace(RECOVERY_SIGN_IN_WAIT)
    writers = [
        n
        for n in ast.walk(tree)
        if getattr(getattr(n, "func", None), "attr", "") == "apply_recovery_report"
    ]
    assert len(writers) == 1  # inside ``_trace`` only


# ── the batch dispatch: the gateway decides (F1, F7) ──────────────────────────


def _dispatch_route(body: dict) -> Any:
    from aiohttp.test_utils import make_mocked_request

    from kiro_crew.dashboard.handlers import work_ledger_conductor as routes

    async def run() -> Any:
        request = make_mocked_request("POST", "/api/work-ledger/dispatch")
        request.json = lambda: asyncio.sleep(0, result=body)  # type: ignore[method-assign]
        return await routes.api_work_dispatch_batch(request)

    return asyncio.run(run())


def test_off_the_batch_route_is_not_found_and_creates_nothing(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    from aiohttp import web

    from kiro_crew.dashboard.handlers import work_ledger as ledger_routes

    async def never(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("the batch route read its caller with the runtime fabric off")

    monkeypatch.setattr(ledger_routes, "_caller_key", never)
    # Main has no such route: off the handler answers as a path the router does not hold.
    with pytest.raises(web.HTTPNotFound):
        _dispatch_route({"items": [{"name": "a"}], "title": "t"})


@pytest.mark.usefixtures("runtime_fabric_on")
def test_on_the_batch_route_goes_on_to_its_caller(monkeypatch):
    from aiohttp import web

    from kiro_crew.dashboard.handlers import work_ledger as ledger_routes

    async def refuse(*_a: Any, **_k: Any) -> Any:
        return None, web.json_response({"error": "who"}, status=403)

    monkeypatch.setattr(ledger_routes, "_caller_key", refuse)
    assert _dispatch_route({"items": [{"name": "a"}]}).status == 403


def _tool(reply: Any) -> str:
    from kiro_crew.dispatch_batch_tool_fabric import run_work_dispatch_batch

    def post(_route: str, _body: dict, **_k: Any) -> Any:
        if isinstance(reply, BaseException):
            raise reply
        return reply

    ctx = SimpleNamespace(client=SimpleNamespace(post=post), caller_key="chat-1")
    return run_work_dispatch_batch({"items": [{"name": "a"}], "title": "t"}, ctx)


def test_off_the_tool_relays_the_gateways_refusal_and_nothing_is_created():
    from kiro_crew.mcp_tools.dashboard_client import DashboardError

    # Off the gateway holds no batch route (main has none), so its answer is a not found.
    out = _tool(DashboardError({"error": "Not Found", "code": "not_found"}))
    assert out.startswith("Error: work_dispatch (batch) refused code=not_found")
    assert "Nothing was created" in out


def test_on_a_gateway_the_tools_own_process_reading_off_still_dispatches(monkeypatch):
    """Codex starts the tool's server with an allowlisted environment: the variable is
    unset there, and the batch still goes through on a gateway that runs the fabric."""
    monkeypatch.delenv("KIROCREW_RUNTIME_FABRIC", raising=False)
    out = _tool({"created": 1, "queued": 1, "not_created": []})
    assert not out.startswith("Error")


# ── the re-send: one builder decides for every site (F2) ──────────────────────


def test_off_no_channel_builder_gets_a_resend_rule(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    from kiro_crew.messaging.dispatch_recovery import turn_still_due

    sessions = SimpleNamespace(begin_turn=lambda _key: None)
    assert turn_still_due(sessions, "slack:C1:1", 0, 0) is None


@pytest.mark.usefixtures("runtime_fabric_on")
def test_on_every_channel_builder_gets_its_resend_rule():
    from kiro_crew.messaging.dispatch_recovery import turn_still_due

    assert callable(turn_still_due(SimpleNamespace(begin_turn=lambda _key: None), "k", 0, 0))


def test_every_still_due_a_turn_driver_gets_comes_from_turn_still_due():
    """The three sites (ChannelTurns, the Slack transport, Telegram) pass only what
    ``turn_still_due`` built, so its off answer is theirs."""
    import ast

    root = Path(__file__).resolve().parents[1] / "src" / "kiro_crew"
    found: dict[str, str] = {}
    for path in sorted(root.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        if "still_due" not in text:
            continue
        tree = ast.parse(text)
        names = {
            t.id: n.value
            for n in ast.walk(tree)
            if isinstance(n, ast.Assign)
            for t in n.targets
            if isinstance(t, ast.Name)
        }
        for node in ast.walk(tree):
            # The builders store it with setattr (TurnDriver declares no such field).
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "setattr"
                and len(node.args) == 3
                and isinstance(node.args[1], ast.Constant)
                and node.args[1].value == "still_due"
            ):
                value = node.args[2]
                if isinstance(value, ast.Name) and value.id in names:
                    value = names[value.id]
                found[path.relative_to(root).as_posix()] = ast.unparse(value)
            assert not (
                isinstance(node, ast.Attribute)
                and node.attr == "still_due"
                and isinstance(node.ctx, ast.Store)
            ), path
    assert set(found) == {
        "messaging/dispatch.py",
        "slack/transport_dispatch.py",
        "telegram/dispatch/turn_engine.py",
    }
    assert found["messaging/dispatch.py"] == "None if replaying else resend_due"
    assert all(
        v.startswith("turn_still_due(") for k, v in found.items() if k != "messaging/dispatch.py"
    )


# ── a claim does nothing main's does not (Q1) ─────────────────────────────────


def test_off_a_claim_probes_pauses_and_counts_nothing(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    from kiro_crew import claims_fabric

    def probe() -> bool:
        raise AssertionError("a claim probed its session with the runtime fabric off")

    async def run() -> Any:
        async with claims_fabric._budget_claim(
            "chat-1", StartPriority.BACKGROUND, cold_start=probe
        ) as p:
            return p, cpu_lane.PRIORITY.get(), claims_fabric._TAKEN.get(asyncio.current_task())

    assert asyncio.run(run()) == (StartPriority.BACKGROUND, StartPriority.BACKGROUND, None)
