"""The nested-repository corpus both backend SDK probes are checked on.

``test_app_backend_sdk_nested_repo_driver.py`` (the sandboxed level-81 name) and
``test_app_backend_sdk_git_unsandboxed.py`` (the level-98 name for a git the caller runs
itself) build their repositories here, so the two compare their answers with the private
probe's on the same inputs and the corpora cannot drift apart. Each builder takes
``(tmp_path, monkeypatch)`` and returns the top repository; ``CASES`` pairs each one with
the answer class the private probe gives it.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
from git_maintenance_helpers import git_maintenance_off_entries

from kiro_crew.platform import update_governance as ug
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

#: The program the planted drivers name. The probe only reads config, so it never runs.
PLANTED = "planted-driver-program"


def git_in(cwd: Path, *args: str) -> None:
    """Run one setup git in *cwd* with no host config and a fixed identity."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(
        GIT_AUTHOR_NAME="t",
        GIT_AUTHOR_EMAIL="t@t",
        GIT_COMMITTER_NAME="t",
        GIT_COMMITTER_EMAIL="t@t",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_NOSYSTEM="1",
    )
    env.update(git_maintenance_off_entries(env))
    subprocess.run(
        ["git", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        check=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    )


def make_repo(path: Path) -> Path:
    """A repository at *path* with one commit."""
    path.mkdir(parents=True)
    git_in(path, "init", "-q")
    (path / "a.txt").write_text("one\n", encoding="utf-8")
    git_in(path, "add", "-A")
    git_in(path, "commit", "-qm", "one")
    return path


def with_nested(repo: Path, attributes: str = "* filter=pwn\n") -> Path:
    """Commit an initialized nested repo as a gitlink, its attributes binding ``pwn``."""
    nested = repo / "vendor" / "n"
    nested.mkdir(parents=True)
    git_in(nested, "init", "-q")
    (nested / "x.txt").write_text("x\n", encoding="utf-8")
    (nested / ".gitattributes").write_text(attributes, encoding="utf-8")
    git_in(nested, "add", "-A")
    git_in(nested, "commit", "-qm", "n")
    git_in(repo, "add", "vendor/n")
    git_in(repo, "commit", "-qm", "gitlink")
    return nested


def global_file(path: Path, section: str, key: str) -> Path:
    """A config file at *path* whose *section* sets *key* to :data:`PLANTED`."""
    path.write_text(f"[{section}]\n\t{key} = {PLANTED}\n", encoding="utf-8")
    return path


def clean(tmp_path: Path, monkeypatch) -> Path:
    repo = make_repo(tmp_path / "r")
    with_nested(repo, attributes="*.bin binary\n")
    return repo


def nested_local_filter(tmp_path: Path, monkeypatch) -> Path:
    repo = make_repo(tmp_path / "r")
    git_in(with_nested(repo), "config", "filter.pwn.clean", PLANTED)
    return repo


def nested_worktree_driver(tmp_path: Path, monkeypatch) -> Path:
    repo = make_repo(tmp_path / "r")
    nested = with_nested(repo)
    git_in(nested, "config", "--local", "extensions.worktreeConfig", "true")
    git_in(nested, "config", "--worktree", "diff.pwn.textconv", PLANTED)
    return repo


def nested_included_driver(tmp_path: Path, monkeypatch) -> Path:
    repo = make_repo(tmp_path / "r")
    included = global_file(tmp_path / "included.gitconfig", 'filter "pwn"', "smudge")
    git_in(with_nested(repo), "config", "include.path", str(included))
    return repo


def global_driver_bound(tmp_path: Path, monkeypatch) -> Path:
    repo = make_repo(tmp_path / "r")
    with_nested(repo)
    user = global_file(tmp_path / "global.gitconfig", 'filter "pwn"', "clean")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(user))
    return repo


def global_driver_not_bound(tmp_path: Path, monkeypatch) -> Path:
    repo = make_repo(tmp_path / "r")
    with_nested(repo)
    user = global_file(tmp_path / "global.gitconfig", 'filter "other"', "clean")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(user))
    return repo


def past_the_depth_bound(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setattr(ug, "_MAX_NESTED_REPO_DEPTH", 0)
    return clean(tmp_path, monkeypatch)


def past_the_count_bound(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setattr(ug, "_MAX_NESTED_REPOS", 0)
    return clean(tmp_path, monkeypatch)


def nested_config_deleted(tmp_path: Path, monkeypatch) -> Path:
    repo = make_repo(tmp_path / "r")
    (with_nested(repo) / ".git" / "config").unlink()
    return repo


#: Each builder with its answer: ``""``, a refusal constant, or the key a
#: ``repository declares <key>`` refusal names.
CASES = [
    pytest.param(clean, "", id="clean"),
    pytest.param(nested_local_filter, "filter.pwn.clean", id="nested-local-filter"),
    pytest.param(nested_worktree_driver, "diff.pwn.textconv", id="nested-worktree-driver"),
    pytest.param(nested_included_driver, "filter.pwn.smudge", id="nested-included-driver"),
    pytest.param(global_driver_bound, "filter.pwn.clean", id="global-driver-bound"),
    pytest.param(global_driver_not_bound, "", id="global-driver-not-bound"),
    pytest.param(past_the_depth_bound, ug._NESTED_REPO_LIMIT, id="past-the-depth-bound"),
    pytest.param(past_the_count_bound, ug._NESTED_REPO_LIMIT, id="past-the-count-bound"),
    pytest.param(nested_config_deleted, ug._NESTED_REPO_INCOMPLETE, id="nested-config-deleted"),
]


def expected_answer(expected: str) -> str:
    """The probe's whole answer for a :data:`CASES` expectation."""
    if expected in ("", ug._NESTED_REPO_LIMIT, ug._NESTED_REPO_INCOMPLETE):
        return expected
    return f"repository declares {expected}"
