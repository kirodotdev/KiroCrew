"""``kirocrew update``'s network git calls end git's whole tree on a timeout.

Git for Windows puts ``cmd\\git.exe`` on PATH, a launcher whose real ``git.exe`` child
holds the output pipes. The stdlib's ``subprocess.run`` kills only the launcher on a
timeout and then waits, with no bound, for that child, so a fetch or ``ls-remote``
stalled on a dead link never reaches its "timed out" message.
``platform_compat.run_killing_tree_on_timeout`` kills the tree instead; its own arms are
proved in ``test_run_killing_tree_on_timeout.py``. These tests pin that both network
calls go through it with their timeouts, and that its ``TimeoutExpired`` still ends the
update with the timed-out message. Only the ``subprocess`` and ``platform_compat`` names
the ``cli_server`` modules bind are replaced, through that facade, so the stdlib modules
every other caller in the worker reads are never touched.
"""

from __future__ import annotations

import subprocess
import types
from pathlib import Path
from typing import Any

import pytest

from kiro_crew import cli_server, cli_server_update, git_tmp_packs, platform_compat

_NETWORK = ("fetch", "ls-remote")


class _module_with:  # noqa: N801 -- read as a call at the patch site
    """*module* with *overrides* in front, so one importer's name can be faked alone."""

    def __init__(self, module: types.ModuleType, **overrides: object) -> None:
        self._module = module
        self.__dict__.update(overrides)

    def __getattr__(self, name: str) -> object:
        return getattr(self._module, name)


def _is_network(args: list[str]) -> bool:
    return args[0] == "git" and args[1] in _NETWORK


class _Git:
    """A git whose network commands stall; every other git call answers at once."""

    def __init__(self) -> None:
        self.tree_runs: list[tuple[list[str], Any]] = []

    def run(self, args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        """The module's ``subprocess.run``: a network call here waits on the launcher."""
        if _is_network(args):
            raise AssertionError(f"git {args[1]} ran without ending its tree on a timeout")
        stdout = "main\n" if "--abbrev-ref" in args else ""
        return subprocess.CompletedProcess(args, 0, stdout, "")

    def run_killing_tree(self, args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        """The module's ``platform_compat.run_killing_tree_on_timeout``."""
        if not _is_network(args):
            return self.run(args, **kwargs)
        self.tree_runs.append((list(args), kwargs.get("timeout")))
        raise subprocess.TimeoutExpired(args, kwargs["timeout"])


@pytest.fixture
def git(monkeypatch: pytest.MonkeyPatch) -> _Git:
    fake = _Git()
    # Through the facade: it rebinds each name in every cli_server module holding it.
    monkeypatch.setattr(cli_server, "subprocess", _module_with(subprocess, run=fake.run))
    monkeypatch.setattr(
        cli_server,
        "platform_compat",
        _module_with(
            platform_compat,
            run_killing_tree_on_timeout=fake.run_killing_tree,  # flake-ok: a helper name
        ),
    )
    return fake


@pytest.fixture
def branch_checkout(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A source checkout on ``main`` whose update reaches the fetch."""
    proj = tmp_path / "proj"
    proj.mkdir()
    monkeypatch.setenv("KIROCREW_PROJECT_DIR", str(proj))
    # Both answered here, so no real git judges whether a temp dir is a checkout.
    monkeypatch.setattr("kiro_crew.platform.update_capability.is_git_worktree", lambda root: True)
    monkeypatch.setattr(
        "kiro_crew.platform.update_capability.running_from_checkout",
        lambda root, **kw: True,
    )
    monkeypatch.setattr(
        "kiro_crew.platform.update_governance.resolve_remote_url",
        lambda p, remote="", branch="", **_k: "https://github.com/kirodotdev/KiroCrew.git",
    )
    monkeypatch.setattr(
        "kiro_crew.platform.update_governance.update_blocked_reason", lambda url: ""
    )
    monkeypatch.setattr(
        "kiro_crew.platform.update_governance.repo_exec_config_reason", lambda proj, **_k: ""
    )
    return proj


def test_a_stalled_ls_remote_ends_the_tree_and_exits_with_the_message(git, capsys) -> None:
    with pytest.raises(SystemExit) as caught:
        cli_server_update._remote_refs_present(".", {}, ["refs/heads/main"], "branches")
    assert caught.value.code == 1
    assert "git ls-remote timed out after 60s" in capsys.readouterr().out
    assert [(args[:2], timeout) for args, timeout in git.tree_runs] == [(["git", "ls-remote"], 60)]


def test_a_stalled_fetch_ends_the_tree_and_exits_with_the_message(
    git, branch_checkout, capsys
) -> None:
    with pytest.raises(SystemExit) as caught:
        cli_server_update._update()
    assert caught.value.code == 1
    out = capsys.readouterr().out
    assert f"git fetch timed out after {git_tmp_packs.UPDATE_FETCH_TIMEOUT_S:g}s" in out
    assert "kirocrew update" in out
    assert [(args[:2], timeout) for args, timeout in git.tree_runs] == [
        (["git", "fetch"], git_tmp_packs.UPDATE_FETCH_TIMEOUT_S)
    ]
