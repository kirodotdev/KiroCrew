"""The owner's question routes: only the host owner lists, reads and answers what a chat
waits on, whether a tool call's question card or an MCP server's form or link.

The waits are the gateway's own: a card goes through ``open_agent_ask`` and a form
through ``_on_elicitation_request``, so each answer and each ending here is the one the
dashboard's card would see.
"""

from __future__ import annotations

import asyncio
import json
import logging
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
import pytest_asyncio
from test_crew_api_approvals import AS_OWNER, CALLERS, _serve, _state

from kiro_crew.dashboard import crew_api_chat_rows
from kiro_crew.dashboard import crew_api_question_index as index
from kiro_crew.dashboard import crew_api_questions as routes
from kiro_crew.dashboard.chat_turn.elicitation_prompt import _on_elicitation_request
from kiro_crew.dashboard.chat_utils_slots import slot_history_key
from kiro_crew.dashboard.state import SlotOrigin
from kiro_crew.dashboard.steer_supersedes_approval import reject_approvals_superseded_by_steer
from kiro_crew.testing.synthetic_credentials import github_classic
from kiro_crew.testing.wait import async_wait_until, await_until

LIST = "/v1/crew/owner/questions"
SLOT = "selected"
SESSION = f"dashboard:{SLOT}"
PLANTED = github_classic(seed=57)
ASKED = [
    {
        "question": "Which colour?",
        "header": "COLOR",
        "options": [{"label": "Red", "description": "Warm"}, {"label": "Blue"}],
    },
    {"question": "Toppings?", "multiSelect": True, "options": [{"label": "Cheese"}]},
]
#: What helps a person decide, as an agent may send it with a card.
BRIEF = {"background": "The logo is due today.", "why_you": "It is your brand."}
BRIEFED = [
    {
        "question": "Which colour?",
        "recommended": "Blue",
        "recommended_reason": "It prints well.",
        "options": [{"label": "Red", "consequence": "The old cards go."}, {"label": "Blue"}],
    },
    {"question": "Which size?", "options": [{"label": "Big"}]},
]
FIELDS = [
    {"name": "confirm", "kind": "boolean", "required": True, "title": "Confirm"},
    {"name": "count", "kind": "integer", "required": False, "minimum": 1, "maximum": 5},
]
LINK = "https://example.com/go?state=one-time"
ACCEPT = {
    index.CHOICE: {"action": "accept", "answers": {"q1": "Red", "q2": "Cheese"}},
    index.FORM: {"action": "accept", "content": {"confirm": True}},
    index.LINK: {"action": "accept"},
}


@pytest.fixture(autouse=True)
def _hermetic_home(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))


@pytest_asyncio.fixture
async def client(tmp_path, monkeypatch):
    from kiro_crew.dashboard import crew_api_chat_events as events

    gate, real = asyncio.Event(), events.stream_write

    async def held(fn, *args, **kwargs):
        if fn is events._load:
            await gate.wait()
        return await real(fn, *args, **kwargs)

    monkeypatch.setattr(events, "stream_write", held)
    audit = Mock(spec=["log_api_access", "log_tool_invocation"])
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: audit)
    monkeypatch.setattr("kiro_crew.dashboard.chat_runner.sel", lambda: MagicMock())
    state = _state(tmp_path, monkeypatch)
    state.get_or_create_slot(SLOT, origin=SlotOrigin.USER)
    async with _serve(state) as test_client:
        test_client.state = state
        test_client.gate = gate
        test_client.audit = audit
        test_client.sent = AsyncMock()
        test_client.turns = []
        yield test_client
        for ask_id in list(state._agent_asks):
            state.withdraw_agent_ask(ask_id, state._agent_asks[ask_id]["session_key"])
        for turn in test_client.turns:
            turn.cancel()
        await await_until(
            asyncio.gather(*test_client.turns, return_exceptions=True), what="turn cleanup"
        )


async def _get(client, path: str = LIST, **params: str) -> tuple[int, dict[str, Any]]:
    response = await client.get(path, params=params, headers=AS_OWNER)
    assert response.headers["Cache-Control"] == "no-store"
    return response.status, await response.json()


async def _lines_written(state: Any) -> None:
    """Every queued question line was written: each reads its chat's row when it is."""
    await async_wait_until(lambda: index.gateway_question_index(state).lines.queued == 0)


async def _listed(client, **params: str) -> list[dict[str, Any]]:
    status, body = await _get(client, **params)
    assert status == 200, body
    return body["data"]


async def _chat_of(client, slot: str = SLOT) -> str:
    """The ``chat_`` id of the chat of *slot*, found without a read of the list."""
    chats = await index.owner_chats(client.state)
    return crew_api_chat_rows.chat_id(
        chats.key, str(slot_history_key(client.state._slots[slot]) or "")
    )


async def _answer(client, question_id: str, body: Any) -> tuple[int, dict[str, Any]]:
    response = await client.post(f"{LIST}/{question_id}/answer", json=body, headers=AS_OWNER)
    assert response.headers["Cache-Control"] == "no-store"
    return response.status, await response.json()


async def _card(client, ask_id: str = "a1", slot: str = SLOT) -> int | None:
    await _listed(client)
    return await client.state.open_agent_ask(ask_id, slot, f"dashboard:{slot}", ASKED)


async def _elicit(client, request_id: str = "rid", *, link: bool = False, slot: str = SLOT) -> Any:
    """An MCP server's ask waiting inside a real ``_on_elicitation_request``."""
    state = client.state
    live = state.get_or_create_slot(slot, origin=SlotOrigin.USER)
    turn = SimpleNamespace(
        client=SimpleNamespace(answer_elicitation=client.sent),
        session_key=f"dashboard:{slot}",
        slot=live,
        state=state,
        _seen_tool_identity={"tool-1": ("probe", "deploy")},
    )
    asked = {"mode": "url", "url": LINK} if link else {"mode": "form", "fields": FIELDS}
    event = SimpleNamespace(
        request_id=request_id,
        tool_call_id="tool-1",
        title="",
        elicitation={"message": "Really?", **asked},
    )
    task = asyncio.ensure_future(_on_elicitation_request(turn, event))
    client.turns.append(task)
    await async_wait_until(lambda: request_id in live._approval_futures or task.done())
    return task


async def _ask(client, kind: str) -> str:
    """Start a question of *kind* and return its id."""
    if kind == index.CHOICE:
        assert await _card(client) == 1
    else:
        await _elicit(client, link=kind == index.LINK)
    [row] = await _listed(client)
    assert row["kind"] == kind
    return row["id"]


# -- who may ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", CALLERS)
async def test_only_the_host_owner_reaches_the_routes(client, monkeypatch, caller):
    question = await _ask(client, index.FORM)
    monkeypatch.setenv("KIROCREW_SHARED_CREW_PREVIEW", "1")
    for refused in (
        await client.get(LIST, headers=caller),
        await client.get(f"{LIST}/{question}", headers=caller),
        await client.post(f"{LIST}/{question}/answer", json=ACCEPT["form"], headers=caller),
    ):
        assert refused.status == 403
        assert (await refused.json())["error"]["code"] == "owner_only"
        assert refused.headers["Cache-Control"] == "no-store"
    client.sent.assert_not_awaited()
    assert index.gateway_question_index(client.state).get(question).state == index.PENDING


# -- what is shown -----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_card_is_listed_with_every_question_and_choice(client):
    question = await _ask(client, index.CHOICE)
    status, row = await _get(client, f"{LIST}/{question}")
    assert status == 200
    assert row["questions"] == [
        {
            "id": "q1",
            "question": "Which colour?",
            "header": "COLOR",
            "options": [
                {"label": "Red", "description": "Warm"},
                {"label": "Blue", "description": ""},
            ],
            "multi_select": False,
        },
        {
            "id": "q2",
            "question": "Toppings?",
            "header": "",
            "options": [{"label": "Cheese", "description": ""}],
            "multi_select": True,
        },
    ]
    assert row["object"] == "question" and row["chat"].startswith("chat_")
    assert (row["state"], row["ended_reason"], row["ended_at"]) == ("pending", None, None)
    window = client.state._AGENT_ASK_WINDOW_DEFAULT
    assert abs(row["expires_at"] - row["created_at"] - window) <= 1
    assert "url" not in row and "fields" not in row


async def _briefed(client, brief: dict[str, str] = BRIEF, asked: list[Any] = BRIEFED) -> str:
    """Start a card with a brief and return its id."""
    await _listed(client)
    assert await client.state.open_agent_ask("a1", SLOT, SESSION, asked, brief=brief) == 1
    [row] = await _listed(client)
    return row["id"]


async def _read(client, read: str, question: str) -> dict[str, Any]:
    """The waiting *question*, as the list or the read of one gives it."""
    if read == "list":
        [row] = await _listed(client)
    else:
        _status, row = await _get(client, f"{LIST}/{question}")
    assert row["id"] == question
    return row


@pytest.mark.asyncio
@pytest.mark.parametrize("read", ["list", "one"])
async def test_a_card_carries_what_helps_to_decide_and_no_key_it_was_not_given(client, read):
    row = await _read(client, read, await _briefed(client))
    assert {key: row[key] for key in BRIEF} == BRIEF
    colour, size = row["questions"]
    # The recommendation is the question's, and names one of its options.
    assert (colour["recommended"], colour["recommended_reason"]) == ("Blue", "It prints well.")
    assert colour["options"] == [
        {"label": "Red", "description": "", "consequence": "The old cards go."},
        {"label": "Blue", "description": ""},
    ]
    assert set(size) == {"id", "question", "header", "options", "multi_select"}


@pytest.mark.asyncio
@pytest.mark.parametrize("read", ["list", "one"])
async def test_a_card_with_no_brief_has_none_of_its_keys(client, read):
    row = await _read(client, read, await _ask(client, index.CHOICE))
    assert not {"background", "why_you", "brief"} & set(row)


@pytest.mark.asyncio
@pytest.mark.parametrize("read", ["list", "one"])
async def test_a_secret_in_what_helps_to_decide_is_redacted_as_on_the_dashboard(client, read):
    asked = [
        {
            "question": "Which key?",
            "recommended": "New",
            "recommended_reason": f"{PLANTED} is old",
            "options": [{"label": "New", "consequence": f"{PLANTED} stops working"}],
        }
    ]
    brief = {"background": f"Found {PLANTED}", "why_you": f"You made {PLANTED}"}
    row = await _read(client, read, await _briefed(client, brief, asked))
    assert PLANTED not in json.dumps(row)
    shown = client.state._pending_questions["a1"]
    assert {key: row[key] for key in BRIEF} == shown["brief"]
    [mine], [theirs] = row["questions"], shown["questions"]
    assert mine["recommended_reason"] == theirs["recommended_reason"]
    assert mine["options"][0]["consequence"] == theirs["options"][0]["consequence"]


@pytest.mark.asyncio
async def test_a_card_that_ended_tells_nothing_of_what_helped_to_decide(client):
    question = await _briefed(client)
    answers = {"action": "accept", "answers": {"q1": "Red", "q2": "Big"}}
    status, answered = await _answer(client, question, answers)
    assert status == 200
    [listed] = await _listed(client, state="answered")
    _status, read = await _get(client, f"{LIST}/{question}")
    assert answered == listed == read
    assert not {"questions", *BRIEF} & set(read)


@pytest.mark.asyncio
async def test_a_form_names_its_server_tool_and_fields_and_holds_no_link(client):
    question = await _ask(client, index.FORM)
    _status, row = await _get(client, f"{LIST}/{question}")
    assert (row["mcp_server"], row["tool_name"], row["tool_call_id"]) == (
        "probe",
        "deploy",
        "tool-1",
    )
    assert row["message"] == "Really?"
    assert [field["name"] for field in row["fields"]] == ["confirm", "count"]
    assert "url" not in row


@pytest.mark.asyncio
async def test_a_link_is_served_only_while_it_waits(client):
    question = await _ask(client, index.LINK)
    assert (await _get(client, f"{LIST}/{question}"))[1]["url"] == LINK
    status, answered = await _answer(client, question, {"action": "accept"})
    assert status == 200 and "url" not in answered
    assert LINK not in json.dumps(await _get(client, f"{LIST}/{question}"))
    assert LINK not in json.dumps(await _listed(client, state="answered"))


@pytest.mark.asyncio
async def test_the_list_pages_oldest_first_and_filters_by_state_and_chat(client):
    client.state.get_or_create_slot("other", origin=SlotOrigin.USER)
    for number in range(3):
        await _elicit(client, f"rid-{number}")
    await _elicit(client, "rid-other", slot="other")
    rows = await _listed(client)
    ids = [row["id"] for row in rows]
    assert len(set(ids)) == 4 and len({row["chat"] for row in rows}) == 2
    _status, page = await _get(client, limit="2")
    assert [row["id"] for row in page["data"]] == ids[:2]
    assert (page["first_id"], page["last_id"], page["has_more"]) == (ids[0], ids[1], True)
    _status, page = await _get(client, limit="2", after=ids[1])
    assert [row["id"] for row in page["data"]] == ids[2:] and page["has_more"] is False
    assert [r["id"] for r in await _listed(client, chat=rows[3]["chat"])] == ids[3:]
    assert await _listed(client, chat="chat_unknown") == []
    await _answer(client, ids[0], {"action": "decline"})
    assert [r["id"] for r in await _listed(client)] == ids[1:]
    assert [r["id"] for r in await _listed(client, state="declined")] == ids[:1]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "params",
    [
        {"state": "open"},
        {"limit": "0"},
        {"limit": "101"},
        {"limit": "x"},
        {"limit": "\u0663"},
        {"limit": "0000000001"},
        {"after": "que_unknown"},
    ],
)
async def test_a_bad_list_parameter_is_refused(client, params):
    status, body = await _get(client, **params)
    assert (status, body["error"]["code"]) == (400, "invalid_request")


# -- how a question ends -----------------------------------------------------------------


@pytest.mark.asyncio
async def test_an_accepted_card_gives_the_waiting_tool_its_answers(client):
    question = await _ask(client, index.CHOICE)
    status, row = await _answer(client, question, ACCEPT[index.CHOICE])
    assert (status, row["state"], row["ended_reason"]) == (200, "answered", None)
    outcome = await client.state.wait_agent_ask("a1", SESSION, 1)
    assert outcome["status"] == "answered"
    assert outcome["answers"] == {"Which colour?": "Red", "Toppings?": "Cheese"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "body", "sent"),
    [
        (index.FORM, ACCEPT[index.FORM], ("rid", "accept", {"confirm": True})),
        (index.LINK, ACCEPT[index.LINK], ("rid", "accept", None)),
        (index.FORM, {"action": "decline"}, ("rid", "decline", None)),
        (index.FORM, {"action": "cancel"}, ("rid", "cancel", None)),
        (index.LINK, {"action": "decline"}, ("rid", "decline", None)),
        (index.LINK, {"action": "cancel"}, ("rid", "cancel", None)),
    ],
)
async def test_the_mcp_server_gets_the_owners_answer(client, kind, body, sent):
    question = await _ask(client, kind)
    status, row = await _answer(client, question, body)
    await await_until(client.turns[0])
    client.sent.assert_awaited_once_with(*sent)
    state, reason = {
        "accept": index.ANSWERED,
        "decline": index.DECLINED,
        "cancel": index.CANCELLED,
    }[body["action"]]
    assert (status, row["state"], row["ended_reason"]) == (200, state, reason)


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["decline", "cancel"])
async def test_a_card_turned_down_reads_dismissed(client, action):
    question = await _ask(client, index.CHOICE)
    status, row = await _answer(client, question, {"action": action})
    assert (status, row["state"], row["ended_reason"]) == (200, *index.DISMISSED)
    assert (await client.state.wait_agent_ask("a1", SESSION, 1))["status"] != "answered"


async def _card_reason(client, reason: str) -> None:
    client.state.resolve_question("a1", None, reason=reason)


async def _card_withdrawn(client) -> None:
    assert client.state.withdraw_agent_ask("a1", SESSION) is True


async def _card_stopped(client) -> None:
    assert client.state.cancel_questions_for_slot(SLOT) == 1


async def _form_stopped(client) -> None:
    slot = client.state._slots[SLOT]
    slot._approval_stopped.add("rid")
    slot._approval_futures["rid"].set_result("rejected")


async def _form_turn_cancelled(client) -> None:
    client.turns[0].cancel()
    await await_until(asyncio.gather(*client.turns, return_exceptions=True), what="the turn")


async def _form_steered(client) -> None:
    reject_approvals_superseded_by_steer(client.state, client.state._slots[SLOT])


async def _form_word(client, word: str) -> None:
    client.state._slots[SLOT]._approval_futures["rid"].set_result(word)


ENDINGS = [
    pytest.param(index.CHOICE, _card_withdrawn, index.TOOL_CANCELLED, id="card-tool-cancelled"),
    pytest.param(index.CHOICE, _card_stopped, index.TURN_CANCELLED, id="card-stop"),
    pytest.param(
        index.CHOICE, lambda c: _card_reason(c, "expired"), index.TIMED_OUT, id="card-window"
    ),
    pytest.param(
        index.CHOICE, lambda c: _card_reason(c, "composer"), index.SUPERSEDED, id="card-message"
    ),
    pytest.param(
        index.CHOICE, lambda c: _card_reason(c, "queued"), index.SUPERSEDED, id="card-queued"
    ),
    pytest.param(index.FORM, _form_stopped, index.TURN_CANCELLED, id="form-stop"),
    pytest.param(index.FORM, _form_turn_cancelled, index.TURN_CANCELLED, id="form-turn-gone"),
    pytest.param(index.FORM, _form_steered, index.SUPERSEDED, id="form-steer"),
    pytest.param(index.FORM, lambda c: _form_word(c, "decline"), index.DECLINED, id="form-panel"),
    pytest.param(index.FORM, lambda c: _form_word(c, "approved"), index.CANCELLED, id="form-sweep"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("kind", "end", "ending"), ENDINGS)
async def test_every_other_ending_is_told_to_a_late_answer(client, kind, end, ending):
    question = await _ask(client, kind)
    await end(client)
    # Before the waiting turn wakes and after it, the ending reads the same.
    for _ in range(2):
        status, body = await _answer(client, question, ACCEPT[kind])
        assert (status, body["error"]["code"]) == (409, "question_already_resolved")
        assert (body["error"]["state"], body["error"]["ended_reason"]) == ending
        await await_until(asyncio.gather(*client.turns, return_exceptions=True), what="the turn")
    assert await _listed(client) == []
    [row] = await _listed(client, state=ending[0])
    assert set(row) == {
        "id",
        "object",
        "kind",
        "state",
        "ended_reason",
        "chat",
        "created_at",
        "expires_at",
        "ended_at",
    }


@pytest.mark.asyncio
async def test_a_form_whose_window_ran_out_reads_expired(client):
    client.state.approval_timeout_for = lambda slot: 0.001
    task = await _elicit(client)
    await await_until(task)
    [row] = await _listed(client, state="expired")
    assert (row["state"], row["ended_reason"]) == index.TIMED_OUT
    client.sent.assert_awaited_once_with("rid", "cancel", None)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", index.KINDS)
async def test_the_first_answer_wins_over_a_second_client(client, kind):
    question = await _ask(client, kind)
    answers = await asyncio.gather(
        _answer(client, question, ACCEPT[kind]), _answer(client, question, {"action": "decline"})
    )
    assert sorted(status for status, _body in answers) == [200, 409]
    [won] = [body for status, body in answers if status == 200]
    [lost] = [body["error"] for status, body in answers if status == 409]
    assert lost["state"] == won["state"]
    assert lost.get("ended_reason") == won["ended_reason"]


@pytest.mark.asyncio
async def test_the_dashboards_answer_closes_the_question_here(client):
    question = await _ask(client, index.CHOICE)
    answers = {"Which colour?": "Blue", "Toppings?": "Cheese"}
    assert client.state.resolve_question("a1", answers) is True
    status, body = await _answer(client, question, ACCEPT[index.CHOICE])
    assert (status, body["error"]["state"]) == (409, "answered")
    assert "ended_reason" not in body["error"]
    assert (await client.state.wait_agent_ask("a1", SESSION, 1))["answers"] == answers


# -- answers the question cannot take ------------------------------------------------------


REFUSED = [
    (index.CHOICE, {}, "invalid_request"),
    (index.CHOICE, {"action": "maybe"}, "invalid_request"),
    (index.CHOICE, {"action": ["accept"]}, "invalid_request"),
    (index.CHOICE, {"action": "accept", "content": {}}, "invalid_request"),
    (index.CHOICE, {"action": "decline", "answers": {}}, "invalid_request"),
    (index.CHOICE, {"action": "accept"}, "invalid_answer"),
    (index.CHOICE, {"action": "accept", "answers": ["Red"]}, "invalid_answer"),
    (index.CHOICE, {"action": "accept", "answers": {"q1": "Red"}}, "invalid_answer"),
    (index.CHOICE, {"action": "accept", "answers": {"q1": "Red", "q2": " "}}, "invalid_answer"),
    (index.CHOICE, {"action": "accept", "answers": {"q1": "Red", "q2": 5}}, "invalid_answer"),
    (
        index.CHOICE,
        {"action": "accept", "answers": {"q1": "a", "q2": "b", "q3": "c"}},
        "invalid_answer",
    ),
    (
        index.CHOICE,
        {"action": "accept", "answers": {"q1": "Red", "q2": "x" * 100_000}},
        "invalid_answer",
    ),
    (index.FORM, {"action": "accept", "content": [1]}, "invalid_request"),
    (index.FORM, {"action": "accept", "answers": {}}, "invalid_request"),
    (index.FORM, {"action": "accept"}, "invalid_answer"),
    (index.FORM, {"action": "accept", "content": {}}, "invalid_answer"),
    (index.FORM, {"action": "accept", "content": {"confirm": True, "count": 9}}, "invalid_answer"),
    (index.LINK, {"action": "accept", "content": {}}, "invalid_request"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("kind", "body", "code"), REFUSED)
async def test_an_answer_that_does_not_fit_leaves_the_question_waiting(client, kind, body, code):
    question = await _ask(client, kind)
    status, refused = await _answer(client, question, body)
    assert (status, refused["error"]["code"]) == (400, code)
    assert [row["id"] for row in await _listed(client)] == [question]
    assert (await _answer(client, question, ACCEPT[kind]))[0] == 200


@pytest.mark.asyncio
async def test_a_body_that_is_not_json_or_too_long_is_refused(client):
    question = await _ask(client, index.FORM)
    path, headers = f"{LIST}/{question}/answer", {**AS_OWNER, "Content-Type": "application/json"}
    response = await client.post(path, data=b"{", headers=headers)
    assert response.status == 400
    too_long = b'{"action":"accept","content":{"a":"' + b"x" * routes.ELICITATION_BODY_MAX_BYTES
    response = await client.post(path, data=too_long, headers=headers)
    assert response.status == 413
    assert [row["id"] for row in await _listed(client)] == [question]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("data", "content_type", "status", "code"),
    [
        (b"{", "application/json", 400, "invalid_request"),
        (b'["accept"]', "application/json", 400, "invalid_request"),
        (b'{"action":"accept"}', "text/plain", 415, "unsupported_media_type"),
    ],
)
async def test_a_body_that_is_not_a_json_object_leaves_the_question_waiting(
    client, data, content_type, status, code
):
    question = await _ask(client, index.LINK)
    response = await client.post(
        f"{LIST}/{question}/answer", data=data, headers={**AS_OWNER, "Content-Type": content_type}
    )
    assert (response.status, (await response.json())["error"]["code"]) == (status, code)
    assert [row["id"] for row in await _listed(client)] == [question]
    assert (await _answer(client, question, ACCEPT[index.LINK]))[0] == 200


@pytest.mark.asyncio
async def test_an_unknown_id_and_one_from_before_a_restart_are_not_found(client):
    question = await _ask(client, index.FORM)
    del client.state.__dict__["_crew_api_question_index"]
    for name in ("que_unknown", question):
        for status, body in (
            await _get(client, f"{LIST}/{name}"),
            await _answer(client, name, {"action": "decline"}),
        ):
            assert (status, body["error"]["code"]) == (404, "not_found")


@pytest.mark.asyncio
@pytest.mark.parametrize("why", ["unreadable", "stopping"])
async def test_a_gateway_that_cannot_say_whose_chat_it_is_answers_503(client, monkeypatch, why):
    question = await _ask(client, index.FORM)
    if why == "stopping":
        monkeypatch.setattr(client.state.sessions, "final_drain_started", True, raising=False)
    else:
        monkeypatch.setattr(index, "owner_chats", AsyncMock(side_effect=OSError("disk")))
    for status, body in (
        await _get(client),
        await _get(client, f"{LIST}/{question}"),
        await _answer(client, question, ACCEPT[index.FORM]),
    ):
        assert (status, body["error"]["code"]) == (503, "instance_unavailable")
    client.sent.assert_not_awaited()


# -- a chat the chat list leaves out -------------------------------------------------------


def _hide(slot: Any, how: str) -> None:
    if how == "app-owned":
        slot._app = "notely"
    elif how == "switching":
        slot._pending_memory_mode = "incognito"
    elif how == "crew-api-turn":
        slot._dashboard_card_exempt = True
    else:
        slot.memory_mode = how


HIDDEN = ["app-owned", "switching", "crew-api-turn", "incognito", "temporary"]


@pytest.mark.asyncio
@pytest.mark.parametrize("how", HIDDEN)
async def test_a_question_of_an_unlisted_chat_is_nowhere(client, how):
    question = await _ask(client, index.FORM)
    _hide(client.state._slots[SLOT], how)
    assert await _listed(client) == []
    assert (await _get(client, f"{LIST}/{question}"))[0] == 404
    status, body = await _answer(client, question, ACCEPT[index.FORM])
    assert (status, body["error"]["code"]) == (404, "not_found")
    client.sent.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("how", HIDDEN)
async def test_no_card_waits_for_a_client_that_cannot_see_its_chat(client, how):
    _hide(client.state._slots[SLOT], how)
    assert await _card(client) == 0
    assert client.state._agent_asks == {}
    assert index.gateway_question_index(client.state).questions() == []


@pytest.mark.asyncio
async def test_an_ended_question_is_shown_only_while_its_chat_is_open(client):
    question = await _ask(client, index.CHOICE)
    await _answer(client, question, ACCEPT[index.CHOICE])
    del client.state._slots[SLOT]
    assert (await _get(client, f"{LIST}/{question}"))[0] == 404
    assert await _listed(client, state="answered") == []
    client.state.get_or_create_slot(SLOT, origin=SlotOrigin.USER)
    status, row = await _get(client, f"{LIST}/{question}")
    assert (status, row["state"]) == (200, "answered")
    assert [row["id"] for row in await _listed(client, state="answered")] == [question]


@pytest.mark.asyncio
@pytest.mark.parametrize("how", HIDDEN)
async def test_an_ended_question_of_a_chat_hidden_then_closed_is_nowhere(client, how):
    question = await _ask(client, index.CHOICE)
    _hide(client.state._slots[SLOT], how)
    assert client.state.resolve_question("a1", None, reason="dismissed") is True
    # No read comes between the hiding and the close.
    del client.state._slots[SLOT]
    assert (await _get(client, f"{LIST}/{question}"))[0] == 404
    for state in index.STATES:
        assert await _listed(client, state=state) == []


@pytest.mark.asyncio
async def test_a_list_reads_each_chat_once(client, monkeypatch):
    for number in range(3):
        await _elicit(client, f"rid-{number}")
    await _lines_written(client.state)
    read = MagicMock(side_effect=client.state.serialize_slot)
    monkeypatch.setattr(client.state, "serialize_slot", read)
    from kiro_crew.dashboard import crew_api_chat_events as events

    client.gate.set()
    chats = events._chats(client.state)
    await async_wait_until(lambda: chats.loaded and not chats.early)
    assert len(await _listed(client)) == 3
    assert read.call_count == 1


# -- what is kept --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_oldest_ended_questions_go_first_and_a_waiting_one_never(client, monkeypatch):
    monkeypatch.setattr(index, "MAX_ENDED", 2)
    waiting = await _ask(client, index.FORM)
    ended = []
    for number in range(3):
        await _elicit(client, f"rid-{number}", link=True)
        ended.append((await _listed(client))[-1]["id"])
        await _answer(client, ended[-1], {"action": "decline"})
    assert [row["id"] for row in await _listed(client)] == [waiting]
    assert [row["id"] for row in await _listed(client, state="declined")] == ended[1:]
    assert (await _get(client, f"{LIST}/{ended[0]}"))[0] == 404


@pytest.mark.asyncio
async def test_the_question_that_ended_first_goes_first_whenever_it_opened(client, monkeypatch):
    monkeypatch.setattr(index, "MAX_ENDED", 2)
    for number in range(3):
        await _elicit(client, f"rid-{number}")
    first, second, third = [row["id"] for row in await _listed(client)]
    for question in (second, third, first):
        assert (await _answer(client, question, {"action": "decline"}))[0] == 200
    assert (await _answer(client, first, {"action": "decline"}))[0] == 409
    assert (await _answer(client, second, {"action": "decline"}))[0] == 404
    # The list itself stays in the order the questions opened.
    assert [row["id"] for row in await _listed(client, state="declined")] == [first, third]


#: What an ended question keeps, each of a bounded size. A new field is empty by then, or
#: is added here with the reason it stays.
KEPT = {"id", "kind", "state", "ended_reason"}  # what a late answer is told
KEPT |= {"created_at", "expires_at", "ended_at"}  # its times
KEPT |= {"slot_key", "history_key", "chat"}  # which chat it is of, and whether that is shown
KEPT |= {"told"}  # whether a stream is owed its end


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", index.KINDS)
async def test_an_ended_question_keeps_only_what_is_bounded(client, kind):
    # The id a tool call or an engine chose: any length.
    long_id = "r" * 100_000
    if kind == index.CHOICE:
        assert await _card(client, long_id) == 1
    else:
        await _elicit(client, long_id, link=kind == index.LINK)
    [row] = await _listed(client)
    kept = index.gateway_question_index(client.state).get(row["id"])
    assert (await _answer(client, row["id"], ACCEPT[kind]))[0] == 200
    left = {name: value for name, value in vars(kept).items() if value not in (None, "", {})}
    assert set(left) <= KEPT
    assert max(len(str(value)) for value in left.values()) <= 255


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", index.KINDS)
async def test_an_answer_and_a_link_reach_no_log_audit_row_or_record(client, caplog, kind):
    caplog.set_level(logging.DEBUG, logger="kiro_crew.dashboard")
    question = await _ask(client, kind)
    body = json.loads(json.dumps(ACCEPT[kind]))
    if kind == index.CHOICE:
        body["answers"]["q1"] = PLANTED
    if kind == index.FORM:
        # The refusal names the field, never the value.
        body["content"]["confirm"] = PLANTED
        assert PLANTED not in json.dumps(await _answer(client, question, body))
        body = ACCEPT[kind]
    status, row = await _answer(client, question, body)
    assert status == 200
    kept = index.gateway_question_index(client.state).get(question)
    rows = [call.kwargs for call in client.audit.log_api_access.call_args_list]
    for where in (json.dumps(row), repr(kept), repr(rows), caplog.text):
        assert PLANTED not in where and LINK not in where
    assert kept.view == {} and kept.slot is None and kept.future is None
    [audited] = [r for r in rows if r["outcome"] == "answered"]
    assert audited["operation"] == routes.ANSWER_OPERATION
    assert audited["resources"] == f"question={question}"
