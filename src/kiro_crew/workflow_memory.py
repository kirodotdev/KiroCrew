"""Workflow memory routing carried by each ordinary run record."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, overload

from kiro_crew import platform_compat, windows_acl
from kiro_crew.agent_files import AGENT_FILENAME
from kiro_crew.atomic_write import atomic_write, fsync_dir, read_bytes_with_retry
from kiro_crew.execution_context import (
    MEMBER_ON_GLOBAL_REASON,
    MEMBER_WITHOUT_IDENTITY_REASON,
    ExecutionContext,
    MemoryStoreRef,
    bind_session_execution,
    execution_from_record,
    stricter_memory_mode,
    unavailable_reason,
    validate_execution,
)


class WorkflowMemoryError(RuntimeError):
    """A run's original execution context is unavailable."""


class WorkflowAllocatorError(WorkflowMemoryError):
    """The run-id allocator refused; no memory store was involved."""


_RUN_ID_MAX = (1 << 64) - 1
_RUN_ID_ENABLED = b"1"
#: The template a caller with no carrier of its own runs: the default agent.
_FLOOR_TEMPLATE = AGENT_FILENAME[: -len(".json")]

logger = logging.getLogger(__name__)


def _allocator_path(path: Path, anchor: Path) -> None:
    """Refuse *path* when a link BELOW *anchor* bends where it lands.

    *anchor* is the parent of the workflows directory. A link at or above it
    is the operator's own layout -- a symlinked ``$HOME`` (``/home/u ->
    /local/home/u``), a data home relocated onto another disk -- the same two
    layouts ``atomic_write``'s parent-link guard trusts. Every directory below
    the anchor is one the allocator creates itself, so a link there was
    planted: the resolved path must equal the resolved anchor joined with the
    lexical names below it. Containment would not do -- a link onto another
    directory inside the same tree resolves to a contained path while still
    landing the counter somewhere never named.
    """
    try:
        below = path.relative_to(anchor).parts
    except ValueError:
        raise WorkflowAllocatorError("Workflow allocator path is redirected") from None
    expected = anchor.resolve().joinpath(*below)
    if platform_compat.strip_extended_length_prefix(
        path.resolve()
    ) != platform_compat.strip_extended_length_prefix(expected):
        raise WorkflowAllocatorError("Workflow allocator path is redirected")


def _allocator_owner(path: Path, info: os.stat_result) -> None:
    if platform_compat.IS_POSIX:
        owned = info.st_uid == platform_compat.local_user_id()
    else:
        sid = platform_compat.current_user_sid()
        try:
            security = windows_acl.describe(path)
            # Elevated Windows creation defaults to the local Administrators
            # owner. The same SID on a share belongs to a different machine. The
            # owner-trust rule is shared with the relocated scratch-root adoption
            # (:func:`kiro_crew.config.paths.scratch_root_owner_refusal`) so the two
            # cannot drift.
            owned = windows_acl.owner_is_trusted_allocator(
                security.owner_sid, security.volume_is_local, sid or ""
            )
        except windows_acl.AclUnavailable as exc:
            raise WorkflowAllocatorError("Workflow allocator owner is unavailable") from exc
    if not owned:
        raise WorkflowAllocatorError("Workflow allocator owner is invalid")


def _allocator_file(path: Path, fd: int, anchor: Path) -> None:
    """Validate the opened object, not just its pre-open spelling."""
    _allocator_path(path, anchor)
    info = os.fstat(fd)
    named = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not os.path.samestat(info, named):
        raise WorkflowAllocatorError("Workflow allocator file identity is invalid")
    _allocator_owner(path, info)
    # On Windows owner-only access is a DACL, not synthesized st_uid/mode bits.
    platform_compat.restrict_to_owner(path)


def _read_run_high_water(path: Path, anchor: Path) -> int | None:
    _allocator_path(path, anchor)
    try:
        fd = os.open(
            path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        )
    except FileNotFoundError:
        return None
    try:
        _allocator_file(path, fd, anchor)
        raw = os.read(fd, 257)
    finally:
        os.close(fd)
    try:
        row = json.loads(raw)
        if (
            len(raw) > 256
            or not isinstance(row, dict)
            or set(row) != {"version", "high_water"}
            or type(row["version"]) is not int
            or row["version"] != 1
            or type(row["high_water"]) is not int
            or not 0 <= row["high_water"] <= _RUN_ID_MAX
        ):
            raise ValueError("invalid high water")
        return row["high_water"]
    except (ValueError, TypeError) as exc:
        raise WorkflowAllocatorError("Workflow allocator counter is invalid") from exc


def _write_run_high_water(path: Path, value: int, anchor: Path) -> None:
    _allocator_path(path, anchor)
    atomic_write(
        path,
        json.dumps({"version": 1, "high_water": value}),
        fsync=True,
        restrict_to_owner=True,
    )
    fsync_dir(path.parent)


def allocate_run_id(floor: int = 0) -> str:
    """Burn one numeric ID without granting authority (one off-loop transaction).

    An empty lock is NOT an enablement witness. Whichever contender takes the
    lock first persists the initial counter, then writes/fsyncs the witness on
    this permanent inode, before allocating. A creator delayed before locking
    is therefore harmless. A crash before the witness can resume initialization;
    after the witness, missing/corrupt counters fail closed, never reseed.
    """
    if type(floor) is not int or not 0 <= floor <= _RUN_ID_MAX:
        raise WorkflowAllocatorError("Workflow allocator recovery floor is invalid")
    try:
        from kiro_crew.workflows.store import default_workflows_dir

        root = default_workflows_dir().absolute()
        # Links at or above the workflows directory's parent are the operator's
        # layout; the directory itself and both files below it must be real.
        anchor = root.parent
        for directory in (root.parent, root):
            _allocator_path(directory, anchor)
            platform_compat.make_owner_only_dir(directory)
            _allocator_owner(directory, directory.stat())
            platform_compat.restrict_dir_to_owner(directory)
        lock = root / ".run-id.lock"
        counter = root / ".run-id.json"
        _allocator_path(lock, anchor)
        # Never truncate/replace/unlink the lock inode, including during init.
        fd = platform_compat.open_create_or_existing(
            lock, os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600
        )
        try:
            with platform_compat.file_lock(fd, exclusive=True, required=True):
                _allocator_file(lock, fd, anchor)
                os.lseek(fd, 0, os.SEEK_SET)
                witness = os.read(fd, 2)
                if witness not in (b"", _RUN_ID_ENABLED):
                    raise WorkflowAllocatorError("Workflow allocator witness is invalid")
                high = _read_run_high_water(counter, anchor)
                if high is None:
                    if witness:
                        raise WorkflowAllocatorError("Workflow allocator counter is missing")
                    high = floor
                if not witness:
                    # Re-sync even an existing initial counter: its previous
                    # publisher may have died between replace and directory sync.
                    _write_run_high_water(counter, high, anchor)
                    os.lseek(fd, 0, os.SEEK_SET)
                    if os.write(fd, _RUN_ID_ENABLED) != 1:
                        raise OSError("short workflow allocator witness write")
                # A prior witness sync may have failed after its byte was
                # visible. Every successful transaction firms it up before issue.
                os.fsync(fd)
                fsync_dir(root)
                fsync_dir(root.parent)
                fsync_dir(root.parent.parent)
                high = max(high, floor)
                while high < _RUN_ID_MAX:
                    high += 1
                    candidate = f"wf_{high:06d}"
                    _write_run_high_water(counter, high, anchor)
                    return candidate
                _write_run_high_water(counter, high, anchor)
                raise WorkflowAllocatorError("Workflow run ID space is exhausted")
        finally:
            os.close(fd)
    except OSError as exc:
        raise WorkflowAllocatorError("Workflow allocator I/O failed") from exc


@overload
def read_binding(run_id: str, *, required: Literal[True], record=None) -> dict[str, Any]: ...


@overload
def read_binding(
    run_id: str, *, required: Literal[False] = False, record=None
) -> dict[str, Any] | None: ...


@overload
def read_binding(run_id: str, *, required: bool, record=None) -> dict[str, Any] | None: ...


def read_binding(run_id: str, *, required: bool = False, record=None) -> dict[str, Any] | None:
    """Read only the run's owner record, with no parallel identity registry."""
    if record is None:
        from kiro_crew.workflows.store import WorkflowRunStore

        path = WorkflowRunStore()._path_for(run_id)
        try:
            record = json.loads(read_bytes_with_retry(path).decode("utf-8"))
        except FileNotFoundError:
            if required:
                raise WorkflowMemoryError("Workflow run is unavailable") from None
            return None
    if not isinstance(record, dict):
        raise WorkflowMemoryError("Workflow run is malformed")
    execution = execution_from_record(record, required=required)
    if execution is None:
        return None
    return {
        "run_id": run_id,
        "memory_store": execution.store.legacy_name,
        "origin": record.get("session_key", ""),
        "memory_mode": execution.memory_mode,
        "execution_context": execution.to_record(),
    }


def _bind_step(
    key: str,
    execution: ExecutionContext,
    step_agent: str | None,
    mcp_servers: list[str] | None,
    backend: str | None,
    session: str | None = None,
) -> None:
    """:meth:`WorkflowScope.prepare`'s bind. Blocking.

    A named *session* keeps the record its first call bound: a later call that names
    no servers reuses it, and one whose servers differ is refused
    (``mcp_servers_fixed``), since a session's servers are set on its first call.
    """
    from kiro_crew import automated_mcp_scope
    from kiro_crew.execution_context import read_session_execution
    from kiro_crew.worker_mcp_selection import FIXED_CODE, SelectionRefused

    if step_agent is not None:
        first = None
        if session is not None:
            try:
                first = read_session_execution(key)
            except (OSError, ValueError):
                first = None
            if first is not None and first.store != execution.store:
                first = None
            if first is not None and mcp_servers is None:
                return
        execution = automated_mcp_scope.step_execution(
            execution, mcp_servers, agent=step_agent, backend=backend
        )
        if first is not None:
            if first == execution:
                return
            raise SelectionRefused(
                f"workflow session {session!r} already has its MCP servers: they are set "
                f"on its first call. Leave mcp_servers out on its later calls, or use "
                f"another session",
                FIXED_CODE,
            )
    else:
        # The turn's own re-bind (no *step_agent*) after a step's prepare: a session
        # that already holds a record of this run's store keeps it, whatever it is,
        # so the run's wider record never replaces a step's. Another store still
        # raises in the bind below.
        try:
            current = read_session_execution(key)
        except (OSError, ValueError):
            current = None
        if current is not None and current.store == execution.store:
            return
    bind_session_execution(key, execution)


def capture_execution(*session_keys: str) -> ExecutionContext:
    """Capture routing before an asynchronous operation can change its parent."""
    from kiro_crew.execution_context import capture_session_execution

    items = [capture_session_execution(key) for key in dict.fromkeys(session_keys) if key]
    contexts = [item for item in items if item is not None]
    if not contexts:
        return ExecutionContext(None, MemoryStoreRef("default"), "template", _FLOOR_TEMPLATE)
    selected = contexts[0]
    if any(item.store != selected.store for item in contexts):
        raise WorkflowMemoryError("Workflow caller and delivery memory must match")
    return selected.with_mode(stricter_memory_mode(*(item.memory_mode for item in contexts)))


def inherited_step_agent(execution: ExecutionContext | None) -> str:
    """The agent a run's steps run when the run names none: its caller's template.

    A run freezes the carrier of the chat that started it, and a chat on a custom
    agent binds a ``template`` carrier naming that agent, so its background steps
    get the same MCP servers, tools, hooks and prompt the chat has. ``""`` (the
    configured default agent) for no carrier, for the default-agent floor (so a
    default chat keeps the warm pool's agent), and for any carrier bound to a
    member: a member's or crewmate worker's steps need the crew routing (the
    member claim, the worker's backend) that the step session openers do not
    carry. ``""`` too for an app's own agent: its chat runs the app's registered
    spec through a launch copy (``apps.agent_launch``) the step openers do not
    carry either, and its bare name would let a checkout's same-named spec run.
    ``""`` as well for a template with no user-level spec (one only a checkout's
    ``.kiro/agents`` declares, or one two specs claim with no pin; a spec linked
    into the agents directory counts, as it does for a session's own spec read):
    a step session opens on the run's own working directory, where that name may
    resolve to nothing, so the run keeps the default agent rather than fail to
    start.
    Blocking file I/O when a template is named; call it off the event loop.
    """
    if getattr(execution, "selection_kind", "") != "template" or getattr(
        execution, "member_id", None
    ):
        return ""
    template = str(getattr(execution, "template_id", "") or "")
    if not template or template == _FLOOR_TEMPLATE:
        return ""
    from kiro_crew.agent import session_agent_spec_path
    from kiro_crew.apps.manager import owning_app_for_agent

    if owning_app_for_agent(template) is not None:
        return ""
    # The user-level lookup a session's own spec read makes
    # (``acp.session_mcp._user_agent_spec``): the file, else a linked one.
    from kiro_crew.member_essential_context import linked_global_template_spec

    try:
        if session_agent_spec_path(template) is not None:
            return template
        linked = linked_global_template_spec(
            template, operation="inherited_step_agent", source="unknown"
        )
    except ValueError:
        return ""
    return template if linked is not None else ""


async def capture_admission_execution(
    context, *parents, execution_context=None, inherited_modes=(), capture_fn=None
) -> ExecutionContext:
    """Freeze live restrictions before off-loop capture, without rereading an owned parent."""
    modes = [*inherited_modes]
    live_modes = getattr(context, "_session_memory_modes", None)
    live_resolver = getattr(context, "live_memory_mode_for_session", None)
    if isinstance(live_modes, dict):
        for key in dict.fromkeys(parents):
            if not key:
                continue
            if key in live_modes:
                modes.append(live_modes[key])
            if callable(live_resolver):
                live_mode = live_resolver(key)
                if live_mode is not None:
                    modes.append(live_mode)
    inherited_mode = stricter_memory_mode("persistent", *modes)
    execution = execution_context or await asyncio.to_thread(
        capture_fn or capture_execution, *parents
    )
    mode = stricter_memory_mode(execution.memory_mode, inherited_mode)
    return execution if mode == execution.memory_mode else execution.with_mode(mode)


@dataclass(frozen=True)
class WorkflowScope:
    run_id: str
    store: str
    origin: str
    memory_mode: str = "persistent"
    execution_context: ExecutionContext | None = None

    @classmethod
    async def admit(
        cls,
        run_id,
        context,
        *parents,
        origin=None,
        expected_store=None,
        inherited_modes=(),
        execution_context=None,
    ):
        # Capture once off-loop before admission. A caller that already owns a
        # run passes its frozen carrier directly, even if its parent closed.
        execution = await capture_admission_execution(
            context, *parents, execution_context=execution_context, inherited_modes=inherited_modes
        )
        if execution.member_id is not None and context is None:
            raise WorkflowMemoryError("Member context builder is unavailable")
        if expected_store is not None and execution.store.legacy_name != expected_store:
            raise WorkflowMemoryError("Workflow caller memory changed during admission")
        return cls(
            run_id,
            execution.store.legacy_name,
            origin if origin is not None else next((key for key in parents if key), ""),
            execution.memory_mode,
            execution,
        )

    @classmethod
    async def restore(cls, run_id: str, *, record=None):
        row = await asyncio.to_thread(read_binding, run_id, required=True, record=record)
        execution = execution_from_record(row)
        return cls(
            run_id, execution.store.legacy_name, row["origin"], execution.memory_mode, execution
        )

    async def validate(self) -> None:
        if self.execution_context is None:
            raise WorkflowMemoryError("Workflow execution context is unavailable")
        try:
            await asyncio.to_thread(
                validate_execution, self.execution_context, validate_memory_files=False
            )
        except (OSError, ValueError, RuntimeError) as exc:
            raise WorkflowMemoryError(
                "Workflow memory is unavailable; Global was not used"
            ) from exc

    def worker_key(self, label: str) -> str:
        return f"wf-worker:{self.run_id}:{hashlib.sha256(label.encode()).hexdigest()}"

    async def prepare(
        self,
        context: Any,
        key: str,
        *,
        step_agent: str | None = None,
        mcp_servers: list[str] | None = None,
        backend: str | None = None,
        session: str | None = None,
    ) -> str:
        """Bind the run's record to *key*.

        *session* is the ``session=`` name a step's call gave, whose servers are
        fixed at its first call (:func:`_bind_step`).

        A step (*step_agent* given, ``""`` for the run's template) binds the record
        its MCP servers make (``automated_mcp_scope.step_execution``: what the call
        names in *mcp_servers*, nothing else on the default agent). A call without
        *step_agent* (the turn's own re-bind, the author turn) keeps a step's record
        already on *key*, so it never widens a step back to the run's set.
        """
        execution = self.execution_context
        if execution is None:
            raise WorkflowMemoryError("Workflow execution context is unavailable")
        # Runtime session records carry this same immutable snapshot. The run
        # record remains the authority on restart; no workflow anchor is stored.
        await asyncio.to_thread(
            _bind_step, key, execution, step_agent, mcp_servers, backend, session
        )
        modes = getattr(context, "_session_memory_modes", None)
        if isinstance(modes, dict):
            modes[key] = stricter_memory_mode(execution.memory_mode, modes.get(key, "persistent"))
        return self.store

    async def prompt(
        self,
        context,
        key,
        text,
        *,
        is_new,
        agent,
        cwd,
        provider,
        resumed=False,
        skill_trigger_text: str | None = None,
        include_memory: bool = False,
    ):
        """The turn text for *key*: *text* inside the session context ``build_message`` gives.

        *include_memory* is a call that asked for memory (``ctx.agent(memory=True)``,
        the author turn): every group. Otherwise ``agent.subagent_memory`` decides
        whether the memory group (preferences, facts, history, episodes, memory
        index) is loaded, withheld or loaded and measured; lessons and project are
        kept either way.
        """
        await self.prepare(context, key)
        from kiro_crew.context_assembly import inclusion
        from kiro_crew.context_assembly.budget import window_for_provider_client
        from kiro_crew.executors import run_in_embed_pool

        if context is None:
            if self.execution_context is None or self.execution_context.member_id is not None:
                raise WorkflowMemoryError("Member context builder is unavailable")
            return text
        if self.memory_mode != "temporary":
            from kiro_crew.context import prepare_store_vectors

            try:
                await prepare_store_vectors(context, self.store, session_key=key)
            except (OSError, ValueError, RuntimeError):
                # Optional learned lessons must not suppress manual essentials.
                # The prompt builder reports an unavailable member cache and
                # never substitutes Global memory. V2 preparation only opens
                # existing SQLite; empty-query lessons perform no embedding.
                pass
        groups, shadow = inclusion.child_groups(include_memory)
        span: list[int] = []
        full, _ = await run_in_embed_pool(
            context.build_message,
            text,
            is_new,
            key,
            # Workflow workers run headless: no user reads their turns live.
            interactive=False,
            agent=agent,
            project=cwd,
            memory_store=self.store,
            model_window=window_for_provider_client(provider),
            execution_context=self.execution_context,
            runtime_source="workflow",
            blocks_reads=self.memory_mode == "temporary",
            context_provider=provider,
            resumed=resumed,
            skill_trigger_text=skill_trigger_text,
            context_groups=groups,
            **inclusion.shadow_span_kwargs(text, span, shadow),
        )
        if shadow and is_new:
            inclusion.log_memory_shadow("workflow node", key, full, span)
        return full


async def authorize_run(
    run_id, caller, *, owner=False, required=False, require_active=True, record=None
):
    # Caller/owner/app authorization belongs to the ordinary workflow endpoint.
    # This gate checks availability and never treats member memory as permission.
    row = await asyncio.to_thread(read_binding, run_id, required=required, record=record)
    if row is None:
        return None
    execution = execution_from_record(row)
    scope = WorkflowScope(
        run_id, execution.store.legacy_name, row["origin"], execution.memory_mode, execution
    )
    if require_active:
        await scope.validate()
    return scope


def admission_errors(function):
    import functools

    from kiro_crew.memory_stores import UnknownMemoryStore

    @functools.wraps(function)
    async def guarded(*args, **kwargs):
        try:
            return await function(*args, **kwargs)
        except WorkflowAllocatorError as exc:
            # The run-id counter refused before any memory store was consulted,
            # so the memory refusal text below would misname the failure.
            _log_refusal("Workflow run identity allocation refused", exc)
            message = f"Workflow run identity could not be allocated: {exc}"
            code = "workflow_allocator_unavailable"
        except (WorkflowMemoryError, UnknownMemoryStore) as exc:
            _log_refusal("Workflow admission refused", exc)
            message = memory_refusal_message(exc)
            code = "workflow_memory_unavailable"
        return {
            "ok": False,
            "error": message,
            "errors": [message],
            "code": code,
            "admission_rejected": True,
        }

    return guarded


_GENERIC_MEMORY_REFUSAL = "Workflow memory is unavailable; no Global fallback was used."
_WORKFLOW_HEADLINE_REFUSAL = "Workflow memory is unavailable; Global was not used"
_MEMBER_BINDING_REASONS = frozenset({MEMBER_ON_GLOBAL_REASON, MEMBER_WITHOUT_IDENTITY_REASON})
_MEMBER_BINDING_REMEDY = (
    "To run workflows here, start a chat with no Bot picked, or pick a Bot "
    "that has its own memory (every new Bot gets one)."
)


def _named_reason(exc: BaseException) -> str:
    """The reason *exc* names when its raise site fixes the text, else ``""``.

    A ``WorkflowMemoryError`` is raised with fixed text, and so is an
    execution-context refusal (see ``unavailable_reason``). Any other
    memory-store refusal can format an ``OSError`` or sqlite error, and the path
    it names, into its text, so it answers ``""`` and stays in the log only.
    """
    if isinstance(exc, WorkflowMemoryError):
        text = str(exc).strip().rstrip(".").strip()
        return "" if text == _WORKFLOW_HEADLINE_REFUSAL else text
    return unavailable_reason(exc)


def memory_refusal_message(exc: BaseException) -> str:
    """The caller-facing text of a memory-class admission refusal.

    Names the refusal's own reason, then the no-Global-fallback guarantee. A
    memory-store refusal it wraps adds its reason in parentheses, so a wrapper
    such as "malformed execution context" still says what was wrong underneath.
    Only a reason fixed at its raise site is named: any other cause, such as an
    ``OSError`` or a memory-store refusal that formats one, stays in the log
    only. A refusal caused by the crewmate's own memory binding also names the
    two ways to run a workflow. A refusal that names no reason keeps the generic
    text.
    """
    reasons = [_named_reason(exc), unavailable_reason(exc.__cause__)]
    named = list(dict.fromkeys(reason for reason in reasons if reason))
    if not named:
        return _GENERIC_MEMORY_REFUSAL
    reason = named[0] if len(named) == 1 else f"{named[0]} ({named[1]})"
    message = f"Workflow memory is unavailable: {reason}. No Global fallback was used."
    if _MEMBER_BINDING_REASONS.intersection(named):
        message = f"{message} {_MEMBER_BINDING_REMEDY}"
    return message


def _log_refusal(what: str, exc: BaseException) -> None:
    """Log the refusal with its cause; the caller's text names only a reason
    fixed at its raise site."""
    cause = exc.__cause__
    if cause is not None:
        logger.warning("%s: %s (%s: %s)", what, exc, type(cause).__name__, cause)
    else:
        logger.warning("%s: %s", what, exc)


class TaskSnapshotError(OSError):
    """A task snapshot was not acknowledged."""


def read_task_registry(public_path: Path) -> str:
    return public_path.read_text(encoding="utf-8")


def write_task_snapshot(public_path: Path, payload: str, *, writer: Any = atomic_write) -> None:
    rows = json.loads(payload)
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise TaskSnapshotError("Task registry must contain records")
    persistent = []
    for row in rows:
        execution = execution_from_record(row, required=False)
        if execution is None or execution.memory_mode == "persistent":
            persistent.append(row)
    writer(public_path, json.dumps(persistent), fsync=True)


def _is_legacy_task_reference(row: dict) -> bool:
    """The exact row 0.7.0-insider.1 to .5 wrote for a member task: an id and the marker."""
    return (
        set(row) == {"task_id", "private_payload"}
        and row["private_payload"] is True
        and isinstance(row["task_id"], str)
        and bool(row["task_id"])
    )


def read_task_snapshot(
    public_path: Path, *, public_payload=None, legacy_references: list[dict]
) -> str:
    """Return the restorable rows; a legacy ``private_payload`` row is never one.

    0.7.0-insider.1 to .5 kept a member task's payload in a hidden sidecar and
    left only ``{"task_id": ..., "private_payload": true}`` here. That row is
    never hydrated and never run under Global. The caller's *legacy_references*
    collects rows of exactly that shape, which are left out of the returned rows
    instead of refusing the registry; any other ``private_payload`` row still
    refuses it.
    """
    rows = json.loads(read_task_registry(public_path) if public_payload is None else public_payload)
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ValueError("Task registry must contain records")
    restorable = []
    for row in rows:
        if row.get("private_payload"):
            if not _is_legacy_task_reference(row):
                raise TaskSnapshotError("Unsupported task record; Global was not used")
            legacy_references.append(row)
            continue
        execution_from_record(row, required=False)
        restorable.append(row)
    return json.dumps(restorable)
