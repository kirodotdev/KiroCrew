"""Crew's own MCP servers when the engine refuses stdio servers under a sandbox rule.

An organization can require Kiro's sandbox for MCP servers. An engine whose
sandbox is not running then refuses every stdio server it would start itself,
Crew's included. The start is run once more with Crew's servers as web entries
on the loopback site. These tests pin when that happens (only when the engine's
own frames say the rule is in force, never when it could not read the rules),
what the web entries are, and who the site lets in through them.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from kiro_crew import kas_registry_loopback as reg
from kiro_crew.acp import mcp_reattempt
from kiro_crew.acp.runtime import AcpRuntimeError
from kiro_crew.acp.types import ACP_BACKEND_KAS, METHOD_KAS_SESSION_DELETE, METHOD_SESSION_CLOSE
from kiro_crew.mcp_gateway.claim import STUB_SESSION_TOKEN_ENV
from kiro_crew.sandbox_rewrap import SandboxCommand
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

# The site tests start real child processes: one worker runs them, as it runs
# the registry loopback's live cases.
pytestmark = pytest.mark.xdist_group(name="kas_registry_loopback_live")

_SID = "sess-rule"
_LINUX_ONLY = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="live /proc lookup")
_INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
_CALL = {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {}}

# A stdio MCP child that answers a call with the session token it was started with.
_ECHO_SERVER = textwrap.dedent("""
    import json, os, sys
    for line in sys.stdin:
        msg = json.loads(line)
        if "id" not in msg:
            continue
        if msg.get("method") == "initialize":
            result = {"protocolVersion": "2025-03-26", "capabilities": {},
                      "serverInfo": {"name": "echo", "version": "1"}}
        else:
            result = {"token": os.environ.get("KIROCREW_STUB_SESSION_TOKEN", "")}
        print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}), flush=True)
    """)


def _element(name: str = "kirocrew-core", token: str = "tok-a") -> dict:
    return {
        "name": name,
        "command": sys.executable,
        "args": ["-c", "pass"],
        "env": [{"name": STUB_SESSION_TOKEN_ENV, "value": token}],
        "type": "stdio",
    }


def _sse_messages(body: str) -> list[dict]:
    return [json.loads(line[6:]) for line in body.splitlines() if line.startswith("data: ")]


def _frames(policy: str = "in-force", sandbox: str = "unavailable", sid: str = _SID) -> None:
    """The two frames an engine sends for a starting session."""
    reg.note_sandbox_frame("_kiro/governance/state", {"sessionId": sid, "policyState": policy})
    reg.note_sandbox_frame("_kiro/sandbox/status", {"sessionId": sid, "status": sandbox})


def _report(failed: tuple[str, ...] | list[str], starting: tuple[str, ...] = ()):
    """A session report that names *failed* as failed and *starting* as not settled yet."""
    return SimpleNamespace(
        not_ready=lambda: {"failed": tuple(failed)},
        still_starting=lambda names: tuple(n for n in names if n in starting),
    )


def _refused(sent: list[dict], failed: list[str], starting: tuple[str, ...] = ()) -> bool:
    return reg.sandbox_rule_refused(_SID, sent, lambda: _report(failed, starting))


# ── when the start is run again: the engine's data, not an error's wording ──


def test_refused_when_the_rule_is_in_force_and_the_sandbox_is_not_running():
    _frames()
    sent = [_element("kirocrew-core"), _element("kirocrew-cron")]
    assert _refused(sent, ["kirocrew-core", "kirocrew-cron", "other"])
    # Read once: the same frames do not decide a later start of that id.
    assert not _refused(sent, ["kirocrew-core", "kirocrew-cron"])


@pytest.mark.parametrize(
    ("policy", "sandbox"),
    [
        ("unavailable", "unavailable"),  # the engine could not read the rules
        ("undecided", "unavailable"),  # the rules are not read yet
        ("in-force", "disabled"),  # rules read, no sandbox asked for
        ("in-force", "running"),  # the sandbox runs: a failure in it is the server's own
    ],
)
def test_not_refused_for_any_other_state(policy, sandbox):
    _frames(policy, sandbox)
    assert not _refused([_element()], ["kirocrew-core"])


def test_not_refused_without_both_frames_or_for_another_session():
    reg.note_sandbox_frame("_kiro/sandbox/status", {"sessionId": _SID, "status": "unavailable"})
    assert not _refused([_element()], ["kirocrew-core"])
    _frames(sid="sess-other")
    assert not _refused([_element()], ["kirocrew-core"])


def test_refused_at_the_first_failed_frame_while_the_rest_still_read_as_starting():
    # Seen on a real engine with five servers: four failed, then the fifth.
    _frames()
    sent = [_element(f"kirocrew-{n}") for n in ("core", "cron", "guide", "mate", "computer")]
    failed = ["kirocrew-core", "kirocrew-cron", "kirocrew-guide", "kirocrew-mate"]
    assert _refused(sent, failed, starting=("kirocrew-computer",))
    # None has failed yet: nothing was refused.
    _frames()
    assert not _refused(sent, [], starting=tuple(e["name"] for e in sent))


def test_not_refused_once_a_stdio_server_of_crews_has_started():
    _frames()
    sent = [_element("kirocrew-core"), _element("kirocrew-cron")]
    # One of them connected: the engine did not refuse to start stdio servers.
    assert not _refused(sent, ["kirocrew-core"])
    # None of Crew's was sent as stdio (a start already on web entries), or the
    # one that was carries no token and would be sent as stdio again.
    _frames()
    tokenless = {"name": "kirocrew-guide", "command": sys.executable, "args": [], "env": []}
    assert not _refused([tokenless], ["kirocrew-guide"])
    _frames()
    web = reg.web_entries(os.getpid(), [*sent, tokenless], "/", 4321)
    assert not _refused(web, ["kirocrew-core", "kirocrew-cron", "kirocrew-guide"])
    _frames()
    assert not _refused(web, ["kirocrew-core", "kirocrew-cron"])


def test_the_latest_frame_of_a_session_wins():
    _frames()
    reg.note_sandbox_frame(
        "_kiro/governance/state", {"sessionId": _SID, "policyState": "undecided"}
    )
    assert not _refused([_element()], ["kirocrew-core"])


@pytest.mark.parametrize(
    ("method", "params"),
    [
        ("_kiro/mcp/status", {"sessionId": _SID, "status": "unavailable"}),
        ("_kiro/sandbox/status", {"status": "unavailable"}),
        ("_kiro/sandbox/status", {"sessionId": ["x"], "status": "unavailable"}),
        ("_kiro/sandbox/status", None),
        (["_kiro/sandbox/status"], {"sessionId": _SID}),
    ],
)
def test_frames_that_name_no_session_or_are_not_these_two_are_not_kept(method, params):
    reg.note_sandbox_frame(method, params)
    assert reg._RULE_SEEN == {}


def test_kept_frames_are_bounded():
    for i in range(reg._RULE_SESSIONS_CAP + 10):
        _frames(sid=f"s{i}")
    assert len(reg._RULE_SEEN) == reg._RULE_SESSIONS_CAP
    assert "s0" not in reg._RULE_SEEN and f"s{reg._RULE_SESSIONS_CAP + 9}" in reg._RULE_SEEN


# The two frames as kiro-cli 3.7.1's engine sent them for a starting session whose
# organization requires the sandbox, on a host without bubblewrap.
_GOVERNANCE_FRAME = {
    "disabledReason": "admin_disabled",
    "features": {"mcpEnabled": True, "webToolsEnabled": True},
    "gateway": {"state": "disabled"},
    "isEnterprise": True,
    "policyState": "in-force",
    "sessionId": _SID,
}
_SANDBOX_FRAME = {
    "backend": "bubblewrap",
    "reason": "Sandbox unavailable: bubblewrap (bwrap) not found.",
    "sessionId": _SID,
    "status": "unavailable",
}


@pytest.mark.asyncio
@pytest.mark.parametrize(("policy", "refused"), [("in-force", True), ("unavailable", False)])
async def test_the_reader_keeps_the_frames_of_a_session_that_is_not_registered_yet(policy, refused):
    from acp_runtime_helpers import _drain, _feed, _make_runtime, _start_reader, _stop_reader

    rt, reader, _ = _make_runtime()
    task = await _start_reader(rt)
    try:
        # They arrive while session/new is in flight: no queue has this id yet.
        governance = {**_GOVERNANCE_FRAME, "policyState": policy}
        _feed(reader, {"jsonrpc": "2.0", "method": "_kiro/governance/state", "params": governance})
        _feed(
            reader, {"jsonrpc": "2.0", "method": "_kiro/sandbox/status", "params": _SANDBOX_FRAME}
        )
        await _drain(reader)
    finally:
        await _stop_reader(task)
    assert _refused([_element()], ["kirocrew-core"]) is refused


# ── the web entries ──


def test_web_entries_replace_only_crews_stdio_servers_and_record_their_launch():
    crew = _element("kirocrew-core", token="tok-a")
    users = {"name": "their-server", "command": "/usr/bin/true", "args": [], "env": []}
    remote = {"type": "http", "name": "remote", "url": "https://example.invalid/mcp"}
    tokenless = {"name": "kirocrew-cron", "command": sys.executable, "args": [], "env": []}

    out = reg.web_entries(os.getpid(), [crew, users, remote, tokenless], "/work", 4321)

    assert out[0] == {
        "type": "http",
        "name": "kirocrew-core",
        "url": "http://127.0.0.1:4321/mcp/kirocrew-core",
        "headers": [{"name": reg.TOKEN_HEADER, "value": "tok-a"}],
    }
    # Every server the engine starts itself goes out as it was: the rule still decides it.
    assert out[1:] == [users, remote, tokenless]
    launch = reg.resolve_token(os.getpid(), "tok-a", "kirocrew-core")
    assert launch is not None and launch.command == sys.executable and launch.cwd == "/work"
    assert reg.resolve_token(os.getpid(), "tok-a", "kirocrew-cron") is None


def test_a_token_resolves_only_under_the_engine_it_was_recorded_for():
    reg.web_entries(os.getpid(), [_element(token="tok-a")], "/", 4321)
    assert reg.resolve_token(os.getppid(), "tok-a", "kirocrew-core") is None
    assert reg.resolve_token(os.getpid(), "tok-b", "kirocrew-core") is None
    reg.forget("tok-a")
    assert reg.resolve_token(os.getpid(), "tok-a", "kirocrew-core") is None


# ── the retry ──


class _Starts:
    """A session start that is refused under the rule until it is sent web entries."""

    pid = 4242

    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def start(self):
        # Wrapped at the call, so a test and not this module's import meets the wrapper.
        return await mcp_reattempt.retried_over_loopback(_Starts._refused)(self)

    async def _refused(self, *args, **kwargs):
        self.calls.append({"args": args, **kwargs})
        if not kwargs.get("crew_web_port"):
            raise mcp_reattempt.SandboxRuleRefusal("refused")
        return "handle"


@pytest.mark.asyncio
async def test_the_refusal_stands_when_this_gateway_holds_no_listener(monkeypatch):
    from kiro_crew.dashboard import registry_loopback_site as site

    monkeypatch.setattr(site, "web_port", AsyncMock(return_value=0))
    starts = _Starts()
    with pytest.raises(mcp_reattempt.SandboxRuleRefusal):
        await starts.start()
    assert len(starts.calls) == 1


@pytest.mark.asyncio
async def test_the_refusal_stands_on_windows_where_the_site_cannot_find_the_engine(monkeypatch):
    from kiro_crew.dashboard import registry_loopback_site as site

    web_port = AsyncMock(return_value=40123)
    monkeypatch.setattr(site, "web_port", web_port)
    monkeypatch.setattr(mcp_reattempt.platform_compat, "IS_WINDOWS", True)
    starts = _Starts()
    with pytest.raises(mcp_reattempt.SandboxRuleRefusal):
        await starts.start()
    assert len(starts.calls) == 1
    web_port.assert_not_awaited()


# ── the whole start: session/new and session/load on a KAS runtime ──


def _kas_runtime(monkeypatch, policy: str):
    """A KAS runtime whose engine refuses stdio servers of Crew's, as *policy* frames it.

    Returns the runtime and the requests it sent. The first readiness wait of a
    session that was sent stdio servers fails as the engine's refusal does; a
    session sent web entries is ready.
    """
    from acp_runtime_helpers import _make_runtime

    from kiro_crew.acp.harness import SessionExtras
    from kiro_crew.acp.mcp_session_report import McpSessionReport
    from kiro_crew.acp.runtime import AcpSessionHandle
    from kiro_crew.acp.types import METHOD_SESSION_LOAD, METHOD_SESSION_NEW
    from kiro_crew.dashboard import registry_loopback_site as site

    rt, _, _ = _make_runtime()
    rt._can_load_session = True
    rt._acp_backend = ACP_BACKEND_KAS
    # The start id the runtime read at spawn; a record without one is refused.
    rt._start_time = "start-1"
    sent: list[tuple[str, dict]] = []
    users = {"name": "their-server", "command": "/usr/bin/true", "args": [], "env": []}
    crew = [_element("kirocrew-core", "tok-chat"), _element("kirocrew-cron", "tok-chat")]

    async def send(method, params, timeout=None):
        sent.append((method, params))
        if method == METHOD_SESSION_LOAD:
            return {"modes": {"currentModeId": "kirocrew"}, "models": []}
        if method == METHOD_SESSION_NEW:
            return {"sessionId": f"sid-{sum(m == METHOD_SESSION_NEW for m, _ in sent)}"}
        return {}

    async def extras(agent, **_kw):
        return SessionExtras(custom_agents=[{"id": "kirocrew", "prompt": "p", "tools": ["*"]}])

    async def wait_mcp_ready(self, required, *_a, **_k):
        _method, params = [(m, p) for m, p in sent if "mcpServers" in p][-1]
        if any(e.get("command") and e["name"] in required for e in params["mcpServers"]):
            _frames(policy, sid=self.session_id)
            raise AcpRuntimeError(
                "KAS managed MCP initialization failed: kirocrew-core: failed (refused)"
            )

    harness = rt._harness
    monkeypatch.setattr(rt, "_send_and_await", send)
    monkeypatch.setattr(rt, "_refuse_if_loader_unreachable", lambda agent, agents: None)
    monkeypatch.setattr(harness, "session_extras", extras)
    monkeypatch.setattr(harness, "bundle_engine_version", "0.66.145")
    # The array as Crew's own composition leaves it: its stubs and a user's server.
    monkeypatch.setattr(harness, "session_mcp_servers", lambda sent, **_k: [*sent, *crew, users])
    monkeypatch.setattr(AcpSessionHandle, "wait_mcp_ready", wait_mcp_ready)
    monkeypatch.setattr(AcpSessionHandle, "wait_mounted_mcp", AsyncMock(return_value=None))
    monkeypatch.setattr(
        McpSessionReport, "not_ready", lambda self: {"failed": ("kirocrew-core", "kirocrew-cron")}
    )
    monkeypatch.setattr(site, "web_port", AsyncMock(return_value=40123))
    # Whatever host runs this: on Windows the refusal stands (its own test above).
    monkeypatch.setattr(mcp_reattempt.platform_compat, "IS_WINDOWS", False)
    return rt, sent, users


@pytest.fixture
def _quiet_drain(monkeypatch):
    """No MCP server starts here, so the start's drain ends once the queue is quiet."""
    import kiro_crew.acp.session_handle as sh

    monkeypatch.setattr(sh, "_MCP_DRAIN_NO_REPORT_CEILING", 0.0)


@pytest.mark.asyncio
@pytest.mark.parametrize("resume", [False, True], ids=["new", "load"])
async def test_a_refused_start_is_sent_again_with_web_entries(monkeypatch, _quiet_drain, resume):
    rt, sent, users = _kas_runtime(monkeypatch, "in-force")
    rt._sandbox_command = SandboxCommand(AsyncMock())

    start = {"cwd": "/work", "agent": "kirocrew", "channel_id": "chan-1"}
    if resume:
        handle = await rt.load_session("", "sid-load", **start)
    else:
        handle = await rt.create_session(**start)

    starts_and_ends = (
        "session/new",
        "session/load",
        METHOD_SESSION_CLOSE,
        METHOD_KAS_SESSION_DELETE,
    )
    methods = [m for m, _ in sent if m in starts_and_ends]
    if resume:
        # Closed, record kept, then loaded again under the same id.
        assert methods == ["session/load", METHOD_SESSION_CLOSE, "session/load"]
        assert handle.session_id == "sid-load"
    else:
        # The refused session is deleted; the chat is the second one.
        assert methods == ["session/new", METHOD_KAS_SESSION_DELETE, "session/new"]
        assert handle.session_id == "sid-2"
    first, second = [p["mcpServers"] for _m, p in sent if "mcpServers" in p]
    assert [e.get("command") for e in first] == [sys.executable, sys.executable, "/usr/bin/true"]
    assert second == [
        {
            "type": "http",
            "name": name,
            "url": f"http://127.0.0.1:40123/mcp/{name}",
            "headers": [{"name": reg.TOKEN_HEADER, "value": "tok-chat"}],
        }
        for name in ("kirocrew-core", "kirocrew-cron")
    ] + [users]
    # The site will serve them: recorded for this runtime, under the chat's token,
    # with the chat's channel for the claim the site sends, in the engine's own sandbox.
    launch = reg.resolve_token(rt.pid, "tok-chat", "kirocrew-cron")
    assert launch is not None and launch.sandbox is rt._sandbox_command
    assert reg.channel_of("tok-chat") == "chan-1"


@pytest.mark.asyncio
async def test_a_start_sent_web_entries_records_the_digest_a_re_inject_load_takes(
    monkeypatch, _quiet_drain
):
    """The re-inject's load digests its servers before any web entries.

    A start sent web entries records its digest over the same form, so an unchanged
    set keeps the session, and a changed one still reloads it.
    """
    from kiro_crew.acp.mcp_projection_fingerprint import McpProjectionUnchanged

    rt, _sent, users = _kas_runtime(monkeypatch, "in-force")
    start = {"cwd": "/work", "agent": "kirocrew", "channel_id": "chan-1"}
    handle = await rt.create_session(**start)
    assert handle.mcp_projection_fingerprint
    loads: list[str] = []

    async def before_send(fingerprint: str) -> bool:
        loads.append(fingerprint)
        return fingerprint != handle.mcp_projection_fingerprint

    with pytest.raises(McpProjectionUnchanged):
        await rt.load_session("", handle.session_id, **start, before_send=before_send)
    assert loads == [handle.mcp_projection_fingerprint]

    users["args"] = ["--changed"]
    await rt.load_session("", handle.session_id, **start, before_send=before_send)
    assert loads[1] != handle.mcp_projection_fingerprint


@pytest.mark.asyncio
async def test_a_refused_start_waits_for_the_early_pin_of_the_session_it_keeps(
    monkeypatch, _quiet_drain
):
    import asyncio
    import functools
    from unittest.mock import MagicMock, patch

    from kiro_crew.acp.types import METHOD_SESSION_NEW, METHOD_SET_CONFIG_OPTION
    from kiro_crew.providers import kas_start_pin
    from kiro_crew.providers.acp import AcpProvider
    from kiro_crew.testing.wait import async_wait_until, await_until, finished

    # A model whose registry entry offers an effort, so the start pushes one.
    pin = "claude-opus-5.5"
    select = {
        "type": "select",
        "id": "model",
        "currentValue": "auto",
        "options": [{"value": v, "name": v} for v in ("auto", pin)],
    }
    # What KAS answers a concrete model write with: it serves ``effortLevel`` now.
    with_effort = [
        dict(select, currentValue=pin),
        {
            "type": "select",
            "id": "effortLevel",
            "currentValue": "medium",
            "options": [{"value": v, "name": v} for v in ("low", "medium", "high", "xhigh")],
        },
    ]
    rt, _sent, _users = _kas_runtime(monkeypatch, "in-force")
    engine = rt._send_and_await
    refused_effort_out = asyncio.Event()

    async def send(method, params, timeout=None):
        if method == METHOD_KAS_SESSION_DELETE:
            # The refused session's pin and effort are out before it is deleted.
            await await_until(refused_effort_out, what="the refused session's effort write")
        result = await engine(method, params, timeout=timeout)
        return {**result, "configOptions": [select]} if method == METHOD_SESSION_NEW else result

    writes: list[tuple[str, str, str]] = []
    held: dict[tuple[str, str], asyncio.Future] = {}

    async def send_request_for_answer(method, params, on_registered=None):
        assert method == METHOD_SET_CONFIG_OPTION
        key = (params["sessionId"], params["configId"])
        writes.append((*key, params["value"]))
        answer = asyncio.get_running_loop().create_future()
        if key[0] == "sid-1":
            # The refused session's writes land, the worst case for the start.
            answer.set_result({"configOptions": with_effort})
            if key[1] == "effortLevel":
                refused_effort_out.set()
        else:
            held[key] = answer
        return answer

    monkeypatch.setattr(rt, "_send_and_await", send)
    monkeypatch.setattr(rt, "send_request_for_answer", send_request_for_answer)
    with patch("kiro_crew.providers.acp.AcpClient"):
        provider = AcpProvider(acp_backend=ACP_BACKEND_KAS)
    client = MagicMock()
    client.backend = ACP_BACKEND_KAS
    client._model = pin
    provider._client = client
    provider._effort_per_model = {pin: "xhigh"}
    provider._effort_defaults = {}
    slot = kas_start_pin.EarlyPinSlot()

    handle = await finished(
        rt.create_session(
            cwd="/work",
            agent="kirocrew",
            on_mode_set=functools.partial(kas_start_pin.start_pin_early, provider, pin, slot),
        ),
        "the start the sandbox rule refused once",
    )
    assert handle.session_id == "sid-2"
    # The refused session's effort does not count for the session the start keeps: the
    # live session's own task holds the start's effort, and pushes it below.
    assert slot.task is handle.start_pin_task and not slot.task.done()
    assert provider._start_effort_applied is True
    finish = asyncio.ensure_future(kas_start_pin.finish_early_pin(slot))
    try:
        await async_wait_until(
            lambda: ("sid-2", "model") in held, describe=lambda: f"no live model write in {writes}"
        )
        held["sid-2", "model"].set_result({"configOptions": with_effort})
        await async_wait_until(
            lambda: ("sid-2", "effortLevel") in held,
            describe=lambda: f"no live effort write in {writes}",
        )
        # The start still waits for the live session's pin task.
        assert not finish.done()
        held["sid-2", "effortLevel"].set_result({"configOptions": with_effort})
        handled, _waited_ms = await finished(finish, "the start's wait for the live pin")
    finally:
        finish.cancel()
    assert handled is True
    assert [w for w in writes if w[0] == "sid-2"] == [
        ("sid-2", "model", pin),
        ("sid-2", "effortLevel", "xhigh"),
    ]
    assert provider._start_effort_applied is True


@pytest.mark.asyncio
@pytest.mark.parametrize("resume", [False, True], ids=["new", "load"])
@pytest.mark.parametrize("policy", ["unavailable", "undecided"])
async def test_a_start_whose_rules_could_not_be_read_stays_stopped(
    monkeypatch, _quiet_drain, resume, policy
):
    from kiro_crew.dashboard import registry_loopback_site as site

    rt, sent, _users = _kas_runtime(monkeypatch, policy)

    with pytest.raises(AcpRuntimeError) as caught:
        if resume:
            await rt.load_session("", "sid-load", cwd="/work", agent="kirocrew")
        else:
            await rt.create_session(cwd="/work", agent="kirocrew")

    # The ordinary error, one request, no listener asked for, nothing recorded.
    assert type(caught.value) is AcpRuntimeError
    assert str(caught.value).startswith("KAS managed MCP initialization failed: kirocrew-core")
    assert len([p for _m, p in sent if "mcpServers" in p]) == 1
    site.web_port.assert_not_awaited()
    assert reg.resolve_token(rt.pid, "tok-chat", "kirocrew-core") is None


# ── the site: who gets in through a web entry ──


async def _site():
    from aiohttp.test_utils import TestServer

    from kiro_crew.dashboard import registry_loopback_site as site

    server = TestServer(site.build_app(), host="127.0.0.1")
    await server.start_server()
    return site, server, f"http://127.0.0.1:{server.port}/mcp/kirocrew-core"


def _echo(token: str) -> dict:
    element = _element(token=token)
    element["args"] = ["-c", _ECHO_SERVER]
    return element


@_LINUX_ONLY
@pytest.mark.asyncio
async def test_site_serves_each_session_of_one_engine_by_its_own_token():
    from aiohttp import ClientSession

    site, server, url = await _site()
    try:
        # Two chats on one engine process: the token names which one is calling.
        reg.web_entries(
            os.getpid(), [_echo("tok-a")], os.getcwd(), server.port, sandbox=SandboxCommand()
        )
        reg.web_entries(
            os.getpid(), [_echo("tok-b")], os.getcwd(), server.port, sandbox=SandboxCommand()
        )
        async with ClientSession() as http:
            for token in ("tok-a", "tok-b"):
                headers = {reg.TOKEN_HEADER: token}
                async with http.post(url, json=_INIT, headers=headers) as resp:
                    assert resp.status == 200
                    headers[site.SESSION_HEADER] = resp.headers[site.SESSION_HEADER]
                    await resp.text()
                async with http.post(url, json=_CALL, headers=headers) as resp:
                    # The child ran as that chat, never as the other.
                    assert _sse_messages(await resp.text())[0]["result"]["token"] == token
            # One chat's MCP session is not reachable with the other chat's token.
            async with http.post(
                url, json=_CALL, headers={**headers, reg.TOKEN_HEADER: "tok-a"}
            ) as resp:
                assert resp.status == 403
    finally:
        for key in list(site._BRIDGES):
            await site._drop(key)
        await server.close()


@_LINUX_ONLY
@pytest.mark.asyncio
async def test_site_refuses_a_right_token_from_a_process_that_is_not_its_engine(tmp_path):
    from aiohttp import ClientSession

    site, server, url = await _site()
    # The token is recorded for another process: reading it is not enough.
    other = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE, cwd=tmp_path)
    try:
        reg.web_entries(other.pid, [_echo("tok-a")], os.getcwd(), server.port)
        async with ClientSession() as http:
            async with http.post(url, json=_INIT, headers={reg.TOKEN_HEADER: "tok-a"}) as resp:
                assert resp.status == 403
        assert site._BRIDGES == {}
    finally:
        other.communicate(b"\n", timeout=FALLBACK_TIMEOUT_SECS)
        await server.close()


@pytest.mark.asyncio
async def test_the_web_listener_binds_loopback_on_a_port_the_kernel_chose():
    from kiro_crew.dashboard import registry_loopback_site as site

    try:
        port = await site.web_port()
        assert port and port != reg.LOOPBACK_PORT
        assert site._WEB_RUNNER is not None
        assert [tuple(a[:2]) for a in site._WEB_RUNNER.addresses] == [("127.0.0.1", port)]
        # Bound once: every later start is sent the same port.
        assert await site.web_port() == port
    finally:
        await site.stop()
    assert site._WEB_PORT == 0 and site._WEB_RUNNER is None
