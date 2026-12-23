"""With the Runtime Fabric off, a tool server's loop runs calls and lists as main's does.

Main at MAIN_BASE has no offload: every call runs in turn on the one tool thread, every
``tools/list`` is answered on the read loop, and the parked-call table holds parked
calls only. The trunk's servers ask for ``offload_calls``; off the loop does not take
it. Each case was driven on main first (the same file, off cases, on main's tree);
the on cases are the trunk's behaviour, which ``test_mcp_shared_offload`` and
``test_mcp_shared_list_off_loop`` hold in full.
"""

from __future__ import annotations

import inspect
import threading
from typing import Any

import pytest
from mcp_shared_helpers import _initialize, _LoopHarness

from kiro_crew import mcp_shared
from kiro_crew.mcp_caller import CallerContext, build_caller_meta
from kiro_crew.mcp_shared import DeferredTool
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_PING = {"jsonrpc": "2.0", "id": "ping", "method": "ping"}
#: ``mcp_caller.ORIGIN_PERSON``, spelled here so the file runs on main too (main has none:
#: there a person's list is one more list in turn, sent with no origin).
_PERSON = "person" if "origin" in inspect.signature(CallerContext).parameters else ""
MAINS_REFUSAL = {"code": -32000, "message": "Server busy: parked-call table is full; retry"}


def _close(harness) -> None:
    """Close the harness and wait for its loop thread to end: the loop reads the
    module-global ``sys.stdin``, so a loop still running when the next test patches in
    its own pipe reads that test's requests (``mcp_shared_helpers._LoopHarness.close``
    gives it five seconds and does not check)."""
    if not getattr(harness, "closed", False):
        harness.closed = True
        harness.close()
    harness._thread.join(FALLBACK_TIMEOUT_SECS)
    assert not harness._thread.is_alive(), "the loop thread outlived its test"


def _meta(key: str, origin: str = "") -> dict[str, Any]:
    # ``origin`` (a person's call) is the trunk's; main's caller block has no such field.
    extra = {"origin": origin} if origin else {}
    ctx = CallerContext(session_key=key, from_gateway=True, **extra)
    return {"_meta": build_caller_meta(ctx)}


def _list(req_id: int, key: str, origin: str = "") -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "method": "tools/list", "params": _meta(key, origin)}


def _call(req_id: int, name: str, key: str) -> dict[str, Any]:
    params = {"name": name, "arguments": {}, **_meta(key)}
    return {"jsonrpc": "2.0", "id": req_id, "method": "tools/call", "params": params}


@pytest.fixture
def offloading(monkeypatch):
    """Starts the loop as the trunk's servers start it: ``offload_calls=True`` (main's
    loop has no such option, so there it starts as main's servers start). However the
    test ends, what it holds (*release*) is let go and the loop's thread ends."""
    opened: list[tuple[_LoopHarness, threading.Event | None]] = []

    def start(call_tool, list_fn=None, release: threading.Event | None = None) -> _LoopHarness:
        kwargs = {}
        if "offload_calls" in inspect.signature(mcp_shared.run_mcp_stdio_loop).parameters:
            kwargs["offload_calls"] = True
        harness = _LoopHarness(
            monkeypatch, call_tool, kwargs, list_fn or (lambda: []), server_name="kirocrew-core"
        )
        opened.append((harness, release))
        harness.send(_initialize(0))
        harness.wait_for(lambda: any(r[0] == 0 for r in harness.responses))
        return harness

    yield start
    for harness, release in opened:
        if release is not None:
            release.set()
        _close(harness)


def _ids(harness: _LoopHarness) -> list[Any]:
    return [r[0] for r in harness.responses]


class _HeldFirstList:
    """A tool list whose first build waits for ``release``; ``second`` marks the next, and
    ``beside`` says whether it began while the first was still being built."""

    def __init__(self) -> None:
        self.release, self.held, self.second = (
            threading.Event(),
            threading.Event(),
            threading.Event(),
        )
        self.calls = 0
        self.first_built = False
        self.beside = False
        self.threads: list[str] = []

    def __call__(self) -> list[dict[str, Any]]:
        self.calls += 1
        self.threads.append(threading.current_thread().name)
        if self.calls == 1:
            self.held.set()
            assert self.release.wait(FALLBACK_TIMEOUT_SECS)
            self.first_built = True
        else:
            self.beside = self.beside or not self.first_built
            self.second.set()
        return [{"name": "a", "inputSchema": {}}, {"name": "b", "inputSchema": {}}]


def test_no_call_is_offloaded_off(fabric, monkeypatch, offloading):
    built: list[int] = []
    from kiro_crew import mcp_shared_dispatch_fabric

    real = mcp_shared_dispatch_fabric.OnStepPool  # main has none: the fabric's own
    if real is not None:

        class Counting(real):  # type: ignore[misc, valid-type]
            def __init__(self, *a: Any, **k: Any) -> None:
                built.append(1)
                super().__init__(*a, **k)

        monkeypatch.setattr(mcp_shared_dispatch_fabric, "OnStepPool", Counting)
    harness = offloading(lambda n, a: "ok")
    try:
        for i in range(3):
            harness.send(_call(i + 1, "echo", f"dashboard:s{i}"))
        harness.wait_for(lambda: {1, 2, 3} <= set(_ids(harness)), timeout=FALLBACK_TIMEOUT_SECS)
    finally:
        _close(harness)
    assert (len(built) == 3) is fabric and (built == []) is not fabric


def test_lists_are_answered_in_turn_off(fabric, offloading):
    """A second session's list waits for the first one's build, and a person's list
    queued behind workers' lists is answered after them, in the order they came."""
    lists = _HeldFirstList()
    harness = offloading(lambda n, a: "ok", lists, lists.release)
    try:
        harness.send(_list(1, "dashboard:w1"))
        assert lists.held.wait(FALLBACK_TIMEOUT_SECS)
        harness.send(_list(2, "dashboard:w2"))
        harness.send(_list(3, "dashboard:w3"))
        harness.send(_list(4, "dashboard:person", _PERSON))
        if fabric:
            assert lists.second.wait(FALLBACK_TIMEOUT_SECS), "no list was built beside the first"
    finally:
        lists.release.set()
    harness.wait_for(lambda: {1, 2, 3, 4} <= set(_ids(harness)), timeout=FALLBACK_TIMEOUT_SECS)
    _close(harness)
    assert lists.beside is fabric
    # Off, every list is built on the read loop, never on the list pool's threads.
    assert any("-list" in name for name in lists.threads) is fabric
    if not fabric:
        assert [i for i in _ids(harness) if i in (1, 2, 3, 4)] == [1, 2, 3, 4]


def test_a_list_reads_the_policy_in_force_when_it_is_built_off(fabric, monkeypatch, offloading):
    """A list waiting behind another reads the caller's policy when it is built (on,
    ``test_mcp_shared_list_off_loop`` holds the pool's own order)."""
    lists = _HeldFirstList()
    policy = {"excluded": frozenset()}
    harness = offloading(lambda n, a: "ok", lists, lists.release)
    monkeypatch.setattr(
        mcp_shared,
        "_resolve_tool_policy",
        lambda *a, **k: mcp_shared.ToolPolicy(policy["excluded"], ""),
    )
    try:
        harness.send(_list(1, "dashboard:w1"))
        assert lists.held.wait(FALLBACK_TIMEOUT_SECS)
        harness.send(_list(2, "dashboard:w2"))
        policy["excluded"] = frozenset({"b"})
    finally:
        lists.release.set()
    harness.wait_for(lambda: 2 in _ids(harness), timeout=FALLBACK_TIMEOUT_SECS)
    _close(harness)
    second = next(r for r in harness.responses if r[0] == 2)
    if not fabric:  # on, the list pool may build it before the change, beside the first
        assert [t["name"] for t in second[1]["tools"]] == ["a"]


@pytest.mark.parametrize("same_session", [True, False], ids=["same-session", "other-session"])
def test_a_call_behind_a_long_one_waits_its_turn_off(fabric, offloading, same_session):
    """Main ran every call in turn: a second call, of the same session or another,
    starts only once the long one ends, and the two take effect in the order sent.
    On, another session's call runs beside the long one; the same session's waits."""
    release, started, second = threading.Event(), threading.Event(), threading.Event()
    effects: list[str] = []

    def call_tool(name: str, args: dict) -> str:
        if name == "long":
            started.set()
            assert release.wait(FALLBACK_TIMEOUT_SECS)
        else:
            second.set()
        effects.append(name)
        return name

    harness = offloading(call_tool, release=release)
    try:
        harness.send(_call(1, "long", "dashboard:a"))
        assert started.wait(FALLBACK_TIMEOUT_SECS)
        harness.send(_call(2, "short", "dashboard:a" if same_session else "dashboard:b"))
        if fabric and not same_session:
            assert second.wait(FALLBACK_TIMEOUT_SECS), "the other session's call never ran beside"
        # The loop takes one frame at a time: the ping's answer shows it took the call.
        harness.send(_PING)
        harness.wait_for(lambda: "ping" in _ids(harness), timeout=FALLBACK_TIMEOUT_SECS)
        ran_beside = second.is_set()
    finally:
        release.set()
    harness.wait_for(lambda: {1, 2} <= set(_ids(harness)), timeout=FALLBACK_TIMEOUT_SECS)
    _close(harness)
    assert ran_beside is (fabric and not same_session)
    if not ran_beside:
        assert effects == ["long", "short"]


class _Parked(DeferredTool):
    def __init__(self, release: threading.Event) -> None:
        self.release = release
        self.steps = 0

    def due_at(self) -> float:
        return 0.0

    def step(self) -> str | None:
        self.steps += 1
        return "slept" if self.release.is_set() else None


def test_an_ordinary_call_runs_beside_64_parked_waits_and_the_65th_wait_is_refused_off(
    fabric, offloading
):
    """The checker's repro on the offloading loop: 64 parked waits, then an ordinary
    call runs, off as on main; off the 65th wait gets main's refusal byte for byte,
    and on the fabric's table takes it."""
    release = threading.Event()
    parked = {f"wait-{i}": _Parked(release) for i in range(65)}
    harness = offloading(lambda n, a: parked.get(n, "sent"), release=release)
    try:
        for i in range(64):
            harness.send(_call(i + 1, f"wait-{i}", f"dashboard:p{i}"))
        harness.wait_for(lambda: all(parked[f"wait-{i}"].steps >= 1 for i in range(64)))
        harness.send(_call(100, "send_message", "dashboard:other"))
        harness.wait_for(lambda: 100 in _ids(harness), timeout=FALLBACK_TIMEOUT_SECS)
        harness.send(_call(65, "wait-64", "dashboard:p64"))
        if fabric:
            harness.wait_for(lambda: parked["wait-64"].steps >= 1)
        else:
            harness.wait_for(lambda: 65 in _ids(harness), timeout=FALLBACK_TIMEOUT_SECS)
    finally:
        release.set()
    harness.wait_for(lambda: 65 in _ids(harness), timeout=FALLBACK_TIMEOUT_SECS)
    _close(harness)
    answers = {r[0]: r for r in harness.responses}
    assert answers[100][1]["content"][0]["text"] == "sent" and answers[100][2] is None
    if fabric:
        assert answers[65][1]["content"][0]["text"] == "slept"
    else:
        assert answers[65][1] is None and answers[65][2] == MAINS_REFUSAL


def test_a_forwarded_caller_block_names_an_origin_only_on(fabric) -> None:
    """Off, a forwarded call carries main's caller block: no ``origin`` field reaches a
    server, whatever the context holds. On, a person's call names it."""
    from kiro_crew.mcp_caller import CALLER_META_KEY

    if not _PERSON:  # main: no origin to send
        return
    block = _meta("dashboard:a", _PERSON)["_meta"][CALLER_META_KEY]
    assert ("origin" in block) is fabric
