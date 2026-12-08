"""Task execution logic for the task runner.

Handles running individual tasks, retries, process crash recovery,
approval gates, self-review, test verification, and context compaction.
"""

from __future__ import annotations

import asyncio
import functools
import hashlib
import logging
import re
import time as _time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Awaitable, Callable, cast

from kiro_crew import git_coord, platform_compat, runtime_death, shutdown_event, tool_permission
from kiro_crew.acp.client import AcpProcessDied
from kiro_crew.agent_sdk import CONTEXT_EVENT_COMPACTION
from kiro_crew.agent_sdk.drivers.acp_vocab import (
    STOP_CLASS_CANCELLED,
    STOP_CLASS_FAILED,
    STOP_CLASS_RECOVERING,
    STOP_CLASS_STALLED,
    STOP_RECOVERY_MAX_RETRIES,
    RefusalHopText,
    classify_stop_reason,
    continue_timed_out_calls,
)
from kiro_crew.agent_sdk.mcp_problems import (
    UNATTENDED_MCP_WAIT_SECS,
    missing_mcp_notice,
    session_mcp_problems,
    wait_for_declared_mcp,
)
from kiro_crew.agent_sdk.spec_hooks import (
    invalidate_stale_kas_session,
    refuse_stale_switch,
    reproject_claimed_session,
    running_agent,
    spec_keys_notice,
    turn_spec_hooks,
)
from kiro_crew.channel_spec_hooks import SessionSpecGate
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.constants import DENY_CAUSE_SURFACE_POLICY
from kiro_crew.context_assembly import inclusion
from kiro_crew.context_assembly.budget import window_for_provider_client
from kiro_crew.executors import run_in_embed_pool
from kiro_crew.hooks import (
    fire_tool_hooks,
    get_global_hook_store,
    hook_gate_kwargs,
    permission_pre_tool_block,
)
from kiro_crew.llm_helpers import (
    provider_last_turn_usage,
    record_interaction_event,
    stream_and_collect_json,
)
from kiro_crew.messaging.alternation_echo import drop_echo
from kiro_crew.messaging.commands import compact_unsupported_backend, start_compaction
from kiro_crew.messaging.dispatch import (
    consume_reinjection,
    rearm_reinjection,
    rollback_skill_bodies,
)
from kiro_crew.messaging.driver import strip_steering_markers
from kiro_crew.messaging.link import telemetry_channel_of
from kiro_crew.messaging.renderer import split_options_trailer
from kiro_crew.parent_turns import note_turn_landed
from kiro_crew.platform import redact_log_via_context
from kiro_crew.providers.base import (
    EVENT_AGENT_SWITCHED,
    EVENT_COMPLETE,
    EVENT_PERMISSION_REQUEST,
    EVENT_TEXT_CHUNK,
    EVENT_TOOL_CALL,
    LLMEvent,
)
from kiro_crew.recovery.ladder import L3_ACP_RUNTIME, default_ladder
from kiro_crew.safety_override import safety_override
from kiro_crew.sandbox import (
    create_subprocess_limited,
    sandboxed_spawn_argv,
    sandboxed_spawn_argv_async,
)
from kiro_crew.security import redact_credentials, redact_exfiltration_urls
from kiro_crew.sel import sel
from kiro_crew.session_directive import strip_quoted_markers
from kiro_crew.task_models import (
    MAX_RECOVERIES,
    MAX_RETRIES,
    RESUME_HINT,
    SESSION_PREFIX,
    TEST_TIMEOUT,
    Project,
    Task,
    TaskStatus,
    VerificationStatus,
)
from kiro_crew.task_planner import group_parallel_tasks
from kiro_crew.task_status_file import fail_on_declared_failure
from kiro_crew.task_test_program import _test_command_start_problem, windows_batch_argv
from kiro_crew.task_unattended import (
    HEADLESS_DENY_REASON,
    HEADLESS_RUNG,
    fail_on_unattended_refusals,
)
from kiro_crew.tracing import surfaces as trace_surfaces
from kiro_crew.wrapper_chain import effective_agent

if TYPE_CHECKING:
    from kiro_crew.name_grant import Refusal as NameRefusal
    from kiro_crew.taskq.adapters.runner import Admitted

_MID_STREAM_COMPACT_PCT = 90.0


class _ContextOverflow(Exception):
    """Raised when context usage exceeds threshold mid-stream."""


class _TurnNotCompleted(Exception):
    """The stream ended on a non-success stop reason (stall, cancel, error).

    The task runner consumes the same ACP completions as the main chat and
    the sub-agent run, so it maps them through the same classifier
    (``classify_stop_reason``). Raised INSIDE the attempt's try, and handled by
    its own branch in :func:`execute_task`: a ``stalled`` / ``recovering``
    class re-runs the turn after the recovery ladder's L3 delay (the row is
    ``recovering`` meanwhile), a ``cancelled`` or non-retryable ``failed``
    class ends the step FAILED with its partial preserved, and a retryable
    ``error:`` class goes through the existing bounded retry ladder.
    """

    def __init__(
        self, stop_class: str, stop_reason: str, *, partial: bool, retryable: bool = False
    ) -> None:
        self.stop_class = stop_class
        self.stop_reason = stop_reason
        self.partial = partial
        self.retryable = retryable
        note = " — partial output preserved in the task result" if partial else ""
        super().__init__(f"turn ended {stop_class} (stop_reason={stop_reason!r}){note}")

    @property
    def recoverable(self) -> bool:
        return self.stop_class in (STOP_CLASS_STALLED, STOP_CLASS_RECOVERING)


async def _recovery_delay(secs: float) -> None:
    """Module seam for the ladder's wait between a stalled turn and its re-run."""
    if secs > 0:
        await asyncio.sleep(secs)


if TYPE_CHECKING:
    from kiro_crew.context import ContextBuilder
    from kiro_crew.session import SessionManager

logger = logging.getLogger(__name__)

# Prefix of ``task.error`` when self-review could not judge the step at all.
_REVIEW_UNVERIFIED = "Self-review could not verify the step"


def _step_mcp_problems(provider: object) -> str:
    """The step notice's MCP line: unusable servers, then declared ones that never reported."""
    problems, never_reported = session_mcp_problems(provider), missing_mcp_notice(provider)
    return (
        f"{problems}; {never_reported}"
        if problems and never_reported
        else problems or never_reported
    )


async def _reset_session_quietly(sessions: "SessionManager", session_key: str) -> None:
    """Reset the ACP session for the next turn; a reset that fails is not fatal.

    Every re-prompt of a session whose previous turn did not finish goes through
    one, because a StreamReader another coroutine is still waiting on answers
    ``readuntil() called while another coroutine is already waiting``.
    """
    try:
        await sessions.reset(session_key)
    except Exception:
        logger.debug("Session reset before a re-run failed", exc_info=True)


async def _end_stalled_step(
    task: "Task",
    sessions: "SessionManager",
    session_key: str,
    stop: "_TurnNotCompleted",
    why: str,
) -> bool:
    """Fail *task* on a stalled turn whose in-place recovery cannot be taken.

    Always False, for the caller to return. *why* is the ONE thing that differs
    between the answers -- the in-place budget spent, the durable ``recovering``
    write refused, the row gone before the re-claim, the re-claimed row refusing
    the ``running`` mark -- and the partial already in ``task.result`` is kept
    whichever it was.
    """
    await _reset_session_quietly(sessions, session_key)
    task.status = TaskStatus.FAILED
    task.error = f"{stop.stop_class} ({stop.stop_reason}) — {why} — partial result preserved"
    return False


#: Bound for the loop-detection fingerprint when the text is not a test run.
_ERROR_FINGERPRINT_LINES = 20
#: A normalized identity longer than this is stored as its digest: two
#: summaries that share a long prefix but name different failing tests must
#: still compare unequal, so the whole text counts, not its head.
_ERROR_FINGERPRINT_LEN = 1000
#: pytest's short summary names the failing tests. ``run_tests`` trims a failing
#: run to its last 2000 chars, so the head of the text is not the stable part --
#: these lines are.
_TEST_SUMMARY_RE = re.compile(r"^[ \t]*(?:FAILED|ERROR)[ \t]+\S+.*$", re.MULTILINE)
#: The short-summary names the failing test, but on a non-tty pytest truncates
#: its ``FAILED <id> - <msg>`` line to the terminal width, so the assertion
#: message is often cut off. Then a test that FAILS IN A DIFFERENT PLACE each
#: attempt -- the agent fixes one assertion and the next one fails -- would share
#: one summary line and read as a loop, the exact misfire this feature exists to
#: avoid. So the failing LOCATION is folded into the identity too: pytest's
#: traceback shows ``<path>:<line>: <ExcType>`` for each failure, and the ``E``
#: assertion lines carry the failing expression. Both sit in the tail
#: ``run_tests`` keeps, so a different failing line or assertion yields a
#: different fingerprint while a genuinely stuck test (same location, same
#: assertion) still collapses to one.
_TEST_LOCATION_RE = re.compile(
    r"^(?:[ \t]*E[ \t].*|\S.*?:\d+: \S.*)$",
    re.MULTILINE,
)
#: Only a test-run error (see the ``task.error`` assignment after ``run_tests``)
#: is reduced to its summary lines; a generic exception that happens to carry
#: ``ERROR ...`` log lines keeps its own first lines as identity.
_TEST_FAILURE_PREFIX = "Tests failed:"
#: Volatile runs that legitimately differ between two attempts at the *same*
#: failure. Bare digit runs and short hex literals are deliberately NOT masked:
#: ``error variant 1`` vs ``error variant 2`` and ``case[0x1]`` vs ``case[0x2]``
#: are the next parametrized case, and ``assert 3 == 0`` vs ``assert 1 == 0`` is
#: a different assertion. Masking those makes steady progress look like a stuck
#: loop; only address-length hex (6+ digits) is volatile.
_VOLATILE_PATTERNS = (
    re.compile(r"0x[0-9a-fA-F]{6,}"),
    re.compile(r"\b\d+(?:\.\d+)?(?:ms|us|ns|s|m|h)\b"),
    re.compile(r"\b(?i:port|pid)[ \t:=]+\d+\b"),
    re.compile(r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?(?:Z|[+-]\d{2}:?\d{2})?\b"),
)
_VOLATILE_WS_RE = re.compile(r"\s+")
#: pytest parametrize ids are bracketed node-id spans (``test_x[2s]``,
#: ``test_x[1h-cold]``). They are identity, not noise: ``[1s]`` and ``[2s]`` are
#: the next case of a steadily-advancing run, and a duration/port/hex volatile
#: pattern would otherwise collapse them so the third failure trips loop
#: detection and overwrites the real error with "Loop detected". A node-id span
#: is a ``[...]`` that is ATTACHED to an identifier (``(?<=\w)``); a bracketed
#: log prefix like ``[2026-09-29T05:00:00Z]`` or ``[pid 9912]`` stands on its
#: own and is NOT protected, so its volatile contents are still masked.
#:
#: One alternation masks volatile runs AND protects node-id spans in a single
#: ``re.sub`` pass: the first branch is the node-id span (named ``nodeid``), the
#: rest are the volatile patterns above. ``_mask`` returns a matched node-id span
#: verbatim and replaces every other match with ``#``. The node-id branch is
#: first, so an identifier-attached ``[...]`` wins the alternation and is never
#: masked, while a volatile form outside a node id is. One pass with no
#: lift/restore means nothing is ever rewritten into a sentinel, so there is no
#: placeholder collision and no restore step to make total.
_FINGERPRINT_MASK_RE = re.compile(
    "|".join([r"(?P<nodeid>(?<=\w)\[[^\[\]]*\])", *(p.pattern for p in _VOLATILE_PATTERNS)])
)


def _error_fingerprint(error: str) -> str:
    """Normalize *error* so a repeated failure compares equal across retries.

    Exact equality misses real loops (timestamps, durations, ports, PIDs, temp
    paths change every attempt) and never fires on test failures (the full
    output is embedded). For a test run the identity is the ``FAILED`` /
    ``ERROR`` summary lines PLUS each failure's location -- the ``E`` assertion
    lines and the ``<path>:<line>: <ExcType>`` traceback lines -- so a test that
    fails in a DIFFERENT place each attempt (the agent fixes one assertion and
    the next fails) does not collapse into a false loop; otherwise it is the
    first lines. Only genuinely volatile forms are masked, and whitespace is
    collapsed. Distinct failures (different missing modules, different test
    names, a different parametrized case, a different failing line) still differ;
    only the volatile runs vary. Comparison-only: ``task.error`` keeps the raw
    text.
    """
    if error.startswith(_TEST_FAILURE_PREFIX):
        # The failing-test identity is its FAILED/ERROR summary lines (which name
        # the test) together with its failure LOCATION (E lines + file:line
        # traceback lines). The summary alone is width-truncated on a non-tty, so
        # a test failing at two different assertions would otherwise share one
        # fingerprint and read as a loop while the agent is still converging.
        identity = _TEST_SUMMARY_RE.findall(error) + _TEST_LOCATION_RE.findall(error)
    else:
        identity = []
    if identity:
        text = "\n".join(identity)
    else:
        text = "\n".join(error.splitlines()[:_ERROR_FINGERPRINT_LINES])

    # One pass masks volatile runs and leaves identifier-attached node-id spans
    # (``test_x[1s]``) alone, so a volatile pattern cannot collapse the
    # successive cases of a ``pytest -x`` run that steps through ``[1s]``,
    # ``[2s]``, ``[30m]`` into one fingerprint. A bracketed log prefix that is
    # NOT attached to an identifier (``[2026-09-29T05:00:00Z] ...``, ``[pid
    # 9912]``, ``[120ms]``) is not a node id, so its volatile contents are still
    # masked and the fingerprint stays equal across retries.
    def _mask(match: re.Match[str]) -> str:
        return match.group(0) if match.lastgroup == "nodeid" else "#"

    text = _FINGERPRINT_MASK_RE.sub(_mask, text)
    text = _VOLATILE_WS_RE.sub(" ", text).strip()
    if len(text) > _ERROR_FINGERPRINT_LEN:
        return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()
    return text


async def _check_error_loop(
    task: "Task",
    consecutive: int,
    on_notify,
    run: "Project",
) -> bool:
    """Return True if the task should fail due to a repeated-error loop."""
    if consecutive >= 2:
        task.error = f"Loop detected: same error {consecutive + 1} times"
        task.status = TaskStatus.FAILED
        return True
    if consecutive >= 1:
        await on_notify(
            "Warning: Possible loop",
            f"Same error {consecutive + 1}x: {task.error[:100]}",
            run=run,
        )
    return False


_ANSWER_HINT = "Edit this step with your answer, then Resume."


async def _pause_on_options(run: Project, task: Task, on_notify: Callable) -> bool:
    """Pause *run* when *task*'s reply ends with an ``[OPTIONS: ...]`` ask.

    No one reads a step's turn live, so a step that ends by asking the user to
    choose has not finished. Like a denied approval, it goes back to PENDING and
    the run pauses, so the steps after it never start; the question is the
    step's error, which the Task Runner page shows on the step. Read before
    verification, so a test command never runs for a step that only asked.
    """
    body, choices = split_options_trailer(task.result or "")
    if not choices:
        return False
    tail = body.rsplit("\n\n", 1)[-1].strip()[:240]
    question = f"{tail} [{' | '.join(choices)}]".strip()
    task.status = TaskStatus.PENDING
    task.error = f"Waiting on input: {question}\n{_ANSWER_HINT}"
    if run.status == "running":
        run.status = "paused"
        run.error = f"Task {task.index} is waiting on input — paused: {question}"
    await on_notify(
        f"Task {task.index} needs input",
        f"{task.title}\n{question}\n{_ANSWER_HINT}",
        run=run,
    )
    return True


async def execute_single_task(
    run: Project,
    task: Task,
    history_key: str,
    sessions: "SessionManager",
    ctx: "ContextBuilder | None",
    agent: str,
    on_notify: Callable,
    on_approval: Callable | None,
    on_tool_approval: Callable | None,
    auto_test: bool,
    test_cmd: list[str] | None,
    work_dir: Path,
    log_task_fn: Callable,
    extract_lesson_fn: Callable,
    session_key: str = "",
    taskq: "Admitted | None" = None,
    require_verification: bool = False,
) -> bool:
    """Execute one task with approval gate, self-review, and memory update.

    ``taskq`` is the step's admitted task-queue row (``taskq.adapters.runner``)
    when the runner has one attached; it carries the stop-reason recovery and
    the dependency / input waits through the shared store. ``None`` is the
    legacy path.
    """
    if not session_key:
        session_key = f"{SESSION_PREFIX}:{run.task_id}:task{task.index}"
    _exec_kw: dict[str, Any] = {"taskq": taskq} if taskq is not None else {}
    if require_verification:
        _exec_kw["require_verification"] = True

    task.status = TaskStatus.IN_PROGRESS
    now = _time.time()
    if not task.created_at:
        task.created_at = now
    task.started_at = now

    # Approval gate
    if task.requires_approval or task.force_approval:
        run.last_task_time = _time.time()
        label = "GATE: " if task.force_approval else ""
        safe_title, _ = redact_exfiltration_urls(task.title or "")
        safe_title, _ = redact_credentials(safe_title)
        await on_notify(
            f"{label}Task {task.index} requires approval",
            safe_title,
            run=run,
        )
        if on_approval:
            # The callback keeps its one-argument contract; the task names
            # its run, so a gate can say WHICH run's task it holds (up to three
            # runs execute at once and their task indexes overlap).
            task.run_task_id = run.task_id
            approved = await on_approval(task)
            if approved and task.force_approval:
                sel().log_api_access(
                    caller="taskrunner",
                    operation="task.force_approval",
                    outcome="approved",
                    source="taskrunner",
                    resources=f"task-{task.index}",
                )
            if not approved:
                # Design: denial pauses (not fails) so user can edit and retry.
                # force_approval is user-controlled (single-principal, no ACL boundary) —
                # the gate re-triggers on resume requiring explicit re-approval, and
                # shutdown/cancellation denies by default via CancelledError.
                if task.force_approval:
                    sel().log_api_access(
                        caller="taskrunner",
                        operation="task.force_approval",
                        outcome="denied",
                        source="taskrunner",
                        resources=f"task-{task.index}",
                        error="user denied force_approval gate",
                    )
                else:
                    sel().log_api_access(
                        caller="taskrunner",
                        operation="task.approval",
                        outcome="denied",
                        source="taskrunner",
                        resources=f"task-{task.index}",
                        error="user denied approval gate",
                    )
                task.status = TaskStatus.PENDING
                task.error = ""
                run.status = "paused"
                run.error = f"Task {task.index} approval denied — paused for editing"
                await on_notify(
                    f"Task {task.index} denied",
                    "Paused for editing. Modify the task and Resume.",
                    run=run,
                )
                return False
        elif task.force_approval:
            # force_approval MUST block — cannot auto-approve
            logger.error(
                "Task %d has force_approval but no handler — blocking as failed", task.index
            )
            sel().log_api_access(
                caller="taskrunner",
                operation="task.force_approval",
                outcome="denied",
                source="taskrunner",
                resources=f"task-{task.index}",
                error="no approval handler configured",
            )
            task.status = TaskStatus.FAILED
            task.error = "force_approval task has no approval handler configured"
            task.finished_at = _time.time()
            # Prevent replanning around a security gate
            run.status = "failed"
            run.error = f"Task {task.index} denied: {task.error}"
            await on_notify(
                f"Error: Task {task.index} failed",
                "No approval handler configured for force_approval gate",
                run=run,
            )
            return False
        else:
            logger.warning("Task %d requires approval but no handler — auto-approving", task.index)

    run.current_task = task.index
    success = await execute_task(
        run,
        task,
        sessions,
        ctx,
        agent,
        on_tool_approval,
        auto_test,
        test_cmd,
        work_dir,
        on_notify,
        session_key,
        **_exec_kw,
    )
    run.last_task_time = _time.time()

    review_unverified = False
    if success:
        committed = commit_failed = False
        if run.branch_name:
            try:
                sha = await git_coord.commit_step(run, task)
                committed = bool(sha)
            except Exception:
                commit_failed = True
                logger.debug("Git commit failed for task %d", task.index, exc_info=True)

        task.status = TaskStatus.REVIEWING
        # Passed only when set, so the common call keeps its existing shape.
        _review_kw = {"commit_failed": True} if commit_failed else {}
        review_ok = await self_review(
            run, task, sessions, agent, session_key, ctx=ctx, **_review_kw
        )
        if not review_ok and task.error.startswith(_REVIEW_UNVERIFIED):
            # Nothing to judge the step by: fail it. A re-run would repeat any
            # push or CR the step made and pass without a review.
            task.status = TaskStatus.FAILED
            success = False
            review_unverified = True
            await on_notify(
                f"Error: Task {task.index}/{len(run.tasks)} failed",
                f"{task.title}\n{task.error}",
                run=run,
            )
        elif not review_ok:
            if committed and run.branch_name:
                try:
                    await git_coord.revert_step(run)
                except Exception:
                    logger.debug("Git revert before retry failed", exc_info=True)
            task.status = TaskStatus.FAILED
            success = await execute_task(
                run,
                task,
                sessions,
                ctx,
                agent,
                on_tool_approval,
                auto_test,
                test_cmd,
                work_dir,
                on_notify,
                session_key,
                **_exec_kw,
            )
            if success and run.branch_name:
                try:
                    await git_coord.commit_step(run, task)
                except Exception:
                    pass

    if success:
        task.status = TaskStatus.PASSED
        log_task_fn(history_key, run, task)
        result_preview = (task.result or "")[:500]
        await on_notify(
            f"Done: Task {task.index}/{len(run.tasks)}",
            f"{task.title}\n\n{result_preview}" if result_preview else task.title,
            run=run,
        )
    elif task.status != TaskStatus.PENDING and not review_unverified:
        # A first run or a review's re-run that failed. PENDING: an [OPTIONS:] ask
        # paused the run (_pause_on_options); nothing failed. An unverified review
        # sent its own notice above and teaches no lesson.
        await on_notify(
            f"Error: Task {task.index}/{len(run.tasks)} failed",
            f"{task.title}\n{task.error}",
            run=run,
        )
        await extract_lesson_fn(task, run)

    if task.status != TaskStatus.PENDING:
        task.finished_at = _time.time()
    return success


class _RunTrust:
    """The run's own trust grant, re-checked on every request no earlier grant approved.

    The user explicitly opted THIS run into unattended execution via the dashboard.
    It is NOT the global SafetyOverride singleton (which would leak trust to every
    session); the authoritative grant is a task-scoped SafetyOverride grant (scope
    ``taskrunner:{task_id}:autoapprove``) activated through the singleton's
    fail-closed audited ``activate_scoped()`` and TTL-bounded there (dashboard
    window, <=24h ceiling) -- so no independent approval state lives on the run, and
    it satisfies the backend-security-controls expiry rule. ``run.auto_approve`` is
    only the UI intent flag; the live decision is ``is_scope_active()``, and the
    grant is revoked the moment it lapses. It is deny-by-default (only a literal
    ``true`` enables it), dashboard source-gated, SEL-audited as
    ``run_auto_approve``, and reset on crash-recovery. Compensating controls stay
    intact: the hook deny-lists / sensitive-path blocks rank above it in the
    ladder, and force_approval / requires_approval task gates (a separate
    task-level path) still pause for approval.
    """

    def __init__(self, run: Project, task: Task) -> None:
        self._run = run
        self._task = task

    async def offer(self, ask: tool_permission.Ask) -> tool_permission.Hit | None:
        if not getattr(self._run, "auto_approve", False):
            return None
        scope = f"{SESSION_PREFIX}:{self._run.task_id}:autoapprove"
        if safety_override().is_scope_active(scope):
            # Slide the grant forward on activity so an actively progressing run
            # does not lose trust at the base TTL; still hard-capped at the 24h
            # ceiling from first grant, so an abandoned (idle) run lapses as
            # intended.
            safety_override().renew_scoped(scope, source="dashboard")
            return tool_permission.Hit("run_auto_approve", tool_permission.Evidence.NONE)
        # Grant lapsed / absent -- clear BOTH trust representations together
        # (intent flag + scoped grant, idempotent) and fall through to interactive /
        # deny-by-default. Bounds unattended tool execution to the grant window.
        self._run.auto_approve = False
        safety_override().deactivate_scope(scope)
        sel().log_api_access(
            caller="taskrunner",
            operation="task.auto_approve_expired",
            outcome="expired",
            source="taskrunner",
            resources=f"task-{self._task.index}",
        )
        return None


class _StepPrompt:
    """An interactive approval wait: the watchdog's activity stamp before it."""

    def __init__(self, run: Project) -> None:
        self._run = run

    def opened(self, ask: tool_permission.Ask) -> None:
        self._run.last_task_time = _time.time()

    def closed(self, token: object, decision: str, by: str, cause: str) -> None:
        return None


class _StepNarrator(tool_permission.Narrator):
    """The task runner's bookkeeping around an answer: its log lines and the
    watchdog's activity stamp on an approval that reached the agent."""

    def __init__(self, run: Project) -> None:
        self._run = run

    def refusing(self, ask: tool_permission.Ask, refusal: tool_permission.Refusal) -> None:
        if refusal.rung == "spec_hook":
            logger.warning("task step PreToolUse hook blocked a tool: %s", refusal.reason)

    def declined(self, ask: tool_permission.Ask, refusal: NameRefusal) -> None:
        logger.warning(
            "declining a hook auto-approve: %s; the request "
            "falls through to the task runner's normal "
            "approval path",
            refusal.log_text,
        )

    def allowed(self, ask: tool_permission.Ask, sent: bool) -> None:
        if sent:
            self._run.last_task_time = _time.time()


def _step_permission_policy(
    *,
    client: object,
    ctx: "ContextBuilder | None",
    spec: object,
    run: Project,
    task: Task,
    agent: str,
    session_key: str,
    on_tool_approval: Callable | None,
    switched: str = "",
) -> tool_permission.Policy:
    """The task runner's permission ladder for one step attempt and its current agent.

    In order: the agent spec's PreToolUse hooks (when its backend never receives
    them); the hook gate's deny, then its auto-approve (a grant by program NAME is
    honoured only while each name still resolves to the program it names, else it
    DOWNGRADES); the run's own trust grant; the mid-stream context check, which
    runs BEFORE authorization resolves because context management is orthogonal to
    approval and must fire even on the headless deny path, or overflow recovery
    would be skipped whenever a tool is about to be rejected; then the interactive
    handler; and with none, deny-by-default. Raw config is never read here -- it
    would bypass the SafetyOverride 24h TTL, and honouring the global override would
    reintroduce the global-YOLO dependency per-run trust avoids. A refusal row that
    cannot be written raises before the wire.
    """

    # The gate consult stays in this module: it is this surface's attribution of
    # the caller. Bound to a name because test_hooks' extraction scan recognises
    # the assignment shape.
    def _consult_gate(event: LLMEvent) -> object:
        assert ctx is not None
        verdict = ctx.hooks.on_tool_call(
            event.title,
            session_key=session_key,
            agent=agent,
            served_agent=running_agent(client, switched) if switched else effective_agent(client),
            # The ladder's SpecHooks floor fired the PreToolUse hooks first.
            pre_tool_hooks_fire=True,
            **hook_gate_kwargs(event),
        )
        return verdict

    return tool_permission.Policy(
        gate=tool_permission.HookGate(_consult_gate) if ctx else tool_permission.NO_GATE,
        audit=tool_permission.SelAudit(
            tool_permission.TaskrunnerRows(agent or "kirocrew", run, task),
            on_refusal_failure="withhold",
            # Read per row and per request, as this module's patch seams expect.
            sel=lambda: sel(),
            log=logger,
        ),
        otherwise=tool_permission.Refusal.host(
            HEADLESS_RUNG, HEADLESS_DENY_REASON, DENY_CAUSE_SURFACE_POLICY
        ),
        floors=(
            tool_permission.SpecHooks(
                spec,
                store=lambda: get_global_hook_store(),
                pre_tool=lambda *a, **kw: permission_pre_tool_block(*a, **kw),
                parent_session_key=session_key or None,
                agent_role=(agent or "kirocrew"),
            ),
        ),
        grants=(tool_permission.GATE_GRANT, _RunTrust(run, task)),
        interject=tool_permission.ContextOverflow(client, threshold=_MID_STREAM_COMPACT_PCT),
        responders=(
            tool_permission.CallbackResponder(
                # Asked only while attended, i.e. while a handler is attached.
                lambda: cast(Callable[[Any], Awaitable[object]], on_tool_approval),
                attended=lambda: bool(on_tool_approval),
                name="responder",
                watch=_StepPrompt(run),
            ),
        ),
        narrator=_StepNarrator(run),
    )


@trace_surfaces.rooted(trace_surfaces.TRIGGER_TASK)
async def execute_task(
    run: Project,
    task: Task,
    sessions: "SessionManager",
    ctx: "ContextBuilder | None",
    agent: str,
    on_tool_approval: Callable | None,
    auto_test: bool,
    test_cmd: list[str] | None,
    work_dir: Path,
    on_notify: Callable,
    session_key: str = "",
    taskq: "Admitted | None" = None,
    require_verification: bool = False,
) -> bool:
    """Execute a single task with retries and process recovery.

    Separate budgets:
    - Logic/test failures: up to MAX_RETRIES attempts
    - Process crashes (AcpProcessDied): up to MAX_RECOVERIES, not counted as attempts.
    - Stalled / recovering turns (stop reason): the recovery ladder's L3 rung
      (``taskq.admission.ladder`` when attached, the process default
      otherwise) approves each re-run and spaces it, and
      ``STOP_RECOVERY_MAX_RETRIES`` is the ceiling on how many this step takes
      in place; not counted as attempts, because the turn that stalled never
      finished being attempted once and the two budgets bound different things.
    - A dependency signal (429, 5xx, auth) parks the step in
      ``waiting_dependency`` through ``taskq`` and re-runs it when woken; not
      counted as an attempt. Terminal signals fail the step.
    """
    if not session_key:
        session_key = f"{SESSION_PREFIX}:{run.task_id}:task{task.index}"
    recoveries = 0
    compactions = 0
    stop_recoveries = 0
    dependency_waits = 0
    attempt = 0
    # The agent a mid-step mode switch moved the session to, carried across
    # attempts so a retry on that same session is gated by ITS hooks. Only the
    # hook lookup reads it; the claim still asks for the step's own agent.
    switched_agent = own_switch = ""  # own_switch: never a co-tenant's; checks a grant's binding
    # Stores _error_fingerprint(task.error), not the raw text, so retries that
    # differ only in volatile runs still compare equal.
    previous_error = ""
    consecutive_same_error = 0
    result_prefix = ""
    # No session applier reads a step's turn, so a person-only directive it
    # calls is refused and audited; every attempt's refusals lead the result.
    from kiro_crew.dashboard.session_directive_apply import person_only_directive_refuser

    refusals: list[str] = []
    _refuse_person_only = person_only_directive_refuser(session_key, refusals)

    # Operator answers applied to this step's prompt. They are marked consumed
    # (``input_consumed``) only once the step has durably COMPLETED: a crash
    # between applying an answer and the turn finishing must leave it
    # replayable, or the re-dispatched step asks the operator again.
    applied_answers: list[str] = []

    async def _consume_applied_answers() -> None:
        if taskq is None:
            return
        for question_id in applied_answers:
            await taskq.admission.consume_answer_async(taskq.task_id, question_id)
        applied_answers.clear()

    if taskq is not None:
        # A step re-dispatched after a crash that landed between the operator's
        # answer and the re-admission: the answer lives on the row's wake event
        # (never only in RAM), so the resumed turn sees it exactly as the
        # uninterrupted turn would have.
        recorded = await taskq.admission.recorded_answer_async(taskq.task_id)
        if recorded is not None:
            applied_answers.append("recovered")
            task.description = f"{task.description}\n\n## Operator input\n{recorded}\n"

    # The MCP problem line this step already told the operator about, so a retry
    # on the same broken servers does not repeat the notice every attempt.
    mcp_noticed = ""
    # Whether this step already said which agent spec keys its session lacks.
    spec_keys_noticed = False

    # ``attempt`` is the TURN ordinal (the re-run prompt reads it), and
    # ``MAX_RETRIES`` bounds the LOGIC failures only: an in-place stall recovery
    # the ladder approved raises this ceiling by its own turn instead of
    # spending an attempt on work that never finished being attempted once.
    # ``stop_recoveries`` is itself bounded (``STOP_RECOVERY_MAX_RETRIES``), so
    # the ceiling is too.
    # Counted across attempts: a retry after an abandoned turn may skip the refused call.
    unattended_refusals = 0
    # The error this attempt's prompt renders: a death or a dependency wait
    # re-runs the same attempt, which is still the retry of that error.
    retry_error, retry_error_attempt = "", 0
    while attempt < MAX_RETRIES + stop_recoveries:
        attempt += 1
        if attempt != retry_error_attempt:
            retry_error, retry_error_attempt = (task.error if attempt > 1 else ""), attempt
        result_text = ""  # this attempt's own text; a death before the stream has none

        if shutdown_event.is_set():
            task.status = TaskStatus.FAILED
            task.error = "Shutdown"
            return False

        task.status = TaskStatus.IN_PROGRESS
        task.attempts = attempt

        logger.info("Task %d/%d (attempt %d): %s", task.index, len(run.tasks), attempt, task.title)

        _acquired = False
        # Post-compaction re-injection bookkeeping for the finally: whether this
        # turn consumed the one-shot flag, whether it landed (recorded success),
        # and whether the backend reported that it compacted the session.
        _needs_reinjection = False
        _turn_landed = False
        _turn_compacted = False
        # Whether this attempt's stream produced output or a tool call: a death
        # after either may have left work done, so its retry resumes rather than
        # restates the step (the chat runner's ``turn_emitted``).
        _attempt_emitted = False
        # The provider THIS attempt ran on, for the death handler's attribution
        # question. Reset per attempt and set only once the session is open, so a
        # death before the open asks about nothing (and is charged, as before)
        # rather than about the previous attempt's provider -- ``client`` itself
        # survives the loop, so reading it directly would attribute this
        # attempt's death to a runtime it never used.
        _turn_provider: object | None = None
        # This attempt's MCP problem line as read when its session opened. The
        # failure handlers reset the session before the finally runs, and a
        # reset replaces the provider's report with an empty one.
        _mcp_at_open = ""
        try:
            from kiro_crew.context import inherit_session_memory

            memory_store = await inherit_session_memory(
                ctx, f"{SESSION_PREFIX}:{run.task_id}:runtime", session_key
            )
            await check_context(session_key, sessions)
            # A reused KAS session whose registered batch auto-approves what a
            # PreToolUse hook now covers is reset, so the claim re-projects it.
            await invalidate_stale_kas_session(sessions, session_key, agent or "kirocrew")

            def _claim():
                return sessions.open_task_session(
                    f"{SESSION_PREFIX}:{run.task_id}:runtime",
                    session_key,
                    agent=agent or None,
                    cwd=str(work_dir) if work_dir else None,
                )

            client, is_new, _resumed = await _claim()
            _acquired = True
            # Decided again under the lease: the pre-claim reset is declined for a
            # session another turn holds, and this claim may have waited for it.
            client, is_new, _resumed = await reproject_claimed_session(
                sessions, session_key, agent or "kirocrew", (client, is_new, _resumed), _claim
            )
            _turn_provider = client
            if is_new:
                # Nobody can reconnect a slow MCP server during a step, so its
                # first prompt waits (bounded) for the agent spec's servers.
                await wait_for_declared_mcp(client, UNATTENDED_MCP_WAIT_SECS)
                own_switch = ""  # the grant stamp: a new session runs the step's own agent
            _mcp_at_open = _step_mcp_problems(client)

            task_prompt = await build_task_prompt(run, task, attempt, work_dir)
            if ctx:
                # The check_context above (and the post-turn usage check) can
                # compact this session in place, which drops its session-start
                # context. Read-and-clear the one-shot flag so this turn
                # re-injects that context exactly once; the finally re-arms it
                # if the turn never lands.
                _needs_reinjection = consume_reinjection(sessions, session_key)
                # A run the model's task_run started without asking for memory
                # follows agent.subagent_memory; any other run keeps it.
                _groups, _shadow = inclusion.run_scope(run.include_memory, run.memory_default)
                _span: list[int] = []
                # Off-loop: build_message embeds the episodic query (blocking urllib).
                full_prompt, _ = await run_in_embed_pool(
                    ctx.build_message,
                    task_prompt,
                    is_new,
                    session_key,
                    # No user reads this turn live, so the per-turn [OPTIONS:]
                    # reminder and dashboard-tool nudges a chat turn gets are left
                    # out; a reply that still ends with an [OPTIONS:] ask pauses
                    # the run (_pause_on_options).
                    interactive=False,
                    agent=agent or None,
                    project=str(work_dir) if work_dir else None,
                    provider_type=KiroCrewConfig.load().agent.provider,
                    memory_store=memory_store,
                    # Size the injected context to this step's model, which
                    # may be pinned smaller than the 1M reference window.
                    model_window=window_for_provider_client(client),
                    context_provider=client,
                    resumed=_resumed,
                    needs_reinjection=_needs_reinjection,
                    # Triggers read only what this step asks for, not the role
                    # text, the plan's other steps, the spec or the instructions
                    # build_task_prompt wraps it in.
                    skill_trigger_text=task_trigger_text(task),
                    context_groups=_groups,
                    **inclusion.shadow_span_kwargs(task_prompt, _span, _shadow),
                )
                if _shadow and is_new:
                    inclusion.log_memory_shadow("task step", session_key, full_prompt, _span)
            else:
                full_prompt = task_prompt

            # The step's agent spec hooks, when its backend never receives them
            # (none on kiro-cli, whose harness runs the field itself). On such a
            # backend PreToolUse hooks gate each permission request; the KAS
            # projection turns every call they cover into one.
            # A step with no agent runs the runtime's default one, and that is
            # the spec the session's projection gated.
            # The agent this session runs NOW: a retry on a session an earlier
            # attempt switched runs the switched-to agent, so its hooks gate.
            _spec_agent = running_agent(client, switched_agent or agent or "kirocrew")
            _spec = await turn_spec_hooks(client, _spec_agent)
            if _spec.lost and not spec_keys_noticed:
                # Once per step, whose session is its own: the notice a dashboard
                # chat shows at session start.
                spec_keys_noticed = True
                try:
                    await on_notify(
                        f"Note: Task {task.index}: agent settings not applied",
                        spec_keys_notice(_spec_agent, list(_spec.lost)),
                        run=run,
                    )
                except Exception:
                    logger.debug("spec keys notice failed", exc_info=True)
            # The step's permission ladder, rebuilt when a mode switch changes
            # whose spec hooks gate the requests that follow.
            _policy_for = functools.partial(
                _step_permission_policy,
                client=client,
                ctx=ctx,
                run=run,
                task=task,
                agent=agent,
                session_key=session_key,
                on_tool_approval=on_tool_approval,
            )
            _policy = _policy_for(spec=_spec, switched=own_switch)

            result_text = ""
            refusal = RefusalHopText()
            _chunk_count = 0
            _complete_event: LLMEvent | None = None
            # Wall clock for THIS turn only. The acp provider never assigns
            # TurnUsage.duration_ms, so the record builder falls back to this
            # local measurement (elapsed_ms). Bracket ONLY the stream: the prompt
            # build and episodic-query embed above are turn setup, not the turn,
            # and this loop re-runs per attempt so each row measures its own turn.
            _turn_t0 = _time.monotonic()
            # A call whose own silence timer ends the prompt is handed back to the
            # model on this session (``acp.timed_out_continuation``), so the step
            # goes on with what it already did instead of re-running from the top.
            # Each prompt's opening alternation placeholder is dropped (``drop_echo``).
            async for event in continue_timed_out_calls(
                lambda prompt: drop_echo(client.stream(prompt)), full_prompt
            ):
                await _refuse_person_only(event)
                result_text = refusal.fold(event, result_text)
                if event.kind == EVENT_TEXT_CHUNK:
                    _attempt_emitted = True
                    result_text += event.text
                    _chunk_count += 1
                    if _chunk_count % 50 == 0:
                        task.result = redact_credentials(
                            redact_exfiltration_urls(result_prefix + result_text)[0]
                        )[0]
                    run.last_task_time = _time.time()
                    run.tokens_used += max(1, len(event.text) // 4)
                elif event.kind == EVENT_PERMISSION_REQUEST:
                    settled = await tool_permission.settle(
                        tool_permission.Ask(
                            event, tool_permission.AcpWire(client), session_key, agent
                        ),
                        _policy,
                    )
                    if settled.outcome == "bailed":
                        # Not a verdict on the call: the turn is abandoned and
                        # re-run after compaction.
                        raise _ContextOverflow(settled.meta["pct"])
                    if settled.rung == HEADLESS_RUNG:
                        unattended_refusals += 1
                elif event.kind == EVENT_AGENT_SWITCHED:
                    # The new agent's spec hooks gate what follows (unnamed: the session's).
                    switched_agent = event.text or switched_agent
                    if not event.runtime_global:  # a bound grant follows only this session's own
                        own_switch = event.text or own_switch
                    _spec = await turn_spec_hooks(client, event.text or "")
                    _policy = _policy_for(spec=_spec, switched=own_switch)
                    await refuse_stale_switch(client, event.text or "")
                elif event.kind == CONTEXT_EVENT_COMPACTION:
                    # The backend compacted the session on its own: the
                    # session-start context is gone from its window, and the
                    # finally arms the flag.
                    if event.text == "completed":
                        _turn_compacted = True
                elif event.kind == EVENT_TOOL_CALL:
                    _attempt_emitted = True
                    # Fire PreToolUse hooks for auto-approved tools (informational only).
                    # On a gated turn this frame precedes the call's permission request,
                    # so nothing has approved it yet.
                    sel().log_tool_invocation(
                        session_key=session_key,
                        agent=agent or "kirocrew",
                        source="taskrunner",
                        tool_name=event.title,
                        tool_kind=event.tool_kind,
                        outcome="invoked" if _spec.gated else "auto_approved",
                        metadata={"task": task.index, "task_id": run.task_id},
                    )
                    # A gated turn runs them on the permission request instead.
                    if not _spec.gated:
                        await fire_tool_hooks(
                            get_global_hook_store(),
                            event.title,
                            event.tool_input,
                            parent_session_key=session_key or None,
                            agent_role=(agent or "kirocrew"),
                            raw_tool_params=getattr(event, "raw_tool_params", None),
                        )
                elif event.kind == EVENT_COMPLETE:
                    _complete_event = event
                    break

            # kiro-cli's [STEERING steer-…] ack and a quoted directive marker line are
            # protocol, not the step's result.
            result_text = strip_quoted_markers(strip_steering_markers(result_text))
            final_result = "\n\n".join([*refusals, result_prefix + result_text])
            task.result = redact_credentials(redact_exfiltration_urls(final_result)[0])[0]
            # A stream that ended without any EVENT_COMPLETE proves nothing: the
            # provider never said the turn finished, so it is not a PASSED step
            # (the classifier below would read the absent reason as a normal
            # end of turn). Retryable, like the transport-death ``error:``
            # family: the bounded retry ladder re-prompts from the partial.
            if _complete_event is None:
                raise _TurnNotCompleted(
                    STOP_CLASS_FAILED, "", partial=bool(result_text), retryable=True
                )
            # EVENT_COMPLETE only says the stream ended: a watchdog stall, a
            # runtime cancel or a transport death must not become a PASSED
            # step. Same mapping as chat_runner / subagent run_turn.py.
            _stop = classify_stop_reason(str(getattr(_complete_event, "stop_reason", "") or ""))
            if not _stop.is_success:
                raise _TurnNotCompleted(
                    _stop.name,
                    _stop.stop_reason,
                    partial=bool(result_text),
                    retryable=bool(_stop.retryable),
                )
            sessions.record_success(session_key)
            # Per-interaction telemetry, as every landed-turn engine reports it.
            record_interaction_event(client, session_key, "task")
            # The prompt (with any re-injected context) reached the model and
            # the turn completed, so the finally must NOT restore the flag. A
            # cancelled or stalled stream, or one that ended without any
            # completion, never gets here: the raises above hand those to the
            # retry ladder, and the finally re-arms.
            _turn_landed = True
            note_turn_landed(sessions, session_key)
            # The ONE place the resume hint is cleared: an attempt completed
            # normally, so nothing it steered is left undone. See Task.resume_hint.
            task.resume_hint = ""
            # A landed turn proves recovery worked, so the next shared death
            # starts its own count instead of inheriting one -- the same reason
            # the chat runner clears it on a landed turn.
            runtime_death.clear_shared_deaths(session_key)
            sessions.check_context_usage(session_key, client)

            # ── Per-turn usage row: attribute task-runner spend. ──
            try:
                # circular import: reached while kiro_crew.slack.handler is still
                # initialising (dashboard/file_api/channel_upload.py imports is_tracked_channel
                # from it), so a module-scope import raises ImportError under the
                # suite's import order.
                from kiro_crew.dashboard.handlers.usage import (
                    persist_token_record_async,
                    read_context_tokens,
                    read_effective_agent,
                )

                _usage_cfg = KiroCrewConfig.load()
                _used, _window = read_context_tokens(client)
                await persist_token_record_async(
                    session_key,
                    # Blank, not the global config model: open_task_session may
                    # have resolved a custom agent's own model, and an explicit
                    # value here would outrank model_source and record the
                    # global default instead of what actually ran.
                    "",
                    _complete_event,
                    provider=_usage_cfg.agent.provider,
                    surface=telemetry_channel_of(session_key),
                    agent=read_effective_agent(client) or agent or "",
                    context_used=_used,
                    context_window=_window,
                    elapsed_ms=int((_time.monotonic() - _turn_t0) * 1000),
                    model_source=client,
                    trigger="workflow",
                )
            except Exception:
                logger.debug("usage row (taskrunner) persist failed", exc_info=True)

        except AcpProcessDied as _died_exc:
            # Whose failure was this? A task runs its sub-agents on its own
            # runtime, so a death here can be a process event several accounts
            # witnessed rather than this task's fault -- and MAX_RECOVERIES then
            # fails a task that did nothing wrong. The death was classified once
            # where it was detected; this reads that record. A single-tenant
            # runtime, and a death before the session opened, are charged exactly
            # as before.
            _own_fault = runtime_death.caused_by_this_session(_turn_provider)
            if _own_fault:
                recoveries += 1
            else:
                runtime_death.note_shared_death(session_key)
            # ``recoveries`` stays MONOTONIC. Assigning the shared streak into it
            # would refund budget already spent: two own-fault deaths followed by
            # one shared death would read as 1, and the third own-fault death
            # would still be under the limit -- replaying task work that is not
            # idempotent. So the two counts run side by side and the LIMIT is
            # tested against whichever is further along, exactly as the chat
            # runner does with its own `_death_attempts`.
            _death_attempts = max(recoveries, runtime_death.shared_deaths(session_key))
            if not _own_fault:
                logger.warning(
                    "Task %d lost a turn to a SHARED runtime's death (%d running) — "
                    "not charging this task's recovery budget",
                    task.index,
                    runtime_death.shared_deaths(session_key),
                )
            # Not ``task.result``: refreshed every 50 chunks, it can still hold
            # the previous attempt's reply.
            partial = redact_log_via_context(result_text) if result_text else ""
            task.error = f"Process died (recovery {_death_attempts}/{MAX_RECOVERIES})"
            logger.warning(
                "Task %d: process died (recovery %d/%d), partial: %.200s",
                task.index,
                _death_attempts,
                MAX_RECOVERIES,
                partial,
            )
            if getattr(_died_exc, "ambiguous_delivery", False) or _attempt_emitted:
                # The step's prompt may already have run: the death followed a
                # stdin stall the live child may still read past
                # (``ambiguous_delivery``), or the attempt had produced output or
                # a tool call. Re-stating the task verbatim would re-run its
                # (possibly non-idempotent) tools, so every later attempt --
                # including a Resume or retry of a run that gives up below --
                # opens by inspecting current state. Carried in resume_hint, not
                # task.error, because a death keeps the attempt number and
                # task.error renders only at attempt > 1. Set before the reset's
                # await, so a cancel landing there cannot drop it. See
                # Task.resume_hint.
                task.resume_hint = RESUME_HINT
            await sessions.reset(session_key)

            if _death_attempts > MAX_RECOVERIES:
                task.status = TaskStatus.FAILED
                task.error = (
                    f"Process died {_death_attempts} times — giving up"
                    if _own_fault
                    else f"The runtime this task shares died {_death_attempts} times — giving up"
                )
                # The death that ends the step is sent like the ones before it, so
                # the run's chat does not last read "Recovering" for a failed step.
                await on_notify(f"Error: Task {task.index}: process died", task.error, run=run)
                return False

            if partial:
                task.error = (
                    f"Process crashed. Partial output before crash:\n"
                    f"{partial[:500]}\n\nContinue from where you left off."
                )
            if retry_error:
                task.error = f"{retry_error}\n\n{task.error}"
            await on_notify(
                f"Error: Task {task.index}: process died",
                f"Recovering ({_death_attempts}/{MAX_RECOVERIES})…",
                run=run,
            )
            run.last_task_time = _time.time()
            attempt -= 1
            continue

        except _ContextOverflow as cof:
            if _attempt_emitted:
                # The compaction can end in a session reset, after which the step
                # prompt is restated on a fresh session: the same hazard as a
                # death after output or a tool call.
                task.resume_hint = RESUME_HINT
            compactions += 1
            pct = cof.args[0] if cof.args else 0
            logger.warning("Task %d: context at %.0f%%, compacting mid-stream", task.index, pct)
            if compactions > MAX_RECOVERIES:
                task.status = TaskStatus.FAILED
                task.error = f"Context overflow {compactions} times — giving up"
                return False
            result_prefix += (
                f"Warning: Context window {pct:.0f}% full — compressing conversation history. "
                "Accuracy may degrade due to summarized context.\n\n"
            )
            unsupported = compact_unsupported_backend(client)
            if unsupported:
                # This backend never answers /compact, so the wait would only
                # run out its budget before ending in this same reset.
                logger.info(
                    "Task %d: %s cannot compact, resetting session", task.index, unsupported
                )
                await sessions.reset(session_key)
            else:
                try:
                    await start_compaction(client)
                    # The manager's budget, the one resolver every caller uses; it
                    # holds in a standalone `kirocrew run`, which arms no
                    # live-config watcher.
                    compact_result = await client.wait_for_compaction(
                        timeout=sessions.compact_wait_budget_secs()
                    )
                    if compact_result.get("type") == "completed":
                        logger.info("Task %d: compaction succeeded", task.index)
                    else:
                        logger.warning(
                            "Task %d: compaction %s, resetting session",
                            task.index,
                            compact_result.get("type", "unknown"),
                        )
                        await sessions.reset(session_key)
                except Exception:
                    logger.debug("Mid-stream compaction failed, resetting", exc_info=True)
                    await sessions.reset(session_key)
            await on_notify(
                f"Task {task.index}: context compressed",
                f"Context was {pct:.0f}% full — compacted to continue.",
                run=run,
            )
            run.last_task_time = _time.time()
            attempt -= 1
            continue

        except asyncio.CancelledError:
            raise
        except _TurnNotCompleted as tnc:
            # ``task.result`` already carries the flagged partial (set before
            # the classifier ran); every branch below preserves it.
            task.error = str(tnc)
            if tnc.recoverable and taskq is not None:
                # Stalled / recovering: the recovery ladder's L3 rung (the ACP
                # runtime) says whether one more re-run is allowed and how
                # long to wait; the row is ``recovering`` for the wait and is
                # re-claimed under a new generation before the re-run.
                # Imported here, not at module scope, for the reason the
                # dependency arm below states: a disabled queue never pays for
                # ``kiro_crew.taskq`` on this module's import path.
                from kiro_crew.taskq.adapters.runner import (
                    RunnerAdmissionRefused,
                    RunnerTaskCancelled,
                )

                stop_recoveries += 1
                reason = f"{tnc.stop_class}: {tnc.stop_reason}"
                decision = taskq.admission.decide_recovery(taskq, unit=session_key, reason=reason)
                # This step's OWN in-place ceiling, spent by its stalls and by
                # nothing else. The ladder's L3 count is per-unit and DECAYS
                # after its cooldown, so a stall once per cooldown would be
                # approved for ever; ``STOP_RECOVERY_MAX_RETRIES`` is the
                # non-decaying bound the chat slot's ``_tool_stall_retries``
                # and the sub-agent's ``_stop_recovery_used`` also spend.
                in_place_left = stop_recoveries <= STOP_RECOVERY_MAX_RETRIES
                if decision is not None:
                    retry = decision.retry and in_place_left
                    delay = float(decision.delay_secs)
                else:
                    retry = in_place_left
                    delay = (
                        default_ladder().backoff_secs(L3_ACP_RUNTIME, stop_recoveries)
                        if retry
                        else 0.0
                    )
                if not retry:
                    return await _end_stalled_step(
                        task,
                        sessions,
                        session_key,
                        tnc,
                        f"in-place recovery exhausted after {stop_recoveries} attempt(s)",
                    )
                if not await taskq.recovering_async(reason=reason, delay_secs=delay):
                    # PERSIST BEFORE PUBLISH: the ``recovering`` row IS the
                    # statement that this turn's work is to be re-run, and the
                    # re-claim below takes only a row the store put back in a
                    # claimable state. A write that did not commit therefore
                    # ends the step -- never a wait on a row that is still
                    # ``running``, whose re-claim raises the whole run down.
                    return await _end_stalled_step(
                        task,
                        sessions,
                        session_key,
                        tnc,
                        "the durable recovering write did not commit, so no re-run was started",
                    )
                await on_notify(
                    f"Task {task.index}: turn {tnc.stop_class}",
                    f"{tnc.stop_reason} — re-running in {delay:.0f}s (recovery {stop_recoveries})",
                    run=run,
                )
                await _recovery_delay(delay)
                try:
                    await taskq.reclaim()
                except (RunnerTaskCancelled, RunnerAdmissionRefused) as exc:
                    # The row ended while it waited (an operator cancel during
                    # the backoff), or the store refused the claim. In band,
                    # because raising unwinds an accepted RUN over one step
                    # whose own row already says what became of it.
                    return await _end_stalled_step(
                        task, sessions, session_key, tnc, f"the row was not re-claimed: {exc}"
                    )
                if not await taskq.running_async(
                    {"index": task.index, "recovery": stop_recoveries}
                ):
                    # The same fence one state later: the reclaim's ``admit``
                    # committed ``starting`` under the new generation, so a
                    # refused ``starting -> running`` is a newer owner or a
                    # store outage. Re-running the turn under it would leave the
                    # row unable to take any wait the turn needs (``starting``
                    # reaches no WAITING state), and under a fence it would run
                    # work whose row belongs to another incarnation.
                    return await _end_stalled_step(
                        task,
                        sessions,
                        session_key,
                        tnc,
                        "the re-claimed row did not take the running mark",
                    )
                # The re-run is the next TURN (``attempt`` rises, so its prompt
                # names the stall and continues from the partial) but not a
                # logic attempt, which is why ``stop_recoveries`` raises the
                # ceiling this loop is bounded by instead of spending it.
                await _reset_session_quietly(sessions, session_key)
                run.last_task_time = _time.time()
                continue
            elif not tnc.recoverable and (
                tnc.stop_class == STOP_CLASS_CANCELLED or not tnc.retryable
            ):
                # A runtime cancel or a refusal is not a logic failure to
                # re-prompt around: the step ends with what it produced.
                task.status = TaskStatus.FAILED
                task.error = f"{tnc.stop_class} ({tnc.stop_reason}) — partial result preserved"
                return False
            # Then the bounded retry ladder every failed attempt goes through:
            # a stall without a task queue, and a retryable ``error:`` (pipe
            # death, process exit) with or without one. The retry prompt names
            # the stall and continues from the partial -- never a bare re-run.
            logger.warning("Task %d attempt %d failed: %s", task.index, attempt, tnc)
            await sessions.record_failure(session_key)
            try:
                await sessions.reset(session_key)
            except Exception:
                logger.debug("Session reset between retries failed", exc_info=True)
            error_fp = _error_fingerprint(task.error)
            if previous_error and error_fp == previous_error:
                consecutive_same_error += 1
                if await _check_error_loop(task, consecutive_same_error, on_notify, run):
                    return False
            else:
                consecutive_same_error = 0
            previous_error = error_fp
            run.last_task_time = _time.time()
            if attempt < MAX_RETRIES + stop_recoveries:
                continue
            task.status = TaskStatus.FAILED
            return False
        except Exception as exc:
            task.error = str(exc)
            logger.warning("Task %d attempt %d failed: %s", task.index, attempt, exc)
            await sessions.record_failure(session_key)

            # A dependency error (a 429 with Retry-After, a 5xx, an auth
            # failure) is not a logic failure: the step parks in
            # ``waiting_dependency`` and its lane slot is released until the
            # coordinator wakes it. Terminal signals end the step.
            # Imported here, not at module scope: at module scope this pulls
            # ``kiro_crew.taskq`` (and its store) into every importer of
            # ``kiro_crew.dashboard.handlers``, which the AUTOSDE boot-path rule
            # forbids for a subsystem a disabled queue never uses.
            if taskq is None:
                signal = None
            else:
                from kiro_crew.taskq.dependency import (
                    DEFAULT_MAX_ATTEMPTS as DEPENDENCY_MAX_ATTEMPTS,
                )
                from kiro_crew.taskq.dependency import (
                    classify_exception,
                )

                signal = classify_exception(exc)
            if signal is not None and taskq is not None:
                dependency_waits += 1
                if not signal.retryable or dependency_waits > DEPENDENCY_MAX_ATTEMPTS:
                    task.status = TaskStatus.FAILED
                    task.error = (
                        f"dependency {signal.dependency_scope} {signal.kind}: {signal.detail}"
                    )
                    return False
                await on_notify(
                    f"Task {task.index}: waiting on {signal.dependency_scope}",
                    f"{signal.kind}: {signal.detail or exc}",
                    run=run,
                )
                resumed = await taskq.admission.yield_dependency(taskq, signal)
                if not resumed:
                    task.status = TaskStatus.FAILED
                    task.error = (
                        f"dependency {signal.dependency_scope} unavailable: "
                        f"{signal.detail or exc}"
                    )
                    return False
                # No ``running`` mark here: the row already carries one when the
                # wait returns True -- a wake that re-claimed it wrote the mark,
                # and a wait that never persisted left the row running.
                run.last_task_time = _time.time()
                # The wait was not this attempt's failure.
                task.error = retry_error or task.error
                attempt -= 1
                continue
            # Reset session between retries to avoid StreamReader corruption
            # ("readuntil() called while another coroutine is already waiting")
            try:
                await sessions.reset(session_key)
            except Exception:
                logger.debug("Session reset between retries failed", exc_info=True)

            error_fp = _error_fingerprint(task.error)
            if previous_error and error_fp == previous_error:
                consecutive_same_error += 1
                should_fail = await _check_error_loop(
                    task,
                    consecutive_same_error,
                    on_notify,
                    run,
                )
                if should_fail:
                    return False
            else:
                consecutive_same_error = 0
            previous_error = error_fp
            if attempt < MAX_RETRIES + stop_recoveries:
                continue
            task.status = TaskStatus.FAILED
            return False
        finally:
            # A turn that consumed the post-compaction flag but never landed
            # discarded the prompt carrying the re-injected context, and a
            # backend that compacted the session during the turn dropped it;
            # either way the flag is set so the next attempt re-injects it.
            rearm_reinjection(
                sessions,
                session_key,
                consumed=_needs_reinjection,
                landed=_turn_landed,
                compacted=_turn_compacted,
            )
            rollback_skill_bodies(ctx, session_key, landed=_turn_landed)
            # Read before release: the report lives on this attempt's session,
            # and a frame that landed mid-turn makes this reading the fuller
            # one. A failure handler that already reset the session leaves it
            # empty, so the reading taken at open stands in. Operator-only (log
            # + dashboard notification), never fed back into a prompt.
            mcp_problems = _step_mcp_problems(_turn_provider) or _mcp_at_open
            if _acquired:
                sessions.release(session_key)
            if mcp_problems and mcp_problems != mcp_noticed:
                mcp_noticed = mcp_problems
                logger.warning(
                    "Task %d: MCP servers unusable in this step — %s",
                    task.index,
                    mcp_problems,
                )
                try:
                    await on_notify(
                        f"Warning: Task {task.index}: MCP servers unusable",
                        f"MCP servers unusable in this step: {mcp_problems}",
                        run=run,
                    )
                except Exception:
                    logger.debug("MCP problem notice failed", exc_info=True)

        # The step's own report decides first: a failure it declared ends the run.
        if task.status_file and await fail_on_declared_failure(run, task, work_dir):
            return False
        if await _pause_on_options(run, task, on_notify):
            return False
        if fail_on_unattended_refusals(run, task, unattended_refusals):
            return False

        # Only an exit-0 run of the configured command is PASSED (verified).
        if not auto_test:
            verdict, test_output = VerificationStatus.SKIPPED, "tests turned off"
        elif not test_cmd:
            verdict, test_output = VerificationStatus.NOT_CONFIGURED, "no test command"
        else:
            test_ok, test_output = await run_tests(test_cmd, work_dir)
            if test_ok is None:
                verdict = VerificationStatus.SKIPPED
            elif test_ok:
                verdict = VerificationStatus.PASSED
            else:
                verdict = VerificationStatus.FAILED
        task.verification = verdict
        if verdict != VerificationStatus.PASSED:
            if require_verification and verdict != VerificationStatus.FAILED:
                # The verifier did not run, so the step fails on this attempt, without
                # a retry. With tests off or no command, no agent turn can change
                # that. A command that could not start is a fault in the configured
                # command or its environment, not in the step's work. A path-style
                # program resolves from the work directory, so a turn could create
                # it, but the verdict would then come from a program the agent wrote.
                verdict_text = verdict.replace("_", " ")
                task.error = f"Verification is required but was {verdict_text}: {test_output}"
                task.status = TaskStatus.FAILED
                return False
            if verdict == VerificationStatus.FAILED:
                task.error = f"Tests failed:\n{test_output}"
                logger.warning("Task %d tests failed (attempt %d)", task.index, attempt)
                # Same retry logic as main task failure above
                error_fp = _error_fingerprint(task.error)
                if previous_error and error_fp == previous_error:
                    consecutive_same_error += 1
                    should_fail = await _check_error_loop(
                        task, consecutive_same_error, on_notify, run
                    )
                    if should_fail:
                        return False
                else:
                    consecutive_same_error = 0
                previous_error = error_fp
                if attempt < MAX_RETRIES + stop_recoveries:
                    continue
                task.status = TaskStatus.FAILED
                return False

        task.status = TaskStatus.PASSED
        task.error = ""
        await _consume_applied_answers()
        return True

    task.status = TaskStatus.FAILED
    return False


def task_trigger_text(task: Task) -> str:
    """The text a step's skill triggers match: its own title and description."""
    if task.description and task.description != task.title:
        return f"{task.title}\n\n{task.description}"
    return task.title


async def build_task_prompt(run: Project, task: Task, attempt: int, work_dir: Path) -> str:
    """Build the prompt for executing a task."""
    parts: list[str] = []

    role = (
        "You are an autonomous execution agent in a multi-task pipeline.\n"
        "Execute the current task precisely. Do not describe what you will do — just do it.\n"
    )
    if run.branch_name:
        role += (
            f"Your changes are tracked on git branch `{run.branch_name}`.\n"
            "A separate review agent will verify your work against the actual diff.\n"
            "Check what already exists before creating files — prior tasks may have created them.\n"
        )
    if attempt > 1:
        role += f"This is retry attempt {attempt}. Fix the previous error, don't start over.\n"
    parts.append(role)

    if run.branch_name:
        try:
            git_ctx = await git_coord.get_state_summary(run)
            if git_ctx:
                parts.append(git_ctx + "\n")
        except Exception:
            # The prompt is built without git context when it cannot be read.
            pass

    memory_text = run.memory.summary()
    if memory_text:
        parts.append(memory_text + "\n")

    # Full execution plan with grouping
    completed_indices = {t.index for t in run.tasks if t.status == TaskStatus.PASSED}
    # A step a revised plan replaced (Task.superseded) never runs again, so it is
    # not listed as work to do.
    live_tasks = [t for t in run.tasks if not t.superseded]
    groups = group_parallel_tasks(live_tasks, completed_indices)
    parts.append("## Full Execution Plan (follow strictly)\n")
    parts.append(
        "Execute ONLY what the current task describes. Do not skip ahead or combine tasks.\n"
    )
    for gi, group in enumerate(groups, 1):
        parallel = len(group) > 1
        label = f"### Group {gi}" + (" (parallel)" if parallel else "")
        parts.append(label)
        for t in group:
            if t.status == TaskStatus.PASSED:
                icon = "[done]"
            elif t.index == task.index:
                icon = "[now]"
            else:
                icon = "[todo]"
            dep_str = (
                f" (depends on: {', '.join(str(d) for d in t.depends_on)})" if t.depends_on else ""
            )
            line = f"{icon} {t.index}. {t.title}{dep_str}"
            if t.index == task.index:
                line += " ← YOU ARE HERE"
            parts.append(line)
            if t.description and t.description != t.title:
                parts.append(f"   {t.description[:200]}")
        parts.append("")

    if run.original_input:
        parts.append("## Original Context\n")
        parts.append(run.original_input[:2000])
        parts.append("")
    elif run.spec_content:
        parts.append("## Original Spec\n")
        parts.append(run.spec_content[:2000])
        parts.append("")

    parts.append(f"## Current Task ({task.index}/{len(run.tasks)})\n")
    parts.append(f"**{task.title}**\n\n{task.description}\n")

    if attempt > 1 and task.error:
        parts.append(
            f"\n## Previous Attempt Failed (attempt {attempt - 1})\n"
            f"Error: {task.error}\n\nFix the error and try again.\n"
        )

    # Rendered regardless of attempt count: a process death keeps the attempt
    # number, so this cannot ride on the attempt > 1 guard above. Never cleared
    # here; see Task.resume_hint for the one rule.
    if task.resume_hint:
        parts.append(f"\n## Resume (do not restart)\n{task.resume_hint}\n")

    wd = run.work_dir or str(work_dir)
    if run.branch_name:
        parts.append(
            "\n## Instructions\n"
            f"**CRITICAL: All files MUST be created in `{wd}`.**\n"
            "Do NOT create files in ~/Downloads, ~/Desktop, or any other directory.\n"
            f"Use absolute paths starting with `{wd}/` for every file operation.\n"
            "Changes outside this directory will NOT be committed to git.\n"
            "Execute this task. Make the required code changes or run commands.\n"
            "Be precise and complete.\n"
        )
    else:
        parts.append(
            "\n## Instructions\n"
            f"Working directory: `{wd}`\n"
            "Create all files in this directory.\n"
            "Execute this task. Make the required code changes or run commands.\n"
            "Be precise and complete.\n"
        )

    return "\n".join(parts)


async def check_context(session_key: str, sessions: "SessionManager") -> None:
    """Compact the session if context usage is high.

    Routed through :meth:`SessionManager.compact_if_needed` — the same shared
    path gateway compaction uses — so the task runner inherits concurrent-
    trigger dedup, the failure/ineffective cooldown, turn-semaphore exclusion,
    the still-critical post-compaction reset, and skills-index reinjection,
    instead of bypassing them all with a direct ``provider.compact()``.
    A ``"busy"`` decline (a turn holds the semaphore) is final for
    this check: never fall back to a direct compact — the next check retries
    once the turn drains.
    """
    try:
        outcome = await sessions.compact_if_needed(session_key)
        if outcome not in ("absent", "below_threshold"):
            logger.info("TaskRunner: context check for %s — %s", session_key, outcome)
    except Exception:
        logger.debug("Context check failed", exc_info=True)


def _is_review_rejection(value: Any) -> bool:
    """A ``self_review`` verdict that rejects the step: ``{"ok": false, ...}``."""
    return isinstance(value, dict) and value.get("ok") is False


@trace_surfaces.rooted(trace_surfaces.TRIGGER_TASK)
async def self_review(
    run: Project,
    task: Task,
    sessions: "SessionManager",
    agent: str,
    session_key: str = "",
    *,
    ctx: "ContextBuilder | None" = None,
    commit_failed: bool = False,
) -> bool:
    """Review task using a separate session that reads the actual git diff.

    Fails closed: a review error, or a git run whose step has no diff to show,
    returns False with ``task.error`` starting ``_REVIEW_UNVERIFIED``. A step
    whose commit failed (non-fatal by design) has no diff for that reason, so it
    keeps the generic review instead.
    """
    review_key = f"{SESSION_PREFIX}:{run.task_id}:review"
    from kiro_crew.context import inherit_session_memory

    await inherit_session_memory(ctx, f"{SESSION_PREFIX}:{run.task_id}:runtime", review_key)
    try:
        diff = ""
        if run.branch_name:
            try:
                diff = await git_coord.get_step_diff(run)
            except Exception:
                pass

        if run.branch_name and not commit_failed and not diff.strip():
            task.error = f"{_REVIEW_UNVERIFIED}: the step left no diff to review"
            logger.warning("Task %d unverified: no diff on a git run", task.index)
            return False
        if diff.strip():
            prompt = (
                "You are an independent review agent. You did NOT write this code.\n"
                "A separate execution agent made these changes. Your job: verify the diff\n"
                "matches the task intent. Flag real issues only — do not nitpick style.\n\n"
                f"Review this diff for task '{task.title}'.\n\n"
                f"## Task Description\n{task.description}\n\n"
                f"## Actual Diff\n```diff\n{diff[:8000]}\n```\n\n"
                "Check:\n"
                "1. Does the diff match the task description?\n"
                "2. Any obvious bugs, typos, or missing pieces?\n"
                "3. Any files that should have been changed but weren't?\n\n"
                'Respond with ONLY JSON: {"ok": true} or {"ok": false, "issue": "..."}\n'
            )
        else:
            prompt = (
                "You are a review agent verifying the execution agent's work.\n"
                f"Task {task.index}: {task.title}\n\n"
                "Review the changes. Check:\n"
                "1. Did it modify the correct files?\n"
                "2. Any obvious bugs or typos?\n"
                "3. Anything missing from the task description?\n\n"
                'Respond with ONLY JSON: {"ok": true} or {"ok": false, "issue": "..."}\n'
            )

        client, *_ = await sessions.open_task_session(
            f"{SESSION_PREFIX}:{run.task_id}:runtime",
            review_key,
            agent=agent or None,
            cwd=str(run.work_dir) if run.work_dir else None,
        )
        # Wall clock for the review turn (see execute_task): the acp provider
        # reports no duration, so this local measurement is the fallback. Bracket
        # ONLY the model stream, not open_task_session / diff fetch / prompt build.
        _review_t0 = _time.monotonic()
        # Not a person's turn: a person-only directive is refused and audited;
        # the JSON text is left as it is, so the refusal lives in its SEL row.
        from kiro_crew.dashboard.session_directive_apply import person_only_directive_refuser

        # The agent spec's own PreToolUse hooks first, as on the step's own turn.
        result = await stream_and_collect_json(
            client,
            prompt,
            on_event=person_only_directive_refuser(review_key, []),
            spec_hooks=SessionSpecGate(client, review_key),
            # Fails closed: any {"ok": false} in a prose reply is the verdict, so no
            # quoted {"ok": true} or other JSON can outrank a real rejection.
            prefer=_is_review_rejection,
        )

        # ── Per-turn usage row: self-review is a separate model turn. ──
        try:
            # circular import: reached while kiro_crew.slack.handler is still
            # initialising (dashboard/file_api/channel_upload.py imports is_tracked_channel
            # from it), so a module-scope import raises ImportError under the
            # suite's import order.
            from kiro_crew.dashboard.handlers.usage import (
                persist_token_record_async,
                read_context_tokens,
                read_effective_agent,
            )

            _rv_cfg = KiroCrewConfig.load()
            _used, _window = read_context_tokens(client)
            await persist_token_record_async(
                review_key,
                # Blank — see the task site above; model_source reports what ran.
                "",
                provider_last_turn_usage(client),
                provider=_rv_cfg.agent.provider,
                surface=telemetry_channel_of(review_key),
                agent=read_effective_agent(client) or agent or "",
                context_used=_used,
                context_window=_window,
                elapsed_ms=int((_time.monotonic() - _review_t0) * 1000),
                model_source=client,
                trigger="workflow",
            )
        except Exception:
            logger.debug("usage row (self_review) persist failed", exc_info=True)

        if result and not result.get("ok", True):
            issue = result.get("issue", "Review found issues")
            task.error = f"Self-review: {issue}"
            logger.info("Self-review failed for task %d: %s", task.index, issue)
            run.memory.blockers.append(f"Task {task.index} review: {issue}")
            return False
        return True
    except Exception:
        logger.warning("Self-review errored for task %d", task.index, exc_info=True)
        task.error = f"{_REVIEW_UNVERIFIED}: the review itself failed"
        return False
    finally:
        sessions.release(review_key)
        await sessions.reset(review_key)


# Grace period between SIGTERM and SIGKILL when reaping a timed-out test's
# process group.
_TEST_KILL_GRACE = 5.0


async def _reap_process_group(proc: asyncio.subprocess.Process) -> None:
    """Kill a spawned test process and its entire process tree.

    The child is spawned as a group/session leader (``start_new_session`` on
    POSIX, ``CREATE_NEW_PROCESS_GROUP`` on Windows), so reaping the whole tree —
    not just ``proc.pid`` — cleans up any shell wrapper or grandchildren it
    forked. Without this a test that exceeds ``TEST_TIMEOUT`` — or crashes the
    pump — would orphan processes that keep holding CPU/memory/file handles and
    locks, accumulating across runs.

    Routed through :mod:`platform_compat` so the tree kill is portable:
    ``killpg(getpgid)`` on POSIX (with the shim's broadcast-guard against
    signalling pgid<=1 / our own group) and ``taskkill /T /F`` on Windows.
    Sends SIGTERM to the tree, waits briefly, then escalates to SIGKILL; both
    signal calls tolerate an already-exited target.
    """
    if proc.returncode is not None:
        return
    pid = proc.pid
    if pid is None:
        return
    try:
        await platform_compat.kill_process_tree_async(pid, platform_compat.SIGTERM)
    except (ProcessLookupError, OSError):
        # Already gone, or a group we refuse to signal — nothing to escalate.
        return
    try:
        await asyncio.wait_for(proc.wait(), timeout=_TEST_KILL_GRACE)
        return
    except Exception:
        # The wait timed out or failed: escalate to SIGKILL below.
        pass
    try:
        await platform_compat.kill_process_tree_async(pid, platform_compat.SIGKILL)
    except (ProcessLookupError, OSError):
        return
    try:
        await asyncio.wait_for(proc.wait(), timeout=_TEST_KILL_GRACE)
    except Exception:
        # The tree is already SIGKILLed; there is nothing more to do here.
        pass


def _close_proc_pipes(proc: asyncio.subprocess.Process) -> None:
    """Close the subprocess transport so its pipe fds are not leaked."""
    transport = getattr(proc, "_transport", None)
    if transport is not None:
        try:
            transport.close()
        except Exception:  # pragma: no cover — defensive
            logger.debug("run_tests: closing proc transport failed", exc_info=True)


async def run_tests(test_cmd: list[str], work_dir: Path) -> tuple[bool | None, str]:
    """Run the configured test command. Returns (success, output).

    ``success`` is None when the command could not start: nothing was verified.
    """
    # The test command and its working directory are both agent-influenced, so
    # route the spawn through the sandbox chokepoint: OS-level isolation plus a
    # credential-scrubbed environment.
    argv, env, cleanup = await sandboxed_spawn_argv_async(
        list(test_cmd), _prepare=sandboxed_spawn_argv
    )
    proc: asyncio.subprocess.Process | None = None
    try:
        # Stats the working directory and PATH entries, so it runs off the loop.
        problem = await asyncio.to_thread(_test_command_start_problem, test_cmd, work_dir, env)
        if problem:
            logger.warning(
                "TaskRunner: test command could not start (%s); step not verified", problem
            )
            return None, f"test command could not start: {problem} (not verified)"
        proc = await create_subprocess_limited(
            *argv,
            cwd=str(work_dir),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env=env,
            # Lead a new session/process group so a timeout can signal the whole
            # tree (shell wrapper + any children) rather than just the top pid.
            # start_new_session is silently ignored on Windows, where
            # CREATE_NEW_PROCESS_GROUP makes the tree taskkill /T-reapable.
            start_new_session=platform_compat.IS_POSIX,
            creationflags=platform_compat.CREATE_NEW_PROCESS_GROUP,
        )
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=TEST_TIMEOUT)
        output = stdout.decode(errors="replace") if stdout else ""
        success = proc.returncode == 0
        if success:
            logger.info("TaskRunner: tests passed")
        else:
            logger.warning("TaskRunner: tests failed (rc=%d)", proc.returncode)
            if len(output) > 2000:
                output = "...\n" + output[-2000:]
        return success, output
    except asyncio.TimeoutError:
        logger.warning("TaskRunner: tests timed out after %ds", TEST_TIMEOUT)
        return False, f"Test timed out after {TEST_TIMEOUT}s"
    except FileNotFoundError:
        # CreateProcess appends only .exe: on Windows npm, pnpm and yarn are .cmd files.
        if batch_argv := await asyncio.to_thread(windows_batch_argv, test_cmd):
            logger.info("TaskRunner: starting test command batch file %s", batch_argv[0])
            return await run_tests(batch_argv, work_dir)
        logger.warning("TaskRunner: test command could not start; step not verified")
        return None, "test command could not start (not verified)"
    finally:
        # Reap the process group on EVERY exit path (timeout, crash, or normal
        # return where communicate() left the child alive) so orphaned test
        # processes cannot survive holding CPU/memory/fds/locks. Then close the
        # transport to avoid leaking pipe fds.
        if proc is not None:
            await _reap_process_group(proc)
            _close_proc_pipes(proc)
        if cleanup:
            Path(cleanup).unlink(missing_ok=True)
