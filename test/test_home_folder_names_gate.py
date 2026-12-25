"""Tests for scripts/check_home_folder_names.py, the floor's partial home-folder check.

The script's ``--test`` mode holds the matcher to one probe per shape. These tests add
what it cannot reach without a repository: the floor runs it, only ADDED lines fail it,
every verdict says the check is partial, and a base that cannot be read fails closed.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_REPO_ROOT = Path(__file__).resolve().parent.parent
_SCRIPTS = ("check_home_folder_names.py", "ratchet_scope.py")
_BASE_ENV = "HOME_FOLDER_BASE_REF"
_PROFILE = (
    _REPO_ROOT
    / "src"
    / "kiro_crew"
    / "builtin_skills"
    / "kirocrew-dev"
    / "kirocrew-prepare-pr"
    / "profiles"
    / "kirocrew.json"
)

#: Built from parts so this file's own added lines name no one's home folder.
_PERSON_HOME = "/".join(("", "home", "Jane Doe", "notes.md"))
_PLACEHOLDER_HOME = "/".join(("", "home", "u", "notes.md"))


def _load_gate():
    path = _REPO_ROOT / "scripts" / "check_home_folder_names.py"
    spec = importlib.util.spec_from_file_location("check_home_folder_names", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_floor_runs_the_self_test_then_the_diff_scoped_check() -> None:
    """A diff-scoped gate without its base ref passes everything, so the floor resolves
    the base first and stops when it cannot, and the self-test runs ahead of the scan."""
    gates = json.loads(_PROFILE.read_text(encoding="utf-8"))["gates"]
    self_test = "python3 scripts/check_home_folder_names.py --test"
    scans = [gate for gate in gates if f"{_BASE_ENV}=" in gate]

    assert self_test in gates
    assert len(scans) == 1, scans
    assert scans[0].startswith('BASE="$(git merge-base HEAD refs/remotes/origin/main)" &&')
    assert gates.index(self_test) < gates.index(scans[0])


def test_every_probe_in_the_self_test_agrees(capsys) -> None:
    assert _load_gate().self_test() == 0, capsys.readouterr().out


@pytest.mark.xdist_group(name="subprocess_spawn")
class TestAddedLinesOnly:
    @staticmethod
    def _repo(tmp_path: Path) -> Path:
        root = tmp_path / "repo"
        (root / "scripts").mkdir(parents=True)
        for name in _SCRIPTS:
            shutil.copy(_REPO_ROOT / "scripts" / name, root / "scripts" / name)
        subprocess.run(
            ["git", "init", "-q", "-b", "main"],
            cwd=root,
            check=True,
            capture_output=True,
            timeout=FALLBACK_TIMEOUT_SECS,
        )
        return root

    @staticmethod
    def _commit(root: Path, body: str | bytes, name: str = "doc.md") -> str:
        target = root / name
        if isinstance(body, bytes):
            target.write_bytes(body)
        else:
            target.write_text(body, encoding="utf-8")
        subprocess.run(
            ["git", "add", "-A"],
            cwd=root,
            check=True,
            capture_output=True,
            timeout=FALLBACK_TIMEOUT_SECS,
        )
        subprocess.run(
            ["git", "commit", "-qm", "change"],
            cwd=root,
            check=True,
            capture_output=True,
            timeout=FALLBACK_TIMEOUT_SECS,
        )
        return subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=root,
            check=True,
            capture_output=True,
            encoding="utf-8",
            timeout=FALLBACK_TIMEOUT_SECS,
        ).stdout.strip()

    @staticmethod
    def _run(root: Path, base: str | None) -> subprocess.CompletedProcess:
        env = {k: v for k, v in os.environ.items() if k != _BASE_ENV}
        if base is not None:
            env[_BASE_ENV] = base
        return subprocess.run(
            [sys.executable, str(root / "scripts" / "check_home_folder_names.py")],
            cwd=root,
            env=env,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
        )

    def test_a_line_already_on_the_base_passes(self, tmp_path) -> None:
        root = self._repo(tmp_path)
        base = self._commit(root, f"see {_PERSON_HOME}\n")
        self._commit(root, f"see {_PERSON_HOME}\nand {_PLACEHOLDER_HOME}\n")

        result = self._run(root, base)

        assert result.returncode == 0, result.stdout
        assert "(partial)" in result.stdout

    def test_an_added_line_naming_a_person_fails_with_its_place(self, tmp_path) -> None:
        root = self._repo(tmp_path)
        base = self._commit(root, "nothing here\n")
        self._commit(root, f"nothing here\nsee {_PERSON_HOME}\n")

        result = self._run(root, base)

        assert result.returncode == 1, result.stdout
        assert "::error::home-folder gate (partial)" in result.stdout
        assert "doc.md:2:" in result.stdout
        assert "stays the verdict" in result.stdout

    def test_an_added_line_in_a_file_that_is_not_utf8_is_still_read(self, tmp_path) -> None:
        root = self._repo(tmp_path)
        base = self._commit(root, b"caf\xe9\n", name="notes.txt")
        self._commit(root, b"caf\xe9\nsee " + _PERSON_HOME.encode() + b"\n", name="notes.txt")

        result = self._run(root, base)

        assert result.returncode == 1, result.stdout
        assert "notes.txt:2:" in result.stdout

    @pytest.mark.skipif(sys.platform == "win32", reason="a symlink needs a privilege on Windows")
    def test_a_symlink_is_judged_by_the_path_it_points_at(self, tmp_path) -> None:
        root = self._repo(tmp_path)
        base = self._commit(root, "nothing here\n")
        (root / "linked").symlink_to(_PERSON_HOME)
        self._commit(root, "nothing here\n")

        result = self._run(root, base)

        assert result.returncode == 1, result.stdout
        assert "linked:1:" in result.stdout

    def test_a_base_that_cannot_be_read_fails_closed(self, tmp_path) -> None:
        root = self._repo(tmp_path)
        self._commit(root, f"see {_PERSON_HOME}\n")

        result = self._run(root, "0" * 40)

        assert result.returncode == 2, result.stdout
        assert "::error::home-folder gate" in result.stdout

    def test_without_a_base_the_tree_is_reported_and_nothing_fails(self, tmp_path) -> None:
        root = self._repo(tmp_path)
        self._commit(root, f"see {_PERSON_HOME}\n")

        result = self._run(root, None)

        assert result.returncode == 0, result.stdout
        assert "doc.md:1:" in result.stdout
        assert "Not enforced" in result.stdout
