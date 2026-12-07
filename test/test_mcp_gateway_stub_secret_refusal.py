"""A confined chat's stub names why a ``secret://`` server is not available.

Such a server cannot run per chat (only the gateway reads the vault), and a
server that exits at start is dropped from the session's catalogue with no
reason. The stub instead answers the handshake, lists one tool whose
description is the reason, and fails every tool call with it
(``stub_link._serve_refusal`` with a reason). It does so both when the
session is marked per chat (``session_confinement.PER_CHAT_ENV``) and when
gatewayd refuses the Register from inside a confined runtime (class
``isolation``).
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from kiro_crew.mcp_gateway import stub as stub_mod
from kiro_crew.mcp_gateway import stub_link
from kiro_crew.mcp_gateway.session_confinement import PER_CHAT_ENV
from kiro_crew.mcp_gateway.stub_bridge import StubSession


class _Execed(Exception):
    """Stands in for the process image the fallback would exec."""


def _secret_server_argv(tmp_path: Path) -> list[str]:
    env_file = tmp_path / "env.json"
    env_file.write_text(json.dumps({"TOKEN": "secret://vault/token"}), encoding="utf-8")
    return [
        "--server",
        "vaulted",
        "--agent",
        "a",
        "--target-command",
        "srv",
        "--work-dir",
        str(tmp_path),
        "--env-file",
        str(env_file),
    ]


async def _amain_with_init(monkeypatch, argv: list[str]) -> tuple[int, list[dict[str, Any]]]:
    """Run the stub with a harness's first requests on stdin; return its code and replies."""
    frames = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "v9"}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "secret_check"}},
    ]
    lines = [json.dumps(f).encode() + b"\n" for f in frames]

    async def _next_line(self: StubSession) -> bytes:
        return lines.pop(0) if lines else b""

    replies: list[dict[str, Any]] = []
    monkeypatch.setattr(StubSession, "next_line", _next_line)
    monkeypatch.setattr(stub_link, "_write_stdout_line", lambda b: replies.append(json.loads(b)))

    def _no_exec(_args: Any) -> None:
        raise AssertionError("a server that holds secret:// values was started per chat")

    monkeypatch.setattr(stub_mod, "fallback_exec", _no_exec)
    rc = await asyncio.wait_for(stub_mod._amain(argv), timeout=30)
    return rc, replies


def _says_secret(replies: list[dict[str, Any]]) -> None:
    """The handshake succeeds, so the server stays in the catalogue with the reason
    as its instructions, its one tool's description, and every call's result."""
    init, listed, called = replies
    assert init["id"] == 1 and init["result"]["capabilities"] == {"tools": {}}
    (tool,) = listed["result"]["tools"]
    assert tool["name"] == stub_link._UNAVAILABLE_TOOL
    assert called["result"]["isError"] is True
    for message in (
        init["result"]["instructions"],
        tool["description"],
        called["result"]["content"][0]["text"],
    ):
        assert "'vaulted'" in message and "secret://" in message, message


@pytest.mark.asyncio
async def test_a_per_chat_session_names_why_its_secret_server_is_missing(
    monkeypatch, tmp_path
) -> None:
    """A confined session's marked stub: the server answers with the reason instead
    of exiting, and the gateway is never contacted."""

    def _no_gateway(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("a per-chat session's stub contacted the gateway")

    monkeypatch.setenv(PER_CHAT_ENV, "1")
    monkeypatch.setattr(stub_mod, "build_register_payload", _no_gateway)
    monkeypatch.setattr(stub_mod, "handshake", _no_gateway)

    rc, replies = await _amain_with_init(monkeypatch, _secret_server_argv(tmp_path))

    assert rc == 0
    _says_secret(replies)


@pytest.mark.asyncio
async def test_a_confined_register_names_why_its_secret_server_is_missing(
    monkeypatch, tmp_path
) -> None:
    """gatewayd refuses the Register from inside a confined runtime (class isolation)."""
    monkeypatch.delenv(PER_CHAT_ENV, raising=False)

    async def _refused(*_a: Any, **_k: Any) -> Any:
        raise stub_link.FallbackRequestedError("gateway rejected: x", reject_class="isolation")

    async def _no_log(*_a: Any, **_k: Any) -> None:
        return None

    monkeypatch.setattr(stub_mod, "handshake", _refused)
    monkeypatch.setattr(stub_mod, "alog_fallback", _no_log)

    rc, replies = await _amain_with_init(monkeypatch, _secret_server_argv(tmp_path))

    assert rc == 0
    _says_secret(replies)


@pytest.mark.asyncio
async def test_any_other_rejection_still_falls_back(monkeypatch, tmp_path) -> None:
    """Only the isolation class answers with the reason; a compat refusal execs as before."""
    monkeypatch.delenv(PER_CHAT_ENV, raising=False)

    async def _refused(*_a: Any, **_k: Any) -> Any:
        raise stub_link.FallbackRequestedError("gateway rejected: x", reject_class="compat")

    async def _no_log(*_a: Any, **_k: Any) -> None:
        return None

    execs: list[Any] = []

    def _exec(args: Any) -> None:
        execs.append(args.server)
        raise _Execed

    monkeypatch.setattr(stub_mod, "handshake", _refused)
    monkeypatch.setattr(stub_mod, "alog_fallback", _no_log)
    monkeypatch.setattr(stub_mod, "fallback_exec", _exec)

    with pytest.raises(_Execed):
        await asyncio.wait_for(stub_mod._amain(_secret_server_argv(tmp_path)), timeout=30)

    assert execs == ["vaulted"]


@pytest.mark.asyncio
async def test_a_secret_refusal_stub_stops_on_its_stop_signal(monkeypatch) -> None:
    """SIGTERM sets the stop event; the refusal loop exits while stdin stays open."""
    never = asyncio.Event()

    async def _blocked(self: StubSession) -> bytes:
        await never.wait()
        return b""

    monkeypatch.setattr(StubSession, "next_line", _blocked)
    stop = asyncio.Event()
    task = asyncio.ensure_future(
        stub_link._serve_refusal(StubSession(), server="vaulted", reason="why", stop_event=stop)
    )
    stop.set()
    assert await asyncio.wait_for(task, timeout=30) == 0


def test_without_a_reason_the_refusing_stub_still_serves_nothing() -> None:
    """The ``--refuse`` stub's answers are unchanged: no tools, and no reason."""
    listed = stub_link._refusal_reply({"id": 1, "method": "tools/list"}, "srv")
    init = stub_link._refusal_reply({"id": 2, "method": "initialize"}, "srv")
    call = stub_link._refusal_reply({"id": 3, "method": "tools/call"}, "srv")

    assert listed["result"] == {"tools": []}
    assert init["result"]["capabilities"] == {} and "instructions" not in init["result"]
    assert call["error"]["message"] == "MCP server 'srv' serves nothing to this agent"
