"""The Windows harness mask's refusal of the folders Kiro loads hooks, agents and settings from.

Kiro runs the hooks, agent specs and MCP servers it loads from ``~/.kiro`` (or
``KIRO_HOME``) outside the mask, and the Linux and macOS sandbox seal those folders
read-only. These tests pin which folders the plan names, that a project or a folder
the harness writes that is, or sits in, one of them, or is a Kiro home, is refused
before any label is written, that a folder which only holds one of them starts, and
that each of them in such a folder, the configured hooks folder too, is labelled read-only.
The keeper stand-in is ``test_sandbox_windows_mask``'s.
"""

from __future__ import annotations

import os
import shutil
import struct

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
    monkeypatch.setattr(sandbox_windows, "_configured_kiro_hooks_dirs", lambda: [])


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
    # No hooks setting, so no configured hooks folder; a write folder still labels
    # the kiro_cli folders above read-only.
    assert plan["kiro_hooks"] == []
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


def test_an_accepted_configured_hooks_folder_is_refused_like_the_default(
    monkeypatch, tmp_path
) -> None:
    """The configured ``agent.kiro_hooks_dir`` the Linux and macOS plan seal is named
    too, so a project that is, or sits in, it is refused as the default hooks folder is."""
    kiro = tmp_path / "home" / ".kiro"
    configured = tmp_path / "home" / "repo" / "hooks"
    _kiro_resolvers(monkeypatch, kiro)
    monkeypatch.setattr(sandbox_windows, "_configured_kiro_hooks_dirs", lambda: [str(configured)])
    folders = sandbox_windows._kiro_cli_folders()
    assert os.path.realpath(str(configured)) in folders
    rules = {"kiro_cli": folders, "kiro_home": sandbox_windows._kiro_homes()}
    home = str(tmp_path / "home")
    data = str(tmp_path / "data")
    for folder in (configured, configured / "nested"):
        path = os.path.realpath(str(folder))
        assert "is, or is inside, a folder Kiro loads hooks, agents or settings" in (
            launcher.project_refusal(path, home, data, **rules)
        )
    assert launcher.project_refusal(str(configured.parent), home, data, **rules) == ""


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


@pytest.mark.parametrize("which", ["the-project", "a-write-folder"])
def test_a_folder_holding_the_configured_hooks_folder_starts_and_labels_it_read_only(
    monkeypatch, tmp_path, which
) -> None:
    """A project or a folder the harness writes that holds the configured hooks folder
    starts. Everything else in it is labelled writable, and the hooks folder and what is
    in it keep Low out, so the harness can read its hooks and cannot write them."""
    repo, other = tmp_path / "home" / "repo", tmp_path / "home" / "other"
    hooks = repo / "hooks"
    (hooks / "lib").mkdir(parents=True)
    (hooks / "guard.json").write_text("{}", encoding="utf-8")
    (repo / "src").mkdir()
    other.mkdir()
    project, write = (repo, [repo]) if which == "the-project" else (other, [other, repo])
    real = os.path.realpath(str(hooks))
    mask, written, _home = _keeper(
        monkeypatch,
        tmp_path,
        refuse=set(),
        project=str(project),
        write=[str(w) for w in write],
        kiro_cli=[real],
        kiro_hooks=[real],
    )
    mask.apply(b"user")
    for name in ("home/repo/hooks", "home/repo/hooks/lib", "home/repo/hooks/guard.json"):
        assert written.wanted[name] == launcher.EXPOSE
    for name in ("home/repo", "home/repo/src"):
        assert written.wanted[name] == launcher.WRITABLE


def test_a_hook_entry_keeps_what_its_label_already_denies_low(monkeypatch, tmp_path) -> None:
    """Labelling the hooks folder read-only adds no-write-up and never lowers a level or
    drops a rule an entry's own label already has: a hook file Low could not read before
    stays unreadable to it, and one an earlier session left writable is closed."""
    repo, other = tmp_path / "home" / "repo", tmp_path / "home" / "other"
    hooks = repo / "hooks"
    hooks.mkdir(parents=True)
    for name in ("secret.json", "open.json"):
        (hooks / name).write_text("{}", encoding="utf-8")
    other.mkdir()
    real = os.path.realpath(str(hooks))
    mask, written, _home = _keeper(
        monkeypatch,
        tmp_path,
        refuse=set(),
        project=str(other),
        write=[str(other)],
        kiro_cli=[real],
        kiro_hooks=[real],
    )
    shut = launcher.NO_WRITE_UP | launcher.NO_READ_UP
    labels = {"secret.json": (shut, launcher.MEDIUM, 0), "open.json": (*launcher.WRITABLE, 0)}
    monkeypatch.setattr(
        launcher, "read_label", lambda _advapi32, handle: labels.get(os.path.basename(handle))
    )
    mask.apply(b"user")
    assert written.wanted["home/repo/hooks/secret.json"] == (shut, launcher.MEDIUM)
    assert written.wanted["home/repo/hooks/open.json"] == launcher.EXPOSE
    assert written.wanted["home/repo/hooks"] == launcher.EXPOSE
    high = struct.pack("<BB6sI", 1, 1, b"\x00\x00\x00\x00\x00\x10", 0x3000)
    assert launcher.read_only_keeping((0, high, 0)) == (launcher.NO_WRITE_UP, high)


def test_a_hooks_folder_whose_parent_appeared_meanwhile_is_still_made(
    monkeypatch, tmp_path
) -> None:
    """Another process creating a missing parent between the walk and its creation does
    not stop the rest of the folder being made and labelled read-only."""
    repo = tmp_path / "home" / "repo"
    repo.mkdir(parents=True)
    hooks = repo / ".hooks" / "kiro"
    real = os.path.join(os.path.realpath(str(repo)), ".hooks", "kiro")
    mask, written, _home = _keeper(
        monkeypatch,
        tmp_path,
        refuse=set(),
        project=str(repo),
        write=[str(repo)],
        kiro_cli=[real],
        kiro_hooks=[real],
    )
    made = os.mkdir

    def made_by_another_process_first(path, *args, **kwargs):
        made(path, *args, **kwargs)
        raise FileExistsError(17, "exists", path)

    monkeypatch.setattr(launcher.os, "mkdir", made_by_another_process_first)
    mask.apply(b"user")
    assert hooks.is_dir()
    assert written.wanted["home/repo/.hooks/kiro"] == launcher.EXPOSE


def test_a_hook_file_with_a_second_name_keeps_its_label(monkeypatch, tmp_path) -> None:
    """Names of one file share its label, so a hook file that is also a hidden file's
    other name is not relabelled read-only by the project's walk: that would lift the
    hidden name's label until the hide pass ran again."""
    repo = tmp_path / "home" / "repo"
    hooks = repo / "hooks"
    hooks.mkdir(parents=True)
    (hooks / "guard.json").write_text("{}", encoding="utf-8")
    os.link(hooks / "guard.json", tmp_path / "home" / "other-name.json")
    real = os.path.realpath(str(hooks))
    mask, written, _home = _keeper(
        monkeypatch,
        tmp_path,
        refuse=set(),
        project=str(repo),
        write=[str(repo)],
        kiro_cli=[real],
        kiro_hooks=[real],
    )
    mask.apply(b"user")
    assert written.wanted["home/repo/hooks"] == launcher.EXPOSE
    assert "home/repo/hooks/guard.json" not in written.wanted


@pytest.mark.parametrize("where", ["in-the-project", "elsewhere"])
def test_an_absent_hooks_folder_is_made_and_labelled_read_only_before_the_start(
    monkeypatch, tmp_path, where
) -> None:
    """An absent configured hooks folder is created before the labels are written, so
    the harness cannot create it later with its write folder's writable label."""
    repo = tmp_path / "home" / "repo"
    repo.mkdir(parents=True)
    hooks = repo / ".hooks" / "kiro" if where == "in-the-project" else tmp_path / "home" / "h"
    real = os.path.join(os.path.realpath(str(hooks.parent)), hooks.name)
    mask, written, _home = _keeper(
        monkeypatch,
        tmp_path,
        refuse=set(),
        project=str(repo),
        write=[str(repo)],
        kiro_cli=[real],
        kiro_hooks=[real],
    )
    mask.apply(b"user")
    assert hooks.is_dir()
    name = os.path.relpath(str(hooks), str(tmp_path)).replace(os.sep, "/")
    assert written.wanted[name] == launcher.EXPOSE
    assert written.wanted["home/repo"] == launcher.WRITABLE


def test_an_absent_hooks_folder_is_not_made_through_a_link_in_a_missing_parent(
    monkeypatch, tmp_path
) -> None:
    """A missing parent of the configured hooks folder that became a link after the plan
    was written is not followed: nothing is created where it leads, and the session is
    refused, since the folder the project holds was not made."""
    repo, elsewhere = tmp_path / "home" / "repo", tmp_path / "home" / "elsewhere"
    repo.mkdir(parents=True)
    elsewhere.mkdir()
    real = os.path.join(os.path.realpath(str(repo)), "missing", "hooks")
    make_dir_link(repo / "missing", elsewhere)
    mask, _written, _home = _keeper(
        monkeypatch,
        tmp_path,
        refuse=set(),
        project=str(repo),
        write=[str(repo)],
        kiro_cli=[real],
        kiro_hooks=[real],
    )
    with pytest.raises(launcher.Refusal, match="could not be prepared"):
        mask.apply(b"user")
    assert not (elsewhere / "hooks").exists()


def test_a_hooks_folder_outside_the_write_folders_is_labelled_read_only(
    monkeypatch, tmp_path
) -> None:
    """A session in another project still labels the configured hooks folder read-only,
    so hooks an earlier session in the project holding them left writable are not
    writable to this harness. The folder holding it, and a hook file with a second
    name, are left as they are."""
    repo, other = tmp_path / "home" / "repo", tmp_path / "home" / "other"
    hooks = repo / "hooks"
    (hooks / "lib").mkdir(parents=True)
    (hooks / "guard.json").write_text("{}", encoding="utf-8")
    (hooks / "linked.json").write_text("{}", encoding="utf-8")
    os.link(hooks / "linked.json", tmp_path / "home" / "other-name.json")
    other.mkdir()
    real = os.path.realpath(str(hooks))
    mask, written, _home = _keeper(
        monkeypatch,
        tmp_path,
        refuse=set(),
        project=str(other),
        write=[str(other)],
        kiro_cli=[real],
        kiro_hooks=[real],
    )
    mask.apply(b"user")
    for name in ("home/repo/hooks", "home/repo/hooks/lib", "home/repo/hooks/guard.json"):
        assert written.wanted[name] == launcher.EXPOSE
    assert "home/repo" not in written.wanted
    assert "home/repo/hooks/linked.json" not in written.wanted
    assert written.wanted["home/other"] == launcher.WRITABLE


def test_a_project_holding_its_kiro_home_starts_and_labels_its_kiro_folders_read_only(
    monkeypatch, tmp_path
) -> None:
    """With no hooks setting, a repository holding its ``KIRO_HOME`` starts as on main.
    Its hooks, agents and settings folders, with what is in them, keep Low out, so the
    harness can read what Kiro loads and cannot write it; the rest of the repository,
    the Kiro home's other folders included, is labelled writable."""
    repo = tmp_path / "home" / "repo"
    kiro = repo / ".kiro"
    for name in ("hooks", "agents", "settings", "skills"):
        (kiro / name).mkdir(parents=True)
    (kiro / "hooks" / "guard.json").write_text("{}", encoding="utf-8")
    (kiro / "agents" / "dev.json").write_text("{}", encoding="utf-8")
    (kiro / "settings" / "mcp.json").write_text("{}", encoding="utf-8")
    kiro_cli = [os.path.realpath(str(kiro / name)) for name in ("agents", "hooks", "settings")]
    plan = {
        "project": str(repo),
        "write": [str(repo)],
        "kiro_cli": kiro_cli,
        "kiro_hooks": [],
        "kiro_home": [os.path.realpath(str(kiro))],
    }
    mask, written, _home = _keeper(monkeypatch, tmp_path, refuse=set(), **plan)
    mask.apply(b"user")
    for name in ("hooks", "hooks/guard.json", "agents", "agents/dev.json", "settings"):
        assert written.wanted[f"home/repo/.kiro/{name}"] == launcher.EXPOSE
    assert written.wanted["home/repo/.kiro/settings/mcp.json"] == launcher.EXPOSE
    for name in ("home/repo", "home/repo/.kiro", "home/repo/.kiro/skills"):
        assert written.wanted[name] == launcher.WRITABLE


def test_an_absent_kiro_folder_a_write_folder_holds_is_made_and_labelled_read_only(
    monkeypatch, tmp_path
) -> None:
    """A Kiro home in the project with no hooks, agents or settings folder yet gets
    them before the labels are written, so the harness cannot create one later with
    the project's writable label. An absent one no write folder holds is not made."""
    repo = tmp_path / "home" / "repo"
    kiro = repo / ".kiro"
    kiro.mkdir(parents=True)
    outside = tmp_path / "home" / ".kiro"
    kiro_cli = [os.path.realpath(str(kiro / name)) for name in ("agents", "hooks", "settings")]
    plan = {
        "project": str(repo),
        "write": [str(repo)],
        "kiro_cli": [
            *kiro_cli,
            os.path.join(os.path.realpath(str(tmp_path / "home")), ".kiro", "hooks"),
        ],
        "kiro_hooks": [],
        "kiro_home": [os.path.realpath(str(kiro))],
    }
    mask, written, _home = _keeper(monkeypatch, tmp_path, refuse=set(), **plan)
    mask.apply(b"user")
    for name in ("hooks", "agents", "settings"):
        assert (kiro / name).is_dir()
        assert written.wanted[f"home/repo/.kiro/{name}"] == launcher.EXPOSE
    assert written.wanted["home/repo/.kiro"] == launcher.WRITABLE
    assert not outside.exists()


def _project_kiro_plan(tmp_path) -> tuple[dict, object]:
    """A plan whose project holds its Kiro home, and the home's path."""
    repo = tmp_path / "home" / "repo"
    kiro = repo / ".kiro"
    kiro.mkdir(parents=True)
    names = ("agents", "hooks", "settings")
    plan = {
        "project": str(repo),
        "write": [str(repo)],
        "kiro_cli": [os.path.realpath(str(kiro / name)) for name in names],
        "kiro_hooks": [],
        "kiro_home": [os.path.realpath(str(kiro))],
    }
    return plan, kiro


@pytest.mark.parametrize("fails", ["raises", "returns"])
def test_a_kiro_folder_a_write_folder_holds_that_cannot_be_made_refuses_the_session(
    monkeypatch, tmp_path, fails
) -> None:
    """When an absent Kiro folder in the project cannot be made, by an error or by a
    no-follow check that stops before making it, the session is refused before any
    label is written: the harness could otherwise create it with the project's
    writable label."""
    plan, kiro = _project_kiro_plan(tmp_path)
    mask, written, _home = _keeper(monkeypatch, tmp_path, refuse=set(), **plan)
    real_make = launcher.Mask._make_folder

    def make_folder(self, path):
        if os.path.basename(path) != "settings":
            return real_make(self, path)
        if fails == "raises":
            raise OSError(32, "sharing violation")
        return None

    monkeypatch.setattr(launcher.Mask, "_make_folder", make_folder)
    with pytest.raises(launcher.Refusal, match="could not be prepared"):
        mask.apply(b"user")
    assert not (kiro / "settings").exists()
    assert written == []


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


def test_the_plan_names_the_configured_hooks_folder(monkeypatch, tmp_path) -> None:
    """``kiro_hooks`` carries the configured hooks folder the reader validated, and
    ``kiro_cli`` names it too, links resolved."""
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    monkeypatch.setattr(sandbox_windows, "_ensure_run_dir", lambda: str(run_dir))
    monkeypatch.setattr(sandbox_windows, "config_dir", lambda: tmp_path / "data")
    _kiro_resolvers(monkeypatch, tmp_path / "home" / ".kiro")
    configured = str(tmp_path / "repo" / "hooks")
    monkeypatch.setattr(sandbox_windows, "_configured_kiro_hooks_dirs", lambda: [configured])
    _argv, plan_path = sandbox_windows.mask_argv(
        ["codex"], mode="auto", hidden=[str(tmp_path / ".aws")], state=()
    )
    plan = launcher.load_plan(plan_path)
    assert plan["kiro_hooks"] == [configured]
    assert os.path.realpath(configured) in plan["kiro_cli"]


def test_the_plan_reads_the_hooks_setting_once(monkeypatch, tmp_path) -> None:
    """A setting changed while the plan is built cannot refuse one setting's folder in
    ``kiro_cli`` and label another's read-only in ``kiro_hooks``."""
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    monkeypatch.setattr(sandbox_windows, "_ensure_run_dir", lambda: str(run_dir))
    monkeypatch.setattr(sandbox_windows, "config_dir", lambda: tmp_path / "data")
    _kiro_resolvers(monkeypatch, tmp_path / "home" / ".kiro")
    settings = iter([str(tmp_path / "first" / "hooks"), str(tmp_path / "second" / "hooks")])
    monkeypatch.setattr(sandbox_windows, "_configured_kiro_hooks_dirs", lambda: [next(settings)])
    _argv, plan_path = sandbox_windows.mask_argv(
        ["codex"], mode="auto", hidden=[str(tmp_path / ".aws")], state=()
    )
    plan = launcher.load_plan(plan_path)
    first = str(tmp_path / "first" / "hooks")
    assert plan["kiro_hooks"] == [first]
    assert os.path.realpath(first) in plan["kiro_cli"]
    assert not any("second" in path for path in plan["kiro_cli"])


def test_the_plan_does_not_resolve_the_validated_hooks_folder_again(monkeypatch, tmp_path) -> None:
    """A junction in the setting retargeted after the reader validated the folder does
    not move ``kiro_hooks``: the create and label passes get the validated folder."""
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    monkeypatch.setattr(sandbox_windows, "_ensure_run_dir", lambda: str(run_dir))
    monkeypatch.setattr(sandbox_windows, "config_dir", lambda: tmp_path / "data")
    _kiro_resolvers(monkeypatch, tmp_path / "home" / ".kiro")
    validated = tmp_path / "repo" / "hooks"
    validated.mkdir(parents=True)
    unrelated = tmp_path / "unrelated"
    unrelated.mkdir()
    written = tmp_path / "hooks-link"
    make_dir_link(written, validated)

    def validated_then_retargeted() -> list[str]:
        # A junction is removed as a folder, a symbolic link as a file.
        if os.name == "nt":
            os.rmdir(written)
        else:
            os.unlink(written)
        make_dir_link(written, unrelated)
        return [str(written), str(validated)]

    monkeypatch.setattr(sandbox_windows, "_configured_kiro_hooks_dirs", validated_then_retargeted)
    _argv, plan_path = sandbox_windows.mask_argv(
        ["codex"], mode="auto", hidden=[str(tmp_path / ".aws")], state=()
    )
    plan = launcher.load_plan(plan_path)
    assert plan["kiro_hooks"] == [str(validated)]
