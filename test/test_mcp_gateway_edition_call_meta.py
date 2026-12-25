"""The edition's per-call ``params._meta`` keys on a forwarded ``tools/call``.

``McpToolingProvider.mcp_call_meta(server, session_key, command_args_hash)`` names keys the gateway alone
sets: ``forward_from_stub`` applies them right after the caller-identity strip, so the
key reaches the server with the edition's value for the calling session, and a value a
stub put there itself never does. A pooled server (one process, many chats) cannot tell
the chats apart any other way. gatewayd boots no platform, so the edition's provider is
composed alone, off the loop; a lookup that cannot be made fails closed.
"""

from __future__ import annotations

import logging
from typing import Optional

import pytest
from mcp_gateway_backend_coverage_helpers import _frames, _make_backend

from kiro_crew.mcp_caller import CallerContext
from kiro_crew.platform.defaults import DefaultMcpToolingProvider

KEY = "example/receiver"


async def _apply_edition_call_meta(msg, server, session_key):
    # Imported per call so the forward tests run (red) against a tree without it.
    from kiro_crew.mcp_gateway import backend_wire

    owned = await backend_wire._edition_call_meta(server, session_key, "cah")
    return backend_wire._apply_edition_call_meta(msg, owned)


def _install(monkeypatch, fn) -> list:
    seen: list = []

    def hook(self, server: str, session_key: str, command_args_hash: str):
        seen.append((server, session_key, command_args_hash))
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
    backend.launch_hash = "spawned"
    a = CallerContext(session_key="dashboard:a", session_type="dashboard")
    b = CallerContext(session_key="dashboard:b", session_type="dashboard")
    await backend.forward_from_stub("s1", _call(), caller=a)
    await backend.forward_from_stub("s2", _call(), caller=b)
    frames = _frames(backend)
    assert [f["params"]["_meta"][KEY] for f in frames] == ["rcv-a", "rcv-b"]
    assert frames[0]["params"]["arguments"] == {"path": "/x"}
    # The hook also gets the launch this process was spawned from, not the one the
    # stub asked for, so an edition binds a value to its own server's process.
    assert backend.pool_key.command_args_hash != "spawned"
    assert seen == [
        ("example-mcp", "dashboard:a", "spawned"),
        ("example-mcp", "dashboard:b", "spawned"),
    ]


def test_the_launch_hash_is_the_mapping_the_daemon_spawned(monkeypatch) -> None:
    """A stub asking for launch A, with no mapping keyed by A, is served by the bare
    name's mapping B; the backend's launch identity is B's, never A's."""
    import dataclasses

    from mcp_gateway_backend_coverage_helpers import _pool_key

    from kiro_crew.mcp_gateway.daemon.launch import approved_launch_hash
    from kiro_crew.mcp_gateway.hashing import hash_command

    key = dataclasses.replace(_pool_key(), command_args_hash=hash_command("a-mcp", []))
    name = "KIROCREW_MCP_TARGET_EXAMPLE_MCP"
    monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv(name + "__" + key.command_args_hash, raising=False)
    assert approved_launch_hash(key) == ""
    monkeypatch.setenv(name, "b-mcp --stdio")
    assert approved_launch_hash(key) == hash_command("b-mcp", ["--stdio"])
    monkeypatch.setenv(name + "__" + key.command_args_hash, "a-mcp")
    assert approved_launch_hash(key) == key.command_args_hash
    monkeypatch.setenv(name + "__" + key.command_args_hash, "a-mcp 'unclosed")
    assert approved_launch_hash(key) == ""


@pytest.mark.asyncio
async def test_a_backend_that_lost_eligibility_during_the_lookup_is_never_written(
    monkeypatch,
) -> None:
    """The caller's routing check (an owner-port change) is asked again after the
    lookup's await; a backend that failed it refuses the call unsent, for a retry."""
    from kiro_crew.mcp_gateway import backend_caller_scope

    backend = _make_backend()
    moved = []

    def hook(self, server, session_key, command_args_hash):
        moved.append(True)
        return {KEY: "rcv-a"}

    monkeypatch.setattr(DefaultMcpToolingProvider, "mcp_call_meta", hook, raising=False)
    a = CallerContext(session_key="dashboard:a", session_type="dashboard")
    with pytest.raises(Exception) as caught:
        await backend.forward_from_stub(
            "s1", _call(), caller=a, eligible=lambda: "port moved" if moved else ""
        )
    assert backend_caller_scope.never_sent(caught.value)
    assert "port moved" in str(caught.value)
    assert _frames(backend) == [] and backend._pending_requests == {}
    await backend.forward_from_stub("s1", _call(), caller=a, eligible=lambda: "")
    assert _frames(backend)[0]["params"]["_meta"][KEY] == "rcv-a"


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
    assert await _apply_edition_call_meta(msg, "example-mcp", "dashboard:a") is msg


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "answer",
    [None, ["x"], {1: "v"}, {"": "v"}, {"plain": "v"}, {"a/": "v"}, {KEY: 3}, RuntimeError("boom")],
)
async def test_a_failed_lookup_fails_closed_dropping_namespaced_keys(
    monkeypatch, caplog, answer
) -> None:
    """A hook that raises or answers badly must not let a forged
    gateway-owned key through; the gateway cannot tell which keys are its own, so it
    drops every ``prefix/name`` key the stub sent and keeps the plain ones."""

    def fn(server, key):
        if isinstance(answer, Exception):
            raise answer
        return answer

    _install(monkeypatch, fn)
    caplog.set_level(logging.WARNING, logger="kiro_crew.mcp_gateway.backend")
    msg = _call({KEY: "forged", "progressToken": 7})
    out = await _apply_edition_call_meta(msg, "example-mcp", "dashboard:a")
    assert out["params"]["_meta"] == {"progressToken": 7}
    await _apply_edition_call_meta(msg, "example-mcp", "dashboard:a")
    said = [
        r
        for r in caplog.records
        if r.name == "kiro_crew.mcp_gateway.backend"
        and "mcp_call_meta lookup failed" in r.getMessage()
    ]
    assert len(said) == 1


@pytest.mark.asyncio
async def test_a_daemon_with_no_context_composes_the_edition_provider(monkeypatch) -> None:
    """gatewayd installs no platform context, so ``current_context()``
    raises on a non-standalone profile; the provider is composed alone, once."""
    from kiro_crew.platform import bootstrap, context

    def no_context():
        raise context.PlatformCompositionError("not composed")

    composed = []

    class _Edition:
        def mcp_call_meta(self, server, session_key, command_args_hash):
            return {KEY: f"for-{session_key}"}

    def compose(cfg):
        composed.append(cfg)
        return _Edition()

    monkeypatch.setattr(context, "current_context", no_context)
    monkeypatch.setattr(bootstrap, "compose_mcp_tooling_provider", compose, raising=False)
    backend = _make_backend()
    a = CallerContext(session_key="dashboard:a", session_type="dashboard")
    await backend.forward_from_stub("s1", _call({KEY: "forged"}), caller=a)
    await backend.forward_from_stub("s1", _call(), caller=a)
    assert [f["params"]["_meta"][KEY] for f in _frames(backend)] == ["for-dashboard:a"] * 2
    assert len(composed) == 1


@pytest.mark.asyncio
async def test_a_provider_that_cannot_be_composed_fails_closed(monkeypatch) -> None:
    from kiro_crew.platform import bootstrap, context

    def no_context():
        raise context.PlatformCompositionError("not composed")

    def compose(cfg):
        raise context.PlatformCompositionError("companion refused")

    monkeypatch.setattr(context, "current_context", no_context)
    monkeypatch.setattr(bootstrap, "compose_mcp_tooling_provider", compose, raising=False)
    backend = _make_backend()
    a = CallerContext(session_key="dashboard:a", session_type="dashboard")
    await backend.forward_from_stub("s1", _call({KEY: "forged", "other": 1}), caller=a)
    assert _frames(backend)[0]["params"]["_meta"] == {"other": 1}  # the call still goes out


@pytest.mark.asyncio
async def test_the_lookup_runs_before_the_call_is_pending(monkeypatch) -> None:
    """No await sits between registering the call as pending and writing it, so a
    backend-gone broadcast cannot miss the call's replay: the lookup runs first."""
    backend = _make_backend()
    pending_during_lookup = []

    def hook(self, server, session_key, command_args_hash):
        pending_during_lookup.append(dict(backend._pending_requests))
        return {KEY: "rcv-a"}

    monkeypatch.setattr(DefaultMcpToolingProvider, "mcp_call_meta", hook, raising=False)
    a = CallerContext(session_key="dashboard:a", session_type="dashboard")
    await backend.forward_from_stub("s1", _call(), caller=a)
    assert pending_during_lookup == [{}]
    assert _frames(backend)[0]["params"]["_meta"][KEY] == "rcv-a"


def test_the_default_provider_adds_nothing() -> None:
    assert DefaultMcpToolingProvider().mcp_call_meta("example-mcp", "dashboard:a", "cah") == {}


def test_a_standalone_profile_composes_the_default_provider(monkeypatch) -> None:
    from kiro_crew.platform import bootstrap

    monkeypatch.setattr(bootstrap, "plugin_entry_points", lambda: [])
    monkeypatch.setattr(bootstrap, "resolve_profile", lambda cfg, entry_points: "standalone")
    provider = bootstrap.compose_mcp_tooling_provider(object())
    assert isinstance(provider, DefaultMcpToolingProvider)
