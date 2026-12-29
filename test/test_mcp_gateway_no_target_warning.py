"""The daemon's "no target" warnings name the reason the refusal carries.

A ``_TargetUnknown`` reaches two warnings: the ``ensure_backend`` pre-flight and
the legacy lazy spawn that follows a forwarded frame. It is raised for five
reasons, and only one of them is a daemon whose target env has no entry for the
server. Each case here drives the daemon's own connection handler and its own
``_acquire_backend`` up to the real raise site, then reads the warning.

Two properties are pinned:

* the warning names the reason of that raise site, and names a target env older
  than the current ``stub_servers`` set only when the env has no entry;
* the ``rejected`` reply and its audit reason are the exception's own text, byte
  for byte, whatever the warning says. A sandbox refusal built from another
  exception still sends that exception's message on the wire, and the warning
  carries the error's class only.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path
from typing import Any, Callable, Optional
from unittest.mock import AsyncMock

import pytest
from test_mcp_gateway_spawn_gate import peer_ok  # noqa: F401 - the confirmed-peer fixture
from test_mcp_gateway_spawn_gate import (
    _admission,
    _await_state,
    _FakeWriter,
    _register_frame,
    _ScriptedReader,
    _within_ceiling,
)

from kiro_crew import platform_compat
from kiro_crew.mcp_gateway import backend as backend_mod
from kiro_crew.mcp_gateway import gatewayd as gw
from kiro_crew.mcp_gateway.hashing import hash_command
from kiro_crew.mcp_gateway.pool import BackendPool, PoolKey
from kiro_crew.platform.context import PlatformCompositionError

#: Opts this module out of the conftest guard that spawns backends unwrapped: the
#: sandbox cases read the refusal the real wrap raises.
BACKEND_SANDBOX = True
#: Opts this module out of the conftest fixture that approves every gatewayd
#: launch: one case reads the refusal of a launch nobody approved.
ENFORCE_LAUNCH_APPROVAL = True

_SERVER = "demo-mcp"
_TARGET_ENV = "KIROCREW_MCP_TARGET_DEMO_MCP"
_COMMAND = "demo-mcp-server"
#: What the nested error says. It stands for text a companion package wrote.
_NESTED_MESSAGE = "profile resolved to 'enterprise' NESTED-MESSAGE-SENTINEL"
#: What a declared env key holds. The refusals name the key, never this.
_DECLARED_VALUE = "/opt/DECLARED-VALUE-SENTINEL.so"
#: The word a warning uses to name a target env older than the stub set.
_DRIFT_CLAIM = "predate"

Resolver = Callable[[PoolKey], Optional[tuple[str, list[str], dict[str, str], str]]]


def _target(pool_key: PoolKey, **env: str) -> tuple[str, list[str], dict[str, str], str]:
    return _COMMAND, [], dict(env), pool_key.work_dir


def _always(pool_key: PoolKey) -> tuple[str, list[str], dict[str, str], str]:
    return _target(pool_key)


def _withdrawn_before_the_fork() -> Resolver:
    """A target on the first resolution and none on the one before the fork."""
    calls: list[PoolKey] = []

    def resolve(pool_key: PoolKey) -> Optional[tuple[str, list[str], dict[str, str], str]]:
        calls.append(pool_key)
        return _target(pool_key) if len(calls) == 1 else None

    return resolve


def _agent_socket_withdrawn_before_the_fork() -> Resolver:
    """The ssh-agent socket offered on the first resolution and not on the second."""
    calls: list[PoolKey] = []

    def resolve(pool_key: PoolKey) -> tuple[str, list[str], dict[str, str], str]:
        calls.append(pool_key)
        return (
            _target(pool_key, SSH_AUTH_SOCK="/run/agent.sock")
            if len(calls) == 1
            else _always(pool_key)
        )

    return resolve


def _spawn_through_the_sandbox(env: dict[str, str]) -> Callable[..., Any]:
    """A ``spawn_backend`` that stops at the real sandbox wrap, which refuses."""

    async def spawn(**_kwargs: Any) -> Any:
        # Windows has no OS sandbox and wraps nothing; these cases are the hosts that do.
        with pytest.MonkeyPatch.context() as wraps_here:
            wraps_here.setattr(platform_compat, "IS_WINDOWS", False)
            await backend_mod._sandboxed_backend_argv([_COMMAND], env, None, server=_SERVER)
        raise AssertionError("the sandbox wrap was expected to refuse this launch")

    return spawn


def _wrap_answering(monkeypatch: pytest.MonkeyPatch, answer: Callable[[list[str]], list[str]]):
    """The sandbox wrap, answered without building a sandbox on this host."""
    import kiro_crew.platform.bootstrap as bootstrap
    import kiro_crew.sandbox_spawn as spawn

    async def _wrap(argv: list[str], **_kwargs: Any) -> tuple[list[str], None]:
        return answer(list(argv)), None

    monkeypatch.setattr(bootstrap, "compose_policy_context_unbooted", lambda: None)
    monkeypatch.setattr(spawn, "wrap_argv_async", _wrap)


# Each scenario arranges one raise site and returns (resolver, spawn_backend or None).
Scenario = Callable[[pytest.MonkeyPatch], tuple[Resolver, Optional[Callable[..., Any]]]]


def _no_entry_in_the_daemon_env(monkeypatch: pytest.MonkeyPatch):
    return gw.env_target_resolver, None


def _launch_not_approved(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv(_TARGET_ENV, _COMMAND)
    return gw.env_target_resolver, None


def _approval_changed(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv(_TARGET_ENV, _COMMAND)
    return _withdrawn_before_the_fork(), None


def _agent_socket_changed(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv(_TARGET_ENV, _COMMAND)
    return _agent_socket_withdrawn_before_the_fork(), None


def _loader_variable(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv(_TARGET_ENV, _COMMAND)
    monkeypatch.delenv("LD_PRELOAD", raising=False)
    return _always, _spawn_through_the_sandbox({"LD_PRELOAD": _DECLARED_VALUE})


def _no_sandbox_applies(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv(_TARGET_ENV, _COMMAND)
    _wrap_answering(monkeypatch, lambda argv: argv)
    return _always, _spawn_through_the_sandbox({})


def _sandbox_drops_a_declared_key(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv(_TARGET_ENV, _COMMAND)
    _wrap_answering(monkeypatch, lambda argv: ["/launcher", *argv])
    return _always, _spawn_through_the_sandbox({"AWS_SECRET_ACCESS_KEY": _DECLARED_VALUE})


def _sandbox_cannot_be_built(monkeypatch: pytest.MonkeyPatch):
    """The reported case: the daemon has no platform context to wrap under."""
    import kiro_crew.platform.bootstrap as bootstrap

    def _refuse() -> None:
        raise PlatformCompositionError(_NESTED_MESSAGE)

    monkeypatch.setenv(_TARGET_ENV, _COMMAND)
    monkeypatch.setattr(bootstrap, "compose_policy_context_unbooted", _refuse)
    return _always, _spawn_through_the_sandbox({})


_NO_MAPPING = "no target mapping for server 'demo-mcp'"

#: Only sharing is refused here: the server is still mapped and approved, so
#: the pre-flight reply lets a stub that lost its backend start its own copy.
_SHARING_ONLY = {
    _loader_variable,
    _no_sandbox_applies,
    _sandbox_drops_a_declared_key,
    _sandbox_cannot_be_built,
}


def _reason(scenario: Scenario, wire: str, *, logged: str = "", drift: bool = False, id: str):
    """One raise site: the reply's reason, what the warning says of it (the same
    text unless *logged* is given), and whether it may name a stale target env."""
    return pytest.param(scenario, wire, logged or wire, drift, id=id)


_REASONS = [
    _reason(
        _no_entry_in_the_daemon_env,
        f"{_NO_MAPPING}; set KIROCREW_MCP_TARGET_<SERVER> env var or pass a target_resolver",
        drift=True,
        id="no-entry-in-the-daemon-env",
    ),
    _reason(
        _launch_not_approved,
        f"{_NO_MAPPING}: its launch is not an approved one; review it in MCP Servers > Sharing",
        id="launch-not-approved",
    ),
    _reason(
        _approval_changed,
        "target approval changed for server 'demo-mcp'",
        id="approval-changed-before-the-fork",
    ),
    _reason(
        _agent_socket_changed,
        "ssh-agent socket decision changed for server 'demo-mcp'",
        id="ssh-agent-socket-changed-before-the-fork",
    ),
    _reason(
        _loader_variable,
        f"{_NO_MAPPING}: LD_PRELOAD would load code before the shared sandbox starts; "
        "this server runs per chat",
        id="sandbox-loader-variable",
    ),
    _reason(
        _no_sandbox_applies,
        f"{_NO_MAPPING}: no sandbox applies to a shared backend on this host; "
        "this server runs per chat",
        id="sandbox-does-not-apply",
    ),
    _reason(
        _sandbox_drops_a_declared_key,
        f"{_NO_MAPPING}: the shared sandbox would drop AWS_SECRET_ACCESS_KEY; "
        "this server runs per chat",
        id="sandbox-drops-a-declared-key",
    ),
    _reason(
        _sandbox_cannot_be_built,
        f"{_NO_MAPPING}: no sandbox for a shared backend: {_NESTED_MESSAGE}",
        logged="no sandbox for a shared backend (PlatformCompositionError)",
        id="sandbox-cannot-be-built",
    ),
]

# (the frame after ``register``, the warning's opening, the reply for a reason)
_PATHS = [
    pytest.param(
        {"type": "ensure_backend"},
        "ensure_backend: ",
        lambda reason, late: {
            "type": "rejected",
            "reason": reason,
            "class": "compat",
            "fallback": True,
            **({"late_fallback": True} if late else {}),
        },
        id="pre-flight",
    ),
    pytest.param(
        {"jsonrpc": "2.0", "id": 1, "method": "initialize"},
        "lazy-spawn: ",
        lambda reason, late: {"type": "rejected", "reason": reason},
        id="lazy-spawn",
    ),
]

_every_reason = pytest.mark.parametrize(("scenario", "wire_reason", "logged", "drift"), _REASONS)
_both_paths = pytest.mark.parametrize(("next_frame", "opening", "reply"), _PATHS)


@pytest.fixture(autouse=True)
def _a_clean_daemon(_floor_monkeypatch: pytest.MonkeyPatch):
    """No target entry from the host's env, no declared env to read, empty registries."""
    for name in list(os.environ):
        if name.startswith(("KIROCREW_MCP_TARGET_", "MC_MCP_TARGET_")):
            _floor_monkeypatch.delenv(name)
    _floor_monkeypatch.setattr(gw, "_declared_env_to_forward", lambda k: {})
    _floor_monkeypatch.setattr(gw, "resolve_secret_uris", lambda env, home: (env, []))
    gw._CONN_INDEX.clear()
    gw._STUB_PROBES.clear()
    yield
    gw._CONN_INDEX.clear()
    gw._STUB_PROBES.clear()


async def _refused(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    scenario: Scenario,
    next_frame: dict[str, Any],
) -> tuple[list[bytes], list[tuple[str, str]], str]:
    """Run one connection to its refusal: (replies, audit rows, the warning)."""
    resolver, spawn = scenario(monkeypatch)
    never_spawned = AsyncMock(side_effect=AssertionError("no backend may start"))
    monkeypatch.setattr(gw, "spawn_backend", spawn or never_spawned)
    audits: list[tuple[str, str]] = []
    monkeypatch.setattr(
        gw, "_audit_pool_fallback", lambda *row: audits.append(("fallback", row[-1]))
    )
    monkeypatch.setattr(
        gw, "_audit_pool_rejected", lambda *row: audits.append(("rejected", row[-1]))
    )
    writer = _FakeWriter()
    # The stub keeps its socket open while the daemon acquires, then hangs up.
    hangup = asyncio.Event()
    with caplog.at_level(logging.WARNING, logger=gw.logger.name):
        connection = asyncio.create_task(
            gw._handle_connection(
                _ScriptedReader(
                    _register_frame(
                        server_name=_SERVER, command_args_hash=hash_command(_COMMAND, [])
                    ),
                    next_frame,
                    hangup,
                ),
                writer,
                BackendPool(max_backends=4),
                resolver,
                Path("/tmp/no-target-warning.sock"),
                None,
                admission=_admission(capacity=2, max_procs=0),
            )
        )
        await _await_state(lambda: len(writer.writes) >= 2, "the refusal written")
        hangup.set()
        await _within_ceiling(connection, "the refused connection ending")
    warnings = [
        record.getMessage()
        for record in caplog.records
        if record.name == gw.logger.name and ": no target " in record.getMessage()
    ]
    assert len(warnings) == 1, caplog.text
    return writer.writes[1:], audits, warnings[0]


@pytest.mark.asyncio
@_both_paths
@_every_reason
async def test_the_warning_names_the_reason_of_its_raise_site(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    peer_ok: None,  # noqa: F811
    scenario: Scenario,
    wire_reason: str,
    logged: str,
    drift: bool,
    next_frame: dict[str, Any],
    opening: str,
    reply: Callable[[str, bool], dict[str, Any]],
) -> None:
    _replies, _audits, warning = await _refused(monkeypatch, caplog, scenario, next_frame)
    assert warning.startswith(opening)
    assert logged in warning
    assert (_DRIFT_CLAIM in warning) is drift
    # Neither a declared key's value nor a nested error's message is logged.
    assert "DECLARED-VALUE-SENTINEL" not in caplog.text
    assert "NESTED-MESSAGE-SENTINEL" not in caplog.text


@pytest.mark.asyncio
@_both_paths
@_every_reason
async def test_the_reply_and_its_audit_reason_are_the_refusal_s_own_text(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    peer_ok: None,  # noqa: F811
    scenario: Scenario,
    wire_reason: str,
    logged: str,
    drift: bool,
    next_frame: dict[str, Any],
    opening: str,
    reply: Callable[[str, bool], dict[str, Any]],
) -> None:
    """Fallback-eligible at the pre-flight and terminal on the lazy spawn, for
    every reason, with the whole reason on the wire and in the audit row."""
    replies, audits, _warning = await _refused(monkeypatch, caplog, scenario, next_frame)
    frame = reply(wire_reason, scenario in _SHARING_ONLY)
    assert replies == [json.dumps(frame, separators=(",", ":")).encode("utf-8") + b"\n"]
    assert audits == [("fallback" if frame.get("fallback") else "rejected", wire_reason)]
