"""The cutover's one spawn path (``gateway_cutover.host_tools.run_tool``).

A bare tool is resolved from the trusted system directories and refused when it is not
there; the child's ``PATH`` is pinned to those directories; the spawn goes through the
sandbox chokepoint and fails closed without one; a spawn error, a timeout and an unknown
exit status come back as ``-1``, never raise and never read as success; and a timed-out
or cancelled child is killed and reaped.
"""

from __future__ import annotations

import asyncio
import os
from unittest.mock import AsyncMock

import pytest

from kiro_crew import platform_compat
from kiro_crew.gateway_cutover import host_tools
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

#: The real spawn path. While Dev Fleet's copy ships, the test floor points the module's
#: ``run_tool`` at Dev Fleet's seam (``_cutover_spawns_through_dev_fleet_seam``), so these
#: tests call the function the module defines.
RUN_TOOL = host_tools.run_tool


class _Proc:
    def __init__(self, returncode, out=b"", err=b"", *, hang: bool = False) -> None:
        self.returncode = returncode
        self._out, self._err, self._hang = out, err, hang

    async def communicate(self):
        if self._hang:
            await asyncio.Event().wait()
        return self._out, self._err


@pytest.fixture
def spawned(monkeypatch: pytest.MonkeyPatch) -> dict:
    """Record what reaches the chokepoint and the spawn; answer with ``seen['proc']``."""
    seen: dict = {"proc": _Proc(0, b"out", b"err")}

    async def _prepare(argv, mode, *, env, executor):
        seen["argv"], seen["mode"], seen["env"] = list(argv), mode, dict(env)
        return [*argv], {"PATH": env.get("PATH", "")}, None

    async def _spawn(*argv, **kwargs):
        seen["spawned"] = list(argv)
        return seen["proc"]

    monkeypatch.setattr(host_tools, "sandboxed_spawn_argv_async", _prepare)
    monkeypatch.setattr(host_tools, "create_subprocess_limited", _spawn)
    monkeypatch.setattr(
        platform_compat, "trusted_system_bin_quiet", lambda name: f"/usr/bin/{name}"
    )
    return seen


@pytest.mark.asyncio
async def test_a_bare_tool_runs_from_the_trusted_directory_in_the_sandbox(spawned) -> None:
    assert await RUN_TOOL(["systemctl", "--user", "is-active", "x.service"]) == (0, "out", "err")
    assert spawned["argv"] == ["/usr/bin/systemctl", "--user", "is-active", "x.service"]
    assert spawned["mode"] == "standard"
    assert spawned["spawned"] == spawned["argv"]


@pytest.mark.asyncio
async def test_the_childs_path_is_pinned_to_the_trusted_directories(spawned, monkeypatch) -> None:
    monkeypatch.setenv("PATH", "/home/someone/.local/bin:/usr/bin")
    await RUN_TOOL(["systemd-run", "--user", "--collect", "systemctl", "--user", "restart", "u"])
    trusted = platform_compat.trusted_system_path()
    if trusted is not None:
        assert spawned["env"]["PATH"] == trusted
        assert "/home/someone/.local/bin" not in spawned["env"]["PATH"]


@pytest.mark.asyncio
async def test_a_given_environment_is_the_base_and_path_stays_pinned(spawned) -> None:
    await RUN_TOOL(["/usr/bin/git", "status"], env={"PATH": "/planted/bin", "LANG": "C"})
    assert spawned["argv"][0] == "/usr/bin/git"
    assert spawned["env"]["LANG"] == "C"
    if platform_compat.trusted_system_path() is not None:
        assert spawned["env"]["PATH"] != "/planted/bin"


@pytest.mark.asyncio
async def test_a_tool_outside_the_trusted_directories_runs_nothing(spawned, monkeypatch) -> None:
    monkeypatch.setattr(platform_compat, "trusted_system_bin_quiet", lambda name: None)
    rc, out, err = await RUN_TOOL(["launchctl", "print", "gui/1/x"])
    assert (rc, out) == (-1, "")
    assert "not in a trusted system directory" in err
    assert "argv" not in spawned


@pytest.mark.asyncio
async def test_no_command_runs_nothing(spawned) -> None:
    assert await RUN_TOOL([]) == (-1, "", "no command to run")


@pytest.mark.asyncio
async def test_without_a_sandbox_it_fails_closed(spawned, monkeypatch) -> None:
    async def _refuse(*args, **kwargs):
        raise RuntimeError("no sandbox backend")

    monkeypatch.setattr(host_tools, "sandboxed_spawn_argv_async", _refuse)
    assert await RUN_TOOL(["systemctl", "--user", "cat", "u"]) == (
        -1,
        "",
        "sandbox unavailable: no sandbox backend",
    )
    assert "spawned" not in spawned


@pytest.mark.asyncio
async def test_a_spawn_error_is_an_answer(spawned, monkeypatch) -> None:
    async def _fail(*argv, **kwargs):
        raise OSError("exec format error")

    monkeypatch.setattr(host_tools, "create_subprocess_limited", _fail)
    rc, _out, err = await RUN_TOOL(["systemctl", "--user", "cat", "u"])
    assert rc == -1 and err == "spawn failed: exec format error"


@pytest.mark.asyncio
async def test_an_unknown_exit_status_is_a_failure(spawned) -> None:
    spawned["proc"] = _Proc(None, b"", b"")
    assert (await RUN_TOOL(["systemctl", "--user", "cat", "u"]))[0] == -1


@pytest.mark.asyncio
async def test_a_timeout_kills_and_reaps_the_child(spawned, monkeypatch) -> None:
    spawned["proc"] = _Proc(None, hang=True)
    reaped = AsyncMock()
    monkeypatch.setattr(platform_compat, "kill_and_reap", reaped)
    cmd = ["systemctl", "--user", "show", "u"]
    result = await RUN_TOOL(cmd, timeout=0.05)  # flake-ok: the hung child's timeout is the case
    assert result == (-1, "", "timeout (0.05s)")
    reaped.assert_awaited_once_with(spawned["proc"])


@pytest.mark.asyncio
async def test_a_cancelled_caller_kills_and_reaps_the_child(spawned, monkeypatch) -> None:
    spawned["proc"] = _Proc(None, hang=True)
    reaped = AsyncMock()
    monkeypatch.setattr(platform_compat, "kill_and_reap", reaped)
    task = asyncio.ensure_future(
        RUN_TOOL(["systemctl", "--user", "show", "u"], timeout=FALLBACK_TIMEOUT_SECS)
    )
    await async_wait_until(lambda: "spawned" in spawned, describe=lambda: "the child spawned")
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, FALLBACK_TIMEOUT_SECS)
    reaped.assert_awaited_once_with(spawned["proc"])


def test_the_module_logs_under_the_cutovers_name() -> None:
    assert host_tools.logger.name == "kiro_crew.gateway_cutover"
    assert os.path.basename(host_tools.__file__) == "host_tools.py"


@pytest.mark.asyncio
async def test_only_a_call_that_asks_keeps_the_user_service_manager(monkeypatch) -> None:
    """The gateway's own unit calls name ``keep_session_services``; every other call
    prepares exactly as before, without the keyword."""
    seen: list[dict] = []

    async def _prepare(argv, mode, *, env, executor, **kwargs):
        seen.append(kwargs)
        raise RuntimeError("stop before the spawn")

    monkeypatch.setattr(host_tools, "sandboxed_spawn_argv_async", _prepare)
    monkeypatch.setattr(
        platform_compat, "trusted_system_bin_quiet", lambda name: f"/usr/bin/{name}"
    )
    await RUN_TOOL(["git", "status"])
    await RUN_TOOL(["systemctl", "--user", "is-active", "x.service"], keep_session_services=True)
    assert seen == [{}, {"keep_session_services": True}]
