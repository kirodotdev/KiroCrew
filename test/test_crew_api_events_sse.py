"""``GET /v1/crew/events`` as Server-Sent Events: the frames, the cursor and the stream's end.

The route runs around the same stand-in for ``_run_chat`` as ``test_crew_api_responses.py``.
A wait for the next event is :func:`crew_api_event_sse.heard_within`; a test that needs
a keepalive replaces it, so no test sleeps.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any
from unittest.mock import MagicMock, Mock

import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state
from test_crew_api_conversations import _conversations, _create, _refusal
from test_crew_api_responses import AS_OWNER, ASK, CALLERS, MODEL, _ask, _identity, _Turn, _valid
from token_auth_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _make_request,
    _session_token,
    clear_nonces,
)

from kiro_crew.dashboard import crew_api_event_records as event_records
from kiro_crew.dashboard import crew_api_event_sse as event_sse
from kiro_crew.dashboard import crew_api_events as events
from kiro_crew.dashboard import crew_api_response_stream
from kiro_crew.dashboard import crew_api_responses as responses
from kiro_crew.dashboard.crew_api_event_records import Resync
from kiro_crew.dashboard.routes import crew_api
from kiro_crew.dashboard.token_auth import revoke_access_cookie, token_auth_middleware
from kiro_crew.testing.wait import async_wait_until, finished

PATH = "/v1/crew/events"
SSE = {"Accept": "text/event-stream"}
RESP = "resp_" + "2" * 32
#: What a turn of the stand-in writes to its conversation's stream.
TURN = ["turn.started", "message.created", "message.created", "turn.completed"]


@pytest.fixture(autouse=True)
def _hermetic_home(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))


@web.middleware
async def _token(request: web.Request, handler: Any) -> web.StreamResponse:
    """Stands in for token auth publishing the credential it let the request in with."""
    request["auth_token"] = request.headers.get("X-Test-Token", "")
    return await handler(request)


@pytest_asyncio.fixture
async def client(tmp_path, monkeypatch):
    """The route fixture of the POST /v1/responses tests, with the credential published."""
    audit = Mock(spec=["log_api_access", "log_tool_invocation"])
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: audit)
    monkeypatch.setattr(responses, "sel", lambda: audit)
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    state.push_slots_update = MagicMock()
    state.owner_id = AS_OWNER["X-Test-User"]

    async def _models() -> list[dict[str, Any]]:
        return [{"id": MODEL}]

    async def _signed_in(*_args: Any, **_kwargs: Any) -> bool:
        return False

    monkeypatch.setattr(responses, "usable_models_off_loop", _models)
    monkeypatch.setattr(responses, "rerun_signs_in_via_kiro_cli", _signed_in)
    turn = _Turn()
    monkeypatch.setattr(responses, "_run_chat", turn)
    app = web.Application(middlewares=[_identity, _token])
    app["state"] = state
    crew_api.register(app)
    async with TestClient(TestServer(app)) as test_client:
        test_client.turn = turn
        yield test_client


class _Stream:
    """One open SSE response, read a frame at a time."""

    def __init__(self, response: Any) -> None:
        self.response = response

    async def frame(self) -> str:
        """The next frame without its closing blank line; ``""`` once the stream ended."""
        raw = await finished(self.response.content.readuntil(b"\n\n"), what="the next frame")
        if not raw:
            return ""
        assert raw.endswith(b"\n\n"), raw
        return raw[:-2].decode("ascii")

    async def event(self) -> dict[str, Any]:
        """The next frame, which must be an event: its JSON, checked against its lines."""
        frame = await self.frame()
        lines = frame.split("\n")
        assert [line.split(": ", 1)[0] for line in lines] == ["id", "event", "data"], frame
        event = json.loads(lines[2].split(": ", 1)[1])
        assert lines[0] == f"id: {event['seq']}" and lines[1] == f"event: {event['type']}"
        _valid("Event", event)
        return event

    async def events(self, count: int) -> list[dict[str, Any]]:
        return [await self.event() for _ in range(count)]

    async def ended(self) -> None:
        assert await self.frame() == ""


async def _open(
    client, conversation_id: str, headers: dict[str, str] | None = None, **query: Any
) -> _Stream:
    response = await client.get(
        PATH,
        params={"conversation": conversation_id, **{k: str(v) for k, v in query.items()}},
        headers={**AS_OWNER, **SSE, **(headers or {})},
    )
    assert response.status == 200, await response.text()
    assert response.headers["Content-Type"].startswith("text/event-stream")
    assert response.headers["Cache-Control"] == "no-cache"
    assert response.headers["Crew-API-Version"] == "1.0"
    assert response.headers["X-Request-Id"]
    return _Stream(response)


async def _refused(client, conversation_id: str, headers: dict[str, str] | None = None, **query):
    response = await client.get(
        PATH,
        params={"conversation": conversation_id, **{k: str(v) for k, v in query.items()}},
        headers={**AS_OWNER, **SSE, **(headers or {})},
    )
    return response, await response.json()


async def _conversation_with_a_turn(client) -> str:
    _response, made = await _create(client)
    await _ask(client, {**ASK, "conversation": made["id"]})
    return made["id"]


def _log(client) -> event_records.EventLog:
    return _conversations(client).events


async def _no_stream_open(client) -> bool:
    return _log(client).waits == {} and not _log(client)._waiting


# ── the frames ───────────────────────────────────────────────────────────────


def _event(**data: Any) -> dict[str, Any]:
    return {
        "seq": 7,
        "event_id": "evt_" + "a" * 32,
        "type": "approval.decided",
        "conversation": "conv_" + "1" * 32,
        "response": RESP,
        "created_at": 1_800_000_000,
        "data": data,
    }


def test_an_event_is_one_frame_of_its_id_its_type_and_one_line_of_json() -> None:
    event = _event(approval_id="apr_1", state="allowed")
    frame = event_sse.event_frame(event)
    assert frame == (
        b"id: 7\nevent: approval.decided\ndata: " + json.dumps(event).encode() + b"\n\n"
    )


@pytest.mark.parametrize(
    "text",
    [
        "\n\nevent: turn.completed\ndata: {}",
        "a\rid: 99\r\rb",
        "a\r\n\r\nb",
        "\u2028\u2029\x85\x00",
        "ünïcödé 日本",
    ],
)
def test_no_text_an_event_carries_ends_its_line_or_starts_a_frame(text) -> None:
    frame = event_sse.event_frame(_event(reason=text, nested={"list": [text]}))
    body = frame[:-2]
    # Three lines, no CR anywhere, and the frame's one blank line is its end.
    assert body.count(b"\n") == 2 and b"\r" not in frame and b"\n\n" not in body
    assert frame.isascii()
    data = json.loads(body.split(b"\n")[2][len(b"data: ") :])
    assert data["data"] == {"reason": text, "nested": {"list": [text]}}


@pytest.mark.parametrize(
    "field",
    [{"type": "turn.started\nevent: x"}, {"type": "a\rb"}, {"seq": "7\nid: 8"}, {"seq": True}],
)
def test_a_type_or_id_that_is_not_one_line_is_never_written(field) -> None:
    with pytest.raises(ValueError):
        event_sse.event_frame({**_event(), **field})


def test_the_start_frame_holds_only_the_cursor_and_the_error_frame_no_id() -> None:
    assert event_sse.start_frame(12) == b"id: 12\n\n"
    frame = event_sse.error_frame(Resync(3, 9), "req_1")
    name, data = frame[:-2].decode().split("\n")
    assert name == "event: error"
    body = json.loads(data[len("data: ") :])
    _valid("Error", body)
    assert body["error"]["code"] == "resync_required"
    assert (body["error"]["oldest_seq"], body["error"]["latest_seq"]) == (3, 9)
    assert event_sse.KEEPALIVE == b": keepalive\n\n"


# ── the cursor ───────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_stream_starts_at_its_cursor_and_sends_what_comes_after_it(client) -> None:
    conversation = await _conversation_with_a_turn(client)
    stream = await _open(client, conversation, since=0)
    assert await stream.frame() == "id: 0"
    sent = await stream.events(4)
    assert [e["seq"] for e in sent] == [1, 2, 3, 4]
    assert [e["type"] for e in sent] == TURN
    # The JSON page holds the same events.
    response = await client.get(
        PATH, params={"conversation": conversation, "since": "0"}, headers=AS_OWNER
    )
    assert (await response.json())["events"] == sent
    stream.response.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("query", "header", "start"),
    [
        ({"since": 2}, None, 2),
        ({}, "2", 2),
        # On reconnect a browser asks for the same address, ``since`` included, and
        # sends the last id it read: the header is the cursor.
        ({"since": 0}, "2", 2),
        # An empty header is none.
        ({"since": 2}, "", 2),
    ],
)
async def test_last_event_id_is_the_cursor_as_since_is(client, query, header, start) -> None:
    conversation = await _conversation_with_a_turn(client)
    headers = {} if header is None else {"Last-Event-ID": header}
    stream = await _open(client, conversation, headers=headers, **query)
    assert await stream.frame() == f"id: {start}"
    assert [e["seq"] for e in await stream.events(2)] == [3, 4]
    stream.response.close()


@pytest.mark.asyncio
async def test_the_paged_json_does_not_read_last_event_id(client) -> None:
    conversation = await _conversation_with_a_turn(client)
    response = await client.get(
        PATH,
        params={"conversation": conversation, "since": "0"},
        headers={**AS_OWNER, "Last-Event-ID": "3"},
    )
    assert [e["seq"] for e in (await response.json())["events"]] == [1, 2, 3, 4]
    response = await client.get(
        PATH, params={"conversation": conversation}, headers={**AS_OWNER, "Last-Event-ID": "x"}
    )
    assert response.status == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["x", "-1", "1.5", "1" * 10, "\uff11", "0x1"])
async def test_a_last_event_id_that_is_no_whole_number_is_refused(client, value) -> None:
    conversation = await _conversation_with_a_turn(client)
    response, body = await _refused(client, conversation, headers={"Last-Event-ID": value})
    error = _refusal(response, body, 400, "invalid_request")
    assert "Last-Event-ID" in error["message"]
    assert await _no_stream_open(client)


@pytest.mark.asyncio
@pytest.mark.parametrize("query", [{"limit": "1001"}, {"wait": "31"}, {"since": "x"}])
async def test_the_paged_json_parameters_are_still_checked(client, query) -> None:
    conversation = await _conversation_with_a_turn(client)
    response, body = await _refused(client, conversation, **query)
    _refusal(response, body, 400, "invalid_request")


@pytest.mark.asyncio
@pytest.mark.parametrize("headers", [{"Last-Event-ID": "5"}, {}])
async def test_a_cursor_that_cannot_be_continued_from_is_a_410_before_any_frame(
    client, headers
) -> None:
    conversation = await _conversation_with_a_turn(client)
    query = {} if headers else {"since": 5}
    response, body = await _refused(client, conversation, headers=headers, **query)
    error = _refusal(response, body, 410, "resync_required")
    assert (error["oldest_seq"], error["latest_seq"]) == (1, 4)
    assert await _no_stream_open(client)


@pytest.mark.asyncio
async def test_with_no_cursor_the_stream_starts_at_the_newest_event(client) -> None:
    conversation = await _conversation_with_a_turn(client)
    stream = await _open(client, conversation)
    assert await stream.frame() == "id: 4"
    await _ask(client, {**ASK, "conversation": conversation})
    assert [e["seq"] for e in await stream.events(4)] == [5, 6, 7, 8]
    stream.response.close()


@pytest.mark.asyncio
async def test_an_event_written_between_the_first_read_and_the_first_wait_is_sent_once(
    client, monkeypatch
) -> None:
    conversation = await _conversation_with_a_turn(client)
    log = _log(client)
    read = events._read
    first = True

    def _read_then_write(store: Any, cid: str, since: Any, limit: int, caller: Any) -> Any:
        nonlocal first
        page = read(store, cid, since, limit, caller)
        if first:
            first = False
            # Written after the stream read its first page, before it waits.
            log.append(cid, event_records.MESSAGE_CREATED, RESP, item_id="msg_1")
        return page

    monkeypatch.setattr(events, "_read", _read_then_write)
    stream = await _open(client, conversation)
    assert await stream.frame() == "id: 4"
    assert [e["seq"] for e in await stream.events(1)] == [5]
    log.append(conversation, event_records.MESSAGE_CREATED, RESP, item_id="msg_2")
    # The next frame is the next event, not the first one again.
    assert [e["seq"] for e in await stream.events(1)] == [6]
    stream.response.close()


# ── the stream while it is open ──────────────────────────────────────────────


@pytest.mark.asyncio
async def test_an_idle_stream_sends_a_keepalive_every_heartbeat(client, monkeypatch) -> None:
    assert event_sse.HEARTBEAT_SECS == 15.0
    conversation = await _conversation_with_a_turn(client)
    waited: list[float] = []
    heard_within = event_sse.heard_within

    async def _two_quiet_heartbeats(future: asyncio.Future[None], secs: float) -> bool:
        waited.append(secs)
        if len(waited) <= 2:
            return False
        return await heard_within(future, secs)

    monkeypatch.setattr(event_sse, "heard_within", _two_quiet_heartbeats)
    # A clock that stands still: each wait is the whole interval.
    monkeypatch.setattr(event_sse, "clock", lambda: 0.0)
    stream = await _open(client, conversation)
    assert await stream.frame() == "id: 4"
    assert await stream.frame() == ": keepalive"
    assert await stream.frame() == ": keepalive"
    await _ask(client, {**ASK, "conversation": conversation})
    assert [e["seq"] for e in await stream.events(4)] == [5, 6, 7, 8]
    assert waited[:3] == [15.0, 15.0, 15.0]
    stream.response.close()


@pytest.mark.asyncio
async def test_a_stream_whose_events_can_no_longer_follow_on_ends_with_an_error_frame(
    client,
) -> None:
    conversation = await _conversation_with_a_turn(client)
    stream = await _open(client, conversation, since=4)
    assert await stream.frame() == "id: 4"
    _log(client).lost(conversation)
    name, data = (await stream.frame()).split("\n")
    assert name == "event: error"
    error = json.loads(data[len("data: ") :])["error"]
    assert error["code"] == "resync_required"
    await stream.ended()
    response, body = await _refused(client, conversation, headers={"Last-Event-ID": "4"})
    _refusal(response, body, 410, "resync_required")
    await async_wait_until(lambda: _no_stream_open(client))


@pytest.mark.asyncio
async def test_no_error_frame_goes_to_a_credential_that_was_signed_out(client) -> None:
    token = _session_token(OWNER_ID)
    conversation = await _conversation_with_a_turn(client)
    stream = await _open(client, conversation, headers={"X-Test-Token": token}, since=4)
    assert await stream.frame() == "id: 4"
    assert revoke_access_cookie(token) is True
    _log(client).lost(conversation)
    # The stream cannot follow on, and its credential is gone: no frame at all.
    await stream.ended()
    await async_wait_until(lambda: _no_stream_open(client))


@pytest.mark.asyncio
async def test_a_stream_ends_when_its_conversation_is_deleted(client) -> None:
    conversation = await _conversation_with_a_turn(client)
    stream = await _open(client, conversation, since=4)
    assert await stream.frame() == "id: 4"
    response = await client.delete(f"/v1/conversations/{conversation}", headers=AS_OWNER)
    assert response.status == 200
    await stream.ended()
    response, body = await _refused(client, conversation, headers={"Last-Event-ID": "4"})
    _refusal(response, body, 404, "not_found")
    await async_wait_until(lambda: _no_stream_open(client))


@pytest.mark.asyncio
async def test_a_conversation_gone_without_a_wake_ends_its_stream_at_the_next_keepalive(
    client, monkeypatch
) -> None:
    conversation = await _conversation_with_a_turn(client)
    quiet = asyncio.Event()

    async def _quiet_until_told(future: asyncio.Future[None], secs: float) -> bool:
        await quiet.wait()
        quiet.clear()
        return False

    monkeypatch.setattr(event_sse, "heard_within", _quiet_until_told)
    stream = await _open(client, conversation, since=4)
    assert await stream.frame() == "id: 4"
    # Gone as a sweep would take it: no wake reaches the stream.
    monkeypatch.setattr(_log(client), "_wake", lambda _cid: None)
    response = await client.delete(f"/v1/conversations/{conversation}", headers=AS_OWNER)
    assert response.status == 200
    quiet.set()
    assert await stream.frame() == ": keepalive"
    await stream.ended()


@pytest.mark.asyncio
async def test_an_event_that_cannot_be_framed_ends_the_stream(client, monkeypatch) -> None:
    conversation = await _conversation_with_a_turn(client)

    def _unframeable(_event: dict[str, Any]) -> bytes:
        raise ValueError("an SSE field value holds a line end")

    monkeypatch.setattr(event_sse, "event_frame", _unframeable)
    stream = await _open(client, conversation, since=0)
    assert await stream.frame() == "id: 0"
    await stream.ended()


@pytest.mark.asyncio
async def test_a_stream_ends_when_the_gateway_stops(client) -> None:
    conversation = await _conversation_with_a_turn(client)
    stream = await _open(client, conversation, since=4)
    assert await stream.frame() == "id: 4"
    await events.close_event_waits(client.app)
    await stream.ended()
    await async_wait_until(lambda: _no_stream_open(client))


@pytest.mark.asyncio
async def test_streams_and_waiting_requests_share_one_ceiling(client, monkeypatch) -> None:
    assert events.MAX_WAITING == 10
    monkeypatch.setattr(events, "MAX_WAITING", 2)
    conversation = await _conversation_with_a_turn(client)
    log = _log(client)
    stream = await _open(client, conversation, since=4)
    assert await stream.frame() == "id: 4"
    waiting = asyncio.ensure_future(
        client.get(
            PATH,
            params={"conversation": conversation, "since": "4", "wait": "30"},
            headers=AS_OWNER,
        )
    )
    await async_wait_until(lambda: log.waits == {"owner": 2})
    response, body = await _refused(client, conversation, since=4)
    error = _refusal(response, body, 429, "concurrency_limit")
    assert (error["limit"], response.headers["Retry-After"]) == ("event_streams", "1")
    response = await client.get(
        PATH, params={"conversation": conversation, "since": "4", "wait": "30"}, headers=AS_OWNER
    )
    _refusal(response, await response.json(), 429, "concurrency_limit")
    await _ask(client, {**ASK, "conversation": conversation})
    answered = await finished(waiting, what="the waiting request")
    assert answered.status == 200
    assert len(await stream.events(4)) == 4
    assert log.waits == {"owner": 1}
    await events.close_event_waits(client.app)
    await stream.ended()
    await async_wait_until(lambda: _no_stream_open(client))


# ── the credential ───────────────────────────────────────────────────────────

OWNER_ID = AS_OWNER["X-Test-User"]


@pytest.mark.asyncio
@pytest.mark.parametrize("carried", ["cookie", "bearer"])
async def test_token_auth_publishes_the_credential_the_stream_checks_again(carried) -> None:
    """Both ways a Crew API request carries a session put it in ``auth_token``."""
    token = _session_token(OWNER_ID)
    fields: dict[str, Any] = (
        {"cookies": {"mc_token_5476": token}}
        if carried == "cookie"
        else {"headers": {"Authorization": f"Bearer {token}"}}
    )
    reached: list[Any] = []

    async def _handler(request: Any) -> web.Response:
        reached.append(request)
        return web.Response(text="ok")

    request = _make_request(path=PATH, **fields)
    response = await token_auth_middleware(port=5476)(request, _handler)
    assert response.status == 200
    claims = {c.args[0]: c.args[1] for c in reached[0].__setitem__.call_args_list}
    assert claims["auth_token"] == token
    # The stream's check is the one token auth made, and agrees with it.
    assert await event_sse.credential_still_valid(claims, ()) is True
    assert revoke_access_cookie(token) is True
    assert await event_sse.credential_still_valid({"auth_token": token}, ()) is False
    # The reconnect after the stream closed is refused as any request is.
    response = await token_auth_middleware(port=5476)(_make_request(path=PATH, **fields), _handler)
    assert response.status == 401
    assert len(reached) == 1


@pytest.mark.asyncio
async def test_a_stream_whose_credential_is_signed_out_closes_with_no_frame(
    client, monkeypatch
) -> None:
    token = _session_token(OWNER_ID)
    conversation = await _conversation_with_a_turn(client)
    quiet = asyncio.Event()

    async def _quiet_until_told(future: asyncio.Future[None], secs: float) -> bool:
        await quiet.wait()
        quiet.clear()
        return False

    monkeypatch.setattr(event_sse, "heard_within", _quiet_until_told)
    stream = await _open(client, conversation, headers={"X-Test-Token": token}, since=4)
    assert await stream.frame() == "id: 4"
    quiet.set()
    assert await stream.frame() == ": keepalive"
    assert revoke_access_cookie(token) is True
    quiet.set()
    await stream.ended()
    await async_wait_until(lambda: _no_stream_open(client))


@pytest.mark.asyncio
async def test_events_are_not_sent_on_a_credential_that_was_signed_out(client) -> None:
    token = _session_token(OWNER_ID)
    conversation = await _conversation_with_a_turn(client)
    stream = await _open(client, conversation, headers={"X-Test-Token": token}, since=4)
    assert await stream.frame() == "id: 4"
    assert revoke_access_cookie(token) is True
    await _ask(client, {**ASK, "conversation": conversation})
    await stream.ended()


@pytest.mark.asyncio
async def test_a_batch_that_outlasts_a_keepalive_interval_checks_its_credential_again(
    client, monkeypatch
) -> None:
    conversation = await _conversation_with_a_turn(client)
    # Each read of the clock is 16 seconds on: every frame comes after a keepalive
    # interval, as when a slow reader holds each write up.
    ticks = iter(range(0, 10_000, 16))
    monkeypatch.setattr(event_sse, "clock", lambda: float(next(ticks)))
    answers = iter([True, False])
    checked: list[bool] = []

    async def _valid_then_signed_out(_request: Any, _needs: Any) -> bool:
        checked.append(next(answers))
        return checked[-1]

    monkeypatch.setattr(event_sse, "credential_still_valid", _valid_then_signed_out)
    stream = await _open(client, conversation, since=0)
    assert await stream.frame() == "id: 0"
    # Valid before the batch, signed out before its first event: no event is sent.
    await stream.ended()
    assert checked == [True, False]


@pytest.mark.asyncio
async def test_every_write_of_a_batch_is_judged(client, monkeypatch) -> None:
    """No interval has to pass: a credential that failed is sent no write after that."""
    conversation = await _conversation_with_a_turn(client)
    monkeypatch.setattr(event_sse, "clock", lambda: 0.0)
    # One event a write.
    monkeypatch.setattr(crew_api_response_stream, "WRITE_BYTES", 1, raising=False)
    answers = iter([True, True, False])

    async def _signed_out_partway(_request: Any, _needs: Any) -> bool:
        return next(answers)

    monkeypatch.setattr(event_sse, "credential_still_valid", _signed_out_partway)
    stream = await _open(client, conversation, since=0)
    assert await stream.frame() == "id: 0"
    assert len(await stream.events(2)) == 2
    await stream.ended()
    assert next(answers, None) is None


@pytest.mark.asyncio
async def test_the_wait_after_a_slow_last_write_checks_the_credential_when_it_is_due(
    client, monkeypatch
) -> None:
    conversation = await _conversation_with_a_turn(client)
    now = [0.0]
    monkeypatch.setattr(event_sse, "clock", lambda: now[0])
    write = event_sse.write_sse_or_abort

    async def _slow_last_write(request: Any, resp: Any, data: bytes) -> None:
        await write(request, resp, data)
        if b"event: turn.completed" in data:
            # The batch's last write took 20 seconds: the next check is overdue.
            now[0] = 20.0

    monkeypatch.setattr(event_sse, "write_sse_or_abort", _slow_last_write)
    waited: list[float] = []
    heard_within = event_sse.heard_within

    async def _recorded(future: asyncio.Future[None], secs: float) -> bool:
        waited.append(secs)
        return await heard_within(future, secs)

    monkeypatch.setattr(event_sse, "heard_within", _recorded)
    answers = iter([True, False])
    checked: list[bool] = []

    async def _valid_then_signed_out(_request: Any, _needs: Any) -> bool:
        checked.append(next(answers))
        return checked[-1]

    monkeypatch.setattr(event_sse, "credential_still_valid", _valid_then_signed_out)
    stream = await _open(client, conversation, since=0)
    assert await stream.frame() == "id: 0"
    assert len(await stream.events(4)) == 4
    # No fresh interval after the slow write: the check runs at once and ends the stream.
    await stream.ended()
    assert (waited[:1], checked) == ([0.0], [True, False])


@pytest.mark.asyncio
async def test_the_owners_implicit_local_session_has_no_credential_to_check(client) -> None:
    conversation = await _conversation_with_a_turn(client)
    stream = await _open(client, conversation, since=4)
    assert await stream.frame() == "id: 4"
    await _ask(client, {**ASK, "conversation": conversation})
    assert len(await stream.events(4)) == 4
    stream.response.close()


# ── who is served ────────────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", CALLERS)
async def test_only_the_machine_owner_opens_a_stream(client, monkeypatch, caller) -> None:
    monkeypatch.setenv("KIROCREW_SHARED_CREW_PREVIEW", "1")
    conversation = await _conversation_with_a_turn(client)
    store = _conversations(client)

    def _no_read(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("a refused caller must not reach the records or wait")

    monkeypatch.setattr(store, "load", _no_read)
    monkeypatch.setattr(store.events, "listen", _no_read)
    response = await client.get(
        PATH,
        params={"conversation": conversation, "since": "0"},
        headers={**caller, **SSE, "Last-Event-ID": "1"},
    )
    _refusal(response, await response.json(), 403, "owner_only")
    assert store.events.waits == {}
