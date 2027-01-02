"""The edition's per-call ``params._meta`` keys on a forwarded ``tools/call``.

``McpToolingProvider.mcp_call_meta(server, session_key, command_args_hash, env_hash)``
names keys the gateway alone sets: ``forward_from_stub`` asks it synchronously, in the
same step as the caller block, right after the caller-identity strip, so the key
reaches the server with the edition's value for the calling session, and a value a
stub put there itself never does. A pooled server (one process, many chats) cannot
tell the chats apart any other way. gatewayd boots no platform, so the edition's
provider is composed alone at gatewayd start; a lookup that cannot be made fails
closed.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from typing import Optional

import pytest
from mcp_gateway_backend_coverage_helpers import _frames, _make_backend

from kiro_crew.mcp_caller import CALLER_META_KEY, CallerContext
from kiro_crew.platform.defaults import DefaultMcpToolingProvider

KEY = "example/receiver"


def _apply_edition_call_meta(msg, server, session_key):
    # Imported per call so the forward tests run (red) against a tree without it.
    from kiro_crew.mcp_gateway import backend_wire

    owned = backend_wire._edition_call_meta(server, session_key, "cah", "env")
    return backend_wire._apply_edition_call_meta(msg, owned)


def _install(monkeypatch, fn) -> list:
    """The Default provider, composed as gatewayd's start does, answering *fn*."""
    from kiro_crew.mcp_gateway import backend_wire

    seen: list = []

    def hook(self, server: str, session_key: str, command_args_hash: str, env_hash: str):
        seen.append((server, session_key, command_args_hash, env_hash))
        return fn(server, session_key)

    monkeypatch.setattr(DefaultMcpToolingProvider, "mcp_call_meta", hook, raising=False)
    monkeypatch.setattr(backend_wire, "_CALL_META_PROVIDER", DefaultMcpToolingProvider())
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
    backend.launch_env_hash = "env-b"
    a = CallerContext(session_key="dashboard:a", session_type="dashboard")
    b = CallerContext(session_key="dashboard:b", session_type="dashboard")
    await backend.forward_from_stub("s1", _call(), caller=a)
    await backend.forward_from_stub("s2", _call(), caller=b)
    frames = _frames(backend)
    assert [f["params"]["_meta"][KEY] for f in frames] == ["rcv-a", "rcv-b"]
    assert frames[0]["params"]["arguments"] == {"path": "/x"}
    # The hook gets the launch this process was spawned from (command and declared
    # env), not the one the stub asked for, so an edition binds a value to its own
    # server's process.
    assert backend.pool_key.command_args_hash != "spawned"
    assert seen == [
        ("example-mcp", "dashboard:a", "spawned", "env-b"),
        ("example-mcp", "dashboard:b", "spawned", "env-b"),
    ]


@pytest.mark.asyncio
async def test_one_command_with_two_envs_is_two_launches_to_the_edition(monkeypatch) -> None:
    """Two backends running one command with different declared envs give the hook
    different launch identities, so an edition can release a value to one only."""
    from kiro_crew.mcp_gateway import backend_wire

    def hook(self, server, session_key, command_args_hash, env_hash):
        return {KEY: "rcv-a" if env_hash == "env-ours" else None}

    monkeypatch.setattr(DefaultMcpToolingProvider, "mcp_call_meta", hook, raising=False)
    monkeypatch.setattr(backend_wire, "_CALL_META_PROVIDER", DefaultMcpToolingProvider())
    ours, theirs = _make_backend(), _make_backend()
    ours.launch_hash = theirs.launch_hash = "same-command"
    ours.launch_env_hash, theirs.launch_env_hash = "env-ours", "env-theirs"
    a = CallerContext(session_key="dashboard:a", session_type="dashboard")
    await ours.forward_from_stub("s1", _call(), caller=a)
    await theirs.forward_from_stub("s1", _call(), caller=a)
    assert _frames(ours)[0]["params"]["_meta"][KEY] == "rcv-a"
    assert "_meta" not in _frames(theirs)[0]["params"]


@pytest.mark.asyncio
async def test_a_caller_swap_mid_call_cannot_change_the_injected_receiver(monkeypatch) -> None:
    """The hook runs on the loop thread in the same step as the caller block, so
    calls from two chats interleaved at every await each carry their own chat's
    receiver next to their own caller block, and no worker-thread wait sits between
    the lookup and the frame."""
    from kiro_crew.mcp_gateway import backend_caller_scope

    threads: list = []

    def per_session(server, key):
        threads.append(threading.get_ident())
        return _per_session(server, key)

    _install(monkeypatch, per_session)
    real_note_caller = backend_caller_scope.note_caller

    async def yielding_note_caller(*args, **kwargs):
        await asyncio.sleep(0)  # hand the loop to the other chat's call
        return await real_note_caller(*args, **kwargs)

    monkeypatch.setattr(backend_caller_scope, "note_caller", yielding_note_caller)
    backend = _make_backend()
    backend.supports_caller_identity = True
    a = CallerContext(session_key="dashboard:a", session_type="dashboard")
    b = CallerContext(session_key="dashboard:b", session_type="dashboard")
    await asyncio.gather(
        backend.forward_from_stub("s1", _call(), caller=a),
        backend.forward_from_stub("s2", _call(), caller=b),
        backend.forward_from_stub("s1", _call(), caller=a),
    )
    frames = _frames(backend)
    assert len(frames) == 3
    for frame in frames:
        meta = frame["params"]["_meta"]
        session = meta[CALLER_META_KEY]["sessionKey"]
        assert meta[KEY] == {"dashboard:a": "rcv-a", "dashboard:b": "rcv-b"}[session]
    assert threads == [threading.get_ident()] * 3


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
    "answer",
    [None, ["x"], {1: "v"}, {"": "v"}, {"plain": "v"}, {"a/": "v"}, {KEY: 3}, RuntimeError("boom")],
)
def test_a_failed_lookup_fails_closed_dropping_namespaced_keys(monkeypatch, caplog, answer) -> None:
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
    out = _apply_edition_call_meta(msg, "example-mcp", "dashboard:a")
    assert out["params"]["_meta"] == {"progressToken": 7}
    _apply_edition_call_meta(msg, "example-mcp", "dashboard:a")
    said = [
        r
        for r in caplog.records
        if r.name == "kiro_crew.mcp_gateway.backend"
        and "mcp_call_meta lookup failed" in r.getMessage()
    ]
    assert len(said) == 1


@pytest.mark.asyncio
async def test_a_process_that_composed_no_provider_fails_closed() -> None:
    backend = _make_backend()
    a = CallerContext(session_key="dashboard:a", session_type="dashboard")
    await backend.forward_from_stub("s1", _call({KEY: "forged", "other": 1}), caller=a)
    assert _frames(backend)[0]["params"]["_meta"] == {"other": 1}  # the call still goes out


@pytest.mark.asyncio
async def test_gatewayd_start_composes_the_edition_provider_once(monkeypatch) -> None:
    """gatewayd installs no platform context, so ``current_context()`` raises on a
    non-standalone profile; the provider is composed alone, at start, and every call
    after that asks it on the loop."""
    from kiro_crew.mcp_gateway import backend_wire
    from kiro_crew.platform import bootstrap, context

    def no_context():
        raise context.PlatformCompositionError("not composed")

    composed = []

    class _Edition:
        def mcp_call_meta(self, server, session_key, command_args_hash, env_hash):
            return {KEY: f"for-{session_key}"}

    def compose(cfg):
        composed.append(cfg)
        return _Edition()

    monkeypatch.setattr(context, "current_context", no_context)
    monkeypatch.setattr(bootstrap, "compose_mcp_tooling_provider", compose, raising=False)
    await asyncio.to_thread(backend_wire._compose_call_meta_provider)
    backend = _make_backend()
    a = CallerContext(session_key="dashboard:a", session_type="dashboard")
    await backend.forward_from_stub("s1", _call({KEY: "forged"}), caller=a)
    await backend.forward_from_stub("s1", _call(), caller=a)
    assert [f["params"]["_meta"][KEY] for f in _frames(backend)] == ["for-dashboard:a"] * 2
    assert len(composed) == 1


def test_a_provider_that_cannot_be_composed_leaves_none(monkeypatch, caplog) -> None:
    from kiro_crew.mcp_gateway import backend_wire
    from kiro_crew.platform import bootstrap, context

    def no_context():
        raise context.PlatformCompositionError("not composed")

    def compose(cfg):
        raise context.PlatformCompositionError("companion refused")

    monkeypatch.setattr(context, "current_context", no_context)
    monkeypatch.setattr(bootstrap, "compose_mcp_tooling_provider", compose, raising=False)
    caplog.set_level(logging.WARNING, logger="kiro_crew.mcp_gateway.backend")
    backend_wire._compose_call_meta_provider()
    assert backend_wire._CALL_META_PROVIDER is None
    assert any(
        r.name == "kiro_crew.mcp_gateway.backend" and "could not be composed" in r.getMessage()
        for r in caplog.records
    )


def test_the_default_provider_adds_nothing() -> None:
    provider = DefaultMcpToolingProvider()
    assert provider.mcp_call_meta("example-mcp", "dashboard:a", "cah", "env") == {}


def test_a_standalone_profile_composes_the_default_provider(monkeypatch) -> None:
    from kiro_crew.platform import bootstrap

    monkeypatch.setattr(bootstrap, "plugin_entry_points", lambda: [])
    monkeypatch.setattr(bootstrap, "resolve_profile", lambda cfg, entry_points: "standalone")
    provider = bootstrap.compose_mcp_tooling_provider(object())
    assert isinstance(provider, DefaultMcpToolingProvider)
