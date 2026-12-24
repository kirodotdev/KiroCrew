"""Hold an ``AcpClient`` prompt at Kiro's per-user request limit gate.

``client_turn.send_message`` and ``client_turn.stream_events`` take these decorators. Each
call enters ``request_limit_gate.admitted(self, self.backend)`` before the turn opens and
holds the ticket until the call or the stream ends. A Stop during the wait aborts the
ticket, and then the wrapped function never runs, so no prompt is sent: ``send_message``
returns ``""`` and ``stream_events`` yields one cancelled completion, the event a Stop on
a sent turn ends with. With ``agent.request_limit_gate`` off, or with no gate installed,
``admitted`` admits at once and the wrapped function runs as it does without the gate.
"""

from __future__ import annotations

import functools
from contextlib import aclosing
from typing import TYPE_CHECKING, Any, AsyncIterator, Callable, TypeVar, cast

from kiro_crew.acp import request_limit_gate
from kiro_crew.acp.types import EVENT_COMPLETE, STOP_REASON_CANCELLED, AcpEvent

if TYPE_CHECKING:
    from kiro_crew.acp.client_class import AcpClient

_F = TypeVar("_F", bound=Callable[..., Any])


def gated_send(send: _F) -> _F:
    """Hold *send*'s call at the gate; an aborted wait returns ``""`` and sends nothing."""

    @functools.wraps(send)
    async def gated(self: AcpClient, *args: Any, **kwargs: Any) -> str:
        async with request_limit_gate.admitted(self, self.backend) as ticket:
            if ticket.aborted:
                return ""
            return await send(self, *args, **kwargs)

    return cast(_F, gated)


def gated_stream(stream: _F) -> _F:
    """Hold *stream*'s events at the gate; an aborted wait yields one cancelled completion."""

    @functools.wraps(stream)
    async def gated(self: AcpClient, *args: Any, **kwargs: Any) -> AsyncIterator[AcpEvent]:
        async with request_limit_gate.admitted(self, self.backend) as ticket:
            if ticket.aborted:
                yield AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_CANCELLED)
                return
            # aclosing(): a consumer that closes this stream early closes the turn's own
            # stream first, so its finally runs before the ticket is released.
            async with aclosing(stream(self, *args, **kwargs)) as events:
                async for event in events:
                    yield event

    return cast(_F, gated)


__all__ = ["gated_send", "gated_stream"]
