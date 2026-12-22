"""A shared backend answers ``tools/list`` off its read loop, a person's first.

One ``kirocrew-core`` process serves every session. Each list reads the session's tool
policy and builds the whole tool list, both through the gateway, and the read loop did
that inline, one list at a time: after an engine kill about 800 sessions restarted at
once, queued behind each other past the engine's connect timeout, and the person's own
list waited in the same queue. A server that offloads its calls
(``run_mcp_stdio_loop(offload_calls=True)``) answers each list on its own pool, ranked
by the caller's origin like its calls.
"""

from __future__ import annotations

import concurrent.futures
import threading
from types import SimpleNamespace
from typing import Any

import pytest
from mcp_shared_helpers import (  # noqa: F401
    _framing_undetected,
    _initialize,
    _LoopHarness,
    _tools_call,
)

from kiro_crew import mcp_shared, mcp_shared_dispatch_fabric, mcp_shared_dispatch_wake
from kiro_crew.mcp_caller import ORIGIN_PERSON, CallerContext, build_caller_meta
from kiro_crew.mcp_shared_calls_fabric import OnStepPool
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

#: The list pool is the runtime fabric's; off, a list is answered inline, as on main
#: (``test_runtime_fabric_mcp_loop_off``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

#: How long a test waits for an answer the fix gives at once and the inline loop never
#: gives while the first list is held.
_ANSWER_WAIT = 5.0


def _list(req_id: int, key: str, origin: str = "") -> dict[str, Any]:
    ctx = CallerContext(session_key=key, from_gateway=True, origin=origin)
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "method": "tools/list",
        "params": {"_meta": build_caller_meta(ctx)},
    }


class _HeldFirstList:
    """A tool list whose first build waits for ``release``, as one held by a slow gateway."""

    def __init__(self) -> None:
        self.release = threading.Event()
        self.held = threading.Event()
        self._calls = 0
        self._lock = threading.Lock()

    def __call__(self) -> list[dict[str, Any]]:
        with self._lock:
            self._calls += 1
            first = self._calls == 1
        if first:
            self.held.set()
            assert self.release.wait(FALLBACK_TIMEOUT_SECS), "release was never set"
        return [{"name": "a", "inputSchema": {}}, {"name": "b", "inputSchema": {}}]


def _harness(monkeypatch, list_fn) -> _LoopHarness:
    harness = _LoopHarness(
        monkeypatch,
        lambda name, args: "ok",
        loop_kwargs={"offload_calls": True},
        list_tools_fn=list_fn,
        server_name="kirocrew-core",
    )
    harness.send(_initialize(0))
    harness.wait_for(lambda: any(r[0] == 0 for r in harness.responses))
    return harness


def _ids(harness: _LoopHarness) -> list[Any]:
    return [r[0] for r in harness.responses]


def test_a_second_sessions_list_is_answered_while_the_first_is_still_being_built(monkeypatch):
    lists = _HeldFirstList()
    harness = _harness(monkeypatch, lists)
    try:
        harness.send(_list(1, "dashboard:w1"))
        assert lists.held.wait(FALLBACK_TIMEOUT_SECS)
        harness.send(_list(2, "dashboard:w2"))
        harness.send({"jsonrpc": "2.0", "id": 3, "method": "ping"})
        harness.wait_for(lambda: {2, 3} <= set(_ids(harness)), timeout=_ANSWER_WAIT)
        assert 1 not in _ids(harness)
    finally:
        lists.release.set()
    harness.wait_for(lambda: 1 in _ids(harness), timeout=FALLBACK_TIMEOUT_SECS)
    harness.close()


def test_a_persons_list_goes_before_the_workers_lists_queued_ahead_of_it(monkeypatch):
    monkeypatch.setattr(mcp_shared_dispatch_fabric, "LIST_STEP_WORKERS", 1)
    lists = _HeldFirstList()
    harness = _harness(monkeypatch, lists)
    try:
        harness.send(_list(1, "dashboard:w1"))
        assert lists.held.wait(FALLBACK_TIMEOUT_SECS)
        harness.send(_list(2, "dashboard:w2"))
        harness.send(_list(3, "dashboard:w3"))
        harness.send(_list(4, "dashboard:person", ORIGIN_PERSON))
        # The ping is read after the three lists, so once it is answered all three
        # wait on the one list thread.
        harness.send({"jsonrpc": "2.0", "id": 5, "method": "ping"})
        harness.wait_for(lambda: 5 in _ids(harness), timeout=_ANSWER_WAIT)
    finally:
        lists.release.set()
    harness.wait_for(lambda: {1, 2, 3, 4} <= set(_ids(harness)), timeout=FALLBACK_TIMEOUT_SECS)
    order = [i for i in _ids(harness) if i in (2, 3, 4)]
    assert order == [4, 2, 3]
    harness.close()


def test_a_list_past_the_bound_is_answered_busy_and_a_finished_one_makes_room(monkeypatch):
    # Slow gateway reads hold every list thread while sessions go on connecting: each
    # list that waits keeps its caller, so their number is bounded and the rest may retry.
    monkeypatch.setattr(mcp_shared_dispatch_fabric, "LIST_STEP_WORKERS", 1)
    monkeypatch.setattr(mcp_shared_dispatch_fabric, "LIST_PENDING_MAX", 2)
    lists = _HeldFirstList()
    harness = _harness(monkeypatch, lists)
    try:
        harness.send(_list(1, "dashboard:w1"))
        assert lists.held.wait(FALLBACK_TIMEOUT_SECS)
        harness.send(_list(2, "dashboard:w2"))
        harness.send(_list(3, "dashboard:w3"))
        harness.wait_for(lambda: 3 in _ids(harness), timeout=_ANSWER_WAIT)
        assert not {1, 2} & set(_ids(harness))
    finally:
        lists.release.set()
    (busy,) = [r for r in harness.responses if r[0] == 3]
    assert busy[1] is None and "retry" in str(busy[2])
    harness.wait_for(lambda: {1, 2} <= set(_ids(harness)), timeout=FALLBACK_TIMEOUT_SECS)
    # Asked again until taken: a list's place frees just after its answer is written.
    for n in range(4, 200):
        harness.send(_list(n, "dashboard:w3"))
        harness.wait_for(lambda n=n: n in _ids(harness), timeout=FALLBACK_TIMEOUT_SECS)
        if [r for r in harness.responses if r[0] == n][0][1] is not None:
            break
    else:
        raise AssertionError("no list was taken after the held ones finished")
    harness.close()


def test_each_list_is_filtered_by_its_own_callers_policy(monkeypatch):
    lists = _HeldFirstList()
    lists.release.set()
    harness = _harness(monkeypatch, lists)
    policies = {
        "dashboard:s1": mcp_shared.ToolPolicy(frozenset({"b"}), ""),
        "dashboard:s2": mcp_shared.ToolPolicy(frozenset(), ""),
    }
    monkeypatch.setattr(mcp_shared, "_resolve_tool_policy", lambda key="", **_kw: policies[key])
    for n in range(10):
        harness.send(_list(10 + n, "dashboard:s1" if n % 2 == 0 else "dashboard:s2"))
    harness.wait_for(
        lambda: set(range(10, 20)) <= set(_ids(harness)), timeout=FALLBACK_TIMEOUT_SECS
    )
    answers = {r[0]: [t["name"] for t in r[1]["tools"]] for r in harness.responses if r[0] != 0}
    for n in range(10):
        assert answers[10 + n] == (["a"] if n % 2 == 0 else ["a", "b"])
    harness.close()


def test_a_server_that_does_not_offload_still_lists_on_the_read_loop(monkeypatch):
    seen: list[str] = []

    def list_fn() -> list[dict[str, Any]]:
        seen.append(threading.current_thread().name)
        return []

    harness = _LoopHarness(monkeypatch, lambda name, args: "ok", list_tools_fn=list_fn)
    harness.send(_initialize(0))
    harness.send(_list(1, "dashboard:w1"))
    harness.wait_for(lambda: 1 in _ids(harness))
    assert not any(name.endswith("-list-0") for name in seen)
    harness.close()


def test_a_queued_list_reads_the_policy_when_it_runs_not_when_it_queued(monkeypatch):
    monkeypatch.setattr(mcp_shared_dispatch_fabric, "LIST_STEP_WORKERS", 1)
    lists = _HeldFirstList()
    harness = _harness(monkeypatch, lists)
    policy = {"excluded": frozenset()}
    monkeypatch.setattr(
        mcp_shared,
        "_resolve_tool_policy",
        lambda key="", **_kw: mcp_shared.ToolPolicy(policy["excluded"], ""),
    )
    try:
        harness.send(_list(1, "dashboard:w1"))
        assert lists.held.wait(FALLBACK_TIMEOUT_SECS)
        harness.send(_list(2, "dashboard:w2"))
        harness.send({"jsonrpc": "2.0", "id": 3, "method": "ping"})
        harness.wait_for(lambda: 3 in _ids(harness), timeout=_ANSWER_WAIT)
        policy["excluded"] = frozenset({"b"})  # the operator excludes a tool meanwhile
    finally:
        lists.release.set()
    harness.wait_for(lambda: 2 in _ids(harness), timeout=FALLBACK_TIMEOUT_SECS)
    answer = next(r for r in harness.responses if r[0] == 2)
    assert [t["name"] for t in answer[1]["tools"]] == ["a"]
    harness.close()


def test_a_list_that_raises_on_the_pool_is_answered_and_the_pool_lists_on(monkeypatch):
    calls = {"n": 0}

    def list_fn() -> list[dict[str, Any]]:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("gateway read broke")
        return [{"name": "a", "inputSchema": {}}]

    harness = _harness(monkeypatch, list_fn)
    harness.send(_list(1, "dashboard:w1"))
    harness.wait_for(lambda: 1 in _ids(harness), timeout=FALLBACK_TIMEOUT_SECS)
    harness.send(_list(2, "dashboard:w1"))
    harness.wait_for(lambda: 2 in _ids(harness), timeout=FALLBACK_TIMEOUT_SECS)
    answers = {r[0]: r for r in harness.responses}
    assert answers[1][2]["message"] == "Internal error"
    assert [t["name"] for t in answers[2][1]["tools"]] == ["a"]
    harness.close()


def test_a_list_is_answered_inline_when_the_list_pool_cannot_start(monkeypatch):
    real_pool = mcp_shared_dispatch_fabric.RankedStepPool

    def no_list_threads(workers: int, name: str):
        if name.endswith("-list"):
            raise RuntimeError("can't start new thread")
        return real_pool(workers, name)

    monkeypatch.setattr(mcp_shared_dispatch_fabric, "RankedStepPool", no_list_threads)
    harness = _harness(monkeypatch, lambda: [{"name": "a", "inputSchema": {}}])
    harness.send(_list(1, "dashboard:w1"))
    harness.wait_for(lambda: 1 in _ids(harness), timeout=FALLBACK_TIMEOUT_SECS)
    answer = next(r for r in harness.responses if r[0] == 1)
    assert answer[2] is None
    assert [t["name"] for t in answer[1]["tools"]] == ["a"]
    harness.close()


def test_a_call_running_when_stdin_ends_is_still_answered(monkeypatch):
    # main waits for its one tool call at EOF; an offloaded one gets the same wait.
    running, release = threading.Event(), threading.Event()

    def call(name: str, args: dict[str, Any]) -> str:
        running.set()
        assert release.wait(FALLBACK_TIMEOUT_SECS)
        return "done"

    harness = _LoopHarness(
        monkeypatch,
        call,
        loop_kwargs={"offload_calls": True},
        list_tools_fn=lambda: [],
        server_name="kirocrew-core",
    )
    harness.send(_initialize(0))
    harness.send(_tools_call(1, "slow"))
    assert running.wait(FALLBACK_TIMEOUT_SECS)
    at_eof = threading.Event()
    finish = mcp_shared_dispatch_fabric.LoopFabric.finish_calls

    def finishing(self: Any, *args: Any) -> None:
        at_eof.set()
        finish(self, *args)

    monkeypatch.setattr(mcp_shared_dispatch_fabric.LoopFabric, "finish_calls", finishing)
    closing = threading.Thread(target=harness.close)
    closing.start()
    assert at_eof.wait(FALLBACK_TIMEOUT_SECS)
    release.set()
    closing.join(FALLBACK_TIMEOUT_SECS)
    assert 1 in _ids(harness)


def test_a_call_that_outlasts_the_wait_at_stdins_end_is_named(monkeypatch, caplog):
    entry = SimpleNamespace(
        deferred=OnStepPool(lambda: "x"),
        stepping=concurrent.futures.Future(),
        tool_name="slow",
    )
    fabric = mcp_shared_dispatch_fabric.LoopFabric(
        "kirocrew-core",
        step_workers=None,
        pending_wait_max_secs=None,
        offload_calls=True,
        deferred={},
    )
    monkeypatch.setattr(mcp_shared_dispatch_wake, "_EOF_JOIN_SECS", 0.0)
    fabric.finish_calls({"1": entry}, lambda: None, lambda key, entry: False)
    assert "tool call abandoned; tool=slow" in caplog.text
