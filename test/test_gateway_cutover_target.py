"""The cutover's target check (``gateway_cutover.target.verify_cutover_target``).

A cutover target is a path the gateway verifies itself: (a) a worktree that ``git
worktree list`` names for the repository the path itself belongs to, whatever checkout
the gateway runs from (a packaged install runs from none, and the page that offers the
cutover may manage another clone), with git run by the gateway; (b) a real directory
the operator owns, opened with no link followed at its name; (c) holding
``src/kiro_crew/__init__.py`` with no link on the way. Each refusal has its own code,
the cheap local checks run before git, and every state that cannot be read refuses.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from kiro_crew import git_config_hooks, platform_compat
from kiro_crew.gateway_cutover import host_tools, service, target
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

POSIX_ONLY = pytest.mark.skipif(os.name == "nt", reason="POSIX links and owners")


def _checkout(root: Path) -> Path:
    """A directory holding the package where a checkout keeps it."""
    (root / "src" / "kiro_crew").mkdir(parents=True)
    (root / "src" / "kiro_crew" / "__init__.py").write_text("", encoding="utf-8")
    return root


@pytest.fixture
def running(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    main = _checkout(tmp_path / "main")
    monkeypatch.setattr(service, "_running_checkout", lambda: main)
    return main


@pytest.fixture
def listed(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The paths the stubbed ``git worktree list`` names; append to list one."""
    paths: list[str] = []

    async def _listed(checkout: Path) -> tuple[list[str] | None, str]:
        return list(paths), ""

    monkeypatch.setattr(target, "_listed_worktrees", AsyncMock(side_effect=_listed))
    return paths


@pytest.mark.asyncio
@pytest.mark.parametrize("raw", ["", "   ", "relative/wt", "/wt/a\nb", "/wt/\x00a", "/wt/\x7f"])
async def test_a_path_that_is_not_one_absolute_line_is_invalid(raw: str, running, listed) -> None:
    found, code, error = await target.verify_cutover_target(raw)
    assert (found, code) == (None, "invalid_path")
    assert error
    target._listed_worktrees.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_listed_worktree_holding_the_package_is_the_target(
    tmp_path, running, listed
) -> None:
    wt = _checkout(tmp_path / "wt-feat")
    listed += [str(running), str(wt)]
    assert await target.verify_cutover_target(str(wt)) == (wt.resolve(), "", "")
    # Another spelling of the same directory names the same target.
    assert (await target.verify_cutover_target(str(wt / "src" / "..")))[0] == wt.resolve()


@pytest.mark.asyncio
async def test_a_worktree_git_does_not_list_is_unknown(tmp_path, running, listed) -> None:
    stranger = _checkout(tmp_path / "stranger")
    listed.append(str(running))
    found, code, error = await target.verify_cutover_target(str(stranger))
    assert (found, code) == (None, "unknown_path")
    assert "not a worktree of its repository" in error


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["missing", "file"])
async def test_no_real_directory_is_unsafe(kind: str, tmp_path, running, listed) -> None:
    path = tmp_path / "wt"
    if kind == "file":
        path.write_text("", encoding="utf-8")
    listed.append(str(path))
    found, code, _error = await target.verify_cutover_target(str(path))
    assert (found, code) == (None, "unsafe_path")
    target._listed_worktrees.assert_not_awaited()


@pytest.mark.asyncio
@POSIX_ONLY
async def test_a_link_at_the_name_is_unsafe_even_to_a_listed_worktree(
    tmp_path, running, listed
) -> None:
    wt = _checkout(tmp_path / "wt-feat")
    link = tmp_path / "wt-link"
    link.symlink_to(wt, target_is_directory=True)
    listed.append(str(wt))
    found, code, error = await target.verify_cutover_target(str(link))
    assert (found, code) == (None, "unsafe_path")
    assert "not a real directory" in error
    target._listed_worktrees.assert_not_awaited()


@pytest.mark.asyncio
@POSIX_ONLY
async def test_a_directory_the_operator_does_not_own_is_unsafe(
    tmp_path, running, listed, monkeypatch
) -> None:
    wt = _checkout(tmp_path / "wt-feat")
    listed.append(str(wt))
    monkeypatch.setattr(platform_compat, "stat_owned_by_current_user", lambda st: False)
    found, code, error = await target.verify_cutover_target(str(wt))
    assert (found, code) == (None, "unsafe_path")
    assert "not owned" in error


@pytest.mark.asyncio
async def test_a_directory_without_the_package_is_refused(tmp_path, running, listed) -> None:
    bare = tmp_path / "bare"
    (bare / "src").mkdir(parents=True)
    listed.append(str(bare))
    found, code, error = await target.verify_cutover_target(str(bare))
    assert (found, code) == (None, "missing_package")
    assert "src/kiro_crew/__init__.py" in error
    target._listed_worktrees.assert_not_awaited()


@pytest.mark.asyncio
@POSIX_ONLY
async def test_a_package_reached_through_a_link_is_refused(tmp_path, running, listed) -> None:
    other = _checkout(tmp_path / "other")
    wt = tmp_path / "wt-feat"
    wt.mkdir()
    (wt / "src").symlink_to(other / "src", target_is_directory=True)
    listed.append(str(wt))
    found, code, error = await target.verify_cutover_target(str(wt))
    assert (found, code) == (None, "missing_package")
    assert "its src is a link" in error


@pytest.mark.asyncio
@pytest.mark.parametrize("packaged", [False, True])
async def test_the_paths_own_repository_is_asked_whatever_the_gateway_runs_from(
    packaged: bool, tmp_path, running, listed, monkeypatch
) -> None:
    """A gateway on a packaged install runs from no checkout, and one that runs from a
    checkout may be asked onto another clone's worktree, so the listing is always the
    one of the repository the path belongs to, with the same git and the same match."""
    wt = _checkout(tmp_path / "wt-feat")
    if packaged:
        monkeypatch.setattr(service, "_running_checkout", lambda: None)
    found, code, error = await target.verify_cutover_target(str(wt))
    assert (found, code) == (None, "unknown_path")
    assert "its repository" in error
    listed.append(str(wt))
    assert await target.verify_cutover_target(str(wt)) == (wt.resolve(), "", "")
    target._listed_worktrees.assert_awaited_with(wt)


@pytest.mark.asyncio
async def test_a_git_that_does_not_answer_refuses(tmp_path, running, monkeypatch) -> None:
    wt = _checkout(tmp_path / "wt-feat")
    monkeypatch.setattr(
        target,
        "_listed_worktrees",
        AsyncMock(return_value=(None, "git worktree list failed: fatal: not a git repository")),
    )
    found, code, error = await target.verify_cutover_target(str(wt))
    assert (found, code) == (None, "git_failed")
    assert "not a git repository" in error


@pytest.mark.asyncio
async def test_an_untrusted_git_runs_nothing(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(platform_compat, "trusted_git_bin", lambda: None)
    run = AsyncMock()
    monkeypatch.setattr(host_tools, "run_tool", run)
    assert await target._listed_worktrees(tmp_path) == (
        None,
        "git is not installed in a trusted system directory",
    )
    run.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_hook_scan_that_cannot_finish_runs_no_git(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(platform_compat, "trusted_git_bin", lambda: "/usr/bin/git")
    monkeypatch.setattr(
        git_config_hooks,
        "config_hook_disable_args_sandboxed_async",
        AsyncMock(side_effect=git_config_hooks.ConfigHookScanError("too many hook names")),
    )
    run = AsyncMock()
    monkeypatch.setattr(host_tools, "run_tool", run)
    listed, error = await target._listed_worktrees(tmp_path)
    assert listed is None and "could not be read safely" in error
    run.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_listing_runs_the_trusted_git_with_hooks_off_and_no_location_override(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(platform_compat, "trusted_git_bin", lambda: "/usr/bin/git")
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "elsewhere"))
    monkeypatch.setattr(
        git_config_hooks,
        "config_hook_disable_args_sandboxed_async",
        AsyncMock(return_value=["-c", "hook.pre-x.enabled=false"]),
    )
    porcelain = (
        f"worktree {tmp_path / 'main'}\nHEAD abc\nbranch refs/heads/main\n\n"
        f"worktree {tmp_path / 'wt'}\nHEAD def\ndetached\n\n"
    )
    run = AsyncMock(return_value=(0, porcelain, ""))
    monkeypatch.setattr(host_tools, "run_tool", run)
    assert await target._listed_worktrees(tmp_path / "main") == (
        [str(tmp_path / "main"), str(tmp_path / "wt")],
        "",
    )
    (argv,), kwargs = run.await_args
    assert argv[:3] == ["/usr/bin/git", "-C", str(tmp_path / "main")]
    assert argv[3:] == ["-c", "hook.pre-x.enabled=false", "worktree", "list", "--porcelain"]
    assert "GIT_DIR" not in kwargs["env"]
    assert kwargs["env"]["PATH"].split(os.pathsep)[0] == "/usr/bin"


@pytest.mark.asyncio
async def test_the_repository_is_read_with_the_same_trusted_git(tmp_path, monkeypatch) -> None:
    """The record's repository is asked the one way the check asks git, and a path that
    is no real directory runs no git at all."""
    monkeypatch.setattr(platform_compat, "trusted_git_bin", lambda: "/usr/bin/git")
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "elsewhere"))
    monkeypatch.setattr(
        git_config_hooks,
        "config_hook_disable_args_sandboxed_async",
        AsyncMock(return_value=["-c", "hook.pre-x.enabled=false"]),
    )
    wt = _checkout(tmp_path / "wt")
    run = AsyncMock(return_value=(0, f"{tmp_path / 'main' / '.git'}\n", ""))
    monkeypatch.setattr(host_tools, "run_tool", run)
    assert await target.repository_of(str(wt)) == str(tmp_path / "main" / ".git")
    (argv,), kwargs = run.await_args
    assert argv == [
        "/usr/bin/git",
        "-C",
        str(wt),
        "-c",
        "hook.pre-x.enabled=false",
        "rev-parse",
        "--path-format=absolute",
        "--git-common-dir",
    ]
    assert "GIT_DIR" not in kwargs["env"]
    run.reset_mock()
    assert await target.repository_of(str(tmp_path / "missing")) == ""
    assert await target.repository_of("relative/wt") == ""
    run.assert_not_awaited()
    run.return_value = (128, "", "fatal: not a git repository")
    assert await target.repository_of(str(wt)) == ""


# ── with a real repository ────────────────────────────────────────────────────


def _git(*args: str, cwd: Path) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    )


async def _run_unsandboxed(cmd, *, timeout=30, env=None):
    """``host_tools.run_tool`` without the sandbox, which a CI runner may not have."""
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=None if env is None else dict(env),
    )
    out, err = await asyncio.wait_for(proc.communicate(), timeout)
    return proc.returncode, out.decode(), err.decode()


@pytest.mark.asyncio
@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
async def test_a_real_worktree_root_of_its_own_repository_is_accepted_and_nothing_else(
    tmp_path, monkeypatch
) -> None:
    main = tmp_path / "main"
    main.mkdir()
    _git("init", "-q", cwd=main)
    _git("commit", "-q", "--allow-empty", "-m", "init", cwd=main)
    _git("worktree", "add", "-q", str(tmp_path / "wt-feat"), cwd=main)
    other = tmp_path / "other"
    other.mkdir()
    _git("init", "-q", cwd=other)
    _git("commit", "-q", "--allow-empty", "-m", "init", cwd=other)
    _git("worktree", "add", "-q", str(tmp_path / "wt-other"), cwd=other)
    for root in (main, tmp_path / "wt-feat", tmp_path / "wt-other"):
        _checkout(root)

    monkeypatch.setattr(service, "_running_checkout", lambda: main)
    monkeypatch.setattr(platform_compat, "trusted_git_bin", lambda: shutil.which("git"))
    monkeypatch.setattr(host_tools, "run_tool", _run_unsandboxed)
    monkeypatch.setattr(
        target,
        "_prepare_scan",
        lambda argv, *, mode, env: (list(argv), dict(os.environ if env is None else env), None),
    )

    wt = (tmp_path / "wt-feat").resolve()
    other_wt = (tmp_path / "wt-other").resolve()
    inside = _checkout(tmp_path / "wt-other" / "nested")
    # From a checkout and from a packaged install alike: a worktree of the running
    # repository and one of another clone are targets, a directory inside one is not.
    for running in (main, None):
        monkeypatch.setattr(service, "_running_checkout", lambda running=running: running)
        assert await target.verify_cutover_target(str(tmp_path / "wt-feat")) == (wt, "", "")
        assert await target.verify_cutover_target(str(tmp_path / "wt-other")) == (
            other_wt,
            "",
            "",
        )
        found, code, _error = await target.verify_cutover_target(str(inside))
        assert (found, code) == (None, "unknown_path")
    # The record names each target's own repository.
    assert Path(await target.repository_of(str(tmp_path / "wt-other"))).resolve() == (
        (other / ".git").resolve()
    )
    assert Path(await target.repository_of(str(tmp_path / "wt-feat"))).resolve() == (
        (main / ".git").resolve()
    )
