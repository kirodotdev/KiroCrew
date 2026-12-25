"""The front-connection re-attempt can fire on the real session start paths.

``mcp_reattempt.is_front_connection_failure`` answers from the session's front grant,
keyed by the handle's ``stub_session_token``. Both must exist when the readiness
barrier reads a failure, or the rule says no exactly when it is needed. These drive
``create_session`` and ``load_session`` with only the wire faked (the gatewayd grant
answer, ``session/new`` / ``session/load``) and look at both from inside the barrier.
"""

from __future__ import annotations

import asyncio
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from acp_runtime_helpers import _pinned_kiro_cli_version  # noqa: F401
from acp_runtime_helpers import _make_runtime

from kiro_crew.acp import (
    fabric_runtime_session_create,
    fabric_runtime_session_setup,
)
from kiro_crew.acp import runtime as acp_runtime
from kiro_crew.acp import (
    runtime_session_create,
    runtime_session_load,
    runtime_session_setup,
)
from kiro_crew.acp.runtime import AcpSessionHandle
from kiro_crew.acp.types import METHOD_SESSION_LOAD, METHOD_SESSION_NEW
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
from kiro_crew.config import live
from kiro_crew.config.integration_sections import MANAGED_STUB_LEADER
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.mcp_gateway import http_rule, http_session
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

# The Runtime Fabric's own behaviour: it runs with the fabric on.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

_DAEMON_PID = 77
_PORT = 4321


def _stub(name: str) -> dict:
    args = ["-m", http_session.STUB_MODULE, "--server", name]
    return {"name": name, "command": "/venv/bin/python", "args": args, "env": []}


def test_served_on_front_answers_from_the_grant_table(monkeypatch):
    frame = {"servers": {MANAGED_STUB_LEADER: ["--server", MANAGED_STUB_LEADER]}}
    record = http_session._Granted("/sock", frame, _PORT, _DAEMON_PID)
    monkeypatch.setitem(http_session._GRANTED, "tok", record)

    assert http_session.served_on_front("tok", MANAGED_STUB_LEADER) is True
    assert http_session.served_on_front("tok", "kirocrew-cron") is False
    assert http_session.served_on_front("other", MANAGED_STUB_LEADER) is False
    assert http_session.served_on_front("", MANAGED_STUB_LEADER) is False


@pytest.fixture
def front(monkeypatch):
    """A gatewayd that grants every stub it is sent; only the wire is faked."""

    async def fake_grant(socket_path, frame):
        return _PORT, _DAEMON_PID, sorted(frame["servers"]), []

    async def noop(*_a, **_k):
        return True

    monkeypatch.setattr(http_session, "_grant", fake_grant)
    monkeypatch.setattr(http_session.http_listener, "held_port", lambda sock: _PORT)
    monkeypatch.setattr(http_session.http_listener, "serving_daemon", lambda sock: _DAEMON_PID)
    monkeypatch.setattr(fabric_runtime_session_setup.http_listener, "SUPPORTED", True)
    monkeypatch.setattr(acp_runtime, "send_claim", noop)
    monkeypatch.setattr(runtime_session_setup, "send_agent_binding", noop)
    monkeypatch.setattr(acp_runtime, "publish_session_token", lambda *a: None)
    for module in (runtime_session_create, runtime_session_load):
        monkeypatch.setattr(
            module,
            "_pooled_session_servers_and_ref_spec",
            lambda *a, **k: ([_stub(MANAGED_STUB_LEADER)], None, None, []),
        )
    monkeypatch.setattr(
        fabric_runtime_session_create, "drop_crew_spec_side", lambda pooled, side: pooled
    )
    yield
    http_session._GRANTED.clear()


@pytest.mark.asyncio
@pytest.mark.parametrize("resume", [False, True], ids=["create", "load"])
async def test_the_token_and_its_front_grant_exist_when_the_barrier_runs(
    front, monkeypatch, resume
):
    rt, _, _ = _make_runtime()
    rt._acp_backend = ACP_BACKEND_KAS
    rt._can_load_session = True
    rt._mcp_gateway_socket = "/sock"
    seen: list[tuple[str, bool]] = []

    async def fake_send(method, params, timeout=None):
        if method == METHOD_SESSION_LOAD:
            return {"modes": {"currentModeId": "kirocrew"}, "models": []}
        if method == METHOD_SESSION_NEW:
            return {"sessionId": "sid-front-new"}
        return {}

    async def barrier(self, required, timeout, **_kw):
        token = self.stub_session_token
        seen.append((token, http_session.served_on_front(token, MANAGED_STUB_LEADER)))

    async def required(*_a, **_k):
        return None

    monkeypatch.setattr(rt, "_send_and_await", fake_send)
    monkeypatch.setattr(AcpSessionHandle, "wait_mcp_ready", barrier)
    monkeypatch.setattr(acp_runtime, "required_managed_servers", lambda *a: (MANAGED_STUB_LEADER,))
    monkeypatch.setattr(runtime_session_load, "policy_hidden_servers", lambda *a: frozenset())

    if resume:
        handle = await rt.load_session(
            "", "sid-front-load", cwd="/work", agent="kirocrew", session_key="dashboard:chat-1"
        )
    else:
        handle = await rt.create_session(
            cwd="/work", agent="kirocrew", session_key="dashboard:chat-1"
        )

    assert seen, "the readiness barrier never ran on this path"
    token, served = seen[0]
    assert token and token == handle.stub_session_token
    assert served, "the session's front grant was not in the table when the barrier ran"


@pytest.mark.asyncio
@pytest.mark.parametrize("resume", [False, True], ids=["create", "load"])
async def test_the_rule_reaches_the_grant_while_the_thread_pool_is_full(front, monkeypatch, resume):
    """The front holds the session's own servers 20 s for the rule, then refuses them.

    The engine has answered the start by then. With 256 chats the default pool had
    hundreds of calls in line, and a start that waited there first lost those servers for
    its whole first turn.
    """
    rt, _, _ = _make_runtime()
    rt._acp_backend = ACP_BACKEND_KAS
    rt._can_load_session = True
    rt._mcp_gateway_socket = "/sock"
    monkeypatch.setattr(live, "snapshot", lambda: KiroCrewConfig())
    sid = "sid-full-load" if resume else "sid-full-new"
    release, bound = threading.Event(), asyncio.Event()
    pool = ThreadPoolExecutor(max_workers=1)
    asyncio.get_running_loop().set_default_executor(pool)

    async def fake_send(method, params, timeout=None):
        if method not in (METHOD_SESSION_LOAD, METHOD_SESSION_NEW):
            return {}
        pool.submit(release.wait)
        if method == METHOD_SESSION_LOAD:
            return {"modes": {"currentModeId": "kirocrew"}, "models": []}
        return {"sessionId": sid}

    real_bind = http_rule.bind

    def bind(runtime, session_id, stub, *sent_at):
        real_bind(runtime, session_id, stub, *sent_at)
        if session_id == sid:
            bound.set()

    async def no_barrier(self, required, timeout, **_kw):
        return None

    monkeypatch.setattr(rt, "_send_and_await", fake_send)
    monkeypatch.setattr(http_rule, "bind", bind)
    monkeypatch.setattr(AcpSessionHandle, "wait_mcp_ready", no_barrier)
    if resume:
        start = rt.load_session(
            "", sid, cwd="/work", agent="kirocrew", session_key="dashboard:chat-1"
        )
    else:
        start = rt.create_session(cwd="/work", agent="kirocrew", session_key="dashboard:chat-1")
    task = asyncio.create_task(start)
    task.add_done_callback(lambda _task: bound.set())  # a failed start fails here at once
    try:
        await asyncio.wait_for(bound.wait(), FALLBACK_TIMEOUT_SECS)
    finally:
        release.set()
        await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), FALLBACK_TIMEOUT_SECS)
    assert task.result().session_id == sid


@pytest.mark.asyncio
@pytest.mark.parametrize("engine_waited", [False, True], ids=["composing", "engine"])
@pytest.mark.parametrize("resume", [False, True], ids=["create", "load"])
async def test_only_time_the_engine_waited_hands_its_servers_back(
    front, monkeypatch, resume, engine_waited
):
    """A start slow to compose lost its servers though the engine never waited for them.

    The grant is taken before the request is composed. The front drops a server only when
    the engine's own request for it outlasts the wait.
    """
    rt, _, _ = _make_runtime()
    rt._acp_backend = ACP_BACKEND_KAS
    rt._can_load_session = True
    rt._mcp_gateway_socket = "/sock"
    sid = "sid-slow-load" if resume else "sid-slow-new"
    late = http_rule.RULE_WAIT_SECS + 10.0
    clock = {"mono": 1000.0, "wall": 5000.0}
    monkeypatch.setattr(
        http_rule,
        "time",
        SimpleNamespace(monotonic=lambda: clock["mono"], time=lambda: clock["wall"]),
    )
    monkeypatch.setattr(http_rule, "_third_party_on_front", lambda frame: True)

    async def fake_send(method, params, timeout=None):
        if method not in (METHOD_SESSION_LOAD, METHOD_SESSION_NEW):
            return {}
        for granted in http_session._GRANTED.values():
            granted.granted_at = clock["mono"] - late
        clock["wall"] = time.time() + (late if engine_waited else 0.0)
        http_rule.note_frame(rt, http_rule.GOVERNANCE, {"sessionId": sid, "isEnterprise": False})
        if method == METHOD_SESSION_LOAD:
            return {"modes": {"currentModeId": "kirocrew"}, "models": []}
        return {"sessionId": sid}

    async def no_barrier(self, required, timeout, **_kw):
        return None

    async def taken(*_a):
        return True

    monkeypatch.setattr(rt, "_send_and_await", fake_send)
    monkeypatch.setattr(http_rule, "_send_rule", taken)
    monkeypatch.setattr(AcpSessionHandle, "wait_mcp_ready", no_barrier)
    if resume:
        handle = await rt.load_session(
            "", sid, cwd="/work", agent="kirocrew", session_key="dashboard:chat-1"
        )
    else:
        handle = await rt.create_session(
            cwd="/work", agent="kirocrew", session_key="dashboard:chat-1"
        )
    rule = http_session._GRANTED[handle.stub_session_token].frame["rule"]
    assert rule == (http_rule.HAND_BACK if engine_waited else http_rule.NOT_IN_FORCE)


@pytest.mark.asyncio
async def test_an_immediate_reconnect_keeps_the_sessions_server_limit():
    """The limit the turn start keeps: a server past it waits, one already counted goes on."""
    from kiro_crew.acp.mcp_reattempt import reattempt_front_now
    from kiro_crew.acp.mcp_session_report import BUCKET_CAP

    begun: list[str] = []
    handle = SimpleNamespace(
        _session_id="sid",
        _runtime=SimpleNamespace(begin_mcp_reattempt=lambda _sid, name: not begun.append(name)),
        _mcp_reattempt_counts={},
        _mcp_reattempt_phase={},
    )
    names = [f"server-{n}" for n in range(BUCKET_CAP + 1)]
    reattempt_front_now(handle, names)
    assert begun == names[:-1]
    reattempt_front_now(handle, [names[0], names[-1]])
    assert begun == [*names[:-1], names[0]]
