"""What a task run tells the operator and remembers when a step ends.

Notifications routed back to the conversation the run was started from, each finished
step's line in the conversation history, and the lesson a failing step leaves behind
(gated by the memory switches, written to the run's own store). New run notices and new
step-outcome memory go here.

Instance fields written: none.

Instance fields read: ``_consolidator``, ``_conversation_log``, ``_ctx``, ``_lesson_store``,
``_on_notify``, ``_run_session_keys``, ``_sessions``.
"""

from __future__ import annotations

import asyncio
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

from kiro_crew.channel_spec_hooks import SessionSpecGate
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.memory_sections import lesson_extraction_enabled
from kiro_crew.context_assembly import inclusion
from kiro_crew.executors import run_in_embed_pool
from kiro_crew.learn import Lesson
from kiro_crew.lesson_validation import LESSON_NEGATIVE_INSTRUCTION
from kiro_crew.llm_helpers import stream_and_collect_json
from kiro_crew.sandbox import SandboxCeilingUnsealable, SandboxUnavailableError
from kiro_crew.session import BACKGROUND_AGENT, BACKGROUND_KEY
from kiro_crew.session_background import leave_unanswered_prompt
from kiro_crew.task_models import Project, Task
from kiro_crew.task_reporter import notify
from kiro_crew.taskrunner_log import logger
from kiro_crew.taskrunner_parts.run_scope import _SESSION_PREFIX
from kiro_crew.terminal_safe import safe_terminal_line

if TYPE_CHECKING:
    from kiro_crew.taskrunner import TaskRunner
    from kiro_crew.vector_memory import LessonWriteResult


#: ``(task_id, run.error, refusal text)`` of the last planning sandbox refusal in the
#: running task's context. A context value, not a module cache: a task starts from a copy
#: of its creator's context, so a value set in it never reaches the caller, and it dies
#: with the task. ``live_error`` (the ``kirocrew run`` stderr line) is its only reader.
_LIVE_REFUSAL: ContextVar[tuple[str, str, str]] = ContextVar(
    "taskrunner_live_sandbox_refusal", default=("", "", "")
)


async def _notify(self: TaskRunner, title: str, body: str, run: Project | None = None) -> None:
    # The originating conversation is per-run, so it is resolved from the run
    # rather than passed at each of the ~20 call sites. A notification with no
    # run attached (a lesson learned, say) carries no conversation and falls
    # back to the sink's own default destination.
    session_key = self._run_session_keys.get(run.task_id, "") if run else ""
    await notify(title, body, run=run, callback=self._on_notify, session_key=session_key)


async def decompose_recording_refusal(
    runner: TaskRunner, run: Project, error_if_refused: str, *args, **kwargs
) -> list[Task]:
    """``runner._decompose(*args, **kwargs)``, with a host sandbox refusal read as no plan.

    The run then fails the way it fails on any empty plan, so ``run.error`` and every
    record built from it read as they always have (*error_if_refused* is that text). The
    refusal's own text, the machine owner's runbook, is stored nowhere: it goes to the
    calling task's context for :func:`live_error` (the ``kirocrew run`` stderr line), and
    its stack trace to DEBUG. A plain function rather than a ``TaskRunner`` member: the
    runner's member set is frozen.
    """
    # The planning and replan turns get the run's memory scope, like its steps. Named
    # only when it is not the default, so a full-memory run calls exactly as before.
    groups, shadow = inclusion.run_scope(run.include_memory, run.memory_default)
    if groups is not None:
        kwargs.setdefault("context_groups", groups)
    if shadow:
        kwargs.setdefault("memory_shadow", shadow)
    try:
        return await runner._decompose(*args, **kwargs)
    except (SandboxCeilingUnsealable, SandboxUnavailableError) as exc:
        logger.debug("Task run %s: the host refused a sandbox", run.task_id, exc_info=True)
        _LIVE_REFUSAL.set((run.task_id, error_if_refused, safe_terminal_line(str(exc))))
        return []


def live_error(run: Project) -> str:
    """*run*'s error for the person watching this task: the refusal's own text while
    ``run.error`` is still the one a sandbox refusal in this task stands behind, else
    ``run.error``. Read in the task that awaited the run (``kirocrew run``); nothing
    stored or served reads it."""
    task_id, error, refusal = _LIVE_REFUSAL.get()
    if refusal and run.error and (task_id, error) == (run.task_id, run.error):
        return refusal
    return run.error


def _log_task(self: TaskRunner, history_key: str, run: Project, task: Task) -> None:
    if not self._conversation_log or (
        run.execution_context and run.execution_context.memory_mode != "persistent"
    ):
        return
    spec_name = Path(run.spec_path).name if run.spec_path else run.task_id
    user_msg = f"[Task: {spec_name}] Task {task.index}: {task.title}"
    result_summary = task.result[:2000] if task.result else "Task completed."
    log = self._conversation_log

    def _do() -> None:
        # Both appends run on ONE worker thread so they persist IN ORDER —
        # two independent append_off_loop dispatches could interleave on the
        # default executor and reorder the transcript — and take the patient
        # off-loop cross-process lock acquire path.
        log.append(history_key, "user", user_msg)
        log.append(history_key, "assistant", result_summary)

    # _log_task is invoked from async task_executor code running ON the
    # event loop. A direct append there hits _locked's fail-fast on-loop
    # path (raises HistoryLockTimeout under benign contention, silently
    # swallowed) and risks a synchronous disk write on the loop. Offload to
    # a worker thread so it takes the blocking off-loop acquire and can
    # neither stall the loop nor drop the write under contention.
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    if loop is None:
        try:
            _do()
        except Exception:
            logger.debug("Failed to log task to conversation history", exc_info=True)
        return

    def _report(fut: "asyncio.Future[None]") -> None:
        exc = fut.exception()
        if exc is not None:
            logger.debug("Failed to log task to conversation history: %r", exc)

    loop.run_in_executor(None, _do).add_done_callback(_report)


def _log_refused_lesson(task_index: int, reason: str | None) -> None:
    """One line naming why a store refused a task's lesson; never the rule text."""
    logger.info("Lesson from task %d refused: %s", task_index, reason or "refused")


def _log_declined_lesson(task_index: int, result: LessonWriteResult) -> None:
    """One line naming why the store kept a task's lesson out; never the rule text.

    A write that did not store the lesson (``deduped``: a stored lesson covers the
    rule or outranks it) is neither listed as learned nor announced.
    """
    reason = result.reason or result.outcome.value
    logger.info("Lesson from task %d not stored: %s", task_index, reason)


async def _extract_lesson(self: TaskRunner, task: Task, run: Project | None = None) -> None:
    # Global persistence switch (memory.persistence_enabled), plus
    # memory.writes_enabled and memory.lesson_extraction_enabled:
    # skip BEFORE the LLM call, so a disabled system spends no turn
    # distilling a lesson it is not allowed to store. Placed ahead of store
    # resolution so member-private lesson stores are covered too.
    if not lesson_extraction_enabled(KiroCrewConfig.load().memory):
        return
    try:
        from kiro_crew.memory_stores import UnknownMemoryStore

        execution = run.execution_context if run else self._capture_execution()
        if execution is None:
            execution = self._capture_execution()
        if execution.memory_mode != "persistent":
            return
        runtime_key = f"{_SESSION_PREFIX}:{run.task_id}:runtime" if run else ""
        private_store = execution.store.legacy_name if execution.member_id else None
        lesson_store = self._lesson_store
        if not private_store and not lesson_store:
            return
        private_vectors = None
        if private_store:
            context = self._ctx
            if context is None:
                raise UnknownMemoryStore("The task's private lesson context is unavailable")
            if run is not None:
                await self._bind_run_execution(run, runtime_key)
            private_vectors = await context.ensure_store(private_store)
        from kiro_crew.constants import MAX_SHORT_STRING

        prompt = (
            "A task failed after multiple attempts.\n\n"
            f'Task: "{task.title}"\n'
            f'Error: "{task.error[:500]}"\n\n'
            "Extract a concise lesson. Format as JSON:\n"
            '{"rule": "what to always do", '
            '"negative": "the thing to avoid", '
            '"category": "tool"}\n\n'
            f'"rule" and "negative" are each at most {MAX_SHORT_STRING} characters: '
            "a longer lesson is refused whole, so state it briefly.\n"
            f'"negative": {LESSON_NEGATIVE_INSTRUCTION}\n\n'
            "Respond with ONLY valid JSON."
        )
        agent = run.agent if run else ""
        result = (
            await self._call_llm_for_lesson(prompt, runtime_key=runtime_key, agent=agent)
            if private_store
            else await self._call_llm_for_lesson(prompt, agent=agent)
        )
        if not result or "rule" not in result:
            return
        rule = result["rule"]
        if not isinstance(rule, str) or not rule.strip():
            # An answer with no rule text is no lesson: nothing is stored or announced.
            logger.info("Lesson from task %d not stored: no rule text", task.index)
            return
        category = result.get("category", "tool")
        negative = result.get("negative")
        from kiro_crew.memory_provider import chokepoints as _memory_provider

        memory_route = await asyncio.to_thread(
            _memory_provider.session_route, private_store, runtime_key or None
        )
        if memory_route.replaces:
            # A provider that replaces Crew's memory takes the lesson; Crew's own
            # stores are not written. A provider that cannot take it skips it.
            if not await _memory_provider.put_lesson(
                memory_route,
                store=private_store,
                session_key=runtime_key,
                execution_context=execution,
                rule=rule,
                category=category,
                negative=negative,
            ):
                return
            logger.info("Lesson extracted from task %d: %s", task.index, rule)
            if run:
                run.lessons_learned.append(rule)
            return
        if private_store:
            if private_vectors is None:
                raise UnknownMemoryStore("The task's private lesson store is unavailable")
            write_result = await run_in_embed_pool(
                private_vectors.write_lesson, rule, category, negative, "task_runner"
            )
            if write_result.outcome.value == "refused":
                _log_refused_lesson(task.index, write_result.reason)
                return
            if not write_result.stored:
                _log_declined_lesson(task.index, write_result)
                return
        elif self._consolidator and self._consolidator._vector_store:
            # write_lesson embeds via blocking urllib (Ollama); offload to
            # keep the gateway event loop responsive (same pattern as
            # dashboard/handlers/cron_lessons.py api_lessons_create).
            write_result = await run_in_embed_pool(
                self._consolidator._vector_store.write_lesson,
                rule,
                category,
                negative,
                "task_runner",
            )
            if write_result.outcome.value == "refused":
                _log_refused_lesson(task.index, write_result.reason)
                return
            if not write_result.stored:
                _log_declined_lesson(task.index, write_result)
                return
        else:
            if lesson_store is None:
                return
            # Offloaded for the same reason as write_lesson above, and
            # necessarily so: LessonStore locks per PATH, so instances in
            # different components share one lock. A dashboard writer holding
            # it across its read-and-rewrite would stall this loop if save()
            # ran here. The lock is what makes the write atomic, so the save
            # runs off the loop rather than under a weaker lock.
            outcome = await asyncio.to_thread(
                lesson_store.save,
                Lesson(
                    ts=datetime.now(tz=timezone.utc).isoformat(),
                    rule=rule,
                    category=category,
                    negative=negative,
                ),
            )
            if outcome == "refused":
                _log_refused_lesson(task.index, None)
                return
        logger.info("Lesson extracted from task %d: %s", task.index, rule)
        if run:
            run.lessons_learned.append(rule)
        await self._notify("Lesson learned", rule)
    except Exception:
        logger.debug("Lesson extraction failed", exc_info=True)


async def _call_llm_for_lesson(
    self: TaskRunner, prompt: str, *, runtime_key: str = "", agent: str = ""
) -> dict | None:
    session_key = f"{runtime_key}:lesson" if runtime_key else BACKGROUND_KEY
    if runtime_key:
        from kiro_crew.context import inherit_session_memory

        await inherit_session_memory(self._ctx, runtime_key, session_key)
    client = None
    try:
        if runtime_key:
            client, _is_new, _resumed = await self._sessions.open_task_session(
                runtime_key, session_key, agent=agent or None
            )
        else:
            client, _is_new, _resumed = await self._sessions.get_or_create(
                session_key,
                agent=agent or None,
            )
            await leave_unanswered_prompt(client)
        # Not a person's turn: a person-only directive is refused and audited;
        # the JSON text is left as it is, so the refusal lives in its SEL row.
        from kiro_crew.dashboard.handlers.usage import turn_usage_row
        from kiro_crew.dashboard.session_directive_apply import person_only_directive_refuser

        # The background session runs its own agent, whatever the run's is.
        async with turn_usage_row(
            session_key,
            client,
            surface="bg:task_lesson",
            trigger="workflow",
            agent=agent if runtime_key else BACKGROUND_AGENT,
        ):
            # The agent spec's own PreToolUse hooks first, as on a step's turn.
            return await stream_and_collect_json(
                client,
                prompt,
                on_event=person_only_directive_refuser(session_key, []),
                spec_hooks=SessionSpecGate(client, session_key),
            )
    except Exception:
        logger.debug("LLM lesson extraction call failed", exc_info=True)
        return None
    finally:
        # Without a client the claim never returned: the permit on the shared session is
        # the running turn's, and a recycle would wait for that turn to end.
        if client is not None:
            self._sessions.release(session_key)
        if runtime_key:
            await self._sessions.reset(session_key)
        elif client is not None:
            await self._sessions.recycle_background()
