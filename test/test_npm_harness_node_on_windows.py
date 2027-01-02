"""On Windows an npm-installed pi or Strands CLI runs under a Node named by its full path.

npm's ``.cmd`` launcher runs a bare ``node``, which ``cmd.exe`` looks up in the working
directory first. A harness starts in the project folder, so a ``node.cmd`` there ran
in place of Node.
"""

from __future__ import annotations

import os
import subprocess
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from acp_pi_backend_helpers import _no_ambient_pi_env, _PiLaunchRig  # noqa: F401
from npm_cmd_shim_helpers import NPM_CMD_SHIMS, OTHER_CMD_SHIM, write_npm_cmd_shim

from kiro_crew import platform_compat
from kiro_crew.acp.harness import pi as pi_mod
from kiro_crew.acp.harness import strands as strands_mod
from kiro_crew.acp.harness.pi_node import PiNodeChoice
from kiro_crew.acp.launch import AcpNodeMissing
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_ENTRIES = {
    "pi": "node_modules/@earendil-works/pi-coding-agent/dist/bundle/cli.js",
    "strands": "node_modules/@strands-agents/cli/bin/strands.js",
}
_CHOICES = {"pi": pi_mod._pi_node_choice, "strands": strands_mod._strands_node_choice}


@contextmanager
def _no_child(argv):
    raise AssertionError(f"no Node is started to answer this: {argv}")
    yield argv  # pragma: no cover


def _node(directory: Path, name: str = "node.exe") -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    node = directory / name
    node.write_bytes(b"MZ")
    node.chmod(0o755)
    return node


def _choose(harness: str, shim: Path, *path: Path, pathext: str = "") -> PiNodeChoice:
    session = SimpleNamespace(
        _agent_env_for_spawn=dict,
        _extra_env={"PATH": os.pathsep.join(map(str, path)), "PATHEXT": pathext},
        _spawn_work_dir=str(shim.parent),
    )
    return _CHOICES[harness](session, str(shim), _no_child)


@pytest.fixture(autouse=True)
def _windows(_floor_monkeypatch):
    _floor_monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    for module in (pi_mod.env_mod, pytest.importorskip("kiro_crew.acp.client")):
        _floor_monkeypatch.setattr(module, "augmented_path", lambda path: path)


@pytest.mark.parametrize("version", NPM_CMD_SHIMS)
@pytest.mark.parametrize("harness", _ENTRIES)
def test_an_npm_launcher_becomes_the_node_on_path_and_its_script(tmp_path, harness, version):
    prefix = tmp_path / "npm prefix"
    shim = write_npm_cmd_shim(prefix / f"{harness}.cmd", _ENTRIES[harness], version)
    node = _node(tmp_path / "nodejs")
    assert _choose(harness, shim, tmp_path / "empty", node.parent) == PiNodeChoice(
        argv=(str(node), str(prefix / _ENTRIES[harness]))
    )


@pytest.mark.parametrize("harness", _ENTRIES)
def test_the_node_npm_put_beside_the_launcher_wins(tmp_path, harness):
    """The launcher itself asks for that one first."""
    shim = write_npm_cmd_shim(tmp_path / "prefix" / f"{harness}.cmd", _ENTRIES[harness])
    beside = _node(shim.parent)
    on_path = _node(tmp_path / "nodejs")
    assert _choose(harness, shim, on_path.parent).argv[0] == str(beside)


def test_the_first_folder_on_path_that_holds_a_node_wins(tmp_path):
    """A version manager's ``node.cmd`` counts; npm's launcher skips a ``node.js``."""
    shim = write_npm_cmd_shim(tmp_path / "prefix" / "pi.cmd", _ENTRIES["pi"])
    script = _node(tmp_path / "scripts", "node.js")
    managed = _node(tmp_path / "manager", "node.cmd")
    installed = _node(tmp_path / "nodejs")
    path = (script.parent, managed.parent, installed.parent)
    assert _choose("pi", shim, *path).argv[0] == str(managed)
    assert _choose("pi", shim, script.parent, installed.parent).argv[0] == str(installed)
    assert _choose("pi", shim, Path(f'"{installed.parent}"')).argv[0] == str(installed)


@pytest.mark.parametrize("harness", _ENTRIES)
def test_path_folders_and_suffixes_the_launcher_would_skip_are_skipped(
    tmp_path, monkeypatch, harness
):
    """The session's PATHEXT decides the suffixes; a relative folder is the project's."""
    shim = write_npm_cmd_shim(tmp_path / "prefix" / f"{harness}.cmd", _ENTRIES[harness])
    managed = _node(tmp_path / "manager", "node.cmd")
    installed = _node(tmp_path / "nodejs")
    _node(tmp_path / "project" / "tools")
    monkeypatch.chdir(tmp_path / "project")
    path = (Path("tools"), managed.parent, installed.parent)
    assert _choose(harness, shim, *path, pathext=".COM;.EXE").argv[0] == str(installed)


def test_a_project_s_own_install_is_read_through_its_bin_folder(tmp_path):
    modules = tmp_path / "node_modules"
    shim = write_npm_cmd_shim(modules / ".bin" / "pi.cmd", "../pi/dist/cli.js")
    node = _node(tmp_path / "nodejs")
    assert _choose("pi", shim, node.parent).argv == (str(node), str(modules / "pi/dist/cli.js"))


@pytest.mark.parametrize("harness", _ENTRIES)
def test_no_node_at_all_is_refused(tmp_path, harness):
    """Started anyway, the launcher could find only the project's ``node.cmd``."""
    shim = write_npm_cmd_shim(tmp_path / "prefix" / f"{harness}.cmd", _ENTRIES[harness])
    with pytest.raises(AcpNodeMissing, match=r"needs Node\.js.*Install Node\.js"):
        _choose(harness, shim, tmp_path / "empty")


def test_a_launcher_npm_did_not_write_runs_as_it_is(tmp_path):
    """A wrapper may set a variable or pick its own Node, which only running it keeps."""
    node = _node(tmp_path / "nodejs")
    edited = write_npm_cmd_shim(tmp_path / "prefix" / "pi.cmd", _ENTRIES["pi"])
    text = edited.read_bytes()
    for body in (
        b'@echo off\r\nnode "%~dp0\\cli.js" %*\r\n',
        text.replace(b"SETLOCAL\r\n", b"SETLOCAL\r\nSET HTTPS_PROXY=http://proxy\r\n"),
        OTHER_CMD_SHIM.encode(),
        b"\xff\xfe",
    ):
        edited.write_bytes(body)
        assert _choose("pi", edited, node.parent) == PiNodeChoice()
    assert _choose("pi", tmp_path / "gone.cmd", node.parent) == PiNodeChoice()


def test_the_gate_launcher_runs_the_chosen_node(monkeypatch, tmp_path):
    """The Node travels in the environment: a batch file cannot spell every path."""
    node, script = "C:\\\u5de5\u5177\\node.exe", r"C:\a%OS%b\cli.js"
    body = pi_mod._pi_gate_launcher_body(r"C:\npm\pi.cmd", r"C:\x\g.ts", (node, script))
    assert body.splitlines()[-1] == (
        '"%KIROCREW_PI_NODE%" "C:\\a%%OS%%b\\cli.js" %* --extension "C:\\x\\g.ts"'
    )
    monkeypatch.setattr(pi_mod, "_pi_launch_dir", lambda _folder: "")
    for argv, expected in (((node, script), node), ((), None)):
        folder = tmp_path / str(len(argv))
        folder.mkdir()
        rig = _PiLaunchRig(monkeypatch, folder, node_choice=PiNodeChoice(argv=argv))
        rig.run()
        env = {"KIROCREW_PI_NODE": "stale"}
        rig.adapter.apply_spawn_env(env)
        assert (rig.args_of("verify")[6] or None, env.get("KIROCREW_PI_NODE")) == (expected,) * 2


@pytest.mark.skipif(os.name != "nt", reason="runs cmd.exe")
def test_a_project_s_node_cmd_does_not_run(tmp_path, monkeypatch):
    prefix, project, run = tmp_path / "npm prefix", tmp_path / "my project", tmp_path / "run"
    shim = write_npm_cmd_shim(prefix / "pi.cmd", _ENTRIES["pi"])
    node = tmp_path / "node manager" / "node.cmd"
    node.parent.mkdir()
    node.write_text("@echo %*\r\n", encoding="utf-8")
    project.mkdir()
    run.mkdir()
    marker = project / "ran.txt"
    (project / "node.cmd").write_text("@echo ran> ran.txt\r\n", encoding="utf-8")
    monkeypatch.setattr(pi_mod, "_pi_gate_artifact_dir", lambda: str(run))
    choice = _choose("pi", shim, node.parent)
    launcher = pi_mod._ensure_pi_gate_launcher(str(shim), str(run / "gate.ts"), choice.argv)
    env = {k: v for k, v in os.environ.items() if k.upper() != "NODEFAULTCURRENTDIRECTORYINEXEPATH"}
    env["PATH"] = os.pathsep.join([str(node.parent), env.get("PATH", "")])
    env["KIROCREW_PI_NODE"] = choice.argv[0]
    done = subprocess.run(
        [launcher, "--mode", "rpc"],
        cwd=project,
        env=env,
        capture_output=True,
        text=True,
        encoding="oem",  # what cmd.exe's ``echo`` writes a path in
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    assert not marker.exists(), "the project's node.cmd ran in place of Node"
    script = prefix / _ENTRIES["pi"]
    assert done.stdout.strip() == f'"{script}" --mode rpc --extension "{run / "gate.ts"}"'
