"""Tests for ACP client: locating the backend binaries: the vendored claude adapter, the claude
executables, mise, the kiro-cli override and node installs.
"""

import os
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from acp_client_helpers import _native_projection_for_fake_processes  # noqa: F401 - fixture
from acp_client_helpers import _pin_the_installed_kiro_cli_version  # noqa: F401 - fixture
from acp_client_helpers import _windows_cleanup_admission_passes_through  # noqa: F401
from acp_client_helpers import _POSIX_EXEC_PATHS_ONLY, _stop_stderr_drain
from spawn_test_helpers import strip_spawn_shim

from conftest import cap_node_module_walk
from kiro_crew.acp.client import (
    _CLAUDE_ACP_PKG_ENTRY,
    AcpClient,
    _resolve_vendored_claude_acp,
    _vendored_acp_roots,
)
from kiro_crew.acp.transport_errors import AcpError
from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_COPILOT,
    ACP_BACKEND_GOOSE,
    ACP_BACKEND_OPENCODE,
    ACP_BACKEND_STRANDS,
)
from kiro_crew.agent_sdk.drivers.acp_vocab import is_user_worded_failure
from kiro_crew.testing.ids import UNALLOCATABLE_PID


class TestVendoredClaudeAcp:
    """Resolve the vendored claude-agent-acp adapter (no npm/network)."""

    def _make_vendored(self, root: Path, *, with_deps: bool = True) -> Path:
        """Create a fake vendored adapter under *root*.

        With *with_deps* (default) also creates the hoisted dependency marker
        ``@agentclientprotocol/sdk`` so the completeness guard accepts it.
        """
        from kiro_crew.acp.client import _CLAUDE_ACP_DEP_MARKER

        entry = root / _CLAUDE_ACP_PKG_ENTRY
        entry.parent.mkdir(parents=True, exist_ok=True)
        entry.write_text("// fake adapter\n", encoding="utf-8")
        if with_deps:
            (root / _CLAUDE_ACP_DEP_MARKER).mkdir(parents=True, exist_ok=True)
        return entry

    def test_finds_vendored_in_pkg_vendor_dir(self, tmp_path, monkeypatch):
        # Toolbox/pip layout: <pkg_dir>/_vendor/node_modules/<pkg>/dist/index.js.
        # Inject a fake pkg_dir under an isolated home so the real workspace
        # (sibling-website detection / KIROCREW_PROJECT_DIR) is not consulted.
        monkeypatch.delenv("KIROCREW_PROJECT_DIR", raising=False)
        pkg_dir = tmp_path / "site-packages" / "kiro_crew"
        pkg_dir.mkdir(parents=True)
        entry = self._make_vendored(pkg_dir / "_vendor" / "node_modules")
        assert _resolve_vendored_claude_acp(pkg_dir=pkg_dir) == str(entry)

    def test_finds_vendored_under_project_dir(self, tmp_path, monkeypatch):
        # KIROCREW_PROJECT_DIR/node_modules holds the adapter; pkg_dir has none.
        pkg_dir = tmp_path / "site-packages" / "kiro_crew"
        pkg_dir.mkdir(parents=True)
        entry = self._make_vendored(tmp_path / "proj" / "node_modules")
        (tmp_path / "proj").mkdir(exist_ok=True)
        monkeypatch.setenv("KIROCREW_PROJECT_DIR", str(tmp_path / "proj"))
        assert _resolve_vendored_claude_acp(pkg_dir=pkg_dir) == str(entry)

    def test_returns_none_when_absent(self, tmp_path, monkeypatch):
        # Isolated pkg_dir with no _vendor and a project dir with no adapter.
        monkeypatch.setenv("KIROCREW_PROJECT_DIR", str(tmp_path / "empty"))
        (tmp_path / "empty").mkdir()
        pkg_dir = tmp_path / "site-packages" / "kiro_crew"
        pkg_dir.mkdir(parents=True)
        assert _resolve_vendored_claude_acp(pkg_dir=pkg_dir) is None

    def test_skips_incomplete_copy_missing_deps(self, tmp_path, monkeypatch):
        # An entry script whose dependency Node cannot import must be
        # rejected (it would crash with ERR_MODULE_NOT_FOUND @agentclientprotocol/sdk),
        # falling through to a complete copy under KIROCREW_PROJECT_DIR.
        pkg_dir = tmp_path / "site-packages" / "kiro_crew"
        pkg_dir.mkdir(parents=True)
        # Incomplete copy in _vendor (entry only, no deps) — must be skipped. The
        # dependency walk runs to the filesystem root like Node's; cap it at tmp_path
        # so a node_modules the host keeps above the temp root cannot complete it.
        self._make_vendored(pkg_dir / "_vendor" / "node_modules", with_deps=False)
        cap_node_module_walk(monkeypatch, tmp_path)
        # Complete copy in the project dir — must win.
        (tmp_path / "proj").mkdir()
        good = self._make_vendored(tmp_path / "proj" / "node_modules")
        monkeypatch.setenv("KIROCREW_PROJECT_DIR", str(tmp_path / "proj"))
        assert _resolve_vendored_claude_acp(pkg_dir=pkg_dir) == str(good)

    def test_roots_include_pkg_vendor_dir(self):
        # The toolbox-bundle vendor location must always be the first candidate.
        roots = _vendored_acp_roots()
        assert roots[0].name == "node_modules" and roots[0].parent.name == "_vendor"


class TestResolveClaudeAcpBin:
    @pytest.fixture(autouse=True)
    def _clean_env(self, _floor_monkeypatch):
        # These tests fake the home; a host MISE_DATA_DIR (a gateway child gets
        # one from env.activate_mise) would point the lookup at the real installs.
        _floor_monkeypatch.delenv("MISE_DATA_DIR", raising=False)
        _floor_monkeypatch.delenv("XDG_DATA_HOME", raising=False)

    def test_env_override_wins(self, tmp_path, monkeypatch):
        from kiro_crew.acp import client as client_mod
        from kiro_crew.acp.client import _resolve_claude_acp_bin

        bin_path = tmp_path / "claude-agent-acp"
        bin_path.write_text("#!/bin/sh\nexit 0\n")
        bin_path.chmod(0o755)
        monkeypatch.setenv("CLAUDE_AGENT_ACP_BIN", str(bin_path))
        monkeypatch.setattr(client_mod, "_mise_which", lambda tool: None)
        argv, _search_path = _resolve_claude_acp_bin()
        assert argv is not None
        assert str(bin_path) in argv

    @_POSIX_EXEC_PATHS_ONLY
    def test_a_relative_override_resolves_to_an_absolute_path(self, tmp_path, monkeypatch):
        from kiro_crew.acp import client as client_mod

        bin_path = tmp_path / "my-adapter"
        bin_path.write_text("#!/bin/sh\nexit 0\n")
        bin_path.chmod(0o755)
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("CLAUDE_AGENT_ACP_BIN", "my-adapter")
        monkeypatch.setattr(client_mod, "_mise_which", lambda tool: None)
        argv, _search_path = client_mod._resolve_claude_acp_bin()
        assert argv is not None and len(argv) == 1
        assert os.path.isabs(argv[0]) and os.path.samefile(argv[0], bin_path)

    @_POSIX_EXEC_PATHS_ONLY
    def test_path_lookup(self, tmp_path, monkeypatch):
        from kiro_crew.acp import client as client_mod

        bin_path = tmp_path / "claude-agent-acp"
        bin_path.write_text("#!/bin/sh\nexit 0\n")
        bin_path.chmod(0o755)
        monkeypatch.delenv("CLAUDE_AGENT_ACP_BIN", raising=False)
        fake_home = tmp_path / "fakehome"
        fake_home.mkdir()
        monkeypatch.setattr(Path, "home", staticmethod(lambda: fake_home))
        monkeypatch.setattr(client_mod, "_mise_which", lambda tool: None)
        monkeypatch.setattr(client_mod, "_resolve_vendored_claude_acp", lambda: None)
        monkeypatch.setattr(
            client_mod.shutil,
            "which",
            lambda name, path=None: str(bin_path) if name == "claude-agent-acp" else None,
        )
        argv, _search_path = client_mod._resolve_claude_acp_bin()
        assert argv is not None
        assert str(bin_path) in argv

    @_POSIX_EXEC_PATHS_ONLY
    def test_mise_which_preferred(self, tmp_path, monkeypatch):
        from kiro_crew.acp import client as client_mod

        script = tmp_path / "bin" / "claude-agent-acp"
        script.parent.mkdir(parents=True)
        script.write_text("#!/usr/bin/env node\nconsole.log('hi')\n")
        script.chmod(0o755)
        monkeypatch.delenv("CLAUDE_AGENT_ACP_BIN", raising=False)
        fake_home = tmp_path / "fakehome"
        fake_home.mkdir()
        monkeypatch.setattr(Path, "home", staticmethod(lambda: fake_home))
        monkeypatch.setattr(client_mod, "_mise_which", lambda tool: str(script))
        monkeypatch.setattr(client_mod, "_resolve_vendored_claude_acp", lambda: None)
        monkeypatch.setattr(
            client_mod.shutil,
            "which",
            lambda name, path=None: None,
        )
        argv, _search_path = client_mod._resolve_claude_acp_bin()
        assert argv == [str(script)]

    @_POSIX_EXEC_PATHS_ONLY
    def test_mise_installed_script_resolves_node(self, tmp_path, monkeypatch):
        from kiro_crew.acp import client as client_mod
        from kiro_crew.acp.client import _resolve_claude_acp_bin

        mise_node = tmp_path / ".local" / "share" / "mise" / "installs" / "node" / "20.18.0"
        node_bin = mise_node / "bin" / "node"
        node_bin.parent.mkdir(parents=True)
        node_bin.write_text("#!/bin/sh\nexit 0\n")
        node_bin.chmod(0o755)
        script = (
            mise_node
            / "lib"
            / "node_modules"
            / "@agentclientprotocol"
            / "claude-agent-acp"
            / "dist"
            / "index.js"
        )
        script.parent.mkdir(parents=True)
        script.write_text("#!/usr/bin/env node\nconsole.log('hi')\n")
        script.chmod(0o755)
        monkeypatch.setenv("CLAUDE_AGENT_ACP_BIN", str(script))
        monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path))
        monkeypatch.setattr(client_mod, "_mise_which", lambda tool: None)
        argv, _search_path = _resolve_claude_acp_bin()
        assert argv == [str(node_bin), str(script.resolve())]

    def test_non_executable_script_falls_back_to_path_node(self, tmp_path, monkeypatch):
        from kiro_crew.acp import client as client_mod

        fake_home = tmp_path / "fakehome"
        fake_home.mkdir()
        monkeypatch.setattr(Path, "home", staticmethod(lambda: fake_home))
        monkeypatch.setattr(client_mod, "_mise_which", lambda tool: None)

        script = tmp_path / "node_modules" / "claude-agent-acp" / "dist" / "index.js"
        script.parent.mkdir(parents=True)
        script.write_text("console.log('hi')\n")
        script.chmod(0o644)  # NOT executable

        node_bin = tmp_path / "bin" / "node"
        node_bin.parent.mkdir(parents=True)
        node_bin.write_text("#!/bin/sh\nexit 0\n")
        node_bin.chmod(0o755)

        monkeypatch.setenv("CLAUDE_AGENT_ACP_BIN", str(script))
        monkeypatch.delenv("PATH", raising=False)
        monkeypatch.setattr(
            client_mod.shutil,
            "which",
            lambda name, path=None: str(node_bin) if name == "node" else None,
        )
        argv, _search_path = client_mod._resolve_claude_acp_bin()
        assert argv == [str(node_bin), str(script.resolve())]

    @_POSIX_EXEC_PATHS_ONLY
    def test_mise_glob_fallback(self, tmp_path, monkeypatch):
        from kiro_crew.acp import client as client_mod

        mise_node = tmp_path / ".local" / "share" / "mise" / "installs" / "node" / "22.1.0"
        bin_dir = mise_node / "bin"
        bin_dir.mkdir(parents=True)
        acp_script = bin_dir / "claude-agent-acp"
        acp_script.write_text("#!/usr/bin/env node\nconsole.log('hi')\n")
        acp_script.chmod(0o755)
        node_bin = bin_dir / "node"
        node_bin.write_text("#!/bin/sh\nexit 0\n")
        node_bin.chmod(0o755)

        monkeypatch.delenv("CLAUDE_AGENT_ACP_BIN", raising=False)
        monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path))
        monkeypatch.setattr(client_mod, "_mise_which", lambda tool: None)
        monkeypatch.setattr(client_mod, "_resolve_vendored_claude_acp", lambda: None)
        monkeypatch.setattr(
            client_mod.shutil,
            "which",
            lambda name, path=None: None,
        )
        argv, _search_path = client_mod._resolve_claude_acp_bin()
        assert argv == [str(node_bin), str(acp_script.resolve())]

    def test_returns_none_when_not_found(self, tmp_path, monkeypatch):
        from kiro_crew.acp import client as client_mod

        fake_home = tmp_path / "fakehome"
        fake_home.mkdir()
        monkeypatch.delenv("CLAUDE_AGENT_ACP_BIN", raising=False)
        monkeypatch.setattr(Path, "home", staticmethod(lambda: fake_home))
        monkeypatch.setattr(client_mod, "_mise_which", lambda tool: None)
        monkeypatch.setattr(client_mod, "_resolve_vendored_claude_acp", lambda: None)
        monkeypatch.setattr(
            client_mod.shutil,
            "which",
            lambda name, path=None: None,
        )
        argv, search_path = client_mod._resolve_claude_acp_bin()
        assert argv is None
        assert search_path == client_mod.augmented_path(os.environ.get("PATH", ""))

    def test_shim_next_to_another_package_is_left_alone(self, tmp_path, monkeypatch):
        """Only the shim npm wrote for the named bin is mapped to its target."""
        from kiro_crew.acp import launch as launch_mod

        shim = tmp_path / "claude-agent-acp.cmd"
        shim.write_text("@echo off\n", encoding="utf-8")
        assert (
            launch_mod._npm_windows_shim_target(
                str(shim), "claude-agent-acp", _CLAUDE_ACP_PKG_ENTRY
            )
            is None
        )
        other = tmp_path / "codex-acp.cmd"
        other.write_text("@echo off\n", encoding="utf-8")
        entry = tmp_path / "node_modules" / _CLAUDE_ACP_PKG_ENTRY
        entry.parent.mkdir(parents=True)
        entry.write_text("// adapter\n", encoding="utf-8")
        assert (
            launch_mod._npm_windows_shim_target(
                str(other), "claude-agent-acp", _CLAUDE_ACP_PKG_ENTRY
            )
            is None
        )
        assert launch_mod._npm_windows_shim_target(
            str(shim), "claude-agent-acp", _CLAUDE_ACP_PKG_ENTRY
        ) == str(entry)

    @staticmethod
    def _windows_npm_adapter(
        tmp_path: Path, monkeypatch, launcher: str, nodes: dict[str, Path]
    ) -> tuple[Path, Path]:
        """``npm i -g`` of the adapter on Windows: *launcher* beside the package, on PATH.

        *nodes* holds the ``node`` PATH answers. Every other rung is silent.
        """
        from kiro_crew.acp import client as client_mod

        prefix = tmp_path / "npm"
        prefix.mkdir()
        shim = prefix / launcher
        shim.write_text("@echo off\n", encoding="utf-8")
        entry = prefix / "node_modules" / _CLAUDE_ACP_PKG_ENTRY
        entry.parent.mkdir(parents=True)
        entry.write_text("// adapter\n", encoding="utf-8")
        for node in nodes.values():
            node.parent.mkdir(parents=True, exist_ok=True)
            node.write_bytes(b"MZ")
        on_path = {"claude-agent-acp": shim, **nodes}
        monkeypatch.delenv("CLAUDE_AGENT_ACP_BIN", raising=False)
        monkeypatch.delenv("KIROCREW_PROJECT_DIR", raising=False)
        monkeypatch.setenv("MISE_DATA_DIR", str(tmp_path / "no-mise"))
        monkeypatch.setattr(client_mod.platform_compat, "IS_WINDOWS", True)
        monkeypatch.setattr(
            client_mod.platform_compat,
            "is_executable_file",
            lambda p, **_kw: Path(p).is_file() and Path(p).suffix in (".cmd", ".bat", ".exe"),
        )
        monkeypatch.setattr(client_mod, "_mise_which", lambda tool: None)
        monkeypatch.setattr(
            client_mod.shutil,
            "which",
            lambda name, path=None: str(on_path[name]) if name in on_path else None,
        )
        return shim, entry

    @pytest.mark.parametrize(
        "node_dir", ["nodejs", "npm"], ids=["node-on-path", "node-exe-beside-the-shim"]
    )
    def test_windows_npm_cmd_shim_is_run_as_its_script_under_node(
        self, tmp_path, monkeypatch, node_dir
    ):
        """No batch file runs between Crew and the adapter: the spawn gets ``[node, script]``.

        The ``node.exe`` npm put beside the shim wins, as the shim itself picks it.
        """
        from kiro_crew.acp import client as client_mod

        path_node = tmp_path / "nodejs" / "node.exe"
        _shim, entry = self._windows_npm_adapter(
            tmp_path, monkeypatch, "claude-agent-acp.cmd", {"node": path_node}
        )
        node = tmp_path / node_dir / "node.exe"
        node.write_bytes(b"MZ")
        argv, _search_path = client_mod._resolve_claude_acp_bin()
        assert argv == [str(node), str(entry.resolve())]

    def test_windows_npm_cmd_shim_with_no_node_is_not_returned(self, tmp_path, monkeypatch):
        from kiro_crew.acp import client as client_mod

        self._windows_npm_adapter(tmp_path, monkeypatch, "claude-agent-acp.cmd", {})
        argv, _search_path = client_mod._resolve_claude_acp_bin()
        assert argv is None

    def test_a_launcher_that_is_not_a_batch_file_runs_as_is(self, tmp_path, monkeypatch):
        """Only a batch shim is unwrapped: an ``.exe`` beside the package is the program."""
        from kiro_crew.acp import client as client_mod

        launcher, _entry = self._windows_npm_adapter(
            tmp_path, monkeypatch, "claude-agent-acp.exe", {"node": tmp_path / "n" / "node.exe"}
        )
        argv, _search_path = client_mod._resolve_claude_acp_bin()
        assert argv == [os.path.realpath(launcher)]


class TestSelfServedCommand:
    """``self_served_command`` maps only an npm ``.cmd`` shim on Windows."""

    @staticmethod
    def _shim(tmp_path, entry: str) -> tuple[Path, Path]:
        target = tmp_path / "node_modules" / entry
        target.parent.mkdir(parents=True)
        target.write_text("#!/usr/bin/env node\n", encoding="utf-8")
        shim = tmp_path / "opencode.cmd"
        shim.write_text("@echo off\n", encoding="utf-8")
        return shim, target

    @staticmethod
    def _search(monkeypatch, *folders: Path) -> None:
        """Crew's own PATH lookup answers *folders*, so no real Node on this machine counts,
        with the Windows suffix list pinned, so the host's own ``PATHEXT`` decides nothing."""
        from kiro_crew import env as env_mod

        joined = os.pathsep.join(str(folder) for folder in folders)
        monkeypatch.setattr(env_mod, "augmented_path", lambda *_a, **_kw: joined)
        # Windows ``which`` tries ``node.exe`` only when PATHEXT lists ``.EXE``; ``.CMD``
        # stays so a ``which("node")`` regression would find the node.cmd fixture.
        monkeypatch.setenv("PATHEXT", ".COM;.EXE;.BAT;.CMD")

    @staticmethod
    def _empty_cwd(monkeypatch, tmp_path) -> None:
        """On Windows ``shutil.which`` also searches the working directory, so run
        from an empty one: a ``node.exe`` where pytest started must not answer."""
        cwd = tmp_path / "cwd"
        cwd.mkdir()
        monkeypatch.chdir(cwd)

    @staticmethod
    def _file(path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"MZ")
        path.chmod(0o755)
        return path

    def test_off_windows_the_binary_is_kept(self, tmp_path, monkeypatch):
        from kiro_crew.acp import launch as launch_mod

        shim, _target = self._shim(tmp_path, "opencode-ai/bin/opencode.exe")
        monkeypatch.setattr(launch_mod.platform_compat, "IS_WINDOWS", False)
        assert launch_mod.self_served_command(ACP_BACKEND_OPENCODE, str(shim), {}) == [str(shim)]

    def test_an_older_script_entry_runs_with_the_node_on_path(self, tmp_path, monkeypatch):
        from kiro_crew.acp import launch as launch_mod

        shim, target = self._shim(tmp_path, "opencode-ai/bin/opencode")
        node = self._file(tmp_path / "nodejs" / "node.exe")
        self._empty_cwd(monkeypatch, tmp_path)
        self._search(monkeypatch, tmp_path / "empty", node.parent)
        monkeypatch.setattr(launch_mod.platform_compat, "IS_WINDOWS", True)
        assert launch_mod.self_served_command(ACP_BACKEND_OPENCODE, str(shim), {}) == [
            str(node),
            str(target.resolve()),
        ]

    def test_a_relative_folder_s_node_is_handed_over_absolute(self, tmp_path, monkeypatch):
        # The launcher runs in the project folder, where a relative path names another file.
        from kiro_crew.acp import launch as launch_mod

        shim, _target = self._shim(tmp_path, "opencode-ai/bin/opencode")
        node = self._file(tmp_path / "gateway" / "rel" / "node.exe")
        monkeypatch.chdir(tmp_path / "gateway")
        self._search(monkeypatch, Path("rel"))
        monkeypatch.setattr(launch_mod.platform_compat, "IS_WINDOWS", True)
        argv = launch_mod.self_served_command(ACP_BACKEND_OPENCODE, str(shim), {})
        assert argv[0] == str(node)
        assert os.path.isabs(argv[0])

    def test_a_script_entry_with_no_node_is_refused_not_run_as_the_shim(
        self, tmp_path, monkeypatch
    ):
        from kiro_crew.acp import launch as launch_mod

        shim, _target = self._shim(tmp_path, "opencode-ai/bin/opencode")
        self._empty_cwd(monkeypatch, tmp_path)
        self._search(monkeypatch, tmp_path / "empty")
        monkeypatch.setattr(launch_mod.platform_compat, "IS_WINDOWS", True)
        with pytest.raises(
            AcpError, match=r"^opencode needs Node\.js, but no node\.exe was found\. Install"
        ) as raised:
            launch_mod.self_served_command(ACP_BACKEND_OPENCODE, str(shim), {})
        exc = raised.value
        assert exc.user_worded is True
        assert exc.transient is False
        assert is_user_worded_failure(exc)
        assert str(shim) not in str(exc)

    def test_a_node_cmd_on_path_is_refused_not_run_as_the_node(self, tmp_path, monkeypatch):
        # A batch ``node.cmd`` still starts through cmd.exe, which drops a UNC work dir.
        from kiro_crew.acp import launch as launch_mod

        shim, _target = self._shim(tmp_path, "opencode-ai/bin/opencode")
        node_cmd = self._file(tmp_path / "nodejs" / "node.cmd")
        self._empty_cwd(monkeypatch, tmp_path)
        self._search(monkeypatch, node_cmd.parent)
        monkeypatch.setattr(launch_mod.platform_compat, "IS_WINDOWS", True)
        with pytest.raises(AcpError, match=r"no node\.exe was found"):
            launch_mod.self_served_command(ACP_BACKEND_OPENCODE, str(shim), {})

    def test_a_row_without_npm_entries_keeps_the_shim(self, tmp_path, monkeypatch):
        from kiro_crew.acp import launch as launch_mod

        monkeypatch.setattr(launch_mod.platform_compat, "IS_WINDOWS", True)
        shim = tmp_path / "goose.cmd"
        shim.write_text("@echo off\n", encoding="utf-8")
        assert launch_mod.self_served_command(ACP_BACKEND_GOOSE, str(shim), {}) == [str(shim)]

    def test_every_npm_harness_started_on_windows_names_what_its_launcher_runs(self):
        # A harness that native Windows starts and npm installs runs the file its
        # ``.cmd`` launcher would start; a row with no entries keeps the launcher.
        from kiro_crew.agent_sdk.backends_launch import ACP_BACKEND_LAUNCH
        from kiro_crew.agent_sdk.tool_gate import WINDOWS_MASK_STATE_FOLDERS

        npm_rows = {
            backend: ACP_BACKEND_LAUNCH[backend]
            for backend in WINDOWS_MASK_STATE_FOLDERS
            if backend in ACP_BACKEND_LAUNCH
            and ACP_BACKEND_LAUNCH[backend].install_command.startswith("npm i -g ")
        }
        assert {ACP_BACKEND_COPILOT, ACP_BACKEND_OPENCODE} <= set(npm_rows)
        # Strands keeps its launcher: on Windows it lets the launcher pick its Node
        # (``pi_node.choose_pi_node``).
        assert sorted(b for b, row in npm_rows.items() if not row.npm_bin_entries) == [
            ACP_BACKEND_STRANDS
        ]


class TestResolveClaudeCodeExecutable:
    def test_env_override_wins(self, tmp_path, monkeypatch):
        from kiro_crew.acp import client as client_mod

        exe = tmp_path / "claude"
        exe.write_text("#!/bin/sh\nexit 0\n")
        exe.chmod(0o755)
        monkeypatch.setenv("CLAUDE_CODE_EXECUTABLE", str(exe))
        # mise/PATH must NOT be consulted when the override is a real file.
        monkeypatch.setattr(client_mod, "_mise_which", lambda tool: "/should/not/win")
        assert client_mod._resolve_claude_code_executable() == str(exe)

    def test_env_override_ignored_when_missing(self, tmp_path, monkeypatch):
        from kiro_crew.acp import client as client_mod

        monkeypatch.setenv("CLAUDE_CODE_EXECUTABLE", str(tmp_path / "nope"))
        monkeypatch.setattr(client_mod, "_mise_which", lambda tool: None)
        monkeypatch.setattr(client_mod.shutil, "which", lambda name, path=None: None)
        assert client_mod._resolve_claude_code_executable() is None

    def test_mise_preferred_over_path(self, monkeypatch):
        from kiro_crew.acp import client as client_mod

        monkeypatch.delenv("CLAUDE_CODE_EXECUTABLE", raising=False)
        monkeypatch.setattr(client_mod, "_mise_which", lambda tool: "/mise/bin/claude")
        monkeypatch.setattr(client_mod.shutil, "which", lambda name, path=None: "/usr/bin/claude")
        assert client_mod._resolve_claude_code_executable() == "/mise/bin/claude"

    @_POSIX_EXEC_PATHS_ONLY
    def test_path_lookup(self, monkeypatch):
        from kiro_crew.acp import client as client_mod

        monkeypatch.delenv("CLAUDE_CODE_EXECUTABLE", raising=False)
        monkeypatch.setattr(client_mod, "_mise_which", lambda tool: None)
        monkeypatch.setattr(
            client_mod.shutil,
            "which",
            lambda name, path=None: "/srv/u/.toolbox/bin/claude" if name == "claude" else None,
        )
        assert client_mod._resolve_claude_code_executable() == "/srv/u/.toolbox/bin/claude"

    @_POSIX_EXEC_PATHS_ONLY
    def test_windows_toolbox_claude_off_the_inherited_path_is_found(self, monkeypatch, tmp_path):
        """A Toolbox install on Windows lands in ``%LOCALAPPDATA%\\Toolbox\\bin``.

        The gateway's own PATH may not hold that dir, and the Agent Harness
        probe must still find the ``claude`` there.
        """
        from kiro_crew import env as env_mod
        from kiro_crew.acp import client as client_mod

        bin_dir = tmp_path / "Local" / "Toolbox" / "bin"
        bin_dir.mkdir(parents=True)
        claude = bin_dir / "claude"
        claude.write_text("#!/bin/sh\n")
        claude.chmod(0o755)
        monkeypatch.delenv("CLAUDE_CODE_EXECUTABLE", raising=False)
        monkeypatch.setattr(client_mod, "_mise_which", lambda tool: None)
        monkeypatch.setattr(env_mod.platform_compat, "IS_WINDOWS", True)
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
        monkeypatch.setenv("HOME", str(tmp_path / "home"))
        monkeypatch.setenv("PATH", str(tmp_path / "empty"))
        # The fixed well-known dirs (``/usr/local/bin`` and the like) sit ahead of
        # the Toolbox dir, so a ``claude`` the host already has there would win.
        # Empty them so only the fixture tree can answer.
        monkeypatch.setattr(env_mod, "_EXTRA_PATH_DIRS", ())
        monkeypatch.setattr(env_mod, "_node_all_bin_dirs", lambda *a, **k: [])
        assert client_mod._resolve_claude_code_executable() == str(claude)

    def test_none_when_absent(self, monkeypatch):
        from kiro_crew.acp import client as client_mod

        monkeypatch.delenv("CLAUDE_CODE_EXECUTABLE", raising=False)
        monkeypatch.setattr(client_mod, "_mise_which", lambda tool: None)
        monkeypatch.setattr(client_mod.shutil, "which", lambda name, path=None: None)
        assert client_mod._resolve_claude_code_executable() is None

    @staticmethod
    def _npm_windows_claude(bin_dir: Path, *, with_exe: bool) -> tuple[Path, Path]:
        """The layout ``npm i -g @anthropic-ai/claude-code`` leaves on Windows."""
        bin_dir.mkdir(parents=True)
        shim = bin_dir / "claude.cmd"
        shim.write_text("@echo off\n", encoding="utf-8")
        exe = bin_dir / "node_modules" / "@anthropic-ai" / "claude-code" / "bin" / "claude.exe"
        if with_exe:
            exe.parent.mkdir(parents=True)
            exe.write_bytes(b"MZ")
        return shim, exe

    @pytest.mark.parametrize("via", ["path", "mise"])
    def test_windows_npm_cmd_shim_is_replaced_by_its_exe(self, tmp_path, monkeypatch, via):
        """The adapter execFile()s CLAUDE_CODE_EXECUTABLE with no shell.

        Node refuses a ``.cmd`` there with ``spawn EINVAL`` (CVE-2024-27980), so the
        npm shim must never be the value: the ``claude.exe`` it runs is.
        """
        from kiro_crew.acp import client as client_mod

        shim, exe = self._npm_windows_claude(tmp_path / "npm", with_exe=True)
        monkeypatch.delenv("CLAUDE_CODE_EXECUTABLE", raising=False)
        monkeypatch.setattr(client_mod.platform_compat, "IS_WINDOWS", True)
        monkeypatch.setattr(
            client_mod, "_mise_which", lambda tool: str(shim) if via == "mise" else None
        )
        monkeypatch.setattr(
            client_mod.shutil,
            "which",
            lambda name, path=None: str(shim) if via == "path" and name == "claude" else None,
        )
        assert client_mod._resolve_claude_code_executable() == str(exe)

    def test_windows_cmd_shim_without_an_exe_is_not_passed(self, tmp_path, monkeypatch, caplog):
        """A batch shim Node cannot spawn is withheld, with a warning naming it."""
        from kiro_crew.acp import client as client_mod

        shim, _exe = self._npm_windows_claude(tmp_path / "npm", with_exe=False)
        monkeypatch.delenv("CLAUDE_CODE_EXECUTABLE", raising=False)
        monkeypatch.setattr(client_mod.platform_compat, "IS_WINDOWS", True)
        monkeypatch.setattr(client_mod, "_mise_which", lambda tool: None)
        monkeypatch.setattr(client_mod.shutil, "which", lambda name, path=None: str(shim))
        with caplog.at_level("WARNING", logger="kiro_crew.acp.client"):
            assert client_mod._resolve_claude_code_executable() is None
        assert str(shim) in caplog.text

    def test_cmd_shim_is_kept_off_windows(self, tmp_path, monkeypatch):
        """The swap is a Windows rule: POSIX Node spawns any executable file."""
        from kiro_crew.acp import client as client_mod

        shim, _exe = self._npm_windows_claude(tmp_path / "npm", with_exe=True)
        monkeypatch.delenv("CLAUDE_CODE_EXECUTABLE", raising=False)
        monkeypatch.setattr(client_mod.platform_compat, "IS_WINDOWS", False)
        monkeypatch.setattr(client_mod, "_mise_which", lambda tool: str(shim))
        assert client_mod._resolve_claude_code_executable() == str(shim)


class TestMiseWhich:
    def test_returns_path_on_success(self, tmp_path, monkeypatch):
        from kiro_crew.acp import client as client_mod
        from kiro_crew.acp.client import _mise_which

        script = tmp_path / "claude-agent-acp"
        script.write_text("#!/usr/bin/env node\n")
        script.chmod(0o755)

        monkeypatch.setattr(
            client_mod.shutil,
            "which",
            lambda name: str(tmp_path / "mise") if name == "mise" else None,
        )
        mock_run = MagicMock(return_value=MagicMock(returncode=0, stdout=str(script) + "\n"))
        monkeypatch.setattr(client_mod, "subprocess_mod", MagicMock(run=mock_run))
        assert _mise_which("claude-agent-acp") == str(script)

    def test_returns_none_when_mise_not_installed(self, monkeypatch):
        from kiro_crew.acp import client as client_mod
        from kiro_crew.acp.client import _mise_which

        monkeypatch.setattr(client_mod.shutil, "which", lambda name: None)
        assert _mise_which("claude-agent-acp") is None

    def test_returns_none_on_nonzero_exit(self, tmp_path, monkeypatch):
        from kiro_crew.acp import client as client_mod
        from kiro_crew.acp.client import _mise_which

        monkeypatch.setattr(
            client_mod.shutil,
            "which",
            lambda name: str(tmp_path / "mise") if name == "mise" else None,
        )
        mock_run = MagicMock(return_value=MagicMock(returncode=1, stdout=""))
        monkeypatch.setattr(client_mod, "subprocess_mod", MagicMock(run=mock_run))
        assert _mise_which("claude-agent-acp") is None

    def test_returns_none_on_timeout(self, tmp_path, monkeypatch):
        import subprocess

        from kiro_crew.acp import client as client_mod
        from kiro_crew.acp.client import _mise_which

        monkeypatch.setattr(
            client_mod.shutil,
            "which",
            lambda name: str(tmp_path / "mise") if name == "mise" else None,
        )
        mock_sub = MagicMock()
        mock_sub.run = MagicMock(side_effect=subprocess.TimeoutExpired("mise", 5))
        mock_sub.TimeoutExpired = subprocess.TimeoutExpired
        monkeypatch.setattr(client_mod, "subprocess_mod", mock_sub)
        assert _mise_which("claude-agent-acp") is None

    @pytest.mark.parametrize("host_encoding", ["cp1252", "ascii"])
    def test_non_ascii_path_survives_a_non_utf8_host_codepage(
        self, tmp_path, monkeypatch, host_encoding
    ):
        """mise prints the path as UTF-8; a profile dir like ``José`` must resolve.

        The stand-in decodes the way ``subprocess`` does: with ``encoding=`` when
        given, else the host code page. cp1252 mangles the path (no such file, so
        the lookup falls through to None); ascii raises ``UnicodeDecodeError``,
        which escapes the ``TimeoutExpired``/``OSError`` handler.
        """
        import subprocess

        from kiro_crew.acp import client as client_mod
        from kiro_crew.acp.client import _mise_which

        script = tmp_path / "José" / "node"
        script.parent.mkdir()
        script.write_text("#!/bin/sh\n", encoding="utf-8")
        payload = (str(script) + "\n").encode("utf-8")

        def _decoding_run(argv, **kwargs):
            codec = kwargs.get("encoding") or host_encoding
            return subprocess.CompletedProcess(argv, 0, payload.decode(codec), "")

        monkeypatch.setattr(
            client_mod.shutil,
            "which",
            lambda name: str(tmp_path / "mise") if name == "mise" else None,
        )
        mock_sub = MagicMock(run=_decoding_run)
        mock_sub.TimeoutExpired = subprocess.TimeoutExpired
        monkeypatch.setattr(client_mod, "subprocess_mod", mock_sub)
        assert _mise_which("node") == str(script)


class TestResolveKiroBinEnvOverride:
    """_resolve_kiro_bin honors the KIROCREW_KIRO_BIN override for environments
    (e.g. AgentSpaces/DevSpaces) where the toolbox shim is broken."""

    def test_env_override_used_when_valid(self, tmp_path):
        from kiro_crew.acp.client import _resolve_kiro_bin
        from kiro_crew.kiro_prerequisite import TrustedAcpExecutableSnapshot

        fake = tmp_path / "kiro-cli"
        fake.write_text("#!/bin/sh\n")
        fake.chmod(0o755)
        with (
            patch(
                "kiro_crew.acp.client.resolve_kiro_cli",
                return_value=str(fake),
            ),
            patch(
                "kiro_crew.kiro_prerequisite.snapshot_trusted_acp_executable",
                return_value=TrustedAcpExecutableSnapshot("/immutable/kiro-cli"),
            ),
        ):
            assert _resolve_kiro_bin() == "/immutable/kiro-cli"

    def test_resolver_returns_installed_path_without_copying(self, tmp_path):
        # The resolver hands back the user's installed binary path itself. It must
        # never substitute a private copy: Kiro CLI 2.15+ exec's a sibling
        # subcommand binary resolved relative to its own path, so a copy into a
        # flat dir breaks every spawn with ENOENT.
        from kiro_crew.acp import client as client_module

        macos_dir = tmp_path / "Kiro CLI.app" / "Contents" / "MacOS"
        macos_dir.mkdir(parents=True)
        source = macos_dir / "kiro-cli"
        source.write_bytes(b"source")
        source.chmod(0o700)
        (macos_dir / "kiro-cli-chat").write_bytes(b"sibling")

        with patch.object(client_module, "resolve_kiro_cli", return_value=str(source)):
            launch_path = client_module._resolve_kiro_bin()

        assert launch_path == str(source)
        # The sibling the CLI dispatches to is still beside the launch path.
        assert (Path(launch_path).parent / "kiro-cli-chat").exists()

    def test_windows_resolver_accepts_runnable_candidate_anywhere(self, tmp_path):
        from kiro_crew.acp import client as client_module

        # Trust is "it runs": a Windows CLI outside Program Files (winget/scoop,
        # a venv Scripts dir) resolves for ACP launch rather than being rejected.
        candidate = tmp_path / "venv" / "Scripts" / "kiro-cli.exe"
        candidate.parent.mkdir(parents=True)
        candidate.write_bytes(b"runnable")
        program_files = tmp_path / "Program Files"

        with (
            patch.object(client_module.platform_compat, "IS_WINDOWS", True),
            patch.object(
                client_module,
                "resolve_kiro_cli",
                return_value=str(candidate),
            ),
            patch.dict(
                "os.environ",
                {"ProgramFiles": str(program_files)},
                clear=True,
            ),
        ):
            assert client_module._resolve_kiro_bin() == os.path.realpath(str(candidate))

    @pytest.mark.asyncio
    async def test_spawn_launches_self_updated_override(self, tmp_path):
        from kiro_crew import kiro_cli as kiro_cli_module
        from kiro_crew import sandbox as sandbox_module
        from kiro_crew.acp import client as client_module
        from kiro_crew.kiro_prerequisite import KiroPrerequisiteService

        fake = tmp_path / "kiro-cli"
        fake.write_bytes(b"#!/bin/sh\n# original\n")
        fake.chmod(0o755)
        mock_exec = AsyncMock()
        mock_exec.return_value.pid = UNALLOCATABLE_PID
        with (
            patch.dict("os.environ", {"KIROCREW_KIRO_BIN": str(fake)}),
            patch("kiro_crew.session._track_pid"),
            patch("kiro_crew.session._track_session_pid"),
            patch.object(client_module, "_get_child_pids", return_value=[]),
            # This test asserts WHICH bytes get launched, not that the spawn is
            # sandboxed (covered by test_sandbox_*.py). A CI runner with
            # kernel.apparmor_restrict_unprivileged_userns=1 genuinely cannot
            # build a namespace sandbox and wrap_argv fail-closes by design, so
            # pin the decision instead of inheriting the host's capability.
            patch.object(sandbox_module, "_allow_unsandboxed_exec", return_value=True),
            patch.object(
                client_module,
                "resolve_kiro_cli",
                return_value=str(fake),
            ),
            # The engine probe runs through the sandboxed runner, which would
            # meet the mocked create_subprocess_exec below; it lists no v2 here.
            patch.object(kiro_cli_module, "kas_relay_help", return_value=None),
            patch(
                "asyncio.create_subprocess_exec",
                mock_exec,
            ),
        ):
            # A Kiro self-update legitimately rewrites the binary after gateway
            # start. Trust is "it runs", so the updated bytes still launch — the
            # snapshot just pins whatever bytes are resolved at spawn time.
            KiroPrerequisiteService(home=tmp_path, data_home=tmp_path / "data")
            fake.write_bytes(b"#!/bin/sh\n# self-updated\n")
            fake.chmod(0o755)

            client = AcpClient(work_dir=tmp_path / "workspace")
            await client._spawn()
            assert mock_exec.await_count == 1
            launched = [
                a
                for a in mock_exec.await_args.args
                if isinstance(a, str) and os.path.realpath(a) == os.path.realpath(fake)
            ]
            assert launched, mock_exec.await_args.args
            # The path launched holds the updated bytes, not a pre-update copy.
            assert Path(launched[0]).read_bytes() == b"#!/bin/sh\n# self-updated\n"

            await _stop_stderr_drain(client)

    @pytest.mark.asyncio
    async def test_spawn_passes_installed_path_through_exact_wrappers(self, tmp_path):
        from kiro_crew.acp import client as client_module

        fake = tmp_path / "kiro-cli"
        fake.write_bytes(b"#!/bin/sh\n")
        fake.chmod(0o755)
        launch_path = str(fake)
        mock_exec = AsyncMock(side_effect=RuntimeError("spawn failed"))
        wrapped: dict[str, object] = {}

        def capture_wrap(argv, mode, **kwargs):
            wrapped.update(argv=list(argv), mode=mode, kwargs=kwargs)
            return ["/usr/bin/sandbox-wrapper", *argv], None

        with (
            patch.object(
                client_module,
                "_resolve_kiro_bin",
                return_value=launch_path,
            ),
            patch.object(client_module, "wrap_argv", side_effect=capture_wrap),
            patch.object(
                client_module, "assert_voice_runtime_outside_agent_workspace"
            ) as voice_guard,
            patch.object(
                client_module,
                "cgroup_scope_argv",
                side_effect=lambda argv: ["/usr/bin/cgroup-wrapper", *argv],
            ),
            patch(
                "asyncio.create_subprocess_exec",
                mock_exec,
            ),
        ):
            client = AcpClient(work_dir=tmp_path / "workspace")

            with pytest.raises(RuntimeError, match="spawn failed"):
                await client._spawn()

        launch_argv = wrapped["argv"]
        assert isinstance(launch_argv, list)
        assert launch_argv == [launch_path, "acp", "--agent", client._agent]
        assert wrapped["mode"] == "auto"
        wrap_kwargs = dict(wrapped["kwargs"])
        # The per-session terminal-log window is allocated at spawn time; its
        # path is runtime-owned, so only its presence and shape are pinned here.
        extra_private = wrap_kwargs.pop("extra_private_dirs")
        assert isinstance(extra_private, (list, tuple))
        # The default tier leaves ~/.ssh readable, so the ssh-agent socket is kept;
        # the list is where the wrap reports the forward it applied.
        assert wrap_kwargs == {
            "strip_python_env": True,
            "is_kiro_cli": True,
            "forward_ssh_auth_sock_out": [sys.platform != "win32"],
            # Where the wrap reports the tier it built; this stand-in reports none.
            "applied_tier_out": [],
            **({} if sys.platform == "win32" else {"forward_ssh_auth_sock": True}),
            # The session folder, whose project MCP files the wrap seals.
            "project_folder": str(client._work_dir),
        }
        voice_guard.assert_called_once_with(client._work_dir)
        spawn_call = mock_exec.await_args
        assert strip_spawn_shim(spawn_call.args) == (
            "/usr/bin/cgroup-wrapper",
            "/usr/bin/sandbox-wrapper",
            launch_path,
            "acp",
            "--agent",
            client._agent,
        )
        # No inherited snapshot descriptor: the installed binary is exec'd in place.
        # On macOS bind_voice_safe_agent_workspace passes one directory fd as chdir_fd
        # (fchdir resists a symlink retarget), so pass_fds holds exactly that fd. Off
        # darwin, or outside ACP_BACKENDS_INTERNAL_SANDBOX, pass_fds stays absent.
        if sys.platform == "darwin":
            pass_fds = spawn_call.kwargs["pass_fds"]
            # Exactly the bound workspace descriptor, nothing else: no snapshot
            # fd is inherited here, so the only descriptor handed down is the
            # one the fchdir binding produced. Which int it is, is pinned on
            # every OS by the forced-darwin companion below.
            assert isinstance(pass_fds, tuple)
            assert len(pass_fds) == 1
            assert isinstance(pass_fds[0], int) and pass_fds[0] >= 0
        else:
            assert "pass_fds" not in spawn_call.kwargs

    @pytest.mark.asyncio
    @pytest.mark.skipif(
        sys.platform == "win32",
        reason=(
            "the binding opens the workspace as a directory descriptor, which "
            "needs O_DIRECTORY; Windows has no such flag and os.open on a "
            "directory raises, so a forced-darwin binding refuses with "
            "'cannot-verify' before any spawn is attempted"
        ),
    )
    async def test_spawn_passes_exactly_the_bound_workspace_fd_on_darwin(
        self, tmp_path, monkeypatch
    ):
        # The darwin half of the assertion above runs on no CI shard, because no
        # macOS job collects this module. The binding gate is a runtime
        # sys.platform read rather than an import-time constant, so forcing the
        # platform runs the REAL binding on any POSIX host and pins the whole
        # composition: _spawn -> bind_voice_safe_agent_workspace_async ->
        # create_subprocess_limited(chdir_fd=...) -> a pass_fds holding exactly
        # that descriptor. Spy-and-delegate rather than stub, so the fd compared
        # against pass_fds is the one the real binding opened.
        from kiro_crew.acp import client as client_module

        fake = tmp_path / "kiro-cli"
        fake.write_bytes(b"#!/bin/sh\n")
        fake.chmod(0o755)
        launch_path = str(fake)
        mock_exec = AsyncMock(side_effect=RuntimeError("spawn failed"))
        bound_fds: list[int | None] = []
        real_bind = client_module.bind_voice_safe_agent_workspace_async

        async def spy_bind(workspace):
            spawn_dir, descriptor = await real_bind(workspace)
            bound_fds.append(descriptor)
            return spawn_dir, descriptor

        with (
            patch.object(client_module, "_resolve_kiro_bin", return_value=launch_path),
            patch.object(
                client_module,
                "wrap_argv",
                side_effect=lambda argv, mode, **kwargs: (list(argv), None),
            ),
            patch.object(client_module, "assert_voice_runtime_outside_agent_workspace"),
            patch.object(client_module, "cgroup_scope_argv", side_effect=lambda argv: list(argv)),
            patch.object(
                client_module, "bind_voice_safe_agent_workspace_async", side_effect=spy_bind
            ),
            patch("asyncio.create_subprocess_exec", mock_exec),
        ):
            client = AcpClient(work_dir=tmp_path / "workspace")
            monkeypatch.setattr(sys, "platform", "darwin")

            with pytest.raises(RuntimeError, match="spawn failed"):
                await client._spawn()

        assert len(bound_fds) == 1
        bound_fd = bound_fds[0]
        assert isinstance(bound_fd, int)
        # The spy reads the descriptor before _spawn's failure handler closes it,
        # so the value survives even though the fd itself does not.
        assert mock_exec.await_args.kwargs["pass_fds"] == (bound_fd,)

    def test_env_override_ignored_when_missing_file(self, tmp_path):
        # A configured-but-nonexistent path must not be returned; resolution
        # falls through to the normal candidates / PATH lookup.
        from kiro_crew.acp.client import _resolve_kiro_bin

        missing = str(tmp_path / "does-not-exist")
        with (
            patch.dict("os.environ", {"KIROCREW_KIRO_BIN": missing}),
            patch(
                "kiro_crew.acp.client.resolve_kiro_cli",
                return_value=None,
            ),
        ):
            assert _resolve_kiro_bin() is None

    def test_env_override_ignored_when_not_executable(self, tmp_path):
        from kiro_crew.acp.client import _resolve_kiro_bin

        nonexec = tmp_path / "kiro-cli"
        nonexec.write_text("#!/bin/sh\n")
        nonexec.chmod(0o644)  # not executable
        with (
            patch.dict("os.environ", {"KIROCREW_KIRO_BIN": str(nonexec)}),
            patch(
                "kiro_crew.acp.client.resolve_kiro_cli",
                return_value=None,
            ),
        ):
            assert _resolve_kiro_bin() is None

    def test_no_env_falls_through(self):
        # With no override set, resolution uses the normal candidate/PATH path
        # and never returns the override sentinel.
        from kiro_crew.acp.client import _resolve_kiro_bin

        env = {k: v for k, v in os.environ.items() if k != "KIROCREW_KIRO_BIN"}
        with (
            patch.dict("os.environ", env, clear=True),
            patch(
                "kiro_crew.acp.client.resolve_kiro_cli",
                return_value=None,
            ),
        ):
            # Should not raise; returns either a real path or None.
            result = _resolve_kiro_bin()
            assert result is None or isinstance(result, str)


class TestMiseNodeInstallsDir:
    """ACP node resolution must honour mise's real data root.

    ``_mise_node_installs_dir`` must follow ``MISE_DATA_DIR`` and ``XDG_DATA_HOME`` like
    ``env.mise_data_dir``, for the helper and both consumers.
    """

    @pytest.fixture(autouse=True)
    def _clean_env(self, _floor_monkeypatch):
        _floor_monkeypatch.delenv("MISE_DATA_DIR", raising=False)
        _floor_monkeypatch.delenv("XDG_DATA_HOME", raising=False)

    def test_default_layout_is_unchanged(self, tmp_path, monkeypatch):
        from kiro_crew.acp import client as client_mod

        monkeypatch.setattr(client_mod.platform_compat, "IS_WINDOWS", False)
        monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path))
        assert (
            client_mod._mise_node_installs_dir()
            == tmp_path / ".local" / "share" / "mise" / "installs" / "node"
        )

    def test_windows_node_exe_in_the_version_folder_is_resolved(self, tmp_path, monkeypatch):
        """mise on Windows: data dir ``%LOCALAPPDATA%\\mise``, and ``node.exe`` in the
        version folder itself. A ``.cmd`` launcher there gets no interpreter."""
        from kiro_crew.acp import client as client_mod

        monkeypatch.setattr(client_mod.platform_compat, "IS_WINDOWS", True)
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "L"))
        version_dir = tmp_path / "L" / "mise" / "installs" / "node" / "20.0.0"
        script = version_dir / "node_modules" / "adapter" / "cli.js"
        script.parent.mkdir(parents=True)
        script.write_text("#!/usr/bin/env node\n")
        shim = version_dir / "adapter.cmd"
        shim.write_text("@echo off\n")
        assert client_mod._resolve_node_for_script(str(script)) is None

        (version_dir / "node.exe").write_bytes(b"MZ")
        node = str(version_dir.resolve() / "node.exe")
        assert client_mod._resolve_node_for_script(str(script)) == node
        assert client_mod._resolve_node_for_script(str(shim)) is None

    def test_windows_older_mise_root_is_read_second(self, tmp_path, monkeypatch):
        """On Windows ``~\\.local\\share\\mise``, mise's data dir there before
        ``%LOCALAPPDATA%\\mise``, is the second installs dir; ``MISE_DATA_DIR`` or a
        POSIX host leaves one."""
        from kiro_crew.acp import client as client_mod
        from kiro_crew.acp import launch

        monkeypatch.setattr(client_mod.platform_compat, "IS_WINDOWS", True)
        monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path))
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "L"))
        new = tmp_path / "L" / "mise" / "installs" / "node"
        old = tmp_path / ".local" / "share" / "mise" / "installs" / "node"
        assert launch._mise_node_installs_dirs() == (new, old)
        for installs in (new, old):
            version_dir = installs / "22.0.0"
            script = version_dir / "node_modules" / "adapter" / "cli.js"
            script.parent.mkdir(parents=True)
            script.write_text("#!/usr/bin/env node\n")
            (version_dir / "node.exe").write_bytes(b"MZ")
            node = str(version_dir.resolve() / "node.exe")
            assert client_mod._resolve_node_for_script(str(script)) == node

        monkeypatch.setenv("MISE_DATA_DIR", str(tmp_path / "moved"))
        assert launch._mise_node_installs_dirs() == (tmp_path / "moved" / "installs" / "node",)
        monkeypatch.delenv("MISE_DATA_DIR")
        monkeypatch.setattr(client_mod.platform_compat, "IS_WINDOWS", False)
        assert launch._mise_node_installs_dirs() == (old,)

    def test_mise_data_dir_env_is_honoured(self, tmp_path, monkeypatch):
        from kiro_crew.acp import client as client_mod

        monkeypatch.setenv("MISE_DATA_DIR", str(tmp_path / "custom-mise"))
        assert (
            client_mod._mise_node_installs_dir() == tmp_path / "custom-mise" / "installs" / "node"
        )

    def test_xdg_data_home_is_honoured(self, tmp_path, monkeypatch):
        from kiro_crew.acp import client as client_mod

        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
        assert (
            client_mod._mise_node_installs_dir() == tmp_path / "xdg" / "mise" / "installs" / "node"
        )

    @_POSIX_EXEC_PATHS_ONLY
    def test_resolve_node_for_script_under_custom_mise_data_dir(self, tmp_path, monkeypatch):
        from kiro_crew.acp import client as client_mod

        monkeypatch.setenv("MISE_DATA_DIR", str(tmp_path / "custom-mise"))
        version_dir = tmp_path / "custom-mise" / "installs" / "node" / "22.1.0"
        node_bin = version_dir / "bin" / "node"
        node_bin.parent.mkdir(parents=True)
        node_bin.write_text("#!/bin/sh\nexit 0\n")
        node_bin.chmod(0o755)
        script = version_dir / "lib" / "node_modules" / "some-tool" / "cli.js"
        script.parent.mkdir(parents=True)
        script.write_text("#!/usr/bin/env node\n")

        assert client_mod._resolve_node_for_script(str(script)) == str(node_bin)

    @_POSIX_EXEC_PATHS_ONLY
    def test_resolve_node_for_script_outside_mise_returns_none(self, tmp_path, monkeypatch):
        from kiro_crew.acp import client as client_mod

        monkeypatch.setenv("MISE_DATA_DIR", str(tmp_path / "custom-mise"))
        script = tmp_path / "elsewhere" / "cli.js"
        script.parent.mkdir(parents=True)
        script.write_text("#!/usr/bin/env node\n")

        assert client_mod._resolve_node_for_script(str(script)) is None
