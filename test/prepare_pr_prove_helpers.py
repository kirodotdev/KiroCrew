"""Shared repository and source fixtures for the prepare-pr prove tests."""

from __future__ import annotations

import importlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from git_maintenance_helpers import git_maintenance_off_entries
from skill_script_helpers import no_bytecode

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

REPO_ROOT = Path(__file__).resolve().parent.parent
PROVE = str(
    REPO_ROOT
    / "src"
    / "kiro_crew"
    / "builtin_skills"
    / "kirocrew-dev"
    / "kirocrew-prepare-pr"
    / "scripts"
    / "prove.py"
)

EXIT_PROVEN = 0
EXIT_NOTHING_TO_PROVE = 10
EXIT_NOT_PROVEN = 20
EXIT_INCONCLUSIVE = 21
EXIT_BASELINE_RED = 30
EXIT_ENV = 2

_ADDED_TEST = (
    "from mod import last_char\n\n\ndef test_smoke():\n    assert last_char('abc') == 'b'\n\n\n"
    "def test_more():\n    assert last_char('xy') == 'x'\n"
)
_FIXED_TEST = (
    "from mod import last_char\n\n\ndef test_last():\n    assert last_char('abc') == 'c'\n"
)
_FIXED_MOD = "def last_char(s):\n    return s[len(s) - 1]\n"
_TEST_ONLY_LINE = "Proof: not provable -- test-only change"
_READER_PROVEN_LINE = "Proof: PROVEN test_mod.py::test_reads_the_file (head "
_FIXED_LINE = "Proof: PROVEN test_mod.py::test_last (head "
_FRONTEND_TEST = {"website/src/thing.test.ts": "export {};\n"}
_SCREENSHOT = {"temp-screenshots/after.png": b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x01\x02"}
_RECORDING = {"temp-screenshots/flow.webm": b"\x1aE\xdf\xa3\x00\x00\x00\x00webm\x00"}
_WINDOWS_ICON = {"website/electron/icon.ico": b"\x00\x00\x01\x00\x01\x00\x10\x10\x00\x00\x01\x00"}
_INSTALLER_BITMAP = {
    "packaging/installer-assets/header.bmp": b"BM:\x00\x00\x00\x00\x00\x00\x006\x00"
}
_ICON_PATH = "website/public/icon.svg"
_ICON = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1 1"/>\n'
# A NUL byte is what makes git treat a file as binary.
_BLOB = b"\x00\x01 model weights \x02"
# Big enough that one changed line keeps git's rename detection, which needs half the
# lines to match.
_LIMITS = "".join(f"key{n} = {n}\n" for n in range(12)) + "max = 9\n"
_PNG = _SCREENSHOT["temp-screenshots/after.png"]


def _load_prove():
    """Import prove.py as a module for unit-level assertions on its helpers.

    Bytecode writing is disabled for the duration: prove.py lives inside the
    checked-out skill tree, so a plain import would leave a ``__pycache__``
    directory in the working copy -- a persistent side effect outside any tmp
    dir, which the blocking no-test-side-effects rule forbids.
    """
    sys.path.insert(0, str(Path(PROVE).parent))
    try:
        with no_bytecode():
            return importlib.import_module("prove")
    finally:
        sys.path.pop(0)


def _git_env() -> dict[str, str]:
    """The suite's env with no host git config and auto maintenance off.

    The module-scoped template below runs before the per-test git isolation does,
    so without this its commit would read the host's global and system config.
    """
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}
    env.update(git_maintenance_off_entries(env))
    return env


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=str(repo),
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=_git_env(),
        timeout=FALLBACK_TIMEOUT_SECS,
    )


_TEMPLATE: list[Path] = []


@pytest.fixture(scope="module", autouse=True)
def _repo_template(tmp_path_factory):
    """Build the base repo once per module; ``_repo`` copies it for each test.

    Safe to share because no test is handed the template, only a copy of it.
    """
    root = _build_repo(tmp_path_factory.mktemp("prove-seed"))
    _TEMPLATE.append(root)
    yield
    _TEMPLATE.remove(root)


def _repo(tmp_path: Path) -> Path:
    """A git repo on branch main with one production module and one test file."""
    repo = tmp_path / "repo"
    shutil.copytree(_TEMPLATE[-1], repo)
    return repo


def _build_repo(parent: Path) -> Path:
    repo = parent / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "prove@test")
    _git(repo, "config", "user.name", "prove")
    (repo / "mod.py").write_text("def last_char(s):\n    return s[len(s) - 2]\n")
    (repo / "test_mod.py").write_text(
        "from mod import last_char\n\n\ndef test_smoke():\n    assert last_char('abc') == 'b'\n"
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    _git(repo, "checkout", "-q", "-b", "feature")
    return repo


def _a_test_that_reads(relative: str, word: str) -> str:
    """A test module whose one test passes only while *relative* holds *word*."""
    return (
        "from pathlib import Path\n\n\n"
        "def test_reads_the_file():\n"
        f"    path = Path(__file__).parent / {relative!r}\n"
        f"    assert path.exists() and {word!r} in path.read_text(encoding='utf-8')\n"
    )


def _a_test_that_only_opens(relative: str) -> str:
    """A test module whose one test opens *relative* when it exists and checks nothing in it."""
    return (
        "from pathlib import Path\n\n\n"
        "def test_opens_the_file():\n"
        f"    path = Path(__file__).parent / {relative!r}\n"
        "    text = path.read_text(encoding='utf-8') if path.exists() else ''\n"
        "    assert isinstance(text, str)\n"
    )


def _a_test_that_reads_bytes(relative: str, data: bytes) -> str:
    """A test module whose one test passes only while *relative* holds exactly *data*."""
    return (
        "from pathlib import Path\n\n\n"
        "def test_reads_the_file():\n"
        f"    path = Path(__file__).parent / {relative!r}\n"
        f"    assert path.exists() and path.read_bytes() == {data!r}\n"
    )


def _a_test_that_the_old_path_is_gone(relative: str) -> str:
    """A test module whose one test passes only while *relative* does not exist."""
    return (
        "from pathlib import Path\n\n\n"
        "def test_the_old_path_is_gone():\n"
        f"    assert not (Path(__file__).parent / {relative!r}).exists()\n"
    )


def _a_test_that_checks_the_rename_and_content(old: str, new: str, word: str) -> str:
    """A test module that requires *old* gone and *word* present at *new*."""
    return (
        "from pathlib import Path\n\n\n"
        "def test_the_rename_and_content():\n"
        "    here = Path(__file__).parent\n"
        f"    assert not (here / {old!r}).exists()\n"
        f"    assert {word!r} in (here / {new!r}).read_text(encoding='utf-8')\n"
    )


def _commit_files(repo: Path, files: dict[str, str | bytes]) -> None:
    for name, content in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "a test change and one other kind of hunk")
