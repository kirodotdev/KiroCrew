"""A prompt sent on an ``AcpSessionProvider`` itself, and the engine's refusal fallback.

kiro-cli can answer a refused prompt on the next model of its chain and keep the
session on that model (``acp/engine_fallback.py``). That model answers the refused
prompt only, so the session goes back to its own model once the prompt ends
(``llm_helpers.restore_engine_promotion``). An ``AcpProvider`` above this provider
does that for its own prompts and sends through
:meth:`AcpSessionProvider.stream_events`, which sends the prompt and nothing else.
A caller that sends on this provider itself, with no ``AcpProvider`` above it (a
sub-agent run's own session on its parent's runtime), gets the same switch back
from :func:`stream`.

Each function here whose first parameter is ``self`` is an ``AcpSessionProvider``
method: the class binds it by name, so it reads and writes the provider's own
state on the instance, and a patch of the method on the class or on an instance
reaches every caller.

Instance fields written: none.

Instance fields read: none.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import aclosing
from typing import TYPE_CHECKING

from kiro_crew.acp.types import EVENT_COMPLETE

if TYPE_CHECKING:
    from kiro_crew.acp.session_provider import AcpSessionProvider
    from kiro_crew.providers.base import LLMEvent

#: The surface the switch back logs, beside an ``AcpProvider``'s ``provider``.
_SURFACE = "session"


async def stream(
    self: AcpSessionProvider,
    message: str,
    timeout: float | None = None,
    *,
    allow_image: bool = True,
    sign_in_ask: str = "",
    prompt_gate: Callable[[], None] | None = None,
) -> AsyncIterator[LLMEvent]:
    """Send a prompt and yield LLMEvent objects until the turn completes.

    The session goes back to its own model when kiro-cli kept a refused prompt's
    fallback: before the prompt is written (restating its ``[ACTIVE MODEL]`` line
    when that moves the session), as its terminal passes through, before a caller
    that stops reading at it, and when its stream closes, a cancel or an error
    included. A call finds nothing left once one has switched the session back.
    """
    # llm_helpers sits above this layer, so it is imported where it is used.
    from kiro_crew.llm_helpers import restore_engine_promotion, switch_back_before_prompt

    message = await switch_back_before_prompt(self, message, surface=_SURFACE)
    try:
        async with aclosing(
            self.stream_events(
                message,
                timeout,
                allow_image=allow_image,
                sign_in_ask=sign_in_ask,
                prompt_gate=prompt_gate,
            )
        ) as events:
            async for event in events:
                if getattr(event, "kind", None) == EVENT_COMPLETE:
                    await restore_engine_promotion(self, surface=_SURFACE)
                yield event
    finally:
        await restore_engine_promotion(self, surface=_SURFACE)
