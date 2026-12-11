"""The doctor's hyperframes check launches the npm it resolved, never the bare name.

On Windows the Node.js installer ships npm as ``npm.cmd`` with no ``npm.exe``.
``shutil.which("npm")`` applies ``PATHEXT`` and finds it, but ``CreateProcess``
does not, so a launch of the bare name ``npm`` raises ``[WinError 2]`` and the
row reads red although npm is on PATH. ``check_hyperframes`` resolves npm once
through ``_toolpath.which_any`` (PATHEXT applied; on Windows PATH only, never the
working directory) and hands that path to every launch.

The Windows case is emulated on every runner: ``os.name`` is set to ``nt`` so
the resolver takes its Windows branch over real files, and the probe runner is
replaced by a recorder, so nothing is launched.
"""

from __future__ import annotations

import os
import pathlib
import shutil
import subprocess
import sys

import pytest
from skill_script_helpers import load_skill_script

_REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
_REFS = (
    _REPO_ROOT / "src/kiro_crew/apps/builtins/dev_fleet/skills/feature-demo-recording/references"
)
_WIN = sys.platform == "win32"
_REAL_WHICH = shutil.which
_PATHEXT = ".COM;.EXE;.BAT;.CMD"


@pytest.fixture
def deps(monkeypatch):
    """Load deps.py without leaking its ``sys.path`` insert or its helpers."""
    monkeypatch.setattr(sys, "path", list(sys.path))
    for helper in ("_pathcheck", "_toolpath"):
        monkeypatch.setitem(sys.modules, helper, sys.modules.get(helper))
        monkeypatch.delitem(sys.modules, helper)
    return load_skill_script("kc_video_deps_hyperframes", _REFS / "deps.py")


@pytest.fixture
def launches(deps, monkeypatch):
    """Record every argv the doctor hands to ``run`` and answer as a healthy npm."""
    recorded: list[list[str]] = []

    def fake_run(cmd, **_kw):
        recorded.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, f"{deps.HYPERFRAMES_VERSION}\n", "")

    monkeypatch.setattr(deps, "run", fake_run)
    return recorded


def _place(directory: pathlib.Path, filename: str) -> pathlib.Path:
    path = directory / filename
    path.write_bytes(b"")
    path.chmod(0o755)
    return path


def _windows_which(cmd, mode=os.F_OK | os.X_OK, path=None):
    """shutil.which with Windows' PATHEXT rule, on any host."""
    found = _REAL_WHICH(cmd, mode=mode, path=path)
    if found:
        return found
    for ext in _PATHEXT.split(";"):
        found = _REAL_WHICH(cmd + ext, mode=mode, path=path)
        if found:
            return found
    return None


@pytest.mark.skipif(_WIN, reason="emulates the Windows lookup on POSIX")
def test_windows_launches_the_resolved_npm_cmd_from_path_not_the_cwd(
    deps, launches, monkeypatch, tmp_path
):
    cwd, on_path = tmp_path / "cwd", tmp_path / "on-path"
    cwd.mkdir()
    on_path.mkdir()
    # Windows spells PATHEXT in upper case and its file system ignores case; a
    # POSIX runner does not, so the stand-in carries the suffix as PATHEXT spells it.
    _place(cwd, "npm.CMD")
    real = _place(on_path, "npm.CMD")
    monkeypatch.chdir(cwd)
    monkeypatch.setenv("PATH", os.pathsep.join([".", str(on_path)]))
    monkeypatch.setenv("PATHEXT", _PATHEXT)
    monkeypatch.setattr(shutil, "which", _windows_which)
    monkeypatch.setattr(os, "name", "nt")

    row = deps.check_hyperframes()

    spec = f"hyperframes@{deps.HYPERFRAMES_VERSION}"
    assert launches == [[str(real), "view", spec, "version"]]
    assert row["ok"] is True
    assert (
        row["detail"]
        == f"{spec} resolvable via the configured registry (metadata only, not executed)"
    )


def test_windows_without_npm_keeps_the_missing_row_and_launches_nothing(
    deps, launches, monkeypatch, tmp_path
):
    empty = tmp_path / "empty-path"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    monkeypatch.setenv("PATHEXT", _PATHEXT)
    monkeypatch.setattr(os, "name", "nt")

    row = deps.check_hyperframes()

    assert launches == []
    assert row["ok"] is False
    assert row["detail"] == "npm missing (comes with Node)"


def test_native_npm_on_path_is_launched_by_its_resolved_path(deps, launches, monkeypatch, tmp_path):
    on_path = tmp_path / "on-path"
    on_path.mkdir()
    real = _place(on_path, "npm.cmd" if _WIN else "npm")
    monkeypatch.setenv("PATH", str(on_path))
    monkeypatch.setenv("PATHEXT", _PATHEXT)

    row = deps.check_hyperframes()

    spec = f"hyperframes@{deps.HYPERFRAMES_VERSION}"
    assert len(launches) == 1
    assert os.path.normcase(launches[0][0]) == os.path.normcase(str(real))
    assert launches[0][1:] == ["view", spec, "version"]
    assert row["ok"] is True


def test_public_registry_retry_launches_the_same_resolved_npm(deps, monkeypatch, tmp_path):
    on_path = tmp_path / "on-path"
    on_path.mkdir()
    real = _place(on_path, "npm.cmd" if _WIN else "npm")
    monkeypatch.setenv("PATH", str(on_path))
    monkeypatch.setenv("PATHEXT", _PATHEXT)
    recorded: list[list[str]] = []

    def configured_registry_fails(cmd, **_kw):
        recorded.append(list(cmd))
        if cmd[-1].startswith("--registry="):
            return subprocess.CompletedProcess(cmd, 0, f"{deps.HYPERFRAMES_VERSION}\n", "")
        return subprocess.CompletedProcess(cmd, 1, "", "E401 Unauthorized")

    monkeypatch.setattr(deps, "run", configured_registry_fails)

    row = deps.check_hyperframes()

    spec = f"hyperframes@{deps.HYPERFRAMES_VERSION}"
    assert [os.path.normcase(argv[0]) for argv in recorded] == [os.path.normcase(str(real))] * 2
    assert recorded[1][1:] == ["view", spec, "version", f"--registry={deps.PUBLIC_REGISTRY}"]
    assert row["ok"] is True
    assert row["detail"].startswith(f"{spec} resolvable only via {deps.PUBLIC_REGISTRY}")
