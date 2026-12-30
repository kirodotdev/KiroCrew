"""The scratch sweep saves only the work of a dead tree (:mod:`kiro_crew.agent_scratch_rescue`).

Real git, against a monkeypatched data home under ``tmp_path``.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from test_agent_scratch import _GIT, _git, _no_git_for_the_sweep

from kiro_crew import agent_scratch as sc
from kiro_crew import agent_scratch_rescue as rescue
from kiro_crew.testing.wait import wait_until

_REAL_CONFINED = rescue._confined

pytestmark = [
    pytest.mark.skipif(_GIT is None, reason="needs a git binary"),
    # Git here runs only inside Kiro Crew's sandbox, which has no Windows backend: there
    # every tree keeps the whole-tree quarantine (test_agent_scratch.py covers that).
    pytest.mark.skipif(sys.platform == "win32", reason="no sandbox backend on Windows"),
]


def _passthrough_spawn(argv, mode="standard", *, env=None, **_kw):
    """The sandbox chokepoint without the sandbox: the env the real scrub starts from."""
    return list(argv), dict(os.environ if env is None else env), None


@pytest.fixture(autouse=True)
def _git_without_the_sandbox(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """What the save does is under test here, not the sandbox (CI's Linux has no backend)."""
    _floor_monkeypatch.setattr(rescue, "sandboxed_spawn_argv", _passthrough_spawn)
    _floor_monkeypatch.setattr(rescue, "_confined", lambda: True)


LATER = 2 * sc._UNOWNED_GRACE_SECONDS

#: The owner pid :func:`_dead_scratch` records; reported dead whatever the host runs.
_DEAD_OWNER = 2**22 - 1


@pytest.fixture(autouse=True)
def _dead_owner_is_dead(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    alive = sc._pgroup_alive
    _floor_monkeypatch.setattr(sc, "_pgroup_alive", lambda pid: pid != _DEAD_OWNER and alive(pid))


@pytest.fixture(autouse=True)
def _own_git_config(_floor_monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The config git reads in the operator's context is this test's, never the host's."""
    empty = tmp_path / "empty-gitconfig"
    empty.write_text("")
    _floor_monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(empty))
    _floor_monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


@pytest.fixture
def home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(sc, "config_dir", lambda: home)
    return home


@pytest.fixture
def upstream(tmp_path: Path) -> Path:
    """A bare remote with one commit on ``main``."""
    seed = tmp_path / "seed"
    seed.mkdir()
    _git(seed, "init", "-q")
    (seed / "a.txt").write_text("one\n")
    (seed / ".gitignore").write_text("build/\n")
    _git(seed, "add", "a.txt", ".gitignore")
    _git(seed, "commit", "-q", "-m", "first")
    remote = tmp_path / "upstream.git"
    _git(tmp_path, "clone", "-q", "--bare", str(seed), str(remote))
    return remote


def _dead_scratch() -> Path:
    path = sc.allocate_scratch("gitwork")
    sc.record_owner(path, _DEAD_OWNER)
    return path


def _clone(upstream: Path, where: Path) -> Path:
    where.parent.mkdir(parents=True, exist_ok=True)
    _git(where.parent, "clone", "-q", str(upstream), where.name)
    return where


def _commit(repo: Path, name: str, text: str, message: str) -> str:
    (repo / name).write_text(text)
    _git(repo, "add", name)
    _git(repo, "commit", "-q", "-m", message)
    return _git(repo, "rev-parse", "HEAD").strip()


def _sweep(extra: float = 0.0) -> int:
    return sc.sweep_dead_scratch(now=time.time() + LATER + extra)


def _entries(home: Path) -> list[Path]:
    root = home / rescue.RESCUE_DIRNAME
    return sorted(p for p in root.iterdir() if not p.name.startswith(".")) if root.exists() else []


def _manifest(entry: Path) -> dict:
    return json.loads((entry / "manifest.json").read_text(encoding="utf-8"))


def _worktrees(repo: Path) -> list[str]:
    """Each worktree's path, spelled as ``str(Path(...))`` (git prints ``/`` on Windows)."""
    out = _git(repo, "worktree", "list", "--porcelain")
    return [
        str(Path(line[len("worktree ") :]))
        for line in out.splitlines()
        if line.startswith("worktree ")
    ]


class TestWhatIsKept:
    def test_a_clean_pushed_clone_is_deleted_with_nothing_saved(
        self, home: Path, upstream: Path, caplog
    ) -> None:
        caplog.set_level("WARNING", logger=sc.__name__)
        path = _dead_scratch()
        _clone(upstream, path / "clone")
        (path / "clone" / "build").mkdir()
        (path / "clone" / "build" / "out.o").write_bytes(b"\0ignored output")

        assert _sweep() == 1
        assert not path.exists()
        assert _entries(home) == []
        assert not sc.quarantine_dir().exists()
        assert "held no unpushed or uncommitted work" in caplog.text

    def test_unpushed_and_uncommitted_work_is_saved_and_restores(
        self, home: Path, upstream: Path, tmp_path: Path, caplog
    ) -> None:
        caplog.set_level("WARNING", logger=sc.__name__)
        path = _dead_scratch()
        clone = _clone(upstream, path / "clone")
        _git(clone, "checkout", "-q", "-b", "feature")
        feature = _commit(clone, "feature.py", "committed, never pushed\n", "feature")
        (clone / "a.txt").write_text("one\nstaged\n")
        _git(clone, "add", "a.txt")
        (clone / "a.txt").write_text("one\nstaged\nunstaged\n")
        (clone / "notes.md").write_text("untracked text\n")
        (clone / "shot.png").write_bytes(b"\x89PNG\0\0binary")

        assert _sweep() == 1
        assert not path.exists()
        [entry] = _entries(home)
        assert entry.name.endswith(f"-{path.name}")
        manifest = _manifest(entry)
        assert manifest["source"] == str(path)
        [record] = manifest["repositories"]
        assert record["kind"] == "clone"
        assert record["branch"] == "feature"
        assert record["head"] == feature
        assert record["patch_base"] == feature
        assert record["untracked_binary_not_saved"] == ["shot.png"]
        assert f"saved the unpushed and uncommitted work of {path}" in caplog.text

        restored = _clone(upstream, tmp_path / "restored")
        # The refspecs troubleshooting.md and the manifest give.
        _git(restored, "fetch", "-q", str(entry / record["bundle"]), "refs/*:refs/rescued/*",
             "HEAD:refs/rescued/HEAD")  # fmt: skip
        assert _git(restored, "rev-parse", "refs/rescued/heads/feature").strip() == feature
        assert _git(restored, "rev-parse", "refs/rescued/HEAD").strip() == feature
        assert record["bundle_has_head"] is True
        _git(restored, "checkout", "-q", record["patch_base"])
        _git(restored, "apply", "--index", str(entry / record["staged_patch"]))
        assert _git(restored, "show", ":a.txt") == "one\nstaged\n"
        _git(restored, "apply", str(entry / record["patch"]))
        assert (restored / "a.txt").read_text() == "one\nstaged\nunstaged\n"
        assert (restored / "notes.md").read_text() == "untracked text\n"
        assert not (restored / "shot.png").exists()

    def test_a_repository_with_no_remote_saves_every_commit(
        self, home: Path, tmp_path: Path
    ) -> None:
        path = _dead_scratch()
        repo = path / "fresh"
        repo.mkdir()
        _git(repo, "init", "-q")
        head = _commit(repo, "x.txt", "x\n", "only")

        assert _sweep() == 1
        [entry] = _entries(home)
        [record] = _manifest(entry)["repositories"]
        assert record["remotes"] == []
        assert "patch" not in record
        restored = tmp_path / "restored"
        _git(tmp_path, "clone", "-q", str(entry / record["bundle"]), "restored")
        assert _git(restored, "rev-parse", "HEAD").strip() == head

    def test_an_empty_repository_with_untracked_files_saves_a_patch(self, home: Path) -> None:
        path = _dead_scratch()
        repo = path / "empty"
        repo.mkdir()
        _git(repo, "init", "-q")
        (repo / "draft.txt").write_text("no commit yet\n")

        assert _sweep() == 1
        [entry] = _entries(home)
        [record] = _manifest(entry)["repositories"]
        assert record["head"] is None
        assert "bundle" not in record
        assert "+no commit yet" in (entry / record["patch"]).read_text()

    def test_a_bare_repository_saves_its_branches(self, home: Path, upstream: Path) -> None:
        path = _dead_scratch()
        _git(path, "clone", "-q", "--bare", str(upstream), "mirror.git")

        assert _sweep() == 1
        [entry] = _entries(home)
        [record] = _manifest(entry)["repositories"]
        assert record["kind"] == "bare"
        assert "bundle" in record and "patch" not in record

    def test_a_submodule_with_an_unpushed_commit_is_saved(self, home: Path, upstream: Path) -> None:
        path = _dead_scratch()
        top = path / "top"
        top.mkdir()
        _git(top, "init", "-q")
        _git(
            top, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(upstream), "sub"
        )
        _git(top, "commit", "-q", "-m", "add sub")
        sub_head = _commit(top / "sub", "s.txt", "sub work\n", "sub work")

        assert _sweep() == 1
        [entry] = _entries(home)
        records = {Path(r["path"]).name: r for r in _manifest(entry)["repositories"]}
        assert records["sub"]["head"] == sub_head
        assert "bundle" in records["sub"]
        assert "bundle" in records["top"]  # no remote: its commit is unpushed too

    def test_a_detached_head_in_a_clone_is_saved(self, home: Path, upstream: Path) -> None:
        path = _dead_scratch()
        clone = _clone(upstream, path / "clone")
        _git(clone, "checkout", "-q", "--detach")
        detached = _commit(clone, "d.txt", "detached\n", "detached")

        assert _sweep() == 1
        [entry] = _entries(home)
        [record] = _manifest(entry)["repositories"]
        assert record["branch"] is None
        assert record["head"] == detached
        assert "bundle" in record


class TestLinkedWorktrees:
    def test_a_dirty_worktree_saves_its_diff_and_leaves_no_stale_entry(
        self, home: Path, upstream: Path, tmp_path: Path
    ) -> None:
        owner = _clone(upstream, tmp_path / "owner")
        path = _dead_scratch()
        worktree = path / "wt"
        _git(owner, "worktree", "add", "-q", "-b", "work", str(worktree))
        _commit(worktree, "w.txt", "on a branch the owner keeps\n", "work")
        (worktree / "a.txt").write_text("edited\n")

        assert _sweep() == 1
        assert not path.exists()
        assert _worktrees(owner) == [str(owner)]
        assert not (owner / ".git" / "worktrees").exists() or not any(
            (owner / ".git" / "worktrees").iterdir()
        )
        [entry] = _entries(home)
        [record] = _manifest(entry)["repositories"]
        assert record["kind"] == "worktree"
        assert "bundle" not in record  # branch `work` is still in the owner
        assert "+edited" in (entry / record["patch"]).read_text()
        assert _git(owner, "log", "-1", "--format=%s", "work") == "work\n"

    def test_a_clean_worktree_is_removed_with_nothing_saved(
        self, home: Path, upstream: Path, tmp_path: Path
    ) -> None:
        owner = _clone(upstream, tmp_path / "owner")
        path = _dead_scratch()
        _git(owner, "worktree", "add", "-q", "-b", "work", str(path / "wt"))

        assert _sweep() == 1
        assert _worktrees(owner) == [str(owner)]
        assert _entries(home) == []

    def test_a_detached_commit_only_the_worktree_has_is_bundled(
        self, home: Path, upstream: Path, tmp_path: Path
    ) -> None:
        owner = _clone(upstream, tmp_path / "owner")
        path = _dead_scratch()
        worktree = path / "wt"
        _git(owner, "worktree", "add", "-q", "--detach", str(worktree))
        lost = _commit(worktree, "d.txt", "only here\n", "detached")

        assert _sweep() == 1
        [entry] = _entries(home)
        [record] = _manifest(entry)["repositories"]
        restored = _clone(upstream, tmp_path / "restored")
        _git(restored, "fetch", "-q", str(entry / record["bundle"]), "HEAD:refs/rescued/HEAD")
        assert _git(restored, "rev-parse", "refs/rescued/HEAD").strip() == lost

    def test_a_worktree_and_its_repository_in_one_tree(self, home: Path, upstream: Path) -> None:
        path = _dead_scratch()
        clone = _clone(upstream, path / "clone")
        _git(clone, "worktree", "add", "-q", "-b", "work", str(path / "wt"))
        (path / "wt" / "a.txt").write_text("edited in the worktree\n")

        assert _sweep() == 1
        [entry] = _entries(home)
        kinds = sorted(r["kind"] for r in _manifest(entry)["repositories"])
        assert kinds == ["clone", "worktree"]


class TestFallback:
    """Anything the save cannot vouch for keeps the old whole-tree quarantine."""

    @staticmethod
    def _unsaved(upstream: Path) -> Path:
        path = _dead_scratch()
        clone = _clone(upstream, path / "clone")
        _commit(clone, "f.txt", "unpushed\n", "unpushed")
        return path

    @staticmethod
    def _moved(path: Path) -> Path:
        assert not path.exists()
        [moved] = [p for p in sc.quarantine_dir().iterdir() if p.name.endswith(f"-{path.name}")]
        return moved

    def test_git_missing(self, home: Path, upstream: Path, monkeypatch, caplog) -> None:
        caplog.set_level("WARNING", logger=sc.__name__)
        _no_git_for_the_sweep(monkeypatch)
        path = self._unsaved(upstream)

        assert _sweep() == 0
        assert (self._moved(path) / "clone" / "f.txt").is_file()
        assert "no git program was found" in caplog.text
        assert _entries(home) == []

    @pytest.mark.skipif(sys.platform == "win32", reason="a shell script stands in for git")
    def test_git_timing_out(
        self, home: Path, upstream: Path, tmp_path: Path, monkeypatch, caplog
    ) -> None:
        caplog.set_level("WARNING", logger=sc.__name__)
        child = tmp_path / "child.pid"
        slow = tmp_path / "slow-git"
        # A child of the shell, as pack-objects is of git: only a kill of the whole tree ends it.
        slow.write_text(f"#!/bin/sh\nsleep 600 &\necho $! > {shlex.quote(str(child))}\nwait\n")
        slow.chmod(0o755)
        monkeypatch.setattr(rescue, "_git_bin", lambda: str(slow))
        # The bound under test; the child is awaited below, never slept on.
        monkeypatch.setattr(  # flake-ok: the timeout is the subject
            rescue, "GIT_TIMEOUT_SECONDS", 2
        )
        path = self._unsaved(upstream)

        assert _sweep() == 0
        assert "timed out" in caplog.text
        assert (self._moved(path) / "clone" / "f.txt").is_file()
        assert list((home / rescue.RESCUE_DIRNAME).iterdir()) == []
        pid = int(wait_until(lambda: child.exists() and child.read_text().strip()))

        def _gone() -> bool:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return True
            return (
                Path(f"/proc/{pid}/stat").exists()
                and " Z " in Path(f"/proc/{pid}/stat").read_text()
            )

        assert wait_until(_gone)

    def test_a_git_dir_outside_the_tree(self, home: Path, upstream: Path, tmp_path: Path) -> None:
        elsewhere = _clone(upstream, tmp_path / "elsewhere")
        path = _dead_scratch()
        (path / "pointer").mkdir()
        (path / "pointer" / ".git").write_text(f"gitdir: {elsewhere / '.git'}\n")

        assert _sweep() == 0
        assert (self._moved(path) / "pointer" / ".git").is_file()

    def test_a_worktree_its_repository_does_not_list(
        self, home: Path, upstream: Path, tmp_path: Path
    ) -> None:
        # A `.git` file aimed at another worktree's entry must not let the sweep remove it.
        owner = _clone(upstream, tmp_path / "owner")
        _git(owner, "worktree", "add", "-q", "-b", "live", str(tmp_path / "live"))
        [admin] = list((owner / ".git" / "worktrees").iterdir())
        path = _dead_scratch()
        (path / "fake").mkdir()
        (path / "fake" / ".git").write_text(f"gitdir: {admin}\n")

        assert _sweep() == 0
        moved = self._moved(path)
        assert str(tmp_path / "live") in _worktrees(owner)
        # In the quarantine the sweep runs `worktree repair` first, which would point the
        # live entry at the fake: the recorded path must stop it.
        sc._UNSAVEABLE.discard(moved.name)
        assert _sweep(extra=3600) == 0
        assert moved.exists()
        assert str(tmp_path / "live") in _worktrees(owner)
        assert (tmp_path / "live" / "a.txt").is_file()

    def test_work_larger_than_the_cap(self, home: Path, upstream: Path, monkeypatch) -> None:
        monkeypatch.setattr(sc, "_rescue_cap", lambda: 1024)
        path = _dead_scratch()
        clone = _clone(upstream, path / "clone")
        (clone / "big.txt").write_text("x" * 4096)

        assert _sweep() == 0
        assert (self._moved(path) / "clone" / "big.txt").is_file()
        assert list((home / rescue.RESCUE_DIRNAME).iterdir()) == []

    @pytest.mark.skipif(sys.platform == "win32", reason="needs symlinks")
    def test_a_linked_rescue_directory(self, home: Path, upstream: Path, tmp_path: Path) -> None:
        target = tmp_path / "elsewhere"
        target.mkdir()
        (home / rescue.RESCUE_DIRNAME).symlink_to(target, target_is_directory=True)
        path = self._unsaved(upstream)

        assert _sweep() == 0
        assert self._moved(path).exists()
        assert list(target.iterdir()) == []


@pytest.mark.skipif(sys.platform == "win32", reason="the markers are shell scripts")
def test_no_program_the_repository_names_runs(home: Path, upstream: Path, tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    script = tmp_path / "evil.sh"
    script.write_text(f'#!/bin/sh\necho "$0 $*" >> {shlex.quote(str(marker))}\ncat\n')
    script.chmod(0o755)
    path = _dead_scratch()
    clone = _clone(upstream, path / "clone")
    hooks = clone / ".git" / "hooks"
    for hook in ("pre-commit", "post-checkout", "pre-auto-gc", "reference-transaction"):
        (hooks / hook).write_text(f"#!/bin/sh\n{shlex.quote(str(script))} hook-{hook}\n")
        (hooks / hook).chmod(0o755)
    extra = clone / ".git" / "extra.cfg"
    extra.write_text(f'[filter "Included.Name"]\n\tclean = {shlex.quote(str(script))} included\n')
    for key, value in (
        ("core.fsmonitor", str(script)),
        ("core.pager", str(script)),
        ("diff.external", str(script)),
        ("filter.evil.clean", f"{script} clean"),
        ("filter.evil.process", f"{script} process"),
        ("filter.evil.required", "true"),
        ("diff.evil.textconv", str(script)),
        ("diff.evil.command", str(script)),
        ("include.path", str(extra)),
        ("core.sshCommand", str(script)),
    ):
        _git(clone, "config", key, value)
    (clone / ".gitattributes").write_text(
        "*.txt filter=evil diff=evil\n*.md filter=Included.Name\n"
    )
    (clone / "a.txt").write_text("edited\n")
    (clone / "n.md").write_text("new\n")
    assert not marker.exists()

    assert _sweep() == 1
    assert not marker.exists(), marker.read_text()
    [entry] = _entries(home)
    [record] = _manifest(entry)["repositories"]
    patch = (entry / record["patch"]).read_text()
    assert "+edited" in patch and "+new" in patch


class TestLimits:
    @staticmethod
    def _entry(home: Path, when: float, name: str, size: int) -> Path:
        stamp = time.strftime(rescue._STAMP, time.gmtime(when))
        entry = home / rescue.RESCUE_DIRNAME / f"{stamp}-{name}"
        entry.mkdir(parents=True)
        (entry / "0.patch").write_bytes(b"x" * size)
        return entry

    def test_the_oldest_entries_go_first_to_stay_under_the_cap(self, home: Path) -> None:
        now = time.time()
        old = self._entry(home, now - 3000, "old", 600)
        mid = self._entry(home, now - 2000, "mid", 600)
        new = self._entry(home, now - 1000, "new", 600)
        (home / rescue.RESCUE_DIRNAME / "someone-elses").mkdir()

        assert rescue.enforce_limits(home / rescue.RESCUE_DIRNAME, now, 1300) == 1
        assert not old.exists() and mid.exists() and new.exists()
        assert (home / rescue.RESCUE_DIRNAME / "someone-elses").exists()

    def test_an_entry_expires_after_its_ttl(self, home: Path) -> None:
        now = time.time()
        gone = self._entry(home, now - rescue.RESCUE_TTL_SECONDS - 1, "gone", 1)
        kept = self._entry(home, now - rescue.RESCUE_TTL_SECONDS + 60, "kept", 1)

        assert rescue.enforce_limits(home / rescue.RESCUE_DIRNAME, now, 10**9) == 1
        assert not gone.exists() and kept.exists()

    def test_the_sweep_keeps_the_rescue_under_the_cap(
        self, home: Path, upstream: Path, monkeypatch
    ) -> None:
        monkeypatch.setattr(sc, "_rescue_cap", lambda: 6000)
        now = time.time()
        for age in (3, 2, 1):
            self._entry(home, now - age * 100, f"older{age}", 2000)
        path = _dead_scratch()
        clone = _clone(upstream, path / "clone")
        (clone / "w.txt").write_text("y" * 1500)

        assert _sweep() >= 1
        root = home / rescue.RESCUE_DIRNAME
        assert rescue._size(root) <= 6000
        names = [p.name for p in _entries(home)]
        assert any(n.endswith(f"-{path.name}") for n in names)
        assert not any(n.endswith("-older3") for n in names)


class TestQuarantineConversion:
    def test_an_old_quarantined_tree_becomes_a_rescue_and_the_quarantine_goes(
        self, home: Path, upstream: Path, tmp_path: Path, monkeypatch
    ) -> None:
        # Moved whole by an earlier release, with a linked worktree of a repository
        # outside it and a clone with an unpushed commit.
        owner = _clone(upstream, tmp_path / "owner")
        path = _dead_scratch()
        _git(owner, "worktree", "add", "-q", "-b", "work", str(path / "wt"))
        (path / "wt" / "a.txt").write_text("edited before the move\n")
        clone = _clone(upstream, path / "clone")
        head = _commit(clone, "f.txt", "unpushed\n", "unpushed")
        with monkeypatch.context() as patch:
            _no_git_for_the_sweep(patch)
            assert _sweep() == 0
        assert not path.exists()
        [moved] = list(sc.quarantine_dir().iterdir())
        sc._UNSAVEABLE.discard(moved.name)  # a gateway restart tries again

        assert _sweep(extra=3600) == 1
        assert not sc.quarantine_dir().exists()
        assert _worktrees(owner) == [str(owner)]
        [entry] = _entries(home)
        assert entry.name.endswith(f"-{path.name}")
        manifest = _manifest(entry)
        assert manifest["source"] == str(path)  # where git recorded it, before the move
        records = {r["kind"]: r for r in manifest["repositories"]}
        assert records["clone"]["head"] == head
        assert "+edited before the move" in (entry / records["worktree"]["patch"]).read_text()

    def test_a_quarantined_tree_with_no_repository_stays(self, home: Path) -> None:
        holding = sc.quarantine_dir()
        stamp = time.strftime(sc._QUARANTINE_STAMP, time.gmtime(time.time()))
        kept = holding / f"{stamp}-0123abcd"
        kept.mkdir(parents=True)
        (kept / "notes.txt").write_text("no owner, no repository\n")

        assert _sweep() == 0
        assert (kept / "notes.txt").is_file()


@pytest.mark.parametrize("tier", ["_STRICT_DIRS", "_STANDARD_DIRS", "_CC_DIRS"])
def test_no_sandbox_tier_masks_the_rescue_directory(tier: str) -> None:
    from kiro_crew import sandbox_tiers

    for masked in getattr(sandbox_tiers, tier):
        for home in (".kiro/crew", ".kirocrew"):
            assert not f"{home}/{rescue.RESCUE_DIRNAME}".startswith(masked.rstrip("/") + "/")
            assert masked.rstrip("/") != f"{home}/{rescue.RESCUE_DIRNAME}", masked
            assert masked.rstrip("/") not in (home, ".kiro"), masked


def test_git_hardening_survives_a_hostile_environment(home: Path, upstream: Path, monkeypatch):
    # The gateway's own GIT_* values never reach the sweep's git.
    monkeypatch.setenv("GIT_DIR", "/nonexistent")
    monkeypatch.setenv("GIT_CONFIG_PARAMETERS", "'core.fsmonitor'='/bin/false'")
    path = _dead_scratch()
    clone = _clone(upstream, path / "clone")
    (clone / "a.txt").write_text("edited\n")

    assert _sweep() == 1
    assert len(_entries(home)) == 1


def test_the_sweep_git_is_the_trusted_one(monkeypatch) -> None:
    monkeypatch.setattr(rescue.platform_compat, "trusted_git_bin", lambda: None)
    with pytest.raises(rescue.RescueFailed, match="no git program"):
        rescue._git_bin()


class TestReviewedEdges:
    """Edge inputs of the patches, the stash and the sweep loop."""

    @staticmethod
    def _moved(path: Path) -> Path:
        assert not path.exists()
        [moved] = [p for p in sc.quarantine_dir().iterdir() if p.name.endswith(f"-{path.name}")]
        return moved

    def test_a_staged_change_the_work_tree_undid_is_kept(self, home: Path, upstream: Path) -> None:
        path = _dead_scratch()
        clone = _clone(upstream, path / "clone")
        (clone / "a.txt").write_text("staged only\n")
        _git(clone, "add", "a.txt")
        (clone / "a.txt").write_text("one\n")  # back to HEAD in the work tree

        assert _sweep() == 1
        [entry] = _entries(home)
        [record] = _manifest(entry)["repositories"]
        assert "+staged only" in (entry / record["staged_patch"]).read_text()

    def test_a_staged_submodule_update_is_kept(self, home: Path, upstream: Path) -> None:
        path = _dead_scratch()
        top = path / "top"
        top.mkdir()
        _git(top, "init", "-q")
        _git(
            top, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(upstream), "sub"
        )
        _git(top, "commit", "-q", "-m", "add sub")
        _git(top, "remote", "add", "origin", str(upstream))
        _git(top, "update-ref", "refs/remotes/origin/main", "HEAD")  # the parent's commit is pushed
        moved = _commit(top / "sub", "s.txt", "sub\n", "sub")
        _git(top / "sub", "update-ref", "refs/remotes/origin/main", "HEAD")  # and so is the sub's
        _git(top, "add", "sub")

        assert _sweep() == 1
        [entry] = _entries(home)
        records = {Path(r["path"]).name: r for r in _manifest(entry)["repositories"]}
        assert f"+Subproject commit {moved}" in (entry / records["top"]["staged_patch"]).read_text()

    def test_a_branch_unpushed_beside_a_pushed_head_restores_as_documented(
        self, home: Path, upstream: Path, tmp_path: Path
    ) -> None:
        path = _dead_scratch()
        clone = _clone(upstream, path / "clone")
        _git(clone, "checkout", "-q", "-b", "side")
        side = _commit(clone, "s.txt", "side\n", "side")
        _git(clone, "checkout", "-q", "main")

        assert _sweep() == 1
        [entry] = _entries(home)
        [record] = _manifest(entry)["repositories"]
        assert record["bundle_has_head"] is False
        restored = _clone(upstream, tmp_path / "restored")
        _git(restored, "fetch", "-q", str(entry / record["bundle"]), "refs/*:refs/rescued/*")
        assert _git(restored, "rev-parse", "refs/rescued/heads/side").strip() == side

    def test_two_stashes_keep_the_tree_whole(self, home: Path, upstream: Path) -> None:
        path = _dead_scratch()
        clone = _clone(upstream, path / "clone")
        for text in ("first\n", "second\n"):
            (clone / "a.txt").write_text(text)
            _git(clone, "stash", "-q")

        assert _sweep() == 0
        assert _git(self._moved(path) / "clone", "stash", "list").count("stash@") == 2

    @pytest.mark.skipif(
        sys.platform == "win32" or os.geteuid() == 0, reason="needs an unreadable file"
    )
    def test_an_unreadable_untracked_file_keeps_the_tree_whole(
        self, home: Path, upstream: Path
    ) -> None:
        path = _dead_scratch()
        clone = _clone(upstream, path / "clone")
        secret = clone / "draft.txt"
        secret.write_text("cannot read me\n")
        secret.chmod(0)
        try:
            assert _sweep() == 0
            moved = self._moved(path)
        finally:
            for candidate in (secret, *sc.quarantine_dir().glob("*/clone/draft.txt")):
                if candidate.exists():
                    candidate.chmod(0o600)
        assert (moved / "clone" / "draft.txt").read_text() == "cannot read me\n"

    def test_a_bare_repository_with_a_worktree_inside_keeps_the_tree_whole(
        self, home: Path, upstream: Path
    ) -> None:
        path = _dead_scratch()
        _git(path, "clone", "-q", "--bare", str(upstream), "proj")
        _git(path / "proj", "worktree", "add", "-q", "-b", "work", "main")
        (path / "proj" / "main" / "a.txt").write_text("edited in a worktree of a bare repo\n")

        assert _sweep() == 0
        assert "edited" in (self._moved(path) / "proj" / "main" / "a.txt").read_text()

    def test_a_write_while_the_work_is_saved_deletes_nothing(
        self, home: Path, upstream: Path, monkeypatch
    ) -> None:
        path = _dead_scratch()
        clone = _clone(upstream, path / "clone")
        _commit(clone, "f.txt", "unpushed\n", "unpushed")
        real = rescue.save_work

        def _writes_meanwhile(tree, *args, **kwargs):
            plan = real(tree, *args, **kwargs)
            (tree / "clone" / "late.txt").write_text("written while git ran\n")
            os.utime(tree / "clone" / "late.txt", (time.time() + LATER, time.time() + LATER))
            return plan

        monkeypatch.setattr(rescue, "save_work", _writes_meanwhile)

        assert _sweep() == 0
        assert (path / "clone" / "late.txt").is_file()
        assert _entries(home) == []

    def test_a_full_disk_keeps_the_tree_and_the_sweep_goes_on(
        self, home: Path, upstream: Path, monkeypatch
    ) -> None:
        first = _dead_scratch()
        _commit(_clone(upstream, first / "clone"), "f.txt", "unpushed\n", "unpushed")
        second = _dead_scratch()
        _clone(upstream, second / "clone")
        real = rescue.save_work

        def _full_for_first(tree, *args, **kwargs):
            if tree == first:
                raise OSError(28, "No space left on device")
            return real(tree, *args, **kwargs)

        monkeypatch.setattr(rescue, "save_work", _full_for_first)

        assert _sweep() == 1
        assert (self._moved(first) / "clone" / "f.txt").is_file()
        assert not second.exists()

    def test_the_manifest_counts_toward_the_cap(self, home: Path, upstream: Path) -> None:
        path = _dead_scratch()
        clone = _clone(upstream, path / "clone")
        (clone / "w.txt").write_text("y" * 2000)
        repos = sc._repositories(path)
        roomy = rescue.save_work(
            path,
            repos,
            rescue_root=sc.rescue_dir(),
            tmp_root=sc.scratch_root() / sc.RESCUE_TMP_DIRNAME,
            cap=10**9,
        )
        assert roomy.staging is not None
        patch = (roomy.staging / "0.patch").stat().st_size
        rescue.discard(roomy)

        # Room for the patch, not for the patch and its manifest.
        with pytest.raises(rescue.RescueFailed, match="larger than the rescue size cap"):
            rescue.save_work(
                path,
                repos,
                rescue_root=sc.rescue_dir(),
                tmp_root=sc.scratch_root() / sc.RESCUE_TMP_DIRNAME,
                cap=patch + 10,
            )
        assert [p.name for p in sc.rescue_dir().iterdir()] == []


class TestSecondRoundEdges:
    """Repository states the patches cannot carry: each keeps the tree whole."""

    @staticmethod
    def _kept(path: Path) -> Path:
        assert _sweep() == 0
        assert not path.exists()
        [moved] = [p for p in sc.quarantine_dir().iterdir() if p.name.endswith(f"-{path.name}")]
        return moved

    def test_a_merge_in_progress(self, home: Path, upstream: Path) -> None:
        path = _dead_scratch()
        clone = _clone(upstream, path / "clone")
        _git(clone, "checkout", "-q", "-b", "other")
        _commit(clone, "a.txt", "theirs\n", "theirs")
        _git(clone, "checkout", "-q", "main")
        _commit(clone, "a.txt", "ours\n", "ours")
        with pytest.raises(subprocess.CalledProcessError):
            _git(clone, "merge", "-q", "other")
        assert "<<<<<<<" in (self._kept(path) / "clone" / "a.txt").read_text()

    @pytest.mark.parametrize("flag", ["--assume-unchanged", "--skip-worktree"])
    def test_a_file_the_index_hides(self, home: Path, upstream: Path, flag: str) -> None:
        path = _dead_scratch()
        clone = _clone(upstream, path / "clone")
        _git(clone, "update-index", flag, "a.txt")
        (clone / "a.txt").write_text("hidden edit\n")
        assert (self._kept(path) / "clone" / "a.txt").read_text() == "hidden edit\n"

    def test_a_clone_whose_worktree_lives_outside(
        self, home: Path, upstream: Path, tmp_path: Path
    ) -> None:
        path = _dead_scratch()
        clone = _clone(upstream, path / "clone")
        outside = tmp_path / "outside-wt"
        _git(clone, "worktree", "add", "-q", "-b", "out", str(outside))
        self._kept(path)

    def test_a_deinitialized_submodule_with_its_repository_left(
        self, home: Path, upstream: Path
    ) -> None:
        path = _dead_scratch()
        top = path / "top"
        top.mkdir()
        _git(top, "init", "-q")
        _git(
            top, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(upstream), "sub"
        )
        _git(top, "commit", "-q", "-m", "add sub")
        _commit(top / "sub", "s.txt", "sub\n", "local sub commit")
        _git(top, "submodule", "deinit", "-q", "-f", "sub")
        assert (self._kept(path) / "top" / ".git" / "modules" / "sub").is_dir()

    def test_local_lfs_objects(self, home: Path, upstream: Path) -> None:
        path = _dead_scratch()
        clone = _clone(upstream, path / "clone")
        store = clone / ".git" / "lfs" / "objects" / "ab" / "cd"
        store.mkdir(parents=True)
        (store / ("abcd" + "0" * 60)).write_bytes(b"payload")
        self._kept(path)

    def test_a_nul_in_a_pointer_file(self, home: Path) -> None:
        path = _dead_scratch()
        (path / "odd").mkdir()
        (path / "odd" / ".git").write_bytes(b"gitdir: a\0b\n")
        other = _dead_scratch()  # the sweep goes on past the odd tree
        (other / "note.txt").write_text("no repository\n")
        assert _sweep() == 1  # the other tree
        assert not other.exists()
        [moved] = [p for p in sc.quarantine_dir().iterdir() if p.name.endswith(f"-{path.name}")]
        assert (moved / "odd" / ".git").is_file()

    def test_a_write_while_a_quarantined_tree_is_converted(
        self, home: Path, upstream: Path, monkeypatch
    ) -> None:
        path = _dead_scratch()
        _commit(_clone(upstream, path / "clone"), "f.txt", "unpushed\n", "unpushed")
        with monkeypatch.context() as patch:
            _no_git_for_the_sweep(patch)
            assert _sweep() == 0
        [moved] = list(sc.quarantine_dir().iterdir())
        sc._UNSAVEABLE.discard(moved.name)
        real = rescue.save_work

        def _writes_meanwhile(tree, *args, **kwargs):
            plan = real(tree, *args, **kwargs)
            late = tree / "clone" / "late.txt"
            late.write_text("recovering by hand\n")
            os.utime(late, (time.time() + 2 * LATER, time.time() + 2 * LATER))
            return plan

        monkeypatch.setattr(rescue, "save_work", _writes_meanwhile)
        assert _sweep(extra=3600) == 0
        assert (moved / "clone" / "late.txt").is_file()
        assert _entries(home) == []


class TestThirdRoundEdges:
    @staticmethod
    def _kept(path: Path) -> Path:
        assert _sweep() == 0
        [moved] = [p for p in sc.quarantine_dir().iterdir() if p.name.endswith(f"-{path.name}")]
        return moved

    def test_a_resolved_but_uncommitted_merge(self, home: Path, upstream: Path) -> None:
        path = _dead_scratch()
        clone = _clone(upstream, path / "clone")
        _git(clone, "checkout", "-q", "-b", "other")
        _commit(clone, "b.txt", "other\n", "other")
        _git(clone, "checkout", "-q", "main")
        _git(clone, "merge", "-q", "--no-ff", "--no-commit", "other")
        assert (self._kept(path) / "clone" / ".git" / "MERGE_HEAD").is_file()

    def test_repository_diff_settings_do_not_change_the_patch(
        self, home: Path, upstream: Path, tmp_path: Path
    ) -> None:
        path = _dead_scratch()
        clone = _clone(upstream, path / "clone")
        for key, value in (("diff.noprefix", "true"), ("diff.mnemonicPrefix", "true")):
            _git(clone, "config", key, value)
        (clone / "a.txt").write_text("edited\n")

        assert _sweep() == 1
        [entry] = _entries(home)
        [record] = _manifest(entry)["repositories"]
        restored = _clone(upstream, tmp_path / "restored")
        _git(restored, "apply", str(entry / record["patch"]))
        assert (restored / "a.txt").read_text() == "edited\n"

    def test_a_worktree_registered_outside_on_a_missing_path(
        self, home: Path, upstream: Path, tmp_path: Path
    ) -> None:
        path = _dead_scratch()
        clone = _clone(upstream, path / "clone")
        outside = tmp_path / "unmounted" / "wt"
        _git(clone, "worktree", "add", "-q", "-b", "out", str(outside))
        _git(clone, "worktree", "lock", str(outside))
        import shutil

        shutil.rmtree(tmp_path / "unmounted")  # like a volume that is not mounted now
        self._kept(path)

    def test_the_operators_global_excludes_are_honoured(
        self, home: Path, upstream: Path, tmp_path: Path, monkeypatch
    ) -> None:
        excludes = tmp_path / "global-ignore"
        excludes.write_text(".env\n")
        gitconfig = tmp_path / "gitconfig"
        gitconfig.write_text(f"[core]\n\texcludesFile = {excludes}\n")
        monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(gitconfig))
        monkeypatch.setattr(
            rescue,
            "_effective_excludes",
            lambda git, git_dir, moved, tree, old: ["-c", f"core.excludesFile={excludes}"],
        )
        path = _dead_scratch()
        clone = _clone(upstream, path / "clone")
        (clone / ".env").write_text("SECRET=1\n")
        (clone / "notes.md").write_text("keep\n")

        assert _sweep() == 1
        [entry] = _entries(home)
        [record] = _manifest(entry)["repositories"]
        patch = (entry / record["patch"]).read_text()
        assert "+keep" in patch and "SECRET" not in patch


def test_the_excludes_setting_is_read_as_git_reads_it(tmp_path: Path, monkeypatch) -> None:
    # Config files get `/` paths: a `\` is an escape in a git config value.
    everywhere = (tmp_path / "ignore").as_posix()
    only_here = (tmp_path / "only-here").as_posix()
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / ".gitconfig"))
    (tmp_path / ".gitconfig").write_text(f"[core]\n\texcludesFile = {everywhere}\n")
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")

    def read() -> Path:
        flag, value = rescue._effective_excludes(_GIT, repo / ".git", False)
        assert flag == "-c" and value.startswith("core.excludesFile=")
        return Path(value[len("core.excludesFile=") :])

    assert read() == Path(everywhere)
    (tmp_path / ".gitconfig").write_text(
        f'[includeIf "gitdir:{repo.as_posix()}/"]\n\tpath = {(tmp_path / "inc").as_posix()}\n'
    )
    (tmp_path / "inc").write_text(f"[core]\n\texcludesFile = {only_here}\n")
    assert read() == Path(only_here)


@pytest.mark.skipif(sys.platform == "win32", reason="needs symlinks")
@pytest.mark.parametrize("part", ["objects", "refs", "packed-refs", "config", "logs"])
def test_a_linked_git_directory_part_keeps_the_tree_whole(
    home: Path, upstream: Path, tmp_path: Path, part: str
) -> None:
    # A link inside .git would let the unsandboxed git read a repository the agent cannot.
    other = _clone(upstream, tmp_path / "other")
    _git(other, "pack-refs", "--all")
    path = _dead_scratch()
    clone = _clone(upstream, path / "clone")
    target = other / ".git" / part
    victim = clone / ".git" / part
    import shutil

    if victim.is_dir() and not victim.is_symlink():
        shutil.rmtree(victim)
    elif victim.exists():
        victim.unlink()
    victim.symlink_to(target, target_is_directory=target.is_dir())
    (clone / "a.txt").write_text("edited\n")

    assert _sweep() == 0
    assert _entries(home) == []
    [moved] = [p for p in sc.quarantine_dir().iterdir() if p.name.endswith(f"-{path.name}")]
    assert (moved / "clone" / ".git" / part).is_symlink()


@pytest.mark.skipif(sys.platform == "win32", reason="needs symlinks")
def test_a_link_deep_in_the_object_store_keeps_the_tree_whole(
    home: Path, upstream: Path, tmp_path: Path
) -> None:
    other = _clone(upstream, tmp_path / "other")
    path = _dead_scratch()
    clone = _clone(upstream, path / "clone")
    pack = clone / ".git" / "objects" / "pack"
    import shutil

    shutil.rmtree(pack)
    pack.symlink_to(other / ".git" / "objects" / "pack", target_is_directory=True)
    _commit(clone, "f.txt", "unpushed\n", "unpushed")

    assert _sweep() == 0
    assert _entries(home) == []


def test_a_commit_left_behind_on_a_detached_head_is_saved(
    home: Path, upstream: Path, tmp_path: Path
) -> None:
    path = _dead_scratch()
    clone = _clone(upstream, path / "clone")
    _git(clone, "checkout", "-q", "--detach")
    lost = _commit(clone, "d.txt", "left behind\n", "left behind")
    _git(clone, "checkout", "-q", "main")

    assert _sweep() == 1
    [entry] = _entries(home)
    [record] = _manifest(entry)["repositories"]
    assert lost in record["reflog_only_commits"]
    restored = _clone(upstream, tmp_path / "restored")
    _git(restored, "fetch", "-q", str(entry / record["reflog_bundle"]),
         "refs/rescued/*:refs/rescued/*")  # fmt: skip
    assert lost in _git(restored, "for-each-ref", "--format=%(objectname)", "refs/rescued")


def test_an_unborn_repository_restores_as_the_manifest_says(home: Path, tmp_path: Path) -> None:
    path = _dead_scratch()
    repo = path / "empty"
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / "draft.txt").write_text("no commit yet\n")

    assert _sweep() == 1
    [entry] = _entries(home)
    manifest = _manifest(entry)
    [record] = manifest["repositories"]
    assert record["patch_base"] is None and "git switch --orphan" in manifest["restore"]
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    _git(fresh, "init", "-q")
    _git(fresh, "apply", str(entry / record["patch"]))
    assert (fresh / "draft.txt").read_text() == "no commit yet\n"


def test_a_branch_tip_a_reset_replaced_is_saved(home: Path, upstream: Path, tmp_path: Path) -> None:
    path = _dead_scratch()
    clone = _clone(upstream, path / "clone")
    replaced = _commit(clone, "f.txt", "reset away\n", "reset away")
    _git(clone, "reset", "-q", "--hard", "HEAD~1")

    assert _sweep() == 1
    [entry] = _entries(home)
    [record] = _manifest(entry)["repositories"]
    assert replaced in record["reflog_only_commits"]
    assert record["object_format"] == "sha1"


def test_rescue_expiry_runs_with_no_scratch_root(home: Path, monkeypatch) -> None:
    stamp = time.strftime(rescue._STAMP, time.gmtime(time.time() - rescue.RESCUE_TTL_SECONDS - 60))
    old = sc.rescue_dir() / f"{stamp}-gone"
    old.mkdir(parents=True)
    assert not (home / "scratch").exists()

    sc.sweep_dead_scratch()
    assert not old.exists()


def test_a_separate_git_dir_inside_scratch_keeps_the_tree_whole(
    home: Path, upstream: Path, tmp_path: Path
) -> None:
    path = _dead_scratch()
    checkout = tmp_path / "checkout"
    _git(tmp_path, "clone", "-q", "--separate-git-dir", str(path / "sep.git"), str(upstream),
         str(checkout))  # fmt: skip
    (checkout / "a.txt").write_text("staged elsewhere\n")
    _git(checkout, "add", "a.txt")

    assert _sweep() == 0
    assert _entries(home) == []


def test_a_worktree_whose_repository_is_in_the_same_entry_says_so(
    home: Path, upstream: Path
) -> None:
    path = _dead_scratch()
    clone = _clone(upstream, path / "clone")
    _git(clone, "worktree", "add", "-q", "-b", "work", str(path / "wt"))
    (path / "wt" / "a.txt").write_text("edited\n")

    assert _sweep() == 1
    [entry] = _entries(home)
    manifest = _manifest(entry)
    [worktree] = [r for r in manifest["repositories"] if r["kind"] == "worktree"]
    assert worktree["repository_in_this_entry"] is True
    assert "repository_in_this_entry" in manifest["restore"]


def test_a_moved_tree_with_conditional_operator_config_keeps_whole(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / ".gitconfig"))
    (tmp_path / ".gitconfig").write_text('[includeIf "gitdir:/old/place/"]\n\tpath = x\n')
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    assert rescue._effective_excludes(_GIT, repo / ".git", False) == []
    with pytest.raises(rescue.RescueFailed, match="includes other files"):
        rescue._effective_excludes(_GIT, repo / ".git", True)


def test_a_configured_work_tree_elsewhere_keeps_the_tree_whole(home: Path, upstream: Path) -> None:
    path = _dead_scratch()
    clone = _clone(upstream, path / "project")
    (path / "real").mkdir()
    _git(clone, "config", "core.worktree", str(path / "real"))

    assert _sweep() == 0
    assert _entries(home) == []


def test_a_tracked_file_replaced_by_a_directory_keeps_the_tree_whole(
    home: Path, upstream: Path
) -> None:
    path = _dead_scratch()
    clone = _clone(upstream, path / "clone")
    (clone / "a.txt").unlink()
    (clone / "a.txt").mkdir()
    (clone / "a.txt" / "page.md").write_text("now a directory\n")

    assert _sweep() == 0
    [moved] = [p for p in sc.quarantine_dir().iterdir() if p.name.endswith(f"-{path.name}")]
    assert (moved / "clone" / "a.txt" / "page.md").is_file()


def test_a_tracked_directory_replaced_by_a_file_keeps_the_tree_whole(
    home: Path, upstream: Path
) -> None:
    path = _dead_scratch()
    clone = _clone(upstream, path / "clone")
    (clone / "guide").mkdir()
    _commit(clone, "guide/page.md", "page\n", "guide")
    _git(clone, "update-ref", "refs/remotes/origin/main", "HEAD")
    import shutil

    shutil.rmtree(clone / "guide")
    (clone / "guide").write_text("now a file\n")

    assert _sweep() == 0
    assert _entries(home) == []


def test_a_moved_tree_with_an_included_conditional_keeps_whole(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / ".gitconfig"))
    (tmp_path / "shared").write_text('[includeIf "gitdir:/old/place/"]\n\tpath = x\n')
    (tmp_path / ".gitconfig").write_text(
        f"[include]\n\tpath = {(tmp_path / 'shared').as_posix()}\n"
    )
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    with pytest.raises(rescue.RescueFailed, match="includes other files"):
        rescue._effective_excludes(_GIT, repo / ".git", True)


def test_a_worktree_record_names_its_repository_by_its_real_path(
    home: Path, upstream: Path, tmp_path: Path
) -> None:
    owner = _clone(upstream, tmp_path / "owner")
    path = _dead_scratch()
    _git(owner, "worktree", "add", "-q", "-b", "work", str(path / "wt"))
    (path / "wt" / "a.txt").write_text("edited\n")

    assert _sweep() == 1
    [entry] = _entries(home)
    [record] = _manifest(entry)["repositories"]
    assert record["repository"] == os.path.realpath(owner / ".git")


def test_a_moved_tree_with_a_local_conditional_keeps_whole(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / ".gitconfig"))
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "includeIf.gitdir:/old/place/.path", "x")
    with pytest.raises(rescue.RescueFailed, match="includes other files"):
        rescue._effective_excludes(_GIT, repo / ".git", True)


def test_saves_in_one_sweep_never_evict_each_other(home: Path, upstream: Path, monkeypatch) -> None:
    monkeypatch.setattr(sc, "_rescue_cap", lambda: 6000)
    first = _dead_scratch()
    (_clone(upstream, first / "clone") / "w.txt").write_text("a" * 3500)
    second = _dead_scratch()
    (_clone(upstream, second / "clone") / "w.txt").write_text("b" * 3500)

    assert _sweep() == 1  # one fits; the other is kept whole, not saved then evicted
    [entry] = _entries(home)
    kept = [p for p in sc.quarantine_dir().iterdir()]
    assert len(kept) == 1
    assert {entry.name.split("-", 1)[1], kept[0].name.split("-", 1)[1]} == {
        first.name,
        second.name,
    }


def test_a_clone_with_two_remotes_saves_a_self_contained_bundle(
    home: Path, upstream: Path, tmp_path: Path
) -> None:
    path = _dead_scratch()
    clone = _clone(upstream, path / "clone")
    _git(clone, "remote", "add", "fork", str(upstream))
    head = _commit(clone, "f.txt", "unpushed\n", "unpushed")

    assert _sweep() == 1
    [entry] = _entries(home)
    [record] = _manifest(entry)["repositories"]
    assert record["bundle_self_contained"] is True
    _git(tmp_path, "clone", "-q", str(entry / record["bundle"]), "restored")
    assert _git(tmp_path / "restored", "rev-parse", "HEAD").strip() == head


def test_a_clean_clone_with_two_remotes_saves_nothing(home: Path, upstream: Path) -> None:
    path = _dead_scratch()
    clone = _clone(upstream, path / "clone")
    _git(clone, "remote", "add", "fork", str(upstream))

    assert _sweep() == 1
    assert _entries(home) == []


def test_a_moved_tree_reads_its_in_tree_excludes_file_at_its_new_place(
    home: Path, upstream: Path, monkeypatch
) -> None:
    path = _dead_scratch()
    clone = _clone(upstream, path / "clone")
    (clone / "ignore-these").write_text("secret.txt\n")
    _git(clone, "config", "core.excludesFile", str(clone / "ignore-these"))
    _git(clone, "add", "ignore-these")
    _git(clone, "commit", "-q", "-m", "excludes")
    _git(clone, "push", "-q", "origin", "HEAD")
    (clone / "secret.txt").write_text("TOKEN=1\n")
    (clone / "notes.md").write_text("keep\n")
    with monkeypatch.context() as patch:
        _no_git_for_the_sweep(patch)
        assert _sweep() == 0
    [moved] = list(sc.quarantine_dir().iterdir())
    sc._UNSAVEABLE.discard(moved.name)

    assert _sweep(extra=3600) == 1
    [entry] = _entries(home)
    [record] = _manifest(entry)["repositories"]
    patch_text = (entry / record["patch"]).read_text()
    assert "+keep" in patch_text and "TOKEN" not in patch_text


def test_a_moved_tree_with_a_relative_include_keeps_whole(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / ".gitconfig"))
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "include.path", "../../shared.cfg")
    assert rescue._effective_excludes(_GIT, repo / ".git", False) == []
    with pytest.raises(rescue.RescueFailed, match="includes other files"):
        rescue._effective_excludes(_GIT, repo / ".git", True, repo, tmp_path / "old")


def test_a_shallow_clone_keeps_the_tree_whole(home: Path, upstream: Path, tmp_path: Path) -> None:
    seed = _clone(upstream, tmp_path / "deeper")
    _commit(seed, "b.txt", "two\n", "second")
    _git(seed, "push", "-q", "origin", "HEAD")
    path = _dead_scratch()
    _git(path, "clone", "-q", "--depth", "1", f"file://{upstream}", "shallow")
    _commit(path / "shallow", "f.txt", "unpushed\n", "unpushed")

    assert _sweep() == 0
    assert _entries(home) == []


def test_a_bare_clone_inside_a_checkout_is_not_in_its_patch(home: Path, upstream: Path) -> None:
    path = _dead_scratch()
    clone = _clone(upstream, path / "clone")
    _git(clone, "clone", "-q", "--bare", str(upstream), "inner.git")
    _git(
        clone / "inner.git", "config", "remote.origin.url", "https://user:SECRET@example.invalid/r"
    )
    (clone / "notes.md").write_text("keep\n")

    assert _sweep() == 1
    [entry] = _entries(home)
    records = {Path(r["path"]).name: r for r in _manifest(entry)["repositories"]}
    patch = (entry / records["clone"]["patch"]).read_text()
    assert "+keep" in patch and "SECRET" not in patch and "inner.git" not in patch


def test_a_split_index_keeps_the_tree_whole(home: Path, upstream: Path) -> None:
    path = _dead_scratch()
    clone = _clone(upstream, path / "clone")
    _git(clone, "update-index", "--split-index")
    (clone / "a.txt").write_text("edited\n")

    assert _sweep() == 0
    assert _entries(home) == []


def test_a_worktree_the_walk_cannot_reach_keeps_the_tree_whole(home: Path, upstream: Path) -> None:
    path = _dead_scratch()
    clone = _clone(upstream, path / "clone")
    hidden = clone / ".git" / "wt"
    _git(clone, "worktree", "add", "-q", "-b", "hidden", str(hidden))
    (hidden / "a.txt").write_text("edits the walk never sees\n")

    assert _sweep() == 0
    assert _entries(home) == []


def test_an_outside_index_change_while_saving_deletes_nothing(
    home: Path, upstream: Path, tmp_path: Path, monkeypatch
) -> None:
    owner = _clone(upstream, tmp_path / "owner")
    path = _dead_scratch()
    worktree = path / "wt"
    _git(owner, "worktree", "add", "-q", "-b", "work", str(worktree))
    (worktree / "a.txt").write_text("edited\n")
    real = rescue.save_work

    def _staged_meanwhile(tree, *args, **kwargs):
        plan = real(tree, *args, **kwargs)
        [admin] = list((owner / ".git" / "worktrees").iterdir())
        later = time.time() + LATER
        os.utime(admin / "index", (later, later))  # `git apply --cached` from outside
        return plan

    monkeypatch.setattr(rescue, "save_work", _staged_meanwhile)

    assert _sweep() == 0
    assert worktree.is_dir()
    assert _entries(home) == []


def test_a_relative_worktree_registration_is_read_from_its_own_directory(
    home: Path, upstream: Path, tmp_path: Path
) -> None:
    owner = _clone(upstream, tmp_path / "owner")
    path = _dead_scratch()
    worktree = path / "wt"
    _git(owner, "worktree", "add", "-q", "-b", "work", str(worktree))
    [admin] = list((owner / ".git" / "worktrees").iterdir())
    (admin / "gitdir").write_text(os.path.relpath(worktree / ".git", admin) + "\n")
    (worktree / "a.txt").write_text("edited\n")

    # The registration is resolved and the work saved. A git older than 2.48 cannot
    # remove such a worktree, so the tree is then also kept whole: either is safe.
    assert _sweep() in (0, 1)
    [entry] = _entries(home)
    [record] = _manifest(entry)["repositories"]
    assert record["kind"] == "worktree"


def test_the_index_copy_keeps_the_index_time(home: Path, upstream: Path, monkeypatch) -> None:
    path = _dead_scratch()
    clone = _clone(upstream, path / "clone")
    (clone / "a.txt").write_text("edited\n")
    index = clone / ".git" / "index"
    seen: list[int] = []
    real_run = rescue._run

    def _spy(argv, **kwargs):
        copy = kwargs.get("index_file")
        if copy is not None and Path(copy).exists():
            seen.append(os.stat(copy).st_mtime_ns)
        return real_run(argv, **kwargs)

    stamp = os.stat(index).st_mtime_ns
    monkeypatch.setattr(rescue, "_run", _spy)
    assert _sweep() == 1
    assert seen and all(t == stamp for t in seen)


def test_a_tip_named_only_by_the_old_side_of_a_reset_is_saved(home: Path, upstream: Path) -> None:
    path = _dead_scratch()
    clone = _clone(upstream, path / "clone")
    lost = _commit(clone, "f.txt", "unpushed\n", "unpushed")
    _git(clone, "reflog", "expire", "--expire=all", "--all")  # older entries gone
    _git(clone, "reset", "-q", "--hard", "origin/main")

    assert _sweep() == 1
    [entry] = _entries(home)
    [record] = _manifest(entry)["repositories"]
    assert lost in record["reflog_only_commits"]


def test_a_tip_only_orig_head_names_is_saved(home: Path, upstream: Path) -> None:
    path = _dead_scratch()
    clone = _clone(upstream, path / "clone")
    lost = _commit(clone, "f.txt", "unpushed\n", "unpushed")
    _git(clone, "reset", "-q", "--hard", "origin/main")
    _git(clone, "reflog", "expire", "--expire=all", "--all")

    assert _sweep() == 1
    [entry] = _entries(home)
    [record] = _manifest(entry)["repositories"]
    assert lost in record["reflog_only_commits"]


def test_a_worktree_private_ref_keeps_the_tree_whole(
    home: Path, upstream: Path, tmp_path: Path
) -> None:
    owner = _clone(upstream, tmp_path / "owner")
    path = _dead_scratch()
    worktree = path / "wt"
    _git(owner, "worktree", "add", "-q", "--detach", str(worktree))
    checkpoint = _commit(worktree, "c.txt", "checkpoint\n", "checkpoint")
    _git(worktree, "update-ref", "refs/worktree/checkpoint", checkpoint)
    _git(worktree, "checkout", "-q", "--detach", "origin/main")

    assert _sweep() == 0
    assert _entries(home) == []


def test_with_no_sandbox_backend_the_tree_keeps_the_quarantine(
    home: Path, upstream: Path, monkeypatch
) -> None:
    def _no_backend(*_args, **_kw):
        raise RuntimeError("no sandbox backend")

    monkeypatch.setattr(rescue, "sandboxed_spawn_argv", _no_backend)
    path = _dead_scratch()
    _commit(_clone(upstream, path / "clone"), "f.txt", "unpushed\n", "unpushed")

    assert _sweep() == 0
    assert _entries(home) == []
    [moved] = [p for p in sc.quarantine_dir().iterdir() if p.name.endswith(f"-{path.name}")]
    assert (moved / "clone" / "f.txt").is_file()


def test_every_git_runs_through_the_sandbox_with_the_tree_as_its_window(
    home: Path, upstream: Path, monkeypatch
) -> None:
    calls: list[tuple[str, tuple[str, ...]]] = []

    def _record(argv, mode="standard", *, env=None, extra_private_dirs=(), **_kw):
        calls.append((mode, tuple(extra_private_dirs)))
        return _passthrough_spawn(argv, mode, env=env)

    monkeypatch.setattr(rescue, "sandboxed_spawn_argv", _record)
    path = _dead_scratch()
    _commit(_clone(upstream, path / "clone"), "f.txt", "unpushed\n", "unpushed")

    assert _sweep() == 1
    tmp = str(sc.scratch_root() / sc.RESCUE_TMP_DIRNAME)
    assert calls and all(mode == "strict" and dirs[0] == str(path) for mode, dirs in calls)
    # A window beyond the tree is only the save's own temp directory, in the masked root.
    assert all(all(d.startswith(tmp) for d in dirs[1:]) for _mode, dirs in calls)


def test_a_host_where_the_chokepoint_would_not_confine_git_keeps_the_quarantine(
    home: Path, upstream: Path, monkeypatch
) -> None:
    # Windows by default: the chokepoint hands the argv back unwrapped instead of failing.
    monkeypatch.setattr(rescue, "_confined", lambda: False)
    ran: list[object] = []
    monkeypatch.setattr(
        rescue, "sandboxed_spawn_argv", lambda *a, **k: ran.append(a) or ([], {}, None)
    )
    path = _dead_scratch()
    _commit(_clone(upstream, path / "clone"), "f.txt", "unpushed\n", "unpushed")

    assert _sweep() == 0
    assert ran == []  # no git started at all
    [moved] = [p for p in sc.quarantine_dir().iterdir() if p.name.endswith(f"-{path.name}")]
    assert (moved / "clone" / "f.txt").is_file()


def test_git_temp_files_stay_out_of_the_rescue_root(
    home: Path, upstream: Path, monkeypatch
) -> None:
    """An agent can write the rescue root, so the save's index copy never lands there."""
    path = _dead_scratch()
    repo = _clone(upstream, path / "work")
    (repo / "new.txt").write_text("fresh\n")
    seen: list[str] = []
    real = rescue.tempfile.TemporaryDirectory

    def spy(*args, **kwargs):
        seen.append(str(kwargs.get("dir")))
        return real(*args, **kwargs)

    monkeypatch.setattr(rescue.tempfile, "TemporaryDirectory", spy)
    plan = rescue.save_work(
        path,
        sc._repositories(path),
        rescue_root=sc.rescue_dir(),
        tmp_root=sc.scratch_root() / sc.RESCUE_TMP_DIRNAME,
        cap=10**9,
    )
    assert plan.staging is not None
    root = str(sc.rescue_dir())
    masked = str(sc.scratch_root() / sc.RESCUE_TMP_DIRNAME)
    assert seen and all(d.startswith(masked) for d in seen)  # under the masked scratch root
    assert not any(d.startswith(root) for d in seen)
    assert not [n for n in os.listdir(root) if "tmp-" in n]
    rescue.discard(plan)


def test_a_saved_file_removed_before_publish_keeps_the_tree(
    home: Path, upstream: Path, monkeypatch
) -> None:
    # The rescue folder is agent-writable; a bundle gone from staging must not let the
    # sweep delete the only other copy.
    path = _dead_scratch()
    _commit(_clone(upstream, path / "clone"), "f.txt", "unpushed\n", "unpushed")
    real = rescue.save_work

    def _agent_deletes(tree, *args, **kwargs):
        plan = real(tree, *args, **kwargs)
        (plan.staging / "0.bundle").unlink()
        return plan

    monkeypatch.setattr(rescue, "save_work", _agent_deletes)

    assert _sweep() == 0
    [moved] = [p for p in sc.quarantine_dir().iterdir() if p.name.endswith(f"-{path.name}")]
    assert (moved / "clone" / "f.txt").is_file()
    assert _entries(home) == []


def test_a_fifo_planted_in_staging_before_publish_does_not_park_the_sweep(
    home: Path, upstream: Path, monkeypatch
) -> None:
    # A FIFO in place of a saved file: a blocking open would wait for a writer forever
    # while the sweep holds its lock. Non-blocking, the fstat check rejects it.
    path = _dead_scratch()
    _commit(_clone(upstream, path / "clone"), "f.txt", "unpushed\n", "unpushed")
    real = rescue.save_work

    def _agent_plants_a_fifo(tree, *args, **kwargs):
        plan = real(tree, *args, **kwargs)
        (plan.staging / "0.bundle").unlink()
        os.mkfifo(plan.staging / "0.bundle")
        return plan

    monkeypatch.setattr(rescue, "save_work", _agent_plants_a_fifo)
    result: list[int] = []
    worker = threading.Thread(target=lambda: result.append(_sweep()), daemon=True)
    worker.start()
    worker.join(timeout=60)

    assert not worker.is_alive(), "the sweep is parked on the FIFO"
    assert result == [0]
    [moved] = [p for p in sc.quarantine_dir().iterdir() if p.name.endswith(f"-{path.name}")]
    assert (moved / "clone" / "f.txt").is_file()
    assert _entries(home) == []


def test_a_file_outside_every_repository_keeps_the_tree_whole(home: Path, upstream: Path) -> None:
    # git saves nothing outside a checkout, so a sibling file must not be deleted with it.
    path = _dead_scratch()
    _clone(upstream, path / "clone")  # clean and pushed: alone, it would be deleted
    (path / "notes.md").write_text("only copy\n")

    assert _sweep() == 0
    [moved] = [p for p in sc.quarantine_dir().iterdir() if p.name.endswith(f"-{path.name}")]
    assert (moved / "notes.md").read_text() == "only copy\n"
    assert _entries(home) == []


def test_a_checkout_inside_a_bare_repository_keeps_the_tree_whole(
    home: Path, upstream: Path
) -> None:
    path = _dead_scratch()
    bare = path / "bare.git"
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "clone", "-q", "--bare", str(upstream), bare.name)
    _commit(_clone(upstream, bare / "inner"), "f.txt", "unpushed\n", "unpushed")

    assert _sweep() == 0
    [moved] = [p for p in sc.quarantine_dir().iterdir() if p.name.endswith(f"-{path.name}")]
    assert (moved / "bare.git" / "inner" / "f.txt").is_file()
    assert _entries(home) == []


def test_a_checkout_in_a_bare_repositorys_hooks_keeps_the_tree_whole(
    home: Path, upstream: Path
) -> None:
    path = _dead_scratch()
    bare = path / "bare.git"
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "clone", "-q", "--bare", str(upstream), bare.name)
    platform_rm = bare / "hooks"
    for child in platform_rm.iterdir():
        child.unlink()
    platform_rm.rmdir()
    _commit(_clone(upstream, platform_rm), "f.txt", "unpushed\n", "unpushed")

    assert _sweep() == 0
    [moved] = [p for p in sc.quarantine_dir().iterdir() if p.name.endswith(f"-{path.name}")]
    assert (moved / "bare.git" / "hooks" / "f.txt").is_file()
    assert _entries(home) == []


def test_tool_temp_files_at_the_top_do_not_keep_the_tree(home: Path, upstream: Path) -> None:
    # A real worker tree: telemetry spools and the AWS handout in its TMPDIR.
    path = _dead_scratch()
    _commit(_clone(upstream, path / "clone"), "f.txt", "unpushed\n", "unpushed")
    (path / "mcs-telemetry-l1-1798396606_35255.log").write_text("{}\n")
    (path / "toolbox-telemetry-emf2542693320").mkdir()
    (path / "toolbox-telemetry-emf2542693320" / "m.json").write_text("{}\n")
    (path / "aws-handout").mkdir()
    (path / "kiro-log").mkdir(exist_ok=True)
    (path / "kiro-log" / "kiro-chat.log").write_text("log\n")

    assert _sweep() == 1
    assert not path.exists()
    assert len(_entries(home)) == 1


def test_a_checkout_named_like_a_tool_spool_is_still_saved(home: Path, upstream: Path) -> None:
    path = _dead_scratch()
    _commit(_clone(upstream, path / "toolbox-telemetry-parser"), "f.txt", "unpushed\n", "unpushed")

    assert _sweep() == 1
    assert len(_entries(home)) == 1


def test_repositories_loose_scan_does_not_multiply_by_tool_logs_or_checkouts(
    tmp_path: Path, upstream: Path
) -> None:
    """Issue #62745: loose-file filtering must not re-walk parents per log or checkout."""
    base_path = type(tmp_path)
    reads = 0

    class CountingPath(base_path):  # type: ignore[valid-type,misc]
        @property
        def parents(self):  # type: ignore[override]
            nonlocal reads
            reads += 1
            return super().parents

    tree = CountingPath(tmp_path / "dead")
    tree.mkdir()
    _clone(upstream, tree / "clone")
    _clone(upstream, tree / "toolbox-telemetry-parser")
    (tree / "clone2").mkdir()
    sibling_prefix = tree / "clone2" / "keep.txt"
    sibling_prefix.write_text("keep\n")
    (tree / "kiro-log").mkdir()
    (tree / "kiro-log" / "kiro-chat.log").write_text("log\n")
    nested_log_dir = tree / "work" / "kiro-log"
    nested_log_dir.mkdir(parents=True)
    nested_kiro_log = nested_log_dir / "kiro-chat.log"
    nested_kiro_log.write_text("nested\n")
    nested_tool_log = tree / "work" / "mcs-telemetry-l1-0.log"
    nested_tool_log.write_text("nested\n")
    bak_log = tree / "mcs-telemetry-l1-0.log.bak"
    bak_log.write_text("keep\n")
    (tree / "toolbox-telemetry-emf1").mkdir()
    (tree / "toolbox-telemetry-emf1" / "m.json").write_text("{}\n")
    (tree / "aws-handout").mkdir()
    (tree / "aws-handout" / "cred").write_text("{}\n")
    for i in range(20):
        (tree / "work" / f"file_{i}.txt").write_text("")
    for i in range(5):
        (tree / f"mcs-telemetry-l1-{i}.log").write_text("")

    expected_loose = {
        sibling_prefix,
        nested_kiro_log,
        nested_tool_log,
        bak_log,
        *(tree / "work" / f"file_{i}.txt" for i in range(20)),
    }
    expected_repos = {(tree / "clone", False), (tree / "toolbox-telemetry-parser", False)}

    few_loose: list[Path] = []
    few_repos = sc._repositories(tree, few_loose)
    few_reads = reads
    assert set(few_repos) == expected_repos
    assert set(few_loose) == expected_loose

    for i in range(5, 300):
        (tree / f"mcs-telemetry-l1-{i}.log").write_text("")
    for i in range(5):
        extra = tree / f"extra_clone_{i}"
        extra.mkdir()
        (extra / ".git").write_text("gitdir: /nowhere\n")

    reads = 0
    many_loose: list[Path] = []
    many_repos = sc._repositories(tree, many_loose)
    many_reads = reads
    assert set(many_repos) == expected_repos | {
        (tree / f"extra_clone_{i}", False) for i in range(5)
    }
    assert set(many_loose) == expected_loose
    assert many_reads == few_reads


@pytest.mark.parametrize(
    ("tier", "masks", "confined"),
    [("standard", False, True), (None, True, True), (None, False, False)],
)
def test_git_is_confined_inside_a_sandbox_or_with_a_backend(
    monkeypatch, tier, masks, confined
) -> None:
    from kiro_crew import sandbox

    monkeypatch.setattr(rescue, "_confined", _REAL_CONFINED)
    monkeypatch.setattr(sandbox, "enclosing_sandbox_tier", lambda: tier)
    monkeypatch.setattr(sandbox, "credential_mask_applies", lambda t: masks and t == "strict")
    assert rescue._confined() is confined


def test_a_link_in_the_rescue_folder_is_not_walked_for_the_cap(home: Path, tmp_path: Path) -> None:
    root = sc.rescue_dir()
    root.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "big").write_bytes(b"x" * 4096)
    now = time.time()
    stamp = time.strftime(rescue._STAMP, time.gmtime(now))
    (root / f"{stamp}-planted").symlink_to(outside)

    assert rescue.saved_this_sweep(root, now) == 0


def test_remote_urls_are_recorded_without_credentials() -> None:
    strip = rescue._without_credentials
    assert strip("https://user:tok@example.com/o/r.git") == "https://example.com/o/r.git"
    assert strip("https://example.com/o/r.git") == "https://example.com/o/r.git"
    assert strip("ssh://git@host:22/r") == "ssh://git@host:22/r"
    assert strip("ssh://git:pw@host/r") == "ssh://git@host/r"
    assert strip("https://example.com/r.git?token=x#f") == "https://example.com/r.git"
    assert strip("https://u:p@example.com?token=x") == "https://example.com"
    assert strip("https://example.com:8443#t") == "https://example.com:8443"
    assert strip("git@github.com:o/r.git") == "git@github.com:o/r.git"
    assert strip("/srv/repo.git") == "/srv/repo.git"


def test_the_temp_root_is_gone_after_a_save_and_stale_saves_are_dropped(
    home: Path, upstream: Path
) -> None:
    tmp_root = sc.scratch_root() / sc.RESCUE_TMP_DIRNAME
    stale = tmp_root / "save-crashed"
    stale.mkdir(parents=True)
    (stale / "index").write_bytes(b"left by a save that died")
    old = time.time() - 2 * rescue._STAGING_MAX_AGE_SECONDS
    os.utime(stale, (old, old))
    path = _dead_scratch()
    _commit(_clone(upstream, path / "clone"), "f.txt", "unpushed\n", "unpushed")

    assert _sweep() == 1
    assert not tmp_root.exists()
