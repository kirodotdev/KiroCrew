"""The codex harness points codex-acp at the host's own ``codex`` through ``CODEX_PATH``.

codex-acp runs ``app-server`` from ``CODEX_PATH`` when it is set and from the Codex
it bundles otherwise. The bundled build does not know a provider the operator's own
``codex`` was set up for, so the harness fills the name from the host -- only when
the host binary is at least as new as the bundled one, and never over a value the
operator chose, an empty one included.
"""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from acp_client_helpers import _POSIX_EXEC_PATHS_ONLY
from npm_cmd_shim_helpers import NPM_CMD_SHIMS, write_npm_cmd_shim

from kiro_crew import platform_compat
from kiro_crew.acp import client as client_mod
from kiro_crew.acp.harness import codex as harness_mod
from kiro_crew.acp.harness.base import SpawnContext
from kiro_crew.acp.harness.codex import CODEX_PATH_ENV, CodexHarness
from kiro_crew.agent_sdk.drivers import acp as acp_driver
from kiro_crew.dashboard import system_windows_probes
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

_ADAPTER_ARGV = ["/n/node", "/p/codex-acp/dist/index.js"]
_HIDDEN = ("/h/.aws",)
_EXPOSE = ("/h/.aws/config",)


def _ctx(**over: Any) -> SpawnContext:
    base: dict[str, Any] = {
        "agent": "kirocrew",
        "work_dir": "/w",
        "model": None,
        "environ": {"PATH": "/usr/bin", "HOME": "/h"},
        "home": Path("/h"),
        "sandbox_mode": "standard",
    }
    base.update(over)
    return SpawnContext(**base)


def _fail_if_called(*_args: Any, **_kwargs: Any) -> Any:
    raise AssertionError("the host codex must not be resolved over an operator's CODEX_PATH")


def _write_manifest(directory: Path, name: str, version: str) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "package.json").write_text(json.dumps({"name": name, "version": version}))


def _npm_codex(package: Path, name: str = "@openai/codex") -> None:
    """Codex's npm package at *package*: its manifest and the script npm's shim runs."""
    _write_manifest(package, name, "0.180.0")
    (package / "bin").mkdir()
    (package / "bin" / "codex.js").write_text("")


def _platform_codex(node_modules: Path, arch: str = "x64", folder: str = "bin") -> Path:
    """The ``codex.exe`` of the platform package installed in *node_modules*."""
    triple = {"x64": "x86_64", "arm64": "aarch64"}[arch]
    exe = (
        node_modules
        / f"@openai/codex-win32-{arch}/vendor/{triple}-pc-windows-msvc/{folder}/codex.exe"
    )
    exe.parent.mkdir(parents=True)
    exe.write_text("")
    return exe


def _adapter_entry(root: Path) -> Path:
    entry = (
        root / "lib" / "node_modules" / "@agentclientprotocol" / "codex-acp" / "dist" / "index.js"
    )
    entry.parent.mkdir(parents=True)
    entry.write_text("")
    return entry


class TestDecision:
    @pytest.mark.parametrize(
        ("host_version", "chosen"),
        [
            ((0, 165, 0), "/opt/tb/bin/codex"),
            ((0, 147, 0), "/opt/tb/bin/codex"),
            ((0, 146, 9), None),
        ],
        ids=["newer", "equal", "older"],
    )
    def test_the_host_is_handed_over_only_at_or_above_the_bundled_version(
        self, host_version, chosen
    ):
        got, reason = harness_mod._host_codex_decision(
            "/opt/tb/bin/codex", host_version, (0, 147, 0)
        )
        assert got == chosen
        assert "0.147.0" in reason

    def test_an_older_host_names_both_versions(self):
        _, reason = harness_mod._host_codex_decision("/opt/tb/bin/codex", (0, 100, 1), (0, 147, 0))
        assert "0.100.1" in reason and "older" in reason

    @pytest.mark.parametrize(
        ("host_version", "bundled_version"),
        [(None, (0, 147, 0)), ((0, 165, 0), None), (None, None)],
        ids=["host-unreadable", "bundled-unreadable", "both-unreadable"],
    )
    def test_an_unreadable_version_keeps_the_bundled_codex(self, host_version, bundled_version):
        got, reason = harness_mod._host_codex_decision(
            "/opt/tb/bin/codex", host_version, bundled_version
        )
        assert got is None
        assert "unreadable" in reason or "no readable version" in reason

    def test_no_host_keeps_the_bundled_codex(self):
        got, reason = harness_mod._host_codex_decision(None, None, (0, 147, 0))
        assert got is None
        assert "no host codex" in reason


class TestParseVersion:
    @pytest.mark.parametrize(
        ("text", "version"),
        [
            ("codex-cli 0.147.0\n", (0, 147, 0)),
            ("0.165.0.810 (stable)\n", (0, 165, 0)),
            ("garbage", None),
            ("1.2", None),
            ("", None),
            ("codex-cli 1.2.3.4-dev\n", (1, 2, 3)),
            ("codex-cli 0.147.0-alpha.2\n", None),
            ("build 1.2 then 3.4.5 and 6.7.8", (3, 4, 5)),
            ("codex-cli ².³.⁴", None),
        ],
    )
    def test_the_first_triple_is_read(self, text, version):
        assert harness_mod._parse_codex_version(text) == version

    @pytest.mark.parametrize(
        "text",
        [
            "codex-cli 0.147." + "9" * 5000,
            "9" * 5000 + ".1.2",
            "0." + "9" * 5000 + ".2",
        ],
        ids=["last-part", "first-part", "middle-part"],
    )
    def test_an_overlong_part_reads_as_unreadable(self, text):
        assert harness_mod._parse_codex_version(text) is None

    def test_an_overlong_token_is_skipped_for_the_next_triple(self):
        text = "9" * 5000 + ".1.2 codex-cli 0.147.0"
        assert harness_mod._parse_codex_version(text) == (0, 147, 0)

    def test_a_part_of_nine_digits_still_parses(self):
        assert harness_mod._parse_codex_version("codex-cli 123456789.0.987654321") == (
            123456789,
            0,
            987654321,
        )

    def test_a_part_of_ten_digits_reads_as_unreadable(self):
        assert harness_mod._parse_codex_version("codex-cli 1234567890.0.1") is None


class TestBundledVersion:
    def test_a_copy_nested_in_the_adapter_package_is_found(self, tmp_path):
        entry = _adapter_entry(tmp_path)
        _write_manifest(
            entry.parent.parent / "node_modules" / "@openai" / "codex", "@openai/codex", "0.147.0"
        )
        assert harness_mod._bundled_codex_version(["/n/node", str(entry)]) == (0, 147, 0)

    def test_a_hoisted_copy_is_found(self, tmp_path):
        entry = _adapter_entry(tmp_path)
        _write_manifest(
            tmp_path / "lib" / "node_modules" / "@openai" / "codex", "@openai/codex", "0.150.2"
        )
        assert harness_mod._bundled_codex_version(["/n/node", str(entry)]) == (0, 150, 2)

    def test_the_nested_copy_wins_over_a_hoisted_one(self, tmp_path):
        """Node resolves the nearest ``node_modules`` first, and so does the floor."""
        entry = _adapter_entry(tmp_path)
        _write_manifest(
            entry.parent.parent / "node_modules" / "@openai" / "codex", "@openai/codex", "0.147.0"
        )
        _write_manifest(
            tmp_path / "lib" / "node_modules" / "@openai" / "codex", "@openai/codex", "0.99.0"
        )
        assert harness_mod._bundled_codex_version(["/n/node", str(entry)]) == (0, 147, 0)

    def test_a_manifest_with_another_name_does_not_count(self, tmp_path):
        entry = _adapter_entry(tmp_path)
        _write_manifest(
            entry.parent.parent / "node_modules" / "@openai" / "codex", "not-codex", "9.9.9"
        )
        assert harness_mod._bundled_codex_version(["/n/node", str(entry)]) is None

    def test_none_when_no_bundled_codex_is_installed(self, tmp_path):
        entry = _adapter_entry(tmp_path)
        assert harness_mod._bundled_codex_version(["/n/node", str(entry)]) is None

    def test_none_for_an_empty_argv(self):
        assert harness_mod._bundled_codex_version([]) is None

    @staticmethod
    def _npm_windows_prefix(tmp_path: Path, shim_name: str) -> Path:
        """`npm i -g` on Windows: a text shim in the prefix, the Codex nested in the adapter."""
        prefix = tmp_path / "npm"
        prefix.mkdir()
        (prefix / shim_name).write_text("@ECHO off\r\n")
        adapter = prefix / "node_modules" / "@agentclientprotocol" / "codex-acp"
        (adapter / "dist").mkdir(parents=True)
        (adapter / "dist" / "index.js").write_text("")
        _write_manifest(adapter / "node_modules" / "@openai" / "codex", "@openai/codex", "0.50.1")
        return prefix / shim_name

    @pytest.mark.parametrize("shim_name", ["codex-acp.cmd", "codex-acp", "codex-acp.ps1"])
    def test_an_npm_windows_shim_is_read_through_the_script_it_launches(self, tmp_path, shim_name):
        shim = self._npm_windows_prefix(tmp_path, shim_name)
        assert harness_mod._bundled_codex_version([str(shim)]) == (0, 50, 1)

    def test_a_file_named_for_another_bin_is_not_taken_for_the_shim(self, tmp_path):
        shim = self._npm_windows_prefix(tmp_path, "other.cmd")
        assert harness_mod._bundled_codex_version([str(shim)]) is None


class TestVersionChild:
    @staticmethod
    def _script(tmp_path: Path, body: str) -> str:
        script = tmp_path / "codex"
        script.write_text("#!/bin/sh\n" + body)
        script.chmod(0o755)
        return str(script)

    @_POSIX_EXEC_PATHS_ONLY
    def test_the_child_sees_only_path_and_home(self, tmp_path, monkeypatch):
        monkeypatch.setenv("KC_CODEX_PROBE_LEAK", "1")
        script = self._script(
            tmp_path,
            '[ -n "$KC_CODEX_PROBE_LEAK" ] && exit 3\n[ "$HOME" = /h ] || exit 4\necho "codex-cli 0.147.0"\n',
        )
        got = harness_mod._codex_version_child(
            [script, "--version"], search_path="/usr/bin:/bin", home="/h", cwd=str(tmp_path)
        )
        assert got == (0, 147, 0)

    @_POSIX_EXEC_PATHS_ONLY
    def test_a_failing_child_answers_none(self, tmp_path):
        script = self._script(tmp_path, 'echo "codex-cli 0.147.0"\nexit 1\n')
        got = harness_mod._codex_version_child(
            [script, "--version"], search_path="/usr/bin:/bin", home="", cwd=None
        )
        assert got is None

    @_POSIX_EXEC_PATHS_ONLY
    def test_timeout_kills_and_reaps_the_probe_tree(self, tmp_path, monkeypatch):
        """The shell's background child cannot survive the version timeout."""
        pid_file = tmp_path / "grandchild.pid"
        script = self._script(tmp_path, 'sleep 600 &\nprintf "%s\\n" "$!" > "$1"\nwait\n')
        children: list[subprocess.Popen] = []
        descendant: list[tuple[int, str]] = []

        def _capture_descendant():
            wait_until(
                lambda: pid_file.exists() and pid_file.read_text(encoding="utf-8").strip(),
                timeout=FALLBACK_TIMEOUT_SECS,
                describe=lambda: "the probe has not published its grandchild pid",
            )
            pid = int(pid_file.read_text(encoding="utf-8"))
            identity = platform_compat.get_process_start_id(pid)
            assert identity is not None, "the grandchild must be alive before the timeout"
            descendant.append((pid, identity))

        def _start(*args, **kwargs):
            proc = subprocess.Popen(*args, **kwargs)
            children.append(proc)
            # Start the production deadline only after the asserted child exists.
            _capture_descendant()
            return proc

        monkeypatch.setattr(
            harness_mod, "subprocess_mod", SimpleNamespace(**{**vars(subprocess), "Popen": _start})
        )
        monkeypatch.setattr(harness_mod, "_HOST_CODEX_VERSION_TIMEOUT_S", 0)
        try:
            got = harness_mod._codex_version_child(
                [script, str(pid_file)],
                search_path="/usr/bin:/bin",
                home=str(tmp_path),
                cwd=str(tmp_path),
            )
            assert got is None
            if not descendant:
                _capture_descendant()
            pid, _ = descendant[0]
            wait_until(
                lambda: not platform_compat.pid_exists(pid),
                timeout=FALLBACK_TIMEOUT_SECS,
                describe=lambda: f"grandchild {pid} survived the version timeout",
            )
            assert all(proc.returncode is not None for proc in children)
        finally:
            for pid, identity in descendant:
                if platform_compat.get_process_start_id(pid) == identity:
                    with contextlib.suppress(ProcessLookupError):
                        platform_compat.kill_pid_pinned(pid, identity, platform_compat.SIGKILL)
            for proc in children:
                platform_compat.kill_popen_tree(proc)
                proc.communicate(timeout=FALLBACK_TIMEOUT_SECS)

    @pytest.mark.parametrize("windows", [False, True], ids=["posix", "windows"])
    @pytest.mark.parametrize("failure", [OSError, ValueError, subprocess.SubprocessError])
    def test_communication_failure_still_kills_and_reaps(self, monkeypatch, windows, failure):
        proc = Mock(pid=UNALLOCATABLE_PID, returncode=None)
        proc.communicate.side_effect = [failure("pipe failed"), failure("drain failed")]
        popen = Mock(return_value=proc)
        kill = Mock()
        monkeypatch.setattr(
            harness_mod, "subprocess_mod", SimpleNamespace(**{**vars(subprocess), "Popen": popen})
        )
        monkeypatch.setattr(platform_compat, "IS_POSIX", not windows)
        monkeypatch.setattr(platform_compat, "IS_WINDOWS", windows)
        monkeypatch.setattr(platform_compat, "kill_popen_tree", kill)
        assert (
            harness_mod._codex_version_child(["codex"], search_path="bin", home="", cwd=None)
            is None
        )
        assert popen.call_args.kwargs["start_new_session"] is not windows
        assert popen.call_args.kwargs["creationflags"] == (
            platform_compat.CREATE_NEW_PROCESS_GROUP if windows else 0
        )
        assert popen.call_args.kwargs["env"] == {"PATH": "bin"}
        kill.assert_called_once_with(proc)
        assert proc.communicate.call_count == 2
        # These two read the bound a Mock was handed; nothing waits on it.
        proc.communicate.assert_called_with(
            timeout=platform_compat.REAP_TIMEOUT_SECS  # flake-ok: asserts a Mock's argument
        )
        proc.wait.assert_called_once_with(
            timeout=platform_compat.REAP_TIMEOUT_SECS  # flake-ok: asserts a Mock's argument
        )
        proc.stdout.close.assert_called_once_with()
        proc.stderr.close.assert_called_once_with()

    @staticmethod
    def _capture_probe_env(monkeypatch, *, windows: bool, environ: dict[str, str]):
        """Run ``_host_codex_version`` with Popen captured; return the env it was handed."""
        proc = Mock(pid=UNALLOCATABLE_PID, returncode=0)
        proc.communicate.return_value = ("codex-cli 0.147.0\n", "")
        popen = Mock(return_value=proc)

        async def _wrap(argv, **_kwargs):
            return list(argv), None

        monkeypatch.setattr(
            harness_mod, "subprocess_mod", SimpleNamespace(**{**vars(subprocess), "Popen": popen})
        )
        monkeypatch.setattr(harness_mod, "wrap_argv_async", _wrap)
        monkeypatch.setattr(client_mod, "augmented_path", lambda path: path)
        monkeypatch.setattr(platform_compat, "IS_POSIX", not windows)
        monkeypatch.setattr(platform_compat, "IS_WINDOWS", windows)
        return popen, _ctx(environ=environ)

    _STARTUP = {
        "SYSTEMROOT": r"C:\Windows",
        "ComSpec": r"C:\Windows\system32\cmd.exe",
        "PATHEXT": ".COM;.EXE;.BAT;.CMD",
        "TEMP": r"C:\Users\u\AppData\Local\Temp",
        "TMP": r"C:\Users\u\AppData\Local\Temp",
        "USERPROFILE": r"C:\Users\u",
    }
    _DECOYS = {"AWS_SECRET_ACCESS_KEY": "s3cr3t", "NODE_OPTIONS": "--require=/x.js"}

    @pytest.mark.asyncio
    async def test_the_probe_env_carries_the_windows_startup_variables(self, monkeypatch):
        environ = {"PATH": r"C:\bin", "HOME": r"C:\Users\u", **self._STARTUP, **self._DECOYS}
        popen, ctx = self._capture_probe_env(monkeypatch, windows=True, environ=environ)
        got = await harness_mod._host_codex_version(
            "codex", ctx=ctx, hidden=_HIDDEN, expose=_EXPOSE
        )
        assert got == (0, 147, 0)
        assert popen.call_args.kwargs["env"] == {
            "PATH": r"C:\bin",
            "HOME": r"C:\Users\u",
            **self._STARTUP,
        }

    @pytest.mark.asyncio
    async def test_the_probe_env_is_path_and_home_only_on_posix(self, monkeypatch):
        environ = {"PATH": "/usr/bin", "HOME": "/h", **self._STARTUP, **self._DECOYS}
        popen, ctx = self._capture_probe_env(monkeypatch, windows=False, environ=environ)
        await harness_mod._host_codex_version("codex", ctx=ctx, hidden=_HIDDEN, expose=_EXPOSE)
        assert popen.call_args.kwargs["env"] == {"PATH": "/usr/bin", "HOME": "/h"}

    def test_a_missing_binary_answers_none(self, tmp_path):
        got = harness_mod._codex_version_child(
            [str(tmp_path / "absent"), "--version"], search_path="", home="", cwd=None
        )
        assert got is None


class TestVersionProbeIsSandboxed:
    """The host binary is never run by the gateway outside the session's sandbox."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("child_raises", [False, True])
    async def test_the_probe_runs_wrapped_with_the_session_mask(self, monkeypatch, child_raises):
        wrap_calls: list[tuple[list[str], dict[str, Any]]] = []
        child_argvs: list[list[str]] = []
        unlinked: list[str] = []

        async def _wrap(argv, **kwargs):
            wrap_calls.append((list(argv), kwargs))
            return ["/sbx", *argv], "/scratch/launcher"

        def _child(argv, *, search_path, home, cwd, startup_env):
            child_argvs.append(list(argv))
            if child_raises:
                raise RuntimeError("child blew up")
            return (0, 150, 0)

        monkeypatch.setattr(harness_mod, "wrap_argv_async", _wrap)
        monkeypatch.setattr(harness_mod, "_codex_version_child", _child)
        monkeypatch.setattr(harness_mod.launch_mod, "_unlink_readback_launcher", unlinked.append)

        ctx = _ctx(sandbox_mode="strict")
        if child_raises:
            with pytest.raises(RuntimeError, match="child blew up"):
                await harness_mod._host_codex_version(
                    "/opt/tb/bin/codex", ctx=ctx, hidden=_HIDDEN, expose=_EXPOSE
                )
        else:
            got = await harness_mod._host_codex_version(
                "/opt/tb/bin/codex", ctx=ctx, hidden=_HIDDEN, expose=_EXPOSE
            )
            assert got == (0, 150, 0)

        assert len(wrap_calls) == 1
        argv, kwargs = wrap_calls[0]
        assert argv == ["/opt/tb/bin/codex", "--version"]
        assert kwargs["mode"] == "strict"
        assert kwargs["extra_hidden_dirs"] == _HIDDEN
        assert kwargs["extra_expose_files"] == _EXPOSE
        assert kwargs["strip_python_env"] is True
        assert child_argvs == [["/sbx", "/opt/tb/bin/codex", "--version"]]
        assert unlinked == ["/scratch/launcher"]


class TestSpawnDecidesAndEnvApplies:
    @staticmethod
    def _stub_spawn(monkeypatch) -> None:
        monkeypatch.setattr(
            client_mod, "_resolve_codex_acp_bin", lambda: (list(_ADAPTER_ARGV), "/s")
        )
        monkeypatch.setattr(
            harness_mod, "resolve_spawn_masks", AsyncMock(return_value=(_HIDDEN, _EXPOSE))
        )
        monkeypatch.setattr(harness_mod, "_sandbox_wrapper_generations", lambda mode: 0)

    @staticmethod
    def _stub_versions(
        monkeypatch, *, host: str | None, host_version, bundled_version
    ) -> AsyncMock:
        monkeypatch.setattr(harness_mod, "_bundled_codex_version", lambda argv: bundled_version)
        monkeypatch.setattr(harness_mod, "_resolve_host_codex", lambda: host)
        probe = AsyncMock(return_value=host_version)
        monkeypatch.setattr(harness_mod, "_host_codex_version", probe)
        return probe

    @pytest.mark.asyncio
    @pytest.mark.parametrize("operator_value", ["/opt/my-codex", ""])
    async def test_an_operator_codex_path_skips_the_decision(self, monkeypatch, operator_value):
        """Empty is the operator's way to ask codex-acp for its own bundled build."""
        self._stub_spawn(monkeypatch)
        monkeypatch.setattr(harness_mod, "_bundled_codex_version", _fail_if_called)
        monkeypatch.setattr(harness_mod, "_resolve_host_codex", _fail_if_called)
        monkeypatch.setattr(harness_mod, "_host_codex_version", _fail_if_called)
        harness = CodexHarness()
        await harness.resolve_spawn(_ctx(environ={CODEX_PATH_ENV: operator_value}))
        env = {CODEX_PATH_ENV: operator_value}
        harness.apply_spawn_env(env)
        assert env[CODEX_PATH_ENV] == operator_value

    @pytest.mark.asyncio
    @pytest.mark.parametrize("host_version", [(0, 165, 0), (0, 147, 0)], ids=["newer", "equal"])
    async def test_a_host_at_or_above_the_bundled_version_is_named(self, monkeypatch, host_version):
        self._stub_spawn(monkeypatch)
        probe = self._stub_versions(
            monkeypatch,
            host="/opt/tb/bin/codex",
            host_version=host_version,
            bundled_version=(0, 147, 0),
        )
        harness = CodexHarness()
        ctx = _ctx()
        await harness.resolve_spawn(ctx)
        env: dict[str, str] = {"PATH": "/usr/bin"}
        harness.apply_spawn_env(env)
        assert env[CODEX_PATH_ENV] == "/opt/tb/bin/codex"
        # The version child gets the mask the adapter itself is spawned under.
        assert probe.await_args.args == ("/opt/tb/bin/codex",)
        assert probe.await_args.kwargs == {"ctx": ctx, "hidden": _HIDDEN, "expose": _EXPOSE}

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("helpers", "version", "kept"),
        [("path", (0, 130, 0), True), ("codex-path", (0, 137, 0), True)]
        + [("codex-path", (0, 138, 0), False)],
    )
    async def test_the_path_is_the_one_npm_s_codex_launcher_would_set(
        self, monkeypatch, tmp_path, helpers, version, kept
    ):
        package = tmp_path / "vendor" / "x86_64-pc-windows-msvc"
        (package / helpers).mkdir(parents=True)
        self._stub_spawn(monkeypatch)
        self._stub_versions(
            monkeypatch,
            host=str(package / "bin" / "codex.exe"),
            host_version=version,
            bundled_version=version,
        )
        harness = CodexHarness()
        await harness.resolve_spawn(_ctx())
        env: dict[str, str] = {"PATH": "/usr/bin"}
        harness.apply_spawn_env(env)
        assert env["PATH"] == os.pathsep.join([str(package / helpers)] * kept + ["/usr/bin"])

        # A PATH near Windows's limit is left as it was, or the adapter could not start.
        monkeypatch.setattr(harness_mod.platform_compat, "IS_WINDOWS", True)
        full = {"PATH": "x" * 32_760}
        harness.apply_spawn_env(full)
        assert full["PATH"] == "x" * 32_760

    @pytest.mark.asyncio
    async def test_an_older_host_leaves_the_name_unset(self, monkeypatch):
        self._stub_spawn(monkeypatch)
        self._stub_versions(
            monkeypatch,
            host="/opt/tb/bin/codex",
            host_version=(0, 120, 0),
            bundled_version=(0, 147, 0),
        )
        harness = CodexHarness()
        await harness.resolve_spawn(_ctx())
        env: dict[str, str] = {}
        harness.apply_spawn_env(env)
        assert CODEX_PATH_ENV not in env

    @pytest.mark.asyncio
    async def test_no_host_codex_leaves_the_name_unset_and_runs_nothing(self, monkeypatch):
        self._stub_spawn(monkeypatch)
        probe = self._stub_versions(
            monkeypatch, host=None, host_version=None, bundled_version=(0, 147, 0)
        )
        harness = CodexHarness()
        await harness.resolve_spawn(_ctx())
        env: dict[str, str] = {}
        harness.apply_spawn_env(env)
        assert CODEX_PATH_ENV not in env
        probe.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_an_unreadable_bundled_version_never_starts_the_host_binary(self, monkeypatch):
        self._stub_spawn(monkeypatch)
        probe = self._stub_versions(
            monkeypatch, host="/opt/tb/bin/codex", host_version=(0, 165, 0), bundled_version=None
        )
        monkeypatch.setattr(harness_mod, "_resolve_host_codex", _fail_if_called)
        harness = CodexHarness()
        await harness.resolve_spawn(_ctx())
        env: dict[str, str] = {}
        harness.apply_spawn_env(env)
        assert CODEX_PATH_ENV not in env
        probe.assert_not_awaited()

    def test_the_env_hop_runs_no_lookup(self, monkeypatch):
        """``apply_spawn_env`` only applies the plan's decision."""
        monkeypatch.setattr(harness_mod, "_resolve_host_codex", _fail_if_called)
        env: dict[str, str] = {}
        CodexHarness().apply_spawn_env(env)
        assert CODEX_PATH_ENV not in env


class TestResolveHostCodex:
    def test_mise_is_preferred_over_path(self, monkeypatch):
        monkeypatch.setattr(client_mod, "_mise_which", lambda tool: f"/mise/bin/{tool}")
        monkeypatch.setattr(client_mod.shutil, "which", lambda name, path=None: "/usr/bin/codex")
        assert harness_mod._resolve_host_codex() == "/mise/bin/codex"

    @_POSIX_EXEC_PATHS_ONLY
    def test_path_lookup_finds_the_cli(self, monkeypatch):
        monkeypatch.setattr(client_mod, "_mise_which", lambda tool: None)
        monkeypatch.setattr(
            client_mod.shutil,
            "which",
            lambda name, path=None: "/srv/u/.toolbox/bin/codex" if name == "codex" else None,
        )
        assert harness_mod._resolve_host_codex() == "/srv/u/.toolbox/bin/codex"

    def test_none_when_the_host_has_no_codex(self, monkeypatch):
        monkeypatch.setattr(client_mod, "_mise_which", lambda tool: None)
        monkeypatch.setattr(client_mod.shutil, "which", lambda name, path=None: None)
        assert harness_mod._resolve_host_codex() is None

    @pytest.mark.parametrize("path", [r"C:\Users\a%USERNAME%\codex.exe", 'C:\\odd"dir\\codex.exe'])
    def test_a_path_cmd_would_expand_is_not_handed_over_on_windows(self, monkeypatch, path):
        """codex-acp starts ``"<CODEX_PATH>" app-server`` through cmd.exe on Windows."""
        monkeypatch.setattr(harness_mod.platform_compat, "IS_WINDOWS", True)
        monkeypatch.setattr(client_mod, "_mise_which", lambda tool: path)
        assert harness_mod._resolve_host_codex() is None

    @pytest.mark.parametrize("arch", ["x64", "arm64"])
    @pytest.mark.parametrize("folder", ["bin", "codex"])
    @pytest.mark.parametrize("shim_name", ["codex.cmd", "codex.CMD"])
    @pytest.mark.parametrize("version", NPM_CMD_SHIMS)
    def test_an_npm_shim_is_swapped_for_its_native_program_on_windows(
        self, monkeypatch, tmp_path, arch, shim_name, folder, version
    ):
        """The shim runs a bare ``node``, which a project's ``node.cmd`` can answer."""
        package = tmp_path / "node_modules/@openai/codex"
        _npm_codex(package)
        shim = write_npm_cmd_shim(
            tmp_path / shim_name, "node_modules/@openai/codex/bin/codex.js", version
        )
        native = _platform_codex(package / "node_modules", arch, folder)
        monkeypatch.setattr(harness_mod.platform_compat, "IS_WINDOWS", True)
        monkeypatch.setattr(client_mod, "_mise_which", lambda tool: str(shim))
        assert harness_mod._resolve_host_codex() == str(native)

    @pytest.mark.parametrize("folder", ["node_modules", "deps"])
    @pytest.mark.parametrize("nested", [True, False], ids=["nested", "hoisted"])
    @pytest.mark.parametrize("writer", ["cmd-shim-8", "other"], ids=["npm", "yarn-or-pnpm"])
    def test_a_local_npm_shim_is_swapped_for_its_native_program_on_windows(
        self, monkeypatch, tmp_path, nested, folder, writer
    ):
        """``npm i`` in a project puts the shim in ``node_modules/.bin``.

        ``deps``: a ``node_modules`` that is a junction resolves to its target's name.
        """
        modules = tmp_path / folder
        package = modules / "@openai/codex"
        _npm_codex(package)
        shim = write_npm_cmd_shim(
            modules / ".bin/codex.cmd", "../@openai/codex/bin/codex.js", writer
        )
        native = _platform_codex(package / "node_modules" if nested else modules)
        monkeypatch.setattr(harness_mod.platform_compat, "IS_WINDOWS", True)
        monkeypatch.setattr(client_mod, "_mise_which", lambda tool: str(shim))
        assert harness_mod._resolve_host_codex() == str(native)

    def test_the_nested_codex_wins_over_a_hoisted_one_on_windows(self, monkeypatch, tmp_path):
        """A hoisted platform package may belong to another dependency's Codex."""
        modules = tmp_path / "node_modules"
        package = modules / "@openai/codex"
        _npm_codex(package)
        shim = write_npm_cmd_shim(modules / ".bin/codex.cmd", "../@openai/codex/bin/codex.js")
        nested = _platform_codex(package / "node_modules", folder="codex")
        _platform_codex(modules)
        monkeypatch.setattr(harness_mod.platform_compat, "IS_WINDOWS", True)
        monkeypatch.setattr(client_mod, "_mise_which", lambda tool: str(shim))
        assert harness_mod._resolve_host_codex() == str(nested)

    def test_an_npm_alias_of_codex_is_followed_on_windows(self, monkeypatch, tmp_path):
        """``npm i -g team-codex@npm:@openai/codex`` names the folder after the alias."""
        package = tmp_path / "node_modules/team-codex"
        _npm_codex(package)
        shim = write_npm_cmd_shim(tmp_path / "codex.cmd", "node_modules/team-codex/bin/codex.js")
        native = _platform_codex(package / "node_modules")
        monkeypatch.setattr(harness_mod.platform_compat, "IS_WINDOWS", True)
        monkeypatch.setattr(client_mod, "_mise_which", lambda tool: str(shim))
        assert harness_mod._resolve_host_codex() == str(native)

    def test_a_global_codex_s_own_program_wins_over_one_above_the_prefix(
        self, monkeypatch, tmp_path
    ):
        """Only ``node_modules/.bin`` has packages one folder up."""
        package = tmp_path / "prefix/node_modules/@openai/codex"
        _npm_codex(package)
        _platform_codex(tmp_path)
        native = package / "vendor/x86_64-pc-windows-msvc/bin/codex.exe"
        native.parent.mkdir(parents=True)
        native.write_text("")
        shim = write_npm_cmd_shim(
            tmp_path / "prefix/codex.cmd", "node_modules/@openai/codex/bin/codex.js"
        )
        monkeypatch.setattr(harness_mod.platform_compat, "IS_WINDOWS", True)
        monkeypatch.setattr(client_mod, "_mise_which", lambda tool: str(shim))
        assert harness_mod._resolve_host_codex() == str(native)

    @pytest.mark.parametrize("hoisted", [True, False], ids=["hoisted", "own-vendor"])
    def test_a_linked_workspace_codex_is_followed_on_windows(self, monkeypatch, tmp_path, hoisted):
        """npm links the package; its platform package is hoisted to the workspace root.

        With none installed, ``codex.js`` runs the program in its package's ``vendor``.
        """
        workspace = tmp_path / "workspace"
        _npm_codex(workspace / "packages/codex")
        # The project that links it may hold the platform package of another Codex.
        _platform_codex(tmp_path / "prefix/node_modules")
        if hoisted:
            native = _platform_codex(workspace / "node_modules")
        else:
            native = workspace / "packages/codex/vendor/x86_64-pc-windows-msvc/bin/codex.exe"
            native.parent.mkdir(parents=True)
            native.write_text("")
        linked = tmp_path / "prefix/node_modules/@openai/codex"
        if os.name == "nt":
            import _winapi

            _winapi.CreateJunction(str(workspace / "packages/codex"), str(linked))
        else:
            linked.symlink_to(workspace / "packages/codex", target_is_directory=True)
        shim = write_npm_cmd_shim(
            tmp_path / "prefix/node_modules/.bin/codex.cmd", "../@openai/codex/bin/codex.js"
        )
        monkeypatch.setattr(harness_mod.platform_compat, "IS_WINDOWS", True)
        monkeypatch.setattr(client_mod, "_mise_which", lambda tool: str(shim))
        assert harness_mod._resolve_host_codex() == str(native)

    @pytest.mark.parametrize(
        ("host", "arch"), [("ARM64", "arm64"), ("AMD64", "x64"), (None, "x64")]
    )
    def test_of_two_platform_packages_the_host_s_own_runs(self, monkeypatch, tmp_path, host, arch):
        """An ARM64 Windows also starts the x64 one, under emulation."""
        package = tmp_path / "node_modules/@openai/codex"
        _npm_codex(package)
        shim = write_npm_cmd_shim(tmp_path / "codex.cmd", "node_modules/@openai/codex/bin/codex.js")
        native = {
            name: _platform_codex(package / "node_modules", name) for name in ("x64", "arm64")
        }
        monkeypatch.setattr(harness_mod.platform_compat, "IS_WINDOWS", True)
        monkeypatch.setattr(system_windows_probes, "windows_host_machine", lambda: host)
        monkeypatch.setattr(client_mod, "_mise_which", lambda tool: str(shim))
        assert harness_mod._resolve_host_codex() == str(native[arch])

        # One farther out still comes before a nearer one that is not the host's.
        native[arch].unlink()
        hoisted = _platform_codex(tmp_path / "node_modules", arch)
        assert harness_mod._resolve_host_codex() == str(hoisted)

    @pytest.mark.parametrize(
        "case", ["no-native", "hand-written", "wrapper", "long-wrapper", "another-package"]
    )
    def test_a_batch_file_that_leads_to_no_codex_is_withheld_with_a_warning(
        self, monkeypatch, tmp_path, caplog, case
    ):
        """A person's own batch file beside an npm Codex is not that Codex."""
        shim = write_npm_cmd_shim(tmp_path / "codex.cmd", "node_modules/@openai/codex/bin/codex.js")
        package = tmp_path / "node_modules/@openai/codex"
        _npm_codex(package, "@team/codex" if case == "another-package" else "@openai/codex")
        if case != "no-native":
            _platform_codex(package / "node_modules")
        if case == "wrapper":
            shim.write_bytes(b"@SET CODEX_HOME=C:\\team\r\n" + shim.read_bytes())
        if case == "long-wrapper":
            shim.write_bytes(shim.read_bytes() + b" " * (1 << 16) + b"@call team.cmd")
        if case == "hand-written":
            shim = tmp_path / "codex.bat"
            shim.write_text("@C:\\tools\\my-codex.exe %*\n")
        monkeypatch.setattr(harness_mod.platform_compat, "IS_WINDOWS", True)
        monkeypatch.setattr(client_mod, "_mise_which", lambda tool: str(shim))
        with caplog.at_level("WARNING", logger=harness_mod.logger.name):
            assert harness_mod._resolve_host_codex() is None
        assert CODEX_PATH_ENV in caplog.text and "bundled Codex" in caplog.text
        assert acp_driver.host_codex_resolves(), "the install row says the CLI is missing"

    def test_an_unreadable_npm_folder_does_not_stop_the_start(self, monkeypatch, tmp_path):
        package = tmp_path / "node_modules/@openai/codex"
        _npm_codex(package)
        _platform_codex(package / "node_modules")
        shim = write_npm_cmd_shim(tmp_path / "codex.cmd", "node_modules/@openai/codex/bin/codex.js")

        def _denied(_path):
            raise PermissionError(13, "access is denied")

        monkeypatch.setattr(harness_mod.platform_compat, "IS_WINDOWS", True)
        monkeypatch.setattr(client_mod, "_mise_which", lambda tool: str(shim))
        monkeypatch.setattr(Path, "is_file", _denied)
        assert harness_mod._resolve_host_codex() is None

    def test_a_native_program_is_handed_over_unchanged_on_windows(self, monkeypatch):
        monkeypatch.setattr(harness_mod.platform_compat, "IS_WINDOWS", True)
        monkeypatch.setattr(client_mod, "_mise_which", lambda tool: r"C:\tools\codex.exe")
        assert harness_mod._resolve_host_codex() == r"C:\tools\codex.exe"

    def test_the_same_path_is_handed_over_off_windows(self, monkeypatch):
        monkeypatch.setattr(harness_mod.platform_compat, "IS_WINDOWS", False)
        monkeypatch.setattr(client_mod, "_mise_which", lambda tool: "/opt/a%b/codex")
        assert harness_mod._resolve_host_codex() == "/opt/a%b/codex"


def test_the_manifest_reader_resolves_through_symlinks(tmp_path):
    """A ``.bin`` link to the entry script resolves to the package it belongs to."""
    if not hasattr(os, "symlink"):
        pytest.skip("no symlinks")
    entry = _adapter_entry(tmp_path)
    _write_manifest(
        entry.parent.parent / "node_modules" / "@openai" / "codex", "@openai/codex", "0.147.0"
    )
    link_dir = tmp_path / "bin"
    link_dir.mkdir()
    link = link_dir / "codex-acp"
    try:
        link.symlink_to(entry)
    except OSError:
        pytest.skip("symlinks not permitted")
    assert harness_mod._bundled_codex_version([str(link)]) == (0, 147, 0)
