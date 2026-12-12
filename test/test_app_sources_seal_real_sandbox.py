"""``app-sources`` under the real Linux namespace sandbox: sealed, with one checkout re-opened.

The plan-level tests in ``test_sandbox_app_sources_seal.py`` show which mounts the launcher
is asked for. These run the launcher on the kernel, so a host that refused the writable
bind over the read-only root would fail here rather than at the next app install. Each
test skips unless this host can build the namespace sandbox; the namespace-sandbox CI job
asserts it can and runs this file.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from kiro_crew import sandbox
from kiro_crew.apps.registry_pipeline import recovery
from kiro_crew.testing.wait import default_timeout

pytestmark = [
    pytest.mark.skipif(
        not sys.platform.startswith("linux"), reason="the namespace launcher is Linux-only"
    ),
    pytest.mark.skipif(
        not sandbox.userns_available(),
        reason="this host cannot build the namespace sandbox (no unprivileged user and mount "
        "namespaces)",
    ),
    pytest.mark.xdist_group("app_sources_real_sandbox"),
]

#: Runs inside the sandbox. Each step reports whether it worked, never raises.
_PROBE = r"""
import json, os, sys

root, mine, other = sys.argv[1:4]
out = {}

def step(name, fn):
    try:
        fn()
        out[name] = True
    except OSError as exc:
        out[name] = exc.errno

def write(path, text="x"):
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)

def read(path):
    with open(path, encoding="utf-8") as fh:
        out["read_value"] = fh.read()

step("read_other", lambda: read(os.path.join(other, "app.py")))
step("write_other", lambda: write(os.path.join(other, "app.py"), "replaced"))
step("create_in_other", lambda: write(os.path.join(other, "new.py")))
step("create_in_root", lambda: write(os.path.join(root, "planted")))
step("mkdir_in_root", lambda: os.mkdir(os.path.join(root, "planted-dir")))
step("rename_other", lambda: os.rename(other, os.path.join(root, "moved")))
step("mkdir_in_mine", lambda: os.makedirs(os.path.join(mine, "pkg", "node_modules")))
step("write_in_mine", lambda: write(os.path.join(mine, "pkg", "f")))
step("rename_in_mine", lambda: os.rename(os.path.join(mine, "pkg", "f"), os.path.join(mine, "g")))
print("REPORT " + json.dumps(out), flush=True)
"""


@pytest.fixture
def data_home(tmp_path, monkeypatch) -> Path:
    """A relocated data home holding two checkouts, ``mine`` (being installed) and ``other``."""
    home = (tmp_path / "crew-home").resolve()
    root = home / "app-sources"
    (root / "mine").mkdir(parents=True)
    (root / "other").mkdir()
    (root / "other" / "app.py").write_text("print('original')", encoding="utf-8")
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("KIROCREW_ASSUME_GATEWAY_RUNNING", "0")
    monkeypatch.setattr(sandbox, "config_dir", lambda: home)
    monkeypatch.setattr(recovery, "config_dir", lambda: home)
    sandbox.reset_backend()
    yield home
    sandbox.reset_backend()


def _probe(home: Path, mode: str, writable: tuple[str, ...]) -> dict:
    root = home / "app-sources"
    argv = sandbox.namespace_argv(
        [sys.executable, "-c", _PROBE, str(root), str(root / "mine"), str(root / "other")],
        mode,
        extra_writable_dirs=writable,
    )
    env = {k: v for k, v in os.environ.items() if k != "KIROCREW_SANDBOX_ACTIVE"}
    run = subprocess.run(
        argv,
        cwd=str(home),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=default_timeout(),
        check=False,
    )
    lines = [line for line in run.stdout.splitlines() if line.startswith("REPORT ")]
    assert lines, f"exit {run.returncode}\n{run.stdout}\n{run.stderr}"
    return json.loads(lines[-1][len("REPORT ") :])


def _assert_sealed(report: dict, home: Path) -> None:
    root = home / "app-sources"
    assert report["read_other"] is True and report["read_value"] == "print('original')"
    for step in ("write_other", "create_in_other", "create_in_root", "mkdir_in_root"):
        assert report[step] is not True, f"{step} succeeded inside the sandbox: {report}"
    assert report["rename_other"] is not True, report
    assert (root / "other" / "app.py").read_text(encoding="utf-8") == "print('original')"
    assert not (root / "other" / "new.py").exists()
    assert not (root / "planted").exists() and not (root / "planted-dir").exists()
    assert (root / "other").is_dir() and not (root / "moved").exists()


@pytest.mark.parametrize("mode", ("standard", "strict"))
def test_a_sandboxed_shell_cannot_write_any_checkout(data_home: Path, mode: str) -> None:
    report = _probe(data_home, mode, ())
    _assert_sealed(report, data_home)
    assert report["mkdir_in_mine"] is not True, report
    assert not (data_home / "app-sources" / "mine" / "pkg").exists()


@pytest.mark.parametrize("mode", ("standard", "strict"))
def test_the_installer_writes_only_the_checkout_it_names(data_home: Path, mode: str) -> None:
    """The carve-out the installer asks for re-opens ``mine`` on the kernel, nothing else."""
    mine = data_home / "app-sources" / "mine"
    writable = recovery.checkout_write_carveout(mine)
    assert writable == (str(mine),)

    report = _probe(data_home, mode, writable)

    assert report["mkdir_in_mine"] is True, report
    assert report["write_in_mine"] is True, report
    assert report["rename_in_mine"] is True, report
    assert (mine / "g").is_file() and (mine / "pkg" / "node_modules").is_dir()
    _assert_sealed(report, data_home)
