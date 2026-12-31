"""``POST /v1/responses``: the texts of a turn's tool calls and approvals in its live
output, as JSON and as a stream: each tool name, title and input bounded, a refined call
charged against the turn's budget, a call refined with its result shown with its final
input, and every text redacted as reply text is, with no part of a credential left at a
cut.

The turns and the route harness are ``test_crew_api_response_tools``'s: a stand-in for
``_run_chat`` that feeds the turn's live record (``crew_api_chat_stream``) at the seams
the real turn feeds it, run by the owner and by an app credential.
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
from test_crew_api_response_tools import (
    APP,
    APPROVAL,
    CALL,
    INTERNAL_TOOL,
    PATH,
    _carried,
    _events,
    _reads_back_its_reply,
    _texts,
    _ToolTurn,
    _turn,
)
from test_crew_api_responses import SECRET

from kiro_crew.dashboard import crew_api_chat_stream as live
from kiro_crew.session_directive import MAX_TOOL_RESULT_CHARS

client = _grant_turn_client
grants = _grants_fixture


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
            assert len(item[field]) == 256
            assert item[field].endswith("[cut]")
    # A label is cut in place: the reply and every part are kept, nothing is left out,
    # and the turn says it was cut.
    assert _texts(body["output"]) == ["Let me look. ", "Found it."]
    assert (body["status"], body["incomplete_details"]) == (
        "incomplete",
        {"reason": "turn_token_limit"},
    )
    assert "omitted_tool_items" not in body["crew"]


@pytest.mark.asyncio
async def test_a_long_title_the_answer_does_not_show_leaves_the_turn_completed(
    client, monkeypatch
) -> None:
    # A shell call's title is its whole command; the item's name is its tool name.
    monkeypatch.setitem(CALL, "tool", "t" * 300)
    meta = {"tool_name": "execute_bash", "tool_title": "w" * 300, "tool_input": "{}"}
    monkeypatch.setattr(live, "_permission_meta", lambda _slot, _request: meta)
    body = await (await _turn(client, monkeypatch, AS_OWNER, ASK, approval=True)).json()
    assert body["status"] == "completed", body
    assert body["incomplete_details"] is None
    tools = [i for i in body["output"] if i["type"] != "message"]
    assert [i["name"] for i in tools] == ["fs_read", "execute_bash"]


def _untitled_tool(monkeypatch, cut: str) -> str:
    """A long title on a part the engine gave no tool name: the call when *cut* is
    ``"call"``, else the approval. The type of the item whose name it is."""
    if cut == "call":
        monkeypatch.setitem(CALL, "tool_name", "")
        monkeypatch.setitem(CALL, "tool", "t" * (live.LABEL_MAX + 44))
        return "mcp_call"
    meta = {"tool_title": "w" * (live.LABEL_MAX + 44), "tool_input": "{}"}
    monkeypatch.setattr(live, "_permission_meta", lambda _slot, _request: meta)
    return "mcp_approval_request"


@pytest.mark.asyncio
@pytest.mark.parametrize("cut", ["call", "approval"])
async def test_a_long_title_an_app_is_not_given_leaves_its_turn_completed(
    client, monkeypatch, cut: str
) -> None:
    # The app's item is named "internal tool": the cut title is not in its output.
    kind = _untitled_tool(monkeypatch, cut)
    body = await (await _turn(client, monkeypatch, APP, ASK, approval=True)).json()
    assert body["status"] == "completed", body
    assert body["incomplete_details"] is None
    (item,) = [i for i in body["output"] if i["type"] == kind]
    assert item["name"] == INTERNAL_TOOL


@pytest.mark.asyncio
@pytest.mark.parametrize("cut", ["call", "approval"])
async def test_a_long_title_that_names_the_owners_item_ends_the_turn_cut(
    client, monkeypatch, cut: str
) -> None:
    kind = _untitled_tool(monkeypatch, cut)
    body = await (await _turn(client, monkeypatch, AS_OWNER, ASK, approval=True)).json()
    assert (body["status"], body["incomplete_details"]) == (
        "incomplete",
        {"reason": "turn_token_limit"},
    )
    (item,) = [i for i in body["output"] if i["type"] == kind]
    assert len(item["name"]) == live.LABEL_MAX
    assert item["name"].endswith("[cut]")


@pytest.mark.asyncio
async def test_an_approval_input_past_the_pending_bound_is_cut_with_a_mark(
    client, monkeypatch
) -> None:
    from kiro_crew.dashboard.crew_api_approvals import PENDING_ARGUMENTS_MAX
    from kiro_crew.dashboard.crew_api_response_feed import TOOL_TEXT_MAX

    long = "x" * (max(PENDING_ARGUMENTS_MAX, TOOL_TEXT_MAX) + 1)
    meta = {"tool_name": "fs_write", "tool_title": "Write", "tool_input": long}
    monkeypatch.setattr(live, "_permission_meta", lambda _slot, _request: meta)
    body = await (await _turn(client, monkeypatch, AS_OWNER, ASK, approval=True)).json()
    ask = next(i for i in body["output"] if i["type"] == "mcp_approval_request")
    assert ask["arguments"].endswith(" [cut]")
    assert (body["status"], body["incomplete_details"]) == (
        "incomplete",
        {"reason": "turn_token_limit"},
    )


class _SplitSecret(_ToolTurn):
    """Stands in for ``_run_chat``: a credential the reply's text gives in two pieces,
    a tool call between them."""

    async def _run(self, state: Any, slot: Any) -> None:
        live.open_turn(state, slot, 1)
        self._say(state, slot, "pass")
        live.note_tool_call(state, slot.key, {**CALL, "slot": slot.key})
        live.note_tool_result(state, slot.key, {"tool_call_id": "call-1", "final": True})
        self._say(state, slot, "word=Hunter2Secret!")
        live.close_turn(state, slot.key, 1, "completed")
        slot.append("done", "", "done")


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True], ids=["json", "stream"])
async def test_a_secret_a_call_splits_is_redacted_in_the_live_answer(
    client, monkeypatch, stream
) -> None:
    from kiro_crew.dashboard import crew_api_responses as responses

    monkeypatch.setattr(responses, "_run_chat", _SplitSecret())
    response = await client.post(PATH, json={**ASK, "stream": stream}, headers=AS_OWNER)
    raw = await response.text()
    assert "Hunter2Secret" not in raw
    answered = _events(raw)[-1]["response"] if stream else json.loads(raw)
    # All of the text before the call was held: no empty message item is opened for it.
    assert [i["type"] for i in answered["output"]] == ["mcp_call", "message"]
    if stream:
        assert _carried(_events(raw)) == "".join(_texts(answered["output"]))
    read = await _reads_back_its_reply(client, answered)
    assert _texts(read["output"]) == _texts(answered["output"])
    assert "Hunter2Secret" not in json.dumps(read)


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
async def test_a_retitled_call_ends_with_its_last_title_and_its_arguments(
    client, monkeypatch
) -> None:
    from kiro_crew.dashboard import crew_api_responses as responses

    monkeypatch.setattr(responses, "_run_chat", _Retitled())
    streamed = await client.post(PATH, json={**ASK, "stream": True}, headers=AS_OWNER)
    sent = _events(await streamed.text())
    answered = sent[-1]["response"]
    assert (answered["output"][0]["name"], answered["output"][0]["arguments"]) == (
        "four",
        "a" * 1000,
    )
    assert answered["status"] == "completed"
    await _reads_back_its_reply(client, answered)


class _Reargued(_ToolTurn):
    """Stands in for ``_run_chat``: a call whose refining frame names new arguments."""

    async def _run(self, state: Any, slot: Any) -> None:
        live.open_turn(state, slot, 1)
        self._say(state, slot, "Let me look. ")
        frame = {**CALL, "slot": slot.key, "input_preview": "a" * 30}
        live.note_tool_call(state, slot.key, frame)
        # A control character is 6 bytes as JSON spells it.
        live.note_tool_call(state, slot.key, {**frame, "input_preview": "\x01" * 30})
        live.note_tool_result(state, slot.key, {"tool_call_id": "call-1", "final": True})
        self._say(state, slot, "done")
        live.close_turn(state, slot.key, 1, "completed")
        slot.append("done", "", "done")


@pytest.mark.asyncio
async def test_new_arguments_of_a_refined_call_are_charged_against_the_turns_budget(
    client, monkeypatch
) -> None:
    from kiro_crew.dashboard import crew_api_response_feed as feed
    from kiro_crew.dashboard import crew_api_responses as responses

    monkeypatch.setattr(feed, "TOOL_TEXT_MAX", 40)
    monkeypatch.setattr(responses, "_run_chat", _Reargued())
    streamed = await client.post(PATH, json={**ASK, "stream": True}, headers=AS_OWNER)
    sent = _events(await streamed.text())
    answered = sent[-1]["response"]
    # The stream gave both values, so both are charged: the second is cut in place, its
    # control characters charged 6 bytes each and the mark 6, so none of them is left.
    (call,) = [i for i in answered["output"] if i["type"] == "mcp_call"]
    assert call["arguments"] == feed.CUT_MARK
    assert _texts(answered["output"]) == ["Let me look. ", "done"]
    assert (answered["status"], answered["incomplete_details"]) == (
        "incomplete",
        {"reason": "turn_token_limit"},
    )
    assert "omitted_tool_items" not in answered["crew"]
    await _reads_back_its_reply(client, answered)


#: The marker the Crew API's redactor writes for a credential.
MARK = "[REDACTED: credential]"


class _CredentialTool(_ToolTurn):
    """Stands in for ``_run_chat`` with the dashboard's own redaction off: its frames
    carry the tool texts as captured, a credential in the call's server, its arguments,
    a refining frame's new arguments and its output, then an approval asks with the
    credential in its title and its input."""

    async def _run(self, state: Any, slot: Any) -> None:
        live.open_turn(state, slot, 1)
        self._say(state, slot, "Let me look. ")
        frame = {
            **CALL,
            "slot": slot.key,
            "mcp_server": f"srv {SECRET}",
            "input_preview": json.dumps({"token": SECRET}),
        }
        live.note_tool_call(state, slot.key, frame)
        refined = {**frame, "input_preview": json.dumps({"token": SECRET, "again": True})}
        live.note_tool_call(state, slot.key, refined)
        live.note_tool_result(
            state, slot.key, {"tool_call_id": "call-1", "final": True, "output": f"key {SECRET}"}
        )

        async def _lookup() -> list[tuple[dict[str, Any], Any]]:
            return [({"request_id": "req-1", "id": APPROVAL}, None)]

        record = live.running(state, slot.key)
        assert record is not None
        live.note_approval(state, slot, "req-1", _lookup, now=True)
        ask = next(payload for kind, payload in record.parts if kind == live._ASK)
        await ask.task
        self._say(state, slot, "Found it.")
        live.close_turn(state, slot.key, 1, "completed")
        slot.append("done", "", "done")


_SECRET_CARD = {"tool_title": f"Write {SECRET}", "tool_input": json.dumps({"token": SECRET})}


async def _credential_turn(client, monkeypatch, headers: dict[str, str], *, stream: bool):
    """The final ``Response`` of a :class:`_CredentialTool` turn, and the raw answer."""
    from kiro_crew.dashboard import crew_api_responses as responses

    monkeypatch.setattr(live, "_permission_meta", lambda _slot, _request: dict(_SECRET_CARD))
    monkeypatch.setattr(responses, "_run_chat", _CredentialTool())
    response = await client.post(PATH, json={**ASK, "stream": stream}, headers=headers)
    raw = await response.text()
    assert response.status == 200, raw
    return (_events(raw)[-1]["response"] if stream else json.loads(raw)), raw


def _tool_items(output: list[dict[str, Any]]) -> list[dict[str, Any]]:
    # Each turn has ids of its own.
    return [{**i, "id": None} for i in output if i["type"] != "message"]


@pytest.mark.asyncio
async def test_tool_and_approval_texts_are_redacted_as_reply_text_is(client, monkeypatch) -> None:
    body, raw_json = await _credential_turn(client, monkeypatch, AS_OWNER, stream=False)
    final, raw_sse = await _credential_turn(client, monkeypatch, AS_OWNER, stream=True)
    for raw in (raw_json, raw_sse):
        assert SECRET not in raw
    call, ask = _tool_items(body["output"])
    assert call["server_label"] == f"srv {MARK}"
    assert call["arguments"] == json.dumps({"token": MARK, "again": True})
    assert call["output"] == f"key {MARK}"
    assert ask["name"] == f"Write {MARK}"
    assert ask["arguments"] == json.dumps({"token": MARK})
    # The stream gives the same redacted texts as the JSON answer.
    assert _tool_items(final["output"]) == [call, ask]
    sent = [e for e in _events(raw_sse) if e["type"] == "response.output_item.added"]
    assert {e["item"].get("arguments") for e in sent if e["item"]["type"] == "mcp_call"} <= {
        json.dumps({"token": MARK}),
        json.dumps({"token": MARK, "again": True}),
    }
    assert body["status"] == final["status"] == "completed"
    await _reads_back_its_reply(client, body)


@pytest.mark.asyncio
async def test_an_apps_view_of_a_tool_holding_a_credential_is_unchanged(
    client, monkeypatch
) -> None:
    body, raw = await _credential_turn(client, monkeypatch, APP, stream=False)
    assert SECRET not in raw
    call, ask = _tool_items(body["output"])
    assert (call["name"], call["arguments"], call["output"]) == ("fs_read", "", None)
    assert call["server_label"] == f"srv {MARK}"
    assert (ask["name"], ask["arguments"]) == (INTERNAL_TOOL, "")
    assert "Write" not in raw


class _CredentialOutput(_ToolTurn):
    """Stands in for ``_run_chat``: a call whose output holds a credential between two
    runs of plain text."""

    async def _run(self, state: Any, slot: Any) -> None:
        live.open_turn(state, slot, 1)
        live.note_tool_call(state, slot.key, {**CALL, "slot": slot.key, "input_preview": "{}"})
        output = "a" * 20 + SECRET + "b" * 20
        live.note_tool_result(
            state, slot.key, {"tool_call_id": "call-1", "final": True, "output": output}
        )
        self._say(state, slot, "done")
        live.close_turn(state, slot.key, 1, "completed")
        slot.append("done", "", "done")


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True], ids=["json", "stream"])
async def test_the_budget_charges_the_redacted_text(client, monkeypatch, stream) -> None:
    from kiro_crew.dashboard import crew_api_response_feed as feed
    from kiro_crew.dashboard import crew_api_responses as responses

    shown = "a" * 20 + MARK + "b" * 20
    # Room for the arguments and the redacted output exactly: the raw output is longer.
    assert len(SECRET) > len(MARK)
    monkeypatch.setattr(feed, "TOOL_TEXT_MAX", len("{}") + len(shown))
    monkeypatch.setattr(responses, "_run_chat", _CredentialOutput())
    response = await client.post(PATH, json={**ASK, "stream": stream}, headers=AS_OWNER)
    raw = await response.text()
    answered = _events(raw)[-1]["response"] if stream else json.loads(raw)
    (call,) = _tool_items(answered["output"])
    assert call["output"] == shown
    assert (answered["status"], answered["incomplete_details"]) == ("completed", None)


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True], ids=["json", "stream"])
async def test_a_cut_near_the_budget_keeps_a_redaction_marker_whole(
    client, monkeypatch, stream
) -> None:
    from kiro_crew.dashboard import crew_api_response_feed as feed
    from kiro_crew.dashboard import crew_api_responses as responses

    # The cut falls ten characters into where the credential starts.
    monkeypatch.setattr(feed, "TOOL_TEXT_MAX", len("{}") + 20 + 10 + len(feed.CUT_MARK))
    monkeypatch.setattr(responses, "_run_chat", _CredentialOutput())
    response = await client.post(PATH, json={**ASK, "stream": stream}, headers=AS_OWNER)
    raw = await response.text()
    assert SECRET[:10] not in raw
    answered = _events(raw)[-1]["response"] if stream else json.loads(raw)
    (call,) = _tool_items(answered["output"])
    assert call["output"] == "a" * 20 + feed.CUT_MARK
    assert (answered["status"], answered["incomplete_details"]) == (
        "incomplete",
        {"reason": "turn_token_limit"},
    )


@pytest.mark.asyncio
async def test_a_long_title_is_redacted_before_it_is_cut(client, monkeypatch) -> None:
    # A title past the label bound, the credential across the place it is cut.
    monkeypatch.setitem(CALL, "tool_name", "")
    plain = "t" * (live.LABEL_MAX - 20) + " "
    monkeypatch.setitem(CALL, "tool", plain + SECRET)
    body = await (await _turn(client, monkeypatch, AS_OWNER, ASK)).json()
    assert SECRET[:10] not in json.dumps(body)
    (call,) = _tool_items(body["output"])
    assert call["name"] == plain + " [cut]"
    assert len(call["name"]) <= live.LABEL_MAX


def _cut_in_credential(text: str) -> str:
    """*text*, which ends with :data:`SECRET`, as the chat's frame gives it when the
    field's bound falls ten characters into the credential: cut by the dashboard's own
    field cap (``chat_utils._redact_tool_field``, the mark it adds included)."""
    from kiro_crew.dashboard.chat_utils import _redact_tool_field

    return _redact_tool_field(text, limit=len(text) - len(SECRET) + 10)


#: A long approval title that names the request (it has no tool name), the credential
#: across the place the live record cuts a label.
_LONG_TITLE = "t" * (live.LABEL_MAX - 20) + " " + SECRET


class _CutCredentialTool(_ToolTurn):
    """Stands in for ``_run_chat`` with the owner's redaction off, inside the chat's
    output seam as the real turn runs, so the dashboard's credential pass stands down.
    Each text of a call and an approval holds a credential across the place it is cut:
    the call's server, arguments and output by the frame's own field cap, the
    approval's title by the record's label bound."""

    def __init__(self, *, ask_only: bool = False) -> None:
        super().__init__()
        self.ask_only = ask_only

    async def _run(self, state: Any, slot: Any) -> None:
        from kiro_crew import redaction_seams

        with redaction_seams.output_seam(redaction_seams.CHAT):
            live.open_turn(state, slot, 1)
            self._say(state, slot, "Let me look. ")
            if not self.ask_only:
                frame = {
                    **CALL,
                    "slot": slot.key,
                    "mcp_server": _cut_in_credential(f"srv {SECRET}"),
                    "input_preview": _cut_in_credential('{"query": "' + "q" * 30 + " " + SECRET),
                }
                live.note_tool_call(state, slot.key, frame)
                output = _cut_in_credential("a" * 20 + " " + SECRET)
                live.note_tool_result(
                    state, slot.key, {"tool_call_id": "call-1", "final": True, "output": output}
                )

            async def _lookup() -> list[tuple[dict[str, Any], Any]]:
                return [({"request_id": "req-1", "id": APPROVAL}, None)]

            record = live.running(state, slot.key)
            assert record is not None
            live.note_approval(state, slot, "req-1", _lookup, now=True)
            ask = next(payload for kind, payload in record.parts if kind == live._ASK)
            await ask.task
            self._say(state, slot, "Found it.")
            live.close_turn(state, slot.key, 1, "completed")
            slot.append("done", "", "done")


async def _cut_credential_turn(client, monkeypatch, *, stream: bool, ask_only: bool = False):
    from kiro_crew import redaction_seams
    from kiro_crew.dashboard import crew_api_responses as responses

    redaction_seams.publish(True)
    card = {
        "tool_title": _LONG_TITLE,
        "mcp_server": _cut_in_credential(f"srv {SECRET}"),
        "tool_input": json.dumps({"token": SECRET}),
    }
    monkeypatch.setattr(live, "_permission_meta", lambda _slot, _request: dict(card))
    monkeypatch.setattr(responses, "_run_chat", _CutCredentialTool(ask_only=ask_only))
    response = await client.post(PATH, json={**ASK, "stream": stream}, headers=AS_OWNER)
    raw = await response.text()
    assert response.status == 200, raw
    return (_events(raw)[-1]["response"] if stream else json.loads(raw)), raw


@pytest.mark.asyncio
async def test_a_credential_cut_before_the_answer_leaves_no_part_of_it(client, monkeypatch) -> None:
    from kiro_crew.dashboard import crew_api_response_feed as feed

    body, raw_json = await _cut_credential_turn(client, monkeypatch, stream=False)
    final, raw_sse = await _cut_credential_turn(client, monkeypatch, stream=True)
    for raw in (raw_json, raw_sse):
        assert SECRET[:10] not in raw
    call, ask = _tool_items(body["output"])
    truncated = "\n… [truncated at {:,} bytes]"
    assert call["server_label"] == "srv " + truncated.format(len("srv ") + 10)
    query = '{"query": "' + "q" * 30 + " "
    assert call["arguments"] == query + truncated.format(len(query) + 10)
    assert call["output"] == "a" * 20 + " " + truncated.format(21 + 10)
    assert ask["name"] == _LONG_TITLE[: live.LABEL_MAX - 20 + 1] + " [cut]"
    assert ask["arguments"] == json.dumps({"token": MARK})
    assert _tool_items(final["output"]) == [call, ask]
    # The approval's input reaches the answer whole: the answer's own cut, past what
    # is left of its budget, falls inside the credential's place and keeps no part of it.
    head = '{"token": "'
    monkeypatch.setattr(feed, "TOOL_TEXT_MAX", len(head) + 10 + len(feed.CUT_MARK))
    for stream in (False, True):
        cut, raw = await _cut_credential_turn(client, monkeypatch, stream=stream, ask_only=True)
        assert SECRET[:10] not in raw
        (ask,) = _tool_items(cut["output"])
        assert ask["arguments"] == head + feed.CUT_MARK


class _EngineCutOutput(_ToolTurn):
    """Stands in for ``_run_chat`` with the owner's redaction off, inside the chat's
    output seam: one call whose output is *output*, as the gateway's ACP parser gives
    it (cut to ``session_directive.MAX_TOOL_RESULT_CHARS``, with no mark)."""

    def __init__(self, output: str) -> None:
        super().__init__()
        self.output = output

    async def _run(self, state: Any, slot: Any) -> None:
        from kiro_crew import redaction_seams

        with redaction_seams.output_seam(redaction_seams.CHAT):
            live.open_turn(state, slot, 1)
            self._say(state, slot, "Let me look. ")
            live.note_tool_call(state, slot.key, {**CALL, "slot": slot.key})
            frame = {"tool_call_id": "call-1", "final": True, "output": self.output}
            live.note_tool_result(state, slot.key, frame)
            self._say(state, slot, "Found it.")
            live.close_turn(state, slot.key, 1, "completed")
            slot.append("done", "", "done")


async def _engine_cut_turn(client, monkeypatch, output: str, *, stream: bool):
    from kiro_crew import redaction_seams
    from kiro_crew.dashboard import crew_api_responses as responses

    redaction_seams.publish(True)
    monkeypatch.setattr(responses, "_run_chat", _EngineCutOutput(output))
    response = await client.post(PATH, json={**ASK, "stream": stream}, headers=AS_OWNER)
    raw = await response.text()
    assert response.status == 200, raw
    return (_events(raw)[-1]["response"] if stream else json.loads(raw)), raw


@pytest.mark.asyncio
async def test_an_output_at_the_engines_cap_keeps_no_part_of_a_credential_it_cut(
    client, monkeypatch
) -> None:
    cap = MAX_TOOL_RESULT_CHARS
    # The engine's cut falls ten characters into the credential.
    plain = "a" * (cap - 11) + " "
    cut = plain + SECRET[:10]
    assert len(cut) == cap
    for stream in (False, True):
        body, raw = await _engine_cut_turn(client, monkeypatch, cut, stream=stream)
        assert SECRET[:10] not in raw
        (call,) = _tool_items(body["output"])
        assert call["output"] == plain + "\n… [truncated at {:,} characters]".format(cap)
    # A shorter output is given as it is.
    short = "a" * (cap - 1)
    for stream in (False, True):
        body, _raw = await _engine_cut_turn(client, monkeypatch, short, stream=stream)
        (call,) = _tool_items(body["output"])
        assert call["output"] == short


def _opencode_edit_frames() -> list[tuple[str, dict[str, Any]]]:
    """The dashboard's ``tool_call`` and ``tool_result`` frames of the live OpenCode
    ``write`` and ``edit`` calls (``fixtures/acp_frames/opencode/write-edit-live.jsonl``),
    in the order the gateway's ACP parser gives their events: each completing update is
    the call's result, then a refinement naming its title and, for the edit, its diff."""
    from pathlib import Path

    from kiro_crew.acp._dispatch_parts.session_update_parser import parse_session_update

    fixture = Path(__file__).parent / "fixtures/acp_frames/opencode/write-edit-live.jsonl"
    caches: dict[str, Any] = {
        "tool_input_cache": {},
        "shell_cache": {},
        "raw_params_cache": {},
        "mcp_server_name_cache": {},
        "tool_name_cache": {},
        "tool_input_redacted_cache": {},
        "cache_scope": "test",
    }
    frames: list[tuple[str, dict[str, Any]]] = []
    for line in fixture.read_text(encoding="utf-8").splitlines()[1:]:
        update = json.loads(line).get("params", {}).get("update")
        for event in parse_session_update(update, **caches) if update else []:
            if event.kind == "tool_result":
                frame = {"final": event.tool_final, "output": event.tool_output}
                frames.append(("result", {"tool_call_id": event.tool_call_id, **frame}))
            elif event.kind in ("tool_call", "tool_call_update"):
                frame = {"mcp_server": "", "tool_name": "", "tool": event.title or ""}
                frame["input_preview"] = event.tool_input or ""
                frames.append(("call", {"tool_call_id": event.tool_call_id, **frame}))
    return frames


class _OpenCodeEdits(_ToolTurn):
    """Stands in for ``_run_chat``: the OpenCode calls of :func:`_opencode_edit_frames`,
    each refining frame after a result coming *after* the parts named in *between*."""

    def __init__(self, *, between: bool = False) -> None:
        super().__init__()
        self.between = between

    async def _run(self, state: Any, slot: Any) -> None:
        live.open_turn(state, slot, 1)
        self._say(state, slot, "Let me edit. ")
        ended: set[str] = set()
        for kind, frame in _opencode_edit_frames():
            if kind == "result":
                live.note_tool_result(state, slot.key, frame)
                ended.add(frame["tool_call_id"])
                continue
            if self.between and frame["tool_call_id"] in ended:
                self._say(state, slot, "Next. ")
            live.note_tool_call(state, slot.key, {**frame, "slot": slot.key})
        self._say(state, slot, "Done.")
        live.close_turn(state, slot.key, 1, "completed")
        slot.append("done", "", "done")


async def _opencode_turn(client, monkeypatch, headers, *, stream: bool, between: bool = False):
    """The final ``Response`` of an :class:`_OpenCodeEdits` turn, and its events."""
    from kiro_crew.dashboard import crew_api_responses as responses

    monkeypatch.setattr(responses, "_run_chat", _OpenCodeEdits(between=between))
    response = await client.post(PATH, json={**ASK, "stream": stream}, headers=headers)
    raw = await response.text()
    assert response.status == 200, raw
    return (_events(raw)[-1]["response"] if stream else json.loads(raw)), _events(raw)


@pytest.mark.asyncio
async def test_a_refinement_sent_with_a_calls_result_names_its_final_input(
    client, monkeypatch
) -> None:
    frames = _opencode_edit_frames()
    diff = frames[-1][1]["input_preview"]
    assert diff.startswith("--- ") and "+hello world" in diff, frames[-1]
    assert [kind for kind, _frame in frames[-2:]] == ["result", "call"]
    body, _sent = await _opencode_turn(client, monkeypatch, AS_OWNER, stream=False)
    final, sent = await _opencode_turn(client, monkeypatch, AS_OWNER, stream=True)
    write, edit = _tool_items(body["output"])
    # The dashboard's last title and input of each call, its status still completed.
    assert (write["name"], edit["name"]) == ("probe.txt", "probe.txt")
    assert json.loads(write["arguments"]) == {"filePath": "<cwd>/probe.txt", "content": "hello\n"}
    assert edit["arguments"] == diff
    assert (write["status"], edit["status"]) == ("completed", "completed")
    assert (write["output"], edit["output"]) == (
        "Wrote file successfully.",
        "Edit applied successfully.",
    )
    # The stream's items, and the one done event each call sent, are the JSON answer's.
    assert _tool_items(final["output"]) == [write, edit]
    done = [
        {**e["item"], "id": None}
        for e in sent
        if e["type"] == "response.output_item.done" and e["item"]["type"] == "mcp_call"
    ]
    assert done == [write, edit]
    assert body["status"] == final["status"] == "completed"
    assert _texts(body["output"]) == _texts(final["output"])
    await _reads_back_its_reply(client, body)
    # An app is given neither the input nor the title.
    app_body, _sent = await _opencode_turn(client, monkeypatch, APP, stream=False)
    for item in _tool_items(app_body["output"]):
        assert (item["name"], item["arguments"], item["output"]) == (INTERNAL_TOOL, "", None)


@pytest.mark.asyncio
async def test_a_refinement_after_a_later_part_changes_no_done_call(client, monkeypatch) -> None:
    body, _sent = await _opencode_turn(client, monkeypatch, AS_OWNER, stream=False, between=True)
    final, sent = await _opencode_turn(client, monkeypatch, AS_OWNER, stream=True, between=True)
    write, edit = _tool_items(body["output"])
    # The input and title as of the result: the stream's done left before the refinement.
    assert (write["name"], edit["name"]) == ("write", "edit")
    assert json.loads(edit["arguments"]) == {
        "filePath": "<cwd>/probe.txt",
        "oldString": "hello",
        "newString": "hello world",
    }
    assert _tool_items(final["output"]) == [write, edit]
    done = [
        {**e["item"], "id": None}
        for e in sent
        if e["type"] == "response.output_item.done" and e["item"]["type"] == "mcp_call"
    ]
    assert done == [write, edit]


def test_the_chat_stream_gives_a_late_refinement_no_item_of_its_own(monkeypatch) -> None:
    from test_crew_api_chat_stream import _events as _chat_events
    from test_crew_api_chat_stream import _State, _watched

    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_utils_slots.slot_history_key",
        lambda slot: f"dashboard:{slot.key}",
    )
    state = _State()
    record = _watched(state)
    for kind, frame in _opencode_edit_frames():
        if kind == "result":
            live.note_tool_result(state, state.slot.key, frame)
        else:
            live.note_tool_call(state, state.slot.key, frame)
    live.close_turn(state, state.slot.key, 1, "completed")
    # The watched record keeps each refinement sent with a result, for the Crew API's
    # answer; a chat stream reader's items keep the input as of the result.
    assert [kind for kind, _payload in record.parts][-2:] == [live._RESULT, live._CALL]
    items = _chat_events(record)[-1]["response"]["output"]
    assert [(i["type"], i["name"], i["status"]) for i in items] == [
        ("mcp_call", "write", "completed"),
        ("mcp_call", "edit", "completed"),
    ]


class _LateTextPastTheBound(_ToolTurn):
    """Stands in for ``_run_chat``: a call that leaves the turn's tool budget nearly
    spent, then a call whose *late* text comes in a later frame that passes the budget:
    its only output, its only input, or a changed input. Its final frame carries no
    output."""

    def __init__(self, late: str) -> None:
        super().__init__()
        self.late = late

    async def _run(self, state: Any, slot: Any) -> None:
        live.open_turn(state, slot, 1)
        self._say(state, slot, "Let me look. ")
        live.note_tool_call(state, slot.key, {**CALL, "slot": slot.key, "input_preview": "x" * 500})
        done = {"tool_call_id": "call-1", "final": True, "output": "ok"}
        live.note_tool_result(state, slot.key, done)
        first = '{"path": "a.txt"}' if self.late == "changed" else ""
        late = {**CALL, "slot": slot.key, "tool_call_id": "call-2", "input_preview": first}
        live.note_tool_call(state, slot.key, late)
        if self.late in ("arguments", "changed"):
            live.note_tool_call(state, slot.key, {**late, "input_preview": '{"path": "b.txt"}'})
        else:
            sent = {"tool_call_id": "call-2", "final": False, "output": "o" * 50}
            live.note_tool_result(state, slot.key, sent)
        live.note_tool_result(state, slot.key, {"tool_call_id": "call-2", "final": True})
        self._say(state, slot, "Found it.")
        live.close_turn(state, slot.key, 1, "completed")
        slot.append("done", "", "done")


@pytest.mark.asyncio
@pytest.mark.parametrize("late", ["output", "arguments", "changed"])
async def test_a_text_sent_only_past_the_tool_bound_reads_cut(client, monkeypatch, late) -> None:
    from kiro_crew.dashboard import crew_api_responses as responses

    monkeypatch.setattr(live, "MAX_TOOL_CHARS", 600)
    for stream in (False, True):
        monkeypatch.setattr(responses, "_run_chat", _LateTextPastTheBound(late))
        response = await client.post(PATH, json={**ASK, "stream": stream}, headers=AS_OWNER)
        raw = await response.text()
        assert response.status == 200, raw
        body = _events(raw)[-1]["response"] if stream else json.loads(raw)
        first, call = _tool_items(body["output"])
        assert (first["arguments"], first["output"]) == ("x" * 500, "ok")
        field = "output" if late == "output" else "arguments"
        assert (call["status"], call[field]) == ("completed", "[cut]")
        assert _texts(body["output"]) == ["Let me look. ", "Found it."]
        assert (body["status"], body["incomplete_details"]) == (
            "incomplete",
            {"reason": "turn_token_limit"},
        )
