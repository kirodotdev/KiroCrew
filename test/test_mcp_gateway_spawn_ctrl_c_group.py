"""gatewayd and each pooled backend get their own Windows process group.

Windows ignores ``start_new_session``, so without ``CREATE_NEW_PROCESS_GROUP``
both share the console of a gateway run in the foreground, and a Ctrl+C typed
there ends them before the gateway's stop path does: gatewayd exits, the
watchdog can respawn it, and the backends end before the stop reaches them.
The flag is 0 on POSIX, so the tests pin a stand-in value to see it reach
each spawn on every OS.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from kiro_crew import platform_compat
from kiro_crew.mcp_gateway import rewriter_env
from kiro_crew.mcp_gateway.backend import spawn_backend
from kiro_crew.mcp_gateway.manager import GatewayManager, GatewaySpec
from kiro_crew.mcp_gateway.pool import PoolKey

# The real Windows value; any non-zero stand-in would do.
_FLAG = 0x200


class _SpawnCaptured(RuntimeError):
    """Raised from the fake spawn once it has seen the spawn's keywords."""


def _capturing_spawn(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    seen: dict[str, Any] = {}

    async def _fake_spawn(*_argv: str, **kwargs: Any) -> None:
        seen.update(kwargs)
        raise _SpawnCaptured

    monkeypatch.setattr(platform_compat, "CREATE_NEW_PROCESS_GROUP", _FLAG)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", _fake_spawn)
    return seen


def test_gatewayd_is_spawned_in_its_own_process_group(
    monkeypatch, tmp_path: Path, short_sock_dir: Path
) -> None:
    seen = _capturing_spawn(monkeypatch)
    monkeypatch.setattr(rewriter_env, "_configured_agent_env", lambda: {})
    manager = GatewayManager(GatewaySpec(socket_path=short_sock_dir / "gateway.sock"))
    monkeypatch.setattr(manager, "_gatewayd_log_path", lambda: tmp_path / "gatewayd.stdout")
    monkeypatch.setattr(manager, "_credential_watch_paths", lambda: [])

    with pytest.raises(_SpawnCaptured):
        asyncio.run(manager._spawn_once())

    assert seen.get("creationflags") == _FLAG
    assert seen.get("start_new_session") is True


def test_a_pooled_backend_is_spawned_in_its_own_process_group(monkeypatch, tmp_path: Path) -> None:
    seen = _capturing_spawn(monkeypatch)
    key = PoolKey(
        server_name="example-mcp",
        command_args_hash="cah",
        effective_env_hash="eeh",
        work_dir=str(tmp_path),
        binary_version="1.0",
        os_uid=1000,
    )

    with pytest.raises(_SpawnCaptured):
        asyncio.run(spawn_backend(key, "example-mcp", ["--stdio"], {}, str(tmp_path)))

    assert seen.get("creationflags") == _FLAG
    assert seen.get("start_new_session") is True
