"""The Windows harness mask in a case-sensitive folder holding ``Hooks`` and ``hooks``.

Windows can turn case sensitivity on per folder, and then two entries whose names
fold to one name are two entries. These tests pin that a rule about one of them,
other than a hide rule, does not reach its case sibling: the configured hooks folder,
a Kiro folder, the user folder, the program or a Kiro home a project must not be, a
policy file a write folder must not hold, another harness's state folder and a write
folder ``TEMP`` sits in. A name that folds
to a hidden one stays hidden. The keeper stand-in is ``test_sandbox_windows_mask``'s;
one test runs the launcher itself on a Windows host.
"""

from __future__ import annotations

import os
import subprocess
import sys

import pytest
from test_sandbox_windows_mask import ON_WINDOWS, _keeper, _plan, _run_masked

from kiro_crew import sandbox_windows
from kiro_crew import sandbox_windows_launcher as launcher
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS


@pytest.fixture
def repo(monkeypatch, tmp_path):
    """``home/repo`` holding the distinct folders ``Hooks`` and ``hooks``, with names
    folded as Windows folds them. On Windows ``home/repo`` is made case-sensitive, so
    the file IDs Windows gives the two folders are what tells them apart; elsewhere a
    case-sensitive volume holds them, and only the folding is Windows'. A folder that
    still folds names is skipped."""
    repo = tmp_path / "home" / "repo"
    repo.mkdir(parents=True)
    fsutil = ""
    if sys.platform == "win32":
        made = subprocess.run(
            ["fsutil", "file", "setCaseSensitiveInfo", str(repo), "enable"],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=FALLBACK_TIMEOUT_SECS,
        )
        fsutil = f" (fsutil exit {made.returncode}: {(made.stdout + made.stderr).strip()})"
    (repo / "Hooks").mkdir()
    if (repo / "hooks").exists():
        pytest.skip(f"this folder folds names, so it cannot hold Hooks and hooks apart{fsutil}")
    for name in ("Hooks", "hooks"):
        (repo / name / "lib").mkdir(parents=True, exist_ok=True)
        (repo / name / "guard.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(os.path, "normcase", str.lower)
    return repo


def test_a_project_at_the_hooks_folders_case_sibling_starts(repo, tmp_path) -> None:
    """Only ``Hooks`` is a folder Kiro loads from, so its sibling ``hooks`` is judged
    like any project, while ``Hooks``, a folder in it, and a name that folds to it but
    does not exist yet stay refused."""
    home, data = str(tmp_path / "home"), str(tmp_path / "data")
    rules = {"kiro_cli": [str(repo / "Hooks")]}
    for folder in (repo / "hooks", repo / "hooks" / "lib"):
        assert launcher.project_refusal(str(folder), home, data, **rules) == ""
    for folder in (repo / "Hooks", repo / "Hooks" / "lib", repo / "HOOKS"):
        assert "Kiro" in launcher.project_refusal(str(folder), home, data, **rules)


@pytest.mark.parametrize(
    ("rule", "reason"),
    [
        ("home", "your user folder"),
        ("program", "Kiro Crew program"),
        ("kiro_home", "the Kiro home"),
    ],
)
def test_a_project_at_a_protected_folders_case_sibling_starts(repo, tmp_path, rule, reason) -> None:
    """When ``Hooks`` is the user folder, the program or a Kiro home, a project at its
    sibling ``hooks`` is judged like any project, while ``Hooks`` itself stays refused."""
    home, data = str(tmp_path / "home"), str(tmp_path / "data")
    rules = {}
    if rule == "home":
        home = str(repo / "Hooks")
    else:
        rules[rule] = [str(repo / "Hooks")]
    assert launcher.project_refusal(str(repo / "hooks"), home, data, **rules) == ""
    assert reason in launcher.project_refusal(str(repo / "Hooks"), home, data, **rules)


def _hooks_mask(monkeypatch, tmp_path, repo, project):
    real = os.path.realpath(str(repo / "Hooks"))
    return _keeper(
        monkeypatch,
        tmp_path,
        refuse=set(),
        project=str(project),
        write=[str(project)],
        kiro_cli=[real],
        kiro_hooks=[real],
    )


@pytest.mark.parametrize("project", ["repo", "repo/hooks"])
def test_only_the_configured_hooks_folder_and_not_its_case_sibling_is_read_only(
    monkeypatch, tmp_path, repo, project
) -> None:
    """With ``Hooks`` the configured hooks folder, ``Hooks`` and what is in it keep Low
    out and ``hooks`` is writable, whether the project holds both or is ``hooks``, where
    no write folder holds ``Hooks``."""
    mask, written, _home = _hooks_mask(monkeypatch, tmp_path, repo, tmp_path / "home" / project)
    mask.apply(b"user")
    for name in ("Hooks", "Hooks/lib", "Hooks/guard.json"):
        assert written.wanted.get(f"home/repo/{name}") == launcher.EXPOSE
    for name in ("hooks", "hooks/lib", "hooks/guard.json"):
        assert written.wanted.get(f"home/repo/{name}") == launcher.WRITABLE


@pytest.mark.parametrize("project", ["Hooks", "hooks"])
def test_only_the_write_folder_holding_a_policy_file_is_refused(
    monkeypatch, tmp_path, repo, project
) -> None:
    """A policy file in ``Hooks`` refuses a write folder that holds it, and not one at
    its case sibling ``hooks``."""
    mask, _written, _home = _keeper(
        monkeypatch,
        tmp_path,
        refuse=set(),
        project=str(repo / project),
        write=[str(repo / project)],
        ceiling=[str(repo / "Hooks" / "guard.json")],
    )
    # Whether the file's own name is held is the ceiling tests'; here it is.
    monkeypatch.setattr(launcher.Mask, "_ceiling_held", lambda _mask, _path, leaf=False: True)
    try:
        mask.apply(b"user")
        reason = ""
    except launcher.Refusal as refusal:
        reason = str(refusal)
    assert ("governance policy file" in reason) == (project == "Hooks"), reason
    if project == "hooks":
        assert reason == ""


def test_a_real_masked_session_is_refused_only_for_the_folder_holding_a_policy_file(
    repo, tmp_path
) -> None:
    """The launcher itself, on a Windows host: with a policy file in ``Hooks``, a
    session writing ``hooks`` starts and one writing ``Hooks`` is refused."""
    if not ON_WINDOWS:
        pytest.skip("the launcher runs on Windows only")
    reason = sandbox_windows._host_refusal()
    if reason:
        pytest.skip(f"this host cannot apply the mask: {reason}")
    home = tmp_path / "home"
    (home / ".aws").mkdir()
    (tmp_path / "data").mkdir()
    ran = {}
    for project in ("hooks", "Hooks"):
        folder = str(repo / project)
        plan = _plan(
            tmp_path,
            hide=[str(home / ".aws")],
            write=[folder],
            grant=[str(home)],
            project=folder,
            home=str(home),
            ceiling=[str(repo / "Hooks" / "guard.json")],
        )
        ran[project] = _run_masked(plan, [sys.executable, "-c", "print('started')"], folder)
    assert ran["hooks"][:2] == (0, "started\n"), ran["hooks"]
    code, out, err = ran["Hooks"]
    assert (code, out) == (launcher.EXIT_REFUSED, ""), ran["Hooks"]
    assert "holds a governance policy file" in err, err


def test_a_path_beside_another_harness_s_low_state_folder_is_hidden(
    monkeypatch, tmp_path, repo
) -> None:
    """Another harness's Low state folder ``hooks`` is passed by, and a hidden file in
    its case sibling ``Hooks`` is hidden like any other path."""
    other = [{"env": "KC_OTHER_STATE", "home": ["repo", "hooks"], "leaf": ""}]
    mask, written, _home = _keeper(
        monkeypatch,
        tmp_path,
        refuse=set(),
        hide=[str(repo / "Hooks" / "guard.json"), str(repo / "hooks" / "guard.json")],
        other_state=other,
    )
    low = {str(repo / "hooks"): (*launcher.WRITABLE, 0)}
    monkeypatch.setattr(launcher, "read_label", lambda _advapi32, handle: low.get(handle))
    assert mask.keep() is False
    assert written == ["home/repo/Hooks/guard.json"]


def test_a_temp_folder_beside_a_write_folder_is_not_taken_for_it(
    monkeypatch, tmp_path, repo
) -> None:
    """A ``TEMP`` in the write folder ``hooks`` is the harness's own, and one in its case
    sibling ``Hooks`` is not, so the child gets a folder of its own."""
    mask, _written, _home = _keeper(
        monkeypatch, tmp_path, refuse=set(), write=[str(repo / "hooks")]
    )
    assert launcher._own_temp(mask, {"TEMP": str(repo / "hooks" / "lib")}) is None
    monkeypatch.setattr(launcher.tempfile, "mkdtemp", lambda prefix: str(tmp_path / f"{prefix}x"))
    assert launcher._own_temp(mask, {"TEMP": str(repo / "Hooks" / "lib")}) == str(
        tmp_path / "kirocrew-mask-x"
    )
