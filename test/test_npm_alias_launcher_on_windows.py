"""On Windows a harness installed under an npm alias starts without npm's ``.cmd`` launcher.

``npm i -g team@npm:<package>`` puts the package in ``node_modules/team``, so only the
launcher's own text says which file it runs. Started as it is, the launcher looks ``node``
up in the project folder first.
"""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import tarfile
from pathlib import Path

import pytest
from installer_test_helpers import run_bounded
from npm_cmd_shim_helpers import NPM_CMD_SHIMS, OTHER_CMD_SHIM, write_npm_cmd_shim

from kiro_crew import env as env_mod
from kiro_crew import platform_compat
from kiro_crew.acp import launch as launch_mod
from kiro_crew.acp import npm_windows_shim
from kiro_crew.agent_sdk.backends import ACP_BACKEND_COPILOT, ACP_BACKEND_OPENCODE

_LOADER = "node_modules/team/npm-loader.js"
_ADAPTERS = {
    "claude-agent-acp": "@agentclientprotocol/claude-agent-acp/dist/index.js",
    "codex-acp": "@agentclientprotocol/codex-acp/dist/index.js",
    "pi-acp": "pi-acp/dist/index.js",
}


@pytest.fixture(autouse=True)
def _windows(_floor_monkeypatch, tmp_path):
    client_mod = pytest.importorskip("kiro_crew.acp.client")
    _floor_monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    _floor_monkeypatch.setattr(client_mod, "_mise_which", lambda _tool: None)
    for module in (env_mod, client_mod):
        _floor_monkeypatch.setattr(module, "augmented_path", lambda path: path)
    _floor_monkeypatch.setenv("MISE_DATA_DIR", str(tmp_path / "no-mise"))
    _floor_monkeypatch.setenv("PATHEXT", ".COM;.EXE;.BAT;.CMD")
    (tmp_path / "cwd").mkdir()
    _floor_monkeypatch.chdir(tmp_path / "cwd")  # Windows ``which`` looks there as well


def _file(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"MZ")
    path.chmod(0o755)
    return path


def _copilot(shim: Path, *path: Path, **env: str) -> list[str]:
    session = {"PATH": os.pathsep.join(map(str, path)), **env}
    return launch_mod.self_served_command(ACP_BACKEND_COPILOT, str(shim), session)


def _adapter(monkeypatch, name: str, shim: Path, path: Path) -> list[str] | None:
    monkeypatch.setenv("PATH", str(path))
    monkeypatch.setenv("TEST_ADAPTER_BIN", str(shim))
    return launch_mod._resolve_node_adapter_argv(
        bin_name=name,
        override_env="TEST_ADAPTER_BIN",
        vendored_entry=lambda: None,
        package_entry=Path(_ADAPTERS[name]),
    )[0]


@pytest.mark.parametrize("version", NPM_CMD_SHIMS)
@pytest.mark.parametrize("adapter", _ADAPTERS)
def test_an_aliased_adapter_runs_as_its_script_under_node(tmp_path, monkeypatch, adapter, version):
    prefix = tmp_path / "npm prefix"
    script = _file(prefix / "node_modules/team/dist/index.js")
    shim = write_npm_cmd_shim(prefix / f"{adapter}.cmd", "node_modules/team/dist/index.js", version)
    node = _file(tmp_path / "nodejs" / "node.exe")
    argv = _adapter(monkeypatch, adapter, shim, node.parent)
    assert argv == [str(node), str(script.resolve())]


def test_an_aliased_adapter_with_no_node_keeps_its_launcher(tmp_path, monkeypatch):
    """The gateway's PATH has none, but a scheduled job may bring a PATH that has one."""
    _file(tmp_path / "node_modules/team/dist/index.js")
    shim = write_npm_cmd_shim(tmp_path / "pi-acp.cmd", "node_modules/team/dist/index.js")
    shim.chmod(0o755)
    assert _adapter(monkeypatch, "pi-acp", shim, tmp_path / "empty") == [os.path.realpath(shim)]


@pytest.mark.parametrize("version", NPM_CMD_SHIMS)
def test_an_aliased_copilot_runs_as_its_loader_under_node(tmp_path, version):
    script = _file(tmp_path / "prefix" / _LOADER)
    shim = write_npm_cmd_shim(tmp_path / "prefix" / "copilot.cmd", _LOADER, version)
    node = _file(tmp_path / "nodejs" / "node.exe")
    assert _copilot(shim, tmp_path / "empty", node.parent) == [str(node), str(script.resolve())]
    beside = _file(shim.parent / "node.exe")
    assert _copilot(shim, node.parent)[0] == str(beside)


def test_an_aliased_opencode_runs_as_its_program(tmp_path):
    program = "node_modules/team/bin/opencode.exe"
    target = _file(tmp_path / program)
    shim = write_npm_cmd_shim(tmp_path / "opencode.cmd", program, "program")
    argv = launch_mod.self_served_command(ACP_BACKEND_OPENCODE, str(shim), {"PATH": ""})
    assert argv == [str(target.resolve())]


def test_an_alias_in_a_project_is_read_through_its_bin_folder(tmp_path):
    script = _file(tmp_path / _LOADER)
    shim = write_npm_cmd_shim(tmp_path / "node_modules/.bin/copilot.cmd", "../team/npm-loader.js")
    node = _file(tmp_path / "nodejs" / "node.exe")
    assert _copilot(shim, node.parent) == [str(node), str(script.resolve())]


def test_a_global_folder_may_itself_be_named_bin(tmp_path):
    script = _file(tmp_path / ".bin" / _LOADER)
    shim = write_npm_cmd_shim(tmp_path / ".bin" / "copilot.cmd", _LOADER)
    node = _file(tmp_path / "nodejs" / "node.exe")
    assert _copilot(shim, node.parent) == [str(node), str(script.resolve())]


def test_an_alias_keeps_a_version_manager_s_node_cmd(tmp_path):
    """Its launcher would run under the first one on PATH; a ``node.js`` is not one."""
    _file(tmp_path / "prefix" / _LOADER)
    shim = write_npm_cmd_shim(tmp_path / "prefix" / "copilot.cmd", _LOADER)
    managed = _file(tmp_path / "manager" / "node.cmd")
    assert _copilot(shim, managed.parent)[0] == str(managed)
    node = _file(tmp_path / "nodejs" / "node.exe")
    script = _file(tmp_path / "scripts" / "node.js")
    assert _copilot(shim, managed.parent, node.parent)[0] == str(managed)
    assert _copilot(shim, script.parent, Path(f'"{node.parent}"'))[0] == str(node)


def test_an_alias_s_node_has_a_suffix_the_child_s_pathext_names(tmp_path, monkeypatch):
    """The launcher reads the variable in its own environment, not the gateway's."""
    _file(tmp_path / "prefix" / _LOADER)
    shim = write_npm_cmd_shim(tmp_path / "prefix" / "copilot.cmd", _LOADER)
    managed = _file(tmp_path / "manager" / "node.cmd")
    node = _file(tmp_path / "nodejs" / "node.exe")
    path = (managed.parent, node.parent)
    assert _copilot(shim, *path, PATHEXT=".EXE")[0] == str(node)
    monkeypatch.setattr(npm_windows_shim, "agent_env_overlay", lambda: {"PATHEXT": ".EXE"})
    assert _copilot(shim, *path)[0] == str(node)
    assert _copilot(shim, *path, PATHEXT=".EXE;.CMD")[0] == str(managed)


def test_an_aliased_copilot_with_no_node_refuses_to_start(tmp_path, monkeypatch):
    _file(tmp_path / "prefix" / _LOADER)
    shim = write_npm_cmd_shim(tmp_path / "prefix" / "copilot.cmd", _LOADER)
    monkeypatch.setattr(env_mod, "_extra_mcp_path_dirs", lambda: [])
    with pytest.raises(launch_mod.AcpNodeMissing, match="Install Node.js"):
        _copilot(shim, tmp_path / "empty")


def test_an_aliased_copilot_uses_node_from_a_contributed_mcp_folder(tmp_path, monkeypatch):
    script = _file(tmp_path / "prefix" / _LOADER)
    shim = write_npm_cmd_shim(tmp_path / "prefix" / "copilot.cmd", _LOADER)
    node = _file(tmp_path / "mcp" / "node.exe")
    monkeypatch.setattr(env_mod, "_extra_mcp_path_dirs", lambda: [str(node.parent)])
    assert _copilot(shim, tmp_path / "empty") == [str(node), str(script.resolve())]


def test_the_bin_folder_may_be_spelled_in_capitals(tmp_path):
    """Windows finds the same folder, and npm names it only in lower case."""
    script = _file(tmp_path / "NODE_MODULES/team/npm-loader.js")
    shim = write_npm_cmd_shim(tmp_path / "NODE_MODULES/.BIN/copilot.cmd", "../team/npm-loader.js")
    node = _file(tmp_path / "nodejs" / "node.exe")
    assert _copilot(shim, node.parent) == [str(node), str(script.resolve())]


@pytest.mark.parametrize(
    "script",
    [
        "../outside.js",
        "node_modules/../outside.js",
        "node_modules/team/../../../outside.js",
        "outside.js",
        "node_modules/team/gone.js",
        "node_modules",
    ],
)
def test_a_script_outside_npm_s_folder_is_not_taken_from_the_text(tmp_path, script):
    prefix = tmp_path / "prefix"
    for name in ("outside.js", "prefix/outside.js", f"prefix/{_LOADER}"):
        _file(tmp_path / name)
    shim = write_npm_cmd_shim(prefix / "copilot.cmd", script)
    node = _file(tmp_path / "nodejs" / "node.exe")
    assert _copilot(shim, node.parent) == [str(shim)]


def test_a_launcher_npm_did_not_write_runs_as_it_is(tmp_path):
    _file(tmp_path / _LOADER)
    node = _file(tmp_path / "nodejs" / "node.exe")
    shim = write_npm_cmd_shim(tmp_path / "copilot.cmd", _LOADER)
    text = shim.read_bytes()
    for body in (
        b'@echo off\r\nnode "%~dp0\\node_modules\\team\\npm-loader.js" %*\r\n',
        text.replace(b"SETLOCAL\r\n", b"SETLOCAL\r\nSET HTTPS_PROXY=http://proxy\r\n"),
        OTHER_CMD_SHIM.replace("{}", _LOADER.replace("/", "\\")).encode(),
        b"\xff\xfe",
    ):
        shim.write_bytes(body)
        assert _copilot(shim, node.parent) == [str(shim)]
    other = write_npm_cmd_shim(tmp_path / "gh-copilot.cmd", _LOADER)
    assert _copilot(other, node.parent) == [str(other)]


@pytest.mark.skipif(os.name != "nt", reason="npm writes .cmd launchers on Windows only")
def test_a_package_npm_installed_under_an_alias_starts_past_a_project_s_node_cmd(tmp_path):
    """A real ``npm install``, offline, from a package made here."""
    npm, node = shutil.which("npm"), shutil.which("node.exe")
    if not (npm and node):
        assert not os.environ.get("CI"), "the Windows runner has Node and npm"
        pytest.skip("needs Node.js with npm on PATH")
    package = tmp_path / "copilot.tgz"
    manifest = {"name": "@github/copilot", "version": "1.0.0", "bin": {"copilot": "npm-loader.js"}}
    loader = "#!/usr/bin/env node\nconsole.log('started', process.argv.slice(2).join(' '))\n"
    with tarfile.open(package, "w:gz") as tar:
        for name, text in (("package.json", json.dumps(manifest)), ("npm-loader.js", loader)):
            info = tarfile.TarInfo(f"package/{name}")
            info.size = len(text)
            tar.addfile(info, io.BytesIO(text.encode()))
    prefix, project = tmp_path / "npm prefix", tmp_path / "my project"
    prefix.mkdir()
    project.mkdir()

    def run(argv: list[str], cwd: Path, **env: str) -> subprocess.CompletedProcess[str]:
        keep = {
            k.lower(): v
            for k, v in os.environ.items()
            if k.upper() != "NODEFAULTCURRENTDIRECTORYINEXEPATH"
        }
        return run_bounded(argv, {**keep, **env}, cwd=str(cwd))

    npm_env = dict(
        npm_config_cache=str(tmp_path / "npm cache"),
        npm_config_userconfig=str(tmp_path / "user.npmrc"),
        npm_config_globalconfig=str(tmp_path / "global.npmrc"),
        npm_config_logs_dir=str(tmp_path / "npm logs"),
        npm_config_dry_run="false",
        NODE_DISABLE_COMPILE_CACHE="1",  # npm turns it on, in the machine's temp folder
    )
    version = run([npm, "--version"], tmp_path, **npm_env)
    assert version.returncode == 0, version.stderr
    if int(version.stdout.split(".", 1)[0]) < 7:
        assert not os.environ.get("CI"), "the Windows runner needs npm 7 or later"
        pytest.skip("needs npm 7 or later")

    flags = ["--offline", "--bin-links=true", "--no-audit", "--no-fund", "--no-update-notifier"]
    done = run(
        [npm, "install", "-g", "--prefix", str(prefix), *flags, f"team@file:{package.as_posix()}"],
        tmp_path,
        **npm_env,
    )
    assert done.returncode == 0, done.stderr
    shim = prefix / "copilot.cmd"
    assert (prefix / _LOADER).is_file() and shim.is_file(), done.stdout

    (project / "node.cmd").write_text("@echo project node\r\n", encoding="utf-8")
    assert "project node" in run([str(shim), "--acp"], project).stdout, "the fault this is about"
    argv = _copilot(shim, Path(node).parent)
    assert Path(argv[0]).name.casefold() == "node.exe"
    assert run([*argv, "--acp"], project).stdout.strip() == "started --acp"
