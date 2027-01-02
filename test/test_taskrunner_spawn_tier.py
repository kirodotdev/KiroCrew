"""The Task Runner's git and test spawns follow the operator's ``agent.sandbox``.

``git_coord._git``, ``git_coord._is_git_repo`` and ``task_executor.run_tests`` run in
the run's folder, which the agent writes: git config and hooks, and the files a test
command loads. Under ``strict`` (or a ``cc`` floor) that code must not see what the
same tier hides from the agent, so each spawn asks the sandbox chokepoint for the
operator's tier, never looser than ``standard``.
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest

from conftest import requires_git
from kiro_crew import git_coord, task_executor
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS


class _Recorded(Exception):
    """Stops the spawn once the chokepoint has seen its request: nothing is started."""


def _set_tier(monkeypatch: pytest.MonkeyPatch, configured: str, floor: str | None = None) -> None:
    """Read ``agent.sandbox`` as *configured*, under the governed *floor* when given."""
    import kiro_crew.sandbox as sandbox

    monkeypatch.setattr(sandbox, "configured_sandbox_mode", lambda: configured)
    monkeypatch.setattr(
        sandbox,
        "effective_sandbox_mode",
        lambda mode: sandbox._clamp_sandbox_mode_to_floor(mode, floor),
    )


def _record_requests(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Put a recorder in place of the chokepoint; return the keywords each call named."""
    seen: list[dict[str, Any]] = []

    def chokepoint(argv: list[str], **kwargs: Any) -> Any:
        seen.append(kwargs)
        raise _Recorded

    monkeypatch.setattr(git_coord, "sandboxed_spawn_argv", chokepoint)
    monkeypatch.setattr(task_executor, "sandboxed_spawn_argv", chokepoint)
    return seen


_SPAWNS: dict[str, Callable[[Path], Awaitable[Any]]] = {
    "git": lambda folder: git_coord._git(str(folder), "status"),
    "git_effect": lambda folder: git_coord._git_effect(str(folder), "add", "-A"),
    "is_git_repo": lambda folder: git_coord._is_git_repo(str(folder)),
    "run_tests": lambda folder: task_executor.run_tests(["true"], folder),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("spawn", sorted(_SPAWNS))
@pytest.mark.parametrize(
    ("configured", "floor", "named"),
    [
        ("strict", None, {"mode": "strict"}),
        ("cc", None, {"mode": "cc"}),
        ("auto", "strict", {"mode": "strict"}),
        ("standard", "cc", {"mode": "cc"}),
        ("off", "strict", {"mode": "strict"}),
        # ``standard`` is the chokepoint's own default, so it is not named.
        ("standard", None, {}),
        ("auto", None, {}),
        ("off", None, {}),
        ("strict", "standard", {"mode": "strict"}),
    ],
)
async def test_a_task_runner_spawn_asks_for_the_operators_tier(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    spawn: str,
    configured: str,
    floor: str | None,
    named: dict[str, str],
) -> None:
    _set_tier(monkeypatch, configured, floor)
    seen = _record_requests(monkeypatch)

    with pytest.raises(_Recorded):
        await _SPAWNS[spawn](tmp_path)

    assert seen == [named]


@pytest.mark.asyncio
@pytest.mark.parametrize("spawn", sorted(_SPAWNS))
@pytest.mark.parametrize("configured", ["standard", "auto", "off"])
async def test_a_narrow_prepare_double_still_works_below_strict(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, spawn: str, configured: str
) -> None:
    """Many tests replace the chokepoint with ``(argv, *, env)``: it takes no ``mode``."""
    _set_tier(monkeypatch, configured)

    def narrow(argv: list[str], *, env: dict[str, str] | None = None) -> Any:
        raise _Recorded

    monkeypatch.setattr(git_coord, "sandboxed_spawn_argv", narrow)
    monkeypatch.setattr(task_executor, "sandboxed_spawn_argv", narrow)

    with pytest.raises(_Recorded):
        await _SPAWNS[spawn](tmp_path)


# --- What a stricter tier takes from these spawns, read from the sandbox's own plan ---

_POSIX_ONLY = pytest.mark.skipif(sys.platform == "win32", reason="POSIX sandbox planners only")

#: ``$HOME``-relative. Everything ``strict`` closes that ``standard`` leaves open.
_STRICT_HIDES_DIRS = {".aws", ".config/gh", ".kube", ".midway"}
_CC_HIDES_DIRS = {".aws", ".kube", ".midway"}
_HIDES_FILES = {
    ".npmrc",
    ".pypirc",
    ".netrc",
    ".git-credentials",
    # ``standard`` already hides the data home's ``.env`` as a folder entry; the
    # stricter tiers list it once more, as a file.
    ".kiro/crew/.env",
    ".kirocrew/.env",
}
_SEALS_READ_ONLY = {
    ".gitconfig",
    ".config/git/config",
    ".config/git/attributes",
    ".bashrc",
    ".profile",
    ".zshrc",
}
#: Names git reads its identity and its own files through; no tier may scrub one.
_GIT_READS_ENV = ("HOME", "PATH", "USER", "EMAIL", "XDG_CONFIG_HOME", "GIT_AUTHOR_NAME")


@pytest.fixture(autouse=True)
def _no_host_ssh_probe(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """A namespace plan asks the host's ``ssh -V``; the answer moves no mask or seal."""
    import kiro_crew.sandbox as sandbox

    _floor_monkeypatch.setattr(sandbox, "_ssh_supports_accept_new", lambda: True)


@pytest.fixture
def operator_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A home that holds every file a stricter tier closes, plus git's identity config."""
    home = Path(os.path.realpath(tmp_path)) / "home"
    for folder in (*_STRICT_HIDES_DIRS, ".ssh", ".config/git", ".kiro/crew", ".kirocrew"):
        (home / folder).mkdir(parents=True, exist_ok=True)
    for name in (*_HIDES_FILES, *_SEALS_READ_ONLY, ".ssh/id_ed25519"):
        (home / name).write_text("# placeholder\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    # A variable of the host that moves a credential store or a start file out of the
    # home (``KUBECONFIG``, ``ZDOTDIR``) would add that host's own path to the plan.
    from kiro_crew.sandbox_moved_stores import _MOVED_STORE_VARS

    moved = {name for _entry, name, _leaf, _is_file in _MOVED_STORE_VARS}
    for name in sorted((moved - {"XDG_CONFIG_HOME"}) | {"ZDOTDIR", "XDG_CONFIG_DIRS"}):
        monkeypatch.delenv(name, raising=False)
    return home


def _git_write_paths(root: Path) -> list[str]:
    """A repository with a run worktree: every folder a step's git writes into."""
    repo = root / "shop"
    worktree = Path(git_coord._worktree_dir(str(repo), "run-1"))
    identity = ("-c", "user.name=runner", "-c", "user.email=runner@example.invalid")
    repo.mkdir()
    for args in (
        ("init", "-q", "-b", "main"),
        ("commit", "-q", "--allow-empty", "-m", "initial"),
        ("worktree", "add", "-q", str(worktree), "-b", git_coord._branch_name("run-1")),
    ):
        subprocess.run(
            ["git", *identity, *args],
            cwd=repo,
            check=True,
            capture_output=True,
            timeout=FALLBACK_TIMEOUT_SECS,  # flake-ok: backstop for a hung binary
        )
    admin = repo / ".git" / "worktrees" / worktree.name
    assert admin.is_dir() and (worktree / ".git").is_file()
    return [
        str(path)
        for path in (
            repo,
            repo / ".git",
            repo / ".git" / "objects",
            repo / ".git" / "refs",
            admin,
            worktree,
            worktree / ".git",
        )
    ]


def _closed(plan: Any) -> dict[str, set[str]]:
    """Every path *plan* hides or makes read-only, by how."""
    return {
        "hidden": {mask.path for mask in plan.masks} | ({plan.ssh_dir} if plan.hide_ssh else set()),
        "hidden_files": set(plan.files),
        "read_only": {*plan.readonly, *plan.operator_readonly},
    }


def _reaches(closed: set[str], path: str) -> list[str]:
    """The closed entries that are *path*, hold it, or sit inside it."""
    return sorted(
        entry
        for entry in closed
        if entry == path or path.startswith(entry + os.sep) or entry.startswith(path + os.sep)
    )


@_POSIX_ONLY
@requires_git
@pytest.mark.parametrize("backend", ["namespace", "seatbelt"])
@pytest.mark.parametrize(
    ("tier", "hides_dirs", "hides_ssh"),
    [("strict", _STRICT_HIDES_DIRS, True), ("cc", _CC_HIDES_DIRS, False)],
)
def test_a_stricter_tier_closes_only_the_named_paths_and_none_git_writes(
    operator_home: Path,
    tmp_path: Path,
    backend: str,
    tier: str,
    hides_dirs: set[str],
    hides_ssh: bool,
) -> None:
    """The plan for one of these spawns at ``standard`` and at the stricter tier.

    The chokepoint names no folder for them (the spawn gets its ``cwd`` afterwards), so
    one plan covers every run. The sandbox closes paths and leaves the rest as it is:
    what the stricter tier adds is all that changes for git. It must be the credential
    folders and files, ``~/.ssh`` at ``strict``, and a read-only seal on the start files
    and git's global config, never the repository, the run's worktree or anything in
    them, and git must still read its identity.
    """
    import kiro_crew.sandbox as sandbox

    standard = sandbox._spawn_plan(backend, "standard")
    stricter = sandbox._spawn_plan(backend, tier)
    before, after = _closed(standard), _closed(stricter)
    home = str(operator_home)

    def under_home(names: set[str]) -> set[str]:
        return {os.path.join(home, name) for name in names}

    # Nothing standard closes is opened, and nothing it re-opens is taken back.
    for how in before:
        assert before[how] <= after[how], how
    assert set(standard.writable) <= set(stricter.writable)
    assert set(standard.windows) <= set(stricter.windows)
    assert (standard.refusals, stricter.refusals) == ((), ())

    assert after["hidden"] - before["hidden"] == under_home(
        hides_dirs | ({".ssh"} if hides_ssh else set())
    )
    assert after["hidden_files"] - before["hidden_files"] == under_home(_HIDES_FILES)
    assert after["read_only"] - before["read_only"] == under_home(_SEALS_READ_ONLY)

    # Git's identity is sealed read-only, not hidden: a commit still reads it.
    everything_hidden = after["hidden"] | after["hidden_files"]
    for name in (".gitconfig", ".config/git/config"):
        assert not _reaches(everything_hidden, os.path.join(home, name)), name
    added_scrub = set(stricter.env_scrub_prefixes) - set(standard.env_scrub_prefixes)
    assert not [n for n in _GIT_READS_ENV if any(n.startswith(p) for p in added_scrub)]

    # The folders add, commit, worktree add, reset and revert write into stay open.
    all_closed = set().union(*after.values())
    for path in _git_write_paths(Path(os.path.realpath(tmp_path))):
        assert not _reaches(all_closed, path), path


@_POSIX_ONLY
@pytest.mark.parametrize("backend", ["namespace", "seatbelt"])
@pytest.mark.parametrize(("tier", "hidden"), [("standard", False), ("cc", True), ("strict", True)])
def test_a_stricter_tier_hides_a_kubeconfig_inside_the_run_folder(
    operator_home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    backend: str,
    tier: str,
    hidden: bool,
) -> None:
    """A choice these spawns make by asking for the tier and nothing else.

    When the gateway's own ``KUBECONFIG`` names a file, the tiers that hide ``~/.kube``
    hide that file too, wherever it sits. The chokepoint names no project folder for
    these spawns, so that holds for a file inside the run's folder as well: a test
    command there cannot read it at ``strict`` or ``cc``. ``standard`` hides no
    kubeconfig, as on main.
    """
    import kiro_crew.sandbox as sandbox

    run_folder = Path(os.path.realpath(tmp_path)) / "run-folder"
    run_folder.mkdir()
    store = run_folder / "kubeconfig"
    store.write_text("apiVersion: v1\n", encoding="utf-8")
    monkeypatch.setenv("KUBECONFIG", str(store))

    plan = sandbox._spawn_plan(backend, tier)

    everything_closed = set().union(*_closed(plan).values())
    assert _reaches(everything_closed, str(run_folder)) == ([str(store)] if hidden else [])
    assert (str(store) in plan.files) is hidden
