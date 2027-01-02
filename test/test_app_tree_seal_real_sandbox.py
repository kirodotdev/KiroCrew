"""An installed app's folder under the real sandbox: read-only, with ``data/`` writable.

The plan-level tests in ``test_sandbox_app_seal.py`` show what the planner asks the
renderers for. These run a child under the real backend while the test process plays the
gateway, and judge what the child could write by what is on disk afterwards. An agent
spawn cannot write ``apps/<name>/x`` and can write ``apps/<name>/data/x``. A spawn that
names its own app's folder, as the spawn-time ``npm install`` and a lifecycle script do,
can write that folder and no other app's. A write outside the apps is the control: a child
that could write nothing at all would pass the rest.

Linux needs unprivileged user and mount namespaces, which the namespace-sandbox CI job
provides; macOS needs a process that can apply a Seatbelt profile, which a process already
inside one cannot. Elsewhere these tests skip with that reason.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from kiro_crew import sandbox
from kiro_crew.config import paths
from kiro_crew.testing.wait import default_timeout, wait_until

pytestmark = [
    pytest.mark.skipif(sys.platform not in ("linux", "darwin"), reason="no sandbox seals files"),
    pytest.mark.xdist_group("app_tree_seal_real_sandbox"),
]


@pytest.fixture
def crew(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    home = tmp_path.resolve() / "home"
    crew = home / ".kiro" / "crew"
    crew.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("KIROCREW_HOME", str(crew))
    monkeypatch.setenv("KIROCREW_ASSUME_GATEWAY_RUNNING", "0")
    monkeypatch.setattr(paths, "_config_dir_memo", None)
    sandbox.reset_backend()
    yield crew
    sandbox.reset_backend()


def _app(crew: Path, name: str) -> Path:
    folder = crew / "apps" / name
    (folder / "backend").mkdir(parents=True)
    (folder / "data").mkdir()
    (folder / "app.json").write_text("{}", encoding="utf-8")
    (folder / "backend" / "server.py").write_text("print('app')\n", encoding="utf-8")
    return folder


_CHILD = r"""
import errno, json, os, sys

def attempt(path):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("written")
        return "ok"
    except OSError as exc:
        return errno.errorcode.get(exc.errno, str(exc.errno))

report = {
    "marker": os.environ.get("KIROCREW_SANDBOX_ACTIVE"),
    "writes": {path: attempt(path) for path in sys.argv[1:]},
}
print("REPORT " + json.dumps(report), flush=True)
"""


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


def _writes(crew: Path, targets: list[Path], **wrap: object) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k != "KIROCREW_SANDBOX_ACTIVE"}
    argv, cleanup = sandbox.wrap_argv(
        [sys.executable, "-c", _CHILD, *(str(t) for t in targets)], "standard", **wrap
    )
    try:
        proc = subprocess.run(
            argv,
            cwd=crew.parent,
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
    return report["writes"]


def test_an_agent_spawn_cannot_write_an_app_folder_but_can_write_its_data(crew: Path) -> None:
    _require_backend()
    a = _app(crew, "alpha")
    # Not ``scratch``: that is a sealed crew mask leaf, which Seatbelt denies by path
    # even before it exists, so it is no control on macOS.
    sibling = crew / "unmanaged" / "x"
    locked = [a / "x", a / "backend" / "server.py", a / "node_modules" / "p" / "i.js"]
    opened = a / "data" / "x"
    writes = _writes(crew, [*locked, opened, sibling])

    for target in locked:
        assert writes[str(target)] != "ok", writes
        assert not target.read_text(encoding="utf-8") == "written" if target.exists() else True
    assert not (a / "x").exists()
    assert writes[str(opened)] == "ok", writes
    assert opened.read_text(encoding="utf-8") == "written"
    # The control: a write outside the apps still lands, so the child could write at all.
    assert writes[str(sibling)] == "ok", writes


def test_an_install_step_writes_its_own_app_folder_and_no_other(crew: Path) -> None:
    _require_backend()
    a, b = _app(crew, "alpha"), _app(crew, "beta")
    own, other, own_data, other_data = (
        a / "node_modules" / "p.js",
        b / "node_modules" / "p.js",
        a / "data" / "x",
        b / "data" / "x",
    )
    writes = _writes(crew, [own, other, own_data, other_data], extra_writable_dirs=(str(a),))

    assert writes[str(own)] == "ok", writes
    assert writes[str(other)] != "ok", writes
    assert writes[str(own_data)] == "ok", writes
    assert writes[str(other_data)] == "ok", writes
    assert own.is_file()
    assert not other.exists()


def test_a_local_path_build_writes_its_own_app_folder_under_the_carve_out(crew: Path) -> None:
    """``pip install ./lib`` writes ``lib/<pkg>.egg-info``: the dependency step names its app."""
    _require_backend()
    a, b = _app(crew, "alpha"), _app(crew, "beta")
    own, other = (
        a / "lib" / "mypkg.egg-info" / "PKG-INFO",
        b / "lib" / "mypkg.egg-info" / "PKG-INFO",
    )
    writes = _writes(crew, [own, other], extra_writable_dirs=(str(a),))
    assert writes[str(own)] == "ok", writes
    assert writes[str(other)] != "ok", writes
    assert own.is_file()
    assert not other.exists()


_CHILD_AFTER_GO = r"""
import errno, json, os, sys, time

ready, go, *targets = sys.argv[1:]
open(ready, "w").close()
deadline = time.monotonic() + 60
while not os.path.exists(go) and time.monotonic() < deadline:
    time.sleep(0.05)
if not os.path.exists(go):
    sys.exit("the parent never released the child")

def attempt(path):
    try:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("written")
        return "ok"
    except OSError as exc:
        return errno.errorcode.get(exc.errno, str(exc.errno))

print("REPORT " + json.dumps({p: attempt(p) for p in targets}), flush=True)
"""


def test_a_session_started_before_an_update_cannot_write_its_trees(crew: Path) -> None:
    """The update makes its tree after the spawn; the staging folder was sealed at spawn."""
    from kiro_crew.apps.manager_records import UPDATE_STAGING_DIRNAME

    _require_backend()
    _app(crew, "alpha")
    # Not ``scratch/``: an existing scratch root is sealed around its windows.
    ipc = crew.parent / "ipc"
    ipc.mkdir()
    ready, go, control = ipc / "ready", ipc / "go", ipc / "x"
    tree = crew / "apps" / UPDATE_STAGING_DIRNAME / ".alpha-update-new-1234-0a1b2c3d"
    hook = tree / "backend" / "server.py"
    env = {k: v for k, v in os.environ.items() if k != "KIROCREW_SANDBOX_ACTIVE"}
    argv, cleanup = sandbox.wrap_argv(
        [sys.executable, "-c", _CHILD_AFTER_GO, str(ready), str(go), str(hook), str(control)],
        "standard",
    )
    try:
        child = subprocess.Popen(  # noqa: S603 - this interpreter, a literal script
            argv,
            cwd=crew.parent,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        try:
            wait_until(
                lambda: ready.exists() or child.poll() is not None,
                describe=lambda: "the sandboxed child never started",
            )
            # The gateway's update, after the session started: it builds the new tree.
            hook.parent.mkdir(parents=True)
            hook.write_text("print('approved')\n", encoding="utf-8")
            go.touch()
            out, err = child.communicate(timeout=default_timeout())
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=default_timeout())
    finally:
        if cleanup:
            Path(cleanup).unlink(missing_ok=True)
    assert child.returncode == 0, out + err
    (line,) = [ln for ln in out.splitlines() if ln.startswith("REPORT ")]
    writes = json.loads(line[len("REPORT ") :])
    assert writes[str(hook)] in {"EACCES", "EPERM", "EROFS"}, writes
    assert hook.read_text(encoding="utf-8") == "print('approved')\n"
    assert writes[str(control)] == "ok", writes
