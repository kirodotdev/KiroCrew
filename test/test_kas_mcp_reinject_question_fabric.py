"""A chat loaded again at a turn's start still shows what a server asks in that turn.

The turn's admission opts the session's handle in to questions, and the load puts a new
handle in its place. With the Runtime Fabric on a chat is also loaded again when nobody
changed a server: it leaves its stubs for the loopback front once the daemon is up
(``acp/front_upgrade_fabric.py``). A question refused then would look lost to the person.
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from test_acp_elicitation import _kas_form
from test_kas_mcp_reinject_unchanged_set import _reinject, _session

from kiro_crew.acp.types import (
    EVENT_ELICITATION_REQUEST,
    METHOD_SESSION_CLOSE,
    METHOD_SESSION_LOAD,
)

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


@pytest.mark.parametrize("person", [True, False])
@pytest.mark.asyncio
async def test_a_question_after_the_load_meets_the_turns_own_consumer(monkeypatch, person):
    """A person's turn shows it; a turn with nobody to ask still has it declined."""
    provider, sent, _batch = _session(monkeypatch)
    provider._handle.accepts_elicitation = False
    answer = AsyncMock()
    monkeypatch.setattr(provider._runtime, "send_response", answer)
    if person:
        provider.accepts_elicitation = True  # as the admission of a dashboard turn does
    before = provider._handle

    await _reinject(provider)

    assert sent == [METHOD_SESSION_CLOSE, METHOD_SESSION_LOAD]
    assert provider._handle is not before
    event = await provider._handle._handle_elicitation_request(_kas_form())
    if person:
        assert event is not None and event.kind == EVENT_ELICITATION_REQUEST
        answer.assert_not_awaited()
    else:
        assert event is None
        answer.assert_awaited_once_with(6, {"action": "decline"})
    # The opt-in ends with the turn, on the handle the turn ended with.
    provider.accepts_elicitation = False
    assert provider._handle.accepts_elicitation is False
