"""What a chat's client says about the prompt it runs, read for a steer.

A steer joins a running turn only while the engine still runs a prompt. These two probes
ask the client and answer False whenever it cannot say:
:func:`_engine_has_no_prompt` is True only when the client says no prompt is in flight,
and :func:`_native_turn_running` is True only when it says the engine still owes its
prompt an answer. ``chat_delivery.steer_into_running_turn`` is their caller, and
:func:`hold_until_prompt_in_flight` holds its steer while the turn is still starting.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from kiro_crew.dashboard.prompt_handoff import prompt_has_run
from kiro_crew.shared_crew.admission_entry import admission_pending

#: The delivery module's logger: a failed probe is part of that steer's story.
logger = logging.getLogger("kiro_crew.dashboard.chat_delivery")

#: The longest a steer sent while its turn is still starting waits for the turn's prompt.
STEER_HOLD_SECS = 20.0
#: How often a held steer looks again: no client signals the moment its prompt starts.
STEER_HOLD_POLL_SECS = 0.05


async def hold_until_prompt_in_flight(slot: Any) -> None:
    """Wait while *slot*'s running turn has not put its prompt in flight yet.

    A new chat's turn publishes its client only once its session exists, and every turn
    builds its context before the prompt reaches the engine. A steer read in that window
    finds no prompt and queues, so the person's one intent runs as a second turn.

    The hold starts only while the turn's stream has yielded no event
    (``prompt_handoff.prompt_answered``): once it has, a turn with no prompt in flight has
    had its answer, and nothing would join it. The handoff itself proves nothing, since
    the engine marks the prompt active some awaits later. The hold ends when the prompt is
    in flight, or the turn ends, is stopped or gives way to the next, or after
    :data:`STEER_HOLD_SECS`; the caller then reads the client as before.
    """
    task = getattr(slot, "task", None)
    # Only a real turn task, whose end the hold can see.
    if not isinstance(task, asyncio.Future) or task.done():
        return
    if prompt_has_run(slot) or _admission_pending(slot):
        return
    generation = getattr(slot, "_turn_generation", None)
    stop_generation = getattr(slot, "_stop_generation", 0)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + STEER_HOLD_SECS
    while True:
        client = getattr(slot, "_acp_client", None)
        if client is not None and not _engine_has_no_prompt(client):
            # A shared-session handle reads active before its prompt is written, and
            # takes a steer only once it is (``session_handle_steering``).
            if getattr(getattr(client, "_handle", None), "_prompt_written", None) is not False:
                return
        if (
            task.done()
            or prompt_has_run(slot)
            or _admission_pending(slot)
            or getattr(slot, "task", None) is not task
            or getattr(slot, "_turn_generation", None) != generation
            or getattr(slot, "_stop_generation", 0) != stop_generation
            or loop.time() >= deadline
        ):
            return
        await asyncio.sleep(STEER_HOLD_POLL_SECS)


def _admission_pending(slot: Any) -> bool:
    """True while *slot*'s turn still waits for fair admission: a steer must not join it."""
    return admission_pending(getattr(slot, "key", ""))


def _engine_has_no_prompt(client: Any) -> bool:
    """True only when *client* says plainly that no prompt is in flight.

    Reads ``has_active_turn()``, which every ACP client and session provider
    implements. A client that cannot answer keeps the steer path it had.
    """
    probe = getattr(client, "has_active_turn", None)
    if not callable(probe):
        return False
    try:
        return probe() is False
    except Exception:  # noqa: BLE001 - an unreadable probe keeps the prior behavior
        logger.debug("has_active_turn probe failed", exc_info=True)
        return False


def _native_turn_running(client: Any) -> bool:
    """True only when *client* says the engine still owes its prompt an answer.

    The signal a Stop's cancel reads (``AcpSessionProvider.native_turn_running``),
    so steer and Stop agree on whether a turn runs. A client that cannot answer
    reads False.
    """
    probe = getattr(client, "native_turn_running", None)
    if not callable(probe):
        return False
    try:
        return probe() is True
    except Exception:  # noqa: BLE001 - an unreadable probe reads as not running
        logger.debug("native_turn_running probe failed", exc_info=True)
        return False


def _patrol_turn_running(slot_key: str) -> bool:
    """Whether *slot_key* runs a turn on ``agent.role_models.patrol`` right now.

    Read without importing ``conductor_patrol_model``: until a turn has loaded it, no
    patrol turn can be running, so the steer path adds no import of its own.
    """
    import sys

    patrol = sys.modules.get("kiro_crew.conductor_patrol_model")
    return patrol is not None and patrol.active(slot_key) is not None
