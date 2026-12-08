"""``diff_signals.py``'s structural signals judge each path of a change on its own.

A ``git diff --name-status`` row starts with its status and a TAB, so a pattern
anchored where a path starts, such as ``(^|/)package\\.json``, says something only
about a path, never about a row. The script reads the change with ``-z``, where
every name arrives as it is, and each signal reads one field of every record: a
path pattern each path the record names (a rename names two), a status pattern the
record's status. Every case builds a throwaway repository, so what the script reads
is git's own listing.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
from skill_script_helpers import load_skill_script
from test_prepare_pr_diff_signals import _git, _git_env

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

ROOT = Path(__file__).resolve().parent.parent
PREPARE_PR = ROOT / "src" / "kiro_crew" / "builtin_skills" / "kirocrew-dev" / "kirocrew-prepare-pr"
SCRIPT = PREPARE_PR / "scripts" / "diff_signals.py"

ds = load_skill_script("prepare_pr_diff_signals_structural_under_test", SCRIPT)

MANIFEST = "! dependency/manifest changed - call out added/removed deps"
LOCKFILE = "! lockfile changed"
MIGRATION = "! database/migration change"
WORKFLOW = "! CI workflow changed"
DELETED = "! files DELETED - call out removals"
RENAMED = "! files RENAMED/moved"
CONFIG = "! config/infra file changed"

TEXT = "one\ntwo\nthree\n"
RANGE = "refs/remotes/origin/main...HEAD"

#: id -> (files at the base, the change, the signal lines it raises). A change is a
#: list of ("write", path), ("delete", path) and ("move", old, new) steps.
CASES = {
    "top-level workflow": (
        {".github/workflows/ci.yml": TEXT},
        [("write", ".github/workflows/ci.yml")],
        {WORKFLOW, CONFIG},
    ),
    "top-level workflow moved in": (
        {"docs/ci.yml": TEXT},
        [("move", "docs/ci.yml", ".github/workflows/ci.yml")],
        {RENAMED, WORKFLOW, CONFIG},
    ),
    "top-level workflow deleted": (
        {".github/workflows/old.yml": TEXT},
        [("delete", ".github/workflows/old.yml")],
        {DELETED, WORKFLOW, CONFIG},
    ),
    "nested workflow": (
        {"apps/x/.github/workflows/ci.yml": TEXT},
        [("write", "apps/x/.github/workflows/ci.yml")],
        {WORKFLOW, CONFIG},
    ),
    "top-level manifest": ({"package.json": "{}\n"}, [("write", "package.json")], {MANIFEST}),
    "nested manifest": (
        {"website/package.json": "{}\n"},
        [("write", "website/package.json")],
        {MANIFEST},
    ),
    "top-level lockfile": (
        {"package-lock.json": "{}\n"},
        [("write", "package-lock.json")],
        {LOCKFILE},
    ),
    "top-level migrate folder": ({}, [("write", "migrate/001_init.rb")], {MIGRATION}),
    "top-level migrations folder": ({}, [("write", "migrations/0002_add.sql")], {MIGRATION}),
    "top-level config file": ({"config.json": "{}\n"}, [("write", "config.json")], {CONFIG}),
    "top-level yaml file renamed away": (
        {"settings.yml": TEXT},
        [("move", "settings.yml", "settings.txt")],
        {RENAMED, CONFIG},
    ),
    "top-level deletion": ({"old.txt": TEXT}, [("delete", "old.txt")], {DELETED}),
    "top-level rename": ({"a.md": TEXT}, [("move", "a.md", "b.md")], {RENAMED}),
    "the two paths of a rename read apart": (
        {"docs/requirements_notes.md": TEXT},
        [("move", "docs/requirements_notes.md", "src/a.txt")],
        {RENAMED},
    ),
    "a non-ASCII name git quotes": ({}, [("write", "docs/caf\u00e9.yml")], {CONFIG}),
    "no signal": ({"src/app/main.py": TEXT}, [("write", "src/app/main.py")], set()),
}

#: A folder whose name holds a newline: ``^`` must not start a line inside it.
NEWLINE_CASE = ({}, [("write", "x\n.github/workflows/y.yml")], {CONFIG})


def _git_out(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=_git_env(),
        timeout=FALLBACK_TIMEOUT_SECS,
    ).stdout


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _repo(tmp_path: Path, base: dict[str, str]) -> Path:
    """A repository whose one commit is ``refs/remotes/origin/main``."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    for name, text in {"README.md": "hi\n", **base}.items():
        _write(repo / name, text)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    return repo


def _change(repo: Path, steps: list[tuple[str, ...]]) -> None:
    for step in steps:
        if step[0] == "write":
            path = repo / step[1]
            _write(path, (path.read_text(encoding="utf-8") if path.exists() else "") + "more\n")
        elif step[0] == "delete":
            _git(repo, "rm", "-q", "--", step[1])
        else:
            (repo / step[2]).parent.mkdir(parents=True, exist_ok=True)
            _git(repo, "mv", "--", step[1], step[2])
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "change")


def _signals_of(
    tmp_path: Path,
    case: tuple[dict[str, str], list[tuple[str, ...]], set[str]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    base, steps, expected = case
    repo = _repo(tmp_path, base)
    _change(repo, steps)
    monkeypatch.chdir(repo)

    assert ds.main(["diff_signals.py", "main"]) == 0

    out = capsys.readouterr().out
    listing, signals = out.split("=== Files (name-status) ===\n")[1].split("\n\n=== Signals")
    assert listing == _git_out(repo, "diff", "--name-status", RANGE).rstrip()
    assert {line for line in signals.splitlines() if line.startswith("! ")} == expected
    assert ("(no notable structural signals" in signals) == (not expected)


@pytest.mark.parametrize("case", list(CASES.values()), ids=list(CASES))
def test_each_signal_reads_the_paths_and_status_of_every_record(
    tmp_path: Path,
    case: tuple[dict[str, str], list[tuple[str, ...]], set[str]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _signals_of(tmp_path, case, monkeypatch, capsys)


@pytest.mark.skipif(sys.platform == "win32", reason="a Windows file name cannot hold a newline")
def test_a_newline_in_a_name_starts_no_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _signals_of(tmp_path, NEWLINE_CASE, monkeypatch, capsys)


def test_every_signal_has_a_top_level_case() -> None:
    """A pattern anchored only on ``/`` misses a path's first component, so each
    signal is run on a top-level path above."""
    covered = {
        line
        for name, (_, _, raised) in CASES.items()
        if name.startswith("top-level")
        for line in raised
    }
    assert {"! " + message for _field, _pattern, message in ds.SIGNALS} <= covered


def test_a_listing_read_with_z_keeps_each_name_whole(tmp_path: Path) -> None:
    repo = _repo(tmp_path, {"old.txt": TEXT, "docs/a.md": TEXT, "keep.py": TEXT})
    _change(
        repo,
        [
            ("write", "keep.py"),
            ("delete", "old.txt"),
            ("move", "docs/a.md", "docs/b.md"),
            ("write", "caf\u00e9 notes.yml"),
        ],
    )

    listing = _git_out(repo, "diff", "--name-status", "-z", RANGE)

    assert ds.name_status_records(listing) == [
        ("A", ["caf\u00e9 notes.yml"]),
        ("R100", ["docs/a.md", "docs/b.md"]),
        ("M", ["keep.py"]),
        ("D", ["old.txt"]),
    ]
