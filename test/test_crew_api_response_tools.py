"""``POST /v1/responses``: a turn's tool calls and approvals in its output, as JSON and
as a stream, read back, and in its conversation's items.

The turn is a stand-in for ``_run_chat`` that feeds the turn's live record
(``crew_api_chat_stream``) at the seams the real turn feeds it, and writes the same
reply text as ``chunk`` rows, as the real turn does. The route harness is
``test_crew_api_grant_turn``'s, so the owner and an app credential both run turns.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from test_crew_api_grant_turn import (  # noqa: F401 -- the autouse fixture registers by import
    AS_OWNER,
    ASK,
    CHAT,
    _as_grant,
    _hermetic_home,
)
from test_crew_api_grant_turn import client as _grant_turn_client
from test_crew_api_grant_turn import grants as _grants_fixture
from test_crew_api_responses import _valid

from kiro_crew.dashboard import crew_api_chat_stream as live
from kiro_crew.dashboard.crew_api_response_records import STORE_KEY

client = _grant_turn_client
grants = _grants_fixture

PATH = "/v1/responses"
#: What an app is given as the name of a tool the engine did not name.
INTERNAL_TOOL = "internal tool"
APPROVAL = "apr_" + "a" * 32
APP = _as_grant(scopes=f"{CHAT} conversations:read")
CALL = {
    "tool_call_id": "call-1",
    "mcp_server": "",
    "tool_name": "fs_read",
    "tool": "Reading notes.md",
    "input_preview": '{"path": "notes.md"}',
}


#: The permission row's meta an approval card drew, unless a test gives its own.
_CARD = {"tool_title": "Write notes.md", "tool_input": '{"path": "notes.md"}'}
_REAL_META = live._permission_meta


class _ToolTurn:
    """Stands in for ``_run_chat``: one reply around one tool call, then an approval."""

    def __init__(self, *, approval: bool = False, result: bool = True) -> None:
        self.approval = approval
        self.result = result

    async def __call__(self, state: Any, slot: Any, message: str, **kwargs: Any) -> None:
        if live._permission_meta is _REAL_META:
            # No card row in a stub turn: the meta a card would have drawn.
            live._permission_meta = lambda _slot, _request: dict(_CARD)
            try:
                return await self._run(state, slot)
            finally:
                live._permission_meta = _REAL_META
        return await self._run(state, slot)

    async def _run(self, state: Any, slot: Any) -> None:
        live.open_turn(state, slot, 1)
        self._say(state, slot, "Let me look. ")
        live.note_tool_call(state, slot.key, {**CALL, "slot": slot.key})
        if self.result:
            live.note_tool_result(
                state, slot.key, {"tool_call_id": "call-1", "final": True, "output": "the notes"}
            )
        if self.approval:
            record = live.running(state, slot.key)

            async def _lookup() -> list[tuple[dict[str, Any], Any]]:
                return [({"request_id": "req-1", "id": APPROVAL}, None)]

            live.note_approval(state, slot, "req-1", _lookup, now=True)
            ask = next(payload for kind, payload in record.parts if kind == live._ASK)
            # The turn waits on the owner's answer: the reader reads the id meanwhile.
            await ask.task
        self._say(state, slot, "Found it.")
        live.close_turn(state, slot.key, 1, "completed")
        slot.append("done", "", "done")

    @staticmethod
    def _say(state: Any, slot: Any, text: str) -> None:
        live.note_text(state, slot.key, text)
        slot.append("chunk", text, "chunk")


def _events(raw: str) -> list[dict[str, Any]]:
    return [
        json.loads(line[len("data: ") :]) for line in raw.splitlines() if line.startswith("data: ")
    ]


async def _turn(client, monkeypatch, headers: dict[str, str], body: dict[str, Any], **kw: Any):
    from kiro_crew.dashboard import crew_api_responses as responses

    monkeypatch.setattr(responses, "_run_chat", _ToolTurn(**kw))
    return await client.post(PATH, json=body, headers=headers)


@pytest.mark.asyncio
async def test_the_owner_gets_the_reply_split_around_the_tool_call(client, monkeypatch) -> None:
    response = await _turn(client, monkeypatch, AS_OWNER, ASK)
    body = await response.json()
    assert response.status == 200, body
    _valid("Response", body)
    first, call, last = body["output"]
    assert (first["type"], first["content"][0]["text"]) == ("message", "Let me look. ")
    assert call == {
        "type": "mcp_call",
        "id": call["id"],
        "status": "completed",
        "server_label": "builtin",
        "name": "fs_read",
        "arguments": '{"path": "notes.md"}',
        "output": "the notes",
        "error": None,
    }
    assert (last["type"], last["content"][0]["text"]) == ("message", "Found it.")
    assert len({first["id"], call["id"], last["id"]}) == 3


@pytest.mark.asyncio
async def test_an_app_gets_the_engines_tool_name_and_no_arguments_or_output(
    client, monkeypatch
) -> None:
    response = await _turn(client, monkeypatch, APP, ASK)
    body = await response.json()
    assert response.status == 200, body
    call = body["output"][1]
    assert (call["name"], call["arguments"], call["output"]) == ("fs_read", "", None)
    assert "Reading notes.md" not in json.dumps(body)
    assert "the notes" not in json.dumps(body)


@pytest.mark.asyncio
async def test_an_app_gets_internal_tool_for_a_call_the_engine_did_not_name(
    client, monkeypatch
) -> None:
    monkeypatch.setitem(CALL, "tool_name", "")
    response = await _turn(client, monkeypatch, APP, ASK)
    body = await response.json()
    assert body["output"][1]["name"] == INTERNAL_TOOL
    assert "Reading notes.md" not in json.dumps(body)


@pytest.mark.asyncio
async def test_the_stream_sends_the_call_between_two_message_items(client, monkeypatch) -> None:
    response = await _turn(client, monkeypatch, AS_OWNER, {**ASK, "stream": True})
    assert response.status == 200
    events = _events(await response.text())
    for event in events:
        _valid("ResponseStreamEvent", event)
    assert [e["sequence_number"] for e in events] == list(range(len(events)))
    shape = [
        (e["type"], e.get("output_index"))
        for e in events
        if e["type"] not in ("response.output_text.delta",)
    ]
    assert shape == [
        ("response.created", None),
        ("response.in_progress", None),
        ("response.output_item.added", 0),
        ("response.content_part.added", 0),
        ("response.output_text.done", 0),
        ("response.content_part.done", 0),
        ("response.output_item.done", 0),
        ("response.output_item.added", 1),
        ("response.mcp_call.in_progress", 1),
        ("response.mcp_call.completed", 1),
        ("response.output_item.done", 1),
        ("response.output_item.added", 2),
        ("response.content_part.added", 2),
        ("response.output_text.done", 2),
        ("response.content_part.done", 2),
        ("response.output_item.done", 2),
        ("response.completed", None),
    ]
    added = next(
        e["item"]
        for e in events
        if e["type"] == "response.output_item.added" and e["output_index"] == 1
    )
    assert (added["type"], added["status"], added["output"]) == ("mcp_call", "in_progress", None)
    final = events[-1]["response"]
    assert [item["type"] for item in final["output"]] == ["message", "mcp_call", "message"]


@pytest.mark.asyncio
async def test_a_call_with_no_result_ends_incomplete_with_the_turn(client, monkeypatch) -> None:
    response = await _turn(client, monkeypatch, AS_OWNER, {**ASK, "stream": True}, result=False)
    events = _events(await response.text())
    types = [e["type"] for e in events]
    assert "response.mcp_call.completed" not in types
    done = [e for e in events if e["type"] == "response.output_item.done"]
    assert [d["item"]["status"] for d in done if d["item"]["type"] == "mcp_call"] == ["incomplete"]
    assert events[-1]["response"]["output"][1]["status"] == "incomplete"


@pytest.mark.asyncio
@pytest.mark.parametrize("headers", [AS_OWNER, APP], ids=["owner", "app"])
async def test_an_approval_is_its_own_item_with_its_id(client, monkeypatch, headers) -> None:
    response = await _turn(client, monkeypatch, headers, ASK, approval=True)
    body = await response.json()
    kinds = [item["type"] for item in body["output"]]
    assert kinds == ["message", "mcp_call", "mcp_approval_request", "message"]
    ask = body["output"][2]
    if headers is AS_OWNER:
        assert ask == {
            "type": "mcp_approval_request",
            "id": APPROVAL,
            "server_label": "builtin",
            "name": "Write notes.md",
            "arguments": '{"path": "notes.md"}',
        }
    else:
        assert (ask["id"], ask["name"], ask["arguments"]) == (APPROVAL, INTERNAL_TOOL, "")


@pytest.mark.asyncio
async def test_an_app_gets_the_engines_name_of_the_tool_an_approval_asks_for(
    client, monkeypatch
) -> None:
    monkeypatch.setattr(live, "_permission_meta", lambda _slot, _request: {"tool_name": "fs_write"})
    response = await _turn(client, monkeypatch, APP, ASK, approval=True)
    body = await response.json()
    assert body["output"][2]["name"] == "fs_write"


@pytest.mark.asyncio
async def test_an_app_keeps_the_tool_name_after_the_approvals_row_is_gone(
    client, monkeypatch
) -> None:
    # The card's row is read once, at registration; it can be gone by the time the
    # answer is built (the owner answered the approval first).
    rows = iter([{"tool_name": "fs_write"}])
    monkeypatch.setattr(live, "_permission_meta", lambda _slot, _request: next(rows, None))
    response = await _turn(client, monkeypatch, APP, ASK, approval=True)
    body = await response.json()
    assert body["output"][2]["name"] == "fs_write"


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True], ids=["json", "stream"])
async def test_a_kept_turn_reads_back_with_its_calls_and_the_same_events(
    client, monkeypatch, stream
) -> None:
    response = await _turn(client, monkeypatch, AS_OWNER, {**ASK, "stream": stream}, approval=True)
    raw = await response.text()
    sent = _events(raw) if stream else None
    answered = sent[-1]["response"] if sent else json.loads(raw)
    read = await client.get(f"{PATH}/{answered['id']}", headers=AS_OWNER)
    assert await read.json() == answered
    replay = await client.get(f"{PATH}/{answered['id']}?stream=true", headers=AS_OWNER)
    replayed = _events(await replay.text())
    assert replayed[-1]["response"] == answered
    if sent is not None:
        assert replayed == sent


@pytest.mark.asyncio
@pytest.mark.parametrize("headers", [AS_OWNER, APP], ids=["owner", "app"])
async def test_the_conversation_lists_the_turns_calls_in_order(
    client, monkeypatch, headers
) -> None:
    response = await _turn(client, monkeypatch, headers, ASK, approval=True)
    body = await response.json()
    conversation = body["conversation"]["id"]
    listed = await client.get(f"/v1/conversations/{conversation}/items?order=asc", headers=headers)
    page = await listed.json()
    assert listed.status == 200, page
    assert [item["type"] for item in page["data"]] == [
        "message",
        "message",
        "mcp_call",
        "mcp_approval_request",
        "message",
    ]
    assert page["data"][1:] == body["output"]


@pytest.mark.asyncio
async def test_the_next_turn_is_given_the_reply_and_not_the_tool_output(
    client, monkeypatch
) -> None:
    response = await _turn(client, monkeypatch, AS_OWNER, ASK)
    first = await response.json()
    seen: list[str] = []

    async def _next(state: Any, slot: Any, message: str, **kwargs: Any) -> None:
        seen.append(message)
        slot.append("chunk", "ok", "chunk")
        slot.append("done", "", "done")

    from kiro_crew.dashboard import crew_api_responses as responses

    monkeypatch.setattr(responses, "_run_chat", _next)
    again = await client.post(
        PATH, json={**ASK, "previous_response_id": first["id"]}, headers=AS_OWNER
    )
    assert again.status == 200, await again.text()
    (prompt,) = seen
    assert "Let me look." in prompt and "Found it." in prompt
    assert "the notes" not in prompt


@pytest.mark.asyncio
async def test_a_turn_with_no_record_is_read_from_its_rows_as_before(client) -> None:
    response = await client.post(PATH, json=ASK, headers=AS_OWNER)
    body = await response.json()
    (item,) = body["output"]
    assert item["content"][0]["text"] == "Done."


@pytest.mark.asyncio
async def test_a_record_with_no_marks_still_reads(client) -> None:
    response = await client.post(PATH, json={**ASK, "stream": True}, headers=AS_OWNER)
    answered = _events(await response.text())[-1]["response"]
    replay = await client.get(f"{PATH}/{answered['id']}?stream=true", headers=AS_OWNER)
    assert _events(await replay.text())[-1]["response"] == answered


class _ScriptTurn:
    """Stands in for ``_run_chat``: feeds the live record one step at a time.

    A step is ``("text", str)``, ``("back", str)``, ``("cut",)``, ``("drop",)`` or
    ``("call", output)``."""

    def __init__(self, *steps: tuple[Any, ...]) -> None:
        self.steps = steps

    async def __call__(self, state: Any, slot: Any, message: str, **kwargs: Any) -> None:
        live.open_turn(state, slot, 1)
        for n, step in enumerate(self.steps):
            if step[0] == "text":
                _ToolTurn._say(state, slot, step[1])
            elif step[0] == "cut":
                live.cut(state, slot.key)
            elif step[0] == "drop":
                live.drop(state, slot.key)
            elif step[0] == "back":
                live.note_given_back(state, slot.key, step[1])
            else:
                call = {**CALL, "tool_call_id": f"call-{n}", "slot": slot.key}
                live.note_tool_call(state, slot.key, call)
                live.note_tool_result(
                    state, slot.key, {"tool_call_id": f"call-{n}", "final": True, "output": step[1]}
                )
        live.close_turn(state, slot.key, 1, "completed")
        slot.append("done", "", "done")


def _texts(output: list[dict[str, Any]]) -> list[str]:
    return [i["content"][0]["text"] for i in output if i["type"] == "message"]


async def _scripted(client, monkeypatch, *steps: tuple[Any, ...], stream: bool = False):
    from kiro_crew.dashboard import crew_api_responses as responses

    monkeypatch.setattr(responses, "_run_chat", _ScriptTurn(*steps))
    response = await client.post(PATH, json={**ASK, "stream": stream}, headers=AS_OWNER)
    if stream:
        return _events(await response.text())
    return await response.json()


@pytest.mark.asyncio
async def test_text_the_engine_withdrew_is_not_in_the_answer(client, monkeypatch) -> None:
    steps = (("text", "I cannot help."), ("drop",), ("text", "Here it is."))
    body = await _scripted(client, monkeypatch, *steps)
    assert _texts(body["output"]) == ["Here it is."]
    events = await _scripted(client, monkeypatch, *steps, stream=True)
    final = events[-1]["response"]
    assert _texts(final["output"]) == ["Here it is."]
    withdrawn = [
        e["item"]
        for e in events
        if e["type"] == "response.output_item.done" and e["item"]["type"] == "message"
    ][0]
    assert withdrawn["status"] == "incomplete"
    assert withdrawn["id"] not in {i["id"] for i in final["output"]}
    replay = await client.get(f"{PATH}/{final['id']}?stream=true", headers=AS_OWNER)
    assert _events(await replay.text()) == events


@pytest.mark.asyncio
async def test_a_cut_starts_a_new_message_item(client, monkeypatch) -> None:
    steps = (("text", "One."), ("cut",), ("text", "Two."))
    body = await _scripted(client, monkeypatch, *steps)
    assert _texts(body["output"]) == ["One.", "Two."]
    events = await _scripted(client, monkeypatch, *steps, stream=True)
    assert _texts(events[-1]["response"]["output"]) == ["One.", "Two."]


@pytest.mark.asyncio
async def test_the_reply_is_whole_when_the_calls_pass_the_records_bound(
    client, monkeypatch
) -> None:
    monkeypatch.setattr(live, "MAX_TEXT_CHARS", 200)
    body = await _scripted(client, monkeypatch, ("call", "x" * 500), ("text", "y" * 300))
    assert _texts(body["output"]) == ["y" * 300]


@pytest.mark.asyncio
async def test_call_texts_past_the_turns_budget_are_cut(client, monkeypatch) -> None:
    from kiro_crew.dashboard import crew_api_response_feed as feed

    monkeypatch.setattr(feed, "TOOL_TEXT_MAX", 40)
    body = await _scripted(client, monkeypatch, ("call", "z" * 100), ("text", "done"))
    call = body["output"][0]
    assert call["output"].endswith(feed.CUT_MARK)
    assert len(call["arguments"]) + len(call["output"]) - len(feed.CUT_MARK) == 40
    read = await client.get(f"{PATH}/{body['id']}", headers=AS_OWNER)
    assert (await read.json())["output"] == body["output"]


@pytest.mark.asyncio
async def test_a_turn_with_no_call_keeps_the_record_shape_an_older_build_reads(
    client,
) -> None:
    response = await client.post(PATH, json={**ASK, "stream": True}, headers=AS_OWNER)
    answered = _events(await response.text())[-1]["response"]
    path = client.app[STORE_KEY].directory / f"{answered['id']}.json"
    stream = json.loads(path.read_text(encoding="utf-8"))["stream"]
    assert set(stream) == {"deltas", "item_id", "error"}


async def _both_and_replay(client, monkeypatch, *steps: tuple[Any, ...]):
    """The JSON answer's output, and the stream's final output after checking that the
    stream read back is the stream sent."""
    body = await _scripted(client, monkeypatch, *steps)
    events = await _scripted(client, monkeypatch, *steps, stream=True)
    replay = await client.get(
        f"{PATH}/{events[-1]['response']['id']}?stream=true", headers=AS_OWNER
    )
    assert _events(await replay.text()) == events
    return body["output"], events[-1]["response"]["output"]


@pytest.mark.asyncio
async def test_a_withdrawn_segment_takes_its_text_before_a_call_with_it(
    client, monkeypatch
) -> None:
    steps = (("text", "a"), ("call", "out"), ("text", "b"), ("drop",), ("text", "c"))
    for output in await _both_and_replay(client, monkeypatch, *steps):
        assert [i["type"] for i in output] == ["mcp_call", "message"]
        assert _texts(output) == ["c"]


@pytest.mark.asyncio
async def test_text_given_back_after_a_cut_stays_with_its_segment(client, monkeypatch) -> None:
    steps = (("text", "a"), ("cut",), ("back", "b"), ("text", "c"), ("drop",), ("text", "d"))
    for output in await _both_and_replay(client, monkeypatch, *steps):
        assert _texts(output) == ["ab", "d"]


@pytest.mark.asyncio
async def test_a_reply_that_ends_on_a_cut_keeps_the_old_record_shape(client, monkeypatch) -> None:
    events = await _scripted(client, monkeypatch, ("text", "Done."), ("cut",), stream=True)
    answered = events[-1]["response"]
    path = client.app[STORE_KEY].directory / f"{answered['id']}.json"
    stream = json.loads(path.read_text(encoding="utf-8"))["stream"]
    assert set(stream) == {"deltas", "item_id", "error"}
    replay = await client.get(f"{PATH}/{answered['id']}?stream=true", headers=AS_OWNER)
    assert _events(await replay.text()) == events


@pytest.mark.asyncio
async def test_a_call_whose_result_passes_the_records_bound_still_ends_completed(
    client, monkeypatch
) -> None:
    monkeypatch.setattr(live, "MAX_TEXT_CHARS", 200)
    body = await _scripted(client, monkeypatch, ("call", "x" * 500), ("text", "after"))
    call = body["output"][0]
    assert (call["status"], call["output"]) == ("completed", "[cut]")
    assert _texts(body["output"]) == ["after"]


class _TwoTurns:
    """Stands in for ``_run_chat``: a turn with a call, then a second turn of the same
    cycle (a sub-agent's synthesis) with a call of the same engine id, then ``done``."""

    async def __call__(self, state: Any, slot: Any, message: str, **kwargs: Any) -> None:
        for turn, words in ((1, "first"), (2, "second")):
            live.open_turn(state, slot, turn)
            live.note_tool_call(state, slot.key, {**CALL, "slot": slot.key})
            live.note_tool_result(
                state, slot.key, {"tool_call_id": "call-1", "final": True, "output": words}
            )
            _ToolTurn._say(state, slot, words)
            live.close_turn(state, slot.key, turn, "completed")
        slot.append("done", "", "done")


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True], ids=["json", "stream"])
async def test_a_later_turn_of_the_same_cycle_is_in_the_answer(client, monkeypatch, stream) -> None:
    from kiro_crew.dashboard import crew_api_responses as responses

    monkeypatch.setattr(responses, "_run_chat", _TwoTurns())
    response = await client.post(PATH, json={**ASK, "stream": stream}, headers=AS_OWNER)
    raw = await response.text()
    output = _events(raw)[-1]["response"]["output"] if stream else json.loads(raw)["output"]
    assert [i["type"] for i in output] == ["mcp_call", "message", "mcp_call", "message"]
    assert _texts(output) == ["first", "second"]
    assert [i["output"] for i in output if i["type"] == "mcp_call"] == ["first", "second"]


class _AskPastBound:
    """Stands in for ``_run_chat``: a large call, then an approval past the record's bound."""

    async def __call__(self, state: Any, slot: Any, message: str, **kwargs: Any) -> None:
        live.open_turn(state, slot, 1)
        live.note_tool_call(state, slot.key, {**CALL, "slot": slot.key, "input_preview": "x" * 500})

        async def _lookup() -> list[tuple[dict[str, Any], Any]]:
            return [({"request_id": "req-1", "id": APPROVAL}, None)]

        live.note_approval(state, slot, "req-1", _lookup, now=True)
        record = live.watched(state, slot.key)[0]
        ask = next(payload for kind, payload in record.parts if kind == live._ASK)
        await ask.task
        _ToolTurn._say(state, slot, "after")
        live.close_turn(state, slot.key, 1, "completed")
        slot.append("done", "", "done")


@pytest.mark.asyncio
async def test_an_approval_past_the_records_bound_keeps_its_item(client, monkeypatch) -> None:
    from kiro_crew.dashboard import crew_api_responses as responses

    monkeypatch.setattr(live, "MAX_TEXT_CHARS", 600)
    meta = {"tool_name": "fs_write", "tool_input": "y" * 500}
    monkeypatch.setattr(live, "_permission_meta", lambda _slot, _request: meta)
    monkeypatch.setattr(responses, "_run_chat", _AskPastBound())
    body = await (await client.post(PATH, json=ASK, headers=AS_OWNER)).json()
    ask = next(i for i in body["output"] if i["type"] == "mcp_approval_request")
    assert (ask["id"], ask["arguments"]) == (APPROVAL, "")
    assert _texts(body["output"]) == ["after"]


def test_no_two_places_of_a_turn_share_an_item_id() -> None:
    from kiro_crew.dashboard.crew_api_response_stream import item_id

    first = "msg_" + "a" * 24 + "00000001"
    ids = [item_id(first, i) for i in range(64)] + [item_id(first, i, "mcp_") for i in range(64)]
    assert ids[0] == first
    assert len(set(ids)) == len(ids)
    assert all(len(i) == 36 for i in ids)


class _FastAnswer:
    """Stands in for ``_run_chat``: the turn ends while its approval's id is still read."""

    def __init__(self) -> None:
        self.release = asyncio.Event()

    async def __call__(self, state: Any, slot: Any, message: str, **kwargs: Any) -> None:
        live.open_turn(state, slot, 1)
        release = self.release

        async def _lookup() -> list[tuple[dict[str, Any], Any]]:
            await release.wait()
            return [({"request_id": "req-1", "id": APPROVAL}, None)]

        record = live.watched(state, slot.key)[0]
        ask = live._Ask(
            record=record,
            request_id="req-1",
            server_label="builtin",
            name="Write",
            arguments="",
            lookup=_lookup,
        )
        live._add(state, slot.key, live._ASK, payload=ask, size=1)
        ask.start()
        _ToolTurn._say(state, slot, "done")
        live.close_turn(state, slot.key, 1, "completed")
        slot.append("done", "", "done")
        # After the route's loop has read the record: the id comes only from the wait
        # past the loop, which lasts up to the route's wake.
        later = 0.05  # flake-ok: the order under test; the route waits for the read
        asyncio.get_running_loop().call_later(later, release.set)


@pytest.mark.asyncio
async def test_an_approval_whose_id_is_read_after_the_turn_ended_keeps_its_item(
    client, monkeypatch
) -> None:
    from kiro_crew.dashboard import crew_api_responses as responses

    monkeypatch.setattr(responses, "_run_chat", _FastAnswer())
    body = await (await client.post(PATH, json=ASK, headers=AS_OWNER)).json()
    assert [i["type"] for i in body["output"]] == ["mcp_approval_request", "message"]
    assert body["output"][0]["id"] == APPROVAL


class _CallPastBound:
    """Stands in for ``_run_chat``: a large call, then a second call past the bound."""

    async def __call__(self, state: Any, slot: Any, message: str, **kwargs: Any) -> None:
        live.open_turn(state, slot, 1)
        for call, text in (("call-1", "x" * 500), ("call-2", "y" * 500)):
            live.note_tool_call(
                state,
                slot.key,
                {**CALL, "slot": slot.key, "tool_call_id": call, "input_preview": text},
            )
            live.note_tool_result(
                state, slot.key, {"tool_call_id": call, "final": True, "output": "ok"}
            )
        _ToolTurn._say(state, slot, "after")
        live.close_turn(state, slot.key, 1, "completed")
        slot.append("done", "", "done")


@pytest.mark.asyncio
async def test_a_call_past_the_records_bound_keeps_its_item(client, monkeypatch) -> None:
    from kiro_crew.dashboard import crew_api_responses as responses

    monkeypatch.setattr(live, "MAX_TEXT_CHARS", 600)
    monkeypatch.setattr(responses, "_run_chat", _CallPastBound())
    body = await (await client.post(PATH, json=ASK, headers=AS_OWNER)).json()
    calls = [i for i in body["output"] if i["type"] == "mcp_call"]
    assert [c["status"] for c in calls] == ["completed", "completed"]
    assert calls[1]["arguments"] == "[cut]"
    assert _texts(body["output"]) == ["after"]


def _base_build_reads(raw: dict[str, Any]) -> bool:
    """The shape a build without tool items accepts: at most one output item, a
    ``message``, and no stream or one without marks."""
    output = raw["response"]["output"]
    stream = raw["stream"]
    return (
        len(output) <= 1
        and all(i["type"] == "message" for i in output)
        and (stream is None or set(stream) == {"deltas", "item_id", "error"})
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True], ids=["json", "stream"])
async def test_a_tool_turns_record_file_is_one_an_older_build_reads(
    client, monkeypatch, stream
) -> None:
    store = client.app[STORE_KEY]
    response = await _turn(client, monkeypatch, AS_OWNER, {**ASK, "stream": stream})
    raw = await response.text()
    answered = _events(raw)[-1]["response"] if stream else json.loads(raw)
    path = store.directory / f"{answered['id']}.json"
    assert _base_build_reads(json.loads(path.read_text(encoding="utf-8")))
    side = store.directory / f"{answered['id']}.tools"
    # An older build never opens the side file: without it the turn reads its reply.
    hidden = side.rename(side.with_name("hidden"))
    plain = await (await client.get(f"{PATH}/{answered['id']}", headers=AS_OWNER)).json()
    assert [i["type"] for i in plain["output"]] == ["message"]
    assert _texts(plain["output"]) == ["Let me look. Found it."]
    # Back again (the next upgrade), the turn reads whole, with its stream.
    hidden.rename(side)
    whole = await (await client.get(f"{PATH}/{answered['id']}", headers=AS_OWNER)).json()
    assert whole["output"] == answered["output"]
    if stream:
        replay = await client.get(f"{PATH}/{answered['id']}?stream=true", headers=AS_OWNER)
        assert _events(await replay.text()) == _events(raw)


@pytest.mark.asyncio
async def test_a_damaged_side_file_is_set_aside_and_the_reply_still_reads(
    client, monkeypatch
) -> None:
    store = client.app[STORE_KEY]
    body = await (await _turn(client, monkeypatch, AS_OWNER, ASK)).json()
    side = store.directory / f"{body['id']}.tools"
    side.write_text('{"output": [], "stream": null}\n', encoding="utf-8")
    read = await client.get(f"{PATH}/{body['id']}", headers=AS_OWNER)
    assert read.status == 200
    assert _texts((await read.json())["output"]) == ["".join(_texts(body["output"]))]
    assert not side.exists()
    assert list(store.directory.glob(f"{body['id']}.tools.damaged-*"))


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True], ids=["json", "stream"])
async def test_a_reply_cut_in_two_keeps_a_record_file_an_older_build_reads(
    client, monkeypatch, stream
) -> None:
    store = client.app[STORE_KEY]
    steps = (("text", "One."), ("cut",), ("text", "Two."))
    if stream:
        answered = (await _scripted(client, monkeypatch, *steps, stream=True))[-1]["response"]
    else:
        answered = await _scripted(client, monkeypatch, *steps)
    path = store.directory / f"{answered['id']}.json"
    assert _base_build_reads(json.loads(path.read_text(encoding="utf-8")))
    read = await (await client.get(f"{PATH}/{answered['id']}", headers=AS_OWNER)).json()
    assert _texts(read["output"]) == ["One.", "Two."]


class _QuickAnswer:
    """Stands in for ``_run_chat``: the owner answers the approval in the step after
    its card registered, before the route's reader reaches it, and no chat event
    stream read the request meanwhile."""

    async def __call__(self, state: Any, slot: Any, message: str, **kwargs: Any) -> None:
        live.open_turn(state, slot, 1)
        waiting = [True]

        async def _lookup() -> list[tuple[dict[str, Any], Any]]:
            # Only a request still waiting is listed.
            return [({"request_id": "req-1", "id": APPROVAL}, None)] if waiting[0] else []

        live.note_approval(state, slot, "req-1", _lookup)
        await asyncio.sleep(0)
        waiting[0] = False
        _ToolTurn._say(state, slot, "done")
        live.close_turn(state, slot.key, 1, "completed")
        slot.append("done", "", "done")


@pytest.mark.asyncio
async def test_an_approval_the_owner_answers_at_once_keeps_its_item(client, monkeypatch) -> None:
    from kiro_crew.dashboard import crew_api_responses as responses

    monkeypatch.setattr(live, "_permission_meta", lambda _slot, _request: dict(_CARD))
    monkeypatch.setattr(responses, "_run_chat", _QuickAnswer())
    body = await (await client.post(PATH, json=ASK, headers=AS_OWNER)).json()
    assert [i["type"] for i in body["output"]] == ["mcp_approval_request", "message"]
    assert body["output"][0]["id"] == APPROVAL


@pytest.mark.asyncio
async def test_a_tools_name_title_and_server_are_bounded(client, monkeypatch) -> None:
    long = {"mcp_server": "s" * 5000, "tool_name": "", "tool": "t" * 5000}
    for key, value in long.items():
        monkeypatch.setitem(CALL, key, value)
    meta = {"mcp_server": "s" * 5000, "tool_title": "w" * 5000, "tool_input": "{}"}
    monkeypatch.setattr(live, "_permission_meta", lambda _slot, _request: meta)
    body = await (await _turn(client, monkeypatch, AS_OWNER, ASK, approval=True)).json()
    tools = [i for i in body["output"] if i["type"] != "message"]
    assert [i["type"] for i in tools] == ["mcp_call", "mcp_approval_request"]
    for item in tools:
        for field in ("server_label", "name"):
            assert len(item[field]) == live.LABEL_MAX
            assert item[field].endswith("[cut]")


@pytest.mark.asyncio
async def test_a_turn_whose_tool_texts_pass_the_file_bound_keeps_its_items_cut(
    client, monkeypatch
) -> None:
    from kiro_crew.dashboard import crew_api_response_records as records

    monkeypatch.setattr(records, "MAX_FILE_BYTES", 4000)
    monkeypatch.setitem(CALL, "input_preview", "x" * 5000)
    body = await (await _turn(client, monkeypatch, AS_OWNER, ASK)).json()
    assert [i["type"] for i in body["output"]] == ["message", "mcp_call", "message"]
    read = await client.get(f"{PATH}/{body['id']}", headers=AS_OWNER)
    assert read.status == 200, await read.text()
    output = (await read.json())["output"]
    assert [i["type"] for i in output] == ["message", "mcp_call", "message"]
    assert (output[1]["arguments"], output[1]["output"]) == ("[cut]", "[cut]")
    assert _texts(output) == _texts(body["output"])


@pytest.mark.asyncio
async def test_a_stream_past_the_file_bound_keeps_its_items_whole(client, monkeypatch) -> None:
    from kiro_crew.dashboard import crew_api_response_records as records

    monkeypatch.setitem(CALL, "input_preview", "x" * 3000)
    monkeypatch.setattr(records, "MAX_FILE_BYTES", 6000)
    streamed = await _turn(client, monkeypatch, AS_OWNER, {**ASK, "stream": True})
    answered = _events(await streamed.text())[-1]["response"]
    side = client.app[STORE_KEY].directory / f"{answered['id']}.tools"
    # Kept without its stream's marks, which a read makes again from the items.
    assert json.loads(side.read_text(encoding="utf-8"))["stream"] is None
    read = await client.get(f"{PATH}/{answered['id']}", headers=AS_OWNER)
    assert (await read.json())["output"] == answered["output"]
    replay = await client.get(f"{PATH}/{answered['id']}?stream=true", headers=AS_OWNER)
    assert _events(await replay.text())[-1]["response"] == answered


class _FailedTurn(_ToolTurn):
    """Stands in for ``_run_chat``: a call, then the turn ends on its error row."""

    async def _run(self, state: Any, slot: Any) -> None:
        live.open_turn(state, slot, 1)
        self._say(state, slot, "Let me look. ")
        live.note_tool_call(state, slot.key, {**CALL, "slot": slot.key})
        live.note_tool_result(
            state, slot.key, {"tool_call_id": "call-1", "final": True, "output": "the notes"}
        )
        live.close_turn(state, slot.key, 1, "completed")
        slot.append("error", "the model is unavailable", "error")
        slot.append("done", "", "done")


@pytest.mark.asyncio
async def test_a_failed_turn_gives_its_calls_as_json_as_its_stream_does(
    client, monkeypatch
) -> None:
    from kiro_crew.dashboard import crew_api_responses as responses

    monkeypatch.setattr(responses, "_run_chat", _FailedTurn())
    body = await (await client.post(PATH, json=ASK, headers=AS_OWNER)).json()
    streamed = await client.post(PATH, json={**ASK, "stream": True}, headers=AS_OWNER)
    final = _events(await streamed.text())[-1]["response"]
    assert (body["status"], final["status"]) == ("failed", "failed")

    def calls(output: list[dict[str, Any]]) -> list[dict[str, Any]]:
        # Two turns, so two ids.
        return [{**i, "id": None} for i in output if i["type"] == "mcp_call"]

    assert calls(body["output"]) == calls(final["output"])
    assert len(calls(body["output"])) == 1
    # Its reply text stays out of the JSON answer, as before.
    assert _texts(body["output"]) == []
    read = await client.get(f"{PATH}/{body['id']}", headers=AS_OWNER)
    assert (await read.json())["output"] == body["output"]


@pytest.mark.asyncio
async def test_the_next_turn_is_given_a_split_reply_as_one_reply(client, monkeypatch) -> None:
    response = await _turn(client, monkeypatch, AS_OWNER, ASK)
    first = await response.json()
    seen: list[str] = []

    async def _next(state: Any, slot: Any, message: str, **kwargs: Any) -> None:
        seen.append(message)
        slot.append("chunk", "ok", "chunk")
        slot.append("done", "", "done")

    from kiro_crew.dashboard import crew_api_responses as responses

    monkeypatch.setattr(responses, "_run_chat", _next)
    again = await client.post(
        PATH, json={**ASK, "previous_response_id": first["id"]}, headers=AS_OWNER
    )
    assert again.status == 200, await again.text()
    (prompt,) = seen
    assert prompt.count("[Previous assistant response]") == 1
    assert "Let me look. Found it." in prompt


class _RefinedPastBound(_CallPastBound):
    """Stands in for ``_run_chat``: past the bound, a call's frame comes three times."""

    def __init__(self) -> None:
        self.parts: list[int] = []

    async def __call__(self, state: Any, slot: Any, message: str, **kwargs: Any) -> None:
        live.open_turn(state, slot, 1)
        record = live.running(state, slot.key)
        frame = {**CALL, "slot": slot.key, "input_preview": "x" * 500}
        live.note_tool_call(state, slot.key, {**frame, "tool_call_id": "call-1"})
        for _ in range(3):
            live.note_tool_call(state, slot.key, {**frame, "tool_call_id": "call-2"})
        self.parts.append(sum(1 for kind, _p in record.parts if kind == live._CALL))
        _ToolTurn._say(state, slot, "after")
        live.close_turn(state, slot.key, 1, "completed")
        slot.append("done", "", "done")


@pytest.mark.asyncio
async def test_a_call_refined_past_the_records_bound_is_kept_once(client, monkeypatch) -> None:
    from kiro_crew.dashboard import crew_api_responses as responses

    monkeypatch.setattr(live, "MAX_TEXT_CHARS", 600)
    turn = _RefinedPastBound()
    monkeypatch.setattr(responses, "_run_chat", turn)
    body = await (await client.post(PATH, json=ASK, headers=AS_OWNER)).json()
    assert turn.parts == [2]
    assert [i["arguments"] for i in body["output"] if i["type"] == "mcp_call"][1] == "[cut]"


class _Refined(_ToolTurn):
    """Stands in for ``_run_chat``: a call, a refining frame with a new title and the
    same arguments, then a second call."""

    async def _run(self, state: Any, slot: Any) -> None:
        live.open_turn(state, slot, 1)
        frame = {**CALL, "slot": slot.key, "tool_name": "", "input_preview": "a" * 30}
        live.note_tool_call(state, slot.key, frame)
        live.note_tool_call(state, slot.key, {**frame, "tool": "Read notes.md"})
        live.note_tool_call(
            state, slot.key, {**frame, "tool_call_id": "call-2", "input_preview": "b" * 10}
        )
        self._say(state, slot, "done")
        live.close_turn(state, slot.key, 1, "completed")
        slot.append("done", "", "done")


@pytest.mark.asyncio
async def test_a_refined_call_is_charged_once_against_the_turns_budget(client, monkeypatch) -> None:
    from kiro_crew.dashboard import crew_api_response_feed as feed
    from kiro_crew.dashboard import crew_api_responses as responses

    monkeypatch.setattr(feed, "TOOL_TEXT_MAX", 45)
    monkeypatch.setattr(responses, "_run_chat", _Refined())
    body = await (await client.post(PATH, json=ASK, headers=AS_OWNER)).json()
    calls = [i for i in body["output"] if i["type"] == "mcp_call"]
    assert [(c["name"], c["arguments"]) for c in calls] == [
        ("Read notes.md", "a" * 30),
        ("Reading notes.md", "b" * 10),
    ]


class _RetitledPastBound(_ToolTurn):
    """Stands in for ``_run_chat``: a call kept whole, a second past the bound, then the
    first call's refining frame with a new title."""

    async def _run(self, state: Any, slot: Any) -> None:
        live.open_turn(state, slot, 1)
        first = {**CALL, "slot": slot.key, "tool_name": "", "input_preview": "x" * 500}
        live.note_tool_call(state, slot.key, first)
        live.note_tool_call(
            state, slot.key, {**first, "tool_call_id": "call-2", "input_preview": "y" * 500}
        )
        live.note_tool_call(state, slot.key, {**first, "tool": "Read notes.md"})
        self._say(state, slot, "after")
        live.close_turn(state, slot.key, 1, "completed")
        slot.append("done", "", "done")


@pytest.mark.asyncio
async def test_a_call_kept_whole_keeps_its_arguments_when_retitled_past_the_bound(
    client, monkeypatch
) -> None:
    from kiro_crew.dashboard import crew_api_responses as responses

    monkeypatch.setattr(live, "MAX_TEXT_CHARS", 600)
    monkeypatch.setattr(responses, "_run_chat", _RetitledPastBound())
    body = await (await client.post(PATH, json=ASK, headers=AS_OWNER)).json()
    calls = [i for i in body["output"] if i["type"] == "mcp_call"]
    assert [(c["name"], c["arguments"]) for c in calls] == [
        ("Read notes.md", "x" * 500),
        ("Reading notes.md", "[cut]"),
    ]


class _CutThenRaise(_ToolTurn):
    """Stands in for ``_run_chat``: two text segments split by a cut, then it raises."""

    async def _run(self, state: Any, slot: Any) -> None:
        live.open_turn(state, slot, 1)
        self._say(state, slot, "One.")
        live.cut(state, slot.key)
        self._say(state, slot, "Two.")
        await asyncio.sleep(0)
        raise RuntimeError("the runner broke")


@pytest.mark.asyncio
async def test_a_stream_that_ends_on_an_error_replays_its_events_number_for_number(
    client, monkeypatch
) -> None:
    from kiro_crew.dashboard import crew_api_responses as responses

    monkeypatch.setattr(responses, "_run_chat", _CutThenRaise())
    streamed = await client.post(PATH, json={**ASK, "stream": True}, headers=AS_OWNER)
    sent = _events(await streamed.text())
    assert sent[-1]["type"] == "error"
    first = next(e for e in sent if e["type"] == "response.created")["response"]["id"]
    replay = await client.get(f"{PATH}/{first}?stream=true", headers=AS_OWNER)
    assert _events(await replay.text()) == sent


class _Retitled(_ToolTurn):
    """Stands in for ``_run_chat``: a call with long arguments, retitled three times."""

    async def _run(self, state: Any, slot: Any) -> None:
        live.open_turn(state, slot, 1)
        frame = {**CALL, "slot": slot.key, "tool_name": "", "input_preview": "a" * 1000}
        for title in ("one", "two", "three", "four"):
            live.note_tool_call(state, slot.key, {**frame, "tool": title})
        live.note_tool_result(state, slot.key, {"tool_call_id": "call-1", "final": True})
        self._say(state, slot, "done")
        live.close_turn(state, slot.key, 1, "completed")
        slot.append("done", "", "done")


@pytest.mark.asyncio
async def test_a_retitled_calls_arguments_are_kept_once_in_its_stream(client, monkeypatch) -> None:
    from kiro_crew.dashboard import crew_api_responses as responses

    monkeypatch.setattr(responses, "_run_chat", _Retitled())
    streamed = await client.post(PATH, json={**ASK, "stream": True}, headers=AS_OWNER)
    sent = _events(await streamed.text())
    answered = sent[-1]["response"]
    assert answered["output"][0]["name"] == "four"
    side = client.app[STORE_KEY].directory / f"{answered['id']}.tools"
    assert side.read_text(encoding="utf-8").count("a" * 1000) == 2  # the item and its opening
    replay = await client.get(f"{PATH}/{answered['id']}?stream=true", headers=AS_OWNER)
    assert replay.status == 200, await replay.text()
    assert _events(await replay.text()) == sent
