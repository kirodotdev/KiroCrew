"""The Windows harness mask in a case-sensitive folder holding ``Hooks`` and ``hooks``.

Windows can turn case sensitivity on per folder, and then two entries whose names
fold to one name are two entries. These tests pin that a rule about one of them,
other than a hide rule, does not reach its case sibling: the configured hooks folder,
a Kiro folder, the user folder, the program or a Kiro home a project must not be, a
policy file a write folder must not hold, another harness's state folder, a write
folder ``TEMP`` sits in, a file a plan exposes, a policy file the account may only read
and a hidden path a link leads to. A name that folds
to a hidden one stays hidden. The keeper stand-in is ``test_sandbox_windows_mask``'s;
two tests run the launcher itself on a Windows host.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest
from test_sandbox_windows_mask import ON_WINDOWS, _keeper, _plan, _run_masked

from kiro_crew import sandbox_windows
from kiro_crew import sandbox_windows_launcher as launcher
from kiro_crew.atomic_write import rename_with_retry
from kiro_crew.testing.links import make_dir_link
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS


def _missing_capability(reason):
    if sys.platform == "win32" and os.environ.get("GITHUB_ACTIONS") == "true":
        pytest.fail(reason)
    pytest.skip(reason)


def _require_launcher():
    if not ON_WINDOWS:
        pytest.skip("the launcher runs on Windows only")
    reason = sandbox_windows._host_refusal()
    if reason:
        _missing_capability(f"this host cannot apply the mask: {reason}")


@pytest.fixture
def repo(monkeypatch, tmp_path):
    """``home/repo`` holding the distinct folders ``Hooks`` and ``hooks``, with names
    folded as Windows folds them. On Windows ``home/repo`` is made case-sensitive, so
    the file IDs Windows gives the two folders are what tells them apart; elsewhere a
    case-sensitive volume holds them, and only the folding is Windows'. A folder that
    still folds names fails on a GitHub Windows runner and skips elsewhere."""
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
        reason = f"this folder folds names, so it cannot hold Hooks and hooks apart{fsutil}"
        _missing_capability(reason)
    for name in ("Hooks", "hooks"):
        (repo / name / "lib").mkdir(parents=True, exist_ok=True)
        (repo / name / "guard.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(os.path, "normcase", str.lower)
    return repo


@pytest.mark.skipif(not ON_WINDOWS, reason="checks Windows file IDs")
def test_windows_distinguishes_the_two_file_names(repo) -> None:
    upper, lower = repo / "Key.json", repo / "key.json"
    upper.touch()
    lower.touch()
    assert upper.stat().st_ino != lower.stat().st_ino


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
    _require_launcher()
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


@pytest.mark.parametrize("plan", ["own", "another"])
@pytest.mark.parametrize(
    "exposed",
    [
        "Hooks/guard.json",
        "hooks/guard.json",
        "HOOKS/guard.json",
        "Key.json",
        "key.json",
        "KEY.json",
    ],
)
def test_only_the_exposed_file_and_not_its_case_sibling_is_exposed(
    monkeypatch, tmp_path, repo, plan, exposed
) -> None:
    """In a hidden folder, this harness's plan or another live one exposes one file. That
    file is exposed and every file whose name only folds to it stays hidden, also when
    the exposed file (``HOOKS/guard.json``, ``KEY.json``) does not exist."""
    for name in ("Key.json", "key.json"):
        (repo / name).write_text("{}", encoding="utf-8")
    files = [str(repo / exposed)]
    mask, written, _home = _keeper(
        monkeypatch,
        tmp_path,
        refuse=set(),
        hide=[str(repo)],
        expose=files if plan == "own" else [],
    )
    if plan == "another":
        run = tmp_path / "data" / "run"
        run.mkdir(parents=True)
        (run / f"{launcher.PLAN_PREFIX}9_b{launcher.PLAN_SUFFIX}").write_text(
            json.dumps({"expose": files}), encoding="utf-8"
        )
    assert mask.keep() is False
    for name in ("Hooks/guard.json", "hooks/guard.json", "Key.json", "key.json"):
        wanted = launcher.EXPOSE if name == exposed else launcher.HIDE
        assert written.wanted[f"home/repo/{name}"] == wanted, name


def test_an_exposed_file_named_in_another_case_stays_exposed(monkeypatch, tmp_path) -> None:
    """In an ordinary folder two names that fold to one name are one file, so a plan may
    spell it either way. Elsewhere than on Windows a second link makes it one file."""
    folder = tmp_path / "home" / "hidden"
    folder.mkdir(parents=True)
    (folder / "key.json").write_text("{}", encoding="utf-8")
    if not (folder / "KEY.json").exists():
        os.link(folder / "key.json", folder / "KEY.json")
    monkeypatch.setattr(os.path, "normcase", str.lower)
    mask, written, _home = _keeper(
        monkeypatch,
        tmp_path,
        refuse=set(),
        hide=[str(folder)],
        expose=[str(folder / "KEY.json")],
    )
    assert mask.keep() is False
    assert written.wanted["home/hidden/key.json"] == launcher.EXPOSE


@pytest.mark.parametrize("policy", ["Key.json", "key.json", "KEY.json"])
def test_only_the_policy_file_and_not_its_case_sibling_may_stay_unlabelled(
    monkeypatch, tmp_path, repo, policy
) -> None:
    """A hidden file this account may not relabel is accepted only when it is the policy
    file itself. Its case sibling refuses the start and stops the harness, also when the
    policy file (``KEY.json``) does not exist."""
    (repo / "key.json").write_text("{}", encoding="utf-8")
    (repo / "Key.json").write_text("{}", encoding="utf-8")
    mask, _written, _home = _keeper(
        monkeypatch,
        tmp_path,
        refuse={"key.json"},
        hide=[str(repo / "key.json")],
        ceiling=[str(repo / policy)],
    )
    mask._kernel32 = SimpleNamespace(Sleep=lambda _ms: None)
    # Whether the file's own name is held is the ceiling tests'; here it is.
    monkeypatch.setattr(launcher.Mask, "_ceiling_held", lambda _mask, _path, leaf=False: True)
    if policy == "key.json":
        mask.apply(b"user")
    else:
        with pytest.raises(launcher.Refusal, match=r"1 hidden path\(s\) could not be protected"):
            mask.apply(b"user")
    stopped = [mask.keep() for _ in range(launcher.KEEP_FAILURE_TICKS)]
    assert stopped[-1] is (policy != "key.json")


@pytest.mark.parametrize("hidden", ["Hooks", "hooks", "HOOKS"])
def test_a_link_to_a_hidden_folders_case_sibling_leads_off_the_mask(
    monkeypatch, tmp_path, repo, hidden
) -> None:
    """A link in a hidden folder may lead to ``hooks`` only while ``hooks`` is hidden, not
    while a folder whose name folds to it is, also when that one (``HOOKS``) is absent."""
    folder = tmp_path / "home" / "hidden"
    folder.mkdir()
    make_dir_link(folder / "link", repo / "hooks")
    mask, _written, _home = _keeper(
        monkeypatch, tmp_path, refuse=set(), hide=[str(folder), str(repo / hidden)]
    )
    if hidden == "hooks":
        mask.apply(b"user")
    else:
        with pytest.raises(launcher.Refusal, match="a link to a place the mask does not cover"):
            mask.apply(b"user")


@pytest.mark.parametrize("project", ["repo", "other"])
@pytest.mark.parametrize("hooks", ["hooks", "HOOKS"])
def test_a_hooks_folder_beside_a_hidden_path_is_read_only(
    monkeypatch, tmp_path, repo, hooks, project
) -> None:
    """With ``Hooks`` hidden, a configured hooks folder at its case sibling keeps Low out,
    whether a write folder holds it or not, and one that is absent (``HOOKS``) is made."""
    (tmp_path / "home" / "other").mkdir()
    write = str(tmp_path / "home" / project)
    mask, written, _home = _keeper(
        monkeypatch,
        tmp_path,
        refuse=set(),
        hide=[str(repo / "Hooks")],
        project=write,
        write=[write],
        kiro_cli=[str(repo / hooks)],
        kiro_hooks=[str(repo / hooks)],
    )
    mask.apply(b"user")
    assert written.wanted.get(f"home/repo/{hooks}") == launcher.EXPOSE
    assert written.wanted["home/repo/Hooks"] == launcher.HIDE
    assert written.wanted["home/repo/Hooks/guard.json"] == launcher.HIDE


def test_an_absent_kiro_folder_is_created_under_its_own_spelling(monkeypatch, tmp_path, repo):
    folder = repo / "Agents"
    mask, _, _ = _keeper(
        monkeypatch,
        tmp_path,
        refuse=set(),
        write=[str(repo)],
        hide=[str(repo / "agents")],
        kiro_cli=[str(folder)],
    )
    mask._make_kiro_folders()
    assert folder.is_dir()
    assert not (repo / "agents").exists()


def test_kiro_folders_below_a_case_sibling_are_labelled(monkeypatch, tmp_path, repo):
    hooks, agents = (repo / "hooks" / name for name in ("configured", "agents"))
    mask, written, _ = _keeper(
        monkeypatch,
        tmp_path,
        refuse=set(),
        write=[str(repo)],
        project=str(repo),
        hide=[str(repo / "Hooks")],
        kiro_hooks=[str(hooks)],
        kiro_cli=[str(agents)],
    )
    mask.apply(b"user")
    assert "home/repo/hooks" not in written.wanted
    for folder in (hooks, agents):
        assert written.wanted.get(f"home/repo/hooks/{folder.name}") == launcher.EXPOSE


@pytest.mark.parametrize("exposed", ["key.json", "KEY.json"])
def test_a_real_masked_session_reads_only_the_exposed_file(repo, tmp_path, exposed) -> None:
    """The launcher itself, on a Windows host: in a hidden case-sensitive folder the
    harness reads the exposed file and not its case sibling, also when the exposed file
    (``KEY.json``) does not exist."""
    _require_launcher()
    (tmp_path / "data").mkdir()
    project = tmp_path / "home" / "project"
    project.mkdir()
    for name in ("Key.json", "key.json"):
        (repo / name).write_text(name, encoding="utf-8")
    plan = _plan(
        tmp_path,
        hide=[str(repo)],
        expose=[str(repo / exposed)],
        write=[str(project)],
        grant=[str(tmp_path / "home")],
        project=str(project),
    )
    script = (
        "import sys\n"
        "for path in sys.argv[1:]:\n"
        "    try:\n"
        "        print(open(path, encoding='utf-8').read())\n"
        "    except PermissionError:\n"
        "        print('hidden')\n"
    )
    argv = [sys.executable, "-c", script, str(repo / "Key.json"), str(repo / "key.json")]
    ran = _run_masked(plan, argv, str(project))
    expected = "key.json" if exposed == "key.json" else "hidden"
    assert ran[:2] == (0, f"hidden\n{expected}\n"), ran


@pytest.mark.parametrize("inside", [False, True], ids=["entry", "inside"])
def test_unreadable_names_are_not_absent(monkeypatch, tmp_path, inside) -> None:
    upper, lower = (str(tmp_path / name) for name in ("Item", "item"))
    monkeypatch.setattr(os.path, "normcase", str.lower)
    compare = launcher.is_entry if not inside else lambda a, b: launcher.is_inside_entry(a, b, True)
    # Two absent names may be one; an entry its caller has found is not absent.
    assert compare(upper, lower) is inside

    def unreadable(_name):
        raise PermissionError(13, "access denied")

    with monkeypatch.context() as patch:
        patch.setattr(os, "stat", unreadable)
        patch.setattr(os, "lstat", unreadable)
        assert compare(upper, upper)
        assert not compare(upper, lower)


def test_a_file_renamed_while_it_is_labelled_stays_hidden(monkeypatch, tmp_path, repo) -> None:
    """``Key.json`` is renamed after the walk opened it, and the exposed ``key.json`` does
    not exist. The open file is not the exposed one."""
    (repo / "Key.json").write_text("{}", encoding="utf-8")
    mask, written, _home = _keeper(
        monkeypatch, tmp_path, refuse=set(), hide=[str(repo)], expose=[str(repo / "key.json")]
    )
    real = launcher.open_entry

    def open_then_rename(kernel32, path):
        entry = real(kernel32, path)
        if os.path.basename(path) == "Key.json":
            rename_with_retry(path, path + ".old")
        return entry

    monkeypatch.setattr(launcher, "open_entry", open_then_rename)
    mask.keep()
    assert written.wanted["home/repo/Key.json"] == launcher.HIDE


def test_a_temp_folder_that_cannot_be_compared_is_not_taken_for_a_write_folder(
    monkeypatch, tmp_path, repo
) -> None:
    mask, _written, _home = _keeper(
        monkeypatch, tmp_path, refuse=set(), write=[str(repo / "hooks")]
    )
    own = str(tmp_path / "own")
    monkeypatch.setattr(launcher.tempfile, "mkdtemp", lambda prefix: own)
    monkeypatch.setattr(launcher, "_same_entry", lambda *args, **kwargs: not args[3])
    assert launcher._own_temp(mask, {"TEMP": str(repo / "Hooks" / "lib")}) == own


def test_inside_compares_each_file_id_once(monkeypatch, tmp_path) -> None:
    upper, lower = (str(tmp_path / name) for name in ("Item", "item"))
    monkeypatch.setattr(os.path, "normcase", str.lower)
    unknown = SimpleNamespace(st_dev=1, st_ino=0)
    known = SimpleNamespace(st_dev=1, st_ino=42)
    replies = iter((unknown, unknown, known))
    with monkeypatch.context() as patch:
        patch.setattr(os, "stat", lambda path: next(replies))
        patch.setattr(os, "lstat", lambda path: known)
        assert not launcher.is_inside_entry(upper, lower, strict=True)
        assert next(replies) is known


def test_an_entry_with_no_file_id_is_matched_by_its_spelling(monkeypatch, repo) -> None:
    """Windows gives Python file ID 0 for an entry it may not open, and two entries with
    ID 0 are not shown to be one."""
    unknown = os.stat_result((0o100644, 0, 0, 1, 0, 0, 0, 0, 0, 0))
    upper, lower = str(repo / "Hooks"), str(repo / "hooks")
    for name in ("stat", "lstat"):
        real = getattr(os, name)

        def answer(path, *args, _real=real, **kwargs):
            return unknown if str(path) in (upper, lower) else _real(path, *args, **kwargs)

        monkeypatch.setattr(os, name, answer)
    assert launcher.is_entry(upper, upper)
    assert not launcher.is_entry(upper, lower)
    assert not launcher.is_inside_entry(upper, lower, strict=True)


def test_a_file_link_is_not_the_named_entry(repo) -> None:
    link, target = repo / "Alias", repo / "alias"
    target.touch()
    try:
        link.symlink_to(target)
    except OSError as exc:
        if getattr(exc, "winerror", None) != 1314:
            raise
        _missing_capability("this account cannot create a file link")
    assert not launcher.is_entry(str(target), str(link))


def test_a_folder_link_is_not_the_named_parent(repo) -> None:
    link, target = repo / "Alias", repo / "alias"
    target.mkdir()
    (target / "item").touch()
    make_dir_link(link, target)
    assert not launcher.is_entry(str(target / "item"), str(link / "item"))


def test_other_state_requires_strict_entry_comparison(monkeypatch, tmp_path, repo) -> None:
    other = [{"env": "KC_OTHER_STATE", "home": ["repo", "hooks"], "leaf": ""}]
    mask, _, _ = _keeper(monkeypatch, tmp_path, refuse=set(), other_state=other)
    monkeypatch.setattr(mask, "_label_of", lambda _folder: (*launcher.WRITABLE, 0))

    def unreadable(_name):
        raise PermissionError(13, "access denied")

    with monkeypatch.context() as patch:
        patch.setattr(os, "stat", unreadable)
        assert not mask._in_other_low_state(str(repo / "Hooks" / "guard.json"))


def test_a_policy_file_refuses_before_another_write_folder_is_labelled(
    monkeypatch, tmp_path, repo
) -> None:
    mask, written, _ = _keeper(
        monkeypatch,
        tmp_path,
        refuse=set(),
        write=[str(repo / "hooks"), str(repo / "Hooks")],
        ceiling=[str(repo / "Hooks" / "guard.json")],
    )
    with pytest.raises(launcher.Refusal, match="holds a governance policy file"):
        mask.apply(b"user")
    assert written == []


def test_the_held_folder_is_checked_before_writing_labels(monkeypatch, tmp_path, repo) -> None:
    mask, written, _ = _keeper(
        monkeypatch, tmp_path, refuse=set(), ceiling=[str(repo / "Hooks" / "guard.json")]
    )
    monkeypatch.setattr(launcher, "final_path", lambda _kernel, _handle: str(repo / "Hooks"))
    with pytest.raises(launcher.Refusal) as refusal:
        mask.label_writable(str(repo / "hooks"))
    assert str(refusal.value) == (
        "a folder the harness writes holds a governance policy file; the harness was not started"
    )
    assert written == []
