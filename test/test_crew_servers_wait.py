"""A kiro-cli start holds its first prompt for Kiro Crew's own MCP servers.

``drain_init`` stops about a second after the FIRST server reports, so with many
servers ``kirocrew-core`` (where ``mcp_server_wait`` lives) could still be
starting when the prompt went out, and the turn had no tool to wait with.
"""

from __future__ import annotations

import asyncio

import pytest
from acp_runtime_helpers import _make_runtime, _register

from kiro_crew.acp import crew_servers_wait
from kiro_crew.acp.runtime import AcpSessionHandle
from kiro_crew.acp.session_handle_mcp import GOVERNED_DROP_REASON
from kiro_crew.acp.types import JsonRpcMessage
from kiro_crew.agent_sdk.mcp_problems import MCP_SERVER_WAIT_SECS
from kiro_crew.testing.wait import await_until

_SPEC = {"mcpServers": {"kirocrew-core": {"command": "x"}, "github": {"command": "y"}}}


def _initialized(session_id: str, server: str) -> JsonRpcMessage:
    return JsonRpcMessage.from_dict(
        {
            "method": "_kiro.dev/mcp/server_initialized",
            "params": {"sessionId": session_id, "serverName": server},
        }
    )


def _arrive(handle: AcpSessionHandle, queue: asyncio.Queue, msg: JsonRpcMessage) -> None:
    """Fold *msg* into the report and queue it, in the reader loop's order."""
    handle._mcp_report.record_frame(msg, owned=True)
    queue.put_nowait(msg)


def _handle(monkeypatch: pytest.MonkeyPatch, *, governed: bool = False, spec=_SPEC):
    from kiro_crew.acp import runtime_session_load

    monkeypatch.setattr(runtime_session_load, "_declared_governed", lambda: governed)
    rt, _, _ = _make_runtime()
    queues = _register(rt, "sA")
    handle = AcpSessionHandle("sA", queues["sA"], rt)
    handle._mcp_report.record_declared(spec)
    return handle, queues["sA"]


@pytest.mark.asyncio
async def test_the_start_waits_for_kirocrew_core_after_another_server_reported(monkeypatch):
    handle, queue = _handle(monkeypatch)
    _arrive(handle, queue, _initialized("sA", "github"))
    await handle.drain_init(duration=0.05, idle_exit=0.01)
    assert handle._mcp_report.still_starting(("kirocrew-core",)) == ("kirocrew-core",)

    parked = asyncio.Event()
    real_get = queue.get

    async def get():
        if queue.empty():
            parked.set()
        return await real_get()

    monkeypatch.setattr(queue, "get", get)
    wait = asyncio.ensure_future(crew_servers_wait.wait_crew_servers(handle))
    try:
        await await_until(parked, what="the start parking on its emptied queue")
        assert not wait.done()
        _arrive(handle, queue, _initialized("sA", "kirocrew-core"))
        await await_until(wait, what="the start ending once kirocrew-core reported")
    finally:
        wait.cancel()
        await asyncio.gather(wait, return_exceptions=True)
    assert handle._mcp_report.still_starting(("kirocrew-core",)) == ()


@pytest.mark.asyncio
async def test_a_user_server_still_starting_is_not_waited_for(monkeypatch):
    """Only Crew's own servers are held for; the user's are left to the turn's block."""
    handle, queue = _handle(monkeypatch)
    _arrive(handle, queue, _initialized("sA", "kirocrew-core"))
    calls: list = []

    async def recorded(names, timeout):
        calls.append(names)

    monkeypatch.setattr(handle, "wait_mounted_mcp", recorded)
    await crew_servers_wait.wait_crew_servers(handle)
    assert calls == []


@pytest.mark.asyncio
async def test_a_declared_registry_mode_holds_nothing(monkeypatch):
    """The host may drop Crew's servers under a registry without saying so."""
    handle, _queue = _handle(monkeypatch, governed=True)
    calls: list = []

    async def recorded(names, timeout):
        calls.append(names)

    monkeypatch.setattr(handle, "wait_mounted_mcp", recorded)
    await crew_servers_wait.wait_crew_servers(handle)
    assert calls == []


@pytest.mark.asyncio
async def test_a_declared_registry_mode_leaves_unreported_crew_servers_still_starting(monkeypatch):
    """At the start a slow server looks the same as a dropped one.

    So it stays still starting, and an unattended run's wait and a sub-agent's
    still wait for it.
    """
    handle, queue = _handle(monkeypatch, governed=True)
    _arrive(handle, queue, _initialized("sA", "github"))
    calls: list = []

    async def recorded(names, timeout):
        calls.append(names)

    monkeypatch.setattr(handle, "wait_mounted_mcp", recorded)
    await crew_servers_wait.wait_crew_servers(handle)
    report = handle._mcp_report
    assert report.still_starting(("kirocrew-core",)) == ("kirocrew-core",)
    assert report.payload()["failures"] == {}
    assert report.given_up(MCP_SERVER_WAIT_SECS) == ()
    assert calls == []


@pytest.mark.asyncio
async def test_a_declared_registry_mode_records_crew_servers_unreported_past_the_bound(monkeypatch):
    """Under a registry kiro-cli sends nothing for a server it dropped.

    Past the bound such a server reads failed with the governed-drop reason, as
    on KAS, not as still starting for the whole session. The report's reader is
    told, and a frame that comes later still wins.
    """
    monkeypatch.setattr(crew_servers_wait, "MCP_SERVER_WAIT_SECS", 0.0)
    handle, queue = _handle(monkeypatch, governed=True)
    _arrive(handle, queue, _initialized("sA", "github"))
    report = handle._mcp_report
    told = asyncio.Event()
    report.on_change = told.set
    await crew_servers_wait.wait_crew_servers(handle)
    await await_until(told, what="the governed drop being announced")
    assert report.not_ready() == {"failed": ("kirocrew-core",)}
    assert report.payload()["failures"] == {"kirocrew-core": GOVERNED_DROP_REASON}
    _arrive(handle, queue, _initialized("sA", "kirocrew-core"))
    assert report.not_ready() == {}


@pytest.mark.asyncio
async def test_a_declared_registry_mode_records_no_drop_once_a_crew_server_reported(monkeypatch):
    """kiro-cli names no server it is still starting, so a slow one looks dropped.

    Once one of Crew's own servers reported, the host is starting them, so the
    rest are not recorded as a registry drop, before the bound or after it.
    """
    monkeypatch.setattr(crew_servers_wait, "MCP_SERVER_WAIT_SECS", 0.0)
    fired = asyncio.Event()
    record_unstarted = crew_servers_wait._record_unstarted

    def recorded(*args):
        record_unstarted(*args)
        fired.set()

    monkeypatch.setattr(crew_servers_wait, "_record_unstarted", recorded)
    spec = {"mcpServers": {**_SPEC["mcpServers"], "kirocrew-cron": {"command": "z"}}}
    handle, queue = _handle(monkeypatch, governed=True, spec=spec)
    _arrive(handle, queue, _initialized("sA", "kirocrew-core"))
    report = handle._mcp_report
    await crew_servers_wait.wait_crew_servers(handle)
    assert "kirocrew-cron" in report.not_ready()["connecting"]
    await await_until(fired, what="the check past the bound")
    assert "kirocrew-cron" in report.not_ready()["connecting"]
    assert report.payload()["failures"] == {}


@pytest.mark.asyncio
async def test_a_host_that_reported_no_server_holds_nothing(monkeypatch):
    """No frame for any declared server: waiting would only spend the bound."""
    handle, _queue = _handle(monkeypatch)
    calls: list = []

    async def recorded(names, timeout):
        calls.append(names)

    monkeypatch.setattr(handle, "wait_mounted_mcp", recorded)
    await crew_servers_wait.wait_crew_servers(handle)
    assert calls == []


@pytest.fixture
def start_waits(monkeypatch):
    """Both kiro-cli start paths, recorded at the hold they now make."""
    import kiro_crew.acp.session_handle as sh

    # The fake backend starts no server: the drain ends once the queue is quiet.
    monkeypatch.setattr(sh, "_MCP_DRAIN_NO_REPORT_CEILING", 0.0)
    held: list = []

    async def recorded(handle):
        held.append(handle.session_id)

    monkeypatch.setattr(crew_servers_wait, "wait_crew_servers", recorded)
    return held


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["create", "load"])
async def test_both_kiro_cli_start_paths_hold_for_crew_servers(monkeypatch, start_waits, path):
    from kiro_crew.acp.types import ACP_BACKEND_KIRO, METHOD_SESSION_LOAD, METHOD_SESSION_NEW

    rt, _, _ = _make_runtime()
    rt._acp_backend = ACP_BACKEND_KIRO
    rt._can_load_session = True
    assert not rt._harness.notification_aliases.mcp_readiness
    assert rt._expect_mcp_reports and rt._host_sends_mcp_init

    async def fake_send(method, params, timeout=None):
        if method == METHOD_SESSION_NEW:
            return {"sessionId": "sid-new", "modes": {"currentModeId": "kirocrew"}}
        if method == METHOD_SESSION_LOAD:
            return {"modes": {"currentModeId": "kirocrew"}}
        return {}

    monkeypatch.setattr(rt, "_send_and_await", fake_send)
    if path == "create":
        handle = await rt.create_session(cwd="/work", agent="kirocrew")
    else:
        handle = await rt.load_session("/f.json", "sid-old", cwd="/work", agent="kirocrew")
    assert start_waits == [handle.session_id]
