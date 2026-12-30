"""``scripts/check_commit_subjects.py``: PR Hygiene's subject rule, before the push."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from git_maintenance_helpers import git_maintenance_off_entries

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

ROOT = Path(__file__).resolve().parent.parent
FILES = ("scripts/check_commit_subjects.py", ".github/scripts/commit_subject_check.py")


def _env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") and k != "PR_TITLE"}
    env.update(
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_NOSYSTEM="1",
        GIT_AUTHOR_NAME="t",
        GIT_AUTHOR_EMAIL="t@example.test",
        GIT_COMMITTER_NAME="t",
        GIT_COMMITTER_EMAIL="t@example.test",
    )
    env.pop("MERGE_BASE", None)
    env.pop("GITHUB_BASE_REF", None)
    env.update(git_maintenance_off_entries(env))
    return env


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", *args],
        cwd=repo,
        env=_env(),
        check=True,
        capture_output=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    return done.stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A checkout holding the two scripts, with ``origin/main`` at its one commit."""
    for name in FILES:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / name, tmp_path / name)
    _git(tmp_path, "init", "-q", "-b", "work")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "base: not judged, it is on main")
    _git(tmp_path, "update-ref", "refs/remotes/origin/main", "HEAD")
    return tmp_path


def _check(repo: Path, **env: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(repo / FILES[0])],
        cwd=repo,
        env={**_env(), **env},
        capture_output=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    )


def _commit(repo: Path, subject: str) -> None:
    _git(repo, "commit", "-q", "--allow-empty", "-m", subject)


def test_a_good_subject_passes_and_a_bad_one_fails(repo) -> None:
    _commit(repo, "fix: keep the session list sorted after a rename")
    done = _check(repo)
    assert done.returncode == 0, done.stdout + done.stderr
    _commit(repo, "Fixed stuff.")
    done = _check(repo)
    assert done.returncode == 1, done.stdout + done.stderr


def test_no_commit_since_the_base_has_nothing_to_judge(repo) -> None:
    done = _check(repo)
    assert done.returncode == 0 and "nothing to check" in done.stdout


def test_the_base_branchs_checker_judges_a_branch_that_edits_it(repo) -> None:
    """CI runs the default branch's copy, so a loosened rule must not pass here."""
    (repo / FILES[1]).write_text("raise SystemExit(0)\n", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "Fixed stuff.")
    assert _check(repo).returncode == 1


def test_an_unresolvable_base_is_not_a_pass(repo) -> None:
    _commit(repo, "fix: keep the session list sorted after a rename")
    done = _check(repo, MERGE_BASE="0" * 40)
    assert done.returncode == 2 and "git log" in done.stderr


def test_the_checker_is_read_from_the_target_branch(repo) -> None:
    _git(repo, "update-ref", "refs/remotes/origin/release", "refs/remotes/origin/main")
    _git(repo, "update-ref", "-d", "refs/remotes/origin/main")
    _commit(repo, "fix: keep the session list sorted after a rename")
    assert _check(repo).returncode == 2
    done = _check(repo, GITHUB_BASE_REF="release")
    assert done.returncode == 0, done.stdout + done.stderr
