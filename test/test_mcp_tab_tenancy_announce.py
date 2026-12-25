"""When the gateway makes its own browser tab calls, and what a chat reads.

The owner's verified announce turns tab tenancy on only when its ceiling has
no companion-bundled tier; a respawned daemon that lost the answer is told
again. The gateway reads its own tab listing whole, reads the failure a
backend-gone broadcast sets on its own call while that call's write drains, and
a chat's long browser reply is limited to its own tabs before it is spilled and
cut. A browser whose tools act on one selected page runs one copy per chat.
"""

from __future__ import annotations

import asyncio
import errno
import os
import sys
from pathlib import Path
from typing import Any

import pytest
from mcp_gateway_backend_coverage_helpers import _pool_key
from test_mcp_folder_scope import (
    PW_TABS,
    _caller,
    _frames,
    _make_backend,
    _two_chats,
    backend_pending,
)
from unread_future_helpers import unread_failures

from kiro_crew.mcp_gateway import backend_caller_scope
from kiro_crew.mcp_gateway import backend_caller_scope as caller_scope
from kiro_crew.mcp_gateway import folder_scope
from kiro_crew.mcp_gateway import gatewayd as gw
from kiro_crew.mcp_gateway import hazards
from kiro_crew.mcp_gateway import manager as mgr
from kiro_crew.mcp_gateway import tab_tenancy
from kiro_crew.mcp_gateway.backend import spawn_backend
from kiro_crew.mcp_gateway.daemon import control
from kiro_crew.testing.wait import async_wait_until, await_until, finished

OWNER_PORT = 47211


@pytest.fixture(autouse=True)
def _shared_crew_off(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """The owning gateway said Shared Crew is off and its ceiling has no bundled tier."""
    _floor_monkeypatch.setattr(caller_scope, "_SHARED_ROOTS", [True])
    _floor_monkeypatch.setattr(caller_scope, "_TAB_TENANCY", [True])


@pytest.fixture(autouse=True)
def _fresh_folders() -> Any:
    folder_scope.forget_session_folders()
    yield
    folder_scope.forget_session_folders()


def _manager(tmp_path: Path) -> mgr.GatewayManager:
    return mgr.GatewayManager(mgr.GatewaySpec(socket_path=tmp_path / "gw.sock"))


def _acks(sent: list[dict[str, Any]]):
    async def roundtrip(frame: dict[str, Any]) -> dict[str, Any]:
        sent.append(frame)
        return {"type": "owner-port-set", "port": frame["port"]}

    return roundtrip


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("bundled", "daemon_tabs", "resent"),
    [(False, False, True), (False, True, False), (True, False, False), (True, True, True)],
    ids=["lost", "kept", "bundled-off", "bundled-on"],
)
async def test_a_respawned_daemon_that_lost_the_tab_tenancy_state_is_told_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bundled: bool, daemon_tabs: bool, resent: bool
) -> None:
    """Same port and Shared Crew state, but the replacement starts with no tab calls."""
    monkeypatch.setattr(mgr, "shared_crew_off", lambda: True)
    monkeypatch.setattr(mgr, "ceiling_bundled", lambda: bundled)
    m = _manager(tmp_path)
    m.set_owner_port(OWNER_PORT)
    sent: list[dict[str, Any]] = []
    monkeypatch.setattr(m, "_control_roundtrip", _acks(sent))
    pong = {
        "type": "pong",
        "owner_port": OWNER_PORT,
        "shared_roots": True,
        "tab_tenancy": daemon_tabs,
    }
    await m._reconcile_owner_port(pong)
    assert bool(sent) is resent


def test_the_pong_reports_the_daemons_tab_tenancy_state(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(backend_caller_scope, "_TAB_TENANCY", [True])
    assert gw._pong_payload()["tab_tenancy"] is True


@pytest.mark.parametrize(
    ("said", "tenancy"),
    [(True, False), (None, False), ("no", False), (False, True)],
    ids=["bundle-only", "missing", "unknown", "standalone"],
)
@pytest.mark.asyncio
async def test_only_an_owner_ceiling_without_a_bundled_tier_turns_tab_calls_on(
    monkeypatch: pytest.MonkeyPatch, said: Any, tenancy: bool
) -> None:
    """gatewayd cannot read a bundled ceiling, so it makes no tab calls unless told."""
    from unittest.mock import AsyncMock, MagicMock

    from kiro_crew import platform_compat
    from kiro_crew.mcp_gateway import gatewayd as gw
    from kiro_crew.mcp_gateway import socketsec

    monkeypatch.setattr(caller_scope, "_TAB_TENANCY", [not tenancy])
    monkeypatch.setattr(gw, "_OWNER_PID", 4100)
    monkeypatch.setattr(gw, "_OWNER_PORT", 0)
    monkeypatch.setattr(socketsec, "get_peer_pid", lambda _w: 4100)
    monkeypatch.setattr(platform_compat, "is_exec_supervisor_of", lambda _o, _p: False)
    pool = MagicMock()
    pool.drain_matching_to_bluegreen = AsyncMock(return_value=0)
    frame: dict[str, Any] = {"type": "owner-port", "port": 4555}
    if said is not None:
        frame["ceiling_bundled"] = said
    await control._apply_owner_port(frame, MagicMock(), pool)
    assert caller_scope._TAB_TENANCY[0] is tenancy


@pytest.mark.asyncio
async def test_without_tab_tenancy_a_browser_call_goes_as_sent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Bundle-only host: no gateway ``browser_tabs`` call, as on main."""
    monkeypatch.setattr(caller_scope, "_TAB_TENANCY", [False])
    backend, *_ = await _two_chats(tmp_path, [PW_TABS, {"name": "browser_navigate"}])
    frame = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "browser_navigate", "arguments": {"url": "https://example.com"}},
    }
    await backend.forward_from_stub("stub-a", frame, caller=_caller("dashboard:chat-a"))
    await async_wait_until(lambda: any(f.get("method") == "tools/call" for f in _frames(backend)))
    calls = [f["params"]["name"] for f in _frames(backend) if f.get("method") == "tools/call"]
    assert calls == ["browser_navigate"], "no tab call of the gateway's own"


@pytest.mark.parametrize(
    ("loaded", "bundled"), [(True, True), (False, False), (RuntimeError("x"), True)]
)
def test_the_owner_reports_a_bundled_ceiling_and_reads_unknown_as_bundled(
    monkeypatch: pytest.MonkeyPatch, loaded: Any, bundled: bool
) -> None:
    from kiro_crew.platform.governance_parts import tiers

    def _loaded() -> bool:
        if isinstance(loaded, Exception):
            raise loaded
        return loaded

    monkeypatch.setattr(tiers, "bundled_tier_loaded", _loaded)
    assert tab_tenancy.ceiling_bundled() is bundled


def test_the_bundled_tier_is_reported_once_a_load_resolved_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.platform.governance_parts import tiers

    monkeypatch.setattr(tiers, "_process_state", tiers._TierProcessState())
    assert tiers.bundled_tier_loaded() is False
    tiers._process_state.last_bundled = {"version": 1}
    assert tiers.bundled_tier_loaded() is True


@pytest.mark.asyncio
async def test_the_gateways_own_tab_listing_is_read_whole_past_the_spill_size(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A long listing is the inventory of every chat's tabs: it is not truncated."""
    import json

    from kiro_crew.mcp_gateway import backend as backend_facade

    # The size an operator may configure (``response_spill_threshold_bytes``).
    monkeypatch.setattr(backend_facade, "RESPONSE_SPILL_THRESHOLD_BYTES", 16 * 1024)
    monkeypatch.setattr("kiro_crew.mcp_gateway.spill.config_dir", lambda: tmp_path)
    backend = _make_backend()
    params = {"name": "browser_tabs", "arguments": {"action": "list"}}
    call = asyncio.create_task(caller_scope._internal_send(backend, params, handshake_first=False))
    await async_wait_until(lambda: any(f.get("method") == "tools/call" for f in _frames(backend)))
    (sent,) = [f for f in _frames(backend) if f.get("method") == "tools/call"]
    text = "\n".join(f"- {i}: [t{i}](https://example.com/{i})" for i in range(800))
    assert len(text.encode()) > 16 * 1024
    reply = {
        "jsonrpc": "2.0",
        "id": sent["id"],
        "result": {"content": [{"type": "text", "text": text}]},
    }
    assert caller_scope.answers_internal_call(backend, json.dumps(reply).encode())
    await backend._handle_stdout_line(json.dumps(reply).encode() + b"\n")
    got = await finished(call, "the gateway's own tab call")
    assert got["result"]["content"][0]["text"] == text
    assert not caller_scope.state(backend).internal_fids


@pytest.mark.asyncio
async def test_a_backend_that_exits_while_the_own_call_drains_leaves_no_unread_failure() -> None:
    """The backend stopped reading, so the gateway's own ``tools/call`` parks in ``drain()``.

    It then exits: the backend-gone broadcast fails the call's future, and the broken
    pipe reaches the drain next. The call raises the pipe error, and the failure the
    broadcast set must have been read, or asyncio reports it as never retrieved once
    the future is collected.
    """
    backend = _make_backend()
    parked, broken = asyncio.Event(), asyncio.Event()

    async def _drain_until_the_pipe_breaks() -> None:
        parked.set()
        await broken.wait()
        raise BrokenPipeError(errno.EPIPE, "Broken pipe")

    backend.stdin.drain = _drain_until_the_pipe_breaks
    params = {"name": "browser_tabs", "arguments": {"action": "list"}}
    with unread_failures() as unread:
        call = asyncio.ensure_future(
            caller_scope._internal_send(backend, params, handshake_first=False)
        )
        await await_until(parked, what="the call's write to park in drain")
        (pending,) = backend._pending_requests.values()
        assert pending.apps_future is not None
        unread.watch(pending.apps_future)
        del pending
        await backend._broadcast_backend_gone("exited")
        assert not call.done(), "the call left its drain before the pipe broke"
        broken.set()
        with pytest.raises(BrokenPipeError):
            await await_until(call, what="the call the backend hung up on")
        del call
        assert unread.collect() == []
    assert not caller_scope.state(backend).internal_fids


@pytest.mark.asyncio
async def test_a_long_browser_reply_is_limited_to_the_callers_tabs_before_it_is_cut(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The cut text and the spill file are what the chat reads: only its own tabs."""
    import json

    from kiro_crew.mcp_gateway import backend as backend_facade
    from kiro_crew.mcp_gateway.backend import _PendingRequest

    # The size an operator may configure (``response_spill_threshold_bytes``).
    monkeypatch.setattr(backend_facade, "RESPONSE_SPILL_THRESHOLD_BYTES", 16 * 1024)
    monkeypatch.setattr("kiro_crew.mcp_gateway.spill.config_dir", lambda: tmp_path)
    backend, _ia, inbox_b, *_ = await _two_chats(tmp_path, [PW_TABS, {"name": "browser_snapshot"}])
    caller_scope.state(backend).default_tab_owner = "dashboard:chat-a"
    b_ctx = tab_tenancy.context_name("dashboard:chat-b")
    backend._pending_requests["gw-9"] = _PendingRequest(
        stub_uuid="stub-b",
        original_id=5,
        method="tools/call",
        session_key="dashboard:chat-b",
        tool_name="browser_snapshot",
    )
    text = (
        "### Open tabs\n"
        f"- 0: [{'A' * 20000}](http://x/a)\n"
        f"- 1: (current) [B](http://x/b) [isolatedContext: {b_ctx}]\n"
        "### Page\n" + "p" * 20000
    )
    reply = {
        "jsonrpc": "2.0",
        "id": "gw-9",
        "result": {"content": [{"type": "text", "text": text}]},
    }
    await backend._handle_stdout_line(json.dumps(reply).encode() + b"\n")
    got = json.loads(inbox_b.get_nowait().decode("utf-8"))
    inline = got["result"]["content"][0]["text"]
    assert "AAAA" not in inline, "chat A's tab is not in chat B's reply"
    assert f"- 0: (current) [B](http://x/b) [isolatedContext: {b_ctx}]" in inline


@pytest.mark.asyncio
async def test_a_long_browser_reply_holding_a_lone_surrogate_is_still_answered(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Page text cut mid-emoji leaves a lone surrogate escape; the reply still arrives."""
    import json

    from kiro_crew.mcp_gateway import backend as backend_facade
    from kiro_crew.mcp_gateway.backend import _PendingRequest

    monkeypatch.setattr(backend_facade, "RESPONSE_SPILL_THRESHOLD_BYTES", 16 * 1024)
    monkeypatch.setattr("kiro_crew.mcp_gateway.spill.config_dir", lambda: tmp_path)
    backend, _ia, inbox_b, *_ = await _two_chats(tmp_path, [PW_TABS, {"name": "browser_snapshot"}])
    caller_scope.state(backend).default_tab_owner = "dashboard:chat-a"
    b_ctx = tab_tenancy.context_name("dashboard:chat-b")
    backend._pending_requests["gw-9"] = _PendingRequest(
        stub_uuid="stub-b",
        original_id=5,
        method="tools/call",
        session_key="dashboard:chat-b",
        tool_name="browser_snapshot",
    )
    text = (
        "### Open tabs\n"
        "- 0: [A](http://x/a)\n"
        f"- 1: (current) [B](http://x/b) [isolatedContext: {b_ctx}]\n"
        "### Page\n\ud83d" + "p" * 20000
    )
    reply = {
        "jsonrpc": "2.0",
        "id": "gw-9",
        "result": {"content": [{"type": "text", "text": text}]},
    }
    await backend._handle_stdout_line(json.dumps(reply).encode() + b"\n")
    got = json.loads(inbox_b.get_nowait().decode("utf-8"))
    assert got["id"] == 5
    assert "[A](http://x/a)" not in got["result"]["content"][0]["text"]


def _selected_page_tools(**page_arg: Any) -> list[dict]:
    """A browser whose page tools act on the page ``select_page`` chose last."""
    shapes: dict[str, dict] = {
        "list_pages": {},
        "select_page": {"pageId": {"type": "number"}},
        "new_page": {"url": {"type": "string"}, "isolatedContext": {"type": "string"}},
        "navigate_page": {"type": {"type": "string"}, "url": {"type": "string"}, **page_arg},
        "type_text": {"text": {"type": "string"}, **page_arg},
        "press_key": {"key": {"type": "string"}, **page_arg},
    }
    return [
        {"name": name, "inputSchema": {"type": "object", "properties": props}}
        for name, props in shapes.items()
    ]


def test_a_browser_with_one_selected_page_is_a_single_page_browser() -> None:
    tools = _selected_page_tools()
    assert tab_tenancy.single_page_browser(tools) is True
    assert tab_tenancy.single_page_browser(list(reversed(tools))) is True
    prefixed = [{**t, "name": f"chrome_{t['name']}"} for t in tools]
    assert tab_tenancy.single_page_browser(prefixed) is True
    assert tab_tenancy.single_page_browser([*tools, PW_TABS]) is False
    # One of the two tools alone does not show a page selected for every caller.
    for missing in ("select_page", "navigate_page"):
        rest = [t for t in tools if t["name"] != missing]
        assert tab_tenancy.single_page_browser(rest) is False


def test_a_browser_whose_page_tools_name_their_page_stays_shared() -> None:
    tools = _selected_page_tools(pageId={"type": "number"})
    assert tab_tenancy.single_page_browser(tools) is False


@pytest.mark.asyncio
async def test_a_shared_browser_with_one_selected_page_is_recycled_at_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(hazards, "_sink", hazards.HazardLedger(tmp_path / "h.json"))
    backend, *_ = await _two_chats(tmp_path, _selected_page_tools())
    assert backend.dead_reason is not None and "single-page browser" in backend.dead_reason
    await asyncio.gather(*list(caller_scope.state(backend).scope_tasks))
    key = backend.pool_key
    identity = hazards.launch_identity(
        key.command_args_hash, key.effective_env_hash, key.binary_version
    )
    assert hazards.retreat_codes(key.server_name, identity) == (hazards.HAZARD_SINGLE_PAGE_BROWSER,)


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (["npx", "-y", "chrome-devtools-mcp@latest", "--no-page-id-routing"], True),
        (["node", "/x/chrome-devtools-mcp/build/src/bin/chrome-devtools-mcp.js"], True),
        (["C:\\npm\\chrome-devtools-mcp.cmd", "--channel=canary"], True),
        (["chrome-devtools-mcp", "--isolated=false"], True),
        (["chrome-devtools-mcp", "--isolated", "--user-data-dir=/p"], True),
        (["chrome-devtools-mcp", "--isolated"], False),
        (["chrome-devtools-mcp", "--browserUrl", "http://127.0.0.1:9222"], False),
        (["chrome-devtools-mcp", "--ws-endpoint=ws://127.0.0.1:9222/x"], False),
        (["chrome-devtools-mcp", "-u", "http://127.0.0.1:9222"], False),
        (["npx", "-y", "some-browser-mcp", "--no-page-id-routing"], False),
    ],
)
def test_a_launch_on_one_saved_profile_is_recognised(argv: list[str], expected: bool) -> None:
    assert tab_tenancy.saved_profile_launch(argv) is expected


@pytest.mark.parametrize(
    "launcher",
    [
        "chrome-devtools-mcp",
        "npx -y -w web chrome-devtools-mcp@latest",
        "npx -p chrome-devtools-mcp@latest -w web chrome-devtools-mcp",
        "npm exec -w web -- chrome-devtools-mcp",
        "npm exec chrome-devtools-mcp -w web --",
        "pnpm -w dlx chrome-devtools-mcp",
        "yarn dlx -p chrome-devtools-mcp chrome-devtools-mcp",
        "bunx --isolated chrome-devtools-mcp",
        "uvx some-proxy -u http://127.0.0.1:1 -- npx chrome-devtools-mcp",
        "cmd /c npx -w web chrome-devtools-mcp",
        "node --isolated C:\\x\\chrome-devtools-mcp\\bin\\chrome-devtools-mcp.js",
    ],
)
@pytest.mark.parametrize("one_string", [False, True])
@pytest.mark.parametrize(
    ("options", "expected"),
    [
        ("", True),
        ("--no-page-id-routing", True),
        ("--userDataDir=/p", True),
        ("--userDataDir /p", True),
        ("--isolated=false", True),
        ("--isolated false", True),
        ("--isolated", False),
        ("--isolated true", False),
        ("--browserUrl=http://127.0.0.1:9222", False),
        ("--browserUrl http://127.0.0.1:9222", False),
        ("-w ws://127.0.0.1:9222/x", False),
        ("--autoConnect", False),
    ],
)
def test_only_the_browser_servers_own_options_are_read(
    launcher: str, one_string: bool, options: str, expected: bool
) -> None:
    """A launcher's ``-w`` is a workspace, not a browser address."""
    line = f"{launcher} {options}"
    argv = ["sh", "-c", f"exec {line}"] if one_string else line.split()
    assert tab_tenancy.saved_profile_launch(argv) is expected


@pytest.mark.parametrize("npm", ["npm", "/usr/bin/npm", "C:\\nodejs\\npm.cmd"])
@pytest.mark.parametrize("options", ["--isolated", "-w web", "--browserUrl=http://127.0.0.1:1"])
def test_npm_keeps_every_option_when_no_double_dash_is_there(npm: str, options: str) -> None:
    argv = [npm, "exec", "chrome-devtools-mcp", *options.split()]
    assert tab_tenancy.saved_profile_launch(argv) is True


@pytest.mark.asyncio
async def test_a_browser_on_one_saved_profile_stays_shared(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Chrome refuses a second copy on that folder, so a copy per chat would not start."""
    monkeypatch.setattr(hazards, "_sink", hazards.HazardLedger(tmp_path / "h.json"))
    backend, *_ = await _two_chats(tmp_path, None)
    caller_scope.note_saved_profile(backend, ["chrome-devtools-mcp", "--no-page-id-routing"])
    caller_scope.note_tools_list(
        backend, backend_pending("tools/list"), {"result": {"tools": _selected_page_tools()}}
    )
    assert backend.dead_reason is None
    key = backend.pool_key
    identity = hazards.launch_identity(
        key.command_args_hash, key.effective_env_hash, key.binary_version
    )
    assert hazards.retreat_codes(key.server_name, identity) == ()


@pytest.mark.asyncio
@pytest.mark.parametrize("extra", [[], ["--isolated"]])
async def test_a_started_backend_knows_its_saved_profile(tmp_path: Path, extra: list[str]) -> None:
    args = ["-c", "pass", "chrome-devtools-mcp@latest", *extra]
    backend = await spawn_backend(
        _pool_key(), sys.executable, args, dict(os.environ), str(tmp_path)
    )
    await backend.process.wait()
    assert backend._stderr_task is not None
    await backend._stderr_task
    assert caller_scope.state(backend).saved_profile is (not extra)
