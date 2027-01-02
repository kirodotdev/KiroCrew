"""The task-run registry: ``runs.json`` snapshots, their restore, and the per-run checkpoints.

Snapshots are built on the event loop and written off it in a fenced order, so an older
snapshot never lands over a newer one; a restart restores every run and settles the ones a
crash interrupted. The ``TASK_PROGRESS.md`` checkpoints and the status view read the same
registry. A new persisted run field is written and read back here.

Instance fields written: ``_persist_failed``, ``_persist_seq``, ``_persist_written``,
``_recovery_pending``, ``_runs``, ``_runs_file``, ``_snapshot_recovery_incomplete``.

Instance fields read: ``_persist_lock``, ``_registry_dir``, ``_run_session_keys``, ``_tasks``,
``_workspace_dir``.
"""

from __future__ import annotations

import asyncio
import json
import math
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kiro_crew.atomic_write import atomic_write, replace_with_retry
from kiro_crew.config import paths as _paths
from kiro_crew.config.loader_locations import _resolve_workspace_root, workspace_root
from kiro_crew.execution_context import capture_session_execution, execution_from_record
from kiro_crew.safety_override import safety_override
from kiro_crew.session_work_dir import data_home_id
from kiro_crew.task_models import Project, Task, TaskStatus
from kiro_crew.task_reporter import (
    build_resume_context,
    build_status,
    load_checkpoint,
    save_progress,
)
from kiro_crew.taskrunner_log import logger
from kiro_crew.taskrunner_parts.run_scope import _SESSION_PREFIX, _auto_approve_scope, is_saved_run
from kiro_crew.workflow_memory import TaskSnapshotError

if TYPE_CHECKING:
    from kiro_crew.taskrunner import TaskRunner


def _home_runs_file(work_dir: Path, default: str) -> str:
    """``runs-<data_home_id>.json`` for a ``KIROCREW_HOME`` override in the shared root.

    The default workspace root is one folder per OS user, so every data home with no
    workspace of its own runs its task runner in the same folder; there an override
    home keeps a registry of its own. Anywhere else, and for the default home,
    *default*.
    """
    override = _paths._valid_override_home()
    if override is not None and override != _paths._default_home().resolve():
        # Both macOS bases count (``/Volumes/workplace`` and ``~/workplace``), so a
        # volume mounting after start never changes which name a folder gets.
        bases = {Path.home() / "workplace"}
        try:
            bases.add(_paths._default_workspace_base())
        except OSError:
            # A base that cannot even be probed holds no work dir of this process.
            pass
        for base in bases:
            shared_root = _resolve_workspace_root(base / _paths._WORKSPACE_DIR_NAME, create=False)
            if work_dir.is_relative_to(shared_root):
                return f"runs-{data_home_id()}.json"
    return default


def _own_runs_file(folder: Path, default: str) -> str:
    """The registry's name in the Task Runner's own *folder*, which every data home on one
    workspace root shares: a ``KIROCREW_HOME`` override names it by home under a custom root
    too. An earlier version did so in the default root only (:func:`_home_runs_file`)."""
    override = _paths._valid_override_home()
    if override is not None and override != _paths._default_home().resolve():
        try:
            if folder.is_relative_to(workspace_root(create=False)):
                return f"runs-{data_home_id()}.json"
        except OSError:
            pass  # a root that cannot be probed is not where *folder* is
    return _home_runs_file(folder, default)


def _rows_of_this_home(rows: list[dict]) -> list[dict] | None:
    """The *rows* whose run's session record is in this data home's own history; None when
    a record could not be read, so a later start has to try again."""
    from kiro_crew.history import METADATA_LINE_CORRUPT, ConversationLog

    history = ConversationLog()
    mine = []
    for row in rows:
        task_id = row.get("task_id")
        if not isinstance(task_id, str) or not task_id:
            continue
        key = f"{_SESSION_PREFIX}:{task_id}:runtime"
        try:
            metadata, readable = history.get_metadata_status(key)
            corrupt = not readable and history.metadata_line_state(key) == METADATA_LINE_CORRUPT
        except OSError:
            return None
        if corrupt:
            continue  # never readable: the row stays shared and is counted below
        if not readable:
            return None
        if isinstance(metadata, dict) and metadata:
            mine.append(row)
    return mine


def _adopt_home_rows(shared: Path, own: Path) -> bool:
    """Copy this data home's rows out of the shared registry into its own new one.

    A row is this home's when this home's own session history holds the run's
    ``taskrunner:<task_id>:runtime`` record, which binding the run's execution
    writes. Only *own* is written; *shared* is never written, moved or deleted.
    Rows left in *shared* are counted in a warning, so none is hidden silently.

    Returns ``False`` when it could not finish (a read or the write failed, or a
    row's record could not be read), so the caller fences writes and the next
    start tries again; a shared file that is not a registry at all returns ``True``.
    """
    try:
        rows = json.loads(shared.read_text(encoding="utf-8"))
    except OSError:
        return False
    except ValueError:
        rows = None
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        logger.warning(
            "The shared task-run registry %s could not be read; none of its runs "
            "are listed for this data home (the file is left as it is)",
            shared,
        )
        return True
    mine = _rows_of_this_home(rows)
    if mine is None:
        return False
    if mine:
        from kiro_crew.workflow_memory import write_task_snapshot

        try:
            write_task_snapshot(own, json.dumps(mine), writer=atomic_write)
            # As old as before: the copy out of a workspace orders the files by time.
            stat = shared.stat()
            os.utime(own, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        except (OSError, ValueError, TaskSnapshotError):
            return False
    if len(rows) > len(mine):
        logger.warning(
            "%d run(s) in the shared task-run registry %s have no session record in "
            "this data home, so they are not listed here (the file is left as it is)",
            len(rows) - len(mine),
            shared,
        )
    return True


def _adopt_workspace_rows(workspace: Path, own: Path, default: str) -> bool:
    """Copy the rows an earlier version kept in the configured *workspace* into *own*, once.

    Of a run in both files the row with the later time stays, in the place *own* had for it;
    on a tie ours does, and the log names each such run. The times of the steps count too,
    as a run that died has no end time. A full plan edit drops them and leaves the run
    ``planned``, so for such a row of ours only the run's own times count. Only a row the
    restore can read is taken, so none can block a later save. Only *own* and its
    ``.adopted`` file are written; the workspace can be the person's repository and is left
    as it is. ``.adopted`` maps each folder to ``true`` when every row was read. Until then
    (a row can need a session record that cannot be read now) it maps to the ids listed here
    so far: the next start tries again and leaves out those that were deleted meanwhile.

    Returns ``False`` when something in our own folder could not be read or written, so the
    caller fences writes: a run deleted meanwhile would come back with the next copy.
    """
    from kiro_crew.workflow_memory import write_task_snapshot

    marker, folder = own.with_name(own.name + ".adopted"), str(workspace)
    try:
        own_bytes = own.read_bytes() if own.exists() else b"[]"
        marks_bytes = marker.read_bytes() if marker.exists() else b"{}"
    except OSError as exc:
        logger.warning("Could not read our own task-run files in %s (%s)", own.parent, exc)
        return False
    try:
        rows = json.loads(own_bytes)
    except (ValueError, RecursionError):
        return True  # ``_load_runs`` reports it
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        return True
    try:
        marks = json.loads(marks_bytes)
    except (ValueError, RecursionError):
        marks = {}
    marks = marks if isinstance(marks, dict) else {}
    if marks.get(folder) is True:
        return True
    known = {str(task_id) for task_id in marks.get(folder) or []}

    old = workspace / _home_runs_file(workspace, default)
    readable: list[dict] = []
    times: dict[str, list[float]] = {}
    added: list[dict] = []
    kept: list[str] = []
    taken: list[str] = []
    waiting = 0
    try:
        if old.name != default and not old.exists():
            old = workspace / default  # from before the per-home names: other homes' rows too
        found = json.loads(old.read_text(encoding="utf-8"))
        old_is_newer = not own.exists() or old.stat().st_mtime_ns > own.stat().st_mtime_ns
        found = found if isinstance(found, list) else []
        for row in found:
            row_times = _row_times(row)
            if row_times:
                readable.append(row)
                times[row["task_id"]] = row_times
        waiting = len(found) - len(readable)
        if old.name != _home_runs_file(workspace, default):
            mine = _rows_of_this_home(readable)
            if mine is None:
                raise OSError("a run's session record cannot be read")
            readable = mine
    except (OSError, ValueError, RecursionError) as exc:
        # The folder can be on a volume that is not there yet, so a missing file counts too.
        if not isinstance(exc, FileNotFoundError):
            logger.warning("Could not read the earlier task-run registry %s (%s)", old, exc)
        waiting = 1
    else:
        place = {str(row.get("task_id")): n for n, row in enumerate(rows)}
        for row in readable:
            task_id = row["task_id"]
            if task_id not in place:
                # In *known*: deleted here before the old file could be read.
                if task_id not in known:
                    added.append(row)
                continue
            ours = rows[place[task_id]]
            if ours == row:
                continue
            our_times = _row_times(ours)
            if our_times is None:
                waiting += 1
                continue
            count = 2 if ours.get("status") == "planned" else None
            if max(times[task_id][:count]) > max(our_times[:count]):
                rows[place[task_id]] = row
                taken.append(task_id)
            else:
                kept.append(task_id)
        # Each file is in the order its runs were made, and the last row is the latest run.
        rows = [*rows, *added] if old_is_newer else [*added, *rows]
    done = known.union(str(row.get("task_id")) for row in rows)
    try:
        if added or taken:
            write_task_snapshot(own, json.dumps(rows), writer=atomic_write)
        if not waiting or done != known or folder not in marks:
            mark = sorted(done) if waiting else True
            atomic_write(marker, json.dumps({**marks, folder: mark}))
    except (OSError, ValueError, TaskSnapshotError) as exc:
        logger.warning("Could not copy the task runs out of %s (%s)", old, exc)
        return False
    for task_ids, listed in ((taken, old), (kept, own)):
        if task_ids:
            logger.warning(
                "Task run(s) %s were in %s and in %s with different content. The list has the "
                "version of %s",
                ", ".join(task_ids),
                own,
                old,
                listed,
            )
    if added:
        logger.warning(
            "Task runs are now kept in %s: %d copied from %s, %d row(s) there could not be "
            "read. That file is not used any more",
            own,
            len(added),
            old,
            waiting,
        )
    return True


def _runs_path(self: TaskRunner) -> Path:
    """The registry ``_load_runs`` chose; ``taskrunner.workspace_dir`` never moves it."""
    return self._runs_file


def _persist_runs(self: TaskRunner) -> None:
    # Synchronous compatibility helper for internal/off-loop callers and
    # focused persistence tests. Production mutation APIs await
    # _apersist_runs so the fsync-backed atomic write never blocks the
    # gateway event loop.
    try:
        self._commit_snapshot(self._next_persist_seq(), self._serialize_runs())
    except TaskSnapshotError:
        pass  # Legacy synchronous callers do not acknowledge durable admission.


def _serialize_runs(self: TaskRunner) -> str:
    """Serialize the runs registry to a JSON string.

    MUST be called on the thread that owns ``_runs`` (the event loop).
    Iterating the live registry in a worker thread while the loop mutates
    it can raise ``RuntimeError: dictionary changed size during iteration``
    or capture a torn snapshot, so persistence always snapshots here first
    and offloads only the byte-level write.
    """
    data: list[dict] = []
    for run in self._runs.values():
        if not is_saved_run(run):
            continue
        if run.status in (
            "planning",
            "planned",
            "running",
            "cancelling",
            "pausing",
            "paused",
            "completed",
            "failed",
            "cancelled",
        ):
            data.append(
                {
                    "task_id": run.task_id,
                    **(
                        {"execution_context": run.execution_context.to_record()}
                        if run.execution_context
                        else {}
                    ),
                    "name": run.name,
                    "spec_path": run.spec_path,
                    "status": run.status,
                    "started_at": run.started_at,
                    "finished_at": run.finished_at,
                    "error": run.error,
                    "tokens_used": run.tokens_used,
                    "replan_count": run.replan_count,
                    "work_dir": run.work_dir,
                    # Git-workspace identity. `work_dir` alone is NOT enough:
                    # init_workspace() OVERWRITES it with the worktree path,
                    # so a restored run pointed at a worktree while every
                    # field that says which worktree it is -- and whether git
                    # coordination is even on -- came back at its default.
                    # git_coord reads all six after a restart.
                    "branch_name": run.branch_name,
                    "base_branch": run.base_branch,
                    "worktree_path": run.worktree_path,
                    "repo_root": run.repo_root,
                    "git_enabled": run.git_enabled,
                    **({"keep_worktree": True} if run.keep_worktree else {}),
                    **({"progress_kept": True} if run.progress_kept else {}),
                    **({"owns_task_dir": True} if run.owns_task_dir else {}),
                    **({"start_dir": run.start_dir} if run.start_dir else {}),
                    "commit_hashes": run.commit_hashes,
                    # Produced once by `_extract_lesson` during the run and
                    # NOT recomputable: the lesson text is separately
                    # durable in the lesson store, but that corpus is
                    # global and keyed by category, so this per-run
                    # attribution exists only here. Two consumers read it
                    # after a restart -- the status payload
                    # (task_reporter.build_status) and the to-chat
                    # continuation prompt.
                    "lessons_learned": run.lessons_learned,
                    "original_input": run.original_input,
                    "source": run.source,
                    "spec_content": run.spec_content,
                    "auto_approve": run.auto_approve,
                    "owner_grants_withheld": run.owner_grants_withheld,
                    "agent": run.agent,
                    "include_memory": run.include_memory,
                    "memory_default": run.memory_default,
                    "workflow_run_id": run.workflow_run_id,
                    "workflow_id": run.workflow_id,
                    "workflow_slug": run.workflow_slug,
                    "workflow_revision": run.workflow_revision,
                    "derived_from_workflow_id": run.derived_from_workflow_id,
                    "derived_from_revision": run.derived_from_revision,
                    # The conversation the run was started from, so a restart's
                    # recovery and resume notices still reach it; the sink checks
                    # that it resolves before it posts there.
                    "origin_session_key": self._run_session_keys.get(run.task_id, ""),
                    "origin_project": run.origin_project,
                    "task_details": [
                        {
                            "index": t.index,
                            "title": t.title,
                            "description": t.description,
                            "depends_on": t.depends_on,
                            "requires_approval": t.requires_approval,
                            "force_approval": t.force_approval,
                            "status_file": t.status_file,
                            "status": t.status.value,
                            "error": t.error or "",
                            "result": (t.result or "")[:2000],
                            "attempts": t.attempts,
                            "created_at": t.created_at,
                            "started_at": t.started_at,
                            "finished_at": t.finished_at,
                            # Durable so an ambiguous-delivery resume hint set
                            # on a crash-recovery retry survives a gateway
                            # restart; without it a restart in that window
                            # would restore the task to a verbatim replay of a
                            # possibly-executed step.
                            "resume_hint": t.resume_hint or "",
                            "superseded": t.superseded,
                            # Written only when set: a passed step's work that no
                            # commit took keeps the worktree after a restart too.
                            # ``commit_failed`` rides with it, always written, so a
                            # nested repository's mark is not read back as a failed
                            # commit.
                            **(
                                {"uncommitted_work": True, "commit_failed": t.commit_failed}
                                if t.uncommitted_work
                                else {}
                            ),
                            "verification": t.verification,
                        }
                        for t in run.tasks
                    ],
                }
            )
    return json.dumps(data)


def _next_persist_seq(self: TaskRunner) -> int:
    # Handed out on the event-loop thread only (both _persist_runs and the
    # pre-offload part of _apersist_runs run there), so the bump needs no
    # lock — it establishes the causal order of snapshots.
    self._persist_seq += 1
    return self._persist_seq


def _commit_snapshot(self: TaskRunner, seq: int, payload: str) -> None:
    # Serialize concurrent writers and enforce monotonic ordering under the
    # lock: a stale snapshot (older seq) whose offloaded write is scheduled
    # late must never overwrite a newer one that already landed.
    with self._persist_lock:
        if self._snapshot_recovery_incomplete:
            raise TaskSnapshotError(
                "Task snapshot recovery incomplete; restart after storage recovers"
            )
        if seq < self._persist_written:
            return
        if seq < self._persist_failed:
            raise TaskSnapshotError("A newer task snapshot failed; retry the operation")
        try:
            # Atomic write: serialize to a temp file in the same dir, fsync,
            # then os.replace onto the final path so a crash/kill/full-disk
            # mid-write can never leave a truncated registry that
            # _load_runs would otherwise have to discard.
            from kiro_crew.workflow_memory import WorkflowMemoryError, write_task_snapshot

            write_task_snapshot(self._runs_path(), payload, writer=atomic_write)
        except (OSError, ValueError, WorkflowMemoryError) as exc:
            self._persist_failed = max(self._persist_failed, seq)
            logger.warning("Failed to persist task snapshot (%s)", type(exc).__name__)
            raise TaskSnapshotError(
                "Task snapshot persistence failed; retry the operation"
            ) from None
        self._persist_written = seq


async def _apersist_runs(self: TaskRunner) -> None:
    """Persist the runs registry without blocking the event loop.

    The JSON snapshot is built synchronously on THIS (event-loop) thread —
    which owns ``_runs`` — so we never iterate the live registry in a
    worker while the loop mutates it (that could raise ``dictionary
    changed size during iteration`` or capture a torn snapshot). Only the
    blocking, fsync-backed atomic write is offloaded to a worker thread, so
    a slow/full disk can't stall the loop, while a per-snapshot sequence
    number preserves write ordering. Every production mutation API awaits
    this method before returning, preserving durability without blocking
    unrelated gateway work.
    """
    seq = self._next_persist_seq()
    payload = self._serialize_runs()
    worker = asyncio.create_task(asyncio.to_thread(self._commit_snapshot, seq, payload))
    cancelled = False
    while not worker.done():
        try:
            await asyncio.shield(worker)
        except asyncio.CancelledError:
            cancelled = True
        except Exception:
            if not cancelled:
                raise
    if cancelled:
        # Retrieve a late write error, but preserve the caller's cancellation.
        if not worker.cancelled():
            worker.exception()
        raise asyncio.CancelledError
    worker.result()


def _run_from_row(item: dict) -> Project:
    """The run a registry row holds, as it was saved. Raises on a row that holds none."""
    execution_context = execution_from_record(item, required=False)
    if execution_context is None and any(
        key in item for key in ("member_id", "memory_store", "memory_mode")
    ):
        # Legacy task snapshots may predate canonical execution
        # records. Recover named V1 routing from this run's own
        # runtime metadata, never from the current gateway session
        # (which would silently select Global after a restart).
        task_id = item.get("task_id")
        if not isinstance(task_id, str) or not task_id:
            raise TaskSnapshotError("Task run has no stable identity")
        runtime_key = f"{_SESSION_PREFIX}:{task_id}:runtime"
        from kiro_crew.history import ConversationLog

        metadata, readable = ConversationLog().get_metadata_status(runtime_key)
        if not readable or not isinstance(metadata, dict):
            raise TaskSnapshotError(
                "Task run execution identity is unreadable; Global was not used"
            )
        if not metadata or not any(
            key in metadata for key in ("execution_context", "memory_store")
        ):
            raise TaskSnapshotError(
                "Task run execution identity is unavailable; Global was not used"
            )
        execution_context = capture_session_execution(runtime_key)
    tasks = [
        Task(
            index=t["index"],
            title=t["title"],
            description=t.get("description", ""),
            status=TaskStatus(t["status"]),
            error=t.get("error", ""),
            result=t.get("result", ""),
            resume_hint=t.get("resume_hint", ""),
            superseded=t.get("superseded", False) is True,
            uncommitted_work=t.get("uncommitted_work") is True,
            # A row without the key was saved when only a failed commit
            # set ``uncommitted_work``.
            commit_failed=t.get("commit_failed", t.get("uncommitted_work")) is True,
            verification=str(t.get("verification", "")),
            attempts=t.get("attempts", 1),
            depends_on=t.get("depends_on", []),
            requires_approval=t.get("requires_approval", False),
            force_approval=t.get("force_approval", False),
            status_file=str(t.get("status_file") or ""),
            # A row written before the step times loads as never stamped.
            created_at=t.get("created_at", 0.0),
            started_at=t.get("started_at", 0.0),
            finished_at=t.get("finished_at", 0.0),
        )
        for t in item.get("task_details", item.get("tasks", []))
    ]
    _worktree_path = item.get("worktree_path", "")
    return Project(
        spec_path=item["spec_path"],
        spec_content=item.get("spec_content", ""),
        execution_context=execution_context,
        task_id=item["task_id"],
        name=item.get("name", ""),
        status=item["status"],
        started_at=item.get("started_at", 0),
        finished_at=item.get("finished_at", 0),
        error=item.get("error", ""),
        tokens_used=item.get("tokens_used", 0),
        replan_count=item.get("replan_count", 0),
        work_dir=item.get("work_dir", ""),
        branch_name=item.get("branch_name", ""),
        base_branch=item.get("base_branch", ""),
        worktree_path=_worktree_path,
        repo_root=item.get("repo_root", ""),
        # An entry written before the git identity was persisted
        # carries none of these, and `git_enabled` defaults to True
        # -- the one combination that must not survive: git ops
        # enabled while nothing records WHICH worktree they target.
        # Absent an explicit value, enable git coordination only
        # when the worktree location is actually known; otherwise
        # fall back to the documented "task continues without git
        # coordination" behaviour instead of committing into a path
        # that is not identified.
        git_enabled=bool(item.get("git_enabled", bool(_worktree_path))),
        keep_worktree=item.get("keep_worktree") is True,
        progress_kept=item.get("progress_kept") is True,
        owns_task_dir=item.get("owns_task_dir") is True,
        start_dir=str(item.get("start_dir") or ""),
        commit_hashes=list(item.get("commit_hashes", [])),
        lessons_learned=list(item.get("lessons_learned", [])),
        original_input=item.get("original_input", ""),
        source=item.get("source", ""),
        tasks=tasks,
        auto_approve=item.get("auto_approve", False),
        owner_grants_withheld=item.get("owner_grants_withheld") is True,
        agent=item.get("agent", ""),
        # A run persisted before the flag existed keeps memory.
        include_memory=item.get("include_memory") is not False,
        memory_default=item.get("memory_default") is True,
        workflow_run_id=item.get("workflow_run_id", ""),
        workflow_id=item.get("workflow_id", ""),
        workflow_slug=item.get("workflow_slug", ""),
        workflow_revision=int(item.get("workflow_revision") or 0),
        derived_from_workflow_id=item.get("derived_from_workflow_id", ""),
        derived_from_revision=int(item.get("derived_from_revision") or 0),
    )


def _row_times(row: Any) -> list[float] | None:
    """The start and end time of the run in *row*, then those of its steps; None when the
    restore cannot read *row*, which can come from a file that is no registry."""
    if not isinstance(row, dict) or row.get("private_payload"):
        return None
    try:
        run = _run_from_row(row)
        times = [run.started_at, run.finished_at]
        for task in run.tasks:
            times += [task.started_at, task.finished_at]
        times = [float(value) for value in times]
        usable = (
            all(math.isfinite(value) for value in times)
            and all(isinstance(task.attempts, int) for task in run.tasks)
            and bool(isinstance(run.task_id, str) and run.task_id and isinstance(run.status, str))
        )
        return times if usable else None
    except Exception:
        return None


def _load_runs(self: TaskRunner) -> None:
    # Chosen once, so every snapshot lands in the file this load read even when the
    # default workspace base moves later (macOS: a volume mounting /Volumes/workplace).
    folder = self._registry_dir
    self._runs_file = folder / _own_runs_file(folder, self._RUNS_FILE)
    path = self._runs_path()
    shared = folder / self._RUNS_FILE
    if path != shared and not path.exists() and shared.exists():
        # First start under a per-home name: take this home's rows with it.
        if not _adopt_home_rows(shared, path):
            # A fresh snapshot here would end the retry and strand those rows.
            self._snapshot_recovery_incomplete = True
            logger.error(
                "Could not copy this data home's runs out of %s; writes require a "
                "restart (the file is left as it is)",
                shared,
            )
            return
    if self._workspace_dir and Path(self._workspace_dir) != folder.resolve():
        if not _adopt_workspace_rows(Path(self._workspace_dir), path, self._RUNS_FILE):
            self._snapshot_recovery_incomplete = True
            logger.error(
                "The copy of the earlier task runs is not finished; writes require a restart"
            )
    try:
        from kiro_crew.workflow_memory import read_task_registry

        try:
            raw = read_task_registry(path)
        except TaskSnapshotError:
            self._snapshot_recovery_incomplete = True
            logger.error("Task snapshot recovery incomplete; writes require a restart")
            raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        # No registry yet — seed a fresh one rather than treating a
        # missing file as an error.
        return
    except OSError:
        # File exists but is unreadable (permission error, transient
        # sharing violation, etc.). _load_runs is called from
        # TaskRunner.__init__, so raising here would prevent the runner —
        # and potentially the gateway — from starting. Log loudly and
        # start with an empty in-memory registry without touching the file
        # on disk (so a later, successful read can still recover it).
        self._snapshot_recovery_incomplete = True
        logger.error(
            "Failed to read runs registry %s; starting with an empty "
            "registry (file left untouched)",
            path,
            exc_info=True,
        )
        return
    try:
        items = json.loads(raw)
    except ValueError as exc:
        # Never silently discard run state on a corrupt/truncated file:
        # surface the corruption loudly and preserve the bad file as a
        # sidecar for recovery instead of returning an empty registry.
        bak = path.with_suffix(path.suffix + ".corrupt")
        try:
            replace_with_retry(path, bak)
        except OSError:
            # The rename lost to another handle on the file (Windows sharing
            # violation). Without the fence the first snapshot would write the
            # empty registry over the only copy of the corrupt bytes.
            self._snapshot_recovery_incomplete = True
            logger.error(
                "Runs registry %s is corrupt (%s) and could not be moved to %s; "
                "starting with an empty registry, the file is left in place and "
                "writes require a restart",
                path,
                exc,
                bak,
                exc_info=True,
            )
            return
        logger.error(
            "Runs registry %s is corrupt (%s); preserved as %s, starting with an empty registry",
            path,
            exc,
            bak,
        )
        return
    try:
        from kiro_crew.workflow_memory import read_task_snapshot

        legacy: list[dict] = []
        items = json.loads(read_task_snapshot(path, public_payload=raw, legacy_references=legacy))
    except Exception as exc:
        self._snapshot_recovery_incomplete = True
        logger.error("Failed to read task snapshot (%s)", type(exc).__name__)
        return
    if legacy:
        # A row of exactly the pre-release shape is left out of the restored
        # runs rather than refusing the registry: its payload in the hidden
        # sidecar is never read, so the task cannot resume. Writes are not
        # fenced by it, so the next snapshot rewrites the registry without
        # it; a restart that finds the same rows again logs this once more.
        logger.warning(
            "Left out %d task record(s) from a 0.7.0 pre-release (%s); their private "
            "payloads were not read and those tasks cannot resume. Re-create them to "
            "run them again.",
            len(legacy),
            ", ".join(row["task_id"] for row in legacy),
        )
    for item in items:
        try:
            run = _run_from_row(item)
            # Compensating control: never let per-run trust silently survive a
            # gateway restart. A run recovered from an active state had its
            # auto-approve granted for a live, attended launch; after a crash the
            # user must re-affirm trust on resume (execute_plan re-applies it from
            # the dashboard toggle).
            if run.status in ("running", "pausing", "cancelling"):
                run.auto_approve = False
                safety_override().deactivate_scope(_auto_approve_scope(run.task_id))
            # Crash recovery: if gateway died mid-execution, mark as resumable
            if run.status in ("running", "pausing"):
                if not run.tasks:
                    run.status = "failed"
                    run.error = (
                        "Gateway crashed before task decomposition completed — re-run to continue"
                    )
                    logger.info(
                        "Recovered crashed run %s with no tasks — marked as failed", run.task_id
                    )
                else:
                    run.status = "paused"
                    run.error = run.error or "Gateway crashed during execution — resume to continue"
                    for t in run.tasks:
                        if t.status == TaskStatus.IN_PROGRESS:
                            t.status = TaskStatus.PENDING
                            t.attempts = max(0, t.attempts - 1)
                    logger.info("Recovered crashed run %s — marked as resumable", run.task_id)
            elif run.status == "planning":
                run.status = "failed"
                run.error = "Gateway crashed during planning — re-plan to continue"
                logger.info("Recovered crashed planning run %s — marked as failed", run.task_id)
            elif run.status == "cancelling":
                run.status = "cancelled"
                run.error = run.error or "Gateway crashed during cancellation"
                for t in run.tasks:
                    if t.status == TaskStatus.IN_PROGRESS:
                        t.status = TaskStatus.CANCELLED
                        t.attempts = max(0, t.attempts - 1)
                    elif t.status in (TaskStatus.PENDING, TaskStatus.REVIEWING):
                        t.status = TaskStatus.CANCELLED
                logger.info(
                    "Recovered crashed cancelling run %s — marked as cancelled", run.task_id
                )
            if run.status in ("paused", "planned"):
                # The adoption sweep may resume it (``taskq_bridge._resume``):
                # fair admission holds its record until the sweep decides.
                self._recovery_pending.add(run.task_id)
            origin_project = item.get("origin_project")
            run.origin_project = (
                origin_project if isinstance(origin_project, str) and origin_project else None
            )
            self._runs[run.task_id] = run
            origin = item.get("origin_session_key")
            self._register_run_origin(run.task_id, origin if isinstance(origin, str) else "")
        except Exception as exc:
            self._snapshot_recovery_incomplete = True
            logger.error("Failed to deserialize a task snapshot row (%s)", type(exc).__name__)


def _save_progress(self: TaskRunner, run: Project) -> None:
    save_progress(run)


def _load_checkpoint(self: TaskRunner, spec_path: Path) -> set[str] | None:
    return load_checkpoint(spec_path)


def _build_resume_context(self: TaskRunner, completed: list[Task]) -> str:
    return build_resume_context(completed)


def status(self: TaskRunner) -> dict:
    # Each run row carries its own agent; the top-level one is the latest run's.
    latest = self.current_run
    return build_status(self._runs, self._tasks, latest.agent if latest else "")
