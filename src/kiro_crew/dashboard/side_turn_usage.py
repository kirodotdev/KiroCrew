"""The usage row of a Side Chat turn and of a reply-thread turn.

Both run their model through ``stream_and_collect``, which returns only text, so
the finished turn's billing is read back off its provider here and handed to the
token-record writer the main chat and most background turns call once per turn.
That one call writes the row the Spend tab and the Usage page sum, and the turn's
metric samples.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING

from kiro_crew.agent_sdk.capabilities import capabilities_of
from kiro_crew.llm_helpers import provider_last_turn_usage
from kiro_crew.messaging.link import telemetry_channel_of

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import _ChatSlot

logger = logging.getLogger(__name__)


async def persist_side_turn_usage(
    provider: object, session_key: str, slot: _ChatSlot, kiro_agent: str | None, t0: float
) -> None:
    """Write the usage row of the turn that *provider* just finished on *session_key*.

    *session_key* is the turn's own session (``side:<slot>:<gen>`` or
    ``thread:<slot>:<mid>``), so its metric surface is ``side`` or ``thread``
    (a usage reader shows a reply thread on a Bot's own chat under ``bot``). The
    agent is the turn's resolved one (*kiro_agent*, else the *slot*'s), never the
    derived read-only spec its session may run under. *t0* is the
    ``time.monotonic()`` reading taken as the stream began. The trigger is
    ``other``: nothing on the turn tells a person from an app (its start priority
    marks only an owner's direct ask).
    Best-effort: a failure is logged at debug and never reaches the turn. The write
    is shielded, so a Side Chat stop during it still ends the turn and the row lands.
    """
    try:
        # Read off the usage facade at call time, as the webhook row is, so a
        # patch of the writer there reaches this row too.
        from kiro_crew.dashboard.handlers.usage import (
            persist_token_record_async,
            read_context_tokens,
        )

        used, window = read_context_tokens(provider)
        await asyncio.shield(
            persist_token_record_async(
                session_key,
                "",
                provider_last_turn_usage(provider),
                capabilities_of(provider).provider_seam,
                surface=telemetry_channel_of(session_key),
                agent=kiro_agent or slot.agent or "kirocrew",
                context_used=used,
                context_window=window,
                elapsed_ms=int((time.monotonic() - t0) * 1000),
                app=slot._app or "",
                model_source=provider,
                trigger="other",
            )
        )
    except Exception:
        logger.debug("usage row persist failed for %s", session_key, exc_info=True)
