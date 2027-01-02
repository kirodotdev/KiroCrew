"""Which session starts take turns in the start lane, and until when.

A turn no person sent (a worker's, a cron job's, a nudge's) and the route an agent opens a
worker through start work nobody waits on, so their steps take turns
(``kiro_crew.start_lane``). A person's own turn never does.
"""

from __future__ import annotations

import asyncio
import contextvars
from typing import Any
from unittest.mock import MagicMock

import pytest
from chat_test_helpers import _make_state
from turn_harness import Do, TurnContext, TurnScript, run_turn

from kiro_crew import start_lane
from kiro_crew.acp.types import EVENT_COMPLETE, STOP_REASON_END_TURN, AcpEvent
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.dashboard.handlers import session_control as handlers_sc

_DONE = AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN)


def _going() -> bool:
    start = start_lane._START.get()
    return start is not None and start.going


@pytest.mark.asyncio
@pytest.mark.parametrize("person", [False, True])
async def test_a_turn_takes_turns_only_when_no_person_sent_it(person: bool) -> None:
    going: dict[str, bool] = {}

    def setup(ctx: TurnContext) -> None:
        claim = ctx.state.sessions.get_or_create

        async def claimed(*args: Any, **kwargs: Any) -> Any:
            going["session"] = _going()
            return await claim(*args, **kwargs)

        ctx.state.sessions.get_or_create = claimed

    async def answering(_ctx: TurnContext) -> None:
        going["answer"] = _going()

    await run_turn(TurnScript(events=[Do(answering), _DONE], user_row=person, setup=setup))

    # The model's answer is no part of the start: by then the prompt has gone out.
    assert going == {"session": not person, "answer": False}


@pytest.mark.parametrize("refuse", [False, True])
def test_opening_a_worker_session_takes_turns_until_the_reply(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch, refuse: bool
) -> None:
    going: list[bool] = []
    left_running: list[contextvars.Context] = []

    async def create(_state: Any, **_kwargs: Any) -> dict[str, Any]:
        going.append(_going())
        left_running.append(contextvars.copy_context())
        if refuse:
            raise sc.SessionControlError("no", code="refused")
        return {"ok": True, "target": "w1", "title": "worker"}

    monkeypatch.setattr(sc, "create_session", create)
    state = _make_state(tmp_path)
    caller = state.get_or_create_slot("chat-1")
    request = MagicMock()
    request.app = {"state": state}
    request.path = "/api/session-control/create"
    request.method = "POST"
    request.headers = {"X-Session-Key": slot_history_key(caller)}
    request.get = lambda key, default=None: (
        True if key in ("internal_auth", "peer_verified") else default
    )

    async def body() -> dict[str, Any]:
        return {"title": "worker"}

    request.json = body
    response = asyncio.run(handlers_sc.api_session_control_create(request))

    assert response.status == (400 if refuse else 200)
    assert going == [True]
    # The worker's first turn outlives the request and marks a start of its own.
    assert left_running[0].run(_going) is False
