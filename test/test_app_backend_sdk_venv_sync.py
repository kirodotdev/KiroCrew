"""The level-55 backend SDK names for a pull and build (``kiro_crew.apps.backend_sdk``).

What is pinned: every name is published at seam level 55 from ``venv_sync``; each one
forwards to the gateway's own owner (``kiro_crew.dep_sync`` or ``kiro_crew.frontend``),
looked up at call time, with the caller's arguments and nothing added; a signature
carries only the owner's parameters; and real calls answer what the owner answers. No
name adds reach: the module path is the owner's own file, the one name that runs
anything runs the owner's own isolated probe once, and nothing is left written (the
origin probe creates and removes one probe file to learn whether the venv is writable).
"""

from __future__ import annotations

import errno
import inspect
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from kiro_crew import dep_sync, frontend
from kiro_crew.apps import backend_sdk as sdk
from kiro_crew.apps.backend_sdk import venv_sync
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_LEVEL = 55

_NAMES = (
    "dep_sync_module_path",
    "edition_configured",
    "installed_package_origin",
    "locked_console_scripts",
    "venv_not_mapped_to",
)


def _tree(root: Path) -> list[str]:
    return sorted(str(path.relative_to(root)) for path in root.rglob("*"))


def _recorder(calls: list, answer):
    def record(*args, **kwargs):
        calls.append((args, kwargs))
        return answer

    return record


# ── the batch and its level ─────────────────────────────────────────────────


def test_every_name_is_published_at_level_fifty_five() -> None:
    for name in _NAMES:
        assert sdk._LAZY_EXPORTS[name] == "venv_sync", name
        assert sdk._EXPORT_LEVELS[name] == _LEVEL, name
        assert name in sdk.__all__, name
        assert getattr(sdk, name) is getattr(venv_sync, name), name
    assert sdk.SDK_LEVEL >= _LEVEL


@pytest.mark.parametrize(
    "name, owner",
    [
        ("locked_console_scripts", dep_sync.locked_console_scripts),
        ("installed_package_origin", dep_sync.installed_package_origin),
        ("venv_not_mapped_to", dep_sync.venv_not_mapped_to),
        ("edition_configured", frontend.edition_configured),
    ],
)
def test_a_signature_carries_only_the_owners_parameters(name, owner) -> None:
    ours = inspect.signature(getattr(sdk, name)).parameters
    theirs = inspect.signature(owner).parameters
    assert list(ours) == list(theirs)
    assert [p.kind for p in ours.values()] == [p.kind for p in theirs.values()]


def test_the_module_path_takes_nothing() -> None:
    assert not inspect.signature(sdk.dep_sync_module_path).parameters


# ── each name forwards to its owner at call time ────────────────────────────


def test_each_name_forwards_to_its_owner_with_the_callers_arguments(monkeypatch, tmp_path) -> None:
    calls: list = []
    monkeypatch.setattr(dep_sync, "locked_console_scripts", _recorder(calls, ["held.exe"]))
    monkeypatch.setattr(dep_sync, "installed_package_origin", _recorder(calls, "/origin"))
    monkeypatch.setattr(dep_sync, "venv_not_mapped_to", _recorder(calls, "serves another"))
    monkeypatch.setattr(frontend, "edition_configured", _recorder(calls, True))
    target_py = tmp_path / "python"
    repo = tmp_path / "repo"

    assert sdk.locked_console_scripts(target_py) == ["held.exe"]
    assert sdk.installed_package_origin(target_py) == "/origin"
    assert sdk.venv_not_mapped_to("/origin", repo) == "serves another"
    assert sdk.edition_configured() is True

    assert calls == [
        ((target_py,), {}),
        ((target_py,), {}),
        (("/origin", repo), {}),
        ((), {}),
    ]


def test_the_module_path_is_read_from_the_owner_at_call_time(monkeypatch, tmp_path) -> None:
    assert sdk.dep_sync_module_path() == dep_sync.__file__
    assert Path(sdk.dep_sync_module_path()).is_file()
    moved = str(tmp_path / "dep_sync.py")
    monkeypatch.setattr(dep_sync, "__file__", moved)
    assert sdk.dep_sync_module_path() == moved


# ── the answers are the owner's ─────────────────────────────────────────────


def test_the_venv_mapping_answers_as_the_owner(tmp_path) -> None:
    repo = tmp_path / "repo"
    inside = repo / "src" / "kiro_crew" / "__init__.py"
    inside.parent.mkdir(parents=True)
    inside.write_text("", encoding="utf-8")
    other = tmp_path / "other" / "src" / "kiro_crew" / "__init__.py"
    other.parent.mkdir(parents=True)
    other.write_text("", encoding="utf-8")

    for origin in (str(inside), str(other), None):
        assert sdk.venv_not_mapped_to(origin, repo) == dep_sync.venv_not_mapped_to(origin, repo)
    assert sdk.venv_not_mapped_to(str(inside), repo) is None
    assert sdk.venv_not_mapped_to(str(other), repo) is not None
    assert sdk.venv_not_mapped_to(None, repo) is not None


def test_the_venv_mapping_refuses_a_read_only_venv_up_front(monkeypatch, tmp_path) -> None:
    """The hook answers the owner's refusal of a venv the sandbox keeps read-only."""
    repo = tmp_path / "repo"
    site = repo / ".venv" / "lib" / "python3.12" / "site-packages"
    site.mkdir(parents=True)
    (repo / ".venv" / "Lib" / "site-packages").mkdir(parents=True, exist_ok=True)
    origin = str(repo / "src" / "kiro_crew" / "__init__.py")
    real_mkstemp = tempfile.mkstemp

    def read_only(*args, dir=None, **kwargs):
        if dir is not None and Path(dir).is_relative_to(repo / ".venv"):
            raise OSError(errno.EROFS, os.strerror(errno.EROFS), str(dir))
        return real_mkstemp(*args, dir=dir, **kwargs)

    monkeypatch.setattr(dep_sync.tempfile, "mkstemp", read_only)
    monkeypatch.setattr(
        dep_sync,
        "_probe_interpreter",
        lambda target_py, code, timeout=None: subprocess.CompletedProcess(
            [str(target_py)], 0, stdout=origin + "\n", stderr=""
        ),
    )

    # The order a caller uses: the origin probe (off the loop) holds the write check.
    found = sdk.installed_package_origin(dep_sync.project_venv_python(repo))
    reason = sdk.venv_not_mapped_to(found, repo)
    assert reason is not None
    assert "read-only to sandboxed steps" in reason
    assert reason == dep_sync.venv_not_mapped_to(origin, repo)


def test_the_locked_script_probe_answers_as_the_owner(tmp_path) -> None:
    scripts = tmp_path / ("Scripts" if os.name == "nt" else "bin")
    scripts.mkdir()
    (scripts / "kirocrew.exe").write_bytes(b"MZ")
    target_py = scripts / ("python.exe" if os.name == "nt" else "python")

    assert sdk.locked_console_scripts(target_py) == dep_sync.locked_console_scripts(target_py)
    # Nothing holds the file open, so neither answer names it.
    assert sdk.locked_console_scripts(target_py) == []


def test_the_edition_answer_follows_the_owner(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("KIROCREW_EDITION_DIR", str(tmp_path))
    assert sdk.edition_configured() is frontend.edition_configured() is True
    monkeypatch.delenv("KIROCREW_EDITION_DIR")
    assert sdk.edition_configured() is frontend.edition_configured() is False


def test_the_origin_probe_is_the_owners_one_probe(monkeypatch, tmp_path) -> None:
    probes: list = []

    def probe(target_py, code, timeout=None):
        probes.append((target_py, code, timeout))
        return subprocess.CompletedProcess([str(target_py)], 0, stdout=f"{tmp_path}\n", stderr="")

    monkeypatch.setattr(dep_sync, "_probe_interpreter", probe)
    target_py = tmp_path / "python"

    ours = sdk.installed_package_origin(target_py)
    theirs = dep_sync.installed_package_origin(target_py)

    assert ours == theirs == str(tmp_path)
    # One probe each, the same fixed probe on the same interpreter: the SDK runs
    # nothing the owner does not.
    assert len(probes) == 2
    assert probes[0] == probes[1]
    assert probes[0][0] == target_py


# ── no reach ────────────────────────────────────────────────────────────────


def test_no_name_writes_anything(monkeypatch, tmp_path) -> None:
    def probe(target_py, code, timeout=None):
        return subprocess.CompletedProcess([str(target_py)], 1, stdout="", stderr="")

    monkeypatch.setattr(dep_sync, "_probe_interpreter", probe)
    repo = tmp_path / "repo"
    (repo / ".venv" / "bin").mkdir(parents=True)
    target_py = repo / ".venv" / "bin" / "python"
    before = _tree(tmp_path)

    sdk.locked_console_scripts(target_py)
    assert sdk.installed_package_origin(target_py) is None
    assert sdk.venv_not_mapped_to(None, repo) is not None
    sdk.dep_sync_module_path()
    sdk.edition_configured()

    assert _tree(tmp_path) == before


def test_a_copy_of_the_module_runs_by_path_with_no_package(tmp_path) -> None:
    """The app copies the file and runs the copy in its own spawn, as the wheel copy does."""
    snapshot = tmp_path / "snapshot" / "dep_sync.py"
    snapshot.parent.mkdir()
    shutil.copyfile(sdk.dep_sync_module_path(), snapshot)

    done = subprocess.run(
        [sys.executable, "-I", str(snapshot)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
        check=False,
    )

    # No arguments is the module's own refusal, reached without the package around it.
    assert done.returncode == dep_sync.REFUSED, done.stderr
    assert "usage: dep_sync" in done.stderr
