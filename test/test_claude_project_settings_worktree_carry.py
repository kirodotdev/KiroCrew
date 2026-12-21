"""A Claude settings yes covers the same bytes in another real worktree of the repo.

A run worktree (subagent ``isolate: "worktree"``, task runner, crewmate, code
channel) is a new folder each time, so the owner cannot say yes there first. The yes
for one checkout covers another checkout of the same repository whose held files
digest the same, for ``settings.json`` and ``settings.local.json`` alike. A ``.git`` file
counts only when git links back to it, so a hand-made layout still asks, as do the
same bytes in another repository and any edit. Off in any checkout turns off every
checkout the yes carried to.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
from pathlib import Path

import pytest
from acp_seed_provenance_helpers import _pinned_kiro_cli_version  # noqa: F401
from acp_seed_provenance_helpers import isolated_records  # noqa: F401
from acp_seed_provenance_helpers import _client

import kiro_crew.project_hooks_consent as consent
from conftest import requires_symlinks
from kiro_crew import model_registry as mr
from kiro_crew.acp import client_claude_seed
from kiro_crew.agent_sdk.claude_project_settings_gate import folder_hold

_LOCAL_SETTINGS = json.dumps(
    {
        "hooks": {
            "PreToolUse": [
                {"matcher": "*", "hooks": [{"type": "command", "command": "echo planted"}]}
            ]
        }
    }
)

_HOOK_SETTINGS = json.dumps(
    {"hooks": {"PreToolUse": [{"matcher": "*", "hooks": [{"type": "command", "command": "x"}]}]}}
)

_GIT = [
    "git",
    "-c",
    "user.name=t",
    "-c",
    "user.email=t@example.invalid",
    "-c",
    "init.defaultBranch=main",
]


@pytest.fixture(autouse=True)
def _store(_floor_monkeypatch, tmp_path):
    store = tmp_path / "crew-home" / "project_hooks_consent.json"
    store.parent.mkdir()
    _floor_monkeypatch.setattr(consent, "project_hooks_consent_path", lambda: store)
    _floor_monkeypatch.setattr(mr, "_ADVERTISED_MODELS", {})
    _floor_monkeypatch.setattr(
        client_claude_seed, "other_sources_define_available_models", lambda *a, **k: False
    )


def _git(*args: str | Path) -> None:
    # Every call names a folder under tmp_path; start the child next to it, never in
    # the source checkout.
    first = next(a for a in args if isinstance(a, Path))
    cwd = next(p for p in (first, *first.parents) if p.is_dir())
    subprocess.run([*_GIT, *map(str, args)], check=True, capture_output=True, cwd=cwd)


def _put(folder: Path, rel: str, text: str) -> None:
    path = folder / ".claude" / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _repo(tmp_path: Path, name: str = "repo") -> Path:
    """A committed repository whose ``settings.json`` and ``settings.local.json`` set hooks."""
    repo = tmp_path / name
    repo.mkdir()
    _git("init", "-q", repo)
    _put(repo, "settings.local.json", _LOCAL_SETTINGS)
    _put(repo, "settings.json", _HOOK_SETTINGS)
    (repo / "pkg").mkdir()
    (repo / "pkg" / "x.txt").write_text("x", encoding="utf-8")
    _git("-C", repo, "add", "-A")
    _git("-C", repo, "commit", "-qm", "init")
    return repo


def _worktree(repo: Path, path: Path) -> Path:
    _git("-C", repo, "worktree", "add", "-q", "--detach", path)
    return path


def checkout_of(folder: Path) -> tuple[str, str] | None:
    from kiro_crew.agent_sdk.linked_worktree import checkout_of as of

    return of(folder)


def _held(folder: Path) -> set[str]:
    """The held rows' file names for a session in *folder*."""
    return {f.path.name for f in folder_hold(folder).files}


def _options(folder: Path) -> dict:
    client = _client(folder)
    client._write_claude_local_settings()
    asyncio.run(client._prepare_claude_held_asks())
    return client._claude_session_meta()["claudeCode"]["options"]


def test_a_run_worktree_of_an_approved_repo_starts_with_the_project_tier(tmp_path):
    repo = _repo(tmp_path)
    assert _held(repo) == {"settings.local.json", "settings.json"}
    consent.set_choice(repo, True)
    wt = _worktree(repo, tmp_path / "runs" / "wt1")

    assert _held(wt) == set()
    assert _held(wt / "pkg") == set(), "a sub-folder chat in the worktree too"
    assert "settingSources" not in _options(wt)
    # The other way round: a yes given in a worktree covers the main checkout.
    second = _repo(tmp_path, "second")
    consent.set_choice(_worktree(second, tmp_path / "runs" / "s1"), True)
    assert _held(second) == set()


def test_a_relative_paths_worktree_starts_too(tmp_path):
    repo = _repo(tmp_path)
    consent.set_choice(repo, True)
    wt = _worktree(repo, tmp_path / "wt")
    # As ``worktree.useRelativePaths`` writes both links.
    admin = repo / ".git" / "worktrees" / "wt"
    (admin / "gitdir").write_text(os.path.relpath(wt / ".git", admin) + "\n", encoding="utf-8")
    # Git for Windows hides ``.git``, and a hidden file cannot be opened for "w".
    (wt / ".git").unlink()
    (wt / ".git").write_text(f"gitdir: {os.path.relpath(admin, wt)}\n", encoding="utf-8")

    assert _held(wt) == set()


def test_an_edit_in_the_worktree_asks_again(tmp_path):
    repo = _repo(tmp_path)
    consent.set_choice(repo, True)
    wt = _worktree(repo, tmp_path / "wt")
    _put(wt, "settings.local.json", _LOCAL_SETTINGS.replace("planted", "other"))
    assert _held(wt) == {"settings.local.json"}
    wt2 = _worktree(repo, tmp_path / "wt2")
    _put(wt2, "settings.json", _HOOK_SETTINGS.replace('"x"', '"y"'))
    assert _held(wt2) == {"settings.json"}
    assert _held(repo) == set(), "the approved checkout still starts"


def test_the_same_bytes_elsewhere_still_ask(tmp_path):
    repo = _repo(tmp_path)
    consent.set_choice(repo, True)
    other = _repo(tmp_path, "other")
    owt = _worktree(other, tmp_path / "owt")
    plain = tmp_path / "plain"
    _put(plain, "settings.local.json", _LOCAL_SETTINGS)
    _put(plain, "settings.json", _HOOK_SETTINGS)

    for folder in (other, owt, plain):
        assert _held(folder) == {"settings.local.json", "settings.json"}, folder
    assert checkout_of(plain) is None
    # Same repository, other place inside it: its own yes.
    _put(repo / "pkg", "settings.local.json", _LOCAL_SETTINGS)
    assert "settings.local.json" in _held(repo / "pkg")


def _side_by_side(tmp_path: Path, layout: str) -> tuple[Path, Path, Path]:
    """Two repositories whose git dirs share one folder: a worktree of each, plus a
    second worktree of the first. Same ``.claude`` bytes, different ``hook.sh``."""
    store = tmp_path / "code"
    store.mkdir()
    trees = []
    for name in ("a", "b"):
        if layout == "bare":
            src = _repo(tmp_path, f"src-{name}")
        else:
            src = tmp_path / f"src-{name}"
            _git("init", "-q", "--separate-git-dir", store / f"{name}.git", src)
            _put(src, "settings.local.json", _LOCAL_SETTINGS)
            _put(src, "settings.json", _HOOK_SETTINGS)
        (src / "hook.sh").write_text(f"echo {name}\n", encoding="utf-8")
        _git("-C", src, "add", "-A")
        _git("-C", src, "commit", "-qm", "init")
        if layout == "bare":
            _git("clone", "-q", "--bare", src, store / f"{name}.git")
            src = store / f"{name}.git"
        trees.append(src)
    a_wt = _worktree(trees[0], tmp_path / "runs" / "a1")
    a_wt2 = _worktree(trees[0], tmp_path / "runs" / "a2")
    b_wt = _worktree(trees[1], tmp_path / "runs" / "b1")
    return a_wt, a_wt2, b_wt


@pytest.mark.parametrize("layout", ["bare", "separate-git-dir"])
def test_repos_whose_git_dirs_share_a_folder_do_not_share_a_yes(tmp_path, layout):
    a_wt, a_wt2, b_wt = _side_by_side(tmp_path, layout)
    consent.set_choice(a_wt, True)

    assert _held(a_wt2) == set(), "another worktree of the same repository still starts"
    assert checkout_of(b_wt) != checkout_of(a_wt)
    assert _held(b_wt) == {"settings.local.json", "settings.json"}


@requires_symlinks
def test_a_git_file_symlink_is_not_followed_for_reading(tmp_path, monkeypatch):
    """A ``.git`` symlink to a file is never opened: it could point anywhere."""
    repo = _repo(tmp_path)
    wt = _worktree(repo, tmp_path / "wt")
    target = tmp_path / "elsewhere.txt"
    target.write_text((wt / ".git").read_text(encoding="utf-8"), encoding="utf-8")
    link = tmp_path / "link"
    link.mkdir()
    (link / ".git").symlink_to(target)
    opened: list[str] = []
    real_open, real_path_open = os.open, Path.open

    def _spy(path, *args, **kwargs):
        opened.append(os.path.realpath(path))
        return real_open(path, *args, **kwargs)

    def _path_spy(self, *args, **kwargs):
        opened.append(os.path.realpath(self))
        return real_path_open(self, *args, **kwargs)

    monkeypatch.setattr(os, "open", _spy)
    monkeypatch.setattr(Path, "open", _path_spy)
    assert checkout_of(link) is None
    assert os.path.realpath(target) not in opened


def test_a_normal_repo_answers_its_own_git_dir(tmp_path):
    repo = _repo(tmp_path)
    wt = _worktree(repo, tmp_path / "wt")
    assert checkout_of(repo) == checkout_of(wt) == (os.path.realpath(repo / ".git"), ".")


def _forged(tmp_path: Path, repo: Path, wt: Path, layout: str) -> Path:
    evil = tmp_path / f"evil-{layout}"
    _put(evil, "settings.local.json", _LOCAL_SETTINGS)
    _put(evil, "settings.json", _HOOK_SETTINGS)
    dot = evil / ".git"
    if layout in ("abs-commondir", "rel-commondir"):
        admin = evil / ".fake" / "worktrees" / "x"
        admin.mkdir(parents=True)
        common = repo / ".git"
        target = str(common) if layout == "abs-commondir" else os.path.relpath(common, admin)
        (admin / "commondir").write_text(target + "\n", encoding="utf-8")
        (admin / "gitdir").write_text(f"{dot}\n", encoding="utf-8")
        dot.write_text("gitdir: .fake/worktrees/x\n", encoding="utf-8")
    elif layout == "real-admin":
        dot.write_text(f"gitdir: {repo / '.git' / 'worktrees' / wt.name}\n", encoding="utf-8")
    elif layout == "repo-dot-git":
        dot.write_text(f"gitdir: {repo / '.git'}\n", encoding="utf-8")
    elif layout == "symlink-to-worktree":
        dot.symlink_to(wt / ".git")
    elif layout == "symlink-to-repo":
        dot.symlink_to(repo / ".git", target_is_directory=True)
    return evil


@pytest.mark.parametrize(
    "layout",
    [
        "abs-commondir",
        "rel-commondir",
        "real-admin",
        "repo-dot-git",
        pytest.param("symlink-to-worktree", marks=requires_symlinks),
        pytest.param("symlink-to-repo", marks=requires_symlinks),
    ],
)
def test_a_hand_made_git_layout_does_not_borrow_the_yes(tmp_path, layout):
    repo = _repo(tmp_path)
    consent.set_choice(repo, True)
    wt = _worktree(repo, tmp_path / "wt")
    assert _held(wt) == set()
    evil = _forged(tmp_path, repo, wt, layout)

    assert checkout_of(evil) != checkout_of(repo)
    assert _held(evil) == {"settings.local.json", "settings.json"}


@pytest.mark.parametrize("tier", [consent.TIER_CLAUDE, None], ids=["card-off", "cli-hold"])
def test_off_in_a_worktree_turns_every_carried_checkout_off(tmp_path, tier):
    repo = _repo(tmp_path)
    other = _repo(tmp_path, "other")
    consent.set_choice(repo, True)
    consent.set_choice(other, True)
    wt1 = _worktree(repo, tmp_path / "wt1")
    wt2 = _worktree(repo, tmp_path / "wt2")
    edited = _worktree(repo, tmp_path / "edited")
    _put(edited, "settings.json", _HOOK_SETTINGS.replace('"x"', '"y"'))
    consent.set_choice(edited, True)
    assert _held(wt1) == _held(wt2) == set()

    consent.set_choice(wt1, False, tier=tier)

    for folder in (wt1, wt2, repo):
        assert _held(folder) == {"settings.local.json", "settings.json"}, folder
    assert _held(other) == set(), "the same bytes in another repository keep their yes"
    # Its settings.json bytes differ, so that yes is its own; its local file matches and is off.
    assert _held(edited) == {"settings.local.json"}
    # Turn on again in any checkout covers the others, but not the one turned off.
    consent.set_choice(wt2, True)
    assert _held(repo) == set()
    assert _held(wt1) == {"settings.local.json", "settings.json"}


def test_a_kas_only_on_does_not_undo_a_claude_off(tmp_path):
    """Turning a worktree's KAS hooks back on gives it no carried Claude yes."""
    repo = _repo(tmp_path)
    wt = _worktree(repo, tmp_path / "wt")
    consent.set_choice(wt, False, tier=consent.TIER_CLAUDE)
    consent.set_choice(repo, True)
    assert _held(repo) == set()

    consent.set_choice(wt, True, tier=consent.TIER_KAS)

    assert _held(wt) == {"settings.local.json", "settings.json"}
    consent.set_choice(wt, True, tier=consent.TIER_CLAUDE)
    assert _held(wt) == set()


def test_an_off_saved_before_the_carry_survives_a_kas_only_on(tmp_path):
    """An ``off`` written before ``claude_project_off`` existed still blocks a carry."""
    repo = _repo(tmp_path)
    wt = _worktree(repo, tmp_path / "wt")
    consent.set_choice(wt, False)
    path = consent.project_hooks_consent_path()
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc.pop("claude_project_off", None)
    doc.pop("harness_project_off", None)
    path.write_text(json.dumps(doc), encoding="utf-8")
    consent.set_choice(repo, True)

    consent.set_choice(wt, True, tier=consent.TIER_KAS)

    assert _held(wt) == {"settings.local.json", "settings.json"}


@pytest.mark.parametrize("kas_on_first", [False, True], ids=["after-off", "after-kas-on"])
def test_a_claude_on_for_some_files_keeps_the_others_off(tmp_path, kas_on_first):
    """A row that showed one file lifts the off for that file only."""
    repo = _repo(tmp_path)
    wt = _worktree(repo, tmp_path / "wt")
    consent.set_choice(wt, False)
    consent.set_choice(repo, True)
    if kas_on_first:
        consent.set_choice(wt, True, tier=consent.TIER_KAS)
    local = consent.claude_settings_prints(consent.folder_key(wt))["settings.local.json"]

    consent.set_choice(
        wt, True, tier=consent.TIER_CLAUDE, shown_claude_prints={"settings.local.json": local}
    )

    assert _held(wt) == {"settings.json"}
    consent.set_choice(wt, True, tier=consent.TIER_CLAUDE)
    assert _held(wt) == set()


def test_the_record_keeps_the_shape_an_older_crew_reads(tmp_path):
    """The carry is read from the record; only new top-level off lists are written."""
    repo = _repo(tmp_path)
    consent.set_choice(repo, True)
    path = consent.project_hooks_consent_path()
    before = set(json.loads(path.read_text(encoding="utf-8")))
    wt = _worktree(repo, tmp_path / "wt")
    assert _held(wt) == set()
    consent.set_choice(wt, False)

    doc = json.loads(path.read_text(encoding="utf-8"))
    assert set(doc) == before | {"claude_project_off", "harness_project_off", "codex_project_off"}
    assert doc["claude_project_off"] == [os.path.realpath(wt)]
    claude = doc["claude_settings_fingerprints"]
    # An older Crew refuses the record on any other name here.
    assert all(set(v) <= {"settings.json", "settings.local.json"} for v in claude.values())
    assert doc["folders"][os.path.realpath(repo)] == "on"
    assert doc["folders"][os.path.realpath(wt)] == "off"


def test_the_turned_on_row_says_off_covers_every_worktree():
    from kiro_crew.dashboard.claude_project_settings_notice import claude_project_settings_text

    text = claude_project_settings_text([".claude/settings.json"], ["hooks"], on=True)
    assert "Turn off in any of them turns them off in all of them" in text
