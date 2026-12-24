"""The last three parity gaps: reconciler, orphan-clone sweep, autoPublish gate.

* **Reconciler** — a watcher exits when it runs out of nudges or the PR looks done, so a
  filed PR whose CI went red AFTERWARDS had nobody driving it. Upstream swept for this
  (``reconcile_failing_crs`` + ``promote_deferred`` + a global cap); the port had no
  equivalent and watchers only started from an explicit route call or ``cr_filed``.
* **Orphan-clone sweep** — a watcher removes its own clone on a clean exit, but a crash
  or a gateway restart leaves a full checkout behind until the disk fills.
* **autoPublish** — upstream could mark a fully-green DRAFT ready-for-review (opt-in,
  off by default); the port dropped it, so every green draft waited on a manual click.

The reconciler is tested by INJECTION (``findings`` + ``status_for``), so no forge or
network is involved.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew.apps.builtins.auto_improvement.backend import pr_watchers as W


@pytest.fixture()
def registry(tmp_path: Path) -> W.PRWatcherRegistry:
    """A registry that never spawns a thread or touches git."""
    return W.PRWatcherRegistry(
        autostart=False, isolate_clone=False, clones_root=str(tmp_path / "clones")
    )


def _pr_number(fp: str) -> int:
    """A PR number derived from the fingerprint by a SALT-FREE digest.

    ``hash()`` on a str is salted per interpreter process, so two fingerprints can
    share one PR url in some processes and not others -- and a test that tells its
    findings apart BY url then fails on that draw alone. Each xdist shard is its own
    process drawing its own salt, so the failure looks like one shard being special.
    sha256 gives the same mapping in every process.
    """
    return int(hashlib.sha256(fp.encode()).hexdigest()[:8], 16) % 9000 + 1


def _finding(fp: str, *, status: str = "filed", pr: str | None = None) -> dict:
    return {
        "fp": fp,
        "status": status,
        "pr": pr if pr is not None else f"https://github.com/o/r/pull/{_pr_number(fp)}",
        "kind": "bug",
        "target": "src/m.py::f",
    }


def _red(**over: object) -> dict:
    base = {"ok": True, "state": "OPEN", "verdict": "PROGRESS", "checks": {"failingCount": 2}}
    base.update(over)
    return base


def _green(**over: object) -> dict:
    base = {
        "ok": True,
        "state": "OPEN",
        "draft": True,
        "verdict": "READY",
        "checks": {"failingCount": 0, "total": 5},
        "unresolvedThreads": 0,
    }
    base.update(over)
    return base


class TestNeedsAttention:
    def test_failing_checks_need_attention(self) -> None:
        assert W._needs_attention(_red()) is True

    def test_blocked_verdict_needs_attention(self) -> None:
        assert W._needs_attention({"ok": True, "verdict": "BLOCKED", "checks": {}}) is True

    def test_a_green_pr_does_not(self) -> None:
        assert W._needs_attention(_green()) is False

    def test_a_merged_or_closed_pr_is_left_alone(self) -> None:
        """Re-driving a finished change would nudge something already decided."""
        assert W._needs_attention(_red(state="MERGED")) is False
        assert W._needs_attention(_red(state="CLOSED")) is False
        assert W._needs_attention(_red(merged=True)) is False

    def test_an_unavailable_status_is_not_actionable(self) -> None:
        assert W._needs_attention({"ok": False}) is False
        assert W._needs_attention({}) is False


class TestReconcile:
    def test_a_red_filed_pr_is_restarted(self, registry: W.PRWatcherRegistry) -> None:
        out = registry.reconcile_failing_prs(
            findings=[_finding("aa")], status_for=lambda _u: _red(), force=True
        )
        assert out["started"] == ["aa"]

    def test_a_green_pr_is_left_alone(self, registry: W.PRWatcherRegistry) -> None:
        out = registry.reconcile_failing_prs(
            findings=[_finding("aa")], status_for=lambda _u: _green(), force=True
        )
        assert out["started"] == []

    def test_a_non_filed_finding_is_ignored(self, registry: W.PRWatcherRegistry) -> None:
        """failed_gate/no_defect have no PR to fix."""
        out = registry.reconcile_failing_prs(
            findings=[_finding("aa", status="failed_gate")],
            status_for=lambda _u: _red(),
            force=True,
        )
        assert out["started"] == []

    def test_a_queued_pr_without_a_url_is_ignored(self, registry: W.PRWatcherRegistry) -> None:
        out = registry.reconcile_failing_prs(
            findings=[_finding("aa", pr="QUEUED:aa")], status_for=lambda _u: _red(), force=True
        )
        assert out["started"] == []

    def test_a_status_fetch_failure_does_not_abort_the_sweep(
        self, registry: W.PRWatcherRegistry
    ) -> None:
        """One unreachable PR must not stop the others being reconciled."""
        calls: list[str] = []

        bad = _finding("bb")

        def _status(url: str) -> dict:
            calls.append(url)
            if url == bad["pr"]:
                raise RuntimeError("forge unreachable")
            return _red()

        out = registry.reconcile_failing_prs(
            findings=[_finding("aa"), bad], status_for=_status, force=True
        )
        assert len(calls) == 2
        assert out["started"] == ["aa"]  # bb's fetch raised and was skipped

    def test_the_sweep_is_rate_limited(self, registry: W.PRWatcherRegistry) -> None:
        first = registry.reconcile_failing_prs(findings=[], status_for=lambda _u: {}, force=False)
        second = registry.reconcile_failing_prs(findings=[], status_for=lambda _u: {}, force=False)
        assert "skipped" not in first
        assert second.get("skipped") == "rate-limited"


class TestConcurrencyCap:
    def test_findings_over_the_cap_are_deferred_not_dropped(
        self, registry: W.PRWatcherRegistry, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The difference between a bounded queue and a lost signal."""
        monkeypatch.setattr(W, "MAX_ACTIVE_WATCHERS", 1)
        # Every registered watcher reports alive so the cap actually binds (the code
        # asks _live_fps, which snapshots threads outside the lock).
        monkeypatch.setattr(registry, "_live_fps", lambda: list(registry._watchers))
        out = registry.reconcile_failing_prs(
            findings=[_finding("aa"), _finding("bbb"), _finding("cccc")],
            status_for=lambda _u: _red(),
            force=True,
        )
        assert len(out["started"]) == 1
        assert len(out["deferredNow"]) == 2
        assert out["deferred"] == 2  # queue DEPTH, distinct from this sweep's list
        assert out["active"] <= 1

    def test_active_summary_reports_the_cap_and_slots(self, registry: W.PRWatcherRegistry) -> None:
        s = registry.active_summary()
        assert s["cap"] == W.MAX_ACTIVE_WATCHERS
        assert s["slots"] == W.MAX_ACTIVE_WATCHERS - s["active"]

    def test_promote_deferred_is_a_noop_with_nothing_queued(
        self, registry: W.PRWatcherRegistry
    ) -> None:
        assert registry.promote_deferred() == 0


class TestOrphanCloneSweep:
    def test_a_clone_with_no_live_watcher_is_removed(self, tmp_path: Path) -> None:
        root = tmp_path / "clones"
        root.mkdir()
        orphan = root / ("a" * 8 + "-" + "0" * 12)
        (orphan / ".git").mkdir(parents=True)
        assert W.sweep_orphan_clones(clones_root=str(root)) == 1
        assert not orphan.exists()

    def test_a_path_this_module_did_not_create_is_never_touched(self, tmp_path: Path) -> None:
        """The sweep deletes directories, so it only matches its own naming scheme."""
        root = tmp_path / "clones"
        root.mkdir()
        for name in ("important-data", "notahash-zzzzzzzzzzzz", "aa-0", "-000000000000"):
            (root / name).mkdir()
        assert W.sweep_orphan_clones(clones_root=str(root)) == 0
        assert len(list(root.iterdir())) == 4

    def test_a_symlink_is_not_followed(self, tmp_path: Path) -> None:
        root = tmp_path / "clones"
        root.mkdir()
        real = tmp_path / "precious"
        real.mkdir()
        (root / ("b" * 8 + "-" + "1" * 12)).symlink_to(real, target_is_directory=True)
        assert W.sweep_orphan_clones(clones_root=str(root)) == 0
        assert real.exists()

    def test_a_missing_root_is_not_an_error(self, tmp_path: Path) -> None:
        assert W.sweep_orphan_clones(clones_root=str(tmp_path / "nope")) == 0

    def test_a_watcher_that_registers_mid_sweep_keeps_its_clone(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """TOCTOU: the sweep snapshots ownership once, releases the lock, then deletes. A
        watcher that registers (and creates its clone) in that gap is NOT in the stale snapshot,
        so a naive sweep deleted an active watcher's tree and lost its unexported work. The fix
        holds `reg._lock` across the final ownership check AND the `rmtree` together
        (`_delete_clone_if_unowned`), so a directory it is about to delete cannot become owned in
        between. Simulated by making that atomic check-and-delete report the directory as owned
        (the watcher that registered in the gap), so the sweep must spare it. Raised by the GPT
        review.
        """
        root = tmp_path / "clones"
        root.mkdir()
        # A directory matching the clone-name shape, holding a repo. The bulk snapshot sees NO
        # live watchers (none are registered), so this directory reaches the removal loop as an
        # apparent orphan — exactly the state after the snapshot but before a mid-sweep register.
        clone = root / ("c" * 8 + "-" + "2" * 12)
        (clone / ".git").mkdir(parents=True)

        # `_delete_clone_if_unowned` is the atomic (lock-held) check-and-delete the removal loop
        # calls. Have it report this directory as still owned (returns False = not deleted) — the
        # watcher that registered inside the lock window — so the sweep spares it.
        def _not_deleted(registry, child):
            return False

        monkeypatch.setattr(W, "_delete_clone_if_unowned", _not_deleted)
        removed = W.sweep_orphan_clones(clones_root=str(root))
        assert removed == 0, "an active watcher's clone was swept despite the in-lock check"
        assert clone.exists(), "the just-registered watcher's clone was deleted mid-sweep"

    def test_the_sweep_still_removes_a_genuinely_unowned_clone_after_the_recheck(
        self, tmp_path: Path
    ) -> None:
        """The recheck must not disable the sweep: a clone no watcher owns at the moment of
        deletion is still reclaimed, or the fix would leak disk without bound."""
        root = tmp_path / "clones"
        root.mkdir()
        orphan = root / ("d" * 8 + "-" + "3" * 12)
        (orphan / ".git").mkdir(parents=True)
        assert W.sweep_orphan_clones(clones_root=str(root)) == 1
        assert not orphan.exists()

    def test_the_ownership_check_and_delete_are_under_one_held_lock(self) -> None:
        """Structural: the residual race was a check-then-release-then-delete. The ownership
        test and the `rmtree` must both be INSIDE a single `with reg._lock:` block, and the
        check must inspect `_threads`/`_watchers` directly rather than calling `is_alive` /
        the bulk helper (which take the same non-reentrant lock and would self-deadlock)."""
        import inspect

        src = inspect.getsource(W._delete_clone_if_unowned)
        lock_at = src.index("with reg._lock:")
        rmtree_at = src.index("rmtree_force(")
        assert lock_at < rmtree_at, "the rmtree is not inside the held lock"
        # The rmtree must not be dedented back out of the `with` block: everything from the lock
        # to the rmtree stays in one block, so no `return`-then-delete-outside pattern.
        between = src[lock_at:rmtree_at]
        assert "reg._lock" not in between.replace(
            "with reg._lock:", "", 1
        ), "the lock is released and re-taken between the check and the delete"
        # Must read thread state directly, not via the lock-taking helpers.
        assert "reg._threads.get(" in src, "does not inspect thread state directly under the lock"
        assert (
            "reg.is_alive(" not in src
        ), "calls is_alive() inside the held non-reentrant lock — self-deadlock"

    def test_a_watcher_registering_during_the_sweep_is_not_swept(self, tmp_path, monkeypatch):
        """Behavioral race check: a watcher whose registration lands WHILE the sweep holds the
        lock (modeled by registering it the instant the sweep inspects `_watchers`) keeps its
        clone. Exercises the real `_delete_clone_if_unowned`, not a stub."""
        import threading

        reg = W.get_registry()
        # ISOLATE the clone root to tmp_path so the sweep sees ONLY this test's directory — the
        # real shared scratch dir may hold stray clone-shaped dirs from other tests, which the
        # sweep would legitimately reclaim and perturb the count.
        root = tmp_path / "clones"
        root.mkdir()
        monkeypatch.setattr(reg, "_clones_root", str(root))
        # Give the racing watcher a real fingerprint and point its clone at a directory the
        # sweep will encounter.
        fp = "racyfp"
        clone = Path(reg._clone_dir(fp))
        clone.parent.mkdir(parents=True, exist_ok=True)
        (clone / ".git").mkdir(parents=True, exist_ok=True)
        # Sweep the clone's OWN root so `_clone_dir(fp)` is the directory under inspection.
        sweep_root = str(clone.parent)

        st = W.WatcherState(fp=fp, pr="https://github.com/o/r/pull/7")
        # A live-looking thread so the ownership predicate treats the watcher as owning its clone.
        live = threading.Thread(target=lambda: __import__("time").sleep(2.0))
        live.start()
        try:
            with reg._lock:
                reg._watchers[fp] = st
                reg._threads[fp] = live
            removed = W.sweep_orphan_clones(clones_root=sweep_root)
            assert clone.exists(), "a live watcher's clone was swept"
            assert removed == 0
        finally:
            with reg._lock:
                reg._watchers.pop(fp, None)
                reg._threads.pop(fp, None)
            live.join(timeout=3.0)


class TestUnexportedWorkSurvivesARestart:
    """A kept clone is the only copy of a pass's commits, and a gateway restart empties the
    registry that said so. ``git`` is a stub; clone setup, teardown and the sweep are real.
    """

    FP = "abc123"
    cwds: list[str]

    @pytest.fixture()
    def root(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
        def _git(*args: str, **_kwargs: object) -> subprocess.CompletedProcess[str]:
            if args[0] == "clone":
                Path(args[-1]).mkdir()
            return subprocess.CompletedProcess(["git", *args], 0, "", "")

        (tmp_path / "shared").mkdir()
        monkeypatch.setattr(W, "_git", _git)
        monkeypatch.setattr(W.PRWatcherRegistry, "_fetch_status", lambda *_a: _red())
        monkeypatch.setattr(W.PRWatcherRegistry, "_export_is_durable", lambda *_a: False)
        return tmp_path / "clones"

    def _watch(
        self, root: Path, monkeypatch: pytest.MonkeyPatch, work: str, max_nudges: int = 1
    ) -> W.WatcherState:
        """Run one watcher to its end in a registry as empty as a new process's."""
        cwds = self.cwds = []

        class Runner:
            def run(self, _prompt: str, *, cwd: str, **_kwargs: object) -> SimpleNamespace:
                cwds.append(cwd)
                (Path(cwd) / work).write_text("the only copy\n", encoding="utf-8")
                return SimpleNamespace(ok=True, text="done")

        reg = W.PRWatcherRegistry(
            runner_factory=Runner, clones_root=str(root), clock=lambda: 1_700_000_000.0
        )
        monkeypatch.setattr(W, "_REGISTRY", reg)
        st = W.WatcherState(
            fp=self.FP,
            pr="https://github.com/o/r/pull/1",
            clone=str(root.parent / "shared"),
            interval_s=0.0,
            max_nudges=max_nudges,
        )
        reg._watchers[self.FP] = st
        reg._run_watcher(st, threading.Event(), None)  # type: ignore[arg-type]
        return st

    @staticmethod
    def _restart(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(W, "_REGISTRY", W.PRWatcherRegistry(clones_root=str(root)))

    def test_the_sweep_after_a_restart_spares_it(
        self, root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        st = self._watch(root, monkeypatch, "fix.py")
        self._restart(root, monkeypatch)
        assert W.sweep_orphan_clones() == 0
        assert [p.parent for p in root.rglob("fix.py")] == [Path(st.clone)]

    def test_a_restart_between_two_passes_spares_it(
        self, root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The restart ends the thread in its wait, so teardown never runs."""
        found: list[int] = []

        def _killed_in_wait(*_args: object) -> bool:
            self._restart(root, monkeypatch)
            W.sweep_orphan_clones()
            found.append(len(list(root.rglob("fix.py"))))
            return True

        monkeypatch.setattr(W.PRWatcherRegistry, "_wait", _killed_in_wait)
        self._watch(root, monkeypatch, "fix.py", max_nudges=2)
        assert found == [1]

    def test_a_new_watcher_for_the_same_pr_spares_it(
        self, root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A new watcher starts from a fresh clone and clears that clone's path first."""
        self._watch(root, monkeypatch, "fix.py")
        monkeypatch.setattr(W.PRWatcherRegistry, "_export_is_durable", lambda *_a: True)
        self._watch(root, monkeypatch, "second.py")
        assert len(list(root.rglob("fix.py"))) == 1
        assert list(root.rglob("second.py")) == []

    def test_every_pass_of_a_watcher_works_at_the_same_path(
        self, root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A virtualenv the agent built in the clone names that path."""
        st = self._watch(root, monkeypatch, "fix.py", max_nudges=2)
        assert st.nudges == 2
        assert len(set(self.cwds)) == 1
        assert list(root.iterdir()) == [Path(st.clone)]  # renamed at the end, no marker left

    @pytest.fixture()
    def held(self, root: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
        """A kept clone whose every rename was refused, left behind by an ended process."""

        def _refuse(*_args: object, **_kwargs: object) -> None:
            raise PermissionError("in use")

        monkeypatch.setattr(W, "rename_with_retry", _refuse)
        clone = Path(self._watch(root, monkeypatch, "fix.py").clone)
        self._restart(root, monkeypatch)
        return clone

    def test_the_sweep_spares_a_clone_that_could_not_be_renamed(
        self, root: Path, held: Path
    ) -> None:
        assert W.sweep_orphan_clones() == 0
        assert (held / "fix.py").is_file()

    def test_a_new_watcher_refuses_to_clear_a_clone_that_still_cannot_be_renamed(
        self, root: Path, held: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        st = self._watch(root, monkeypatch, "second.py")
        assert (held / "fix.py").is_file()
        assert st.status == W.STATUS_ERROR
        assert "holds unexported work" in st.last_note
        assert list(root.rglob("second.py")) == []

    def test_a_new_watcher_renames_it_once_the_file_is_closed(
        self, root: Path, held: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(W, "rename_with_retry", os.rename)
        monkeypatch.setattr(W.PRWatcherRegistry, "_export_is_durable", lambda *_a: True)
        self._watch(root, monkeypatch, "second.py")
        (kept,) = root.iterdir()  # the new clone and the marker are gone
        assert kept.name.startswith(f"{held.name}.") and kept.name.endswith(".kept")
        assert (kept / "fix.py").is_file()

    def test_a_pass_that_raises_leaves_the_marker_when_the_rename_is_refused(
        self, root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def _pass(_reg: object, st: W.WatcherState, *_args: object) -> bool:
            st.unexported_work = True
            raise RuntimeError("late failure")

        def _refuse(*_args: object) -> None:
            raise PermissionError("in use")

        monkeypatch.setattr(W.PRWatcherRegistry, "_run_agent_pass", _pass)
        monkeypatch.setattr(W, "rename_with_retry", _refuse)
        st = self._watch(root, monkeypatch, "fix.py")
        self._restart(root, monkeypatch)
        assert W.sweep_orphan_clones() == 0
        assert Path(st.clone).is_dir()

    def test_a_marker_that_cannot_be_written_is_logged(
        self,
        root: Path,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        def _refuse(*_args: object, **_kwargs: object) -> None:
            raise PermissionError("in use")

        monkeypatch.setattr(W, "rename_with_retry", _refuse)
        monkeypatch.setattr(W.Path, "touch", _refuse)
        st = self._watch(root, monkeypatch, "fix.py")
        assert (Path(st.clone) / "fix.py").is_file()
        assert "no keep marker for" in caplog.text


class TestAutoPublishGate:
    def test_a_fully_green_draft_is_publishable(self) -> None:
        allowed, reason = W.auto_publish_gate(_green())
        assert allowed is True and "green" in reason

    @pytest.mark.parametrize(
        "status,why",
        [
            (_green(draft=False), "not a draft"),
            (_green(verdict="PROGRESS"), "CI still running"),
            (_green(verdict="BLOCKED"), "hard problem"),
            (_green(checks={"failingCount": 1, "total": 3}), "failing checks"),
            (_green(checks={"failingCount": 0, "total": 0}), "no checks ran"),
            (_green(unresolvedThreads=2), "unresolved review threads"),
            (_green(state="MERGED"), "already merged"),
            ({"ok": False}, "status unavailable"),
            ({}, "no data"),
        ],
    )
    def test_anything_short_of_green_is_refused(self, status: dict, why: str) -> None:
        """Fail-CLOSED: a wrong 'yes' publishes an unvouched change; a wrong 'no' costs
        one click."""
        allowed, _ = W.auto_publish_gate(status)
        assert allowed is False, f"should refuse when {why}"

    def test_publish_is_skipped_while_the_flag_is_off(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(W, "auto_publish_enabled", lambda: False)
        ok, reason = W.publish_if_authorized("https://github.com/o/r/pull/1", _green())
        assert ok is False and "disabled" in reason

    def test_the_flag_alone_does_not_publish_a_red_pr(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Two independent conditions: the flag AND the gate."""
        monkeypatch.setattr(W, "auto_publish_enabled", lambda: True)
        called: list[tuple] = []
        monkeypatch.setattr(W, "_gh", lambda *a, **k: called.append(a))
        ok, _ = W.publish_if_authorized("https://github.com/o/r/pull/1", _red())
        assert ok is False and called == []

    def test_publishing_only_ever_runs_pr_ready(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Never merge, never enable auto-merge."""
        import subprocess as sp

        monkeypatch.setattr(W, "auto_publish_enabled", lambda: True)
        seen: list[tuple] = []

        def _fake_gh(*args: str, **_kw: object) -> sp.CompletedProcess:
            seen.append(args)
            return sp.CompletedProcess(args=list(args), returncode=0, stdout="", stderr="")

        monkeypatch.setattr(W, "_gh", _fake_gh)
        ok, _ = W.publish_if_authorized("https://github.com/o/r/pull/7", _green())
        assert ok is True
        assert seen == [("pr", "ready", "https://github.com/o/r/pull/7")]
        assert not any("merge" in a for call in seen for a in call)

    def test_a_gh_failure_is_reported_not_raised(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import subprocess as sp

        monkeypatch.setattr(W, "auto_publish_enabled", lambda: True)
        monkeypatch.setattr(
            W,
            "_gh",
            lambda *a, **k: sp.CompletedProcess(
                args=list(a), returncode=1, stdout="", stderr="no auth"
            ),
        )
        ok, reason = W.publish_if_authorized("https://github.com/o/r/pull/7", _green())
        assert ok is False and "gh pr ready failed" in reason


class TestAutoPublishIsActuallyReachable:
    """`autoPublish` was a DEAD SWITCH: `publish_if_authorized` had no production caller, so
    turning the config key on left green drafts untouched. Raised by review of this branch.

    The reconcile sweep is the right home — it already fetches each PR's status, and the
    branch it takes for a PR that needs no fixing is exactly the one a fully-green draft
    lands in.
    """

    def test_the_sweep_calls_publish_for_a_healthy_pr(self, monkeypatch) -> None:
        from kiro_crew.apps.builtins.auto_improvement.backend import pr_watchers

        seen: list[str] = []

        def _record(pr: str, status: dict) -> tuple[bool, str]:
            seen.append(pr)
            return True, "green"

        monkeypatch.setattr(pr_watchers, "publish_if_authorized", _record)
        reg = pr_watchers.PRWatcherRegistry()
        monkeypatch.setattr(reg, "_should_reconcile", lambda: True, raising=False)
        healthy = {
            "ok": True,
            "state": "OPEN",
            "draft": True,
            "verdict": "READY",
            "checks": {"failingCount": 0, "total": 3},
            "unresolvedThreads": 0,
        }
        out = reg.reconcile_failing_prs(
            findings=[{"fp": "abc", "pr": "https://github.com/o/r/pull/1", "status": "filed"}],
            status_for=lambda _url: healthy,
        )
        assert seen == ["https://github.com/o/r/pull/1"], "the sweep never tried to publish"
        assert out.get("published") == ["abc"]

    def test_a_publish_fault_does_not_fail_the_sweep(self, monkeypatch) -> None:
        """One bad PR must not stop the reconcile pass."""
        from kiro_crew.apps.builtins.auto_improvement.backend import pr_watchers

        def _boom(pr, status):
            raise RuntimeError("gh exploded")

        monkeypatch.setattr(pr_watchers, "publish_if_authorized", _boom)
        reg = pr_watchers.PRWatcherRegistry()
        healthy = {
            "ok": True,
            "state": "OPEN",
            "draft": True,
            "verdict": "READY",
            "checks": {"failingCount": 0, "total": 3},
            "unresolvedThreads": 0,
        }
        out = reg.reconcile_failing_prs(
            findings=[{"fp": "abc", "pr": "https://github.com/o/r/pull/1", "status": "filed"}],
            status_for=lambda _url: healthy,
        )
        assert isinstance(out, dict)  # swept without raising

    def test_publish_is_wired_from_the_reconcile_path(self) -> None:
        """Structural: the call must exist in production code, not only in tests."""
        import inspect

        from kiro_crew.apps.builtins.auto_improvement.backend import pr_watchers

        src = inspect.getsource(pr_watchers.PRWatcherRegistry.reconcile_failing_prs)
        assert "publish_if_authorized(" in src, "autoPublish is a dead switch again"


class TestReconcileUsesTheConfiguredClone:
    """A watcher the reconcile (or the deferred queue) starts must get the
    configured shared clone and base branch, as the Start route's watcher does. With an
    empty clone the first fix pass refused isolation and the watcher ended in error."""

    @staticmethod
    def _configure(tmp_path: Path, **extra: object) -> str:
        from kiro_crew.apps.builtins.auto_improvement.backend import store

        shared = str(tmp_path / "shared")
        store.write_json_atomic(store.config_path(), {"clone": shared, **extra})
        return shared

    def test_a_reconciled_watcher_gets_the_clone_and_base_branch(
        self, registry: W.PRWatcherRegistry, tmp_path: Path
    ) -> None:
        shared = self._configure(tmp_path, branch="origin/dev")
        out = registry.reconcile_failing_prs(
            findings=[_finding("aa")], status_for=lambda _u: _red(), force=True
        )
        assert out["started"] == ["aa"]
        st = registry._watchers["aa"]
        assert (st.clone, st.base_ref) == (shared, "origin/dev")

    def test_the_base_branch_defaults_like_the_start_route(
        self, registry: W.PRWatcherRegistry, tmp_path: Path
    ) -> None:
        self._configure(tmp_path)
        registry.reconcile_failing_prs(
            findings=[_finding("aa")], status_for=lambda _u: _red(), force=True
        )
        assert registry._watchers["aa"].base_ref == "origin/main"

    def test_a_promoted_deferred_watcher_gets_the_clone(
        self, registry: W.PRWatcherRegistry, tmp_path: Path
    ) -> None:
        shared = self._configure(tmp_path)
        registry._defer({"fp": "dd", "pr": "https://github.com/o/r/pull/7"})
        assert registry.promote_deferred() == 1
        assert registry._watchers["dd"].clone == shared

    def test_the_isolated_clone_is_made_from_the_configured_clone(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The fix pass reads the shared clone off the watcher (``_run_watcher`` passes
        ``st.clone``), so the reconcile-started watcher must hand it the real path."""
        shared = self._configure(tmp_path)
        calls: list[tuple[str, str]] = []

        def _setup(shared_clone: str, dest: str, **kw: str) -> tuple[str, str]:
            calls.append((shared_clone, kw.get("base_ref", "")))
            return dest, ""

        monkeypatch.setattr(W, "setup_isolated_clone", _setup)
        reg = W.PRWatcherRegistry(
            autostart=False, isolate_clone=True, clones_root=str(tmp_path / "clones")
        )
        reg.reconcile_failing_prs(
            findings=[_finding("aa")], status_for=lambda _u: _red(), force=True
        )
        st = reg._watchers["aa"]
        _clone, ok = reg._ensure_clone(st, st.clone, _red())
        assert ok is True
        assert calls == [(shared, "origin/main")]

    def test_a_terminal_watcher_is_not_reported_as_started_again(
        self, registry: W.PRWatcherRegistry, tmp_path: Path
    ) -> None:
        """``start`` returns the existing error entry unchanged, so nothing new runs; the
        sweep must not list that PR under ``started`` on every poll."""
        self._configure(tmp_path)
        first = registry.reconcile_failing_prs(
            findings=[_finding("aa")], status_for=lambda _u: _red(), force=True
        )
        assert first["started"] == ["aa"]
        registry._set(registry._watchers["aa"], status=W.STATUS_ERROR, note="boom")
        again = registry.reconcile_failing_prs(
            findings=[_finding("aa")], status_for=lambda _u: _red(), force=True
        )
        assert again["started"] == []

    def test_the_export_base_is_the_base_the_clone_fetched(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """With no branch configured the watcher starts on ``origin/main``; a PR whose live
        base is ``develop`` fetches ``develop``, so the patch export must diff against it,
        not against a ``main`` the clone may not hold."""
        self._configure(tmp_path)
        monkeypatch.setattr(W, "setup_isolated_clone", lambda _s, dest, **_k: (dest, ""))
        reg = W.PRWatcherRegistry(
            autostart=False, isolate_clone=True, clones_root=str(tmp_path / "clones")
        )
        reg.reconcile_failing_prs(
            findings=[_finding("aa")], status_for=lambda _u: _red(), force=True
        )
        st = reg._watchers["aa"]
        assert st.base_ref == "origin/main"
        reg._ensure_clone(st, st.clone, _red(baseBranch="develop"))
        assert W.PRWatcherRegistry._base_rev(st) == "refs/remotes/origin/develop"
