"""Coverage for ``apps/lifecycle_scripts.run_lifecycle_script``.

The happy path is exercised elsewhere (``test_app_execution.py``); what is pinned
here are the guard and failure paths that decide whether a lifecycle script can
leave anything behind: the execution-boundary denial, a missing app directory,
the timeout tree-kill (including a kill that fails), and the sandbox wrapper's
temp-file cleanup in ``finally``.
"""

from __future__ import annotations

import asyncio
import os
import threading
from pathlib import Path
from typing import Any

import pytest

from kiro_crew import platform_compat
from kiro_crew.apps import lifecycle_scripts, registry


class _Process:
    """Minimal stand-in for the spawned lifecycle-script process."""

    def __init__(self, *, output: bytes = b"", returncode: int = 0, hang: bool = False) -> None:
        self.pid = 4242
        # A hung child has no exit status until something kills it.
        self.returncode: int | None = None if hang else returncode
        self._output = output
        self._hang = hang
        self.killed = False
        self.waited = False
        self.communicate_calls = 0

    async def communicate(self):
        self.communicate_calls += 1
        if self._hang and not self.killed:
            # Still hanging: both the site's own wait and the TERM grace
            # window time out until the SIGKILL escalation lands.
            raise asyncio.TimeoutError
        return self._output, None

    def kill(self) -> None:
        self.killed = True
        self.returncode = -9

    async def wait(self) -> int:
        self.waited = True
        return self.returncode


@pytest.fixture
def admit(monkeypatch, tmp_path):
    """Neutralize the sandbox/admission layer and return the spawn recorder."""
    monkeypatch.setattr(lifecycle_scripts, "apps_dir", lambda: tmp_path)
    monkeypatch.setattr(lifecycle_scripts, "app_execution_denied", lambda *a, **k: None)
    monkeypatch.setattr(lifecycle_scripts, "wrap_argv", lambda argv, **k: (argv, None))
    monkeypatch.setattr(lifecycle_scripts, "cgroup_scope_argv", lambda argv: argv)
    # These tests exercise the POSIX run path (the `/bin/bash` spawn), so pin
    # IS_POSIX regardless of the host that runs them — otherwise the native-
    # Windows guard short-circuits every one of them on a Windows CI runner.
    monkeypatch.setattr(lifecycle_scripts.platform_compat, "IS_POSIX", True)
    monkeypatch.setattr(lifecycle_scripts, "hook_bash", lambda: "/bin/bash")
    calls: list[dict[str, Any]] = []

    def _install(proc: _Process) -> list[dict[str, Any]]:
        async def _spawn(*argv, **kwargs):
            calls.append({"argv": list(argv), "kwargs": kwargs})
            return proc

        monkeypatch.setattr(lifecycle_scripts, "create_subprocess_limited", _spawn)
        return calls

    return _install


@pytest.mark.asyncio
async def test_denied_action_never_spawns(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(lifecycle_scripts, "apps_dir", lambda: tmp_path)
    monkeypatch.setattr(
        lifecycle_scripts, "app_execution_denied", lambda *a, **k: "execution not admitted"
    )

    async def _unexpected(*a, **k):
        pytest.fail("spawned a lifecycle script after denial")

    monkeypatch.setattr(lifecycle_scripts, "create_subprocess_limited", _unexpected)
    result = await lifecycle_scripts.run_lifecycle_script("demo-app", "echo hi")
    assert result == {"output": "execution not admitted", "failed": True, "denied": True}


@pytest.mark.asyncio
async def test_missing_app_directory_fails_without_spawning(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(lifecycle_scripts, "apps_dir", lambda: tmp_path)
    monkeypatch.setattr(lifecycle_scripts, "app_execution_denied", lambda *a, **k: None)

    async def _unexpected(*a, **k):
        pytest.fail("spawned a lifecycle script for a nonexistent app dir")

    monkeypatch.setattr(lifecycle_scripts, "create_subprocess_limited", _unexpected)
    result = await lifecycle_scripts.run_lifecycle_script("absent-app", "echo hi")
    assert result["failed"] is True
    assert "app directory not found" in result["output"]
    assert "denied" not in result


@pytest.mark.asyncio
async def test_app_directory_check_runs_off_the_event_loop(monkeypatch, tmp_path) -> None:
    app_root = tmp_path / "absent-app"
    monkeypatch.setattr(lifecycle_scripts, "apps_dir", lambda: tmp_path)
    monkeypatch.setattr(lifecycle_scripts, "app_execution_denied", lambda *a, **k: None)
    loop_thread = threading.current_thread()
    seen: list[threading.Thread] = []
    real_is_dir = Path.is_dir

    def _recording_is_dir(self: Path) -> bool:
        if self == app_root:
            seen.append(threading.current_thread())
        return real_is_dir(self)

    monkeypatch.setattr(Path, "is_dir", _recording_is_dir)
    result = await lifecycle_scripts.run_lifecycle_script("absent-app", "echo hi")
    assert result["failed"] is True
    assert seen, "the app directory was never checked"
    assert loop_thread not in seen, "the app directory check ran on the event loop thread"


@pytest.mark.asyncio
async def test_a_linked_app_directory_is_refused_by_an_off_loop_check(
    monkeypatch, tmp_path
) -> None:
    target = tmp_path / "real-app"
    target.mkdir()
    (tmp_path / "linked-app").symlink_to(target, target_is_directory=True)
    monkeypatch.setattr(lifecycle_scripts, "apps_dir", lambda: tmp_path)
    monkeypatch.setattr(lifecycle_scripts, "app_execution_denied", lambda *a, **k: None)
    loop_thread = threading.current_thread()
    seen: list[threading.Thread] = []
    real_check = platform_compat.is_link_or_junction

    def _recording_check(path) -> bool:
        seen.append(threading.current_thread())
        return real_check(path)

    monkeypatch.setattr(lifecycle_scripts.platform_compat, "is_link_or_junction", _recording_check)

    async def _unexpected(*a, **k):
        pytest.fail("spawned a lifecycle script in a linked app dir")

    monkeypatch.setattr(lifecycle_scripts, "create_subprocess_limited", _unexpected)
    result = await lifecycle_scripts.run_lifecycle_script("linked-app", "echo hi")
    assert result["failed"] is True and "is a link" in result["output"]
    assert seen and loop_thread not in seen, "the link check ran on the event loop thread"


@pytest.mark.asyncio
async def test_extra_env_is_merged_into_the_minimal_env(admit, tmp_path) -> None:
    (tmp_path / "demo-app").mkdir()
    calls = admit(_Process(output=b"ok\n"))
    result = await lifecycle_scripts.run_lifecycle_script(
        "demo-app", "echo ok", extra_env={"APP_TOKEN_SLOT": "slot-1"}
    )
    assert result == {"output": "ok", "failed": False}
    env = calls[0]["kwargs"]["env"]
    assert env["APP_TOKEN_SLOT"] == "slot-1"
    assert env["NONINTERACTIVE"] == "1"
    assert calls[0]["kwargs"]["cwd"] == str(tmp_path / "demo-app")
    assert calls[0]["argv"][:2] == ["/bin/bash", "-c"]
    assert calls[0]["argv"][2].startswith("set -euo pipefail\n")


@pytest.mark.asyncio
@pytest.mark.skipif(platform_compat.IS_WINDOWS, reason="the fresh HOME is a POSIX sandbox layer")
async def test_the_script_reads_no_user_config_a_shell_could_write(
    admit, tmp_path, monkeypatch
) -> None:
    """The script writes its app folder, so ``~/.npmrc``, the user ``pip.conf``,
    ``~/.gitconfig`` and a user-site ``.pth`` are out of reach; HOME and system config
    stay."""
    import os

    (tmp_path / "demo-app").mkdir()
    real_home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(real_home))
    calls = admit(_Process(output=b"ok\n"))
    await lifecycle_scripts.run_lifecycle_script(
        "demo-app", "echo ok", extra_env={"HOME": str(real_home)}
    )
    env = calls[0]["kwargs"]["env"]
    assert env["HOME"] == str(real_home)
    assert env["PYTHONNOUSERSITE"] == "1"
    # Not the shared system temp folder or the real caches, which a sandboxed shell can
    # write: one dot-folder inside the app folder, read-only to every other sandbox.
    app = os.path.realpath(tmp_path / "demo-app")
    keys = ("npm_config_userconfig", "PIP_CONFIG_FILE", "GIT_CONFIG_GLOBAL", "PIP_CACHE_DIR")
    for key in (*keys, "NPM_CONFIG_USERCONFIG", "npm_config_cache"):
        base = os.path.dirname(env[key])
        assert os.path.realpath(os.path.dirname(base)) == app, (key, env[key])
        assert os.path.basename(base).startswith(".kirocrew-spawn-")
    assert not os.path.exists(os.path.dirname(env["PIP_CACHE_DIR"])), "scratch removed after"


@pytest.mark.asyncio
async def test_a_launch_hook_keeps_the_real_home_and_the_app_folder_sealed(
    admit, tmp_path, monkeypatch
) -> None:
    """``writes_app=False`` (a client app's onEnable) finds ``~/Applications``."""
    (tmp_path / "demo-app").mkdir()
    real_home = tmp_path / "home"
    calls = admit(_Process(output=b"ok\n"))
    wrapped: list[dict[str, Any]] = []
    monkeypatch.setattr(
        lifecycle_scripts, "wrap_argv", lambda argv, **k: (wrapped.append(k), (argv, None))[1]
    )
    await lifecycle_scripts.run_lifecycle_script(
        "demo-app", "echo ok", extra_env={"HOME": str(real_home)}, writes_app=False
    )
    assert calls[0]["kwargs"]["env"]["HOME"] == str(real_home)
    assert not wrapped[0].get("extra_writable_dirs")
    assert not list((tmp_path / "demo-app").iterdir()), "no fresh-HOME folder is made"


@pytest.mark.asyncio
async def test_the_fresh_home_is_made_and_removed_off_the_event_loop(
    admit, tmp_path, monkeypatch
) -> None:
    """A script can fill its fresh HOME with a cache; removing it must not stall the loop."""
    import contextlib

    (tmp_path / "demo-app").mkdir()
    threads: list[str] = []

    @contextlib.contextmanager
    def _cfg(_env):
        threads.append(threading.current_thread().name)
        yield {}
        threads.append(threading.current_thread().name)

    monkeypatch.setattr(lifecycle_scripts, "isolated_user_config", _cfg)
    admit(_Process(output=b"ok\n"))
    loop_thread = threading.current_thread().name
    await lifecycle_scripts.run_lifecycle_script("demo-app", "echo ok")
    assert len(threads) == 2 and loop_thread not in threads


@pytest.mark.asyncio
async def test_a_fresh_home_that_cannot_be_made_is_a_failed_script(
    admit, tmp_path, monkeypatch
) -> None:
    """Enable rolls back on ``failed``; a raise here left the app enabled without setup."""
    import contextlib

    (tmp_path / "demo-app").mkdir()

    @contextlib.contextmanager
    def _full_disk(_env):
        raise OSError(28, "No space left on device")
        yield {}

    monkeypatch.setattr(lifecycle_scripts, "isolated_user_config", _full_disk)
    calls = admit(_Process(output=b"ok\n"))
    result = await lifecycle_scripts.run_lifecycle_script("demo-app", "echo ok")
    assert result["failed"] is True
    assert result["output"].startswith("script could not be started:")
    assert calls == []


@pytest.mark.asyncio
async def test_output_is_tail_trimmed_to_twenty_lines(admit, tmp_path) -> None:
    (tmp_path / "demo-app").mkdir()
    admit(_Process(output=("\n".join(f"line{i}" for i in range(30)) + "\n").encode()))
    result = await lifecycle_scripts.run_lifecycle_script("demo-app", "seq 30")
    lines = result["output"].split("\n")
    assert len(lines) == 20
    assert lines[0] == "line10"
    assert lines[-1] == "line29"


@pytest.mark.asyncio
async def test_nonzero_exit_marks_the_run_failed(admit, tmp_path) -> None:
    (tmp_path / "demo-app").mkdir()
    admit(_Process(output=b"boom\n", returncode=3))
    result = await lifecycle_scripts.run_lifecycle_script("demo-app", "exit 3")
    assert result == {"output": "boom", "failed": True}


@pytest.mark.asyncio
async def test_timeout_stops_the_process_group_with_the_term_grace(
    admit, monkeypatch, tmp_path
) -> None:
    (tmp_path / "demo-app").mkdir()
    proc = _Process(hang=True)
    admit(proc)
    stopped: list[tuple[Any, float]] = []

    async def _stop(stopped_proc, *, grace, reap_timeout=None):
        stopped.append((stopped_proc, grace))
        stopped_proc.returncode = -9

    monkeypatch.setattr(platform_compat, "terminate_and_reap", _stop)
    monkeypatch.setattr(platform_compat, "pgroup_exists", lambda pgid: False)
    monkeypatch.setattr(lifecycle_scripts, "_TERM_GRACE_SECS", 0.01)
    result = await lifecycle_scripts.run_lifecycle_script("demo-app", "sleep 99", timeout=7)
    assert result == {"output": "script timed out after 7s", "failed": True}
    # SIGTERM first with the grace, then SIGKILL of what is left, is the shared
    # helper's job; real processes cover it in test_apps_timeout_kills_term_ignoring_step.py.
    assert stopped == [(proc, 0.01)]


@pytest.mark.asyncio
async def test_sandbox_temp_file_is_removed_after_the_run(monkeypatch, tmp_path) -> None:
    (tmp_path / "demo-app").mkdir()
    scratch = tmp_path / "sandbox-profile"
    scratch.write_text("profile", encoding="utf-8")
    monkeypatch.setattr(lifecycle_scripts, "apps_dir", lambda: tmp_path)
    monkeypatch.setattr(lifecycle_scripts, "app_execution_denied", lambda *a, **k: None)
    monkeypatch.setattr(lifecycle_scripts, "wrap_argv", lambda argv, **k: (argv, str(scratch)))
    monkeypatch.setattr(lifecycle_scripts, "cgroup_scope_argv", lambda argv: argv)
    monkeypatch.setattr(lifecycle_scripts.platform_compat, "IS_POSIX", True)
    monkeypatch.setattr(lifecycle_scripts, "hook_bash", lambda: "/bin/bash")

    async def _spawn(*argv, **kwargs):
        return _Process(output=b"done\n")

    monkeypatch.setattr(lifecycle_scripts, "create_subprocess_limited", _spawn)
    result = await lifecycle_scripts.run_lifecycle_script("demo-app", "echo done")
    assert result["failed"] is False
    assert not scratch.exists()


@pytest.mark.asyncio
async def test_temp_file_cleanup_failure_does_not_break_the_result(monkeypatch, tmp_path) -> None:
    (tmp_path / "demo-app").mkdir()
    monkeypatch.setattr(lifecycle_scripts, "apps_dir", lambda: tmp_path)
    monkeypatch.setattr(lifecycle_scripts, "app_execution_denied", lambda *a, **k: None)
    monkeypatch.setattr(
        lifecycle_scripts,
        "wrap_argv",
        lambda argv, **k: (argv, str(tmp_path / "never-written")),
    )
    monkeypatch.setattr(lifecycle_scripts, "cgroup_scope_argv", lambda argv: argv)
    monkeypatch.setattr(lifecycle_scripts.platform_compat, "IS_POSIX", True)
    monkeypatch.setattr(lifecycle_scripts, "hook_bash", lambda: "/bin/bash")

    async def _spawn(*argv, **kwargs):
        return _Process(output=b"survived\n")

    monkeypatch.setattr(lifecycle_scripts, "create_subprocess_limited", _spawn)
    result = await lifecycle_scripts.run_lifecycle_script("demo-app", "echo survived")
    assert result == {"output": "survived", "failed": False}


@pytest.mark.asyncio
async def test_native_windows_refuses_hook_before_spawning(monkeypatch, tmp_path) -> None:
    """On a non-POSIX host a lifecycle hook is refused before any process is
    started: lifecycle scripts always run through ``/bin/bash``, which native
    Windows does not have. The runner returns its normal failed result carrying
    an unsupported-platform reason, logs one warning, and spawns nothing."""
    (tmp_path / "demo-app").mkdir()
    monkeypatch.setattr(lifecycle_scripts, "apps_dir", lambda: tmp_path)
    monkeypatch.setattr(lifecycle_scripts, "app_execution_denied", lambda *a, **k: None)
    monkeypatch.setattr(lifecycle_scripts.platform_compat, "IS_POSIX", False)

    async def _unexpected(*a, **k):
        pytest.fail("spawned a lifecycle script on native Windows")

    monkeypatch.setattr(lifecycle_scripts, "create_subprocess_limited", _unexpected)
    warnings: list[tuple] = []
    monkeypatch.setattr(lifecycle_scripts.logger, "warning", lambda *a, **k: warnings.append(a))

    result = await lifecycle_scripts.run_lifecycle_script("demo-app", "echo hi", action="on_enable")

    assert result["failed"] is True
    # The reason travels in the existing ``output`` field (the enable route's
    # ``script_output``); no extra result key is introduced for it.
    assert "unsupported_platform" not in result
    assert "native Windows" in result["output"]
    assert "/bin/bash" in result["output"]
    # Exactly one warning, naming the app and the action.
    assert len(warnings) == 1
    assert "demo-app" in warnings[0]
    assert "on_enable" in warnings[0]


@pytest.mark.asyncio
async def test_posix_host_still_runs_the_hook(admit, monkeypatch, tmp_path) -> None:
    """The guard is non-POSIX only — with IS_POSIX the hook runs unchanged. The
    `admit` fixture already pins IS_POSIX True, so this holds on any CI host."""
    (tmp_path / "demo-app").mkdir()
    assert lifecycle_scripts.platform_compat.IS_POSIX is True
    calls = admit(_Process(output=b"enabled\n"))
    result = await lifecycle_scripts.run_lifecycle_script(
        "demo-app", "echo enabled", action="on_enable"
    )
    assert result == {"output": "enabled", "failed": False}
    assert calls[0]["argv"][:2] == ["/bin/bash", "-c"]


@pytest.mark.skipif(platform_compat.IS_WINDOWS, reason="hooks are refused on native Windows")
@pytest.mark.asyncio
async def test_a_host_without_bin_bash_runs_the_hook_through_its_system_bash(
    admit, monkeypatch, tmp_path
) -> None:
    """NixOS: ``/bin`` holds only ``sh`` and bash is on the system profile."""
    (tmp_path / "demo-app").mkdir()
    profile_bash = tmp_path / "sw" / "bin" / "bash"
    profile_bash.parent.mkdir(parents=True)
    profile_bash.write_text("")
    profile_bash.chmod(0o755)
    real_access = os.access
    # Answered here, not by the host: a noexec temp dir denies X_OK whatever the mode.
    executable = {"/bin/bash": False, str(profile_bash): True}
    lookup_threads: list[int] = []

    def _access(path, *a, **k):
        if path not in executable:
            return real_access(path, *a, **k)
        lookup_threads.append(threading.get_ident())
        return executable[path]

    monkeypatch.setattr(os, "access", _access)
    monkeypatch.setattr(platform_compat, "_TRUSTED_SYSTEM_BIN_DIRS", (str(profile_bash.parent),))
    calls = admit(_Process(output=b"enabled\n"))
    monkeypatch.setattr(lifecycle_scripts, "hook_bash", registry.hook_bash)

    result = await lifecycle_scripts.run_lifecycle_script("demo-app", "true", action="on_enable")

    assert result == {"output": "enabled", "failed": False}
    assert calls[0]["argv"][:2] == [str(profile_bash), "-c"]
    # A stalled system directory must not hold the event loop.
    assert lookup_threads and threading.get_ident() not in lookup_threads


@pytest.mark.asyncio
async def test_a_host_with_no_bash_refuses_the_hook_before_spawning(
    admit, monkeypatch, tmp_path
) -> None:
    (tmp_path / "demo-app").mkdir()
    calls = admit(_Process())
    monkeypatch.setattr(lifecycle_scripts, "hook_bash", registry.hook_bash)
    monkeypatch.setattr(os, "access", lambda *a, **k: False)
    # No PATH scan either: one on a stalled mount would hang outside the hook timeout.
    path_scans: list[str] = []
    monkeypatch.setattr("kiro_crew.platform_compat_trust._UNPINNED_TOOL_PROBED", set())
    monkeypatch.setattr("shutil.which", lambda name, *a, **k: path_scans.append(name))
    result = await lifecycle_scripts.run_lifecycle_script("demo-app", "true", action="on_enable")
    assert result == {"output": registry.NO_BASH_HOOK_REFUSAL, "failed": True}
    assert calls == []
    assert path_scans == []
