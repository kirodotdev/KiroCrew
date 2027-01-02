"""An opencode / MiMo project-config yes covers the same bytes in another real worktree.

A run worktree (subagent ``isolate: "worktree"``, task runner, crewmate, code channel)
is a new folder each time, so the owner cannot say yes there first, and an opencode
repo with a plugin dir would refuse every such run. The yes for one checkout covers
the same bytes at the same place in another checkout of the same repository. A
``.git`` file counts only when git links back to it, so a hand-made layout still
asks, as do the same bytes in another repository and any edit. Off in any checkout
turns off every checkout the yes carried to, and a folder turned off takes no
carried yes until its own.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

import kiro_crew.project_hooks_consent as consent
from conftest import requires_symlinks
from kiro_crew.agent_sdk import project_config_gate as gate
from kiro_crew.atomic_write import rename_with_retry

_GIT = [
    "git",
    "-c",
    "user.name=t",
    "-c",
    "user.email=t@example.invalid",
    "-c",
    "init.defaultBranch=main",
]
_PLUGIN = "export const X = async () => ({})\n"
_MCP = json.dumps({"mcp": {"srv": {"type": "local", "command": ["/bin/echo", "x"]}}})


@pytest.fixture(autouse=True)
def _store(_floor_monkeypatch, tmp_path):
    store = tmp_path / "crew-home" / "project_hooks_consent.json"
    store.parent.mkdir()
    _floor_monkeypatch.setattr(consent, "project_hooks_consent_path", lambda: store)
    return store


def _git(*args: str | Path) -> None:
    # Every call names a folder under tmp_path; start the child next to it, never in
    # the source checkout.
    first = next(a for a in args if isinstance(a, Path))
    cwd = next(p for p in (first, *first.parents) if p.is_dir())
    subprocess.run([*_GIT, *map(str, args)], check=True, capture_output=True, cwd=cwd)


def _put_config(folder: Path, backend: str) -> None:
    proj = ".opencode" if backend == "opencode" else ".mimocode"
    (folder / proj / "plugin").mkdir(parents=True, exist_ok=True)
    (folder / proj / "plugin" / "p.js").write_text(_PLUGIN, encoding="utf-8")
    (folder / f"{backend}.json").write_text(_MCP, encoding="utf-8")


def _repo(tmp_path: Path, name: str = "repo", backend: str = "opencode") -> Path:
    """A committed repository with a plugin dir and an MCP server for *backend*."""
    repo = tmp_path / name
    repo.mkdir()
    _git("init", "-q", repo)
    _put_config(repo, backend)
    (repo / "pkg").mkdir()
    (repo / "pkg" / "x.txt").write_text("x", encoding="utf-8")
    _git("-C", repo, "add", "-A")
    _git("-C", repo, "commit", "-qm", "init")
    return repo


def _worktree(repo: Path, path: Path) -> Path:
    _git("-C", repo, "worktree", "add", "-q", "--detach", path)
    return path


def _approve(folder: Path, backend: str = "opencode") -> None:
    """The dashboard card's Turn on: one backend, the digest the card showed."""
    consent.set_choice(
        folder,
        True,
        tier=consent.TIER_HARNESS,
        backend=backend,
        expect_digest=gate.project_config_digest(str(folder), backend),
    )


def _refused(folder: Path) -> bool:
    """The exact predicate ``OpencodeHarness.resolve_spawn`` refuses a start on."""
    return gate.project_config_requires_consent_to_spawn(str(folder), "opencode")


def _held(folder: Path, backend: str = "opencode") -> bool:
    """Whether the spawn sets ``*_DISABLE_PROJECT_CONFIG`` (plugins and servers off)."""
    return gate.project_config_held(str(folder), backend)


def test_a_run_worktree_of_an_approved_opencode_repo_starts_with_its_plugins(tmp_path):
    repo = _repo(tmp_path)
    wt0 = _worktree(repo, tmp_path / "runs" / "before")
    assert _refused(repo) and _refused(wt0)
    _approve(repo)
    wt = _worktree(repo, tmp_path / "runs" / "wt1")

    assert not _refused(repo) and not _held(repo)
    assert not _refused(wt) and not _held(wt), "a fresh run worktree starts with its plugins"
    assert not _refused(wt0) and not _held(wt0)
    # The other way round: a yes given in a worktree covers the main checkout.
    second = _repo(tmp_path, "second")
    _approve(_worktree(second, tmp_path / "runs" / "s1"))
    assert not _held(second)


def test_the_cli_and_in_process_yes_carry_too(tmp_path):
    repo = _repo(tmp_path)
    consent.set_choice(repo, True)
    assert not _held(_worktree(repo, tmp_path / "wt"))


def test_a_relative_paths_worktree_starts_too(tmp_path):
    repo = _repo(tmp_path)
    _approve(repo)
    wt = _worktree(repo, tmp_path / "wt")
    # As ``worktree.useRelativePaths`` writes both links.
    admin = repo / ".git" / "worktrees" / "wt"
    (admin / "gitdir").write_text(os.path.relpath(wt / ".git", admin) + "\n", encoding="utf-8")
    # Git for Windows hides ``.git``, and a hidden file cannot be opened for "w".
    (wt / ".git").unlink()
    (wt / ".git").write_text(f"gitdir: {os.path.relpath(admin, wt)}\n", encoding="utf-8")
    assert not _held(wt)


def test_an_edited_plugin_in_the_worktree_asks_again(tmp_path):
    repo = _repo(tmp_path)
    _approve(repo)
    wt = _worktree(repo, tmp_path / "wt")
    (wt / ".opencode" / "plugin" / "p.js").write_text(_PLUGIN + "// changed\n", encoding="utf-8")
    assert _refused(wt)
    added = _worktree(repo, tmp_path / "wt2")
    (added / ".opencode" / "plugin" / "q.js").write_text(_PLUGIN, encoding="utf-8")
    assert _refused(added), "a new plugin file asks too"
    assert not _held(repo), "the approved checkout still starts"


def test_the_same_bytes_elsewhere_still_ask(tmp_path):
    repo = _repo(tmp_path)
    _approve(repo)
    other = _repo(tmp_path, "other")
    assert _refused(other), "another repository with the same files"
    assert _refused(_worktree(other, tmp_path / "other-wt"))
    plain = tmp_path / "plain"
    plain.mkdir()
    _put_config(plain, "opencode")
    assert _held(plain), "a folder in no repository"


def test_the_same_bytes_at_another_place_in_the_repo_still_ask(tmp_path):
    repo = tmp_path / "mono"
    repo.mkdir()
    _git("init", "-q", repo)
    for sub in ("a", "b"):
        _put_config(repo / sub, "opencode")
    _git("-C", repo, "add", "-A")
    _git("-C", repo, "commit", "-qm", "init")
    a, b = str(repo / "a"), str(repo / "b")
    assert gate.project_config_digest(a, "opencode") == gate.project_config_digest(b, "opencode")
    _approve(repo / "a")
    wt = _worktree(repo, tmp_path / "wt")
    assert not _held(wt / "a"), "the same place in a worktree carries"
    assert _refused(repo / "b") and _refused(wt / "b"), "another place never borrows it"


@pytest.mark.parametrize("layout", ["bare", "separate-git-dir"])
def test_repos_whose_git_dirs_share_a_folder_do_not_share_a_yes(tmp_path, layout):
    code = tmp_path / "code"
    code.mkdir()
    srcs = [_repo(tmp_path, n) for n in ("a-src", "b-src")]
    commons = []
    for name, src in zip(("a", "b"), srcs):
        if layout == "bare":
            _git("clone", "-q", "--bare", src, code / f"{name}.git")
            commons.append(code / f"{name}.git")
        else:
            work = tmp_path / f"{name}-work"
            _git("init", "-q", "--separate-git-dir", code / name, work)
            _put_config(work, "opencode")
            _git("-C", work, "add", "-A")
            _git("-C", work, "commit", "-qm", "init")
            commons.append(work)
    a1 = _worktree(commons[0], tmp_path / "a1")
    _approve(a1)
    assert not _held(_worktree(commons[0], tmp_path / "a2"))
    assert _refused(_worktree(commons[1], tmp_path / "b1"))


def _forged(tmp_path: Path, repo: Path, wt: Path, layout: str) -> Path:
    evil = tmp_path / f"evil-{layout}"
    evil.mkdir()
    _put_config(evil, "opencode")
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
    wt = _worktree(repo, tmp_path / "wt")
    _approve(repo)
    evil = _forged(tmp_path, repo, wt, layout)
    assert gate.project_config_digest(str(evil), "opencode") == gate.project_config_digest(
        str(repo), "opencode"
    )
    assert _refused(evil)


@pytest.mark.parametrize("tier", [consent.TIER_HARNESS, None], ids=["card-off", "cli-hold"])
def test_off_in_a_worktree_turns_every_carried_checkout_off(tmp_path, tier):
    repo = _repo(tmp_path)
    _approve(repo)
    wt1 = _worktree(repo, tmp_path / "wt1")
    wt2 = _worktree(repo, tmp_path / "wt2")
    other = _repo(tmp_path, "other")
    _approve(other)
    assert not _held(wt1)

    backend = "opencode" if tier else None
    consent.set_choice(wt1, False, tier=tier, backend=backend)

    assert _refused(wt1) and _refused(wt2) and _refused(repo)
    assert not _held(other), "another repository keeps its own yes"
    # A yes in wt2 covers the repo again; wt1, turned off, waits for its own yes.
    _approve(wt2)
    assert not _held(repo)
    assert _refused(wt1)
    _approve(wt1)
    assert not _held(wt1)


def test_off_for_one_backend_keeps_the_other(tmp_path):
    repo = _repo(tmp_path)
    _put_config(repo, "mimocode")
    _git("-C", repo, "add", "-A")
    _git("-C", repo, "commit", "-qm", "mimo")
    consent.set_choice(repo, True)
    wt = _worktree(repo, tmp_path / "wt")
    consent.set_choice(wt, False, tier=consent.TIER_HARNESS, backend="opencode")
    assert _refused(repo) and _refused(wt)
    assert not _held(repo, "mimocode") and not _held(wt, "mimocode")


def test_mimocode_carries_and_turns_off_the_same_way(tmp_path):
    repo = _repo(tmp_path, backend="mimocode")
    wt = _worktree(repo, tmp_path / "wt")
    assert _held(wt, "mimocode")
    _approve(repo, "mimocode")
    assert not _held(wt, "mimocode")
    assert not _held(_worktree(repo, tmp_path / "fresh"), "mimocode")
    (wt / ".mimocode" / "plugin" / "p.js").write_text(_PLUGIN + "// x\n", encoding="utf-8")
    assert _held(wt, "mimocode"), "an edit asks again"
    other = _repo(tmp_path, "other", backend="mimocode")
    assert _held(other, "mimocode")
    consent.set_choice(tmp_path / "fresh", False, tier=consent.TIER_HARNESS, backend="mimocode")
    assert _held(repo, "mimocode")


def test_the_record_keeps_the_shape_an_older_crew_reads(tmp_path, _store):
    repo = _repo(tmp_path)
    _approve(repo)
    wt = _worktree(repo, tmp_path / "wt")
    consent.set_choice(wt, False, tier=consent.TIER_HARNESS, backend="opencode")
    doc = json.loads(_store.read_text(encoding="utf-8"))
    # The existing key keeps ``{folder: {backend: digest}}``; the off list is its own key.
    assert all(isinstance(v, dict) for v in doc.get("harness_project_fingerprints", {}).values())
    assert doc["harness_project_off"] == {consent.folder_key(wt): ["opencode"]}
    _approve(wt)
    doc = json.loads(_store.read_text(encoding="utf-8"))
    assert doc["harness_project_off"] == {}


def test_a_bad_off_entry_makes_the_record_unreadable(tmp_path, _store):
    repo = _repo(tmp_path)
    _approve(repo)
    doc = json.loads(_store.read_text(encoding="utf-8"))
    doc["harness_project_off"] = {str(repo): ["codexx"]}
    _store.write_text(json.dumps(doc), encoding="utf-8")
    assert _held(repo), "an unknown backend in the off list fails closed"


def test_a_cli_hold_with_no_config_now_still_keeps_the_folder_off(tmp_path):
    repo = _repo(tmp_path)
    _approve(repo)
    wt = _worktree(repo, tmp_path / "wt")
    plugin = wt / ".opencode"
    saved = tmp_path / "saved-opencode"
    rename_with_retry(plugin, saved)
    rename_with_retry(wt / "opencode.json", tmp_path / "saved-opencode.json")

    consent.set_choice(wt, False)

    rename_with_retry(saved, plugin)
    rename_with_retry(tmp_path / "saved-opencode.json", wt / "opencode.json")
    assert _refused(wt), "a hold given while the config was absent still holds it"


def test_a_malformed_off_entry_is_unreadable_not_a_crash(tmp_path, _store):
    repo = _repo(tmp_path)
    _approve(repo)
    doc = json.loads(_store.read_text(encoding="utf-8"))
    doc["harness_project_off"] = {str(repo): [{"x": 1}]}
    _store.write_text(json.dumps(doc), encoding="utf-8")
    assert _held(repo)
    with pytest.raises(consent.StoreUnreadable):
        consent.set_choice(repo, False, tier=consent.TIER_HARNESS, backend="opencode")


def test_a_full_off_list_never_drops_an_off_and_never_refuses_one(tmp_path, _store, monkeypatch):
    repo = _repo(tmp_path)
    _approve(repo)
    wt1 = _worktree(repo, tmp_path / "wt1")
    wt2 = _worktree(repo, tmp_path / "wt2")
    monkeypatch.setattr(consent, "_MAX_FOLDERS", 1)
    consent.set_choice(wt1, False, tier=consent.TIER_HARNESS, backend="opencode")
    _approve(wt2)
    assert not _held(wt2)

    consent.set_choice(wt2, False, tier=consent.TIER_HARNESS, backend="opencode")

    assert _refused(wt2), "Turn off always revokes, even with the off list full"
    doc = json.loads(_store.read_text(encoding="utf-8"))
    assert doc["harness_project_off"] == {consent.folder_key(wt1): ["opencode"]}


def test_a_full_off_list_frees_the_marks_of_deleted_folders(tmp_path, _store, monkeypatch):
    repo = _repo(tmp_path)
    _approve(repo)
    gone = _worktree(repo, tmp_path / "gone")
    wt = _worktree(repo, tmp_path / "wt")
    monkeypatch.setattr(consent, "_MAX_FOLDERS", 1)
    gone_key = consent.folder_key(gone)
    consent.set_choice(gone, False, tier=consent.TIER_HARNESS, backend="opencode")
    _git("-C", repo, "worktree", "remove", "--force", gone)

    consent.set_choice(wt, False, tier=consent.TIER_HARNESS, backend="opencode")

    doc = json.loads(_store.read_text(encoding="utf-8"))
    assert doc["harness_project_off"] == {consent.folder_key(wt): ["opencode"]}
    assert gone_key not in doc["harness_project_off"]


@pytest.mark.parametrize("backend", ["opencode", "mimocode"])
def test_the_turn_on_card_names_its_worktree_scope_before_the_yes(tmp_path, backend):
    hold = gate.folder_hold(str(_repo(tmp_path, backend=backend)), backend)
    assert hold is not None
    assert (
        "Turn on to load them from your next session, in this folder and in other "
        "worktrees of this repository with the same files."
    ) in gate.held_notice_text(hold)


def test_the_turned_on_text_says_off_covers_every_worktree(tmp_path):
    repo = _repo(tmp_path)
    hold = gate.folder_hold(str(repo), "opencode")
    assert hold is not None
    assert "Turn off in any of them turns it off in all of them" in gate.held_notice_saved_text(
        hold
    )
