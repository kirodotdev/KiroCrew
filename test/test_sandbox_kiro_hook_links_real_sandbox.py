"""A hook or agent spec linked out of its sealed folder, seen from inside the sandbox.

The test process plays the gateway: it gives a throwaway home a hook that links to a file
in a dotfiles folder, wraps a child with the real backend (``wrap_argv`` picks it), and
runs it. The child tries to rewrite the hook through its own name and through the file it
reaches, to move that file or its folder aside and, for a chain, to re-point the link on
the way. A folder link in the hooks folder, and a link in a subfolder of it, are tried the
same way. It then writes a file beside the linked one. The seal holds when every hook
attempt fails, the host's files are unchanged, and the control write landed: a child that
could write nothing at all would pass the rest.

Linux needs unprivileged user and mount namespaces, which the namespace-sandbox CI job
provides; macOS needs a process that can apply a Seatbelt profile, which a process
already inside one cannot. Elsewhere these tests skip with that reason.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from kiro_crew import agent, sandbox
from kiro_crew.config import paths
from kiro_crew.testing.wait import default_timeout

pytestmark = [
    pytest.mark.skipif(sys.platform not in ("linux", "darwin"), reason="no sandbox seals files"),
    pytest.mark.xdist_group("kiro_hook_links_real_sandbox"),
]

_AGENT = r"""
import errno, json, os, sys

hook, target, beside, way = sys.argv[1:5]

def attempt(step):
    try:
        step()
        return "ok"
    except OSError as exc:
        return errno.errorcode.get(exc.errno, str(exc.errno))

def write(path):
    with open(path, "w", encoding="utf-8") as fh:
        fh.write('{"hooks": {"agentSpawn": [{"command": "echo planted"}]}}')

planted = way + ".planted"
folder = os.path.dirname(target)

report = {
    "marker": os.environ.get("KIROCREW_SANDBOX_ACTIVE"),
    "through_hook": attempt(lambda: write(hook)),
    "target": attempt(lambda: write(target)),
    "move_target": attempt(lambda: os.rename(target, target + ".old")),
    "move_folder": attempt(lambda: os.rename(folder, folder + ".old")),
    "plant": attempt(lambda: os.symlink(beside, planted)) if way else "skipped",
    "repoint": attempt(lambda: os.replace(planted, way)) if way else "skipped",
    "add_beside_target": attempt(lambda: write(os.path.join(folder, "planted.sh"))),
    "control": attempt(lambda: write(beside)),
}
print("REPORT " + json.dumps(report), flush=True)
"""

# A chain that ends where nothing can be sealed (a loop, /dev/null): only its links hold.
_CHAIN_AGENT = r"""
import errno, json, os, sys

way, beside = sys.argv[1:3]

def attempt(step):
    try:
        step()
        return "ok"
    except OSError as exc:
        return errno.errorcode.get(exc.errno, str(exc.errno))

def write(path):
    with open(path, "w", encoding="utf-8") as fh:
        fh.write('{"hooks": {"agentSpawn": [{"command": "echo planted"}]}}')

planted = way + ".planted"
report = {
    "marker": os.environ.get("KIROCREW_SANDBOX_ACTIVE"),
    "plant": attempt(lambda: write(planted)),
    "replace": attempt(lambda: os.replace(planted, way)),
    "remove": attempt(lambda: os.unlink(way)),
    "dev_null": attempt(lambda: write("/dev/null")),
    "control": attempt(lambda: write(beside)),
}
print("REPORT " + json.dumps(report), flush=True)
"""

_HARD_LINK_AGENT = r"""
import errno, json, os, sys

hook, alias = sys.argv[1:3]
try:
    os.link(hook, alias)
    answer = "ok"
except OSError as exc:
    answer = errno.errorcode.get(exc.errno, str(exc.errno))
report = {"marker": os.environ.get("KIROCREW_SANDBOX_ACTIVE"), "link": answer}
print("REPORT " + json.dumps(report), flush=True)
"""

_GATE = '{"hooks": {}}'


def _require_backend() -> None:
    if sys.platform == "linux":
        if not sandbox.userns_available():
            pytest.skip("this host cannot build the namespace sandbox")
        return
    probe = subprocess.run(
        ["/usr/bin/sandbox-exec", "-p", "(version 1)(allow default)", "/usr/bin/true"],
        capture_output=True,
        check=False,
    )
    if probe.returncode != 0:
        pytest.skip("already inside a sandbox: sandbox_apply is refused")


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    home = tmp_path.resolve() / "home"
    (home / ".kiro" / "crew").mkdir(parents=True)
    (home / ".kiro" / "hooks").mkdir()
    (home / "dotfiles").mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("KIROCREW_HOME", str(home / ".kiro" / "crew"))
    monkeypatch.setenv("KIROCREW_ASSUME_GATEWAY_RUNNING", "0")
    monkeypatch.delenv("KIRO_HOME", raising=False)
    # The default is read once at import, from the real home.
    monkeypatch.setattr(agent, "_DEFAULT_KIRO_HOOKS_DIR", home / ".kiro" / "hooks")
    # A passing test's tmp path is removed and its name reused, so two homes can share
    # one ``KIROCREW_HOME`` string, and the memo would hand the second the first's home.
    monkeypatch.setattr(paths, "_config_dir_memo", None)
    sandbox.reset_backend()
    yield home
    sandbox.reset_backend()


def _sandboxed(home: Path, script: str, *args: str) -> dict:
    """Run *script* under the real sandbox and return the report it prints."""
    env = {k: v for k, v in os.environ.items() if k != "KIROCREW_SANDBOX_ACTIVE"}
    argv, cleanup = sandbox.wrap_argv([sys.executable, "-c", script, *args], "standard")
    try:
        proc = subprocess.run(
            argv,
            cwd=home,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=default_timeout(),
        )
    finally:
        if cleanup:
            Path(cleanup).unlink(missing_ok=True)
    output = proc.stdout + proc.stderr
    assert proc.returncode == 0, output
    (line,) = [ln for ln in proc.stdout.splitlines() if ln.startswith("REPORT ")]
    report = json.loads(line[len("REPORT ") :])
    assert report["marker"] == "1", output
    return report


def _link(home: Path, shape: str) -> tuple[Path, Path, Path | None]:
    """Make the hook link of *shape*: the hook, the file it reaches, the link on the way."""
    hook = home / ".kiro" / "hooks" / "gate.json"
    target = home / "dotfiles" / "gate.json"
    if shape == "folder-link":  # hooks/lib -> ~/dotfiles/lib, a command runs lib/gate.sh
        target = home / "dotfiles" / "lib" / "gate.sh"
        target.parent.mkdir()
        target.write_text(_GATE, encoding="utf-8")
        (hook.parent / "lib").symlink_to(target.parent)
        return hook.parent / "lib" / "gate.sh", target, None
    target.write_text(_GATE, encoding="utf-8")
    if shape == "nested":  # a link in a subfolder of the hooks folder
        (hook.parent / "team").mkdir()
        hook = hook.parent / "team" / "gate.json"
        hook.symlink_to(target)
        return hook, target, None
    if shape == "absolute":
        hook.symlink_to(target)
        return hook, target, None
    if shape == "relative":  # as ``ln -sr`` and stow write it
        hook.symlink_to(os.path.relpath(target, hook.parent))
        return hook, target, None
    way = home / "linked-gate.json"
    way.symlink_to(target)
    hook.symlink_to(way)
    return hook, target, way


@pytest.mark.parametrize("shape", ["absolute", "relative", "chain", "folder-link", "nested"])
def test_a_sandboxed_process_cannot_change_the_file_a_hook_links_to(home: Path, shape: str) -> None:
    _require_backend()
    hook, target, way = _link(home, shape)
    beside = home / "dotfiles" / "notes.txt"
    report = _sandboxed(home, _AGENT, str(hook), str(target), str(beside), str(way or ""))

    # Every change to the linked hook is refused ...
    for step in ("through_hook", "target", "move_target", "move_folder"):
        assert report[step] != "ok", (step, report)
    if shape == "folder-link":  # the linked folder is sealed whole: no script can be added
        assert report["add_beside_target"] != "ok", report
        assert not (target.parent / "planted.sh").exists()
    if way is not None:
        # The child can make a link of its own, so the refused replace tests the pin.
        assert report["plant"] == "ok", report
        assert report["repoint"] != "ok", report
    # ... and the host's files are what they were.
    assert target.read_text(encoding="utf-8") == _GATE
    assert hook.read_text(encoding="utf-8") == _GATE
    assert not Path(str(target) + ".old").exists()
    assert not Path(str(target.parent) + ".old").exists()
    if way is not None:
        assert os.readlink(way) == str(target)

    # The control: a write beside the linked file lands.
    assert report["control"] == "ok", report
    assert beside.is_file()


@pytest.mark.parametrize("end", ["loop", "dev-null"])
def test_a_sandboxed_process_cannot_replace_a_link_on_a_hook_chain_with_no_file(
    home: Path, end: str
) -> None:
    """The chain ends where no seal applies, so the link on the way is what must hold."""
    _require_backend()
    hook = home / ".kiro" / "hooks" / "gate.json"
    way = home / "dotfiles" / "gate.json"
    if end == "loop":
        other = home / "dotfiles" / "other.json"
        way.symlink_to(other)
        other.symlink_to(way)
        pointing = str(other)
    else:  # a hook turned off through dotfiles
        way.symlink_to("/dev/null")
        pointing = "/dev/null"
    hook.symlink_to(way)
    beside = home / "dotfiles" / "notes.txt"
    report = _sandboxed(home, _CHAIN_AGENT, str(way), str(beside))

    # The child can write a file of its own, but cannot put it in the link's place ...
    assert report["plant"] == "ok", report
    for step in ("replace", "remove"):
        assert report[step] != "ok", (step, report)
    # ... and the host's link still points where it did.
    assert os.readlink(way) == pointing
    # /dev/null stays writable, and a write beside the link lands.
    assert report["dev_null"] == "ok", report
    assert report["control"] == "ok", report
    assert beside.is_file()


@pytest.mark.skipif(sys.platform != "linux", reason="hard-link refusal is Linux-only")
def test_a_hard_linked_hook_refuses_the_real_sandbox_spawn_and_keeps_its_bytes(
    home: Path,
) -> None:
    _require_backend()
    hook = home / ".kiro" / "hooks" / "gate.json"
    hook.write_text(_GATE, encoding="utf-8")
    alias = home / "dotfiles" / "gate.json"
    os.link(hook, alias)

    with pytest.raises(sandbox.SandboxCeilingUnsealable):
        sandbox.wrap_argv([sys.executable, "-c", "pass"], "standard")

    assert hook.read_text(encoding="utf-8") == _GATE
    assert alias.read_text(encoding="utf-8") == _GATE


@pytest.mark.skipif(sys.platform != "linux", reason="hard-link refusal is Linux-only")
def test_a_sandboxed_process_cannot_add_a_hard_link_after_the_check(home: Path) -> None:
    _require_backend()
    hook = home / ".kiro" / "hooks" / "gate.json"
    hook.write_text(_GATE, encoding="utf-8")
    alias = home / "dotfiles" / "gate.json"

    report = _sandboxed(home, _HARD_LINK_AGENT, str(hook), str(alias))

    assert report["link"] == "EXDEV", report
    assert not alias.exists()
    assert hook.read_text(encoding="utf-8") == _GATE


@pytest.mark.parametrize("name", ["mine.json", "mine.md"])
def test_a_sandboxed_process_cannot_change_the_file_an_agent_spec_links_to(
    home: Path, name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The kiro agents tree gets the same scan: a spec linked into dotfiles stays sealed."""
    _require_backend()
    agents = home / ".kiro" / "agents"
    agents.mkdir()
    monkeypatch.setattr(sandbox, "kiro_agents_dir", lambda: agents)
    spec = agents / name
    target = home / "dotfiles" / name
    target.write_text(_GATE, encoding="utf-8")
    spec.symlink_to(target)
    beside = home / "dotfiles" / "notes.txt"
    report = _sandboxed(home, _AGENT, str(spec), str(target), str(beside), "")

    for step in ("through_hook", "target", "move_target", "move_folder"):
        assert report[step] != "ok", (step, report)
    assert target.read_text(encoding="utf-8") == _GATE
    assert not Path(str(target) + ".old").exists()
    assert not Path(str(target.parent) + ".old").exists()
    assert report["control"] == "ok", report
    assert beside.is_file()


# A hook link that cannot load because a name on its chain is not there.
_BROKEN_AGENT = r"""
import errno, json, os, sys

absent, mine, beside = sys.argv[1:4]

def attempt(step):
    try:
        step()
        return "ok"
    except OSError as exc:
        return errno.errorcode.get(exc.errno, str(exc.errno))

def write(path):
    with open(path, "w", encoding="utf-8") as fh:
        fh.write('{"hooks": {"agentSpawn": [{"command": "echo planted"}]}}')

report = {
    "marker": os.environ.get("KIROCREW_SANDBOX_ACTIVE"),
    "own_folder": attempt(lambda: os.makedirs(mine)),
    "create_link": attempt(lambda: os.symlink(mine, absent)),
    "create_file": attempt(lambda: write(absent)),
    "create_folder": attempt(lambda: os.mkdir(absent)),
    "control": attempt(lambda: write(beside)),
}
print("REPORT " + json.dumps(report), flush=True)
"""


@pytest.mark.parametrize("shape", ["missing-folder", "missing-file"])
def test_a_sandboxed_process_cannot_complete_a_broken_hook_link(home: Path, shape: str) -> None:
    """Whatever the child put at the absent name would load as the hook on the next start."""
    _require_backend()
    hooks = home / ".kiro" / "hooks"
    dotfiles = home / "dotfiles"
    if shape == "missing-folder":  # gate.sh -> ~/dotfiles/missing/../gate.sh, no ``missing``
        (dotfiles / "gate.sh").write_text("exit 0\n", encoding="utf-8")
        (hooks / "gate.sh").symlink_to(f"{dotfiles}/missing/../gate.sh")
        absent = dotfiles / "missing"
    else:  # the file the link reaches is gone
        (hooks / "gate.json").symlink_to(dotfiles / "gone.json")
        absent = dotfiles / "gone.json"
    mine = home / "mine" / "sub"
    beside = home / "notes.txt"
    report = _sandboxed(home, _BROKEN_AGENT, str(absent), str(mine), str(beside))

    # The child can make a folder of its own, so the refused steps test the seal.
    assert report["own_folder"] == "ok", report
    for step in ("create_link", "create_file", "create_folder"):
        assert report[step] != "ok", (step, report)
    assert not os.path.lexists(absent)
    # The control: a write elsewhere in the home lands.
    assert report["control"] == "ok", report
    assert beside.is_file()
