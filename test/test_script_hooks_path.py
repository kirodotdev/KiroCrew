"""Tests for the PATH a script hook runs with."""

from __future__ import annotations

import os
import sys

import pytest

from kiro_crew.hooks import (
    HOOK_EVENT_USER_PROMPT_SUBMIT,
    ScriptHook,
    run_script_hook,
)


def _hook(hook_id: str) -> ScriptHook:
    return ScriptHook(
        id=hook_id,
        name=hook_id,
        event=HOOK_EVENT_USER_PROMPT_SUBMIT,
        command="echo ok",
    )


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX PATH layout")
@pytest.mark.asyncio
async def test_the_tool_dirs_follow_the_inherited_path(monkeypatch, tmp_path):
    """A bare gateway PATH keeps its entries first and gains ~/.local/bin after them."""
    from kiro_crew import hooks as script_hooks

    local_bin = tmp_path / ".local" / "bin"
    local_bin.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    built: list[str] = []
    real = getattr(script_hooks, "_hook_path", None)

    def path_spy(inherited):
        result = real(inherited)
        built.append(result)
        return result

    if real is not None:
        monkeypatch.setattr(script_hooks, "_hook_path", path_spy)
    await run_script_hook(_hook("ordered"), "ctx")

    assert built, "the hook PATH was never built from the inherited PATH"
    dirs = built[0].split(os.pathsep)
    assert dirs[:2] == ["/usr/bin", "/bin"]
    assert str(local_bin) in dirs[2:]


@pytest.mark.asyncio
async def test_the_tool_dir_probe_runs_off_the_loop_and_the_snapshot_on_it(monkeypatch):
    """The allowlist snapshot stays on the event loop; the PATH probe runs on the hook hop pool."""
    import threading

    from kiro_crew import hooks as script_hooks

    loop_thread = threading.get_ident()
    env_threads: list[int] = []
    path_threads: list[int] = []
    path_names: list[str] = []
    real_env = script_hooks._hook_subprocess_env
    real_path = script_hooks._hook_path

    def env_spy(*args, **kwargs):
        env_threads.append(threading.get_ident())
        return real_env(*args, **kwargs)

    def path_spy(*args, **kwargs):
        path_threads.append(threading.get_ident())
        path_names.append(threading.current_thread().name)
        return real_path(*args, **kwargs)

    monkeypatch.setattr(script_hooks, "_hook_subprocess_env", env_spy)
    monkeypatch.setattr(script_hooks, "_hook_path", path_spy)
    await run_script_hook(_hook("threads"), "ctx")

    assert env_threads == [loop_thread]
    assert path_threads and loop_thread not in path_threads
    assert all(name.startswith("mc-hookhop") for name in path_names)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX PATH layout")
def test_an_inherited_empty_path_entry_is_kept(monkeypatch, tmp_path):
    """An empty PATH entry (the cwd) is not dropped when user dirs are added."""
    from kiro_crew.hooks import _hook_path

    monkeypatch.setenv("HOME", str(tmp_path))

    assert _hook_path("/usr/bin::/bin").startswith("/usr/bin::/bin")


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX PATH layout")
def test_an_explicitly_empty_path_is_kept(monkeypatch, tmp_path):
    """A set but empty PATH (the shell's cwd search) is kept, not replaced by defpath."""
    from kiro_crew.hooks import _hook_path

    monkeypatch.setenv("HOME", str(tmp_path))

    # The defpath fallback would start with an absolute dir; "" is the cwd.
    assert _hook_path("").split(os.pathsep)[0] == ""


@pytest.mark.asyncio
async def test_an_unset_path_stays_unset(monkeypatch):
    """With the gateway's PATH unset, the hook env has no PATH, as on main."""
    from kiro_crew import hooks as script_hooks

    monkeypatch.delenv("PATH", raising=False)
    real_env = script_hooks._hook_subprocess_env
    built: list[dict] = []

    def env_spy(*args, **kwargs):
        env = real_env(*args, **kwargs)
        built.append(env)
        return env

    monkeypatch.setattr(script_hooks, "_hook_subprocess_env", env_spy)
    await run_script_hook(_hook("unset"), "ctx")

    assert built, "the hook env was never built"
    assert "PATH" not in built[0]
