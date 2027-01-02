"""Regression tests for atomic runs-registry persistence (Track A, bug 1).

Covers taskrunner._persist_runs / _load_runs:
- writes are atomic (temp + fsync + os.replace) so a crash can't truncate,
- a corrupt/truncated registry is NOT silently discarded — it is surfaced
  loudly (logged at error) and preserved as a ``.corrupt`` sidecar,
- a missing registry seeds a fresh (empty) run set without error.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
import types
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from kiro_crew import atomic_write, platform_compat
from kiro_crew import taskrunner as taskrunner_facade
from kiro_crew.config import paths
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.history import ConversationLog
from kiro_crew.session_work_dir import data_home_id
from kiro_crew.task_planner import update_plan_tasks
from kiro_crew.taskrunner import Step, StepStatus, TaskRun, TaskRunner
from kiro_crew.taskrunner_parts import run_registry
from kiro_crew.testing.wait import await_until
from kiro_crew.workflow_memory import TaskSnapshotError


def _make_runner(work_dir: Path, workspace_dir: str = "") -> TaskRunner:
    return TaskRunner(
        sessions=MagicMock(), auto_test=False, work_dir=work_dir, workspace_dir=workspace_dir
    )


def _make_run(task_id: str = "t1") -> TaskRun:
    return TaskRun(
        spec_path="/tmp/TASK.md",
        spec_content="# demo",
        task_id=task_id,
        name="demo run",
        status="paused",
        source="text",
        work_dir="/tmp",
        tasks=[
            Step(index=0, title="step one", description="do it", status=StepStatus.PENDING),
        ],
    )


class TestPersistRoundTrip:
    def test_resume_hint_round_trips(self, tmp_path: Path) -> None:
        """An ambiguous-delivery resume hint set on a crash-recovery retry must
        survive a gateway restart, or a restore returns the task to a verbatim
        replay of a possibly-executed step."""
        runner = _make_runner(tmp_path)
        run = _make_run()
        run.tasks[0].resume_hint = "Do NOT restart; inspect current state first."
        runner._runs[run.task_id] = run
        runner._persist_runs()

        reloaded = _make_runner(tmp_path)
        reloaded._load_runs()
        back = reloaded._runs["t1"].tasks[0]
        assert back.resume_hint == "Do NOT restart; inspect current state first."

    def test_persist_writes_valid_json(self, tmp_path: Path) -> None:
        runner = _make_runner(tmp_path)
        runner._runs[_make_run().task_id] = _make_run()
        runner._persist_runs()

        runs_file = tmp_path / "runs.json"
        assert runs_file.exists()
        data = json.loads(runs_file.read_text(encoding="utf-8"))
        assert isinstance(data, list)
        assert data[0]["task_id"] == "t1"

    def test_persist_leaves_no_temp_files(self, tmp_path: Path) -> None:
        runner = _make_runner(tmp_path)
        runner._runs["t1"] = _make_run()
        runner._persist_runs()
        # Atomic write must clean up its temp file after os.replace.
        assert list(tmp_path.glob("*.tmp")) == []

    def test_round_trip_reloads_run(self, tmp_path: Path) -> None:
        runner = _make_runner(tmp_path)
        runner._runs["t1"] = _make_run()
        runner._persist_runs()

        reloaded = _make_runner(tmp_path)
        reloaded._load_runs()
        assert "t1" in reloaded._runs
        assert reloaded._runs["t1"].status == "paused"
        assert reloaded._runs["t1"].tasks[0].title == "step one"


class TestGitWorkspaceIdentitySurvivesRestart:
    """`work_dir` alone does not describe a run's git workspace.

    ``git_coord.init_workspace()`` OVERWRITES ``work_dir`` with the worktree
    path, so restoring only ``work_dir`` leaves a run pointed AT a worktree
    while every field saying which worktree it is came back empty -- and
    ``git_enabled`` came back at its ``True`` default. ``git_coord`` reads all
    six of these after a restart: ``git_enabled`` gates every git op,
    ``branch_name`` gates retry's workspace validation, ``worktree_path`` +
    ``repo_root`` drive cleanup and recovery, ``base_branch`` is the range for
    the step-diff summary, and ``commit_hashes`` is what a revert pops.
    """

    def _git_run(self, task_id: str = "g1") -> TaskRun:
        run = _make_run(task_id)
        run.work_dir = "/repos/proj/../.kirocrew-work/g1"
        run.branch_name = "kirocrew/task/g1"
        run.base_branch = "main"
        run.worktree_path = "/repos/.kirocrew-work/g1"
        run.repo_root = "/repos/proj"
        run.git_enabled = True
        run.commit_hashes = ["abc1234", "def5678"]
        return run

    def test_every_git_field_round_trips(self, tmp_path: Path) -> None:
        runner = _make_runner(tmp_path)
        runner._runs["g1"] = self._git_run()
        runner._persist_runs()

        reloaded = _make_runner(tmp_path)
        reloaded._load_runs()
        back = reloaded._runs["g1"]

        assert back.branch_name == "kirocrew/task/g1"
        assert back.base_branch == "main"
        assert back.worktree_path == "/repos/.kirocrew-work/g1"
        assert back.repo_root == "/repos/proj"
        assert back.git_enabled is True
        assert back.commit_hashes == ["abc1234", "def5678"]

    def test_a_restored_run_still_gates_retry_validation(self, tmp_path: Path) -> None:
        """The consequence that matters: `retry_from_task` skips workspace
        validation entirely when `branch_name` is empty, so losing it across a
        restart silently re-opened the very defect the validation was added for
        -- steps dispatching against a worktree nothing had checked."""
        runner = _make_runner(tmp_path)
        runner._runs["g1"] = self._git_run()
        runner._persist_runs()

        reloaded = _make_runner(tmp_path)
        reloaded._load_runs()

        assert reloaded._runs["g1"].branch_name, (
            "branch_name did not survive the restart, so retry's "
            "`if run.branch_name and not await workspace_is_valid(run)` guard "
            "short-circuits and never validates the workspace"
        )

    def test_a_legacy_entry_does_not_enable_git_without_an_identity(self, tmp_path: Path) -> None:
        """An entry written before these fields were persisted carries none of
        them. `git_enabled` must NOT come back at its `True` default there: git
        ops enabled while nothing records which worktree they target is the one
        combination this must not reconstruct. Falling back to "no git
        coordination" is the documented behaviour for a workspace git cannot be
        pointed at."""
        runner = _make_runner(tmp_path)
        runner._runs["g1"] = self._git_run()
        runner._persist_runs()

        runs_file = tmp_path / "runs.json"
        data = json.loads(runs_file.read_text(encoding="utf-8"))
        for key in (
            "branch_name",
            "base_branch",
            "worktree_path",
            "repo_root",
            "git_enabled",
            "commit_hashes",
        ):
            data[0].pop(key, None)
        runs_file.write_text(json.dumps(data), encoding="utf-8")

        reloaded = _make_runner(tmp_path)
        reloaded._load_runs()
        back = reloaded._runs["g1"]

        assert back.git_enabled is False
        assert back.worktree_path == ""
        assert back.branch_name == ""
        assert back.commit_hashes == []

    def test_an_explicit_git_enabled_false_is_honoured(self, tmp_path: Path) -> None:
        """A non-git run (`git_enabled=False` from the start, run in place) must
        stay disabled -- the fallback only applies when the value is absent."""
        runner = _make_runner(tmp_path)
        plain = _make_run("g2")
        plain.git_enabled = False
        runner._runs["g2"] = plain
        runner._persist_runs()

        reloaded = _make_runner(tmp_path)
        reloaded._load_runs()
        assert reloaded._runs["g2"].git_enabled is False


class TestLessonsLearnedSurvivesRestart:
    """`lessons_learned` is produced once and cannot be recomputed.

    ``_extract_lesson`` appends a rule to ``run.lessons_learned`` after an LLM
    call, once per lesson-yielding step, during execution. Nothing rebuilds it
    on load: the lesson TEXT is separately durable in the lesson/vector store,
    but that store is a global corpus keyed by category, so the per-run
    attribution is the part that only ``runs.json`` holds.

    Two consumers read it after a restart -- the dashboard status payload
    (``task_reporter.build_status``, which ``handlers/taskrunner.py`` then
    redacts element-wise) and the to-chat continuation prompt's "Lessons
    Learned" section (``handlers/taskrunner.py:473``). Both go silently empty
    for every run that outlived a gateway restart.
    """

    def _lessons_run(self, task_id: str = "l1") -> TaskRun:
        run = _make_run(task_id)
        run.lessons_learned = [
            "Run the migration before seeding fixtures",
            "The flake was a shared tmp dir, not a race",
        ]
        return run

    def test_lessons_learned_round_trips(self, tmp_path: Path) -> None:
        runner = _make_runner(tmp_path)
        runner._runs["l1"] = self._lessons_run()
        runner._persist_runs()

        reloaded = _make_runner(tmp_path)
        reloaded._load_runs()

        assert reloaded._runs["l1"].lessons_learned == [
            "Run the migration before seeding fixtures",
            "The flake was a shared tmp dir, not a race",
        ]

    def test_the_status_payload_still_carries_the_lessons_after_a_restart(
        self, tmp_path: Path
    ) -> None:
        """The consequence that matters: `build_status` publishes
        `lessons_learned` for every run, and `api_taskrunner_status` redacts
        each element before it reaches the dashboard. A restart turned that
        into an empty list, so the section the UI renders disappeared with no
        error anywhere."""
        runner = _make_runner(tmp_path)
        runner._runs["l1"] = self._lessons_run()
        runner._persist_runs()

        reloaded = _make_runner(tmp_path)
        reloaded._load_runs()
        payload = reloaded.status()
        entry = next(r for r in payload["runs"] if r["task_id"] == "l1")

        assert entry["lessons_learned"] == [
            "Run the migration before seeding fixtures",
            "The flake was a shared tmp dir, not a race",
        ]

    def test_a_legacy_entry_without_the_key_loads_as_no_lessons(self, tmp_path: Path) -> None:
        """An entry written before this field was persisted carries no key.
        The default is the empty list -- the same thing the reader saw before,
        so no legacy entry changes meaning."""
        runner = _make_runner(tmp_path)
        runner._runs["l1"] = self._lessons_run()
        runner._persist_runs()

        runs_file = tmp_path / "runs.json"
        data = json.loads(runs_file.read_text(encoding="utf-8"))
        data[0].pop("lessons_learned", None)
        runs_file.write_text(json.dumps(data), encoding="utf-8")

        reloaded = _make_runner(tmp_path)
        reloaded._load_runs()
        assert reloaded._runs["l1"].lessons_learned == []

    def test_a_run_that_learned_nothing_stays_empty(self, tmp_path: Path) -> None:
        """Negative control: persisting the field must not manufacture one."""
        runner = _make_runner(tmp_path)
        runner._runs["l2"] = _make_run("l2")
        runner._persist_runs()

        reloaded = _make_runner(tmp_path)
        reloaded._load_runs()
        assert reloaded._runs["l2"].lessons_learned == []


class TestLoadRunsResilience:
    def test_missing_file_seeds_fresh(self, tmp_path: Path) -> None:
        runner = _make_runner(tmp_path)
        # No runs.json on disk.
        runner._load_runs()
        assert runner._runs == {}

    def test_corrupt_file_not_silently_discarded(self, tmp_path: Path, caplog) -> None:
        # A truncated/partial write left behind by a crash mid-persist.
        runs_file = tmp_path / "runs.json"
        runs_file.write_text('[{"task_id": "t1", "spec_pa', encoding="utf-8")

        runner = _make_runner(tmp_path)
        with caplog.at_level("ERROR"):
            runner._load_runs()

        # State is NOT silently dropped: the corruption is surfaced loudly and
        # the bad file is preserved for recovery rather than overwritten/empty.
        assert runner._runs == {}
        assert any("corrupt" in r.message.lower() for r in caplog.records)
        assert (tmp_path / "runs.json.corrupt").exists()
        # Original path was moved aside (so the next persist starts clean).
        assert not runs_file.exists()

    def test_unreadable_file_does_not_prevent_startup(
        self, tmp_path: Path, monkeypatch, caplog
    ) -> None:
        # An existing but unreadable registry (permission error / transient
        # Windows sharing violation) must NOT raise out of _load_runs — that
        # is called from TaskRunner.__init__ and would otherwise block startup.
        runs_file = tmp_path / "runs.json"
        runs_file.write_text("[]", encoding="utf-8")

        orig_read_text = Path.read_text

        def boom(self, *args, **kwargs):  # type: ignore[no-untyped-def]
            if self.name == "runs.json":
                raise PermissionError("locked")
            return orig_read_text(self, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", boom)
        with caplog.at_level("ERROR"):
            runner = _make_runner(tmp_path)  # __init__ -> _load_runs; must not raise

        assert runner._runs == {}
        assert any("failed to read" in r.message.lower() for r in caplog.records)
        # File is left untouched (NOT moved to .corrupt) so a later successful
        # read can still recover it.
        assert runs_file.exists()
        assert not (tmp_path / "runs.json.corrupt").exists()

    @staticmethod
    def _hold_runs_json(monkeypatch, failures: int | None = None) -> list[str]:
        """Fail the rename of runs.json like a Windows sharing violation; return the attempts."""
        attempts: list[str] = []
        real_replace = os.replace

        def replace(src, dst, *args, **kwargs):  # type: ignore[no-untyped-def]
            if Path(src).name == "runs.json":
                attempts.append(str(dst))
                if failures is None or len(attempts) <= failures:
                    raise PermissionError(13, "sharing violation", str(src))
            return real_replace(src, dst, *args, **kwargs)

        monkeypatch.setattr(os, "replace", replace)
        return attempts

    def test_corrupt_file_held_open_is_fenced_and_survives(
        self, tmp_path: Path, monkeypatch, caplog
    ) -> None:
        # Windows: another process holds runs.json without delete sharing, so the
        # rename to .corrupt fails. The corrupt bytes are the only copy, so the
        # next snapshot must not write over them.
        runs_file = tmp_path / "runs.json"
        original = b'[{"run_id": "r-1", "tasks": [ TRUNCATED'
        runs_file.write_bytes(original)
        attempts = self._hold_runs_json(monkeypatch)

        runner = _make_runner(tmp_path)
        with caplog.at_level("ERROR"):
            runner._load_runs()

        assert attempts
        assert runner._runs == {}
        assert runner._snapshot_recovery_incomplete is True
        assert not (tmp_path / "runs.json.corrupt").exists()
        assert not any("preserved as" in r.getMessage() for r in caplog.records)
        with pytest.raises(TaskSnapshotError):
            runner._commit_snapshot(runner._next_persist_seq(), "[]")
        assert runs_file.read_bytes() == original

    def test_corrupt_file_rename_is_retried_on_windows(self, tmp_path: Path, monkeypatch) -> None:
        # A short scan that releases the file must not cost the registry its sidecar.
        runs_file = tmp_path / "runs.json"
        original = b'[{"run_id": "r-1", "tasks": ['
        runs_file.write_bytes(original)
        monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
        # Rebind atomic_write's own `time` name so only its backoff sleep is stubbed.
        clock = types.SimpleNamespace(**{n: getattr(time, n) for n in dir(time) if n[:2] != "__"})
        clock.sleep = lambda _s: None
        monkeypatch.setattr(atomic_write, "time", clock)
        attempts = self._hold_runs_json(monkeypatch, failures=2)

        runner = _make_runner(tmp_path)
        runner._load_runs()

        assert len(attempts) == 3
        assert runner._snapshot_recovery_incomplete is False
        assert (tmp_path / "runs.json.corrupt").read_bytes() == original
        assert not runs_file.exists()

    def test_corrupt_file_preserved_message_names_the_sidecar(self, tmp_path: Path, caplog) -> None:
        (tmp_path / "runs.json").write_text("[{", encoding="utf-8")
        runner = _make_runner(tmp_path)
        with caplog.at_level("ERROR"):
            runner._load_runs()

        assert runner._snapshot_recovery_incomplete is False
        assert any("preserved as" in r.getMessage() for r in caplog.records)


class TestRegistryPerDataHome:
    def test_homes_sharing_the_default_workspace_list_only_their_own_runs(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """Two data homes with no workspace of their own share one task runner folder
        in the per-user default root; after a restart each lists only its own run."""
        monkeypatch.setattr(paths, "_default_workspace_base", lambda: tmp_path / "base")
        work_dir = tmp_path / "base" / "kirocrew-workspace" / "taskrunner_main"
        work_dir.mkdir(parents=True)
        homes = {"a1": tmp_path / "home_a", "b1": tmp_path / "home_b"}
        for task_id, home in homes.items():
            monkeypatch.setenv("KIROCREW_HOME", str(home))
            runner = _make_runner(work_dir)
            assert runner._runs == {}
            runner._runs[task_id] = _make_run(task_id)
            runner._persist_runs()
        for task_id, home in homes.items():
            monkeypatch.setenv("KIROCREW_HOME", str(home))
            runner = _make_runner(work_dir)
            assert set(runner._runs) == {task_id}
            # The name carries the same home identity as a run-dir marker.
            assert runner._runs_path() == work_dir / f"runs-{data_home_id()}.json"
        # A work dir outside the shared root (a pod's own workspace) keeps runs.json.
        assert _make_runner(tmp_path)._runs_path() == tmp_path / "runs.json"

        # The default home keeps the registry it has always had.
        monkeypatch.setattr(paths, "_default_home", lambda: homes["a1"])
        monkeypatch.setenv("KIROCREW_HOME", str(homes["a1"]))
        assert _make_runner(work_dir)._runs_path() == work_dir / "runs.json"
        # So does an install with no KIROCREW_HOME at all.
        monkeypatch.delenv("KIROCREW_HOME")
        assert run_registry._home_runs_file(work_dir, "runs.json") == "runs.json"

    def test_a_write_keeps_the_file_loaded_when_the_default_base_moves(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """A volume mounting over the default base after boot must not send this
        home's next snapshot onto the shared ``runs.json``."""
        monkeypatch.setattr(paths, "_default_workspace_base", lambda: tmp_path / "base")
        work_dir = tmp_path / "base" / "kirocrew-workspace" / "taskrunner_main"
        work_dir.mkdir(parents=True)
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home_a"))
        runner = _make_runner(work_dir)
        monkeypatch.setattr(paths, "_default_workspace_base", lambda: tmp_path / "mounted")
        runner._runs["a1"] = _make_run("a1")
        runner._persist_runs()
        assert not (work_dir / "runs.json").exists()
        assert (work_dir / f"runs-{data_home_id()}.json").exists()

    @staticmethod
    def _set_live_workspace(runner: TaskRunner, workspace_dir: Path) -> None:
        """Drive the real run-entry re-read with ``taskrunner.workspace_dir`` set."""
        cfg = KiroCrewConfig()
        cfg.taskrunner.workspace_dir = str(workspace_dir)
        runner._config_baseline = (0, "", (), False)
        with patch("kiro_crew.taskrunner.live.snapshot", return_value=cfg):
            runner._refresh_from_config()
        assert runner._work_dir == workspace_dir.resolve()

    def test_a_live_workspace_on_the_same_folder_never_writes_over_runs_json(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """Setting ``taskrunner.workspace_dir`` to the shared folder while running keeps
        writing the per-home file this runner loaded, so the default home's
        ``runs.json`` there, which it never read, is not overwritten, and a restart
        with the saved setting lists the run again."""
        monkeypatch.setattr(paths, "_default_workspace_base", lambda: tmp_path / "base")
        work_dir = tmp_path / "base" / "kirocrew-workspace" / "taskrunner_main"
        work_dir.mkdir(parents=True)
        shared = work_dir / "runs.json"
        shared.write_text('[{"task_id": "default-home-run"}]', encoding="utf-8")
        before = shared.read_bytes()
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home_a"))
        runner = _make_runner(work_dir)
        self._set_live_workspace(runner, work_dir)
        runner._runs["a1"] = _make_run("a1")
        runner._persist_runs()
        assert shared.read_bytes() == before
        # A restart with that saved setting reads the same per-home file back.
        restarted = _make_runner(work_dir, workspace_dir=str(work_dir))
        assert set(restarted._runs) == {"a1"}
        assert shared.read_bytes() == before

    def test_a_live_move_to_a_new_folder_keeps_the_registry_where_it_is(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """Moving the workspace while running leaves the registry in Kiro Crew's own
        folder, so the run is listed after a restart with either setting."""
        monkeypatch.setattr(paths, "_default_workspace_base", lambda: tmp_path / "base")
        work_dir = tmp_path / "base" / "kirocrew-workspace" / "taskrunner_main"
        work_dir.mkdir(parents=True)
        chosen = tmp_path / "chosen"
        chosen.mkdir()
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home_a"))
        runner = _make_runner(work_dir)
        self._set_live_workspace(runner, chosen)
        runner._runs["a1"] = _make_run("a1")
        runner._persist_runs()
        assert list(chosen.iterdir()) == []
        for setting in (str(chosen), ""):
            assert set(_make_runner(work_dir, workspace_dir=setting)._runs) == {"a1"}

    def test_a_volume_mounting_later_keeps_the_name_a_restart_reads(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """On macOS the default base moves to ``/Volumes/workplace`` once it mounts.
        A folder under the home base keeps its per-home name, so a restart configured
        onto that folder after the mount lists the run the runner saved there."""
        home_base = tmp_path / "user" / "workplace"
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "user"))
        monkeypatch.setattr(paths, "_default_workspace_base", lambda: home_base)
        work_dir = home_base / "kirocrew-workspace" / "taskrunner_main"
        work_dir.mkdir(parents=True)
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home_a"))
        runner = TaskRunner(sessions=MagicMock(), auto_test=False, workspace_dir=str(work_dir))
        runner._runs["a1"] = _make_run("a1")
        runner._persist_runs()
        monkeypatch.setattr(paths, "_default_workspace_base", lambda: tmp_path / "Volumes")
        restarted = TaskRunner(sessions=MagicMock(), auto_test=False, workspace_dir=str(work_dir))
        assert set(restarted._runs) == {"a1"}

    def test_a_configured_shared_folder_is_named_by_home_and_never_overwritten(
        self, tmp_path: Path, monkeypatch, caplog
    ) -> None:
        """The registry name depends only on the data home and the folder, so a
        ``taskrunner.workspace_dir`` naming the shared folder still gets this home's
        own file. The default home's ``runs.json`` there is never written, and the
        start logs its path, since this home's list does not show those runs."""
        monkeypatch.setattr(paths, "_default_workspace_base", lambda: tmp_path / "base")
        chosen = tmp_path / "base" / "kirocrew-workspace" / "chosen"
        chosen.mkdir(parents=True)
        shared = chosen.resolve() / "runs.json"
        shared.write_text('[{"task_id": "default-home-run"}]', encoding="utf-8")
        before = shared.read_bytes()
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home_a"))
        with caplog.at_level(logging.WARNING, logger="kiro_crew.taskrunner"):
            runner = TaskRunner(sessions=MagicMock(), auto_test=False, workspace_dir=str(chosen))
        assert str(shared) in caplog.text
        assert runner._runs_path() == chosen.resolve() / f"runs-{data_home_id()}.json"
        runner._runs["a1"] = _make_run("a1")
        runner._persist_runs()
        assert shared.read_bytes() == before

    def test_a_home_with_no_registry_yet_names_the_shared_one(
        self, tmp_path: Path, monkeypatch, caplog
    ) -> None:
        """An override home with no registry of its own in the shared folder says
        where the runs saved before per-home registries are, instead of listing
        nothing silently."""
        monkeypatch.setattr(paths, "_default_workspace_base", lambda: tmp_path / "base")
        work_dir = tmp_path / "base" / "kirocrew-workspace" / "taskrunner_main"
        work_dir.mkdir(parents=True)
        (work_dir / "runs.json").write_text(
            '[{"task_id": "unmarked", "work_dir": "/nonexistent/run"}]', encoding="utf-8"
        )
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home_a"))
        with caplog.at_level(logging.WARNING, logger="kiro_crew.taskrunner"):
            runner = _make_runner(work_dir)
        assert runner._runs == {}
        assert str(work_dir / "runs.json") in caplog.text

    @staticmethod
    def _shared_registry_with(tmp_path: Path, monkeypatch) -> tuple[Path, Path]:
        """A shared ``runs.json`` holding one run whose runtime session this override
        home recorded, and one run with no record here (another home's)."""
        monkeypatch.setattr(paths, "_default_workspace_base", lambda: tmp_path / "base")
        work_dir = tmp_path / "base" / "kirocrew-workspace" / "taskrunner_main"
        work_dir.mkdir(parents=True)
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home_a"))
        ConversationLog().update_metadata("taskrunner:mine:runtime", {"memory_mode": "persistent"})
        writer = _make_runner(work_dir)
        writer._runs_file = work_dir / "runs.json"  # write the shared file, as before
        for task_id in ("mine", "other"):
            writer._runs[task_id] = _make_run(task_id)
        writer._persist_runs()
        return work_dir, work_dir / "runs.json"

    def test_a_first_start_copies_this_homes_runs_out_of_the_shared_file(
        self, tmp_path: Path, monkeypatch, caplog
    ) -> None:
        """The first start under a per-home name copies the runs this home's session
        history records into its own file; the shared file stays byte-identical and the
        warning counts the runs left in it."""
        work_dir, shared = self._shared_registry_with(tmp_path, monkeypatch)
        before = shared.read_bytes()
        with caplog.at_level(logging.WARNING, logger="kiro_crew.taskrunner"):
            runner = _make_runner(work_dir)
        assert set(runner._runs) == {"mine"}
        assert runner._runs_path() == work_dir / f"runs-{data_home_id()}.json"
        assert runner._runs_path().exists()
        assert shared.read_bytes() == before
        assert "1 run(s)" in caplog.text and str(shared) in caplog.text

    def test_a_configured_folder_with_only_the_shared_file_gives_this_homes_runs(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        workspace, shared = self._shared_registry_with(tmp_path, monkeypatch)
        before = shared.read_bytes()
        own = tmp_path / "own"
        own.mkdir()
        assert set(_make_runner(own, str(workspace))._runs) == {"mine"}
        assert shared.read_bytes() == before

    def test_a_failed_copy_fences_writes_until_a_restart_copies_the_runs(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """If the copy cannot be written, the start refuses writes, so no new
        snapshot creates the per-home file and ends the retry; the next start
        copies the runs."""
        work_dir, shared = self._shared_registry_with(tmp_path, monkeypatch)

        real_write = taskrunner_facade.atomic_write
        disk_full = [True]

        def write(*args, **kwargs):
            if disk_full[0]:
                raise OSError("no space left on device")
            return real_write(*args, **kwargs)

        monkeypatch.setattr(taskrunner_facade, "atomic_write", write)
        runner = _make_runner(work_dir)
        assert runner._runs == {} and runner._snapshot_recovery_incomplete
        runner._runs["new"] = _make_run("new")
        runner._persist_runs()
        assert not (work_dir / f"runs-{data_home_id()}.json").exists()
        disk_full[0] = False
        assert set(_make_runner(work_dir)._runs) == {"mine"}

    def test_a_corrupt_record_leaves_its_row_shared_without_fencing_writes(
        self, tmp_path: Path, monkeypatch, caplog
    ) -> None:
        """A runtime record whose first line can never be read attributes nothing:
        its row stays in the shared file and is counted, the other row is copied,
        and writes stay open, because a restart could never read it either."""
        work_dir, shared = self._shared_registry_with(tmp_path, monkeypatch)
        ConversationLog()._path("taskrunner:other:runtime").write_bytes(b"\xff{not json\n")
        with caplog.at_level(logging.WARNING, logger="kiro_crew.taskrunner"):
            runner = _make_runner(work_dir)
        assert set(runner._runs) == {"mine"}
        assert not runner._snapshot_recovery_incomplete
        assert "1 run(s)" in caplog.text

    def test_a_second_start_changes_nothing(self, tmp_path: Path, monkeypatch) -> None:
        """Once this home has its own file, a start reads it and copies nothing."""
        work_dir, shared = self._shared_registry_with(tmp_path, monkeypatch)
        _make_runner(work_dir)
        own = work_dir / f"runs-{data_home_id()}.json"
        own_before, shared_before = own.read_bytes(), shared.read_bytes()
        again = _make_runner(work_dir)
        assert set(again._runs) == {"mine"}
        assert own.read_bytes() == own_before
        assert shared.read_bytes() == shared_before


class TestRegistryOutsideTheWorkspace:
    """``taskrunner.workspace_dir`` is where runs work, never where their list is kept."""

    @staticmethod
    def _folders(tmp_path: Path) -> tuple[Path, Path]:
        own, repo = tmp_path / "taskrunner_main", tmp_path / "repo"
        own.mkdir()
        repo.mkdir()
        return own, repo

    @staticmethod
    def _save(folder: Path, *runs: TaskRun) -> None:
        """Write *runs* as the registry of *folder*, where an earlier version kept it."""
        writer = _make_runner(folder)
        writer._runs.update({run.task_id: run for run in runs})
        writer._persist_runs()

    def test_a_run_writes_nothing_into_the_workspace(self, tmp_path: Path) -> None:
        own, repo = self._folders(tmp_path)
        runner = _make_runner(own, str(repo))
        runner._runs["r1"] = _make_run("r1")
        runner._persist_runs()
        assert list(repo.iterdir()) == []
        assert set(_make_runner(own)._runs) == {"r1"}

    def test_the_runs_of_an_earlier_version_are_copied_once(self, tmp_path: Path, caplog) -> None:
        own, repo = self._folders(tmp_path)
        self._save(own, _make_run("both"), _make_run("old"))
        self._save(repo, _make_run("both"), _make_run("new"))
        before = (repo / "runs.json").read_bytes()

        with caplog.at_level(logging.WARNING, logger="kiro_crew.taskrunner"):
            runner = _make_runner(own, str(repo))
        assert set(runner._runs) == {"both", "old", "new"}
        assert "1 copied from" in caplog.text and "different content" not in caplog.text
        assert (repo / "runs.json").read_bytes() == before

        del runner._runs["new"]
        runner._persist_runs()
        assert set(_make_runner(own, str(repo))._runs) == {"both", "old"}
        assert set(_make_runner(own)._runs) == {"both", "old"}

    def _both(self, tmp_path: Path, caplog, ours: dict, theirs: dict, newer: str) -> list[str]:
        """Start twice with run r1 in both files; the titles of its steps in the list.

        A side is the fields of its run; ``steps`` is the (start, end) times of its steps."""
        folders = dict(zip(("own", "repo"), self._folders(tmp_path), strict=True))
        for name, fields in (("own", dict(ours)), ("repo", dict(theirs))):
            run = _make_run("r1")
            run.tasks = [
                Step(index=n, title=f"{name} {n}", description="", started_at=a, finished_at=b)
                for n, (a, b) in enumerate(fields.pop("steps", [(0.0, 0.0)]), 1)
            ]
            vars(run).update(fields)
            self._save(folders[name], _make_run(f"{name} first"), run, _make_run("last"))
            written = 2_000 if name == newer else 1_000
            os.utime(folders[name] / "runs.json", (written, written))
        before = (folders["repo"] / "runs.json").read_bytes()
        titles: list[list[str]] = []
        with caplog.at_level(logging.WARNING, logger="kiro_crew.taskrunner"):
            for _start in range(2):
                runs = _make_runner(folders["own"], str(folders["repo"]))._runs
                order = [run_id for run_id in runs if run_id != "repo first"]
                assert order == ["own first", "r1", "last"]
                titles.append([step.title for step in runs["r1"].tasks])
        assert titles[0] == titles[1]
        assert (folders["repo"] / "runs.json").read_bytes() == before
        texts = [r.getMessage() for r in caplog.records if r.name == "kiro_crew.taskrunner"]
        (named,) = [text for text in texts if "r1" in text]
        paths = {name: str(folder / "runs.json") for name, folder in folders.items()}
        assert all(path in named for path in paths.values())
        assert named.endswith(paths[titles[0][0].split()[0]])
        return titles[0]

    @pytest.mark.parametrize("newer", ["own", "repo"])
    @pytest.mark.parametrize(
        "ours, theirs",
        [
            pytest.param(
                {"status": "running", "started_at": 100.0},
                {"status": "completed", "started_at": 100.0, "finished_at": 150.0},
                id="finished later",
            ),
            pytest.param(
                {"status": "planned"},
                {"status": "completed", "started_at": 100.0, "finished_at": 150.0},
                id="planned then carried out",
            ),
            pytest.param(
                {"status": "running", "started_at": 100.0, "steps": [(101.0, 0.0)]},
                {"status": "running", "started_at": 100.0, "steps": [(101.0, 120.0)]},
                id="still going with a step finished later",
            ),
        ],
    )
    def test_the_later_row_of_a_run_in_both_files_takes_our_place(
        self, tmp_path: Path, caplog, ours: dict, theirs: dict, newer: str
    ) -> None:
        """Shown as unfinished, a finished run would be started again."""
        assert self._both(tmp_path, caplog, ours, theirs, newer) == ["repo 1"]

    @pytest.mark.parametrize("newer", ["own", "repo"])
    def test_our_later_row_is_not_replaced(self, tmp_path: Path, caplog, newer: str) -> None:
        ours = {"status": "completed", "started_at": 200.0, "finished_at": 250.0}
        theirs = {"status": "failed", "started_at": 100.0, "finished_at": 150.0}
        assert self._both(tmp_path, caplog, ours, theirs, newer) == ["own 1"]

    @pytest.mark.parametrize("newer", ["own", "repo"])
    @pytest.mark.parametrize(
        "status, times",
        [
            ("planned", {}),
            ("failed", {"started_at": 100.0, "finished_at": 150.0}),
            ("cancelled", {"started_at": 100.0, "finished_at": 150.0}),
            ("paused", {"started_at": 100.0}),
        ],
    )
    def test_an_edit_of_a_step_keeps_our_row(
        self, tmp_path: Path, caplog, status: str, times: dict, newer: str
    ) -> None:
        """An edit sets no time; the finished step keeps the ones it has."""
        steps = [(0.0, 0.0)] * 2 if status == "planned" else [(101.0, 120.0), (0.0, 0.0)]
        side = {"status": status, "steps": steps, **times}
        assert self._both(tmp_path, caplog, side, side, newer) == ["own 1", "own 2"]

    @pytest.mark.parametrize("newer", ["own", "repo"])
    def test_a_full_edit_of_a_run_that_died_keeps_our_row(
        self, tmp_path: Path, caplog, newer: str
    ) -> None:
        """The edit builds new steps without times, so the old step looks later."""
        died = {"status": "failed", "started_at": 100.0, "steps": [(101.0, 120.0), (121.0, 0.0)]}
        run = _make_run("r1")
        run.status, run.started_at = "failed", 100.0
        run.tasks = [
            Step(index=1, title="old", description="", started_at=101.0, finished_at=120.0)
        ]
        update_plan_tasks(run, [{"title": "new"}])
        assert (run.status, run.started_at, run.tasks[0].finished_at) == ("planned", 100.0, 0.0)
        ours = {"status": run.status, "started_at": run.started_at}
        assert self._both(tmp_path, caplog, ours, died, newer) == ["own 1"]

    @pytest.mark.parametrize(
        "text",
        [
            '{"scripts": 1}',
            '[{"task_id": "x"}, 3]',
            "[]",
            '{"task_id": "x", "status": "completed", "spec_path": "a"}',
        ],
    )
    def test_a_runs_json_of_the_project_itself_adds_no_run(self, tmp_path: Path, text) -> None:
        own, repo = self._folders(tmp_path)
        (repo / "runs.json").write_text(text, encoding="utf-8")
        runner = _make_runner(own, str(repo))
        assert runner._runs == {} and not runner._snapshot_recovery_incomplete
        assert (repo / "runs.json").read_text(encoding="utf-8") == text

    def test_two_homes_on_one_custom_root_keep_their_own_runs(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """Each had its registry in its own workspace; Kiro Crew's own folder is shared,
        and its old file also holds a run of home a."""
        monkeypatch.setenv("KIROCREW_WORKSPACE", str(tmp_path / "root"))
        own = tmp_path / "root" / "taskrunner_main"
        own.mkdir(parents=True)
        homes = {name: tmp_path / f"home_{name}" for name in "ab"}
        for name, home in homes.items():
            monkeypatch.setenv("KIROCREW_HOME", str(home))
            for run_id in {"a": ("a0", "a1"), "b": ("b1",)}[name]:
                ConversationLog().update_metadata(
                    f"taskrunner:{run_id}:runtime", {"memory_mode": "persistent"}
                )
            repo = tmp_path / f"repo_{name}"
            repo.mkdir()
            self._save(repo, _make_run(f"{name}1"))
        shared = _make_runner(own)
        shared._runs_file = own / "runs.json"  # the name an earlier version used here
        shared._runs.update({"a0": _make_run("a0"), "b0": _make_run("b0")})
        shared._persist_runs()
        os.utime(own / "runs.json", (1_000, 1_000))

        for _start in range(2):
            for name, home in homes.items():
                monkeypatch.setenv("KIROCREW_HOME", str(home))
                runner = _make_runner(own, str(tmp_path / f"repo_{name}"))
                assert list(runner._runs) == {"a": ["a0", "a1"], "b": ["b1"]}[name]
                runner._persist_runs()

    @pytest.mark.parametrize("content", [b"\xff", b"{", b"[]"])
    def test_a_broken_note_does_not_stop_the_start(self, tmp_path: Path, content: bytes) -> None:
        own, repo = self._folders(tmp_path)
        self._save(repo, _make_run("r1"))
        note = own / "runs.json.adopted"
        note.write_bytes(content)
        assert set(_make_runner(own, str(repo))._runs) == {"r1"}
        assert json.loads(note.read_text(encoding="utf-8")) == {str(repo): True}

    def test_a_time_no_float_can_hold_does_not_stop_the_start(self, tmp_path: Path) -> None:
        own, repo = self._folders(tmp_path)
        self._save(repo, _make_run("good"), _make_run("bad"), _make_run("bad step"))
        rows = json.loads((repo / "runs.json").read_text(encoding="utf-8"))
        rows[1]["started_at"] = 10**400
        rows[2]["task_details"] = [
            {"index": 1, "title": "t", "status": "passed", "finished_at": 10**400}
        ]
        (repo / "runs.json").write_text(json.dumps(rows), encoding="utf-8")
        assert set(_make_runner(own, str(repo))._runs) == {"good"}

    def test_a_row_the_restore_cannot_read_is_left_out(self, tmp_path: Path) -> None:
        """Taken, it would refuse every later save."""
        own, repo = self._folders(tmp_path)
        self._save(repo, _make_run("good"), _make_run("bad"))
        rows = json.loads((repo / "runs.json").read_text(encoding="utf-8"))
        rows[1]["task_details"] = [{"index": 1, "status": "passed"}]
        (repo / "runs.json").write_text(json.dumps(rows), encoding="utf-8")
        runner = _make_runner(own, str(repo))
        assert set(runner._runs) == {"good"}
        runner._runs["next"] = _make_run("next")
        runner._persist_runs()
        assert set(_make_runner(own)._runs) == {"good", "next"}

    def test_the_latest_run_stays_the_last_one(self, tmp_path: Path) -> None:
        own, repo = self._folders(tmp_path)
        done, latest, older = _make_run("done"), _make_run("latest"), _make_run("older")
        done.started_at, older.started_at = 200.0, 100.0  # the latest one is a plan
        self._save(repo, older)
        os.utime(repo / "runs.json", (1_000, 1_000))
        self._save(own, done, latest)
        assert list(_make_runner(own, str(repo))._runs) == ["older", "done", "latest"]

    def test_a_deleted_run_does_not_come_back_when_the_copy_was_not_recorded(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        own, repo = self._folders(tmp_path)
        self._save(repo, _make_run("r1"), _make_run("r2"))
        real = taskrunner_facade.atomic_write

        def no_marker(path, *args, **kwargs):  # type: ignore[no-untyped-def]
            if str(path).endswith(".adopted"):
                raise OSError("no space left on device")
            return real(path, *args, **kwargs)

        with monkeypatch.context() as patched:
            patched.setattr(taskrunner_facade, "atomic_write", no_marker)
            runner = _make_runner(own, str(repo))
        del runner._runs["r1"]
        runner._persist_runs()
        assert runner._snapshot_recovery_incomplete, "the deletion must not look saved"

        runner = _make_runner(own, str(repo))
        assert set(runner._runs) == {"r1", "r2"}
        del runner._runs["r1"]
        runner._persist_runs()
        assert set(_make_runner(own, str(repo))._runs) == {"r2"}

    @pytest.mark.parametrize("fault", ["volume not mounted", "file unreadable"])
    def test_a_run_deleted_before_the_folder_could_be_read_does_not_come_back(
        self, tmp_path: Path, fault: str
    ) -> None:
        own, repo = self._folders(tmp_path)
        self._save(own, _make_run("both"))
        self._save(repo, _make_run("both"), _make_run("new"))
        saved = (repo / "runs.json").read_bytes()
        if fault == "volume not mounted":
            (repo / "runs.json").unlink()
        else:
            (repo / "runs.json").write_bytes(saved[:-5])
        runner = _make_runner(own, str(repo))
        assert set(runner._runs) == {"both"}
        del runner._runs["both"]
        runner._persist_runs()
        assert not runner._snapshot_recovery_incomplete

        (repo / "runs.json").write_bytes(saved)
        for _start in range(2):
            assert set(_make_runner(own, str(repo))._runs) == {"new"}

    def test_a_run_whose_record_cannot_be_read_now_is_copied_later(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        own, repo = self._folders(tmp_path)
        self._save(repo, _make_run("good"), _make_run("named"), _make_run("dropped"))
        rows = json.loads((repo / "runs.json").read_text(encoding="utf-8"))
        rows[1].pop("execution_context", None)
        rows[1]["memory_store"] = "default"  # restored from the session record only
        (repo / "runs.json").write_text(json.dumps(rows), encoding="utf-8")
        ConversationLog().update_metadata(
            "taskrunner:named:runtime", {"memory_mode": "persistent", "memory_store": "default"}
        )
        real = ConversationLog.get_metadata_status

        reads: list[str] = []

        def fails(self, key):  # type: ignore[no-untyped-def]
            if key == "taskrunner:named:runtime" and not reads:
                reads.append(key)  # one read fails, the next one would not
                raise OSError("temporarily unavailable")
            return real(self, key)

        with monkeypatch.context() as patched:
            patched.setattr(ConversationLog, "get_metadata_status", fails)
            runner = _make_runner(own, str(repo))
        assert set(runner._runs) == {"good", "dropped"}
        del runner._runs["dropped"]
        runner._persist_runs()
        for _start in range(2):
            assert set(_make_runner(own, str(repo))._runs) == {"good", "named"}

    @pytest.mark.parametrize("fault", ["read", "write"])
    def test_a_failed_copy_is_tried_again_on_the_next_start(
        self, tmp_path: Path, monkeypatch, fault
    ) -> None:
        own, repo = self._folders(tmp_path)
        self._save(repo, _make_run("r1"))
        saved = (repo / "runs.json").read_bytes()
        with monkeypatch.context() as patched:
            if fault == "read":
                (repo / "runs.json").write_bytes(saved[:-5])
            else:
                write = MagicMock(side_effect=OSError("no space left on device"))
                patched.setattr(taskrunner_facade, "atomic_write", write)
            assert _make_runner(own, str(repo))._runs == {}
        (repo / "runs.json").write_bytes(saved)
        assert set(_make_runner(own, str(repo))._runs) == {"r1"}


class TestConcurrentPersist:
    def test_persist_lock_serializes_writes(self, tmp_path: Path) -> None:
        """Overlapping persistence workers (dispatched via _apersist_runs ->
        asyncio.to_thread) must never interleave their snapshot+write. The
        registry file must always stay valid JSON with the full run set — an
        older, slow os.replace can't clobber a newer one under the lock."""
        runner = _make_runner(tmp_path)
        for i in range(20):
            runner._runs[f"t{i}"] = _make_run(f"t{i}")

        errors: list[Exception] = []

        def worker() -> None:
            try:
                for _ in range(30):
                    runner._persist_runs()
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert errors == []
        data = json.loads((tmp_path / "runs.json").read_text(encoding="utf-8"))
        assert len(data) == 20
        assert list(tmp_path.glob("*.tmp")) == []

    def test_stale_snapshot_does_not_overwrite_newer(self, tmp_path: Path) -> None:
        """A snapshot with an older sequence whose (offloaded) write is
        scheduled late must never clobber a newer snapshot that already
        landed — _commit_snapshot enforces monotonic ordering."""
        runner = _make_runner(tmp_path)
        newer = json.dumps([{"task_id": "newer"}])
        older = json.dumps([{"task_id": "older"}])

        runner._commit_snapshot(5, newer)
        assert (
            json.loads((tmp_path / "runs.json").read_text(encoding="utf-8"))[0]["task_id"]
            == "newer"
        )

        # Older sequence arriving late is ignored.
        runner._commit_snapshot(3, older)
        assert (
            json.loads((tmp_path / "runs.json").read_text(encoding="utf-8"))[0]["task_id"]
            == "newer"
        )

    def test_apersist_snapshots_on_caller_thread(self, tmp_path: Path) -> None:
        """_apersist_runs must build the snapshot before offloading, so the
        live _runs registry is never iterated in the worker thread."""
        import asyncio

        runner = _make_runner(tmp_path)
        runner._runs["t1"] = _make_run("t1")
        asyncio.run(runner._apersist_runs())

        data = json.loads((tmp_path / "runs.json").read_text(encoding="utf-8"))
        assert [d["task_id"] for d in data] == ["t1"]


class TestAsyncMutationPersistence:
    def test_update_plan_offloads_atomic_write(self, tmp_path: Path, monkeypatch) -> None:
        """Public mutation APIs must await durability without running fsync on
        the gateway event-loop thread."""
        import asyncio

        runner = _make_runner(tmp_path)
        run = _make_run("t1")
        run.status = "planned"
        runner._runs[run.task_id] = run
        loop_thread = threading.get_ident()
        write_threads: list[int] = []

        def record_write(path, content, *, fsync=False):  # type: ignore[no-untyped-def]
            write_threads.append(threading.get_ident())
            path.write_text(content, encoding="utf-8")

        monkeypatch.setattr("kiro_crew.taskrunner.atomic_write", record_write)
        asyncio.run(runner.update_plan("t1", [{"title": "updated"}]))

        assert write_threads
        assert all(thread_id != loop_thread for thread_id in write_threads)
        assert runner._runs["t1"].tasks[0].title == "updated"


class TestBackgroundStartAdmission:
    def test_concurrent_starts_are_serialized_and_get_unique_ids(
        self,
        tmp_path: Path,
        monkeypatch,
    ) -> None:
        """Persistence yields must not let starts overwrite task/run tracking."""
        spec = tmp_path / "same-spec.md"
        spec.write_text("# Task\n", encoding="utf-8")
        runner = _make_runner(tmp_path)
        first_persist_entered = asyncio.Event()
        allow_first_persist = asyncio.Event()
        release_runs = asyncio.Event()
        persist_calls = 0

        async def delayed_persist() -> None:
            nonlocal persist_calls
            persist_calls += 1
            if persist_calls == 1:
                first_persist_entered.set()
                await allow_first_persist.wait()

        async def held_run(*args, **kwargs) -> None:  # type: ignore[no-untyped-def]
            await release_runs.wait()

        runner._apersist_runs = delayed_persist  # type: ignore[method-assign]
        runner.run = held_run  # type: ignore[method-assign]
        monkeypatch.setattr(time, "time_ns", lambda: 123456789)

        async def exercise() -> None:
            first = asyncio.create_task(runner.start_background(spec))
            await await_until(first_persist_entered, timeout=2, what="the first persist entering")
            second = asyncio.create_task(runner.start_background(spec))
            await asyncio.sleep(0)

            # The second start cannot pass admission while the first durable
            # placeholder write is in flight.
            assert not second.done()
            assert len(runner._runs) == 1

            allow_first_persist.set()
            first_id, second_id = await asyncio.gather(first, second)
            assert first_id != second_id
            assert {first_id, second_id} == set(runner._runs)
            assert {first_id, second_id} == set(runner._tasks)

            background_tasks = list(runner._tasks.values())
            release_runs.set()
            await asyncio.gather(*background_tasks)

        asyncio.run(exercise())
