"""A late ``session/new`` answer whose adoption the start itself refuses is closed once.

``create_session`` times out and a ``StartCollector`` keeps the request. The late
answer names a session whose spawn agent never loaded (Guard A2 in
``_verify_spawn_agent_active``): ``_finish_create_session`` closes that session
itself and raises. The collector must not read that raise as "still open" and close
the id again: the host answers a second terminate with "Session not found", the id
stays in ``_unconfirmed_teardowns``, and ``session_tenancy()`` then answers None for
every session on the runtime. A session the adoption left open is still closed once.

Every test drives the real ``AcpRuntime.create_session`` -> ``StartCollector`` path
with a fake wire (no subprocess, no socket) and waits on the collector's ``settled``
event; no clock is shortened. The no-adopter, declining, adopted, runtime-death and
deadline rows live in ``test_session_start_gate.py``.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

import kiro_crew.acp.runtime as runtime_mod
from kiro_crew.acp.runtime import (
    START_OUTCOME_TORN_DOWN,
    AcpRequestTimeout,
    AcpRuntime,
    AcpRuntimeError,
    AcpSessionStartTimeout,
)
from kiro_crew.acp.types import METHOD_SESSION_NEW
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import await_until

pytestmark = pytest.mark.usefixtures("healthy_host_memory")

LATE_SID = "late-sid"
LATER_SID = "later-chat"
REQ_ID = 7


@pytest.fixture(autouse=True)
def _fresh_gate(_floor_monkeypatch):
    # Fresh gate per test, sized by the test (never by the host's config file).
    runtime_mod._session_start_gates.clear()
    _floor_monkeypatch.setattr(runtime_mod, "_resolve_session_start_concurrency", lambda: 2)
    yield
    runtime_mod._session_start_gates.clear()


def _runtime(work_dir: Path) -> AcpRuntime:
    rt = AcpRuntime(work_dir=str(work_dir), agent="crew-worker")
    proc = MagicMock()
    proc.stdout = asyncio.StreamReader()
    proc.stdin = MagicMock()
    proc.stdin.write = MagicMock()
    proc.stdin.drain = AsyncMock()
    proc.returncode = None
    proc.pid = UNALLOCATABLE_PID
    rt._process = proc
    rt._pid = UNALLOCATABLE_PID
    rt._initialized = True
    rt._expect_mcp_reports = False
    rt._session_start_timeout = 90.0
    rt._start_collect_timeout = 300.0
    rt._refuse_over_ceiling_start = AsyncMock()  # type: ignore[method-assign]
    rt._hold_project_servers = AsyncMock(  # type: ignore[method-assign]
        side_effect=lambda servers, *_a: servers
    )
    return rt


def _wire(rt: AcpRuntime, late_answer: asyncio.Future, terminated: list[str]):
    """A host whose ``session/new`` outlives the budget and that drops a closed id."""
    gone: set[str] = set()

    async def wire(method, params, timeout=0, **_kw):
        if method == METHOD_SESSION_NEW:
            # The start's budget ran out with the request still outstanding.
            rt._pending_requests[REQ_ID] = late_answer
            exc = AcpRequestTimeout(f"Request {method} timed out after 90s")
            exc.req_id = REQ_ID
            exc.adopted_future = rt._pending_requests.adopt(REQ_ID)
            raise exc
        if method.endswith("session/terminate"):
            sid = str(params.get("sessionId"))
            terminated.append(sid)
            if sid in gone:
                # What kiro-cli answers for a session it does not hold.
                raise AcpRuntimeError("Internal error: Session not found")
            gone.add(sid)
        return {}

    return wire


@pytest.mark.asyncio
async def test_a_late_session_the_adoption_refused_is_terminated_once(tmp_path):
    rt = _runtime(tmp_path)
    late_answer: asyncio.Future = asyncio.get_running_loop().create_future()
    terminated: list[str] = []
    rt._send_and_await = _wire(rt, late_answer, terminated)  # type: ignore[method-assign]

    async def adopter(handle) -> bool:
        return True

    with pytest.raises(AcpSessionStartTimeout) as caught:
        await rt.create_session(cwd=str(tmp_path), mcp_servers=[], late_adopter=adopter)
    collector = caught.value.collector
    assert collector is not None
    # The late answer: kiro-cli ran its own default agent, not the spawn agent.
    late_answer.set_result(
        {
            "sessionId": LATE_SID,
            "modes": {
                "currentModeId": "kiro_default",
                "availableModes": [{"id": "kiro_default", "name": "kiro_default"}],
            },
        }
    )
    await await_until(collector.settled, what="the start collector settled")

    assert collector.outcome == START_OUTCOME_TORN_DOWN
    # One close, which the host confirmed: nothing is left reading "may still run".
    assert (terminated, sorted(rt._unconfirmed_teardowns)) == ([LATE_SID], [])
    assert rt._start_collectors == {}
    assert LATE_SID not in rt._unclaimed_new_sessions
    # A later healthy session on the same runtime is still a proven tenant, so
    # stalled-shell cleanup keeps its targets.
    rt._session_queues[LATER_SID] = asyncio.Queue()
    assert rt.session_tenancy(LATER_SID) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["adopter", "before_finish"])
async def test_a_late_session_still_open_when_the_adoption_raised_is_closed_once(tmp_path, where):
    # The single-close rule must not skip these: the caller's adopter raised after
    # the handle was built, or the start's tail raised before it registered the
    # session. Neither closed it, so the collector closes it, once.
    rt = _runtime(tmp_path)
    late_answer: asyncio.Future = asyncio.get_running_loop().create_future()
    terminated: list[str] = []
    rt._send_and_await = _wire(rt, late_answer, terminated)  # type: ignore[method-assign]

    async def adopter(handle) -> bool:
        raise RuntimeError("the caller could not bind the late session")

    if where == "before_finish":

        async def refuse(*_a, **_kw):
            raise RuntimeError("the tail failed before the queue was registered")

        rt._finish_create_session = refuse  # type: ignore[method-assign]

    with pytest.raises(AcpSessionStartTimeout) as caught:
        await rt.create_session(cwd=str(tmp_path), mcp_servers=[], late_adopter=adopter)
    collector = caught.value.collector
    assert collector is not None
    # The spawn agent is the current mode, so the tail itself refuses nothing.
    late_answer.set_result({"sessionId": LATE_SID, "modes": {"currentModeId": "crew-worker"}})
    await await_until(collector.settled, what="the start collector settled")

    assert collector.outcome == START_OUTCOME_TORN_DOWN
    assert terminated == [LATE_SID], terminated
    assert LATE_SID not in rt._session_queues
    assert sorted(rt._unconfirmed_teardowns) == []
    assert LATE_SID not in rt._unclaimed_new_sessions
