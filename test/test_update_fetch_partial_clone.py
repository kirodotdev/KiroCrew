"""The update check's fetch on a partial clone (``git clone --filter=blob:none``).

Such a clone can hold a commit without its files, when a plain ``git fetch`` moved
``origin/main``. The check offers that commit to the server, which then sends nothing
for it, and sends a later commit's files as changes to files the clone lacks. The check
reads two files with git's on-demand download off, so the fetch asks for the clone's own
filter and brings the files its caller names. Real git against a local origin.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from kiro_crew import platform_compat
from kiro_crew.platform import update_fetch
from kiro_crew.platform.update_governance import git_command_env
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_IDENTITY = ["-c", "user.name=Test", "-c", "user.email=test@example.invalid"]


def _run(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *_IDENTITY, *args],
        cwd=cwd,
        env={**os.environ, "GIT_NO_LAZY_FETCH": "1"},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=FALLBACK_TIMEOUT_SECS,
        encoding="utf-8",
        errors="replace",
    )


def _git(cwd: Path, *args: str) -> str:
    done = _run(cwd, *args)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def _commit(work: Path, text: str) -> str:
    for name in ("src/pkg/version.txt", "notes.txt", "other.txt"):
        # Long enough that git sends an edit as a change to the previous version.
        (work / name).parent.mkdir(parents=True, exist_ok=True)
        lines = [f"{name} {text}", *(f"line {n} of {name}" for n in range(2000))]
        (work / name).write_text("\n".join(lines) + "\n", encoding="utf-8")
    _git(work, "add", ".")
    _git(work, "commit", "-q", "-m", text)
    return _git(work, "rev-parse", "HEAD")


@pytest.fixture(params=["blob:none", "tree:0", "tree:1"])
def clone(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> tuple[Path, str]:
    """A partial clone whose ``origin/main`` a plain fetch moved, and that commit."""
    from kiro_crew import agent_scratch

    work = tmp_path / "work"
    work.mkdir()
    _git(work, "init", "-q", "-b", "main")
    _commit(work, "1")
    bare = tmp_path / "origin.git"
    _git(tmp_path, "clone", "-q", "--bare", str(work), str(bare))
    _git(bare, "config", "uploadpack.allowFilter", "true")
    _git(bare, "config", "uploadpack.allowAnySHA1InWant", "true")
    proj = tmp_path / "crew"
    subprocess.run(
        ["git", "clone", "-q", f"--filter={request.param}", "--", bare.as_uri(), str(proj)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    new = _commit(work, "2")
    _git(work, "push", "-q", str(bare), "main")
    _git(proj, "fetch", "-q", "origin", "main")
    monkeypatch.setattr(agent_scratch, "scratch_root", lambda: tmp_path / "scratch-root")
    return proj, new


def _first_line(proj: Path, commit: str, path: str) -> str:
    return _git(proj, "show", f"{commit}:{path}").splitlines()[0]


async def _fetch(proj: Path, *paths: str, remote: str = "origin") -> str | None:
    git = platform_compat.trusted_git_bin()
    if git is None:
        pytest.skip("no git in the trusted folders")
    return await update_fetch.fetch_and_pin_upstream(
        str(proj),
        remote,
        "main",
        git=git,
        env=git_command_env(),
        timeout=FALLBACK_TIMEOUT_SECS,
        paths=paths,
    )


@pytest.mark.asyncio
async def test_the_named_files_are_readable_after_the_fetch(clone: tuple[Path, str]) -> None:
    proj, new = clone
    assert _run(proj, "show", f"{new}:src/pkg/version.txt").returncode != 0, "precondition: missing"

    assert await _fetch(proj, "src/pkg/version.txt", "notes.txt", "not-in-the-commit.txt") == new

    assert _first_line(proj, new, "src/pkg/version.txt") == "src/pkg/version.txt 2"
    assert _first_line(proj, new, "notes.txt") == "notes.txt 2"
    assert _run(proj, "show", f"{new}:other.txt").returncode != 0, "only the named files"


@pytest.mark.asyncio
async def test_a_commit_made_after_the_plain_fetch_is_fetched(
    clone: tuple[Path, str], tmp_path: Path
) -> None:
    proj, _ = clone
    newer = _commit(tmp_path / "work", "3")
    _git(tmp_path / "work", "push", "-q", str(tmp_path / "origin.git"), "main")

    assert await _fetch(proj, "src/pkg/version.txt", "notes.txt") == newer

    assert _first_line(proj, newer, "src/pkg/version.txt") == "src/pkg/version.txt 3"
    assert _run(proj, "show", f"{newer}:other.txt").returncode != 0, "only the named files"


@pytest.mark.asyncio
async def test_a_checkout_that_follows_a_second_remote_gets_the_files(
    clone: tuple[Path, str], tmp_path: Path
) -> None:
    """Only ``origin`` is marked partial, and the followed remote is another one."""
    proj, new = clone
    _git(proj, "config", "remote.upstream.url", (tmp_path / "origin.git").as_uri())
    _git(proj, "update-ref", "refs/remotes/upstream/main", new)

    assert await _fetch(proj, "src/pkg/version.txt", remote="upstream") == new

    assert _first_line(proj, new, "src/pkg/version.txt") == "src/pkg/version.txt 2"


@pytest.mark.asyncio
async def test_a_failed_file_fetch_still_answers_with_the_commit(
    clone: tuple[Path, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    proj, new = clone
    asked: list[list[str]] = []
    real = update_fetch._run_fetch

    async def _refuse_ids(git, proj_, url, refspecs, **kwargs) -> bool:
        asked.append(list(refspecs))
        if refspecs == ["refs/heads/main"]:
            return await real(git, proj_, url, refspecs, **kwargs)
        return False

    monkeypatch.setattr(update_fetch, "_run_fetch", _refuse_ids)

    assert await _fetch(proj, "src/pkg/version.txt") == new
    assert len(asked) == 2, "one try for the files, not repeated"


@pytest.mark.asyncio
async def test_files_already_present_are_not_fetched_again(
    clone: tuple[Path, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    proj, new = clone
    assert await _fetch(proj, "src/pkg/version.txt") == new
    asked: list[list[str]] = []
    real = update_fetch._run_fetch

    async def _record(git, proj_, url, refspecs, **kwargs) -> bool:
        asked.append(list(refspecs))
        return await real(git, proj_, url, refspecs, **kwargs)

    monkeypatch.setattr(update_fetch, "_run_fetch", _record)

    assert await _fetch(proj, "src/pkg/version.txt") == new
    assert asked == [["refs/heads/main"]]
