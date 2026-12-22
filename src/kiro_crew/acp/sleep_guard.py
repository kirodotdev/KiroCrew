"""Refuse a long foreground ``sleep``, and tell the model what to use instead.

KAS never moves a shell command whose first word is ``sleep`` to a background job, not
even with ``start_in_background: true``. The call holds the turn until it ends: the model
does nothing and the person's next message waits. Where background jobs are on there is
always something better to do, so :func:`refuse` answers such a call itself.

The session's event loop runs :func:`refuse` on each permission request before a consumer
sees it. Every path reads its requests from that loop (a chat with or without Trust, YOLO,
a cron run, a spawned sub-agent, a messaging channel), so one call covers them all: nobody
is shown a card for a call that would be refused, and no consumer can record the answer as
a security refusal. A shell call KAS runs without asking (the person's own ``allow`` rule
in ``permissions.yaml``, or the default policy of KAS's own modes, which allows ``sleep``)
sends no request and is not seen here. Like ``hooks.batch_write_guard`` it is a discipline
guard, not a denied-command rule, so it also answers under YOLO and Trust.

Only the engine's own reading of the command is judged: its first word. ``cd x && sleep
60``, ``env sleep 60`` or a loop that sleeps is let through, because KAS moves those to a
job by itself after its delay. Do not add spellings here. Also let through: a call of a
native sub-agent, which KAS gives no background jobs; every call of a chat whose Auto
background switch is off, where KAS does not read ``start_in_background``, or of one whose
start has no record left; a duration that cannot be read (a variable); and everything while
the guard cannot read its own state.
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import TYPE_CHECKING

from kiro_crew.acp.batch_guard import _command_of, _is_shell_call, read_hooks_config
from kiro_crew.acp.session_handle_agent_turns import KasJobsFrameQueue
from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.deny_notice import DENY_CAUSE_FOREGROUND_SLEEP

if TYPE_CHECKING:
    from kiro_crew.acp.session_handle import AcpSessionHandle
    from kiro_crew.acp.types import AcpEvent

logger = logging.getLogger(__name__)

#: The longest foreground ``sleep`` that runs: a short pause before a check is fine.
MAX_SLEEP_SECONDS = 10.0

#: The audit row's outcome. Not one of the outcomes that count as a security refusal.
OUTCOME_REJECTED = "rejected_sleep_guard"

#: What the model reads. One line: KAS puts only a reason's first line in the tool result.
REFUSAL = (
    f"A `sleep` over {MAX_SLEEP_SECONDS:g} seconds does not run here, with or without "
    "`start_in_background`: a command that starts with `sleep` always holds the turn. "
    "Waiting for a command of your own: start that command with `start_in_background: true` "
    "and go on with other work; you are told when it ends. "
    "Waiting for CI, a server or a file: start one job with `start_in_background: true` that "
    "checks, prints a line and sleeps 30 s each round, or use `monitor_start` if you have it. "
    "Nothing left to do: end your turn; the end of a background job starts a new one. "
    f"For a short pause, use `sleep {MAX_SLEEP_SECONDS:g}` or less."
)

#: The first word as KAS reads it when it decides whether a call may be moved.
_FIRST_WORD = re.compile(r"\s*([^\s;&|<>()]*)")
_SLEEP_WORDS = frozenset({"sleep", "start-sleep"})
#: The words up to the end of the simple command, and the ``&`` that sends it to the
#: shell's background (not the one of ``&&``; one of ``2>&1`` or ``&>`` is a redirect's).
_OPERANDS = re.compile(r"((?:[^;&|()\n]|(?<=[<>])&|&(?=>))*)(&(?!&))?")
#: One GNU ``sleep`` operand.
_AMOUNT = re.compile(r"(\d+(?:\.\d*)?|\.\d+|inf(?:inity)?)([smhd]?)")
_UNIT_SECONDS = {"": 1.0, "s": 1.0, "m": 60.0, "h": 3600.0, "d": 86400.0}


def is_long_sleep(command: str) -> bool:
    """Whether *command* starts with a ``sleep`` of more than :data:`MAX_SLEEP_SECONDS`."""
    first = _FIRST_WORD.match(command)
    if first is None or first[1].lower() not in _SLEEP_WORDS:
        return False
    operands = _OPERANDS.match(command, first.end())
    if operands is None or operands[2]:
        return False
    seconds = _seconds(operands[1].replace(":", " ").split())
    return seconds is not None and seconds > MAX_SLEEP_SECONDS


def _seconds(words: list[str]) -> float | None:
    """The sum of ``sleep``'s operands in seconds, or ``None`` when one cannot be read."""
    total: float | None = None
    scale = 1.0
    for word in words:
        if word.startswith("#") or "<" in word or ">" in word:
            break
        if word.startswith("-"):
            name = word[1:].lower()
            if name and "seconds".startswith(name):
                scale = 1.0
            elif name and (name == "ms" or "milliseconds".startswith(name)):
                scale = 0.001
            else:
                return None
            continue
        amount = _AMOUNT.fullmatch(word)
        if amount is None:
            return None
        total = (total or 0.0) + float(amount[1]) * _UNIT_SECONDS[amount[2]] * scale
    return total


def guard_on() -> bool:
    """``hooks.sleep_guard``: on unless ``false``, off when config cannot be read."""
    config = read_hooks_config()
    return config is not None and config.sleep_guard


def _applies(session_key: str) -> bool:
    """Whether the guard is on and KAS reads the ``start_in_background`` it points to.

    Only a start recorded as a chat's or a run's own jobs says so: the store keeps a
    bounded number of records, and a live session's can be gone.
    """
    return bt.session_jobs_record(session_key) in (True, bt.RUN_JOBS) and guard_on()


def _is_refusable(handle: AcpSessionHandle, event: AcpEvent) -> bool:
    return (
        isinstance(handle._queue, KasJobsFrameQueue)
        and not event.sub_session_id
        and not event.native_child_call
        and _is_shell_call(event)
        and is_long_sleep(_command_of(event))
    )


async def refuse(handle: AcpSessionHandle, event: AcpEvent) -> bool:
    """Refuse *event* when it asks for a long foreground ``sleep``; ``True`` once answered."""
    try:
        if not _is_refusable(handle, event):
            return False
        if not await asyncio.to_thread(_applies, handle._session_key or ""):
            return False
    except asyncio.CancelledError:
        # No consumer has seen the request yet, so nobody else answers it.
        from kiro_crew.llm_helpers_parts.tool_approval import reject_after_cancel

        reject_after_cancel(handle, event)
        raise
    except Exception:
        logger.warning("sleep guard: could not judge a call; it is not refused", exc_info=True)
        return False
    logger.info("sleep guard: refused a long foreground sleep [session=%s]", handle._session_id)
    handle._audit_handle_reject(
        event.request_id, event.title or "", DENY_CAUSE_FOREGROUND_SLEEP, outcome=OUTCOME_REJECTED
    )
    await handle._reject_with_host_notice(event, REFUSAL, cause=DENY_CAUSE_FOREGROUND_SLEEP)
    return True
