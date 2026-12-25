"""The Windows harness mask's refusal of the folders Kiro loads hooks, agents and settings from.

Kiro runs the hooks, agent specs and MCP servers it loads from ``~/.kiro`` (or
``KIRO_HOME``) outside the mask, and the Linux and macOS sandbox seal those folders
read-only. These tests pin which folders the plan names, that a project or a folder
the harness writes that is, or sits in, one of them, or is a Kiro home, is refused
before any label is written, and that a folder which only holds one of them starts.
The keeper stand-in is ``test_sandbox_windows_mask``'s.
"""

from __future__ import annotations

import os
import shutil

import pytest
from test_sandbox_windows_mask import _keeper

from kiro_crew import sandbox_windows
from kiro_crew import sandbox_windows_launcher as launcher
from kiro_crew.testing.links import make_dir_link


def _kiro_resolvers(monkeypatch, kiro) -> None:
    """The agents and hooks resolvers, and the default hooks folder, in the Kiro home *kiro*."""
    monkeypatch.setattr(
        sandbox_windows, "_resolved_kiro_agents_targets", lambda: [str(kiro / "agents")]
    )
    monkeypatch.setattr(
        sandbox_windows, "_resolved_kiro_hooks_targets", lambda: [str(kiro / "hooks")]
    )
    monkeypatch.setattr(sandbox_windows, "_default_kiro_hooks_dirs", lambda: [str(kiro / "hooks")])


def test_the_plan_names_the_kiro_cli_folders_the_other_platforms_seal(
    monkeypatch, tmp_path
) -> None:
    """The plan's ``kiro_cli`` folders come from the resolvers the Linux and macOS plan
    seals them with, plus the settings folder in the Kiro home, and its ``kiro_home``
    names the Kiro home the default hooks folder sits in."""
    home = tmp_path / "home"
    kiro = home / ".kiro"
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    monkeypatch.setattr(sandbox_windows, "_ensure_run_dir", lambda: str(run_dir))
    monkeypatch.setattr(sandbox_windows, "config_dir", lambda: tmp_path / "data")
    _kiro_resolvers(monkeypatch, kiro)
    _argv, plan_path = sandbox_windows.mask_argv(
        ["codex"], mode="auto", hidden=[str(tmp_path / ".aws")], state=()
    )
    plan = launcher.load_plan(plan_path)
    folders = [os.path.realpath(str(kiro / name)) for name in ("agents", "hooks", "settings")]
    assert plan["kiro_cli"] == folders
    assert plan["kiro_home"] == [os.path.realpath(str(kiro))]
    rules = {"kiro_cli": plan["kiro_cli"], "kiro_home": plan["kiro_home"]}
    data = str(tmp_path / "data")
    for folder in (home / "work", kiro / "skills"):
        path = os.path.realpath(str(folder))
        assert launcher.project_refusal(path, plan["home"], data, **rules) == ""
    for folder, sentence in ((kiro / "settings", "is, or is inside"), (kiro, "is the Kiro home")):
        path = os.path.realpath(str(folder))
        assert sentence in launcher.project_refusal(path, plan["home"], data, **rules)


def test_with_kiro_home_set_both_homes_folders_are_named(monkeypatch, tmp_path) -> None:
    """With ``KIRO_HOME`` set, the agents resolver names only its agents folder. The
    agents, hooks and settings folders of both homes are named, so the default home's
    agents folder is refused as its hooks and settings are."""
    default = tmp_path / "home" / ".kiro"
    kh = tmp_path / "kh"
    hooks = [str(default / "hooks"), str(kh / "hooks")]
    monkeypatch.setattr(
        sandbox_windows, "_resolved_kiro_agents_targets", lambda: [str(kh / "agents")]
    )
    monkeypatch.setattr(sandbox_windows, "_resolved_kiro_hooks_targets", lambda: list(hooks))
    monkeypatch.setattr(sandbox_windows, "_default_kiro_hooks_dirs", lambda: list(hooks))
    folders = sandbox_windows._kiro_cli_folders()
    for kiro in (default, kh):
        for name in ("agents", "hooks", "settings"):
            assert os.path.realpath(str(kiro / name)) in folders
    homes = sandbox_windows._kiro_homes()
    assert homes == [os.path.realpath(str(default)), os.path.realpath(str(kh))]
    rules = {"kiro_cli": folders, "kiro_home": homes}
    home = str(tmp_path / "home")
    data = str(tmp_path / "data")
    for folder in (default / "agents", kh / "agents" / "nested"):
        path = os.path.realpath(str(folder))
        assert "is, or is inside, a folder Kiro loads hooks, agents or settings" in (
            launcher.project_refusal(path, home, data, **rules)
        )
    skills = os.path.realpath(str(default / "skills"))
    assert launcher.project_refusal(skills, home, data, **rules) == ""


def test_a_folder_that_is_or_sits_in_a_kiro_cli_folder_is_refused(tmp_path) -> None:
    """Kiro runs the hooks, agent specs and MCP servers it loads from these folders
    outside the mask, and the Linux and macOS sandbox seal them read-only. A Low label
    on one would let the masked harness write them, so a folder the harness is given
    that is, or sits in, one of them, or is the Kiro home, is refused; the older
    sentences keep their order."""
    home = str(tmp_path / "home")
    data = str(tmp_path / "elsewhere" / "crew")
    kiro = tmp_path / "home" / ".kiro"
    rules = {
        "kiro_cli": [str(kiro / "hooks"), str(kiro / "agents"), str(kiro / "settings")],
        "kiro_home": [str(kiro)],
    }
    for folder in (*rules["kiro_cli"], kiro / "agents" / "nested"):
        assert "is, or is inside, a folder Kiro loads hooks, agents or settings" in (
            launcher.project_refusal(str(folder), home, data, **rules)
        )
    assert "is the Kiro home" in launcher.project_refusal(str(kiro), home, data, **rules)
    assert "user folder" in launcher.project_refusal(home, home, data, **rules)
    reason = launcher.project_refusal(str(kiro), home, str(kiro / "crew"), **rules)
    assert "the Kiro Crew data folder" in reason
    program = [str(kiro / "hooks")]
    reason = launcher.project_refusal(str(kiro / "hooks"), home, data, program=program, **rules)
    assert "the Kiro Crew program" in reason
    for folder in (kiro / "skills", kiro / "work", kiro / "agents-x"):
        assert launcher.project_refusal(str(folder), home, data, **rules) == ""


def test_a_folder_that_only_holds_a_kiro_folder_starts(tmp_path) -> None:
    """An ordinary repository with its ``KIRO_HOME`` inside it, and a dotfiles folder
    that holds what a link at ``settings`` leads to, are judged like any project: they
    start, while the Kiro home and the folders in it stay refused."""
    home = str(tmp_path / "home")
    data = str(tmp_path / "data")
    repo, dotfiles = tmp_path / "repo", tmp_path / "dotfiles"
    kiro = repo / ".kiro"
    rules = {
        "kiro_cli": [str(kiro / "agents"), str(kiro / "hooks"), str(dotfiles / "kiro-settings")],
        "kiro_home": [str(kiro)],
    }
    for folder in (repo, dotfiles, dotfiles / "other"):
        assert launcher.project_refusal(str(folder), home, data, **rules) == ""
    for folder in (kiro, kiro / "hooks", dotfiles / "kiro-settings" / "sub"):
        assert "Kiro" in launcher.project_refusal(str(folder), home, data, **rules)


def test_a_kiro_folder_link_is_judged_where_it_leads(monkeypatch, tmp_path) -> None:
    """``settings`` and ``KIRO_HOME`` may be links. The plan names where they lead, and
    the launcher judges each folder where it really is, so the folder a link leads to
    is refused and the folder that holds that target or the link starts."""
    home, dotfiles, repo, kiro = (tmp_path / n for n in ("home", "dotfiles", "repo", "kiro"))
    for folder in (dotfiles / "kiro-settings", repo, kiro / "agents", kiro / "hooks"):
        folder.mkdir(parents=True)
    make_dir_link(kiro / "settings", dotfiles / "kiro-settings")
    make_dir_link(repo / "kirolink", kiro)
    _kiro_resolvers(monkeypatch, repo / "kirolink")
    rules = {
        "kiro_cli": sandbox_windows._kiro_cli_folders(),
        "kiro_home": sandbox_windows._kiro_homes(),
    }
    assert os.path.realpath(str(dotfiles / "kiro-settings")) in rules["kiro_cli"]
    assert rules["kiro_home"] == [os.path.realpath(str(kiro))]
    data = str(tmp_path / "data")
    for folder in (repo / "kirolink", repo / "kirolink" / "settings"):
        reason = launcher.project_refusal(os.path.realpath(str(folder)), str(home), data, **rules)
        assert "Kiro" in reason
    for folder in (repo, dotfiles):
        reason = launcher.project_refusal(os.path.realpath(str(folder)), str(home), data, **rules)
        assert reason == ""


def test_a_masked_start_in_a_kiro_cli_folder_writes_no_label(monkeypatch, tmp_path) -> None:
    """The project, however it was set (the picker or ``set_project``), and every state
    folder go through the same check in ``Mask.apply`` before any label is written."""
    agents = tmp_path / "home" / ".kiro" / "agents"
    hooks = tmp_path / "home" / ".kiro" / "hooks"
    kiro_cli = [str(agents), str(hooks)]
    mask, written, _home = _keeper(
        monkeypatch, tmp_path, refuse=set(), project=str(agents), kiro_cli=kiro_cli
    )
    with pytest.raises(launcher.Refusal, match="Kiro loads .*start the session in another folder"):
        mask.apply(b"user")
    assert written == []
    shutil.rmtree(tmp_path / "home")
    recipes = [{"env": "CODEX_HOME", "home": [".codex"], "leaf": ""}]
    mask, written, _home = _keeper(
        monkeypatch, tmp_path, refuse=set(), state=recipes, kiro_cli=kiro_cli
    )
    mask = launcher.Mask(mask._plan, None, None, {"CODEX_HOME": str(hooks / "state")})
    with pytest.raises(launcher.Refusal, match="a folder the harness writes is, or is inside"):
        mask.apply(b"user")
    assert written == [] and not (hooks / "state").exists()


def test_a_masked_start_in_the_kiro_skills_folder_labels_it_writable(monkeypatch, tmp_path) -> None:
    """``~/.kiro/skills`` opened alone is an ordinary project: the masked harness starts
    there and the folder is labelled writable."""
    kiro = tmp_path / "home" / ".kiro"
    skills = kiro / "skills"
    skills.mkdir(parents=True)
    rules = {"kiro_cli": [str(kiro / n) for n in ("agents", "hooks", "settings")]}
    mask, written, _home = _keeper(
        monkeypatch,
        tmp_path,
        refuse=set(),
        project=str(skills),
        write=[str(skills)],
        kiro_home=[str(kiro)],
        **rules,
    )
    mask.apply(b"user")
    assert written.wanted["home/.kiro/skills"] == launcher.WRITABLE
