"""The doctor's node row on a harness that serves ACP from its own binary.

OpenCode and goose release a native binary (``SelfServedLaunch.ships_native``). When
every selected role runs on one of those, a ``node`` missing from PATH is not a gap.
A launcher script of the same harness (an npm or pnpm shim) may run on PATH's Node,
and any role on a Node CLI (Strands, Copilot) or a Node adapter (Claude's, say) keeps
the install advice, whatever launcher starts it.
"""

from __future__ import annotations

import contextlib
import io
import os
import subprocess
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from conftest import requires_symlinks
from kiro_crew import cli_doctor
from kiro_crew.acp_backends import (
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_COPILOT,
    ACP_BACKEND_KAS,
    ACP_BACKEND_OPENCODE,
    ACP_BACKEND_STRANDS,
)

FLOOR_TEXT = "v22.12.0"
NOT_NEEDED = "  node:        ⏭  not on PATH; not needed (no selected harness uses Node from PATH)\n"
PATH_TOOLS_NOTE = (
    "               Tools run from PATH (for example MCP servers started with npx) "
    f"may still need {FLOOR_TEXT} or newer.\n"
)


def _native(tmp_path: Path) -> str:
    binary = tmp_path / "opencode"
    binary.write_bytes(b"\x7fELF\x02\x01\x01\x00")
    return str(binary)


def _need(monkeypatch, choices: list[object], binary: str | None, *, bundle_route=False) -> bool:
    monkeypatch.setattr(
        "kiro_crew.crewmate_harness.configured_harness_choices", lambda cfg, **_kw: choices
    )
    monkeypatch.setattr("kiro_crew.agent_sdk.drivers.acp.self_served_binary", lambda b: binary)
    return cli_doctor._selected_roles_need_path_node(object(), bundle_route=bundle_route)


def test_a_native_self_served_binary_needs_no_node(monkeypatch, tmp_path: Path) -> None:
    assert not _need(monkeypatch, [ACP_BACKEND_OPENCODE] * 2, _native(tmp_path))


def test_a_missing_self_served_binary_keeps_the_advice(monkeypatch) -> None:
    # Its install command is npm's, so the advice is still the way to it.
    assert _need(monkeypatch, [ACP_BACKEND_OPENCODE], None)


def test_an_npm_shim_with_a_node_shebang_needs_node(monkeypatch, tmp_path: Path) -> None:
    shim = tmp_path / "opencode"
    shim.write_text("#!/usr/bin/env node\nrequire('./bin.js')\n", encoding="utf-8")
    assert _need(monkeypatch, [ACP_BACKEND_OPENCODE], str(shim))


def test_a_shell_launcher_needs_node(monkeypatch, tmp_path: Path) -> None:
    launcher = tmp_path / "strands"
    launcher.write_text('#!/bin/sh\nexec node strands.js "$@"\n', encoding="utf-8")
    assert _need(monkeypatch, [ACP_BACKEND_OPENCODE], str(launcher))


@pytest.mark.parametrize("name", ["opencode.cmd", "opencode.CMD", "opencode.ps1"])
def test_a_windows_npm_wrapper_needs_node(monkeypatch, tmp_path: Path, name: str) -> None:
    wrapper = tmp_path / name
    wrapper.write_text("@ECHO off\r\n", encoding="utf-8")
    assert _need(monkeypatch, [ACP_BACKEND_OPENCODE], str(wrapper))


def test_a_missing_resolved_binary_needs_node(monkeypatch, tmp_path: Path) -> None:
    assert _need(monkeypatch, [ACP_BACKEND_OPENCODE], str(tmp_path / "missing"))


def test_an_unreadable_resolved_binary_needs_node(monkeypatch, tmp_path: Path) -> None:
    binary = tmp_path / "opencode"
    binary.write_bytes(b"\x7fELF")
    # safe_read_prefix answers None for a path the sensitive-path gate refuses, too.
    monkeypatch.setattr("kiro_crew.hooks.safe_read_prefix", lambda raw, n, **_kw: None)
    assert _need(monkeypatch, [ACP_BACKEND_OPENCODE], str(binary))


def test_an_override_on_a_network_share_needs_node_without_resolving(monkeypatch) -> None:
    from kiro_crew.acp_backends import ACP_BACKEND_LAUNCH

    resolved: list[str] = []
    monkeypatch.setenv(ACP_BACKEND_LAUNCH[ACP_BACKEND_OPENCODE].bin_env_var, r"\\host\share\oc.exe")
    monkeypatch.setattr(os, "name", "nt")
    monkeypatch.setattr("kiro_crew.hook_runtime.windows_paths.unc_probe_allowed", lambda raw: False)
    monkeypatch.setattr(
        "kiro_crew.crewmate_harness.configured_harness_choices",
        lambda cfg, **_kw: [ACP_BACKEND_OPENCODE],
    )
    monkeypatch.setattr(
        "kiro_crew.agent_sdk.drivers.acp.self_served_binary",
        lambda b: resolved.append(b) or None,
    )
    assert cli_doctor._selected_roles_need_path_node(object(), bundle_route=False)
    assert resolved == []


def test_a_windows_pe_binary_needs_no_node(monkeypatch, tmp_path: Path) -> None:
    binary = tmp_path / "opencode.exe"
    binary.write_bytes(b"MZ\x90\x00")
    assert not _need(monkeypatch, [ACP_BACKEND_OPENCODE], str(binary))


def _linked_global_bin(tmp_path: Path, content: bytes) -> str:
    target = tmp_path / "lib" / "node_modules" / "opencode-ai" / "bin" / "opencode"
    target.parent.mkdir(parents=True)
    target.write_bytes(content)
    link = tmp_path / "bin" / "opencode"
    link.parent.mkdir()
    os.symlink(target, link)
    return str(link)


@requires_symlinks
def test_a_global_bin_linked_to_a_node_script_needs_node(monkeypatch, tmp_path: Path) -> None:
    link = _linked_global_bin(tmp_path, b"#!/usr/bin/env node\nrequire('./run.js')\n")
    assert _need(monkeypatch, [ACP_BACKEND_OPENCODE], link)


@requires_symlinks
def test_a_native_binary_inside_node_modules_needs_no_node(monkeypatch, tmp_path: Path) -> None:
    # opencode-ai's postinstall replaces its bin with the platform binary.
    link = _linked_global_bin(tmp_path, b"\x7fELF\x02\x01\x01\x00")
    assert not _need(monkeypatch, [ACP_BACKEND_OPENCODE], link)


def test_a_role_on_a_node_adapter_keeps_the_advice(monkeypatch, tmp_path: Path) -> None:
    assert _need(monkeypatch, [ACP_BACKEND_OPENCODE, ACP_BACKEND_CLAUDE], _native(tmp_path))


@pytest.mark.parametrize("backend", [ACP_BACKEND_STRANDS, ACP_BACKEND_COPILOT])
def test_a_node_cli_behind_a_native_shim_needs_node(monkeypatch, tmp_path: Path, backend) -> None:
    # Volta's and mise's shims are native files that start the CLI's Node script.
    assert _need(monkeypatch, [backend] * 2, _native(tmp_path))


def test_each_harness_is_resolved_once_however_many_roles_select_it(
    monkeypatch, tmp_path: Path
) -> None:
    resolved: list[str] = []
    binary = _native(tmp_path)
    monkeypatch.setattr(
        "kiro_crew.crewmate_harness.configured_harness_choices",
        lambda cfg, **_kw: [ACP_BACKEND_OPENCODE] * 3,
    )
    monkeypatch.setattr(
        "kiro_crew.agent_sdk.drivers.acp.self_served_binary",
        lambda b: resolved.append(b) or binary,
    )
    assert not cli_doctor._selected_roles_need_path_node(object(), bundle_route=False)
    assert resolved == [ACP_BACKEND_OPENCODE]


def test_a_named_pipe_on_path_needs_node_without_blocking(monkeypatch, tmp_path: Path) -> None:
    if not hasattr(os, "mkfifo"):
        pytest.skip("no named pipes on this platform")
    fifo = tmp_path / "opencode"
    os.mkfifo(fifo)
    assert _need(monkeypatch, [ACP_BACKEND_OPENCODE], str(fifo))


def test_kas_counts_as_node_free_only_on_the_bundle_route(monkeypatch, tmp_path: Path) -> None:
    choices: list[object] = [ACP_BACKEND_KAS, ACP_BACKEND_OPENCODE]
    assert not _need(monkeypatch, choices, _native(tmp_path), bundle_route=True)
    assert _need(monkeypatch, choices, _native(tmp_path), bundle_route=False)


def test_no_choice_at_all_keeps_the_advice(monkeypatch) -> None:
    assert _need(monkeypatch, [], None)


def test_the_row_without_node_says_it_is_not_needed(monkeypatch) -> None:
    monkeypatch.setattr(cli_doctor.shutil, "which", lambda name, **_kw: None)
    issues: list[str] = []
    buf = io.StringIO()
    with redirect_stdout(buf):
        cli_doctor._report_node(issues, node_unused=True)
    assert buf.getvalue() == NOT_NEEDED + PATH_TOOLS_NOTE
    assert issues == []


@pytest.mark.parametrize("stdout", ["v18.20.8\n", "v22.11.0\n"])
def test_an_old_node_is_a_warning_and_no_issue(monkeypatch, stdout: str) -> None:
    monkeypatch.setattr(
        cli_doctor.shutil, "which", lambda name, **_kw: "/usr/bin/node" if name == "node" else None
    )
    monkeypatch.setattr(
        cli_doctor.subprocess,
        "run",
        lambda argv, **kw: subprocess.CompletedProcess(args=argv, returncode=0, stdout=stdout),
    )
    issues: list[str] = []
    buf = io.StringIO()
    with redirect_stdout(buf):
        cli_doctor._report_node(issues, node_unused=True)
    assert buf.getvalue() == (
        f"  node:        ⚠  {stdout.strip()} on PATH < {FLOOR_TEXT}; "
        "no selected harness uses Node from PATH\n" + PATH_TOOLS_NOTE
    )
    assert issues == []


def test_doctor_on_a_native_opencode_main_role_prints_no_install_advice(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    """The whole ``_doctor()`` run, as the issue's repro: OpenCode for the main role and
    its Bots, no ``node`` on PATH."""
    from kiro_crew.config.loader import KiroCrewConfig

    native = _native(tmp_path)

    def _opencode_config() -> KiroCrewConfig:
        cfg = KiroCrewConfig()
        cfg.stt.enabled = False
        cfg.agent.acp_backend = ACP_BACKEND_OPENCODE
        cfg.agent.member_acp_backend = ACP_BACKEND_OPENCODE
        return cfg

    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls: _opencode_config()))
    monkeypatch.setattr(KiroCrewConfig, "load_credentials", lambda self, **kw: {})
    monkeypatch.setattr(
        "kiro_crew.agent_sdk.drivers.acp.self_served_binary", lambda b: native, raising=False
    )

    async def _probe(server):
        server.status = "ok"
        server.tools = []
        return server

    mock_run = MagicMock(returncode=0, stdout="", stderr="")
    with (
        patch(
            "kiro_crew.cli_doctor.shutil.which",
            side_effect=lambda b, **_kw: None if b == "node" else f"/usr/local/bin/{b}",
        ),
        patch("kiro_crew.cli_doctor.KIRO_AGENTS_DIR", tmp_path),
        patch("kiro_crew.cli_doctor.subprocess.run", return_value=mock_run),
        patch("urllib.request.urlopen"),
        patch("kiro_crew.cli_doctor.is_local_only", return_value=True),
        patch("kiro_crew.cli_doctor.config_dir", return_value=tmp_path),
        patch("kiro_crew.cli_doctor.probe_server", side_effect=_probe),
        patch.dict(
            "os.environ",
            {"KIROCREW_PROJECT_DIR": "", "SLACK_APP_TOKEN": "", "SLACK_BOT_TOKEN": ""},
            clear=False,
        ),
    ):
        # Exits non-zero only when another row of this stubbed host reports an issue.
        with contextlib.suppress(SystemExit):
            cli_doctor._doctor()
    out = capsys.readouterr().out
    assert NOT_NEEDED + PATH_TOOLS_NOTE in out
    assert "Fix: install Node.js" not in out
