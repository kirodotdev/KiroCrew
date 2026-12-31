"""A person's tool call on a shared Crew server goes ahead of queued worker calls.

``kirocrew-core`` and its pooled siblings serve every session of the gateway from
one backend and one queue, so a person's call (memory, ``send_message``) waited
behind every worker call queued before it (1000-worker run). The gateway marks a
caller whose session start a person waited on ``origin: person`` in the caller
block, and the queue takes the oldest such call first. That is with the runtime fabric
on; with it off the queue runs calls in arrival order, as on main.
"""

from __future__ import annotations

import collections

import pytest
from mcp_shared_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _framing_undetected,
    _LoopHarness,
    _slow_then_echo,
    _tools_call,
)
from test_mcp_shared_stdio_loop import _PING, _answered, _ReadSpy

from kiro_crew.mcp_caller import CallerContext, build_caller_meta
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS


def _call(req_id: int, key: str, origin: str = "") -> dict:
    msg = _tools_call(req_id, "fast")
    msg["params"]["_meta"] = build_caller_meta(
        CallerContext(session_key=key, from_gateway=True, origin=origin)
    )
    return msg


def _tool_responses(harness) -> list:
    """The tool calls' answers: the ping that paces the handoff is answered too."""
    return [r for r in harness.responses if r[0] != _PING["id"]]


@pytest.mark.usefixtures("runtime_fabric_on")  # the origin is the fabric's
def test_the_origin_rides_the_caller_block_and_only_person_is_read() -> None:
    meta = build_caller_meta(CallerContext(session_key="dashboard:a", origin="person"))
    assert CallerContext.from_meta(meta).origin == "person"
    meta["kirocrew.caller"]["origin"] = "root"
    assert CallerContext.from_meta(meta).origin == ""


@pytest.mark.parametrize("fabric", [False, True], ids=["off", "on"])
def test_a_person_call_is_answered_before_queued_worker_calls(monkeypatch, request, fabric) -> None:
    if fabric:
        request.getfixturevalue("runtime_fabric_on")
    else:
        request.getfixturevalue("monkeypatch").setenv("KIROCREW_RUNTIME_FABRIC", "0")
    spy = _ReadSpy(monkeypatch)
    call_tool, started, release = _slow_then_echo()
    harness = _LoopHarness(monkeypatch, call_tool)
    try:
        harness.send(_tools_call(301, "slow"))
        assert started.wait(FALLBACK_TIMEOUT_SECS)
        harness.send(_call(302, "dashboard:worker-1"))
        harness.send(_call(303, "dashboard:worker-2"))
        harness.send(_call(304, "dashboard:person", origin="person"))
        harness.send(_call(305, "dashboard:worker-3"))
        spy.wait_read("the last call", lambda v: isinstance(v, dict) and v.get("id") == 305)
        # Read is not taken: on Windows the stdin pump reads ahead of the loop. The loop
        # takes one frame at a time, so the answer to a ping sent behind 305 shows all
        # four calls were queued while the slow call ran.
        harness.send(_PING)
        assert harness.wait_for(_answered(harness, _PING["id"]))
        release.set()
        assert harness.wait_for(lambda: len(_tool_responses(harness)) >= 5)
        order = [301, 304, 302, 303, 305] if fabric else [301, 302, 303, 304, 305]
        assert [r[0] for r in _tool_responses(harness)] == order
    finally:
        release.set()
        harness.close()


@pytest.mark.usefixtures("runtime_fabric_on")
def test_a_stub_whose_start_a_person_waited_on_registers_a_person_caller() -> None:
    from kiro_crew.mcp_gateway.daemon.identity import _caller_from_register

    base = {"caller": {"session_key": "dashboard:a", "session_type": "dashboard"}}
    assert _caller_from_register({**base, "start_priority": "fg"}).origin == "person"
    assert _caller_from_register(base).origin == ""


def test_the_http_grant_of_a_person_start_says_so() -> None:
    from kiro_crew.mcp_gateway.http_session import _waited_on_by_a_person
    from kiro_crew.start_priority import START_PRIORITY_ENV

    assert _waited_on_by_a_person({"env": [{"name": START_PRIORITY_ENV, "value": "fg"}]})
    assert not _waited_on_by_a_person({"env": [{"name": START_PRIORITY_ENV, "value": "bg"}]})
    assert not _waited_on_by_a_person({"name": "kirocrew-core"})


@pytest.mark.parametrize("fabric", [False, True], ids=["off", "on"])
def test_a_conductor_call_goes_after_a_person_and_before_workers(
    monkeypatch, request, fabric
) -> None:
    if fabric:
        request.getfixturevalue("runtime_fabric_on")
    else:
        request.getfixturevalue("monkeypatch").setenv("KIROCREW_RUNTIME_FABRIC", "0")
    spy = _ReadSpy(monkeypatch)
    call_tool, started, release = _slow_then_echo()
    harness = _LoopHarness(monkeypatch, call_tool)
    try:
        harness.send(_tools_call(401, "slow"))
        assert started.wait(FALLBACK_TIMEOUT_SECS)
        harness.send(_call(402, "dashboard:worker-1"))
        harness.send(_call(403, "dashboard:conductor", origin="conductor"))
        harness.send(_call(404, "dashboard:person", origin="person"))
        harness.send(_call(405, "dashboard:worker-2"))
        spy.wait_read("the last call", lambda v: isinstance(v, dict) and v.get("id") == 405)
        # Read is not taken: on Windows the stdin pump reads ahead of the loop. The loop
        # takes one frame at a time, so the answer to a ping sent behind 405 shows all
        # four calls were queued while the slow call ran.
        harness.send(_PING)
        assert harness.wait_for(_answered(harness, _PING["id"]))
        release.set()
        assert harness.wait_for(lambda: len(_tool_responses(harness)) >= 5)
        order = [401, 404, 403, 402, 405] if fabric else [401, 402, 403, 404, 405]
        assert [r[0] for r in _tool_responses(harness)] == order
    finally:
        release.set()
        harness.close()


def test_the_origin_of_a_start() -> None:
    from kiro_crew.call_origin import ORIGIN_CONDUCTOR, origin_for
    from kiro_crew.start_priority import StartPriority

    assert origin_for("kirocrew", StartPriority.FOREGROUND) == "person"
    assert origin_for("kirocrew-conductor", StartPriority.BACKGROUND) == ORIGIN_CONDUCTOR
    assert origin_for("kirocrew-pipeline-conductor", StartPriority.BACKGROUND) == ORIGIN_CONDUCTOR
    assert origin_for("kirocrew-worker", StartPriority.BACKGROUND) == ""
    assert origin_for("my-conductor", StartPriority.BACKGROUND) == ""


@pytest.mark.usefixtures("runtime_fabric_on")  # the origin is the fabric's
def test_a_stub_of_a_conductor_registers_a_conductor_caller() -> None:
    from kiro_crew.mcp_gateway.daemon.identity import _caller_from_register

    base = {"caller": {"session_key": "dashboard:c", "session_type": "dashboard"}}
    assert _caller_from_register({**base, "origin": "conductor"}).origin == "conductor"
    meta = build_caller_meta(CallerContext(session_key="dashboard:c", origin="conductor"))
    assert CallerContext.from_meta(meta).origin == "conductor"


def test_the_shared_queues_hold_a_fleet_of_conductors() -> None:
    """4 conductors x 1000 workers: a full queue refuses a call (17 conductors of
    100 calls pass a bound of 1024; 64 parked calls refuse a dispatch that has
    already acted). Both bounds sit past such a fleet, so calls wait."""
    from kiro_crew.mcp_shared_calls_fabric import (
        FABRIC_DEFERRED_PARKED_MAX,
        FABRIC_PENDING_CALLS_MAX,
    )

    assert FABRIC_PENDING_CALLS_MAX >= 16 * 4000
    assert FABRIC_DEFERRED_PARKED_MAX >= 4 * 4000


@pytest.mark.usefixtures("runtime_fabric_on")
def test_each_queued_call_is_ranked_once_and_the_order_holds() -> None:
    """Draining N calls reads N caller blocks, not one per call still waiting at each
    dequeue, and a call that leaves takes its rank with it, so no later call at the same
    address reads it."""
    from kiro_crew.mcp_shared_dispatch_fabric import LoopFabric

    fabric = LoopFabric(
        "t", step_workers=None, pending_wait_max_secs=None, offload_calls=False, deferred={}
    )
    origins = {150: "conductor", 170: "person", 180: "conductor", 190: "person"}
    pending: collections.deque = collections.deque()
    reads: list[int] = []

    def req_caller(params: dict) -> CallerContext | None:
        reads.append(1)
        return CallerContext.from_meta(params["_meta"])

    def queue(req_id: int, origin: str) -> None:
        call = _call(req_id, f"dashboard:{req_id}", origin)
        pending.append((call, float(req_id)))
        fabric.note_pending(call)

    def take() -> int:
        req, received_at = fabric.take_next(
            pending, req_caller, set(), lambda *_: None, lambda _: ""
        )
        assert req is not None and received_at == float(req["id"])
        return req["id"]

    for req_id in range(200):
        queue(req_id, origins.get(req_id, ""))
    order = [take() for _ in range(5)]
    queue(200, "person")  # one that arrives while the others wait still goes first
    order += [take() for _ in range(len(pending))]

    workers = [i for i in range(200) if i not in origins]
    assert order == [170, 190, 150, 180, workers[0], 200, *workers[1:]]
    assert len(reads) == 201
    assert fabric.pending_ranks == {} and fabric.pending_bytes == {}
