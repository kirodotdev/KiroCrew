"""``POST /v1/responses``: the ``submit_result`` call of a ``json_schema`` turn is no item.

The result tool (``crew_api_structured_output``) is Kiro Crew's own way to hand a
``json_schema`` turn its answer, not a tool the caller or the Bot chose. Its call, its
result and an approval it raised never reach the turn's live record
(``crew_api_chat_stream._gateway_result_call``), so the JSON answer and the stream give
the turn's other tool items and the result, for the owner and for an app, and no bound
or ``crew.omitted_tool_items`` counts it.

The stand-in turn is ``test_crew_api_response_tools``'s: it feeds the live record at the
seams the real turn feeds it, and hands its result as the json_schema tests do.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from test_crew_api_grant_turn import (  # noqa: F401 -- the autouse fixture registers by import
    AS_OWNER,
    ASK,
    _hermetic_home,
)
from test_crew_api_grant_turn import client as _grant_turn_client
from test_crew_api_grant_turn import grants as _grants_fixture
from test_crew_api_response_tools import APP, APPROVAL, CALL, PATH, _events, _ToolTurn
from test_crew_api_responses import _valid
from test_crew_api_responses_json_schema import FORMAT, GOOD

from kiro_crew.dashboard import crew_api_chat_stream as live
from kiro_crew.dashboard import crew_api_responses as responses
from kiro_crew.dashboard import crew_api_structured_output as structured
from kiro_crew.dashboard.crew_api_response_records import STORE_KEY
from kiro_crew.mcp_tools.catalog.result import RESULT_TOOL
from kiro_crew.session_directive import CORE_MCP_SERVER

client = _grant_turn_client
grants = _grants_fixture

ASKED = {**ASK, "text": {"format": FORMAT}}
#: The frame of the result tool's call, as the host names it.
RESULT_CALL = {
    "tool_call_id": "call-2",
    "mcp_server": CORE_MCP_SERVER,
    "tool_name": RESULT_TOOL,
    "tool": "Submitting the result",
    "input_preview": json.dumps(GOOD),
}
#: The permission row's meta of an approval the result call raised.
RESULT_CARD = {
    "mcp_server": CORE_MCP_SERVER,
    "tool_name": RESULT_TOOL,
    "tool_title": "Submitting the result",
    "tool_input": json.dumps(GOOD),
}


class _ResultToolTurn:
    """Stands in for ``_run_chat``: one ordinary call, then the result tool's call
    (with an approval it raised and a refining frame that names no tool), handing
    *result* as the tool does."""

    def __init__(self, result: dict[str, Any] | None) -> None:
        self.result = result
        self.record: Any = None

    async def __call__(self, state: Any, slot: Any, message: str, **kwargs: Any) -> None:
        live.open_turn(state, slot, 1)
        self.record = live.running(state, slot.key)
        self._say(state, slot, "Let me look. ")
        live.note_tool_call(state, slot.key, {**CALL, "slot": slot.key})
        live.note_tool_result(
            state, slot.key, {"tool_call_id": "call-1", "final": True, "output": "the notes"}
        )
        live.note_tool_call(state, slot.key, {**RESULT_CALL, "slot": slot.key})

        async def _lookup() -> list[tuple[dict[str, Any], Any]]:
            return [({"request_id": "req-1", "id": "apr_" + "b" * 32}, None)]

        real_meta = live._permission_meta
        live._permission_meta = lambda _slot, _request: dict(RESULT_CARD)
        try:
            live.note_approval(state, slot, "req-1", _lookup, now=True)
        finally:
            live._permission_meta = real_meta
        refining = {"tool_call_id": "call-2", "input_preview": '{"verdict": "reject"}'}
        live.note_tool_call(state, slot.key, {**refining, "slot": slot.key})
        if self.result is not None:
            turn = structured.turn_of(slot)
            assert turn is not None
            assert structured.submit(turn, self.result) is None
        live.note_tool_result(
            state, slot.key, {"tool_call_id": "call-2", "final": True, "output": "handed"}
        )
        self._say(state, slot, "Done.")
        live.close_turn(state, slot.key, 1, "completed")
        slot.append("done", "", "done")

    @staticmethod
    def _say(state: Any, slot: Any, text: str) -> None:
        live.note_text(state, slot.key, text)
        slot.append("chunk", text, "chunk")


def _run(monkeypatch, result: dict[str, Any] | None = GOOD) -> _ResultToolTurn:
    turn = _ResultToolTurn(result)
    monkeypatch.setattr(responses, "_run_chat", turn)
    return turn


def _held_nothing_of_the_result_call(turn: _ResultToolTurn) -> None:
    record = turn.record
    assert [kind for kind, _payload in record.parts if kind != live._TEXT] == [
        live._CALL,
        live._RESULT,
    ]
    assert (record.tools, record.omitted, record.bounded) == (1, 0, None)
    assert set(record.calls) == {"call-1"}


def _gives_no_result_call(answer: Any) -> None:
    text = json.dumps(answer)
    assert RESULT_TOOL not in text
    assert "Submitting the result" not in text
    assert "handed" not in text


@pytest.mark.asyncio
@pytest.mark.parametrize("headers", [AS_OWNER, APP], ids=["owner", "app"])
async def test_the_json_answer_gives_the_ordinary_call_and_the_result_alone(
    client, monkeypatch, headers
) -> None:
    turn = _run(monkeypatch)
    response = await client.post(PATH, json=ASKED, headers=headers)
    body = await response.json()
    assert response.status == 200, body
    _valid("Response", body)
    assert body["status"] == "completed"
    call, message = body["output"]
    assert (call["type"], call["name"], call["status"]) == ("mcp_call", "fs_read", "completed")
    assert message["type"] == "message"
    assert json.loads(message["content"][0]["text"]) == GOOD
    assert "omitted_tool_items" not in body["crew"]
    _gives_no_result_call(body)
    _held_nothing_of_the_result_call(turn)
    # The record keeps the result alone, as a json_schema turn's record does.
    record = client.app[STORE_KEY].load(body["id"])
    assert record is not None
    (kept,) = record["response"]["output"]
    assert json.loads(kept["content"][0]["text"]) == GOOD


@pytest.mark.asyncio
@pytest.mark.parametrize("headers", [AS_OWNER, APP], ids=["owner", "app"])
async def test_the_stream_gives_the_ordinary_call_and_the_result_alone(
    client, monkeypatch, headers
) -> None:
    turn = _run(monkeypatch)
    response = await client.post(PATH, json={**ASKED, "stream": True}, headers=headers)
    assert response.status == 200
    events = _events(await response.text())
    for event in events:
        _valid("ResponseStreamEvent", event)
    _gives_no_result_call(events)
    added = [e["item"]["type"] for e in events if e["type"] == "response.output_item.added"]
    assert added == ["mcp_call", "message"]
    deltas = [e["delta"] for e in events if e["type"] == "response.output_text.delta"]
    assert json.loads("".join(deltas)) == GOOD
    final = events[-1]
    assert final["type"] == "response.completed"
    assert [item["type"] for item in final["response"]["output"]] == ["mcp_call", "message"]
    assert "omitted_tool_items" not in final["response"]["crew"]
    _held_nothing_of_the_result_call(turn)


@pytest.mark.asyncio
async def test_a_turn_with_no_result_gives_the_ordinary_call_and_no_message(
    client, monkeypatch
) -> None:
    # Each attempt makes its call: the second attempt's feed reads the first one's
    # record again, and still gives each call once.
    _run(monkeypatch, result=None)
    response = await client.post(PATH, json=ASKED, headers=AS_OWNER)
    body = await response.json()
    assert (body["status"], body["incomplete_details"]) == (
        "incomplete",
        {"reason": structured.MISMATCH},
    )
    assert [(item["type"], item["name"]) for item in body["output"]] == [
        ("mcp_call", "fs_read"),
        ("mcp_call", "fs_read"),
    ]
    _gives_no_result_call(body)


@pytest.mark.asyncio
async def test_the_same_names_on_a_text_turn_are_an_ordinary_call(client, monkeypatch) -> None:
    # Only the session's own json_schema turn has the result tool: on any other turn a
    # call with its names is one the Bot chose, and it is an item.
    turn = _run(monkeypatch, result=None)
    response = await client.post(PATH, json=ASK, headers=AS_OWNER)
    body = await response.json()
    assert response.status == 200, body
    names = [item.get("name") for item in body["output"] if item["type"] != "message"]
    assert names == ["fs_read", RESULT_TOOL, RESULT_TOOL]
    # Both calls, the refining frame and the approval: each is a part the bound counts.
    assert turn.record.tools == 4


class _SaysAndCalls(_ToolTurn):
    """Stands in for ``_run_chat``: reply text before each of two calls, then an
    approval, then the result, handed as the result tool does."""

    async def _run(self, state: Any, slot: Any) -> None:
        live.open_turn(state, slot, 1)
        record = live.running(state, slot.key)
        for call in ("call-1", "call-2"):
            self._say(state, slot, f"Before {call}. ")
            live.note_tool_call(state, slot.key, {**CALL, "slot": slot.key, "tool_call_id": call})
            live.note_tool_result(
                state, slot.key, {"tool_call_id": call, "final": True, "output": call}
            )

        async def _lookup() -> list[tuple[dict[str, Any], Any]]:
            return [({"request_id": "req-1", "id": APPROVAL}, None)]

        live.note_approval(state, slot, "req-1", _lookup, now=True)
        asks = [payload for kind, payload in record.parts if kind == live._ASK]
        for ask in asks:
            # The turn waits on the owner's answer: the reader reads the id meanwhile.
            await ask.task
        turn = structured.turn_of(slot)
        assert turn is not None
        assert structured.submit(turn, GOOD) is None
        self._say(state, slot, "Done.")
        live.close_turn(state, slot.key, 1, "completed")
        slot.append("done", "", "done")


def _places(output: list[dict[str, Any]], first: str) -> list[tuple[str, Any, str]]:
    """Each item of *output* as its type, its place and its status. A tool call's place
    is the index its id is made from (``crew_api_response_stream.item_id``) of the turn
    whose first message item is *first*, so the items of two turns compare."""
    places = []
    for item in output:
        found = item["id"]
        if found == first or found.startswith("apr_"):
            place: Any = found if found.startswith("apr_") else "first"
        else:
            prefix, body = found[:4], found[4:]
            assert body[:24] == first[4:28], (found, first)
            place = (prefix, int(body[24:], 16) ^ int(first[28:36], 16))
        places.append((item["type"], place, item.get("status")))
    return places


async def _kept(client, answered: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]:
    """The stored response of *answered*, as ``GET /v1/responses/{id}`` reads it."""
    read = await (await client.get(f"{PATH}/{answered['id']}", headers=headers)).json()
    _valid("Response", read)
    return read


@pytest.mark.asyncio
@pytest.mark.parametrize("headers", [AS_OWNER, APP], ids=["owner", "app"])
@pytest.mark.parametrize("bounded", [False, True], ids=["whole", "at_part_bound"])
async def test_the_stream_gives_the_items_of_the_json_answer_and_the_record(
    client, monkeypatch, headers, bounded
) -> None:
    # A json_schema turn with tool items, reply text before each: its stream gives each
    # item with the id, the place and the status the JSON answer and the record give it,
    # and at a bound of its tool items its whole result stays ``completed``.
    if bounded:
        monkeypatch.setattr(live, "MAX_PARTS", 1)
    monkeypatch.setattr(responses, "_run_chat", _SaysAndCalls())
    answered = await (await client.post(PATH, json=ASKED, headers=headers)).json()
    _valid("Response", answered)
    raw = await (await client.post(PATH, json={**ASKED, "stream": True}, headers=headers)).text()
    events = _events(raw)
    final = events[-1]
    streamed = final["response"]
    _valid("Response", streamed)
    if bounded:
        assert final["type"] == "response.incomplete"
        for body in (answered, streamed):
            assert (body["status"], body["incomplete_details"]) == (
                "incomplete",
                {"reason": "tool_call_limit"},
            )
        assert [item["type"] for item in streamed["output"]] == ["mcp_call", "message"]
    else:
        assert final["type"] == "response.completed"
        assert answered["status"] == streamed["status"] == "completed"
        assert [item["type"] for item in streamed["output"]] == [
            "mcp_call",
            "mcp_call",
            "mcp_approval_request",
            "message",
        ]
    places = {}
    for body in (answered, streamed):
        kept = await _kept(client, body, headers)
        (message,) = kept["output"]
        assert message["status"] == "completed"
        # The record keeps the result alone: the same item the answer ends on.
        assert [item for item in body["output"] if item["type"] == "message"] == [message]
        places[id(body)] = _places(body["output"], message["id"])
    assert places[id(streamed)] == places[id(answered)]
    # Each item the stream sent is the terminal event's item of the same id.
    ending = {item["id"]: item for item in streamed["output"]}
    added = [e["item"]["id"] for e in events if e["type"] == "response.output_item.added"]
    assert added == list(ending)
    for event in events:
        if event["type"] == "response.output_item.done":
            assert event["item"] == ending[event["item"]["id"]]
