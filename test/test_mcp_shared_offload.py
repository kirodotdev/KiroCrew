"""A shared Crew backend answers every caller while another caller's call still runs.

One backend process serves every session of the gateway, and its stdio loop ran one
call at a time: with 1000 workers every worker's report and brief
queued behind a conductor's board read, waited up to 1680 s, and ended "fetch
failed"; a batch ``work_dispatch`` holds ``kirocrew-dashboard`` for up to 300 s the
same way. A server that offloads (``run_mcp_stdio_loop(offload_calls=True)``) runs
each call whole on the loop's step pool (``mcp_shared_calls.OnStepPool``).
"""

from __future__ import annotations

import threading
from typing import Any

import pytest
from mcp_shared_helpers import _framing_undetected, _initialize, _LoopHarness  # noqa: F401

from kiro_crew import mcp_work, mcp_work_once
from kiro_crew.mcp_caller import CallerContext, build_caller_meta
from kiro_crew.mcp_shared_calls import DeferredTool, drive_deferred
from kiro_crew.mcp_shared_calls_fabric import OFFLOAD_STEP_WORKERS, OnStepPool
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

#: Offloading is the runtime fabric's; off, every call runs in turn on the one tool
#: thread, as on main (``test_runtime_fabric_mcp_loop_off``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

_CONDUCTORS = [f"dashboard:chat-{i}-conductor" for i in range(1, 5)]


def _call(req_id: int, tool: str, key: str, args: dict[str, Any]) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "method": "tools/call",
        "params": {
            "name": tool,
            "arguments": args,
            "_meta": build_caller_meta(CallerContext(session_key=key, from_gateway=True)),
        },
    }


def _text(result: Any) -> str:
    return str(((result or {}).get("content") or [{}])[0].get("text", ""))


def test_reports_and_briefs_go_through_while_four_conductors_reads_are_held(
    monkeypatch, runtime_fabric_on
):
    release = threading.Event()
    held = threading.Semaphore(0)

    def fake_get(path: str, session_key: str | None = None, **kw: Any) -> dict:
        if path.startswith("/api/work-ledger?"):
            # A conductor's board read the gateway has not answered yet.
            held.release()
            assert release.wait(FALLBACK_TIMEOUT_SECS), "release was never set"
            return {"summary": True, "items": [], "needs_you": [], "counts": {}}
        return {"brief": {"item_id": "it_00000001", "title": "t"}}

    def fake_post(path: str, body: Any = None, **kw: Any) -> dict:
        return {"status": (body or {}).get("status"), "item_id": "it_00000001"}

    monkeypatch.setattr(mcp_work, "_get", fake_get)
    monkeypatch.setattr(mcp_work, "_post", fake_post)
    harness = _LoopHarness(
        monkeypatch,
        mcp_work._call_tool,
        loop_kwargs={"offload_calls": True},
        server_name="kirocrew-work",
    )
    try:
        harness.send(_initialize(0))
        harness.wait_for(lambda: any(r[0] == 0 for r in harness.responses))
        for i, key in enumerate(_CONDUCTORS):
            harness.send(_call(1 + i, "work_ledger_read", key, {"summary": True}))
        for _ in _CONDUCTORS:
            assert held.acquire(
                timeout=FALLBACK_TIMEOUT_SECS
            ), "a conductor's read never reached the gateway"
        workers = range(100, 140)
        for n in workers:
            key = f"dashboard:chat-{n}-worker"
            tool, args = (
                ("work_report", {"status": "progress", "summary": f"s{n}"})
                if n % 2
                else ("work_brief", {})
            )
            harness.send(_call(n, tool, key, args))
        harness.wait_for(
            lambda: {r[0] for r in harness.responses} >= set(workers), timeout=FALLBACK_TIMEOUT_SECS
        )
        assert not {r[0] for r in harness.responses} & {1, 2, 3, 4}
        answers = {r[0]: r for r in harness.responses}
        assert all(answers[n][2] is None for n in workers)
        assert "Recorded. status=progress" in _text(answers[101][1])
        assert "it_00000001" in _text(answers[100][1])
    finally:
        release.set()
    harness.wait_for(
        lambda: {r[0] for r in harness.responses} >= {1, 2, 3, 4}, timeout=FALLBACK_TIMEOUT_SECS
    )
    harness.close()


class _TwoSteps(DeferredTool):
    """A call that is itself deferred (``accept_eval settle``): two steps."""

    def __init__(self) -> None:
        self.steps = 0
        self.settled: list[str] = []

    def due_at(self) -> float:
        return 0.0

    def step(self) -> str | None:
        self.steps += 1
        return "settled 3" if self.steps == 2 else None

    def on_settled(self, text: str) -> None:
        self.settled.append(text)


def test_a_deferred_call_carries_on_as_its_own_steps():
    inner = _TwoSteps()
    call = OnStepPool(lambda: inner)
    assert drive_deferred(call) == "settled 3"
    assert inner.steps == 2 and inner.settled == ["settled 3"]


def test_the_wrapper_hands_on_every_hook_a_call_can_define():
    hooks = {name for name, hook in vars(DeferredTool).items() if callable(hook)}
    assert {name for name in hooks if name[0] != "_"} <= set(vars(OnStepPool))


class _Write(DeferredTool):
    """A call whose own step writes (``artifact_revert``), held while it does."""

    def __init__(self) -> None:
        self.writing, self.go = threading.Event(), threading.Event()

    def due_at(self) -> float:
        return 0.0

    def step(self) -> str:
        self.writing.set()
        assert self.go.wait(FALLBACK_TIMEOUT_SECS), "go was never set"
        return "wrote"

    def committed(self) -> bool:
        return self.writing.is_set()


def test_a_call_cancelled_while_its_step_writes_is_answered_as_it_ran(monkeypatch):
    write = _Write()
    harness = _LoopHarness(
        monkeypatch,
        lambda name, args: write if name == "write" else name,
        loop_kwargs={"offload_calls": True},
    )
    try:
        harness.send(_call(1, "write", "dashboard:chat-1-w", {}))
        assert write.writing.wait(FALLBACK_TIMEOUT_SECS)
        cancel = {"method": "notifications/cancelled", "params": {"requestId": 1}}
        harness.send({"jsonrpc": "2.0", **cancel})
        # Another session's later call is answered once the loop has read the cancel.
        harness.send(_call(2, "other", "dashboard:chat-2-o", {}))
        assert harness.wait_for(lambda: any(r[0] == 2 for r in harness.responses))
        write.go.set()
        assert harness.wait_for(lambda: any(r[0] == 1 for r in harness.responses))
    finally:
        write.go.set()
        harness.close()
    assert [_text(r[1]) for r in harness.responses if r[0] == 1] == ["wrote"]


def test_a_call_not_run_yet_is_safe_to_retry_when_abandoned():
    ran: list[int] = []
    call = OnStepPool(lambda: ran.append(1) or "x")
    assert call.abandon() is None
    call.cancel()
    assert ran == []


#: Every shared Crew backend (``MANAGED_STUB_LEADER`` + ``MANAGED_STUB_FOLLOWERS``),
#: by the module whose ``run_mcp_server`` starts it.
_SHARED = {
    "kirocrew-core": "kiro_crew.mcp_core:run_mcp_core_server",
    "kirocrew-cron": "kiro_crew.mcp_cron",
    "kirocrew-guide": "kiro_crew.mcp_guide",
    "kirocrew-mate": "kiro_crew.mcp_mate",
    "kirocrew-panel": "kiro_crew.mcp_panel",
    "kirocrew-dashboard": "kiro_crew.mcp_dashboard",
    "kirocrew-work": "kiro_crew.mcp_work",
    "kirocrew-crew-log": "kiro_crew.mcp_crew_log",
    "kirocrew-debug": "kiro_crew.mcp_debug",
}


def test_the_table_names_every_shared_backend():
    from kiro_crew.config.integration_sections import MANAGED_STUB_FOLLOWERS, MANAGED_STUB_LEADER

    assert set(_SHARED) == {MANAGED_STUB_LEADER, *MANAGED_STUB_FOLLOWERS}


@pytest.mark.parametrize("server", sorted(_SHARED))
def test_every_shared_backend_runs_its_calls_off_the_tool_thread(monkeypatch, server):
    import importlib

    path, _, entry = _SHARED[server].partition(":")
    module = importlib.import_module(path)
    seen: dict[str, Any] = {}

    def fake_loop(name, version, list_tools, call_tool, **kw):
        seen.update(kw)

    monkeypatch.setattr(module, "run_mcp_stdio_loop", fake_loop)
    monkeypatch.setattr("kiro_crew.agent_ipc_client.redeem_server_pickup", lambda *a, **k: None)
    getattr(module, entry or "run_mcp_server")()
    assert seen.get("offload_calls") is True, server
    # Only core reports its calls in flight, as on main: a reporting backend is held to
    # the gateway's 900 s ceiling, the others to the hard one (about 3 hours).
    assert seen.get("reports_inflight", False) is (server == "kirocrew-core"), server


def test_dashboard_calls_go_through_while_four_conductors_batch_dispatch(
    monkeypatch, runtime_fabric_on
):
    """The batch ``work_dispatch`` waits on its route for up to 300 s; 40 other
    sessions' session_send and session_read_message still answer at once."""
    from kiro_crew import mcp_core, mcp_dashboard

    release = threading.Event()
    held = threading.Semaphore(0)

    def fake_get(path: str, session_key: str | None = None, **kw: Any) -> dict:
        return {"messages": [{"role": "assistant", "content": "hi"}], "target": "chat-5"}

    def fake_post(path: str, body: Any = None, **kw: Any) -> dict:
        if path == "/api/work-ledger/dispatch":
            held.release()
            assert release.wait(FALLBACK_TIMEOUT_SECS), "release was never set"
            return {"created": 1000, "batch_id": "b_1", "starting": 1000}
        return {"started": True, "target": "chat-5"}

    monkeypatch.setattr(mcp_core, "_get", fake_get)
    monkeypatch.setattr(mcp_core, "_post", fake_post)
    harness = _LoopHarness(
        monkeypatch,
        mcp_dashboard._call_tool,
        loop_kwargs={"offload_calls": True},
        server_name="kirocrew-dashboard",
    )
    batch = {
        "title": "w {{n}}",
        "acceptance": {"kind": "human_approval"},
        "agent": "kirocrew-worker",
        "seed": "do {{n}}",
        "items": [{"n": str(i)} for i in range(1000)],
    }
    try:
        harness.send(_initialize(0))
        harness.wait_for(lambda: any(r[0] == 0 for r in harness.responses))
        for i, key in enumerate(_CONDUCTORS):
            harness.send(_call(1 + i, "work_dispatch", key, batch))
        for _ in _CONDUCTORS:
            assert held.acquire(timeout=FALLBACK_TIMEOUT_SECS), "a batch never reached the gateway"
        others = range(100, 140)
        for n in others:
            key = f"dashboard:chat-{n}-other"
            tool, args = (
                ("session_send", {"target": "chat-5", "message": "hi"})
                if n % 2
                else ("session_read_message", {"target": "chat-5"})
            )
            harness.send(_call(n, tool, key, args))
        harness.wait_for(
            lambda: {r[0] for r in harness.responses} >= set(others), timeout=FALLBACK_TIMEOUT_SECS
        )
        assert not {r[0] for r in harness.responses} & {1, 2, 3, 4}
        answers = {r[0]: r for r in harness.responses}
        assert all(answers[n][2] is None for n in others)
        assert "Delivered" in _text(answers[101][1])
    finally:
        release.set()
    harness.wait_for(
        lambda: {r[0] for r in harness.responses} >= {1, 2, 3, 4}, timeout=FALLBACK_TIMEOUT_SECS
    )
    assert all("Created 1000" in _text(r[1]) for r in harness.responses if r[0] in (1, 2, 3, 4))
    harness.close()


def test_a_short_call_waits_only_when_every_pool_thread_holds_a_long_one(monkeypatch):
    """Past ``OFFLOAD_STEP_WORKERS`` long calls at once, a short call waits for the
    first of them to end, and nothing is answered busy."""
    from kiro_crew import mcp_shared_dispatch_fabric

    release = threading.Event()
    held = threading.Semaphore(0)
    pools: list[Any] = []

    class _Counted(mcp_shared_dispatch_fabric.RankedStepPool):
        submitted = 0

        def submit(self, *args: Any, **kwargs: Any) -> Any:
            future = super().submit(*args, **kwargs)
            pools[:] = [self]
            self.submitted += 1  # on the dispatch loop's one thread
            return future

    monkeypatch.setattr(mcp_shared_dispatch_fabric, "RankedStepPool", _Counted)

    def call_tool(name: str, args: dict) -> str:
        if name == "slow":
            held.release()
            assert release.wait(FALLBACK_TIMEOUT_SECS), "release was never set"
        return f"done:{name}"

    harness = _LoopHarness(monkeypatch, call_tool, loop_kwargs={"offload_calls": True})
    try:
        harness.send(_initialize(0))
        harness.wait_for(lambda: any(r[0] == 0 for r in harness.responses))
        for i in range(OFFLOAD_STEP_WORKERS + 4):
            harness.send(_call(1000 + i, "slow", f"dashboard:chat-{i}-c", {}))
        for _ in range(OFFLOAD_STEP_WORKERS):
            assert held.acquire(timeout=FALLBACK_TIMEOUT_SECS)
        harness.send(_call(1, "fast", "dashboard:chat-9-p", {}))
        # Every call is in the pool, and each of its threads holds a long one: the four
        # long calls left over and the short one can only wait.
        harness.wait_for(lambda: pools[0].submitted == OFFLOAD_STEP_WORKERS + 5)
        assert len(pools[0]._threads) == OFFLOAD_STEP_WORKERS
        assert not held.acquire(blocking=False), "more long calls ran than pool threads"
        assert not any(r[0] == 1 for r in harness.responses)
    finally:
        release.set()
    harness.wait_for(
        lambda: any(r[0] == 1 for r in harness.responses), timeout=FALLBACK_TIMEOUT_SECS
    )
    assert all(r[2] is None for r in harness.responses)
    harness.close()


def test_a_call_waiting_for_a_pool_thread_stays_in_the_inflight_report():
    """A whole call queued behind busy pool threads waits as a call queued behind
    main's one worker does, and main names those in the in-flight report: the wait is
    the queue's. So past ``DEFERRED_STEP_STUCK_SECS`` in the queue it still reads as
    progressing, and a backlogged ``kirocrew-core`` is not recycled at the gateway's
    900 s ceiling. A call that holds its thread past the bound is dropped, as on
    main, so a call that never ends still recycles the backend."""
    import concurrent.futures
    import time
    from unittest.mock import MagicMock

    from kiro_crew.mcp_shared_calls import DEFERRED_STEP_STUCK_SECS, _DeferredEntry
    from kiro_crew.mcp_shared_dispatch_fabric import LoopFabric

    def entry(req_id: int, key: str) -> _DeferredEntry:
        ctx = CallerContext(session_key=key, from_gateway=True)
        made = _DeferredEntry(req_id, "slow", ctx, "", OnStepPool(lambda: "done"))
        made.stepping = concurrent.futures.Future()  # submitted, not finished
        return made

    long_ago = time.monotonic() - DEFERRED_STEP_STUCK_SECS - 5
    queued, running = entry(1, "dashboard:chat-1-a"), entry(2, "dashboard:chat-2-b")
    queued.step_queued, queued.step_started = long_ago, 0.0
    running.step_queued, running.step_started = long_ago, long_ago
    running.deferred.phase = "running"
    table = {"1": queued, "2": running}
    assert not queued.progressing(time.monotonic())
    fabric = LoopFabric(
        "kirocrew-core",
        step_workers=None,
        pending_wait_max_secs=None,
        offload_calls=True,
        deferred=table,
    )
    stub = MagicMock()
    fabric.service_deferred(
        deferred=table,
        pending=stub,
        cancelled_ids=set(),
        harvest=lambda key, made: None,  # neither step has finished
        run_step=stub,
        wake=stub,
        abandon_or_refuse=stub,
        refuse_pool_start=stub,
    )
    now = time.monotonic()
    assert queued.progressing(now), "a call waiting for a pool thread is the queue's wait"
    assert not running.progressing(now), "a call holding its thread past the bound is aged"
    stub.assert_not_called()


def test_a_call_behind_a_cancelled_stuck_call_leaves_the_inflight_report(monkeypatch):
    """The gateway drops a cancelled request from its table, so a call stuck after its
    cancel recycles the backend only through the calls it holds back: they are named until
    it is past the stuck bound, and age from then on. Another session's call is named."""
    from kiro_crew import mcp_shared, mcp_shared_calls
    from kiro_crew.mcp_caller import INFLIGHT_CAPABILITY_KEY, INFLIGHT_NOTIFICATION

    release, started = threading.Event(), threading.Semaphore(0)
    reports: list[list[Any]] = []

    def hold(name: str, args: dict) -> str:
        started.release()
        assert release.wait(FALLBACK_TIMEOUT_SECS), "release was never set"
        return name

    def note(method: str, params: Any) -> None:
        if method == INFLIGHT_NOTIFICATION:
            reports.append(params["requestIds"])

    monkeypatch.setattr(mcp_shared, "INFLIGHT_REPORT_SECS", 0.0)
    monkeypatch.setattr(mcp_shared, "notify", note)
    harness = _LoopHarness(
        monkeypatch, hold, loop_kwargs={"offload_calls": True, "reports_inflight": True}
    )
    try:
        hello = _initialize(0)
        hello["params"] = {"capabilities": {"experimental": {INFLIGHT_CAPABILITY_KEY: {}}}}
        harness.send(hello)
        harness.send(_call(1, "stuck", "dashboard:chat-1-w", {}))
        assert started.acquire(timeout=FALLBACK_TIMEOUT_SECS)
        harness.send(_call(2, "behind", "dashboard:chat-1-w", {}))
        assert harness.wait_for(lambda: reports and set(reports[-1]) == {1, 2})
        cancel = {"method": "notifications/cancelled", "params": {"requestId": 1}}
        harness.send({"jsonrpc": "2.0", **cancel})
        harness.send(_call(3, "other", "dashboard:chat-2-o", {}))
        assert started.acquire(timeout=FALLBACK_TIMEOUT_SECS)
        assert harness.wait_for(lambda: set(reports[-1]) == {1, 2, 3}), "not stuck yet"
        entries_stuck = lambda self, now: self.req_id != 1  # noqa: E731
        monkeypatch.setattr(mcp_shared_calls._DeferredEntry, "progressing", entries_stuck)
        assert harness.wait_for(lambda: reports[-1] == [3]), reports[-1]
    finally:
        release.set()
    harness.close()


@pytest.mark.parametrize("tool", ["work_report", "work_brief", "work_ledger_read"])
def test_each_ledger_route_waits_past_the_old_ten_second_read(monkeypatch, tool):
    """A route waits its turn on the board lock; a 10 s read answered "timed out"."""
    timeouts: list[float] = []

    def fake(path: str, body: Any = None, **kw: Any) -> dict:
        timeouts.append(kw.get("timeout", 10))
        return {"brief": {}, "items": [], "conductor": {}, "status": "progress"}

    monkeypatch.setattr(mcp_work, "_get", fake)
    monkeypatch.setattr(mcp_work, "_post", fake)
    monkeypatch.setattr(mcp_work, "_strict_caller", lambda: ("dashboard:chat-5-worker", ""))
    args = {"status": "progress", "summary": "s"} if tool == "work_report" else {}
    mcp_work._call_tool_inner(tool, args)
    if tool == "work_report":
        # A write posts through post_once, each post waiting its own POST_TIMEOUT_S;
        # the whole write's deadline is test_mcp_work_write_deadline.py's to pin.
        assert timeouts and all(t == mcp_work_once.POST_TIMEOUT_S > 10 for t in timeouts)
    else:
        # A read waits main's ceiling, on as off (test_runtime_fabric_work_waits_off.py).
        assert mcp_work._LEDGER_READ_TIMEOUT_S > 10
        assert timeouts and set(timeouts) == {mcp_work._LEDGER_READ_TIMEOUT_S}, timeouts


def test_a_persons_and_a_conductors_queued_step_go_before_workers():
    """A person's MCP call waited 22-38 s late in the 1000-worker run (B1). With every
    call parked, the step pool's queue decides who runs next: a person's first, then a
    conductor's, then the rest, each in arrival order."""
    from kiro_crew.mcp_shared_calls_fabric import RankedStepPool

    pool = RankedStepPool(1, "t-prio")
    parked, gate = threading.Event(), threading.Event()
    ran: list[str] = []

    def park() -> None:
        parked.set()
        assert gate.wait(FALLBACK_TIMEOUT_SECS), "the gate was never opened"

    try:
        futures = [pool.submit(park)]
        assert parked.wait(FALLBACK_TIMEOUT_SECS), "the pool's thread never took the gate"
        futures += [pool.submit(ran.append, f"w{i}", rank=2) for i in range(3)]
        futures.append(pool.submit(ran.append, "c", rank=1))
        futures.append(pool.submit(ran.append, "p", rank=0))
        gate.set()
        for fut in futures:
            fut.result(timeout=FALLBACK_TIMEOUT_SECS)
    finally:
        gate.set()
        pool.shutdown()
    assert ran == ["p", "c", "w0", "w1", "w2"]


def test_the_loop_ranks_a_step_by_its_callers_origin():
    from kiro_crew.mcp_caller import ORIGIN_CONDUCTOR, ORIGIN_PERSON
    from kiro_crew.mcp_shared_dispatch_fabric import step_rank

    def entry(origin: str):
        return type("E", (), {"caller_ctx": CallerContext(session_key="k", origin=origin)})()

    assert (
        step_rank(entry(ORIGIN_PERSON)) < step_rank(entry(ORIGIN_CONDUCTOR)) < step_rank(entry(""))
    )
    assert step_rank(type("E", (), {"caller_ctx": None})()) == step_rank(entry(""))


def test_two_calls_of_one_session_take_effect_in_the_order_it_sent_them(monkeypatch):
    """One tool thread ran a session's calls in the order they came; on the step pool a
    later call of the same session must not overtake an earlier one still running
    (a ``work_report`` ``done`` after a ``progress``, a second ``session_send``).
    Another session's call does not wait for them."""
    release = threading.Event()
    effects: list[str] = []
    started = threading.Semaphore(0)

    def call_tool(name: str, args: dict) -> str:
        if name == "first":
            started.release()
            assert release.wait(FALLBACK_TIMEOUT_SECS), "release was never set"
        effects.append(f"{args['who']}:{name}")
        return name

    harness = _LoopHarness(monkeypatch, call_tool, loop_kwargs={"offload_calls": True})
    try:
        harness.send(_initialize(0))
        harness.wait_for(lambda: any(r[0] == 0 for r in harness.responses))
        harness.send(_call(1, "first", "dashboard:chat-1-w", {"who": "w"}))
        assert started.acquire(timeout=FALLBACK_TIMEOUT_SECS)
        harness.send(_call(2, "second", "dashboard:chat-1-w", {"who": "w"}))
        harness.send(_call(3, "other", "dashboard:chat-2-o", {"who": "o"}))
        harness.wait_for(
            lambda: any(r[0] == 3 for r in harness.responses), timeout=FALLBACK_TIMEOUT_SECS
        )
        assert effects == ["o:other"]  # the second of chat-1 waits for its first
    finally:
        release.set()
    harness.wait_for(
        lambda: any(r[0] == 2 for r in harness.responses), timeout=FALLBACK_TIMEOUT_SECS
    )
    assert effects == ["o:other", "w:first", "w:second"]
    harness.close()


def test_many_sessions_writing_at_once_lose_no_write_and_meet_no_busy(monkeypatch):
    """The loop every shared backend runs (offloaded, ``test_every_shared_backend_...``):
    600 writing calls from 120 sessions at once, each answered, none busy, each write
    applied once, and each session's writes in the order it sent them."""
    writes: dict[str, list[int]] = {}
    lock = threading.Lock()

    def call_tool(name: str, args: dict) -> str:
        with lock:
            writes.setdefault(args["who"], []).append(args["n"])
        return "ok"

    harness = _LoopHarness(monkeypatch, call_tool, loop_kwargs={"offload_calls": True})
    try:
        harness.send(_initialize(0))
        harness.wait_for(lambda: any(r[0] == 0 for r in harness.responses))
        req = 1
        for n in range(5):
            for s in range(120):
                who = f"dashboard:chat-{s}-w"
                harness.send(_call(req, "work_report", who, {"who": who, "n": n}))
                req += 1
        harness.wait_for(lambda: len(harness.responses) >= req, timeout=FALLBACK_TIMEOUT_SECS)
    finally:
        harness.close()
    assert all(r[2] is None for r in harness.responses)
    assert all(_text(r[1]) == "ok" for r in harness.responses if r[0] != 0)
    assert len(writes) == 120 and all(v == [0, 1, 2, 3, 4] for v in writes.values())


@pytest.mark.parametrize("cancelled", [True, False])
def test_a_call_waiting_for_a_pool_of_stuck_threads_is_aged(cancelled):
    """Nothing frees a thread, so the wait is no progress; one free thread makes it one."""
    import concurrent.futures
    import time

    from kiro_crew.mcp_shared_calls import DEFERRED_STEP_STUCK_SECS, _DeferredEntry
    from kiro_crew.mcp_shared_dispatch_fabric import LoopFabric

    now = time.monotonic()
    table: dict[str, Any] = {}
    for n in range(4):
        ctx = CallerContext(session_key=f"dashboard:chat-{n}", from_gateway=True)
        made = table[str(n)] = _DeferredEntry(n, "slow", ctx, "", OnStepPool(lambda: "done"))
        if n < 2:  # each holds a thread of the two past the bound
            made.stepping, made.cancelled = concurrent.futures.Future(), cancelled
            made.step_started = now - DEFERRED_STEP_STUCK_SECS - 1
    table["2"].stepping = concurrent.futures.Future()  # queued; the last is not submitted yet
    table["2"].step_queued = now - DEFERRED_STEP_STUCK_SECS - 1
    options: dict[str, Any] = {"pending_wait_max_secs": None, "offload_calls": True}
    fabric = LoopFabric("kirocrew-core", step_workers=2, deferred=table, **options)

    def service() -> list[Any]:
        fabric.service_deferred(
            deferred=table,
            pending=None,
            cancelled_ids=set(),
            harvest=lambda key, entry: None,
            run_step=lambda entry: None,
            wake=lambda *_a: None,
            abandon_or_refuse=lambda *_a: None,
            refuse_pool_start=lambda *_a: None,
        )
        return fabric.progressing_ids(time.monotonic())

    try:
        assert 2 not in service()
        table.pop("1")
        assert 2 in service()
    finally:
        fabric.shutdown()
