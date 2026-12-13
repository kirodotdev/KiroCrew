"""Send a KAS start's configured model, and its effort, while the start's MCP wait runs.

KAS connects a new session's MCP servers right after ``session/set_mode``, and while
it does, its event loop answers every request late: a ``session/set_config_option``
sent once that wait is over can take longer than its 10 s bound, so the start pays
the bound in full and the session is recorded on the wrong model. Sent from
``create_session``'s ``on_mode_set`` instead, the write is answered during time the
start already spends waiting, and ``AcpSessionHandle.set_config_option`` keeps
waiting for that answer until the wait ends.

The pin is judged against the session's own ``model`` select, as ``set_model``
judges every concrete pin, so the task first waits for that select
(:func:`~kiro_crew.acp.session_handle_model_selection.kas_model_select_known`). From
engine 0.66.117 ``session/new`` answers without it and a ``config_option_update``
carries it a moment later, which the MCP wait's drain stores
(``AcpSessionHandle.kas_select_seen``). A select that has not come by the time the MCP
wait ends sends nothing early, and the start sends the pin after the wait as before.
The served-default switch comes after the pin's write: until the task's own switch
ends, the MCP wait leaves that check to the task (``served_default_after_pin``),
which makes it once the write ends, so the switch never lands on top of the pin and
is never sent twice. The MCP wait never waits for the pin, since the pin's answer may
wait for the MCP wait's end. The effort follows the model's answer at once, since KAS
offers its ``effortLevel`` select only once a concrete model is set.

A start the organization's sandbox rule refused is run again on a new session
(``retried_over_loopback``), so its mode is set twice. The start holds one task, the
live session's: the refused session is terminated by the second ``on_mode_set``, so
its task is cancelled there and the effort it pushed does not count for the start.

The start waits for the task until one of its writes is still unanswered at the
start's own deadline (``PinProgress.released``), then goes on. The task keeps
waiting for that answer (``acp.kas_start_late_answer``) and then does what it does
for an on-time one: it records the model and pushes the effort. The task holds the
start's effort from its first step (``AcpProvider._start_effort_applied``), so
``start()`` does not push it too, and gives it back only when it wrote nothing. It
sends nothing more when another write went out on the session in the meantime, and
the session's teardown cancels it (``AcpSessionHandle.start_pin_task``).
"""

from __future__ import annotations

import asyncio
import functools
import logging
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from kiro_crew.acp.client import DEFAULT_MODEL
from kiro_crew.acp.kas_start_late_answer import START_RELEASE, config_writes
from kiro_crew.acp.session_handle_model_selection import (
    START_WAIT_END,
    apply_configured_model,
    kas_model_select_known,
    kas_switch_off_unserved_auto,
)
from kiro_crew.acp.types import ACP_BACKEND_KAS, MODEL_CONFIG_ID, effort_config_option_id

if TYPE_CHECKING:
    from kiro_crew.acp.session_handle import AcpSessionHandle
    from kiro_crew.providers.acp import AcpProvider

logger = logging.getLogger(__name__)

#: What an early pin's task returns: whether the pin was handled early (sent, or
#: refused before the wire), and the ``time.monotonic()`` its write ended, ``None``
#: when nothing was written.
EarlyPin = tuple[bool, float | None]


@dataclass
class PinProgress:
    """How far one early pin task has come, as its start reads it."""

    #: Set when one of the task's writes is unanswered at the start's deadline, so
    #: the start stops waiting for the task.
    released: asyncio.Event = field(default_factory=asyncio.Event)
    #: The ``time.monotonic()`` the pin's own write ended, before the effort's.
    pin_done: float | None = None


@dataclass
class EarlyPinSlot:
    """A start's early pin task: the one ``on_mode_set`` started last, if any."""

    task: asyncio.Task[EarlyPin] | None = None
    progress: PinProgress = field(default_factory=PinProgress)


def start_pin_early(
    provider: AcpProvider,
    configured_model: str,
    slot: EarlyPinSlot,
    handle: AcpSessionHandle,
) -> None:
    """``create_session``'s ``on_mode_set`` for a KAS start: start the pin's task.

    Puts the task in *slot*, which the start awaits with :func:`finish_early_pin`
    once ``create_session`` returns, or drops with :func:`drop_early_pin` when it
    fails. A task already there belongs to a session the start gave up on, so it is
    cancelled and the effort it may have pushed is forgotten. Starts nothing for an
    unpinned start.
    """
    earlier, slot.task = slot.task, None
    if earlier is not None:
        earlier.cancel()
        provider._start_effort_applied = False
    if not configured_model or configured_model == DEFAULT_MODEL:
        return
    handle.served_default_after_pin = True
    # The task owns the start's effort until it gives it back (``_pin_then_effort``),
    # so a start that goes on while the task waits does not push it too.
    provider._start_effort_applied = True
    progress = slot.progress = PinProgress()
    slot.task = asyncio.ensure_future(
        _pin_then_effort(provider, handle, configured_model, progress)
    )
    # Nothing awaits the task once its start has gone on, so its failure is logged here.
    slot.task.add_done_callback(functools.partial(_log_late_failure, progress))
    handle.start_pin_task = slot.task


def _log_late_failure(progress: PinProgress, task: asyncio.Task[EarlyPin]) -> None:
    """Log a failure of an early pin task after its start went on without it."""
    if task.cancelled() or not progress.released.is_set():
        return
    error = task.exception()
    if error is not None:
        logger.warning("A KAS start's early pin failed after the start went on", exc_info=error)


async def _select_known(handle: AcpSessionHandle) -> bool:
    """Wait for *handle*'s ``model`` select, until the start's MCP wait ends at most."""
    if kas_model_select_known(handle):
        return True
    start_wait_end = START_WAIT_END.get()
    if start_wait_end is None:
        return False
    waiters = {
        asyncio.ensure_future(handle.kas_select_seen.wait()),
        asyncio.ensure_future(start_wait_end.wait()),
    }
    try:
        await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for waiter in waiters:
            waiter.cancel()
    return kas_model_select_known(handle)


async def _pin_then_effort(
    provider: AcpProvider,
    handle: AcpSessionHandle,
    configured_model: str,
    progress: PinProgress,
) -> EarlyPin:
    """Apply the pin once the select is known, then the start's effort on the session.

    Between the two it makes the served-default check the MCP wait left to it, when
    the pin did not land: the session then sits on a default the account may not be
    served. A pin that landed leaves nothing to judge. A model or effort write
    sent on the session by anyone else while the pin waited is what the session
    runs, so neither the check nor the effort is sent over it.
    """
    # Only this task's writes wait past the start's deadline (``wait_past_start``).
    START_RELEASE.set(progress.released)
    competing = (MODEL_CONFIG_ID, effort_config_option_id(ACP_BACKEND_KAS))
    try:
        handled = await _select_known(handle)
        before = config_writes(handle, *competing)
        write_ms = (
            await apply_configured_model(handle, configured_model, backend=ACP_BACKEND_KAS)
            if handled
            else None
        )
        # A model or effort write besides the pin's own; another option's is no concern.
        moved = config_writes(handle, *competing) - before > (0 if write_ms is None else 1)
        # Still deferred, so the MCP wait's own check cannot send this switch too.
        if not moved and handle.model in ("", DEFAULT_MODEL):
            refused = handle.model_pin_refused
            # The switch keeps its own deadline: a pin that never landed pushes no
            # effort, so the start must not leave the effort to this task.
            plain = START_RELEASE.set(None)
            try:
                await kas_switch_off_unserved_auto(handle)
            finally:
                START_RELEASE.reset(plain)
            # The switch's own ``set_model`` clears the refusal this pin recorded.
            handle.model_pin_refused = handle.model_pin_refused or refused
    finally:
        handle.served_default_after_pin = False
    if not handled or write_ms is None:
        # Nothing was written, so nothing released the start: it pushes the effort.
        provider._start_effort_applied = False
        return handled, None
    if moved:
        # A later write decides what the session runs; no effort goes over it.
        return True, None
    pin_done = progress.pin_done = time.monotonic()
    # ``_apply_initial_effort`` logs and swallows its own failures.
    await provider._apply_initial_effort(client=handle)
    return True, pin_done


async def finish_early_pin(slot: EarlyPinSlot) -> tuple[bool, float | None]:
    """Wait for the early pin, if one started: ``(handled early, ms the start waited)``.

    ``False`` when no pin started, or its select never came during the MCP wait:
    the start then sends the pin itself. The milliseconds count only the part of
    the pin's write that ran after ``create_session`` returned, the time the pin
    added to the start, and not the effort write that follows it; ``None`` when no
    pin was written. A task whose write is unanswered at the start's deadline
    releases the start and keeps running; the milliseconds then run to the pin's
    own end when its write was answered, else to the release.
    """
    task = slot.task
    if task is None:
        return False, None
    waited = time.monotonic()
    released = asyncio.ensure_future(slot.progress.released.wait())
    try:
        await asyncio.wait({task, released}, return_when=asyncio.FIRST_COMPLETED)
    except asyncio.CancelledError:
        task.cancel()
        raise
    finally:
        released.cancel()
    if not task.done():
        done = slot.progress.pin_done
        end = time.monotonic() if done is None else done
        return True, max(0.0, end - waited) * 1000.0
    handled, pin_done = task.result()
    if not handled:
        return False, None
    return True, None if pin_done is None else max(0.0, pin_done - waited) * 1000.0


async def drop_early_pin(slot: EarlyPinSlot) -> None:
    """Cancel an early pin whose start failed, and wait for it to stop.

    ``asyncio.wait`` re-raises neither the task's cancellation nor its error, so a
    cancel of the start itself still reaches the caller.
    """
    task = slot.task
    if task is None:
        return
    task.cancel()
    await asyncio.wait({task})
    if not task.cancelled():
        task.exception()
