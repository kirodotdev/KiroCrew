"""Every way a task run starts, resumes or stops.

Start admission (one start per id, refused once the gateway closes admission, the
concurrent-run cap without the task queue), the foreground ``run`` and
``start_background`` drivers with their finally-block teardown, the resumable-workspace
guard ``execute_plan`` and ``retry_from_task`` share, and the operator controls (cancel,
pause, delete). ``execute_plan`` and ``retry_from_task`` stay ``TaskRunner`` methods in
``taskrunner.py``, where mypy keeps the narrowing their background closures read; a new
entry point that starts or stops a run still goes here.

Instance fields written: ``_last_id_suffix``, ``_run_session_keys``, ``_runs``,
``_shutdown_started``, ``_stall_cancelled_ids``, ``_start_ids_in_flight``, ``_stop_frozen``,
``_stop_settles``, ``_tasks``.

Instance fields read: ``_consolidator``, ``_ctor_work_dir``, ``_ctx``, ``_fresh``,
``_on_run_dropped``, ``_sessions``, ``_start_lock``, ``_task_admission``, ``_work_dir``,
``_workspace_dir``.
"""

from __future__ import annotations

import asyncio
import hashlib
import math
import os
import re
import time
import unicodedata
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING

from kiro_crew import git_coord, platform_compat, shutdown_event
from kiro_crew.execution_context import ExecutionContext
from kiro_crew.git_coord import (
    WorkspacePathTooLong,
    is_a_long_repo_path,
    long_path_spelling,
    long_windows_path,
    refuse_a_long_repo_path,
)
from kiro_crew.messaging import owner_grants
from kiro_crew.task_models import Project, TaskStatus
from kiro_crew.task_planner import auto_name
from kiro_crew.task_reporter import (
    build_resume_context,
    checkpoint_names_spec,
    format_completion_summary,
    load_checkpoint_folder,
    load_checkpoint_steps,
    save_progress,
)
from kiro_crew.taskrunner_log import logger
from kiro_crew.taskrunner_parts.run_inputs import (
    _UNATTENDED_SOURCES,
    _configured_work_dir,
    _decompose_yaml_with_audit,
    _read_spec_prefix,
    _read_spec_text,
    _resolve_workspace_dir,
    start_folder,
)
from kiro_crew.taskrunner_parts.run_reporting import decompose_recording_refusal
from kiro_crew.taskrunner_parts.run_scope import (
    _SESSION_PREFIX,
    release_run_runtime_after,
    release_unexecuted_run_runtime,
)
from kiro_crew.taskrunner_parts.run_steps import _MonotonicAge
from kiro_crew.workflow_memory import capture_admission_execution

if TYPE_CHECKING:
    from kiro_crew.taskrunner import TaskRunner

#: ``run.error`` of a run whose spec decomposed into no tasks.
_NO_PLAN = "Failed to decompose spec into tasks"


def _observe_background_completion(task: asyncio.Task[None]) -> None:
    """Retrieve failures even after bookkeeping drops the task; awaiting still raises."""
    if not task.cancelled():
        error = task.exception()
        if error is not None:
            # Private task details belong to the scoped run error, never this callback.
            logger.error("TaskRunner background completion failed (%s)", type(error).__name__)


_MAX_CONCURRENT_TASKS = 3  # max simultaneous task runs
#: Finished runs other than cron runs that a start keeps; it prunes the ones whose
#: ``started_at`` is oldest.
_FINISHED_RUNS_KEPT = 10


def _admission_closed(self: TaskRunner) -> bool:
    """Read the gateway shutdown gate without yielding."""
    if getattr(self, "_shutdown_started", False):
        return True
    return getattr(self._sessions, "admission_closed", False) is True


def _stopping(self: TaskRunner) -> bool:
    """Whether this process has begun to stop (``begin_shutdown`` or the stop signal)."""
    return getattr(self, "_shutdown_started", False) is True or shutdown_event.is_set()


def begin_shutdown(self: TaskRunner) -> None:
    """Treat the rest of this process's life as a crash for every active run.

    The gateway calls this before it stops memory, sessions and the MCP broker;
    a stop signal (``shutdown_event``) means the same from the moment it is set.
    A step those stops break must not be read as the run failing. From here on a
    run that is still ``running`` is not re-planned, not marked failed or
    completed, keeps its durable row for the next gateway's adoption sweep and
    keeps its git worktree; ``runs.json`` records it as ``running`` with the
    progress it made. The restart settles it to ``paused`` and resumes it from its
    checkpoint, as after a crash. A run the operator was pausing or cancelling
    ends as before, and no new run is admitted.
    """
    self._shutdown_started = True


async def _reserve_start(self: TaskRunner, task_id: str, run: Project | None = None) -> None:
    """Reserve one start atomically against the shared admission gate.

    ``run`` is the run a restart or resume read before it waited here: a start
    holding the lock first can prune it, so it must still be the registered run.
    """
    async with self._start_lock:
        if run is not None and self._runs.get(task_id) is not run:
            raise ValueError(f"Run {task_id} not found")
        self._require_workflow_ready()
        if self._admission_closed():
            raise ValueError("gateway admission is closed")
        if task_id in self._start_ids_in_flight:
            raise ValueError("Task is already starting")
        prior = self._tasks.get(task_id)
        if prior is not None and not prior.done():
            raise ValueError("Cannot start while the previous run is still finishing")
        settling = self._stop_settles.get(task_id)
        if settling is not None and not settling.done():
            raise ValueError("Cannot start while the previous run is still finishing")
        self._start_ids_in_flight.add(task_id)


def _release_start(self: TaskRunner, task_id: str) -> None:
    self._start_ids_in_flight.discard(task_id)


async def run(
    self: TaskRunner,
    spec_path: str | Path,
    task_id: str = "",
    name: str = "",
    source: str = "",
    workspace_dir: str = "",
    auto_approve: bool = False,
    input_content: str | None = None,
) -> Project:
    self._require_workflow_ready()
    spec_path = Path(spec_path)
    if input_content is not None:
        spec_content = input_content.strip()
    else:
        # The spec path is caller-supplied and may sit on a slow mount, so the
        # existence probe runs in a worker like the read below it.
        if not await asyncio.to_thread(spec_path.exists):
            raise FileNotFoundError(f"Spec not found: {spec_path}")
        # The whole file goes into the LLM prompt, the persisted run and the
        # review context, so it is read through the same descriptor gate as
        # the planning prefix. A refusal fails the run: proceeding on a
        # refused spec is what puts an aliased sensitive file's bytes there.
        gated = await asyncio.to_thread(_read_spec_text, str(spec_path), None)
        if gated is None:
            raise PermissionError(f"Spec file refused by the file gate: {spec_path}")
        spec_content = gated
    if not spec_content:
        raise ValueError("Spec file is empty")
    if not task_id:
        task_id = f"{spec_path.stem}_{int(time.time())}"
    sized = await self._live_config_with_cap()
    if sized is not None:
        self._refresh_from_config(*sized)
    _override = _resolve_workspace_dir(workspace_dir)
    _effective_ws = _override or self._workspace_dir
    admitted = self._runs.get(task_id)
    if admitted is not None and admitted.status == "planning" and admitted.work_dir:
        # The folder ``start_background`` named to its caller, whatever the setting says now.
        task_dir, owns_task_dir = Path(admitted.work_dir), admitted.owns_task_dir
    elif _effective_ws:
        task_dir, owns_task_dir = Path(_effective_ws), False
    else:
        task_dir, owns_task_dir = await asyncio.to_thread(
            _spec_work_dir_owned, self._work_dir, spec_path, _earlier_folders(self._runs.values())
        )
    folder = task_dir
    if long_windows_path(str(task_dir)) is not None:  # the spelling that reaches it, long paths off
        folder = Path(long_path_spelling(str(task_dir)))
    await asyncio.to_thread(folder.mkdir, parents=True, exist_ok=True)
    # Named before `existing` is read, so naming adds no wait between that read and the
    # write of the run below.
    run_name = name or await asyncio.to_thread(auto_name, spec_content, str(spec_path))
    existing = self._runs.get(task_id)
    run = Project(
        spec_path=str(spec_path),
        spec_content=spec_content,
        started_at=time.time(),
        last_task_time=time.time(),
        status="running",
        source=source,
        owns_task_dir=owns_task_dir,
        agent=existing.agent if existing else "",
        include_memory=existing.include_memory if existing else True,
        memory_default=existing.memory_default if existing else False,
        owner_grants_withheld=(
            existing.owner_grants_withheld if existing else owner_grants.DISPATCH_WITHHELD.get()
        ),
        workflow_run_id=existing.workflow_run_id if existing else "",
        workflow_id=existing.workflow_id if existing else "",
        workflow_slug=existing.workflow_slug if existing else "",
        workflow_revision=existing.workflow_revision if existing else 0,
        derived_from_workflow_id=existing.derived_from_workflow_id if existing else "",
        derived_from_revision=existing.derived_from_revision if existing else 0,
        execution_context=existing.execution_context if existing else self._capture_execution(),
        origin_project=existing.origin_project if existing else None,
    )
    # The global timeout counts from here; the watchdog and the executor
    # both read this one age of it, so they cannot disagree after a step.
    _MonotonicAge.of_run_start(run, fresh=True)
    run.task_id = task_id
    run.name = run_name
    run.work_dir = str(task_dir)
    await self._grant_run_trust(run, bool(auto_approve))
    self._runs[task_id] = run
    watchdog_task: asyncio.Task | None = None  # type: ignore[type-arg]
    duration_s = 0.0  # the attempt's awake-clock age, taken as it completes
    history_key = ""
    try:
        # Inside the ``try``: the run already reads ``running``, so a failure here must
        # end it like any other.
        history_key = await self._bound_history_key(run)
        await self._workflow_begin(run)
        await self._workflow_rebind(run)
        await self._apersist_runs()  # persist immediately so crash recovery works
        await self._notify(
            "Task started",
            f"Spec: `{spec_path.name}`\nStarted for: `{task_dir}`\n"
            "In a git repository the steps work at the top of a separate checkout of the whole "
            "repository, on a new branch, also when the run was started for a subfolder. When "
            "that checkout cannot be made, they work straight in the folder.",
            run=run,
        )
        # Held, and saved first, while the length check runs at a long repository (here
        # before any planning is spent, then in init_workspace): a stop or a crash in it
        # keeps TASK_PROGRESS.md.
        if await is_a_long_repo_path(run.work_dir):
            run.progress_kept = True
            await self._apersist_runs()
        await refuse_a_long_repo_path(run.work_dir)
        if run.progress_kept:  # past the check: saved clear, as a crash while planning reads it
            run.progress_kept = False
            await self._apersist_runs()
        if source == "yaml":
            run.tasks = _decompose_yaml_with_audit(
                spec_content, task_id, source=source, spec_name=spec_path.name
            )
        elif spec_path.suffix in (".yaml", ".yml"):
            # The suffix decides the decomposer, not the caller: a cron- or
            # MCP-sourced workflow spec must decompose deterministically too.
            try:
                run.tasks = _decompose_yaml_with_audit(
                    spec_content, task_id, source=source, spec_name=spec_path.name
                )
            except (ValueError, KeyError):
                # Deny by default for UNATTENDED callers (cron/MCP): nobody is
                # watching, so an invalid spec fails with the audit trail above
                # rather than degrading to the unaudited LLM decomposer.
                # Attended callers (chat, dashboard, CLI) keep the fallback —
                # an operator is present to see the plan, and `/task run
                # <file>.yaml` on a non-workflow YAML worked before the gate.
                if source in _UNATTENDED_SOURCES:
                    raise
                logger.warning(
                    "YAML spec %s is not in workflow format; falling back to LLM decomposition",
                    spec_path.name,
                )
                run.tasks = await decompose_recording_refusal(
                    self, run, _NO_PLAN, spec_content, run.work_dir, task_id, agent=run.agent
                )
        else:
            run.tasks = await decompose_recording_refusal(
                self, run, _NO_PLAN, spec_content, run.work_dir, task_id, agent=run.agent
            )
        if not run.tasks:
            run.status = "failed"
            run.error = _NO_PLAN
            await self._notify("Error: Task failed", run.error, run=run)
            return run
        await self._workflow_set_plan(run)
        run.progress_kept = await is_a_long_repo_path(run.work_dir)
        await self._apersist_runs()  # persist tasks so resume works after crash
        try:
            await git_coord.init_workspace(run)
        except WorkspacePathTooLong:
            raise
        except Exception as exc:
            logger.warning("Git coordination init failed: %s", exc)
        checkpoint = await asyncio.to_thread(load_checkpoint_steps, spec_path, spec_content)
        skipped = 0
        if checkpoint and not self._fresh:
            for task in run.tasks:
                # By number and title: two steps of one plan can share a title.
                if (str(task.index), task.title.lower().strip()) in checkpoint:
                    task.status = TaskStatus.PASSED
                    skipped += 1
                else:
                    break
            if skipped:
                resume_ctx = build_resume_context(
                    [t for t in run.tasks if t.status == TaskStatus.PASSED]
                )
                logger.info("Resuming: %d/%d tasks done", skipped, len(run.tasks))
                await self._notify("Resuming", f"{skipped}/{len(run.tasks)} done", run=run)
                pending = [t for t in run.tasks if t.status == TaskStatus.PENDING]
                if pending:
                    pending[0].description = resume_ctx + "\n\n" + pending[0].description
        run.progress_kept = False  # from here this run writes its own progress
        save_progress(run)
        task_list = "\n".join(f"  {t.index}. {t.title}" for t in run.tasks)
        await self._notify("Plan ready", f"{len(run.tasks)} task(s):\n{task_list}", run=run)
        await self._taskq_begin_run(run)
        watchdog_task = asyncio.create_task(self._watchdog_loop(run))
        await self._execute_tasks(run, history_key)
        if run.status == "running" and not self._stopping():
            run.status = "completed"
            run.finished_at = time.time()
            duration_s = _MonotonicAge.of_run_start(run).age(run.started_at)
            await self._apersist_runs()
            await self._notify("Task completed", format_completion_summary(run), run=run)
    except asyncio.CancelledError:
        # Always a cancellation, never read as the stop: the stop ends a run
        # through failures, while a cancel can come from an operator by a path
        # that does not set the status first (Workflow Runs).
        if run.status != "pausing":
            run.status = "cancelling"
        self._reset_incomplete_tasks(run)
    except Exception as exc:
        if self._stopping() and not isinstance(exc, WorkspacePathTooLong):
            # Most likely a service the stop took away; the restart resumes the run.
            logger.warning(
                "Task run %s stopped by the shutdown (%s)", run.task_id, type(exc).__name__
            )
        else:
            logger.exception("Task runner error")
            run.status = "failed"
            run.error = str(exc)
            await self._notify("Error: Task error", str(exc), run=run)
    finally:
        try:
            await asyncio.shield(self._cleanup_run_sessions(run))
        except asyncio.CancelledError:
            pass  # shield was cancelled but cleanup completed
        try:
            frozen = run.status == "running" and self._stopping()
            if frozen:
                # Cut short by the process stopping: record the progress, still
                # ``running``, and leave the queue row and the worktree for the
                # restart to resume (``begin_shutdown``).
                if not run.progress_kept:
                    save_progress(run)
                try:
                    await self._apersist_runs()
                except asyncio.CancelledError:
                    # A cancel that landed during this write ends the run as
                    # asked, below, whichever path sent it.
                    if run.status == "running":
                        run.status = "cancelling"
                frozen = run.status == "running"
            if frozen:
                # No driver is left to end it: a later pause or cancel
                # settles it directly (``_settle_stopped_run``).
                self._stop_frozen.add(run.task_id)
            if not frozen:
                if run.status in ("cancelling", "pausing"):
                    run.status = "paused" if run.status == "pausing" else "cancelled"
                run.finished_at = time.time()
                if not run.progress_kept:
                    save_progress(run)
                await self._apersist_runs()
                await self._taskq_end_run(run)
                if run.branch_name:
                    await self._finalize_git(run)
                await self._workflow_finalize(run, duration_s=duration_s)
                if self._consolidator and history_key:
                    self._consolidator.maybe_consolidate(history_key)
        finally:
            if watchdog_task and not watchdog_task.done():
                watchdog_task.cancel()
    return run


def _spec_work_dir(work_dir: Path, spec_path: Path, earlier: list[tuple[str, str]]) -> Path:
    """The folder a run of *spec_path* works in when no workspace is set: one per spec path.

    Named by the spec's stem and a hash of its full path, both as its folders list them
    (``_listed_spelling``), so two projects' ``TASK.md`` do not share a folder, and a run
    of the same spec again finds the files its earlier runs left. A spec whose earlier
    runs worked in ``<work dir>/<stem>``, the stem as the caller spelled it (its checkpoint
    beside it, whatever that run's status or text, ``checkpoint_names_spec``, or a run of
    it in *earlier*, the registry's ``(spec path, work dir)`` pairs) keeps that folder
    while it has no folder of its own; nothing is moved. So does one
    whose checkpoint names the folder it ran in (``load_checkpoint_folder``) when the
    spec's path hashes to another name, as it does after the spec's folder moved; only a
    ``<stem>-<8 hex>`` folder is taken, the name a run of this spec gives its folder,
    and only while the spec the checkpoint ran for is gone or is this spec, so a copy
    gets its own. A spec path the file gate refuses gets ``<stem>`` (``_listed_spec``).
    """
    legacy = work_dir / spec_path.stem
    listed = _listed_spec(spec_path)
    if listed is None:
        return legacy
    key = os.path.normcase(str(listed))
    own = work_dir / f"{listed.stem}-{hashlib.sha256(os.fsencode(key)).hexdigest()[:8]}"
    if own.exists():
        return own
    # The folder the spec's checkpoint names, used when the spec's path now hashes to
    # another name because the spec moved. Any other name, or a link there, is no
    # folder a run of this spec made.
    ran_in = load_checkpoint_folder(spec_path)
    if (
        ran_in
        and re.fullmatch(rf"{re.escape(listed.stem)}-[0-9a-f]{{8}}", ran_in)
        and not platform_compat.is_link_or_junction(work_dir / ran_in)
        and (work_dir / ran_in).is_dir()
    ):
        return work_dir / ran_in
    if not legacy.is_dir():
        return own
    if checkpoint_names_spec(spec_path) or any(
        _is_folder(Path(ran_in), legacy) and _spec_key(Path(spec)) == key
        for spec, ran_in in earlier
    ):
        return legacy
    return own


def _earlier_folders(runs: Iterable[Project]) -> list[tuple[str, str]]:
    """Each saved run's ``(spec path, folder it started in)``, for ``_spec_work_dir``.

    A run that got a worktree works in it (``work_dir``), so its start folder is the one
    ``init_workspace`` recorded (``start_dir``). A worktree run saved without it names
    no folder here, and the spec's checkpoint is what finds its old folder.
    """
    return [
        (r.spec_path, r.start_dir or ("" if r.worktree_path else r.work_dir))
        for r in runs
        if r.spec_path
    ]


def _spec_work_dir_owned(
    work_dir: Path, spec_path: Path, earlier: list[tuple[str, str]]
) -> tuple[Path, bool]:
    """``_spec_work_dir`` and whether the run owns that folder (``Project.owns_task_dir``).

    Only the spec's own ``<stem>-<hash>`` folder is the runner's. The old ``<stem>``
    folder an earlier run worked in may have been a workspace the user set, so a run
    that keeps it treats it as the user's, and a repository there gets a worktree.
    A spec path the file gate refuses gets that ``<stem>`` folder (``_listed_spec``).
    """
    folder = _spec_work_dir(work_dir, spec_path, earlier)
    return folder, folder != work_dir / spec_path.stem


def _is_folder(ran_in: Path, folder: Path) -> bool:
    """True when *ran_in* names *folder*, also in another spelling the volume opens as it."""
    if ran_in == folder:
        return True
    return _folded(ran_in.name) == _folded(folder.name) and _same_file(ran_in, folder)


def _spec_key(spec_path: Path) -> str | None:
    """*spec_path* as one spelling: resolved, as its folders list it, case-folded on Windows.

    None for a path the file gate refuses (``_listed_spec``), which matches no spec.
    """
    listed = _listed_spec(spec_path)
    return None if listed is None else os.path.normcase(str(listed))


def _listed_spec(spec_path: Path) -> Path | None:
    """*spec_path* as the file gate resolved it, spelled as its folders list it.

    The path the gate returns is the one it checked, so it is used as is: resolving
    *spec_path* again would follow a link swapped since. None, with no file touched, for
    a path the file gate refuses (``hooks.validate_file_path``: a share on Windows, where
    a probe is a network logon, or a sensitive location). Every spec path the folder pick
    resolves comes through here: the spec being started and each saved run's, so a
    refused one is never resolved or listed, both take one spelling, and a refused spec
    being started keeps its ``<stem>`` folder, named from the file name alone as on main,
    without the hash or the checkpoint reads.
    """
    from kiro_crew.hooks import validate_file_path

    admitted = validate_file_path(str(spec_path))
    if not admitted:
        return None
    return _listed_spelling(Path(admitted))


def _listed_spelling(path: Path) -> Path:
    """*path* with each part spelled as its folder lists it.

    A macOS volume by default opens ``TASK.md`` for ``task.md``, and a name in either
    Unicode form (an accented letter as one code point, or as a letter and a combining
    accent) for the other, while ``resolve()`` keeps the caller's spelling. So a part its folder does not list as given
    takes the listed name that differs only in case or form and is the same file. On a
    volume that tells them apart, such a listed name is another file and is not taken. A
    folder that cannot be listed keeps the part as given.
    """
    spelled = Path(path.anchor)
    for part in path.parts[1:]:
        try:
            names = os.listdir(spelled)
        except OSError:
            names = []
        if part not in names:
            given = spelled / part
            folded = _folded(part)
            part = next(
                (n for n in names if _folded(n) == folded and _same_file(spelled / n, given)),
                part,
            )
        spelled = spelled / part
    return spelled


def _folded(name: str) -> str:
    return unicodedata.normalize("NFC", name).casefold()


def _same_file(a: Path, b: Path) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def _task_id_taken(runner: TaskRunner, task_id: str) -> bool:
    return (
        task_id in runner._runs
        or task_id in runner._tasks
        or task_id in runner._start_ids_in_flight
    )


def mint_task_id(self: TaskRunner, spec_path: str | Path) -> str:
    """A fresh task id for *spec_path*: ``<spec stem>_<nanoseconds>``.

    Nanosecond IDs avoid routine same-second collisions. The suffix also only
    ever grows, so two ids minted before either run is registered (fair
    admission links one first) still differ on a coarse clock.
    """
    id_suffix = max(time.time_ns(), self._last_id_suffix + 1)
    task_id = f"{Path(spec_path).stem}_{id_suffix}"
    while _task_id_taken(self, task_id):
        id_suffix += 1
        task_id = f"{Path(spec_path).stem}_{id_suffix}"
    self._last_id_suffix = id_suffix
    return task_id


async def start_background(
    self: TaskRunner,
    spec_path: str | Path,
    agent: str = "",
    name: str = "",
    source: str = "",
    workspace_dir: str = "",
    auto_approve: bool = False,
    *,
    session_key: str = "",
    execution_context: ExecutionContext | None = None,
    input_content: str | None = None,
    task_id: str = "",
    include_memory: bool = True,
    memory_default: bool = False,
) -> str:
    """Plan and execute *spec_path* in the background; returns the task id.

    ``session_key`` is keyword-only and optional so every existing caller is
    unchanged. It names the conversation this run was started FROM and is
    handed to the notify sink, which is what lets a stall-worthy notice (an
    approval request, a denial) reach the surface the operator started the
    task on rather than one hard-wired destination.

    *task_id*, from :func:`mint_task_id`, is the id a caller recorded before
    the start (fair admission links it first); one already in use is refused.

    *include_memory* (default on) gives every step the memory group; off, steps
    get lessons and project context only. *memory_default* marks a run the
    model's ``task_run`` started without naming it: agent.subagent_memory decides.
    A run started inside ``owner_grants.dispatching(True)`` (a non-owner's channel turn
    or command) keeps that mark.
    """
    execution = await capture_admission_execution(
        self._ctx,
        session_key,
        execution_context=execution_context,
        capture_fn=self._capture_execution,
    )
    if self._admission_closed():
        raise ValueError("gateway admission is closed")
    self._require_workflow_ready()
    # Validate the per-run workspace override before entering the admission
    # lock so a bad/sensitive path fails without blocking other starts.
    picked = _resolve_workspace_dir(workspace_dir)
    origin_project = await start_folder(session_key, picked)
    work_dir, owns_task_dir = picked or await _configured_work_dir(self), False
    if not work_dir:
        folder, owns_task_dir = await asyncio.to_thread(
            _spec_work_dir_owned,
            self._ctor_work_dir,
            Path(spec_path),
            _earlier_folders(self._runs.values()),
        )
        work_dir = str(folder)
    try:
        from kiro_crew.hooks import validate_file_path

        safe_sp = validate_file_path(str(spec_path))
        if input_content is not None:
            early_content = input_content[:4000]
        elif safe_sp:
            early_content = await asyncio.to_thread(
                _read_spec_prefix,
                safe_sp,
                4000,
            )
        else:
            early_content = ""
    except Exception:
        early_content = ""

    # Admission is one transaction: concurrency check, pruning, unique ID
    # allocation, placeholder persistence, and task registration. In
    # particular, do not release this lock while _apersist_runs() yields;
    # otherwise two same-spec starts can both pass the limit and overwrite
    # each other's timestamp-based ID before either appears in _tasks.
    async with self._start_lock:
        self._require_workflow_ready()
        if self._admission_closed():
            raise ValueError("gateway admission is closed")
        active = sum(1 for task in self._tasks.values() if not task.done())
        if self._task_admission is None and active >= _MAX_CONCURRENT_TASKS:
            raise ValueError(
                f"Too many concurrent tasks ({active}/{_MAX_CONCURRENT_TASKS}). "
                "Cancel or wait for a running task to finish."
            )

        completed = [
            done_id
            for done_id, run in self._runs.items()
            if run.status in ("completed", "failed", "cancelled")
        ]
        # A run whose restart or resume is reserved (``_start_ids_in_flight``) or whose
        # stop is still being written (``_stop_settles``) reads finished but is never pruned.
        held = self._start_ids_in_flight | {
            done_id for done_id, settle in self._stop_settles.items() if not settle.done()
        }
        # Finished cron runs are always purged, except a held one.
        cron = {done_id for done_id in completed if self._runs[done_id].source == "cron"}
        cron_done = [done_id for done_id in completed if done_id in cron and done_id not in held]
        for done_id in cron_done:
            self._runs.pop(done_id, None)
            self._stall_cancelled_ids.discard(done_id)
            self._run_session_keys.pop(done_id, None)
        # Oldest by start: a restart, a resume or a plan's execution stamps a new
        # ``started_at`` but keeps the run's place in ``_runs``. A run with no stamp (a
        # plan cancelled before it ran) is no newer than the stamped finished run just
        # before it, any finished run inserted after it, or its own cancel
        # (``finished_at``), and goes before a stamped run it ties with, so it is never
        # kept over the stamped run just before it or any run after it; equal keys keep
        # insertion order. A held run keys the runs around it like any other; a held cron
        # run keys none of them.
        other_ids = [done_id for done_id in completed if done_id not in cron]
        stamps = [self._runs[done_id].started_at or 0.0 for done_id in other_ids]
        earlier, before = 0.0, []
        for stamp in stamps:
            before.append(earlier := stamp or earlier)
        started: dict[str, tuple[float, int]] = {}
        lowest = math.inf
        for done_id, stamp, earlier in reversed(list(zip(other_ids, stamps, before))):
            cancelled = self._runs[done_id].finished_at or math.inf
            started[done_id] = (stamp, 1) if stamp else (min(earlier, lowest, cancelled), 0)
            lowest = min(lowest, started[done_id][0])
        other_done = [
            done_id for done_id in sorted(other_ids, key=started.__getitem__) if done_id not in held
        ]
        for done_id in other_done[:-_FINISHED_RUNS_KEPT]:
            self._runs.pop(done_id, None)
            self._stall_cancelled_ids.discard(done_id)
            self._run_session_keys.pop(done_id, None)

        if not task_id:
            task_id = mint_task_id(self, spec_path)
        elif _task_id_taken(self, task_id):
            raise ValueError(f"task id {task_id} is already in use")
        self._start_ids_in_flight.add(task_id)

        try:
            self._runs[task_id] = Project(
                spec_path=str(spec_path),
                spec_content=early_content,
                task_id=task_id,
                name=name or Path(spec_path).stem,
                status="planning",
                started_at=time.time(),
                source=source,
                auto_approve=bool(auto_approve),
                owner_grants_withheld=owner_grants.DISPATCH_WITHHELD.get(),
                agent=agent,
                include_memory=include_memory is True,
                memory_default=memory_default is True,
                execution_context=execution,
                origin_project=origin_project,
                work_dir=work_dir,
                owns_task_dir=owns_task_dir,
            )
            self._register_run_origin(task_id, session_key)
            await self._bind_run_execution(
                self._runs[task_id], f"{_SESSION_PREFIX}:{task_id}:runtime"
            )
            await self._workflow_begin(self._runs[task_id])
            persist_task = asyncio.create_task(self._apersist_runs())
            try:
                await asyncio.shield(persist_task)  # durable before background execution
            except BaseException:
                # The off-thread atomic write cannot be cancelled once it
                # starts. Drain it before the outer rollback persists the
                # empty post-removal snapshot, or this stale planning row
                # can land after cleanup and reappear on restart.
                await asyncio.shield(persist_task)
                raise

            async def _wrapped() -> None:
                try:
                    await self.run(
                        spec_path,
                        task_id=task_id,
                        name=name,
                        source=source,
                        workspace_dir=workspace_dir,
                        auto_approve=auto_approve,
                        **({"input_content": input_content} if input_content is not None else {}),
                    )
                except Exception as exc:
                    logger.exception("start_background task %s failed", task_id)
                    placeholder = self._runs.get(task_id)
                    if placeholder and placeholder.status == "planning":
                        placeholder.status = "failed"
                        placeholder.error = str(exc)
                        await self._apersist_runs()
                        # run() raised before its lifecycle ``try``, so no finally ended
                        # the workflow run registered above; end it as the run ended.
                        await self._workflow_finalize(placeholder)
                finally:
                    self._tasks.pop(task_id, None)

            self._tasks[task_id] = asyncio.create_task(_wrapped())
            self._tasks[task_id].add_done_callback(_observe_background_completion)
            return task_id
        except BaseException:
            rollback_run = self._runs.pop(task_id, None)
            self._run_session_keys.pop(task_id, None)
            if rollback_run is not None:
                delete_task = asyncio.create_task(self._workflow_delete_link(rollback_run))
                try:
                    await asyncio.shield(delete_task)
                except asyncio.CancelledError:
                    await asyncio.shield(delete_task)
                except Exception:
                    logger.warning(
                        "Failed to remove cancelled background workflow %s",
                        task_id,
                        exc_info=True,
                    )
                cleanup_persist = asyncio.create_task(self._apersist_runs())
                try:
                    await asyncio.shield(cleanup_persist)
                except asyncio.CancelledError:
                    await asyncio.shield(cleanup_persist)
                except Exception:
                    logger.warning(
                        "Failed to persist cancelled background start %s",
                        task_id,
                        exc_info=True,
                    )
            raise
        finally:
            self._release_start(task_id)


async def delete_run(self: TaskRunner, task_id: str) -> bool:
    self._require_workflow_ready()
    run = self._runs.get(task_id)
    if not run:
        return False
    if run.status == "running":
        run.status = "cancelling"
    bg_task = self._tasks.pop(task_id, None)
    driver_live = bg_task is not None and not bg_task.done()
    if bg_task is not None and driver_live:
        bg_task.cancel()
        release_run_runtime_after(self._sessions, task_id, bg_task)
    self._runs.pop(task_id, None)
    origin = self._run_session_keys.get(task_id)
    try:
        await self._apersist_runs()
    except BaseException:
        self._runs.setdefault(task_id, run)
        raise
    self._stall_cancelled_ids.discard(task_id)
    if self._run_session_keys.get(task_id) == origin:
        self._run_session_keys.pop(task_id, None)
    try:
        await self._workflow_delete_link(run)
    finally:
        if not driver_live:
            # A planned run still holds the runtime its decomposition started; for a
            # run that already ended this is a no-op.
            await release_unexecuted_run_runtime(self._sessions, task_id)
    try:
        # Resolved from ``kiro_crew.sel`` at call time, not through the
        # module-level binding, so a substituted SEL factory is observed.
        from kiro_crew.sel import sel

        sel().log_tool_invocation(
            session_key="dashboard",
            source="taskrunner",
            tool_name="delete_run",
            outcome="deleted",
            metadata={"task_id": task_id, "status": run.status, "source": run.source},
        )
    except Exception:
        logger.debug("SEL audit failed for delete_run %s", task_id)
    if self._on_run_dropped is not None:
        self._on_run_dropped(task_id)
    return True


def _mark_cancelling(runner: TaskRunner, run: Project) -> None:
    """Move a running run, or one its driver is still pausing, to ``cancelling``.

    A cancel sent while a pause is in progress wins: the driver's ``finally``
    then ends the run ``cancelled``. The pause's cancel arm may already have
    kept the unfinished steps pending, so they are cancelled here, the same end
    state as a cancel on a running run. A stop-frozen run whose pause is
    already being written (``_stop_settles``) keeps that pause.
    """
    if run.status == "running":
        run.status = "cancelling"
    elif run.status == "pausing" and run.task_id not in runner._stop_settles:
        run.status = "cancelling"
        runner._reset_incomplete_tasks(run)


def cancel(self: TaskRunner, task_id: str | None = None, *, exact: bool = False) -> None:
    """Cancel running or pausing tasks. Sets status to 'cancelling'; the finally
    block in run()/retry_from_task() handles actual cleanup and final status."""
    if task_id:
        matches = [] if exact else [r for r in self._runs.values() if r.name == task_id]
        keys = [r.task_id for r in matches] if matches else [task_id]
        for key in keys:
            run = self._runs.get(key)
            if run:
                _mark_cancelling(self, run)
            t = self._tasks.get(key)
            if t and not t.done():
                t.cancel()
            if run and run.status == "cancelling":
                _settle_if_stop_frozen(self, run)
    else:
        for run in self._runs.values():
            _mark_cancelling(self, run)
        for t in list(self._tasks.values()):
            if not t.done():
                t.cancel()
        for run in list(self._runs.values()):
            if run.status == "cancelling":
                _settle_if_stop_frozen(self, run)


async def cancel_paused(self: TaskRunner, task_id: str) -> bool:
    """End one named PAUSED or PLANNED run as cancelled; True only once that is persisted.

    A plan waiting for approval is ``planned`` with its Workflows run paused, and has
    no worktree yet. A paused run has no driver task to settle it, and ``cancel()`` (with or without
    an id) must keep leaving paused runs resumable, so this is a separate, awaited
    call for a deliberate stop. The settle is registered in ``_stop_settles`` under
    ``_start_lock``, where ``_reserve_start`` looks: a resume cannot begin while the
    run's worktree is being finalized, and a call that finds a start already
    reserved, or a run that is neither, returns False. If persisting fails, the run
    goes back to the status it had and the error propagates, so the cancel can be
    repeated.
    """
    async with self._start_lock:
        run = self._runs.get(task_id)
        prior = self._tasks.get(task_id)
        if (
            run is None
            or run.status not in ("paused", "planned")
            or task_id in self._start_ids_in_flight
            or task_id in self._stop_settles
            or (prior is not None and not prior.done())
        ):
            return False
        target: Project = run
        steps = [(step, step.status) for step in target.tasks]
        finished_at = target.finished_at
        was = target.status

        async def _end() -> None:
            try:
                # No git cleanup: the pause already did it, and a run recovered as
                # paused keeps its worktree for a resume. Removing it again could
                # delete a checkout that has since taken that path.
                await self._settle_stopped_run(target, finalize_git=False)
            except BaseException:
                target.status = was
                target.finished_at = finished_at
                for step, status in steps:
                    step.status = status
                raise
            if self._on_run_dropped is not None:
                self._on_run_dropped(task_id)
            # A cancelled plan never runs, so the runtime its decomposition started is
            # freed here; a paused run's driver already freed its own.
            await release_unexecuted_run_runtime(self._sessions, task_id)

        target.status = "cancelling"
        self._reset_incomplete_tasks(target)
        settle = asyncio.ensure_future(_end())
        self._stop_settles[task_id] = settle
        settle.add_done_callback(_observe_background_completion)
    # Shielded: the write finishes, or rolls back, even if this caller is cancelled.
    await asyncio.shield(settle)
    return True


def pause(self: TaskRunner, task_id: str) -> None:
    """Pause a running task. Sets status to 'pausing'; the finally block sets 'paused'."""
    run = self._runs.get(task_id)
    if not run:
        # Names repeat (the spec stem): the running namesake, else the newest.
        matches = [r for r in self._runs.values() if r.name == task_id]
        if matches:
            run = next((r for r in reversed(matches) if r.status == "running"), matches[-1])
    if not run or run.status != "running":
        return
    run.status = "pausing"
    t = self._tasks.get(run.task_id)
    if t and not t.done():
        t.cancel()
    _settle_if_stop_frozen(self, run)


def _settle_if_stop_frozen(runner: TaskRunner, run: Project) -> None:
    """Schedule the end of a run the stop froze, now that the operator asked for one.

    Its driver already exited (the stop's ``running`` checkpoint), so nothing
    else would write the paused or cancelled outcome or end its queue row, and
    the restart would resume a run the operator stopped.
    """
    frozen: set[str] = getattr(runner, "_stop_frozen", set())
    if run.task_id not in frozen:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return  # a stop-frozen run only exists inside the gateway's loop
    frozen.discard(run.task_id)
    settle = loop.create_task(runner._settle_stopped_run(run))
    # Held apart from ``_tasks``: a second cancel cancels what ``_tasks`` holds,
    # and this write must finish however often the operator asks.
    runner._stop_settles[run.task_id] = settle
    settle.add_done_callback(_observe_background_completion)


async def _settle_stopped_run(self: TaskRunner, run: Project, *, finalize_git: bool = True) -> None:
    """End a stop-frozen run as its driver's ``finally`` would have, after a pause or cancel."""
    try:
        run.status = "paused" if run.status == "pausing" else "cancelled"
        run.finished_at = time.time()
        if not run.progress_kept:
            save_progress(run)
        await self._apersist_runs()
        await self._taskq_end_run(run)
        if run.branch_name and finalize_git:
            await self._finalize_git(run)
        await self._workflow_finalize(run)
    finally:
        self._stop_settles.pop(run.task_id, None)


async def _finalize_git(self: TaskRunner, run: Project) -> None:
    """Clean up the run's worktree; a folder that is kept is named in the saved ``run.error``."""
    error = run.error
    try:
        await git_coord.finalize(run)
    except Exception:
        logger.debug("Git finalize failed", exc_info=True)
    if run.error != error:
        await self._apersist_runs()


async def _ensure_resumable_workspace(self: TaskRunner, run: Project, verb: str) -> bool:
    """Validate (and if possible recover) the worktree of a resumed run.

    Directory-exists alone is not enough: ``git worktree remove``
    deregisters and deletes in separate steps, so an interrupted
    ``finalize()`` (or the worktree being removed out from under the run
    some other way) can leave the directory present but not registered as
    a git worktree -- resuming against it would silently dispatch every
    remaining step against a non-git directory while still reporting them
    completed. Returns True when the run may proceed. On unrecoverable
    loss the run is failed closed (persisted and notified) and False is
    returned; the caller must return without dispatching any steps.
    """
    if not run.branch_name or await git_coord.workspace_is_valid(run):
        return True
    run.error = ""
    if await git_coord.reinit_workspace_for_retry(run):
        return True
    reason = f": {run.error}" if run.error else ""
    run.status = "failed"
    run.error = (
        "Task Runner workspace worktree was lost and "
        f"could not be restored before {verb}{reason}"
    )
    run.finished_at = time.time()
    await self._apersist_runs()
    await self._notify(
        f"Error: {verb.capitalize()} failed",
        f"Workspace could not be restored{reason}",
        run=run,
    )
    return False
