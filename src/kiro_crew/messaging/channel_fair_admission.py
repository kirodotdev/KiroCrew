"""Run a channel turn through Shared Crew fair admission (``shared_crew.turn_gate``).

With admission off :func:`run_admitted` is ``ChannelTurns._run``. A refused
inbound turn tells its sender the Crew is at capacity; a refused wake answers
BUSY, so it retries its durable claim. Callers reach it through
``ChannelTurns._run_admitted`` in :mod:`kiro_crew.messaging.dispatch`.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Callable

from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.messaging.dispatch import (
    Asker,
    RendererSource,
    TurnOutcome,
    Verdict,
    person_window,
)
from kiro_crew.messaging.renderer import Renderer
from kiro_crew.messaging.turn_ceiling import claim_generated_turn
from kiro_crew.metrics.usage_attrs import TRIGGER_MONITOR, set_current_trigger
from kiro_crew.start_priority import StartPriority

if TYPE_CHECKING:  # pragma: no cover - typing only
    from kiro_crew.messaging.dispatch import ChannelTurns

logger = logging.getLogger("kiro_crew.messaging.dispatch")


async def run_admitted(
    turns: "ChannelTurns",
    asker: Asker,
    text: str,
    source: RendererSource,
    **kwargs: Any,
) -> TurnOutcome:
    """Run one turn of *turns* for *asker* behind the fair-admission gate."""
    from kiro_crew.shared_crew.admission import ReasonCode
    from kiro_crew.shared_crew.turn_gate import run_channel_turn

    monitor = kwargs.get("monitor")

    async def _refused(reason: Any) -> TurnOutcome:
        if monitor is not None:
            return turns._outcome(Verdict.BUSY, monitor)
        # A message its sender stopped while it waited is not a capacity refusal.
        if reason is not ReasonCode.CANCELLED_BY_USER:
            await note_capacity_refusal(turns.channel, source, kwargs.get("is_muted"), reason)
        return turns._outcome(Verdict.BUSY, None)

    # A plain nudge carries no monitor but runs inside ``generated_turn``;
    # claimed first, so a wake also uses up the span's one generated turn. The
    # nudge is the span's first admission: a queue drain runs only from a
    # turn's tail (``queue_drain``), so a replayed message follows it.
    generated = claim_generated_turn()

    async def _run() -> TurnOutcome:
        if generated:
            # Declared for who asks what started the turn (the session's idle timeout,
            # the size estimate): admission charges a plain nudge as a person's message.
            set_current_trigger(TRIGGER_MONITOR)
        # The gateway wrote a generated turn's text, so it goes out as context, not
        # as the person's words.
        if runtime_fabric_on():
            # A person's window opens here, admitted: background work is not held while
            # the message waits for its turn at the gate.
            with person_window(getattr(asker, "start_priority", None) is StartPriority.FOREGROUND):
                return await turns._run(asker, text, source, text_injected=generated, **kwargs)
        return await turns._run(asker, text, source, text_injected=generated, **kwargs)

    return await run_channel_turn(
        session_key=asker.session_key,
        text=text,
        automation=monitor is not None,
        run=_run,
        refused=_refused,
        owner=asker.owner,
    )


async def note_capacity_refusal(
    channel: str,
    source: RendererSource,
    is_muted: Callable[[], bool] | None,
    reason: Any,
) -> None:
    """Tell the sender the Crew is at capacity, unless the conversation is muted."""
    if is_muted is not None and is_muted():
        return
    from kiro_crew.shared_crew.turn_gate import capacity_note

    try:
        renderer: Any = source if isinstance(source, Renderer) else await source(False)
        await renderer.on_text_chunk(capacity_note(reason))
        await renderer.on_done()
    except Exception:  # noqa: BLE001 -- the note is best effort
        logger.debug("%s capacity note failed", channel, exc_info=True)
