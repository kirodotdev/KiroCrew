"""Keep waiting for a KAS start's config-option answer after the start goes on.

KAS answers a new session's requests late while it connects the session's MCP
servers. A start's early pin (``providers/kas_start_pin.py``) sends its model and
effort writes during that wait, and the start waits for each answer until the
later of ``_CONFIG_OPTION_REPLY_TIMEOUT`` from the send and the wait's end. When a
write is still unanswered then, the start goes on without it, but the write stays
registered: the pin's task keeps waiting for the answer for at most
:data:`LATE_ANSWER_BOUND`, and an answer that lands in that time ends the write as
an on-time one does. The engine applies such a write, so this is how the session
is recorded on the model the engine runs and how the start's effort follows it.

A late answer is dropped when a competing write went out on the same session
after it (:class:`AcpAnswerSuperseded`): a later write of the same option, or of
the model, which every other option's offer depends on. That write is what the
session runs now, and the older answer must not replace what it recorded. A
write of an unrelated option (``approveForMe``, a permission mode) competes with
nothing.

Only the pin's write and the effort write after it wait past the start
(:data:`START_RELEASE`). Every other write keeps its plain deadline, the pin
task's own served-default switch included.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from kiro_crew.acp.session_handle_runtime_contract import AcpRuntimeDead
from kiro_crew.acp.transport_errors import AcpError
from kiro_crew.acp.types import MODEL_CONFIG_ID

if TYPE_CHECKING:
    from kiro_crew.acp.session_handle import AcpSessionHandle

logger = logging.getLogger(__name__)

#: How long the pin's task keeps waiting for an answer once the start has gone on.
#: On one install the engine answered 94% of these writes within 30 s of the
#: start's deadline, and some never.
LATE_ANSWER_BOUND = 120.0

#: In a start's early pin task: the event that tells the start to stop waiting for
#: the task, set when one of the task's writes is unanswered at the start's
#: deadline. ``None`` everywhere else.
START_RELEASE: contextvars.ContextVar[asyncio.Event | None] = contextvars.ContextVar(
    "kas_start_release", default=None
)


class AcpAnswerSuperseded(AcpError):
    """A late config-option answer whose session sent a competing write after it."""


@dataclass(frozen=True)
class WriteMark:
    """One config-option write, and its session's competing writes once it was sent."""

    config_id: str
    competing: int


def config_writes(handle: AcpSessionHandle, *config_ids: str) -> int:
    """How many writes of *config_ids* *handle* has sent."""
    counts: dict[str, int] = getattr(handle, "config_writes_sent", None) or {}
    return sum(counts.get(config_id, 0) for config_id in set(config_ids))


def note_config_write(handle: AcpSessionHandle, config_id: str) -> WriteMark:
    """Count a write of *config_id* *handle* sent, and mark where it stands."""
    counts = getattr(handle, "config_writes_sent", None)
    if counts is None:
        counts = handle.config_writes_sent = {}
    counts[config_id] = counts.get(config_id, 0) + 1
    return WriteMark(config_id, config_writes(handle, config_id, MODEL_CONFIG_ID))


async def wait_past_start(
    handle: AcpSessionHandle, answer: asyncio.Future[dict[str, Any]], sent: WriteMark | None
) -> None:
    """Wait for *answer*, the write *sent*, once its start has gone on.

    A no-op outside a start's early pin task. An answer not in yet sets the task's
    :data:`START_RELEASE`, then is waited for at most :data:`LATE_ANSWER_BOUND`;
    the caller reads the answer, or its absence, as it would have at the deadline.
    Raises :class:`AcpAnswerSuperseded` for an answer, a result or a refusal, on
    time or late, that lands after a competing write went out on the session. Any
    other answer, and the runtime's death, is left to the caller.
    """
    release = START_RELEASE.get()
    if release is None:
        return
    late: float | None = None
    if not answer.done():
        release.set()
        started = time.monotonic()
        await asyncio.wait({answer}, timeout=LATE_ANSWER_BOUND)
        late = time.monotonic() - started
    if not answer.done() or answer.cancelled():
        return
    error = answer.exception()
    if isinstance(error, AcpRuntimeDead):
        return
    # Every answer, on time or late: once the start has gone on, a later write can land
    # before it, and a refusal would step the ladder over that write.
    if (
        sent is not None
        and config_writes(handle, sent.config_id, MODEL_CONFIG_ID) != sent.competing
    ):
        raise AcpAnswerSuperseded("answered behind a later write")
    if error is not None or late is None:
        return
    logger.info(
        "KAS session %s answered a start's config-option write %.1fs after the start went on",
        handle.session_id,
        late,
    )
