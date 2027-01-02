"""``GET /v1/crew/events`` for an app credential of local authorization: an app reads
the event stream of the conversations its own grant opened, and of no other.

The turns run through ``POST /v1/responses`` on ``test_crew_api_grant_turn``'s harness,
whose middleware sets what token auth sets for a verified credential, so each
conversation names the grant that opened it. The grant store of that harness answers
what local authorization answers when the credential is judged again, so a test
pauses or revokes the grant by changing that answer. What token auth itself decides
(the route is served to apps, a paused grant) is checked through the real middleware
at the end, and the second judgement is checked against a real grant record.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Any
from unittest.mock import Mock

import pytest
from aiohttp.test_utils import make_mocked_request
from test_crew_api_app_credential import _bearer, _error, _grant, _send
from test_crew_api_app_credential import audit as _audit_fixture
from test_crew_api_app_credential import clear_nonces as _clear_nonces_fixture
from test_crew_api_app_credential import clock as _clock_fixture
from test_crew_api_app_credential import store as _store_fixture
from test_crew_api_approvals import _native
from test_crew_api_events_sse import SSE, _Stream
from test_crew_api_grant_turn import (  # noqa: F401 -- the autouse fixture registers by import
    AS_OWNER,
    GRANT,
    OTHER_GRANT,
    _as_grant,
    _contract_error,
    _hermetic_home,
)
from test_crew_api_grant_turn import client as _grant_turn_client
from test_crew_api_grant_turn import grants as _grants_fixture
from test_crew_api_response_cancel_app import _cancel, _Held

from kiro_crew.dashboard import crew_api_auth
from kiro_crew.dashboard import crew_api_conversations as conversations
from kiro_crew.dashboard import crew_api_event_records as event_records
from kiro_crew.dashboard import crew_api_events as events
from kiro_crew.dashboard import crew_api_owner
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard.crew_api_conversations import CONVERSATIONS_KEY
from kiro_crew.dashboard.crew_api_scopes import CREDENTIAL_KEY
from kiro_crew.dashboard.local_authorization import LocalCredential
from kiro_crew.testing.wait import async_wait_until, await_until

audit = _audit_fixture
clear_nonces = _clear_nonces_fixture
clock = _clock_fixture
store = _store_fixture
client = _grant_turn_client  # the route fixture of the grant turn tests
grants = _grants_fixture

PATH = events.PATH
READER = "responses:write bots:chat conversations:read"
AS_APP = _as_grant(scopes=READER)
AS_OTHER_APP = _as_grant(OTHER_GRANT, READER)
RESP = "resp_" + "3" * 32
#: Scopes the route's row admits and that name no conversation stream.
OTHER_CLASSES = ["instance:read", "bots:wake", "instance:read bots:wake"]


def _credential(grant_id: str = GRANT, paused: bool = False) -> LocalCredential:
    return LocalCredential(
        client_id="notely-desktop",
        grant_id=grant_id,
        # Every scope a request here is admitted with: a test that takes one away says so.
        scopes=frozenset(READER.split()) | frozenset(events.INSTANCE_SCOPES),
        namespace="default",
        paused=paused,
    )


@pytest.fixture(autouse=True)
def judged_again(grants, _floor_monkeypatch) -> dict[str, Any]:
    """What local authorization answers when an open request's credential is judged
    again: ``found`` is ``verify``'s answer, ``reason`` what ``refused_as`` names. The
    other App's own credential always works."""
    answer: dict[str, Any] = {"found": _credential(), "reason": ""}
    grants.verify = lambda token, **_kw: (
        _credential(OTHER_GRANT) if OTHER_GRANT in token else answer["found"]
    )
    grants.refused_as = lambda _token: (answer["reason"], GRANT)

    async def _still_good(*_args: Any, **_kwargs: Any) -> None:
        return None

    # ``found`` is for the event reads; the turns other callers run here keep their own.
    _floor_monkeypatch.setattr(crew_api_owner, "route_refusal_now", _still_good)
    return answer


def _log(client) -> event_records.EventLog:
    return client.app[CONVERSATIONS_KEY].events


async def _get(client, headers: dict[str, str], **query: Any):
    response = await client.get(
        PATH, params={name: str(value) for name, value in query.items()}, headers=headers
    )
    return response, await response.json()


async def _open(client, conversation_id: str, headers: dict[str, str], **query: Any) -> _Stream:
    response = await client.get(
        PATH,
        params={"conversation": conversation_id, **{k: str(v) for k, v in query.items()}},
        headers={**headers, **SSE},
    )
    assert response.status == 200, await response.text()
    return _Stream(response)


async def _turn(client, headers: dict[str, str]) -> str:
    """Run one turn as *headers*' caller to its end: the conversation it opened."""
    held = _Held(client)
    response_id = await held.start(headers)
    conversation = held.live[response_id]["response"]["conversation"]["id"]
    await held.end()
    return conversation


def _same(body: dict[str, Any]) -> dict[str, Any]:
    """An error body without the one field that differs between two requests."""
    return {name: value for name, value in body["error"].items() if name != "request_id"}


# -- its own conversation -------------------------------------------------------------


@pytest.mark.asyncio
async def test_an_app_reads_the_events_of_its_own_conversation(client) -> None:
    conversation = await _turn(client, AS_APP)

    response, page = await _get(client, AS_APP, conversation=conversation, since=0)
    assert response.status == 200, page
    kinds = [event["type"] for event in page["events"]]
    assert (kinds[0], kinds[-1]) == ("turn.started", "turn.completed")
    assert {event["conversation"] for event in page["events"]} == {conversation}
    latest = page["latest_seq"]
    assert [event["seq"] for event in page["events"]] == list(range(1, latest + 1))

    _response, first = await _get(client, AS_APP, conversation=conversation, since=0, limit=1)
    assert (first["events"], first["has_more"]) == (page["events"][:1], True)
    _response, rest = await _get(client, AS_APP, conversation=conversation, since=1)
    assert rest["events"] == page["events"][1:]
    _response, none = await _get(client, AS_APP, conversation=conversation, since=0, limit=0)
    assert (none["events"], none["latest_seq"]) == ([], latest)


@pytest.mark.asyncio
async def test_an_apps_wait_is_answered_at_its_conversations_next_event(client) -> None:
    conversation = await _turn(client, AS_APP)
    log = _log(client)
    latest = log.events_after(conversation, None, 0)["latest_seq"]
    waiting = asyncio.ensure_future(
        _get(client, AS_APP, conversation=conversation, since=latest, wait=30)
    )
    await async_wait_until(lambda: log.waits == {GRANT: 1})
    log.append(conversation, event_records.MESSAGE_CREATED, RESP, item_id="msg_1")
    response, page = await await_until(waiting, what="the waiting request")
    assert response.status == 200
    assert [(e["seq"], e["type"]) for e in page["events"]] == [(latest + 1, "message.created")]
    assert log.waits == {}


@pytest.mark.asyncio
async def test_an_app_follows_its_conversation_as_sse_and_resumes(client) -> None:
    conversation = await _turn(client, AS_APP)
    log = _log(client)
    latest = log.events_after(conversation, None, 0)["latest_seq"]

    stream = await _open(client, conversation, AS_APP, since=0)
    assert await stream.frame() == "id: 0"
    sent = await stream.events(latest)
    assert [event["seq"] for event in sent] == list(range(1, latest + 1))
    log.append(conversation, event_records.MESSAGE_CREATED, RESP, item_id="msg_1")
    assert (await stream.event())["seq"] == latest + 1
    stream.response.close()

    # The reconnect names the last id it read, and nothing before it is sent again.
    log.append(conversation, event_records.MESSAGE_CREATED, RESP, item_id="msg_2")
    resumed = await _open(
        client, conversation, {**AS_APP, "Last-Event-ID": str(latest + 1)}, since=0
    )
    assert await resumed.frame() == f"id: {latest + 1}"
    event = await resumed.event()
    assert (event["seq"], event["data"]) == (latest + 2, {"item_id": "msg_2"})
    resumed.response.close()


@pytest.mark.asyncio
async def test_an_app_sees_its_cancelled_turns_approval_end_in_its_stream(client) -> None:
    held = _Held(client)
    mine = await held.start(AS_APP)
    slot = held.live[mine]["slot"]
    conversation = held.live[mine]["response"]["conversation"]["id"]
    _native(client.state, "rid-" + mine, slot_key=slot.key)
    stream = await _open(client, conversation, AS_APP, since=0)
    assert await stream.frame() == "id: 0"
    assert (await stream.event())["type"] == "turn.started"
    asked = await stream.event()
    assert (asked["type"], list(asked["data"])) == ("approval.requested", ["approval_id"])

    response, body = await _cancel(client, mine, AS_APP)
    assert (response.status, body["status"]) == (200, "cancelled")
    await held.end()
    decided = await stream.event()
    assert decided["type"] == "approval.decided"
    assert decided["data"] == {
        "approval_id": asked["data"]["approval_id"],
        "state": "expired",
        "expired_reason": "turn_cancelled",
    }
    ended = await stream.event()
    while ended["type"] != "turn.completed":
        assert ended["type"] == "message.created" and list(ended["data"]) == ["item_id"]
        ended = await stream.event()
    assert ended["data"] == {"result": "cancelled"}
    stream.response.close()


# -- nobody else's --------------------------------------------------------------------


@pytest.mark.asyncio
async def test_another_callers_conversation_is_not_found_in_every_form(client) -> None:
    mine = await _turn(client, AS_APP)
    others = await _turn(client, AS_OTHER_APP)
    owners = await _turn(client, AS_OWNER)
    unknown = "conv_" + "0" * 32
    wanted = _same((await _get(client, AS_APP, conversation=unknown))[1])
    assert wanted["code"] == "not_found"

    for conversation in (others, owners, unknown):
        for query, headers in (
            ({}, AS_APP),
            ({"since": 0}, AS_APP),
            # Past the newest event: 410 with latest_seq on a conversation of its own.
            ({"since": 999}, AS_APP),
            ({"since": 0, "wait": 1}, AS_APP),
            ({"since": 0}, {**AS_APP, **SSE}),
            ({}, {**AS_APP, **SSE, "Last-Event-ID": "999"}),
        ):
            response, body = await _get(client, headers, conversation=conversation, **query)
            assert response.status == 404, (conversation, query)
            assert _same(body) == wanted
    # The same cursor on its own conversation is the 410 that names the newest event.
    response, body = await _get(client, AS_APP, conversation=mine, since=999)
    assert (response.status, body["error"]["code"]) == (410, "resync_required")
    assert _log(client).waits == {}

    # Neither does the owner read an app's stream on this route.
    for headers in (AS_OWNER, {**AS_OWNER, **SSE}):
        response, body = await _get(client, headers, conversation=mine, since=0)
        assert response.status == 404 and _same(body) == wanted


@pytest.mark.parametrize("scopes", OTHER_CLASSES)
@pytest.mark.parametrize("sse", [{}, SSE])
@pytest.mark.asyncio
async def test_a_conversation_stream_needs_conversations_read(
    client, monkeypatch, scopes, sse
) -> None:
    conversation = await _turn(client, AS_APP)
    conversations = client.app[CONVERSATIONS_KEY]

    def _no_read(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("a refused caller must not reach the records or wait")

    monkeypatch.setattr(conversations, "load", _no_read)
    monkeypatch.setattr(conversations.events, "listen", _no_read)
    monkeypatch.setattr(events, "_instance_stream", _no_read)
    asking = {**_as_grant(scopes=scopes), **sse}
    # Its own grant's conversation, with a wait and a cursor: still nothing is read.
    response, body = await _get(client, asking, conversation=conversation, since=0, wait=30)
    error = _contract_error(response, body, 403, "insufficient_scope")
    assert error["message"] == "needs conversations:read"
    assert conversations.events.waits == {}


@pytest.mark.parametrize(
    "scopes, said",
    [
        (
            "responses:write bots:chat",
            "needs bots:wake or chats:list or conversations:read or instance:read",
        ),
        ("instance:read", "needs chats:list or bots:wake or conversations:read"),
    ],
)
@pytest.mark.parametrize("sse", [{}, SSE])
@pytest.mark.asyncio
async def test_an_app_without_chats_list_or_bots_wake_is_refused_its_instance_stream(
    client, monkeypatch, scopes, said, sse
) -> None:
    conversations = client.app[CONVERSATIONS_KEY]

    def _no_read(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("a refused caller must not reach the instance stream")

    monkeypatch.setattr(events, "_instance_stream", _no_read)
    response, body = await _get(client, {**_as_grant(scopes=scopes), **sse}, since=0, wait=30)
    error = _contract_error(response, body, 403, "insufficient_scope")
    # The route's row refuses a token with none of its scopes first; past it, the
    # stream asks for one of the classes the instance stream sends.
    assert error["message"] == said
    assert conversations.events.waits == {}


AS_LISTER = _as_grant(scopes="chats:list")
AS_OTHER_LISTER = _as_grant(OTHER_GRANT, "chats:list")


def _chat_turn(client, *keys: str, turn: int = 1) -> None:
    client.app[CONVERSATIONS_KEY].instance.announce(
        "chat.turn.completed",
        None,
        keys=keys,
        chat="chat_" + "a" * 32,
        turn=turn,
        result="completed",
    )


@pytest.mark.asyncio
async def test_a_chat_list_app_reads_its_own_instance_stream_alone(client, judged_again) -> None:
    _chat_turn(client, events.OWNER_STREAM, GRANT, turn=1)
    _chat_turn(client, events.OWNER_STREAM, OTHER_GRANT, turn=2)
    _chat_turn(client, events.OWNER_STREAM, GRANT, OTHER_GRANT, turn=3)
    response, mine = await _get(client, AS_LISTER, since=0)
    assert response.status == 200
    assert [(e["seq"], e["data"]["turn"]) for e in mine["events"]] == [(1, 1), (2, 3)]
    judged_again["found"] = _credential(OTHER_GRANT)
    response, theirs = await _get(client, AS_OTHER_LISTER, since=0)
    assert [(e["seq"], e["data"]["turn"]) for e in theirs["events"]] == [(1, 2), (2, 3)]
    response, owners = await _get(client, AS_OWNER, since=0)
    assert [e["data"]["turn"] for e in owners["events"]] == [1, 2, 3]
    # One event, one id, in every stream it is written to.
    assert mine["events"][1]["event_id"] == theirs["events"][1]["event_id"]


@pytest.mark.asyncio
async def test_a_wake_app_reads_the_ends_of_its_own_wakes_alone(client) -> None:
    log = client.app[CONVERSATIONS_KEY].instance
    for key, ref in ((GRANT, "m1"), (OTHER_GRANT, "m2"), (events.OWNER_STREAM, "m3")):
        log.announce(
            "bot.turn.completed", None, keys=(key,), bot="writer", wake_ref=ref, result="completed"
        )
    response, mine = await _get(client, _as_grant(scopes="bots:wake"), since=0)
    assert response.status == 200
    assert [(e["type"], e["data"]) for e in mine["events"]] == [
        ("bot.turn.completed", {"bot": "writer", "wake_ref": "m1", "result": "completed"})
    ]
    assert mine["events"][0]["conversation"] is None


def _chat_list_events(client, *keys: str) -> list[str]:
    log = client.app[CONVERSATIONS_KEY].instance
    chat = "chat_" + "a" * 32
    payloads = {
        "chat.created": {"status": "idle"},
        "chat.updated": {"changed": ["status"], "status": "running"},
        "chat.closed": {},
        "chat.turn.started": {"turn": 1},
    }
    for kind, data in payloads.items():
        log.announce(kind, None, keys=keys, chat=chat, **data)
    return list(payloads)


@pytest.mark.parametrize("scopes", ["chats:list", "bots:wake"])
@pytest.mark.parametrize("sse", [{}, SSE])
@pytest.mark.asyncio
async def test_chat_list_event_reads_require_chats_list_in_json_and_sse(
    client, scopes, sse
) -> None:
    kinds = _chat_list_events(client, GRANT)
    # A different grant's lines must not appear on this grant's stream.
    _chat_list_events(client, OTHER_GRANT)
    headers = {**_as_grant(scopes=scopes), **sse}
    expected = kinds if scopes == "chats:list" else []
    if sse:
        response = await client.get(PATH, params={"since": "0"}, headers=headers)
        assert response.status == 200, await response.text()
        try:
            stream = _Stream(response)
            assert await stream.frame() == "id: 0"
            if expected:
                sent = await stream.events(len(expected))
                assert [event["type"] for event in sent] == expected
                assert [event["seq"] for event in sent] == [1, 2, 3, 4]
            else:
                # The next frame advances past every hidden line, with no event.
                assert await stream.frame() == "id: 4"
        finally:
            response.close()
    else:
        response, page = await _get(client, headers, since=0)
        assert response.status == 200
        assert [event["type"] for event in page["events"]] == expected
        assert (page["latest_seq"], page["has_more"]) == (4, False)


def _one_of_each_type(client) -> None:
    log = client.app[CONVERSATIONS_KEY].instance
    _chat_list_events(client, GRANT)
    _chat_turn(client, events.OWNER_STREAM, GRANT, turn=1)
    log.announce(
        "bot.turn.completed", None, keys=(GRANT,), bot="writer", wake_ref="m1", result="completed"
    )
    for kind in events.RESPONSE_ENDS:
        log.announce(kind, None, keys=(GRANT,), response="resp_" + "0" * 32, status=kind[9:])


@pytest.mark.parametrize("kind", sorted(events.INSTANCE_EVENT_SCOPES))
@pytest.mark.parametrize("sse", [{}, SSE])
@pytest.mark.asyncio
async def test_a_token_is_sent_only_the_instance_event_types_of_the_scopes_it_holds(
    client, kind, sse
) -> None:
    # A token refreshed down to one scope reads a stream its grant filled for both.
    _one_of_each_type(client)
    scope = events.INSTANCE_EVENT_SCOPES[kind]
    others = [s for s in events.INSTANCE_SCOPES if s != scope]
    for held, sent in (
        (scope, sorted(k for k, s in events.INSTANCE_EVENT_SCOPES.items() if s == scope)),
        (" ".join([scope, *others]), sorted(events.INSTANCE_EVENT_SCOPES)),
    ):
        if sse:
            response = await client.get(
                PATH, params={"since": "0"}, headers={**_as_grant(scopes=held), **SSE}
            )
            assert response.status == 200, await response.text()
            stream = _Stream(response)
            assert await stream.frame() == "id: 0"
            seen = [(await stream.frame()) for _ in sent]
            assert (
                sorted(
                    next(line for line in frame.splitlines() if line.startswith("event: "))[7:]
                    for frame in seen
                )
                == sent
            )
            response.close()
        else:
            response, page = await _get(client, _as_grant(scopes=held), since=0)
            assert response.status == 200
            assert sorted(e["type"] for e in page["events"]) == sent
    # Without either scope the stream is refused, whatever else the token holds.
    response, body = await _get(client, _as_grant(scopes="instance:read"), since=0)
    _contract_error(response, body, 403, "insufficient_scope")


@pytest.mark.asyncio
async def test_events_of_types_a_token_lacks_move_its_cursor_and_has_more(client) -> None:
    for turn in range(1, 4):
        _chat_turn(client, events.OWNER_STREAM, GRANT, turn=turn)
    log = client.app[CONVERSATIONS_KEY].instance
    for ref in ("m1", "m2"):
        log.announce(
            "bot.turn.completed", None, keys=(GRANT,), bot="w", wake_ref=ref, result="completed"
        )
    as_waker = _as_grant(scopes="bots:wake")

    response, page = await _get(client, as_waker, since=0, limit=1)
    assert [(e["seq"], e["data"]["wake_ref"]) for e in page["events"]] == [(4, "m1")]
    assert page["has_more"] is True and page["latest_seq"] == 5
    response, page = await _get(client, as_waker, since=4, limit=1)
    assert [(e["seq"], e["data"]["wake_ref"]) for e in page["events"]] == [(5, "m2")]
    assert page["has_more"] is False
    response, page = await _get(client, _as_grant(scopes="chats:list"), since=3, limit=5)
    assert (page["events"], page["has_more"]) == ([], False)


AS_WAKER = _as_grant(scopes="bots:wake")


def _hidden_run(client, count: int = 4) -> event_records.EventLog:
    """*count* events of a type a ``bots:wake`` token is not sent, on its grant's stream."""
    for turn in range(1, count + 1):
        _chat_turn(client, GRANT, turn=turn)
    return client.app[CONVERSATIONS_KEY].instance


def _drop_all_but_the_newest(client, monkeypatch) -> None:
    """Write one more hidden event into a stream of four equal lines, with a cap that
    makes the write drop the oldest three: the stream keeps ``seq`` 4 and 5."""
    log = client.app[CONVERSATIONS_KEY].instance
    lines = log._path(GRANT).read_bytes().splitlines(keepends=True)
    assert len(lines) == 4 and len({len(line) for line in lines}) == 1
    monkeypatch.setattr(event_records, "MAX_FILE_BYTES", 5 * len(lines[0]) - 1)
    _chat_turn(client, GRANT, turn=5)
    assert log.events_after(GRANT, None, 0)["oldest_seq"] == 4
    # A cursor below the drop is told to resync: the drop is real.
    with pytest.raises(event_records.Resync):
        log.events_after(GRANT, 0, 1)


def _count_looked_at(log, monkeypatch) -> list[int]:
    """The number of events after the cursor that each read of *log* that names one judges."""
    looked: list[int] = []
    real = log.events_after

    def counting(key: str, since: int | None, limit: int, sent: Any) -> dict[str, Any]:
        seen: list[str] = []
        page = real(key, since, limit, lambda kind: seen.append(kind) or sent(kind))
        if since is not None:
            looked.append(len(seen))
        return page

    monkeypatch.setattr(log, "events_after", counting)
    return looked


@pytest.mark.asyncio
async def test_a_narrowed_tokens_sse_reconnect_passes_over_dropped_events_it_was_not_sent(
    client, monkeypatch
) -> None:
    _hidden_run(client)
    response = await client.get(PATH, params={"since": "0"}, headers={**AS_WAKER, **SSE})
    assert response.status == 200, await response.text()
    stream = _Stream(response)
    assert await stream.frame() == "id: 0"
    # No event: only the client's last event id moves past the run it is not sent.
    assert await stream.frame() == "id: 4"
    response.close()

    _drop_all_but_the_newest(client, monkeypatch)
    resumed = await client.get(PATH, headers={**AS_WAKER, **SSE, "Last-Event-ID": "4"})
    assert resumed.status == 200, await resumed.text()
    stream = _Stream(resumed)
    assert await stream.frame() == "id: 4"
    assert await stream.frame() == "id: 5"
    resumed.close()


@pytest.mark.asyncio
async def test_a_narrowed_tokens_poll_continues_from_latest_seq_past_dropped_events(
    client, monkeypatch
) -> None:
    _hidden_run(client)
    response, page = await _get(client, AS_WAKER, since=0)
    assert response.status == 200
    assert (page["events"], page["has_more"], page["latest_seq"]) == ([], False, 4)
    assert set(page) == {"events", "latest_seq", "oldest_seq", "has_more"}

    _drop_all_but_the_newest(client, monkeypatch)
    response, page = await _get(client, AS_WAKER, since=4)
    assert response.status == 200, page
    assert (page["events"], page["has_more"], page["latest_seq"]) == ([], False, 5)


@pytest.mark.asyncio
async def test_a_narrowed_tokens_reads_look_at_a_hidden_run_once(client, monkeypatch) -> None:
    log = _hidden_run(client)
    looked = _count_looked_at(log, monkeypatch)
    # One look at the stream per request, however small the page.
    response, page = await _get(client, AS_WAKER, since=0, limit=1)
    assert (response.status, page["events"], page["latest_seq"]) == (200, [], 4)
    assert looked == [4]
    response, page = await _get(client, AS_WAKER, since=page["latest_seq"], limit=1)
    assert looked == [4, 0]

    looked.clear()
    response = await client.get(PATH, params={"since": "0"}, headers={**AS_WAKER, **SSE})
    assert response.status == 200, await response.text()
    stream = _Stream(response)
    assert await stream.frame() == "id: 0"
    assert await stream.frame() == "id: 4"
    log.announce(
        "bot.turn.completed", None, keys=(GRANT,), bot="w", wake_ref="m1", result="completed"
    )
    assert (await stream.event())["seq"] == 5
    # The second read of the open stream starts past the run: it looks at the new event.
    assert looked == [4, 1]
    response.close()


@pytest.mark.asyncio
async def test_a_token_holding_every_instance_scope_reads_the_whole_stream(client) -> None:
    log = client.app[CONVERSATIONS_KEY].instance
    for turn, ref in ((1, "m1"), (2, "m2"), (3, "m3")):
        _chat_turn(client, GRANT, turn=turn)
        log.announce(
            "bot.turn.completed", None, keys=(GRANT,), bot="w", wake_ref=ref, result="completed"
        )
    every = _as_grant(scopes=" ".join(events.INSTANCE_SCOPES))
    for since, limit in ((0, 1), (0, 2), (0, 100), (2, 1), (3, 3), (5, 100), (6, 100)):
        response, page = await _get(client, every, since=since, limit=limit)
        assert response.status == 200
        assert page == log.events_after(GRANT, since, limit), (since, limit)

    response = await client.get(PATH, params={"since": "0"}, headers={**every, **SSE})
    assert response.status == 200, await response.text()
    stream = _Stream(response)
    assert await stream.frame() == "id: 0"
    assert [event["seq"] for event in await stream.events(6)] == list(range(1, 7))
    _chat_turn(client, GRANT, turn=4)
    # The next frame is the next event: no frame of only an id between them.
    assert (await stream.event())["seq"] == 7
    response.close()


@pytest.mark.asyncio
async def test_a_chat_list_apps_instance_stream_waits_and_streams(client) -> None:
    log = client.app[CONVERSATIONS_KEY].instance
    waiting = asyncio.ensure_future(_get(client, AS_LISTER, since=0, wait=30))
    await async_wait_until(lambda: _log(client).waits == {GRANT: 1})
    _chat_turn(client, events.OWNER_STREAM, GRANT)
    response, page = await await_until(waiting, what="the waiting request")
    assert response.status == 200 and len(page["events"]) == 1
    response = await client.get(PATH, params={"since": "1"}, headers={**AS_LISTER, **SSE})
    assert response.status == 200, await response.text()
    stream = _Stream(response)
    assert await stream.frame() == "id: 1"
    _chat_turn(client, events.OWNER_STREAM, GRANT, turn=2)
    assert "chat.turn.completed" in await stream.frame()
    stream.response.close()
    await async_wait_until(lambda: _log(client).waits == {})
    assert log.events_after(GRANT, None, 0)["latest_seq"] == 2


@pytest.mark.parametrize(
    ("found", "reason"), [(_credential(paused=True), ""), (None, la.REVOKED), (None, la.EXPIRED)]
)
@pytest.mark.asyncio
async def test_an_open_instance_stream_ends_when_its_grant_is_paused_or_revoked(
    client, judged_again, found, reason
) -> None:
    response = await client.get(PATH, params={"since": "0"}, headers={**AS_LISTER, **SSE})
    assert response.status == 200, await response.text()
    stream = _Stream(response)
    assert await stream.frame() == "id: 0"
    judged_again.update(found=found, reason=reason)
    _chat_turn(client, events.OWNER_STREAM, GRANT)
    # Checked before the batch: the event written after the pause is never a frame.
    await stream.ended()
    await async_wait_until(lambda: _log(client).waits == {})


TURN_SCOPES = "responses:write bots:chat"


def _narrowed(scopes: str) -> LocalCredential:
    """The credential of a grant whose App update left it *scopes*."""
    return replace(_credential(), scopes=frozenset(scopes.split()))


def _end(client) -> None:
    client.app[CONVERSATIONS_KEY].instance.announce(
        "response.completed", None, keys=(GRANT,), response=RESP, status="completed"
    )


@pytest.mark.asyncio
async def test_a_waiting_poll_is_refused_the_end_whose_scope_an_update_took_away(
    client, judged_again
) -> None:
    held = f"{TURN_SCOPES} conversations:read"
    judged_again["found"] = _narrowed(held)
    waiting = asyncio.ensure_future(_get(client, _as_grant(scopes=held), since=0, wait=30))
    await async_wait_until(lambda: _log(client).waits == {GRANT: 1})
    judged_again["found"] = _narrowed(TURN_SCOPES)
    _end(client)
    response, body = await await_until(waiting, what="the waiting request")
    _contract_error(response, body, 403, "insufficient_scope")
    assert "events" not in body and RESP not in str(body)
    assert _log(client).waits == {}


@pytest.mark.asyncio
async def test_an_open_stream_ends_before_the_end_whose_scope_an_update_took_away(
    client, judged_again
) -> None:
    held = f"{TURN_SCOPES} conversations:read"
    judged_again["found"] = _narrowed(held)
    response = await client.get(
        PATH, params={"since": "0"}, headers={**_as_grant(scopes=held), **SSE}
    )
    assert response.status == 200, await response.text()
    stream = _Stream(response)
    assert await stream.frame() == "id: 0"
    judged_again["found"] = _narrowed(TURN_SCOPES)
    _end(client)
    await stream.ended()
    await async_wait_until(lambda: _log(client).waits == {})


@pytest.mark.parametrize("left", [f"{TURN_SCOPES} conversations:read", "conversations:read"])
@pytest.mark.parametrize("sse", [False, True])
@pytest.mark.asyncio
async def test_an_open_read_goes_on_when_no_scope_it_uses_was_taken_away(
    client, judged_again, left, sse
) -> None:
    # Nothing changed, or only scopes that choose no event of the instance stream.
    held = f"{TURN_SCOPES} conversations:read"
    judged_again["found"] = _narrowed(held)
    if not sse:
        waiting = asyncio.ensure_future(_get(client, _as_grant(scopes=held), since=0, wait=30))
        await async_wait_until(lambda: _log(client).waits == {GRANT: 1})
        judged_again["found"] = _narrowed(left)
        _end(client)
        response, page = await await_until(waiting, what="the waiting request")
        assert response.status == 200
        assert [event["response"] for event in page["events"]] == [RESP]
        return
    response = await client.get(
        PATH, params={"since": "0"}, headers={**_as_grant(scopes=held), **SSE}
    )
    assert response.status == 200, await response.text()
    stream = _Stream(response)
    assert await stream.frame() == "id: 0"
    judged_again["found"] = _narrowed(left)
    for _ in range(2):
        _end(client)
        assert "response.completed" in await stream.frame()
    response.close()
    await async_wait_until(lambda: _log(client).waits == {})


@pytest.mark.asyncio
async def test_a_waiting_poll_of_a_conversation_is_refused_once_conversations_read_is_gone(
    client, judged_again
) -> None:
    conversation = await _turn(client, AS_APP)
    log = _log(client)
    latest = log.events_after(conversation, None, 0)["latest_seq"]
    waiting = asyncio.ensure_future(
        _get(client, AS_APP, conversation=conversation, since=latest, wait=30)
    )
    await async_wait_until(lambda: log.waits == {GRANT: 1})
    judged_again["found"] = _narrowed(TURN_SCOPES)
    log.append(conversation, event_records.TURN_COMPLETED, RESP, result="completed")
    response, body = await await_until(waiting, what="the waiting request")
    _contract_error(response, body, 403, "insufficient_scope")
    assert "events" not in body and log.waits == {}


@pytest.mark.asyncio
async def test_an_open_conversation_stream_ends_once_conversations_read_is_gone(
    client, judged_again
) -> None:
    conversation = await _turn(client, AS_APP)
    log = _log(client)
    latest = log.events_after(conversation, None, 0)["latest_seq"]
    stream = await _open(client, conversation, AS_APP, since=latest)
    assert await stream.frame() == f"id: {latest}"
    judged_again["found"] = _narrowed(TURN_SCOPES)
    log.append(conversation, event_records.TURN_COMPLETED, RESP, result="completed")
    await stream.ended()
    await async_wait_until(lambda: log.waits == {})


@pytest.mark.parametrize("sse", [False, True])
@pytest.mark.parametrize("reader", ["app", "owner"])
@pytest.mark.asyncio
async def test_an_open_conversation_read_goes_on_without_the_scopes_it_does_not_use(
    client, judged_again, reader, sse
) -> None:
    # The app keeps conversations:read alone. The owner holds no credential to judge, so
    # one that lost every scope changes nothing for them.
    headers, who = (AS_APP, GRANT) if reader == "app" else (AS_OWNER, events.OWNER_COUNT)
    conversation = await _turn(client, headers)
    log = _log(client)
    latest = log.events_after(conversation, None, 0)["latest_seq"]
    left = _narrowed("conversations:read" if reader == "app" else "")
    if sse:
        stream = await _open(client, conversation, headers, since=latest)
        assert await stream.frame() == f"id: {latest}"
        judged_again["found"] = left
        for _ in range(2):
            log.append(conversation, event_records.TURN_COMPLETED, RESP, result="completed")
            assert "turn.completed" in await stream.frame()
        return
    waiting = asyncio.ensure_future(
        _get(client, headers, conversation=conversation, since=latest, wait=30)
    )
    await async_wait_until(lambda: log.waits == {who: 1})
    judged_again["found"] = left
    log.append(conversation, event_records.TURN_COMPLETED, RESP, result="completed")
    response, page = await await_until(waiting, what="the waiting request")
    assert response.status == 200 and len(page["events"]) == 1


async def _read_that_loses(client, judged_again, monkeypatch, which: str, left: str):
    """The query of a read of the *which* stream, how to write that stream one event,
    and ``arm``: from its call on, the scopes left are *left* once a read of the stream
    has begun, so a check made before that read says nothing about them after it."""
    records = client.app[CONVERSATIONS_KEY]
    if which == "instance":
        log, key, query = records.instance, GRANT, {}

        def write() -> None:
            _end(client)

    else:
        key = await _turn(client, AS_APP)
        log, query = records.events, {"conversation": key}

        def write() -> None:
            log.append(key, event_records.TURN_COMPLETED, RESP, result="completed")

    judged_again["found"] = _narrowed(READER)
    real, armed = log.events_after, []

    def reading(*args: Any, **kwargs: Any) -> Any:
        if armed:
            judged_again["found"] = _narrowed(left)
        return real(*args, **kwargs)

    monkeypatch.setattr(log, "events_after", reading)
    query["since"] = real(key, None, 0)["latest_seq"]
    return query, write, lambda: armed.append(True)


def _read_rows(monkeypatch) -> list[str]:
    """What the reads' own audit rows name from now on."""
    rows: list[str] = []

    async def row(_request: Any, _operation: str, resources: str, error: str = "") -> None:
        rows.append(error or resources)

    monkeypatch.setattr(events, "audit", row)
    return rows


READS = [("instance", False), ("instance", True), ("conversation", False), ("conversation", True)]


@pytest.mark.parametrize(("which", "waits"), READS)
@pytest.mark.parametrize("left", [TURN_SCOPES, READER])
@pytest.mark.asyncio
async def test_a_page_is_judged_after_its_read(
    client, judged_again, monkeypatch, which, waits, left
) -> None:
    """The scope goes while the page is being read: the page is not sent. A read whose
    credential keeps its scopes is answered its event. Only that one has an ``allowed`` row."""
    query, write, arm = await _read_that_loses(client, judged_again, monkeypatch, which, left)
    rows = _read_rows(monkeypatch)
    if waits:
        asked = asyncio.ensure_future(_get(client, AS_APP, wait=30, **query))
        await async_wait_until(lambda: _log(client).waits == {GRANT: 1})
        arm()
        write()
        response, body = await await_until(asked, what="the waiting request")
    else:
        write()
        arm()
        response, body = await _get(client, AS_APP, wait=30, **query)
    if left == READER:
        assert response.status == 200
        assert [event["response"] for event in body["events"]] == [RESP]
        assert len(rows) == 1 and rows[0].endswith(" found=yes")
    else:
        _contract_error(response, body, 403, "insufficient_scope")
        assert RESP not in str(body) and "latest_seq" not in str(body)
        assert rows == []
    assert _log(client).waits == {}


@pytest.mark.parametrize("which", ["instance", "conversation"])
@pytest.mark.parametrize("left", [TURN_SCOPES, READER])
@pytest.mark.asyncio
async def test_a_page_is_judged_again_after_the_routes_own_row(
    client, judged_again, monkeypatch, which, left
) -> None:
    """The route's row passes on any one scope, and may wait for an App update that takes
    the stream's scope: the page is not sent."""
    query, write, _arm = await _read_that_loses(client, judged_again, monkeypatch, which, left)

    async def settles(*_args: Any, **_kwargs: Any) -> None:
        judged_again["found"] = _narrowed(left)

    monkeypatch.setattr(crew_api_owner, "route_refusal_now", settles)
    write()
    response, body = await _get(client, AS_APP, **query)
    if left == READER:
        assert response.status == 200
        assert [event["response"] for event in body["events"]] == [RESP]
    else:
        _contract_error(response, body, 403, "insufficient_scope")
        assert RESP not in str(body) and "latest_seq" not in str(body)


@pytest.mark.parametrize("which", ["instance", "conversation"])
@pytest.mark.parametrize("sse", [{}, SSE])
@pytest.mark.parametrize("asks", ["empty", "ahead"])
@pytest.mark.asyncio
async def test_no_cursor_is_told_to_a_read_that_lost_its_scope(
    client, judged_again, monkeypatch, which, sse, asks
) -> None:
    """An empty page, the ``410`` of a cursor ahead of the stream and the first ``id:`` of
    an SSE stream all name the stream's newest ``seq``: each is judged after the read."""
    query, _write, arm = await _read_that_loses(
        client, judged_again, monkeypatch, which, TURN_SCOPES
    )
    since = query.pop("since")
    if asks == "ahead":
        query["since"] = since + 5
    rows = _read_rows(monkeypatch)
    arm()
    response, body = await _get(client, {**AS_APP, **sse}, **query)
    _contract_error(response, body, 403, "insufficient_scope")
    assert "latest_seq" not in str(body)
    assert rows == []  # the refused credential's own row says it was denied
    assert _log(client).waits == {}


@pytest.fixture
def real_grant(client, grants, tmp_path, monkeypatch) -> tuple[la.LocalAuthorization, dict]:
    """A real grant record that holds ``chats:list``, on the app's own instance log,
    judged again by that record."""
    from test_crew_api_chats import _grant as _chat_grant
    from test_local_authorization import Clock

    monkeypatch.setattr(la, "sel", lambda: Mock(spec=["log_api_access"]))
    monkeypatch.setattr(crew_api_auth, "sel", lambda: Mock(spec=["log_api_access"]))
    clock = Clock()
    record = la.LocalAuthorization(
        tmp_path / "real-grants" / "state.json",
        b"k" * 32,
        clock,
        instance_events=client.app[CONVERSATIONS_KEY].instance,
    )
    grants.verify = record.verify
    grants.refused_as = record.refused_as
    return record, _chat_grant(record, clock)


def _as_real(tokens: dict) -> dict[str, str]:
    return {
        **_as_grant(tokens["grant_id"], "chats:list"),
        "Authorization": f"Bearer {tokens['access_token']}",
    }


@pytest.mark.asyncio
async def test_a_wait_on_a_stream_its_revoke_removes_is_answered_401_at_once(
    client, real_grant
) -> None:
    record, tokens = real_grant
    log = client.app[CONVERSATIONS_KEY].instance
    _chat_turn(client, events.OWNER_STREAM, tokens["grant_id"])
    waiting = asyncio.ensure_future(_get(client, _as_real(tokens), since=1, wait=30))
    await async_wait_until(lambda: _log(client).waits == {tokens["grant_id"]: 1})
    assert record.revoke_grant(tokens["grant_id"], caller="U_HOST_OWNER") is True
    # On the event loop the revoke does not wait for the removal, which follows it.
    await async_wait_until(lambda: not log._path(tokens["grant_id"]).exists())
    # The removal wakes the wait, well before its 30 seconds.
    # The bound sits under the wait's own 30 s, so only the removal's wake passes.
    response, body = await await_until(
        waiting, timeout=10, what="the waiting request"  # flake-ok: under the wait's 30 s
    )
    _contract_error(response, body, 401, "token_revoked")
    assert "events" not in body
    await async_wait_until(lambda: _log(client).waits == {})


@pytest.mark.asyncio
async def test_an_open_stream_its_revoke_removes_ends_at_once_with_no_frame(
    client, real_grant, monkeypatch
) -> None:
    from kiro_crew.dashboard import crew_api_event_sse as event_sse

    # No keepalive comes in this test: only the removal's wake can end the stream.
    monkeypatch.setattr(event_sse, "HEARTBEAT_SECS", 3600.0)  # flake-ok: keepalive never fires
    record, tokens = real_grant
    _chat_turn(client, events.OWNER_STREAM, tokens["grant_id"])
    response = await client.get(PATH, params={"since": "1"}, headers={**_as_real(tokens), **SSE})
    assert response.status == 200, await response.text()
    stream = _Stream(response)
    assert await stream.frame() == "id: 1"
    assert record.revoke_grant(tokens["grant_id"], caller="U_HOST_OWNER") is True
    # The read after the wake finds no stream: a cursor past it, and a credential that
    # fails, so the stream closes with no frame, not even the resync error.
    await stream.ended()
    await async_wait_until(lambda: _log(client).waits == {})


# -- each caller's own count ----------------------------------------------------------


@pytest.mark.asyncio
async def test_one_apps_streams_never_refuse_another_caller(
    client, monkeypatch, judged_again
) -> None:
    assert events.MAX_WAITING == 10
    monkeypatch.setattr(events, "MAX_WAITING", 2)
    mine = await _turn(client, AS_APP)
    others = await _turn(client, AS_OTHER_APP)
    owners = await _turn(client, AS_OWNER)
    log = _log(client)

    held = [await _open(client, mine, AS_APP) for _ in range(2)]
    assert log.waits == {GRANT: 2}
    for headers, query in ((AS_APP, {"since": 99, "wait": 30}), ({**AS_APP, **SSE}, {})):
        response, body = await _get(client, headers, conversation=mine, **query)
        if "wait" in query:
            # A cursor that cannot be continued from is answered before any count.
            assert response.status == 410
            latest = body["error"]["latest_seq"]
            response, body = await _get(client, AS_APP, conversation=mine, since=latest, wait=30)
        error = _contract_error(response, body, 429, "concurrency_limit")
        assert (error["limit"], response.headers["Retry-After"]) == ("event_streams", "1")

    judged_again["found"] = _credential(OTHER_GRANT)
    theirs = await _open(client, others, AS_OTHER_APP)
    owner = await _open(client, owners, AS_OWNER)
    assert log.waits == {GRANT: 2, OTHER_GRANT: 1, events.OWNER_COUNT: 1}
    for stream in (*held, theirs, owner):
        stream.response.close()
    await async_wait_until(lambda: log.waits == {})


# -- a grant paused or revoked while the request is open --------------------------------


@pytest.mark.parametrize(
    ("found", "reason"), [(_credential(paused=True), ""), (None, la.REVOKED), (None, la.EXPIRED)]
)
@pytest.mark.asyncio
async def test_an_open_stream_ends_and_sends_nothing_written_after(
    client, judged_again, found, reason
) -> None:
    conversation = await _turn(client, AS_APP)
    log = _log(client)
    latest = log.events_after(conversation, None, 0)["latest_seq"]
    stream = await _open(client, conversation, AS_APP, since=latest)
    assert await stream.frame() == f"id: {latest}"

    judged_again.update(found=found, reason=reason)
    log.append(conversation, event_records.TURN_COMPLETED, RESP, result="completed")
    # Checked before the batch: the event written after the pause is never a frame.
    await stream.ended()
    await async_wait_until(lambda: log.waits == {})


@pytest.mark.asyncio
async def test_an_open_stream_ends_for_a_token_another_grant_answers(client, judged_again) -> None:
    conversation = await _turn(client, AS_APP)
    log = _log(client)
    stream = await _open(client, conversation, AS_APP)
    await stream.frame()
    judged_again["found"] = _credential(OTHER_GRANT)
    log.append(conversation, event_records.TURN_COMPLETED, RESP, result="completed")
    await stream.ended()


@pytest.mark.parametrize(
    ("found", "reason", "status", "code"),
    [
        (_credential(paused=True), "", 403, "grant_paused"),
        (None, la.REVOKED, 401, "token_revoked"),
        (None, la.EXPIRED, 401, "invalid_token"),
        (None, "", 401, "invalid_token"),
    ],
)
@pytest.mark.asyncio
async def test_a_wait_answers_what_the_credential_gets_now(
    client, judged_again, found, reason, status, code
) -> None:
    conversation = await _turn(client, AS_APP)
    log = _log(client)
    latest = log.events_after(conversation, None, 0)["latest_seq"]
    waiting = asyncio.ensure_future(
        _get(client, AS_APP, conversation=conversation, since=latest, wait=30)
    )
    await async_wait_until(lambda: log.waits == {GRANT: 1})
    judged_again.update(found=found, reason=reason)
    log.append(conversation, event_records.TURN_COMPLETED, RESP, result="completed")
    response, body = await await_until(waiting, what="the waiting request")
    assert (response.status, body["error"]["code"]) == (status, code)
    assert "events" not in body and log.waits == {}


@pytest.mark.asyncio
async def test_the_owners_wait_is_not_judged_as_an_app(client, judged_again) -> None:
    conversation = await _turn(client, AS_OWNER)
    log = _log(client)
    latest = log.events_after(conversation, None, 0)["latest_seq"]
    judged_again.update(found=None, reason=la.REVOKED)
    waiting = asyncio.ensure_future(
        _get(client, AS_OWNER, conversation=conversation, since=latest, wait=30)
    )
    await async_wait_until(lambda: log.waits == {events.OWNER_COUNT: 1})
    log.append(conversation, event_records.TURN_COMPLETED, RESP, result="completed")
    response, page = await await_until(waiting, what="the waiting request")
    assert response.status == 200 and len(page["events"]) == 1


@pytest.mark.asyncio
async def test_the_handlers_audit_row_names_ids_only(client, monkeypatch) -> None:
    conversation = await _turn(client, AS_APP)
    trail = Mock(spec=["log_api_access"])
    monkeypatch.setattr(conversations, "sel", lambda: trail)
    monkeypatch.setattr(events, "sel", lambda: trail)
    rows = trail.log_api_access
    response, _page = await _get(client, AS_APP, conversation=conversation, since=0)
    assert response.status == 200
    (row,) = [c.kwargs for c in rows.call_args_list if c.kwargs["operation"] == events.OPERATION]
    assert row["caller"] == f"app:{GRANT}"
    assert row["resources"] == f"conversation={conversation} found=yes"
    rows.reset_mock()
    response, _body = await _get(client, _as_grant(scopes="bots:wake"), conversation=conversation)
    assert response.status == 403
    (row,) = [c.kwargs for c in rows.call_args_list if c.kwargs["operation"] == events.OPERATION]
    assert (row["outcome"], row["resources"], row["error"]) == (
        "denied",
        "stream=conversation",
        "insufficient_scope",
    )


# -- the second judgement, against a real grant record ----------------------------------


def _admitted(store, token: str):
    request = make_mocked_request("GET", PATH, headers=_bearer(token))
    request[CREDENTIAL_KEY] = store.verify(token)
    assert request[CREDENTIAL_KEY] is not None
    return request


@pytest.fixture
def direct(monkeypatch) -> None:
    monkeypatch.setattr(crew_api_auth, "is_direct_local_request", lambda _request: True)
    monkeypatch.setattr(crew_api_auth, "published_relay_caller", lambda _request: None)


@pytest.mark.asyncio
async def test_a_credential_that_still_holds_is_not_refused(store, clock, audit, direct) -> None:
    tokens = _grant(store, clock, scope="conversations:read")
    request = _admitted(store, tokens["access_token"])
    assert await crew_api_auth.app_credential_refusal_for(request, ()) is None
    # A request with no app credential is its own admission's to judge.
    assert (
        await crew_api_auth.app_credential_refusal_for(make_mocked_request("GET", PATH), ()) is None
    )


@pytest.mark.asyncio
async def test_a_paused_then_resumed_grant_is_judged_as_it_is_now(
    store, clock, audit, direct
) -> None:
    tokens = _grant(store, clock, scope="conversations:read")
    request = _admitted(store, tokens["access_token"])
    assert store.update(tokens["grant_id"], pause=True, bots=None, caller="U_HOST_OWNER")
    refused = await crew_api_auth.app_credential_refusal_for(request, ())
    assert refused is not None and (refused.status, _error(refused)["code"]) == (
        403,
        "grant_paused",
    )
    audit.log_api_access.assert_called_once_with(
        caller=f"app:{tokens['grant_id']}",
        operation=crew_api_auth.APP_CREDENTIAL_OPERATION,
        outcome="denied",
        source="token_auth",
        resources=PATH,
        error="grant_paused",
        forwarded=False,
    )
    assert store.resume(tokens["grant_id"], caller="U_HOST_OWNER")
    assert await crew_api_auth.app_credential_refusal_for(request, ()) is None


@pytest.mark.parametrize("found", [None, _credential(OTHER_GRANT)])
@pytest.mark.asyncio
async def test_an_invalid_rechecked_credential_is_refused_and_audited(
    store, clock, audit, direct, monkeypatch, found
) -> None:
    tokens = _grant(store, clock, scope="conversations:read")
    request = _admitted(store, tokens["access_token"])
    monkeypatch.setattr(store, "verify", lambda _token, **_kw: found)
    monkeypatch.setattr(store, "refused_as", lambda _token: ("", ""))

    refused = await crew_api_auth.app_credential_refusal_for(request, ())
    assert refused is not None and (refused.status, _error(refused)["code"]) == (
        401,
        "invalid_token",
    )
    assert refused.headers["X-Auth-Required"] == "true"
    audit.log_api_access.assert_called_once_with(
        caller=f"app:{tokens['grant_id']}",
        operation=crew_api_auth.APP_CREDENTIAL_OPERATION,
        outcome="denied",
        source="token_auth",
        resources=PATH,
        error="token-invalid",
        forwarded=False,
    )


@pytest.mark.asyncio
async def test_a_revoked_grant_and_an_expired_token_are_401(store, clock, audit, direct) -> None:
    tokens = _grant(store, clock, scope="conversations:read")
    request = _admitted(store, tokens["access_token"])
    clock.now += la.ACCESS_TTL_SECS + 1
    refused = await crew_api_auth.app_credential_refusal_for(request, ())
    assert refused is not None and (refused.status, _error(refused)["code"]) == (
        401,
        "invalid_token",
    )

    tokens = _grant(store, clock, client_id="other-desktop", scope="conversations:read")
    request = _admitted(store, tokens["access_token"])
    assert store.revoke_grant(tokens["grant_id"], caller="U_HOST_OWNER")
    refused = await crew_api_auth.app_credential_refusal_for(request, ())
    assert refused is not None and (refused.status, _error(refused)["code"]) == (
        401,
        "token_revoked",
    )


# -- through token auth ---------------------------------------------------------------


@pytest.mark.parametrize(
    "scope", ["conversations:read", "instance:read", "bots:wake", "chats:list"]
)
@pytest.mark.asyncio
async def test_token_auth_lets_an_app_credential_through_to_the_events(
    store, clock, audit, scope
) -> None:
    token = _grant(store, clock, scope=scope)["access_token"]
    resp, _request, ran = await _send(path=PATH, headers=_bearer(token))
    assert (resp.status, ran) == (200, True)
    assert audit.log_api_access.call_args.kwargs["outcome"] == "allowed"


@pytest.mark.asyncio
async def test_token_auth_refuses_a_credential_with_none_of_the_scopes(store, clock, audit) -> None:
    token = _grant(store, clock, scope="responses:write")["access_token"]
    resp, _request, ran = await _send(path=PATH, headers=_bearer(token))
    assert (resp.status, ran, _error(resp)["code"]) == (403, False, "insufficient_scope")


@pytest.mark.asyncio
async def test_a_paused_grant_is_refused_on_the_events(store, clock, audit) -> None:
    tokens = _grant(store, clock, scope="conversations:read")
    assert store.update(tokens["grant_id"], pause=True, bots=None, caller="U_HOST_OWNER")
    resp, _request, ran = await _send(path=PATH, headers=_bearer(tokens["access_token"]))
    assert (resp.status, ran, _error(resp)["code"]) == (403, False, "grant_paused")


@pytest.mark.parametrize("sse", [{}, SSE])
@pytest.mark.asyncio
async def test_a_first_read_past_the_stream_is_audited_as_the_read_it_is(
    client, monkeypatch, sse
) -> None:
    conversation = await _turn(client, AS_APP)
    rows = _read_rows(monkeypatch)
    response, body = await _get(client, {**AS_APP, **sse}, conversation=conversation, since=999)
    assert (response.status, body["error"]["code"]) == (410, "resync_required")
    assert rows == [f"conversation={conversation} found=yes"]
