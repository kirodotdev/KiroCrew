"""``POST /v1/responses`` in a chat an app opened: the live answer gives the tool calls
and approvals of the app's own turn only, never those of the owner's turn that the
session's queue starts once the app's turn ends.

The chat harness is ``test_crew_api_chat_conversations``'s; the stand-in turn feeds the
live record (``crew_api_chat_stream``) at the seams the real turn feeds it.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from test_crew_api_chat_conversations import (  # noqa: F401 -- fixtures register by import
    BOT,
    WRITE,
    _base_grants,
    _hermetic_home,
    _open,
    _preview_on,
)
from test_crew_api_chat_conversations import client as _chat_client
from test_crew_api_chat_conversations import grants as _grants_fixture
from test_crew_api_grant_turn import _as_grant

from kiro_crew.dashboard import crew_api_chat_stream as live
from kiro_crew.dashboard import crew_api_responses as responses
from kiro_crew.dashboard.chat_utils import TURN_END_WIRE_CLS

client = _chat_client
grants = _grants_fixture

APP_APPROVAL = "apr_" + "a" * 32
OWNER_APPROVAL = "apr_" + "b" * 32


def _call(call_id: str, tool: str, slot: Any) -> dict[str, Any]:
    return {
        "tool_call_id": call_id,
        "mcp_server": "",
        "tool_name": tool,
        "tool": tool,
        "input_preview": "{}",
        "slot": slot.key,
    }


async def _ask(state: Any, slot: Any, request_id: str, approval_id: str) -> None:
    """An approval of the slot's running turn, whose id is read at once."""

    async def _lookup() -> list[tuple[dict[str, Any], Any]]:
        return [({"request_id": request_id, "id": approval_id}, None)]

    record = live.running(state, slot.key)
    live.note_approval(state, slot, request_id, _lookup, now=True)
    ask = next(p for k, p in record.parts if k == live._ASK and p.request_id == request_id)
    await asyncio.wait_for(ask.task, 30)


class _AppThenOwner:
    """The app's turn (a call, an approval, its reply), its boundary, then the owner's
    queued turn, which takes the session and records a call and an approval of its own
    before the app's answer is read."""

    def __init__(self) -> None:
        self.owners: list[asyncio.Future[Any]] = []

    async def __call__(self, state: Any, slot: Any, message: str, **kwargs: Any) -> None:
        real = live._permission_meta
        live._permission_meta = lambda _slot, request: {"tool_name": request, "tool_input": "{}"}
        try:
            live.open_turn(state, slot, 1)
            live.note_tool_call(state, slot.key, _call("call-app", "app_tool", slot))
            await _ask(state, slot, "app_req", APP_APPROVAL)
            live.note_text(state, slot.key, "Mine.")
            slot.append("chunk", "Mine.", "chunk")
            live.close_turn(state, slot.key, 1, "completed")
            slot.append(TURN_END_WIRE_CLS, "", TURN_END_WIRE_CLS)
            owners = asyncio.ensure_future(asyncio.Event().wait())
            self.owners.append(owners)
            slot.task = owners
            live.open_turn(state, slot, 2)
            live.note_tool_call(state, slot.key, _call("call-owner", "owner_tool", slot))
            await _ask(state, slot, "owner_req", OWNER_APPROVAL)
        finally:
            live._permission_meta = real


def _events(raw: str) -> list[dict[str, Any]]:
    return [json.loads(line[6:]) for line in raw.splitlines() if line.startswith("data: ")]


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True], ids=["json", "stream"])
async def test_the_owners_next_turn_tools_never_reach_the_apps_answer(
    client, monkeypatch, stream
) -> None:
    _r, opened = await _open(client, {"title": "Work"})
    turn = _AppThenOwner()
    monkeypatch.setattr(responses, "_run_chat", turn)
    try:
        response = await asyncio.wait_for(
            client.post(
                "/v1/responses",
                json={"model": BOT, "input": "hi", "conversation": opened["id"], "stream": stream},
                headers=_as_grant(scopes=WRITE),
            ),
            30,
        )
        raw = await response.text()
        assert response.status == 200, raw
        output = _events(raw)[-1]["response"]["output"] if stream else json.loads(raw)["output"]
        calls = [i["name"] for i in output if i["type"] == "mcp_call"]
        asks = [i["id"] for i in output if i["type"] == "mcp_approval_request"]
        assert (calls, asks) == (["app_tool"], [APP_APPROVAL])
        if stream:
            assert "owner_tool" not in raw and OWNER_APPROVAL not in raw
        (owners,) = turn.owners
        assert not owners.done()
    finally:
        for owners in turn.owners:
            owners.cancel()
        await asyncio.gather(*turn.owners, return_exceptions=True)
