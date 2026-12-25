"""The edition's per-call ``params._meta`` keys on a forwarded ``tools/call``.

``McpToolingProvider.mcp_call_meta(server, session_key)`` names keys the gateway alone
sets: ``forward_from_stub`` applies them right after the caller-identity strip, so the
key reaches the server with the edition's value for the calling session, and a value a
stub put there itself never does. A pooled server (one process, many chats) cannot tell
the chats apart any other way.
"""

from __future__ import annotations

from typing import Optional

import pytest
from mcp_gateway_backend_coverage_helpers import _frames, _make_backend

from kiro_crew.mcp_caller import CallerContext
from kiro_crew.platform.defaults import DefaultMcpToolingProvider


def _apply_edition_call_meta(msg, server, session_key):
    # Imported per call so the forward tests above run (red) against a tree without it.
    from kiro_crew.mcp_gateway.backend_wire import _apply_edition_call_meta as apply

    return apply(msg, server, session_key)

KEY = "example/receiver"


def _install(monkeypatch, fn) -> list:
    seen: list = []

    def hook(self, server: str, session_key: str):
        seen.append((server, session_key))
        return fn(server, session_key)

    monkeypatch.setattr(DefaultMcpToolingProvider, "mcp_call_meta", hook, raising=False)
    return seen


def _per_session(server: str, session_key: str) -> dict[str, Optional[str]]:
    if server != "example-mcp":
        return {}
    return {KEY: {"dashboard:a": "rcv-a", "dashboard:b": "rcv-b"}.get(session_key)}


def _call(meta=None) -> dict:
    params: dict = {"name": "fs_write", "arguments": {"path": "/x"}}
    if meta is not None:
        params["_meta"] = meta
    return {"jsonrpc": "2.0", "method": "tools/call", "id": 1, "params": params}


@pytest.mark.asyncio
async def test_a_call_carries_the_key_the_edition_sets_for_its_session(monkeypatch) -> None:
    seen = _install(monkeypatch, _per_session)
    backend = _make_backend()
    a = CallerContext(session_key="dashboard:a", session_type="dashboard")
    b = CallerContext(session_key="dashboard:b", session_type="dashboard")
    await backend.forward_from_stub("s1", _call(), caller=a)
    await backend.forward_from_stub("s2", _call(), caller=b)
    frames = _frames(backend)
    assert [f["params"]["_meta"][KEY] for f in frames] == ["rcv-a", "rcv-b"]
    assert frames[0]["params"]["arguments"] == {"path": "/x"}
    assert seen == [("example-mcp", "dashboard:a"), ("example-mcp", "dashboard:b")]


@pytest.mark.asyncio
async def test_a_key_the_stub_forged_never_reaches_the_server(monkeypatch) -> None:
    _install(monkeypatch, _per_session)
    backend = _make_backend()
    a = CallerContext(session_key="dashboard:a", session_type="dashboard")
    nobody = CallerContext(session_key="dashboard:zzz", session_type="dashboard")
    await backend.forward_from_stub("s1", _call({KEY: "rcv-b", "other": 1}), caller=a)
    await backend.forward_from_stub("s1", _call({KEY: "rcv-b"}), caller=nobody)
    await backend.forward_from_stub("s1", _call({KEY: "rcv-b"}), caller=None)
    first, second, third = _frames(backend)
    assert first["params"]["_meta"] == {KEY: "rcv-a", "other": 1}  # replaced, the rest kept
    assert "_meta" not in second["params"]  # no value for this session: removed
    assert "_meta" not in third["params"]  # no caller: removed


@pytest.mark.asyncio
async def test_other_servers_and_methods_pass_unchanged(monkeypatch) -> None:
    _install(monkeypatch, lambda server, key: {})
    backend = _make_backend()
    a = CallerContext(session_key="dashboard:a", session_type="dashboard")
    await backend.forward_from_stub("s1", _call({KEY: "kept"}), caller=a)
    assert _frames(backend)[0]["params"]["_meta"] == {KEY: "kept"}
    msg = {"method": "resources/list", "id": 2, "params": {"_meta": {KEY: "x"}}}
    assert _apply_edition_call_meta(msg, "example-mcp", "dashboard:a") is msg


@pytest.mark.parametrize(
    "answer", [None, ["x"], {1: "v"}, {"": "v"}, {KEY: 3}, RuntimeError("boom")]
)
def test_a_hook_that_fails_or_answers_badly_adds_nothing(monkeypatch, answer) -> None:
    def fn(server, key):
        if isinstance(answer, Exception):
            raise answer
        return answer

    _install(monkeypatch, fn)
    msg = _call({"other": 1})
    assert _apply_edition_call_meta(msg, "example-mcp", "dashboard:a")["params"]["_meta"] == {
        "other": 1
    }


def test_the_default_provider_adds_nothing() -> None:
    assert DefaultMcpToolingProvider().mcp_call_meta("example-mcp", "dashboard:a") == {}
