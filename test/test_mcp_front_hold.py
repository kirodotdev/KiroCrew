"""A turn waits briefly for the servers a gatewayd restart cut from its session.

``mcp_front_hold_fabric.hold_front_reconnects`` runs in ``_run_turn``, between the read of
the queued frames and the request. The report, the runtime's table of connects under way
and the gateway's records of what gatewayd serves are real; the engine is not.
"""

from __future__ import annotations

import asyncio
import os
from types import SimpleNamespace

import pytest
from mcp_http_front_helpers import hold
from session_handle_helpers import bare_session_handle

from kiro_crew.acp import mcp_front_hold_fabric as hold_mod
from kiro_crew.acp.mcp_session_report import McpSessionReport
from kiro_crew.acp.types import METHOD_KAS_MCP_STATUS, JsonRpcMessage
from kiro_crew.mcp_gateway import http_listener, http_session, manager_http_regrant
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

_CUT = {"name": "echo", "status": "failed", "errorMessage": "fetch failed"}


def _report_frame(*servers: dict) -> JsonRpcMessage:
    return JsonRpcMessage(
        method=METHOD_KAS_MCP_STATUS, params={"sessionId": "s1", "servers": list(servers)}
    )


_SOCK = "/run/gw.sock"


@pytest.fixture
def held(monkeypatch):
    """The gateway's record of a gatewayd that is up and was never cut."""
    monkeypatch.setattr(hold_mod, "FRONT_HOLD_SECS", FALLBACK_TIMEOUT_SECS)
    hold(_SOCK)
    return http_listener._HELD[_SOCK]


@pytest.fixture
def chat(held, monkeypatch):
    """A session just started: ``echo`` on the front, ``own`` on a stub it kept, and ``slow``,
    which gatewayd does not serve. None has reported yet."""
    granted = http_session._Granted(_SOCK, {"servers": {"echo": []}}, 1, held.daemon_pid)
    monkeypatch.setitem(http_session._GRANTED, "stub1", granted)
    monkeypatch.setitem(
        http_session._KEPT_STUBS, "stub1", http_session.KeptStubs(_SOCK, 1, {"own": []})
    )
    runtime = SimpleNamespace(_mcp_reattempts=set(), _http_grant_stub_tokens={"s1": "stub1"})
    handle = bare_session_handle(
        "s1",
        runtime=runtime,
        _mcp_reattempt_waiting=set(),
        _mcp_reattempt_counts={},
        _mcp_reattempt_phase={},
    )
    handle._cancelled = False
    report = handle._mcp_report = McpSessionReport()
    report.begin_session([{"name": name} for name in ("echo", "own", "slow")])
    report.fold_frame(
        _report_frame(*({"name": n, "status": "connecting"} for n in ("echo", "own")))
    )
    assert set(report.not_ready()["connecting"]) == {"echo", "own", "slow"}
    return handle


def _is(handle, *servers: dict) -> None:
    handle._mcp_report.fold_frame(_report_frame(*servers))


def _up(*names: str) -> list[dict]:
    return [{"name": name, "status": "connected"} for name in names]


async def _holding(handle) -> asyncio.Future:
    hold = asyncio.ensure_future(hold_mod.hold_front_reconnects(handle))
    await async_wait_until(lambda: handle._mcp_report.moved is not None)
    assert not hold.done()
    return hold


async def _goes_out(handle) -> None:
    await asyncio.wait_for(hold_mod.hold_front_reconnects(handle), FALLBACK_TIMEOUT_SECS)


@pytest.mark.asyncio
@pytest.mark.parametrize("why", ["stopped for a restart", "died", "replaced"])
async def test_a_first_connect_during_a_restart_holds_the_turn(chat, held, monkeypatch, why):
    """The chat was opened again while gatewayd was away: no connect has failed."""
    if why == "stopped for a restart":
        http_listener.note_cut(_SOCK)
    elif why == "died":
        monkeypatch.setattr(http_listener.platform_compat, "pid_exists", lambda pid: False)
    else:
        manager_http_regrant.note_spawned(_SOCK, SimpleNamespace(pid=os.getpid(), stdin=None))
    hold = await _holding(chat)
    _is(chat, *_up("echo"))
    assert hold_mod._held_up(chat) == ("own",), "a stub it kept waits for the daemon too"
    _is(chat, *_up("echo", "own"))
    await asyncio.wait_for(hold, FALLBACK_TIMEOUT_SECS)
    assert "slow" in chat._mcp_report.not_ready()["connecting"], "never waited for"


@pytest.mark.asyncio
async def test_a_connect_cut_during_the_wait_is_asked_for_once_more(chat):
    """Its failure is in the queue, which nobody reads before the request is out."""
    asked = []

    def begin(session, name):
        asked.append(name)
        chat._runtime._mcp_reattempts.add((session, name))
        return True

    chat._runtime.begin_mcp_reattempt = begin
    http_listener.note_cut(_SOCK)
    hold = await _holding(chat)
    _is(chat, _CUT, *_up("own"))
    await async_wait_until(lambda: asked == ["echo"])
    assert not hold.done() and chat._mcp_reattempt_phase["echo"] == "sent"
    chat._runtime._mcp_reattempts.clear()  # the second connect failed too
    await asyncio.wait_for(hold, FALLBACK_TIMEOUT_SECS)
    assert asked == ["echo"]


@pytest.fixture
def cut(chat):
    """``echo`` was cut while it connected and is asked for again; the others are up."""
    http_listener.note_cut(_SOCK)
    _is(chat, _CUT, *_up("own", "slow"))
    chat._runtime._mcp_reattempts.add(("s1", "echo"))
    return chat


@pytest.mark.asyncio
async def test_the_turn_waits_for_a_server_asked_for_again(cut):
    hold = await _holding(cut)
    _is(cut, *_up("echo", "own", "slow"))
    await asyncio.wait_for(hold, FALLBACK_TIMEOUT_SECS)


@pytest.mark.asyncio
@pytest.mark.parametrize("why", ["it failed again", "Stop"])
async def test_the_wait_ends_with_no_change_to_the_report(cut, why):
    hold = await _holding(cut)
    if why == "Stop":
        cut._cancelled = True
    else:
        cut._runtime._mcp_reattempts.clear()
    await asyncio.wait_for(hold, FALLBACK_TIMEOUT_SECS)


@pytest.mark.asyncio
async def test_past_the_bound_the_turn_goes_out(cut, monkeypatch):
    monkeypatch.setattr(hold_mod, "FRONT_HOLD_SECS", 0.0)
    await _goes_out(cut)


@pytest.mark.asyncio
@pytest.mark.parametrize("why", ["no report", "not asked for again", "asked for by another chat"])
async def test_a_failed_server_nobody_connects_again_holds_no_turn(cut, why):
    if why == "no report":
        cut._mcp_report = None
    else:
        cut._runtime._mcp_reattempts.clear()
        if why == "asked for by another chat":
            cut._runtime._mcp_reattempts.add(("s2", "echo"))
    await _goes_out(cut)
    assert getattr(cut._mcp_report, "moved", None) is None, "it never began to wait"


@pytest.mark.asyncio
@pytest.mark.parametrize("why", ["no restart", "the gateway's first daemon", "long ago"])
async def test_a_slow_start_with_no_restart_holds_no_turn(chat, held, monkeypatch, why):
    if why == "the gateway's first daemon":
        held.daemon_pid = 0
        manager_http_regrant.note_spawned(_SOCK, SimpleNamespace(pid=os.getpid(), stdin=None))
    elif why == "long ago":
        http_listener.note_cut(_SOCK)
        monkeypatch.setattr(hold_mod, "_CUT_SECS", 0.0)
    await _goes_out(chat)
    assert chat._mcp_report.moved is None, "it never began to wait"


@pytest.mark.asyncio
async def test_the_stop_before_a_restart_is_noted_once_the_daemon_was_asked(held, monkeypatch):
    from kiro_crew.slack import mcp_broker_fabric

    noted_at_ask = []

    async def ask(path):
        noted_at_ask.append(held.cut_at)

    monkeypatch.setattr(http_session, "keep_handshakes", ask)
    await mcp_broker_fabric.keep_handshakes(SimpleNamespace(socket_path=_SOCK), restarting=True)
    assert noted_at_ask == [None] and http_listener.cut_ago(_SOCK) < FALLBACK_TIMEOUT_SECS
