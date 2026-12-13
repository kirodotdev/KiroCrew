"""Git reads whose output is parsed or quoted stay clean for a signed commit.

With ``log.showSignature`` on, ``git log`` and ``git show`` print the signature
check next to a signed commit. Three readers take git's output as one number, as
a block of stat lines, or as ``<hash> <subject>`` lines for a prompt, so each has
to ask git for the commit without that check:

- ``dashboard.handlers.debug._head_commit_time``
- ``eval.tasks._task_branch_state`` (the branch tip's commit time and ``show --stat``)
- ``git_coord.get_state_summary`` (the Git Log block)
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from git_maintenance_helpers import git_maintenance_off_entries

from conftest import requires_git
from kiro_crew import code_fingerprint, git_coord
from kiro_crew.dashboard.handlers import debug
from kiro_crew.eval import tasks
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = requires_git

SETTINGS = ["true", "false"]


def _git_env(home: Path) -> dict[str, str]:
    """A git environment that reads only config files inside ``home``."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(
        {
            "GIT_CONFIG_GLOBAL": str(home / "gitconfig"),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "test@example.invalid",
            "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "test@example.invalid",
        }
    )
    # Stripping GIT_* dropped the suite's maintenance entries: add them back.
    env.update(git_maintenance_off_entries(env))
    return env


def _use_git_env(monkeypatch: pytest.MonkeyPatch, home: Path) -> None:
    """Make this process's own git children read only config files inside ``home``."""
    for name in [k for k in os.environ if k.startswith("GIT_")]:
        monkeypatch.delenv(name)
    for name, value in _git_env(home).items():
        monkeypatch.setenv(name, value)


def _git(repo: Path, home: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        text=True,
        env=_git_env(home),
        timeout=FALLBACK_TIMEOUT_SECS,  # flake-ok: backstop for a hung binary
    )
    return done.stdout


def _signed_commit(repo: Path, home: Path, subject: str) -> None:
    _git(repo, home, "commit", "-q", "-S", "--allow-empty", "-m", subject)


@pytest.fixture
def signed_repo(tmp_path: Path) -> tuple[Path, Path]:
    """A throwaway repository whose only commit is signed with a key made here."""
    ssh_keygen = shutil.which("ssh-keygen")
    if ssh_keygen is None:
        pytest.skip("ssh-keygen is not installed, so no commit can be signed")
    home = tmp_path / "home"
    home.mkdir()
    repo = tmp_path / "repo"
    repo.mkdir()
    key = home / "signing-key"
    subprocess.run(
        [ssh_keygen, "-q", "-t", "ed25519", "-N", "", "-f", str(key)],
        check=True,
        capture_output=True,
        timeout=FALLBACK_TIMEOUT_SECS,  # flake-ok: backstop for a hung binary
    )
    _git(repo, home, "init", "-q", "-b", tasks.TASK_BRANCH)
    _git(repo, home, "config", "gpg.format", "ssh")
    _git(repo, home, "config", "user.signingkey", str(key))
    _signed_commit(repo, home, "signed")
    return repo, home


@pytest.mark.parametrize("show_signature", SETTINGS)
def test_head_commit_time_of_a_signed_head(
    signed_repo: tuple[Path, Path],
    show_signature: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Passes with the setting off on any code; fails with it on until the read
    leaves the signature check out."""
    repo, home = signed_repo
    _git(repo, home, "config", "log.showSignature", show_signature)
    expected = float(_git(repo, home, "log", "-1", "--format=%ct", "--no-show-signature").strip())
    _use_git_env(monkeypatch, home)
    monkeypatch.setattr(code_fingerprint, "_PACKAGE_ROOT", repo)

    assert debug._head_commit_time() == expected


@pytest.mark.parametrize("show_signature", SETTINGS)
def test_task_branch_state_of_a_signed_tip(
    signed_repo: tuple[Path, Path], show_signature: str, tmp_path: Path
) -> None:
    """The origin's own config carries the setting: the eval reader runs git with
    ``--git-dir`` and no home directory, so a user-level setting never reaches it."""
    repo, home = signed_repo
    base_sha = _git(repo, home, "rev-parse", "HEAD").strip()
    _signed_commit(repo, home, "the run's commit")
    _git(repo, home, "config", "log.showSignature", show_signature)
    ref = f"refs/heads/{tasks.TASK_BRANCH}"
    tip_time = int(_git(repo, home, "log", "-1", "--format=%ct", "--no-show-signature", ref))
    expected_stat = _git(
        repo, home, "show", "--no-show-signature", "--stat", "--no-color", "--no-ext-diff", ref
    ).rstrip()
    dirs = SimpleNamespace(origin=repo / ".git", repo=tmp_path / "absent")

    state = tasks._task_branch_state(dirs, base_sha, float(tip_time - 100))

    assert state["commit_done_s"] == 100.0
    assert state["git_show_stat"] == expected_stat
    assert "No signature" not in state["git_show_stat"]


@pytest.fixture
def passthrough_sandbox(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """Run the real git unwrapped: the test exercises git's output, not the sandbox."""
    _floor_monkeypatch.setattr(
        git_coord,
        "sandboxed_spawn_argv",
        lambda argv, *a, **k: (list(argv), dict(os.environ), None),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("show_signature", SETTINGS)
async def test_state_summary_lists_signed_commits_as_hash_and_subject(
    signed_repo: tuple[Path, Path],
    show_signature: str,
    passthrough_sandbox: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo, home = signed_repo
    base = _git(repo, home, "rev-parse", "HEAD").strip()
    _signed_commit(repo, home, "second")
    _signed_commit(repo, home, "third")
    _git(repo, home, "config", "log.showSignature", show_signature)
    expected = _git(repo, home, "log", "--oneline", "--no-show-signature", f"{base}..HEAD")
    _use_git_env(monkeypatch, home)
    run = SimpleNamespace(
        git_enabled=True,
        worktree_path=str(repo),
        work_dir=str(repo),
        base_branch=base,
        task_id="signed",
    )

    summary = await git_coord.get_state_summary(run)  # type: ignore[arg-type]

    block = summary.split("```")[1].strip().splitlines()
    assert block == expected.strip().splitlines()
    assert [line.split(" ", 1)[1] for line in block] == ["third", "second"]
