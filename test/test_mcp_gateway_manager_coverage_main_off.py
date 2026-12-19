"""Main's own tests for ``test_mcp_gateway_manager_coverage.py``, kept as main has them, run with the runtime fabric off.

The branch rewrote or replaced these in that file for the fabric. Each still holds
with the switch off. The module scaffolding is main's, trimmed to what they use.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from kiro_crew.mcp_gateway import manager as mgr
from kiro_crew.testing.ids import UNALLOCATABLE_PID


@pytest.fixture(autouse=True)
def _switch_off(_floor_monkeypatch):
    """Main's tests: the runtime fabric stays off here, even in a run that turns it on."""
    _floor_monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")


def _manager(tmp_path, **spec):
    return mgr.GatewayManager(mgr.GatewaySpec(socket_path=tmp_path / "gw.sock", **spec))


def _double_transport(
    monkeypatch, *, reply=None, connect_error=None, drain_error=None, close_error=None
):
    """Point ``transport.connect`` at an in-process pair (a real ``StreamReader``); return the writer."""
    writer = SimpleNamespace(
        write=Mock(),
        close=Mock(),
        drain=AsyncMock(side_effect=drain_error),
        wait_closed=AsyncMock(side_effect=close_error),
    )

    async def connect(_path, **_kwargs):
        if connect_error is not None:
            raise connect_error
        reader = asyncio.StreamReader()
        if reply is not None:
            reader.feed_data(reply)
        reader.feed_eof()
        return reader, writer

    monkeypatch.setattr(mgr.transport, "connect", connect)
    return writer


# (client call, a well-formed reply to it, what it returns for that reply, what it returns when nothing answers)
_CLIENTS = [
    pytest.param(lambda m: m._ping_raw(), b'{"type":"pong"}\n', {"type": "pong"}, None, id="ping"),
    pytest.param(lambda m: m.stats(), b'{"type":"stats"}\n', {"type": "stats"}, {}, id="stats"),
    pytest.param(
        lambda m: m._control_roundtrip({"type": "x"}),
        b'{"type":"ok"}\n',
        {"type": "ok"},
        None,
        id="control",
    ),
]


# ── start(): the guards, and the two ways a daemon this manager did not spawn ends up adopted ──


# ── _spawn_and_confirm(): a daemon that cannot be confirmed is terminated, not leaked ──


# ── _spawn_once(): the daemon's argv, and the log it writes to ──


async def _spawn_argv(monkeypatch, tmp_path, *, watch=(), **spec):
    """Run ``_spawn_once`` against a fake launcher; return the argv it launched and the manager."""
    launched = []

    async def launch(*argv, **_kwargs):
        launched.append(list(argv))
        return SimpleNamespace(returncode=None)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", launch)
    m = _manager(tmp_path, **spec)
    monkeypatch.setattr(m, "_gatewayd_log_path", lambda: tmp_path / "logs" / "mcp-gatewayd.stdout")
    monkeypatch.setattr(m, "_host_memory_mb", lambda: 2048.0)
    monkeypatch.setattr(m, "_credential_watch_paths", lambda: list(watch))
    await m._spawn_once()
    return launched[0], m


def _flag_values(argv, flag):
    return [argv[i + 1] for i, arg in enumerate(argv) if arg == flag]


@pytest.mark.asyncio
async def test_the_daemon_env_carries_agent_env_without_credential_names(monkeypatch, tmp_path):
    """Shared backends inherit the daemon's env, so ``agent.env`` must be in it,
    as it is in a per-chat server's env; a credential name is still scrubbed."""
    from kiro_crew.mcp_gateway import rewriter_env

    envs = []

    async def launch(*_argv, **kwargs):
        envs.append(kwargs["env"])
        return SimpleNamespace(returncode=None)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", launch)
    monkeypatch.setattr(
        rewriter_env,
        "_configured_agent_env",
        lambda: {"PROJECT_MODE": "from-agent-env", "AWS_PROFILE": "work", "GNUPGHOME": "/x"},
    )
    monkeypatch.setenv("PROJECT_MODE", "inherited")
    m = _manager(tmp_path)
    monkeypatch.setattr(m, "_gatewayd_log_path", lambda: tmp_path / "logs" / "mcp-gatewayd.stdout")
    monkeypatch.setattr(m, "_host_memory_mb", lambda: 2048.0)
    monkeypatch.setattr(m, "_credential_watch_paths", lambda: [])
    await m._spawn_once()

    assert envs[0]["PROJECT_MODE"] == "from-agent-env"
    assert envs[0]["AWS_PROFILE"] == "work"
    assert "GNUPGHOME" not in envs[0]


_MIB = 1024 * 1024


# ── _request_stand_down(): what the frame claims, and what a spent budget decides ──


@pytest.mark.asyncio
@pytest.mark.parametrize(("lock_free", "outcome"), [(True, mgr._RELEASED), (False, mgr._DRAINING)])
async def test_a_spent_stand_down_budget_is_judged_by_one_last_lock_check(
    monkeypatch, tmp_path, lock_free, outcome
):
    m = _manager(tmp_path)
    monkeypatch.setattr(m, "_control_roundtrip", AsyncMock(return_value={"type": "standing-down"}))
    monkeypatch.setattr(mgr, "_SHUTDOWN_GRACE_SECS", 0.0)
    checked = Mock(return_value=lock_free)
    monkeypatch.setattr(mgr.transport, "singleton_lock_free", checked)

    assert await m._request_stand_down(["CORE"]) == outcome
    checked.assert_called_once_with(m.socket_path)  # the budget was spent already: no polling


# ── _terminate_process(): SIGTERM, then SIGKILL, then the backends it orphaned ──


def _proc(waits, term_error=None, kill_error=None):
    """A daemon handle whose successive ``wait()`` calls either return or run out of time."""
    outcomes = iter(waits)

    async def wait():
        if next(outcomes) == "timeout":
            raise asyncio.TimeoutError
        return 0

    return SimpleNamespace(
        pid=UNALLOCATABLE_PID,
        returncode=None,
        wait=wait,
        send_signal=Mock(side_effect=term_error),
        kill=Mock(side_effect=kill_error),
    )
