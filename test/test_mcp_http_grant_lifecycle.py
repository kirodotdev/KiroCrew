"""An HTTP MCP grant ends with its session, and a full table never ends a live one first.

Final review I1: nothing sent ``http_revoke``, so every session start (each chat,
cron, sub-agent, every resume) left a grant behind, and at 512 the oldest went
whether or not a session still used it: the first long-lived chat lost
``kirocrew-core`` for good. A session's end now revokes its grants by stub token,
and making room drops only unused ones.
"""

from __future__ import annotations

import asyncio
import os
import secrets
import threading
from types import SimpleNamespace
from typing import Any

import pytest
from mcp_http_front_helpers import grant_frame

from kiro_crew.mcp_gateway import http_front as hf
from kiro_crew.mcp_gateway import http_session
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import finished

ME = os.getpid()


@pytest.fixture(autouse=True)
def _front(_floor_monkeypatch):
    _floor_monkeypatch.setitem(hf._STATE, "port", 1)
    _floor_monkeypatch.setattr(hf, "_register_for", lambda name, argv, pid, tok: {"server": name})
    hf._GRANTS.clear()
    yield
    hf._GRANTS.clear()


def _grant(key: str, stub: str, pid: int = ME) -> str:
    token = secrets.token_hex(32)
    frame: dict[str, Any] = grant_frame(token, stub, key, pid=pid)
    assert hf.apply_grant(frame, ME, ME)["type"] == "http-granted"
    return hf.token_digest(token)


class _OpenSession:
    closed = False

    def close(self) -> None:
        self.closed = True


def test_a_thousand_live_workers_each_keep_their_grant():
    """One conductor's 1000 workers: no grant is evicted (the 512 cap evicted the
    513th, whose KAS engine then failed every later session)."""
    digests = [_grant(f"dashboard:w{i}", f"stub-w{i}") for i in range(1000)]
    assert all(hf._live_grant(d) is not None for d in digests)


def test_a_full_table_refuses_a_new_grant_and_drops_no_live_one(monkeypatch):
    monkeypatch.setattr(hf, "_MAX_GRANTS", 64)
    main = _grant("dashboard:main-chat", "stub-main")
    hf._GRANTS[main].sessions["s1"] = _OpenSession()  # type: ignore[assignment]
    unopened = [_grant(f"subagent:{i}", f"stub-{i}") for i in range(hf._MAX_GRANTS - 1)]
    frame = grant_frame(secrets.token_hex(32), "stub-late", "subagent:late")
    assert hf.apply_grant(frame, ME, ME) == {"type": "http-refused", "reason": "full"}
    assert hf._live_grant(main) is not None
    assert all(hf._live_grant(d) is not None for d in unopened)


def test_a_full_table_makes_room_from_a_closed_session_grant(monkeypatch):
    monkeypatch.setattr(hf, "_MAX_GRANTS", 64)
    closed = _grant("dashboard:done", "stub-done")
    hf._GRANTS[closed].opened = True  # opened once, every session since closed
    for i in range(hf._MAX_GRANTS - 1):
        _grant(f"subagent:{i}", f"stub-{i}")
    late = _grant("subagent:late", "stub-late")
    assert closed not in hf._GRANTS
    assert late in hf._GRANTS


@pytest.mark.asyncio
async def test_a_full_table_probes_no_process_and_the_sweep_frees_the_gone_ones(monkeypatch):
    monkeypatch.setattr(hf, "_MAX_GRANTS", 64)
    gone = 2**22 + 4321
    keep = _grant("dashboard:main-chat", "stub-main")
    dead = [_grant(f"cron:{i}", f"stub-dead-{i}", pid=gone) for i in range(3)]
    for i in range(hf._MAX_GRANTS - 4):
        _grant(f"subagent:{i}", f"stub-{i}")
    on_loop: list[int] = []

    def exists(pid: int) -> bool:
        if threading.current_thread() is threading.main_thread():
            on_loop.append(pid)
        return pid != gone

    monkeypatch.setattr("kiro_crew.platform_compat.pid_exists", exists)
    late = grant_frame(secrets.token_hex(32), "stub-late", "subagent:late")
    assert hf.apply_grant(late, ME, ME) == {"type": "http-refused", "reason": "full"}
    assert await hf.sweep_gone() == 3
    assert hf.apply_grant(late, ME, ME)["type"] == "http-granted"
    assert keep in hf._GRANTS and not any(d in hf._GRANTS for d in dead)
    assert on_loop == []


def test_revoking_a_stub_token_ends_its_grants_and_closes_their_sessions():
    a = _grant("dashboard:a", "stub-a")
    b = _grant("dashboard:b", "stub-b")
    session = _OpenSession()
    hf._GRANTS[a].sessions["s"] = session  # type: ignore[assignment]
    assert hf.apply_revoke({"stub_session_token": "stub-a"}, ME, ME)["type"] == "http-revoked"
    assert a not in hf._GRANTS and b in hf._GRANTS
    assert session.closed
    assert (
        hf.apply_revoke({"stub_session_token": "stub-b"}, UNALLOCATABLE_PID, ME)["type"]
        == "http-refused"
    )
    assert b in hf._GRANTS


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")  # only the fabric mints a grant
async def test_a_session_s_end_sends_the_revoke_for_its_stub_token(monkeypatch):
    sent: list[dict[str, Any]] = []
    done = asyncio.Event()

    async def _revoke(socket_path: str, stub: str) -> None:
        sent.append({"socket": socket_path, "stub": stub})
        done.set()

    monkeypatch.setattr(http_session, "_revoke", _revoke)
    runtime = SimpleNamespace(_mcp_gateway_socket="/run/gw.sock")
    http_session.note_http_session(runtime, "sid-1", "stub-1")
    from kiro_crew.acp.runtime_session_registry import unregister_session

    fake = SimpleNamespace(
        **{
            "_session_queues": {},
            "_session_cwds": {},
            "_mcp_reports": lambda: {},
            "_switched_model_record": lambda: {},
            "_session_activity_at": {},
            "_mcp_sign_in_ended_hooks": {},
            "_routed_requests": {},
            "_turn_active_sessions": set(),
            "_announced_children": {},
            "_workflow_step_nodes": {},
            "_mcp_gateway_socket": "/run/gw.sock",
        }
    )
    fake.__dict__.update(runtime.__dict__)
    try:
        unregister_session(fake, "sid-1")
    except Exception:  # noqa: BLE001 - later teardown fields of a real runtime
        pass
    await finished(done.wait(), "the unregister frame")
    assert sent == [{"socket": "/run/gw.sock", "stub": "stub-1"}]
    # Once: the token is forgotten with the session.
    http_session.revoke_http_session(fake, "sid-1")
    await asyncio.sleep(0)
    assert len(sent) == 1


@pytest.mark.asyncio
async def test_the_sweep_ends_the_sessions_of_a_kas_that_exited(monkeypatch):
    """I2 (final review): a KAS that died without closing its MCP sessions left each
    virtual session, and the pooled backend it holds, attached for gatewayd's life."""
    gone = 2**22 + 999
    monkeypatch.setattr("kiro_crew.platform_compat.pid_exists", lambda pid: pid != gone)
    dead = _grant("dashboard:a", "stub-a", pid=gone)
    live = _grant("dashboard:b", "stub-b")
    session = _OpenSession()
    hf._GRANTS[dead].sessions["s"] = session  # type: ignore[assignment]
    assert await hf.sweep_gone() == 1
    assert session.closed and dead not in hf._GRANTS and live in hf._GRANTS


@pytest.mark.asyncio
async def test_the_periodic_sweep_probes_each_engine_once_and_off_the_loop(monkeypatch):
    """One shared engine holds many chats' grants; the daemon serves calls on this loop."""
    gone = 2**22 + 999
    probed: list[tuple[int, bool]] = []

    def exists(pid: int) -> bool:
        probed.append((pid, threading.current_thread() is threading.main_thread()))
        return pid != gone

    dead = [_grant(f"dashboard:a{i}", f"stub-a{i}", pid=gone) for i in range(5)]
    live = [_grant(f"dashboard:b{i}", f"stub-b{i}") for i in range(5)]
    monkeypatch.setattr("kiro_crew.platform_compat.pid_exists", exists)
    monkeypatch.setattr(hf, "_SWEEP_SECS", 0)
    swept = asyncio.Event()
    drop = hf._drop

    def dropped(digest: str, why: str = "") -> None:
        drop(digest, why)
        if not any(d in hf._GRANTS for d in dead):
            swept.set()

    monkeypatch.setattr(hf, "_drop", dropped)
    task = asyncio.ensure_future(hf._sweep_loop())
    try:
        await finished(swept.wait(), "the sweep")
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert all(d in hf._GRANTS for d in live)
    assert not [pid for pid, on_loop in probed if on_loop]
    assert [pid for pid, _ in probed].count(gone) == 1


@pytest.mark.asyncio
async def test_a_grant_given_to_a_new_engine_during_the_probe_is_kept(monkeypatch):
    from kiro_crew.mcp_gateway import live_bound

    gone = 2**22 + 999
    digest = _grant("dashboard:a", "stub-a", pid=gone)

    def probe(runtimes):
        hf._GRANTS[digest].pid = ME  # the grant moved while the thread probed
        return set(runtimes)

    monkeypatch.setattr(live_bound, "gone_among", probe)
    assert await hf.sweep_gone() == 0
    assert digest in hf._GRANTS


@pytest.mark.asyncio
async def test_the_listener_runs_the_sweep_until_it_stops(monkeypatch):
    monkeypatch.setitem(hf._STATE, "port", 0)
    from kiro_crew.mcp_gateway.http_listener import bind_listener

    await hf.start(lambda *a: None, bind_listener())  # type: ignore[arg-type,return-value]
    sweep = hf._STATE.get("sweep")
    try:
        assert sweep is not None and not sweep.done()
    finally:
        await hf.stop()
    await asyncio.sleep(0)
    assert sweep.cancelled() or sweep.done()


_SOCK = "/run/gw-start.sock"


@pytest.fixture
def start_grants(monkeypatch):
    """A gateway whose daemon grants every server, and the revokes it is sent."""
    sent: list[str] = []
    revoked = asyncio.Event()

    async def _grant(socket_path: str, frame: dict[str, Any]) -> tuple:
        return 4242, 77, sorted(frame["servers"]), []

    async def _revoke(socket_path: str, stub: str) -> None:
        sent.append(stub)
        revoked.set()

    monkeypatch.setattr(http_session, "_GRANTED", {})
    monkeypatch.setattr(http_session, "_REVOKES", set())
    monkeypatch.setattr(http_session, "_grant", _grant)
    monkeypatch.setattr(http_session, "_revoke", _revoke)
    monkeypatch.setattr(
        http_session,
        "build_claim_frame",
        lambda pid, key, ch, tok, work_dir="": {"caller": {"session_key": key}},
    )
    monkeypatch.setattr(http_session.http_listener, "held_port", lambda path: 4242)
    monkeypatch.setattr(http_session.http_listener, "serving_daemon", lambda path: 77)
    return SimpleNamespace(sent=sent, revoked=revoked)


async def _granted_start(stub: str) -> None:
    args = ["-m", http_session.STUB_MODULE, "--server", "kirocrew-core", "--agent", "kirocrew"]
    element = {"name": "kirocrew-core", "command": "python3", "args": args, "env": []}
    out = await http_session.serve_over_http(_SOCK, ME, f"dashboard:{stub}", stub, [element])
    assert out[0]["type"] == "http" and stub in http_session._GRANTED


@pytest.mark.asyncio
async def test_a_start_that_fails_after_its_grant_revokes_it(start_grants):
    """A grant is noted by session id only on success, so a failed start's grant
    was never revoked, and gatewayd kept the sessions it opened ahead for it."""
    runtime = SimpleNamespace(_mcp_gateway_socket=_SOCK)

    @http_session.revoke_on_failed_start
    async def start(rt: Any) -> None:
        await _granted_start("stub-failed")
        raise RuntimeError("session/new refused")

    with pytest.raises(RuntimeError):
        await start(runtime)
    await finished(start_grants.revoked.wait(), "the failed start's revoke")
    assert start_grants.sent == ["stub-failed"]
    assert "stub-failed" not in http_session._GRANTED


@pytest.mark.asyncio
async def test_a_start_that_succeeds_keeps_its_grant(start_grants):
    runtime = SimpleNamespace(_mcp_gateway_socket=_SOCK)

    @http_session.revoke_on_failed_start
    async def start(rt: Any) -> str:
        await _granted_start("stub-ok")
        http_session.note_http_session(rt, "sid-ok", "stub-ok")
        return "sid-ok"

    assert await start(runtime) == "sid-ok"
    assert not http_session._REVOKES and "stub-ok" in http_session._GRANTED


@pytest.mark.asyncio
async def test_a_timed_out_start_is_revoked_once_its_collector_settles_unadopted(start_grants):
    runtime = SimpleNamespace(_mcp_gateway_socket=_SOCK)
    settled: asyncio.Future[None] = asyncio.get_running_loop().create_future()

    class _Timeout(Exception):
        collector = SimpleNamespace(_task=settled)

    @http_session.revoke_on_failed_start
    async def start(rt: Any) -> None:
        await _granted_start("stub-late")
        raise _Timeout()

    with pytest.raises(_Timeout):
        await start(runtime)
    assert not http_session._REVOKES, "the collector may still adopt the late session"
    settled.set_result(None)
    await finished(start_grants.revoked.wait(), "the unadopted start's revoke")
    assert start_grants.sent == ["stub-late"]


def _granting_stub_session(rt: Any, stub: str) -> None:
    """Make *rt*'s ``_own_stub_session`` grant through the real ``serve_over_http``."""

    async def _own(entries: Any, session_key: str, work_dir: Any = "") -> tuple:
        await _granted_start(stub)
        return list(entries or []), stub

    rt._own_stub_session = _own


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")  # only the fabric revokes on a failed start
@pytest.mark.parametrize("path", ["create", "load"])
async def test_the_real_start_revokes_a_grant_its_failed_request_leaves(
    start_grants, monkeypatch, path
):
    """FF1: the wiring on ``create_session`` and ``load_session``, not the wrapper alone.

    The grant goes out in ``_own_stub_session``; the host then refuses the request.
    """
    from acp_runtime_helpers import _make_runtime

    from kiro_crew.acp.runtime import AcpRuntimeError

    rt, _, _ = _make_runtime()
    rt._can_load_session = True
    rt._mcp_gateway_socket = _SOCK
    stub = f"stub-{path}-refused"
    _granting_stub_session(rt, stub)

    async def _refuse(method: str, params: Any, timeout: Any = None) -> Any:
        raise AcpRuntimeError(f"{method} refused")

    monkeypatch.setattr(rt, "_send_and_await", _refuse)
    with pytest.raises(AcpRuntimeError):
        if path == "create":
            await rt.create_session(cwd="/work", agent="kirocrew", session_key="dashboard:a")
        else:
            await rt.load_session("/k/sid.json", "sid-r", cwd="/work", agent="kirocrew")
    # Ended when the start raised, so no wait is needed to see a missing revoke.
    assert stub not in http_session._GRANTED and http_session._REVOKES
    await finished(start_grants.revoked.wait(), f"the failed {path}'s revoke")
    assert start_grants.sent == [stub]


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")  # only the fabric mints a grant
async def test_a_late_session_the_collector_adopts_keeps_its_grant(start_grants):
    """FF2: a timed-out start whose late session is adopted and noted is not revoked."""
    from kiro_crew.acp.runtime_session_create import AcpSessionStartTimeout
    from kiro_crew.acp.runtime_start import START_OUTCOME_ADOPTED, StartCollector
    from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

    runtime = SimpleNamespace(
        _mcp_gateway_socket=_SOCK,
        _pending_requests={},
        _dead=False,
        _start_collectors={},
        # The real runtime's: the collector marks the id unclaimed while it adopts.
        _unclaimed_new_sessions=set(),
        _session_queues={},
    )
    late: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
    collector = StartCollector(
        runtime, 7, late, permit=None, timeout=FALLBACK_TIMEOUT_SECS  # type: ignore[arg-type]
    )

    async def _adopt(session_id: str, resp: dict[str, Any]) -> bool:
        # What ``_finish_create_session`` does for the adopted session.
        http_session.note_http_session(runtime, session_id, "stub-adopted")
        return True

    collector.adopt(_adopt)

    @http_session.revoke_on_failed_start
    async def start(rt: Any) -> None:
        await _granted_start("stub-adopted")
        raise AcpSessionStartTimeout("session/new timed out", collector=collector.start())

    with pytest.raises(AcpSessionStartTimeout):
        await start(runtime)
    late.set_result({"sessionId": "sid-late"})
    await finished(collector.settled.wait(), "the collector settling")
    assert collector.outcome == START_OUTCOME_ADOPTED
    assert not http_session._REVOKES and start_grants.sent == []
    assert "stub-adopted" in http_session._GRANTED
