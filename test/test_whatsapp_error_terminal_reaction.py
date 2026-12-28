"""A WhatsApp turn that did not end well ends on the warning-sign reaction.

The dispatcher swaps the hourglass on the person's message for a tick or a
warning sign when the turn ends, reading the renderer's ``failed`` flag. The
ACP layer closes a turn it gave up on with a synthesised ``error: <reason>``
stop (a tool stall, a pipe death), and the driver posts the error notice for
it; the reaction must agree with that notice, as it already does for the bare
``error`` stop.
"""

from __future__ import annotations

import asyncio

import pytest
from test_whatsapp_dispatch import FakeEvent, FakeProvider, _make, _react_msg

from kiro_crew.acp import types_stop
from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK
from kiro_crew.whatsapp.transport_dispatch import (
    REACTION_DONE,
    REACTION_FAILED,
    REACTION_WORKING,
)

_ENDED_WELL = {"", types_stop.STOP_REASON_END_TURN, types_stop.STOP_REASON_CANCELLED}
#: Every stop the ACP layer names that is not a success or a cancel.
_NAMED_NOT_ENDED_WELL = {
    value
    for name, value in vars(types_stop).items()
    if name.startswith("STOP_REASON_") and isinstance(value, str)
} - _ENDED_WELL
#: Those, plus the bare ``error`` and an ``error:`` reason no constant names.
_NOT_ENDED_WELL = sorted(_NAMED_NOT_ENDED_WELL | {"error", "error: process exited"})


def test_the_stop_roster_is_read_from_the_acp_vocabulary() -> None:
    assert _NAMED_NOT_ENDED_WELL


class _StopProvider(FakeProvider):
    def __init__(self, stop_reason: str, reply: str) -> None:
        super().__init__(reply)
        self.stop_reason = stop_reason

    async def stream(self, message: str):
        self.prompts.append(message)
        if self.reply:
            yield FakeEvent(EVENT_TEXT_CHUNK, self.reply)
        done = FakeEvent(EVENT_COMPLETE)
        done.stop_reason = self.stop_reason
        yield done


def _reactions(stop_reason: str, reply: str) -> list[str]:
    d, _client, _sessions, transport = _make(provider=_StopProvider(stop_reason, reply))
    asyncio.run(d.handle_message(_react_msg(d, "do the thing")))
    return [e for _, e in transport.reactions]


@pytest.mark.parametrize("reply", ["partial answer", ""], ids=["after-text", "no-text"])
@pytest.mark.parametrize("stop_reason", _NOT_ENDED_WELL)
def test_a_turn_that_did_not_end_well_draws_the_failure_reaction(
    stop_reason: str, reply: str
) -> None:
    assert _reactions(stop_reason, reply) == [REACTION_WORKING, REACTION_FAILED]


@pytest.mark.parametrize("stop_reason", sorted(_ENDED_WELL))
def test_a_turn_that_ended_well_draws_the_success_reaction(stop_reason: str) -> None:
    assert _reactions(stop_reason, "done") == [REACTION_WORKING, REACTION_DONE]
