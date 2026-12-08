"""How a task step's turn ended, and what the step does next.

A turn that overflows its context window or ends on a non-success stop reason
raises one of the two exceptions here, which ``task_executor.execute_task``
handles; a stalled turn waits out :func:`_recovery_delay` and re-runs on a reset
session, and a reply that ends with an ``[OPTIONS: ...]`` ask pauses the run.
``kiro_crew.task_executor`` re-exports every name. ``execute_task`` reads
``_recovery_delay`` through that module's global, so a test patches
``kiro_crew.task_executor._recovery_delay``, not this module's name.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Callable

from kiro_crew.agent_sdk.drivers.acp_vocab import STOP_CLASS_RECOVERING, STOP_CLASS_STALLED
from kiro_crew.messaging.renderer import split_options_trailer
from kiro_crew.task_models import Project, Task, TaskStatus

if TYPE_CHECKING:
    from kiro_crew.session import SessionManager

# Logs under the module callers import from, so a filter on it still applies.
logger = logging.getLogger("kiro_crew.task_executor")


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
