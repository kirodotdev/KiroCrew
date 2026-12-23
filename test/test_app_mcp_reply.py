"""What an MCP server may send back on a ``tools/call`` POST, and what each message does.

One test row per message kind of MCP Streamable HTTP, over a real loopback server: a
message with a ``method`` is never the answer, the server's own requests are answered on
a POST of their own without holding the call, and the tool call is sent exactly once.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import aiohttp
import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestServer

from kiro_crew.apps import connection_calls as calls
from kiro_crew.apps import mcp_reply
from kiro_crew.testing.synthetic_credentials import synth
from kiro_crew.testing.wait import await_until

TOOL = "getJiraIssue"
TOKEN = synth(48, seed=23)
RESULT = {"content": [{"type": "text", "text": "PROJ-1"}]}
#: The id of ``tools/call``: ``initialize`` is 1 and ``tools/list`` is 2.
CALL_ID = 3
ANSWER = {"jsonrpc": "2.0", "id": CALL_ID, "result": RESULT}


def _msg(**fields: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", **fields}


def _event(*messages: Any) -> bytes:
    return b"".join(b"data: " + json.dumps(m).encode() + b"\n\n" for m in messages)


PING = _msg(id=CALL_ID, method="ping")


class Server:
    """Answers ``tools/call`` with *body*; keeps what the client posted back."""

    def __init__(self) -> None:
        self.schema: dict[str, Any] = {"type": "object"}
        self.stream = True
        self.chunks: list[bytes] = []
        self.seen: list[dict[str, Any]] = []
        #: The client's answers to the server's own requests, with the headers they came with.
        self.answers: list[dict[str, Any]] = []
        self.answer_headers: list[dict[str, str]] = []
        self.answered = asyncio.Event()
        self.answer_status = 202
        #: Runs between the first chunk and the rest.
        self.between: Callable[[], Awaitable[Any]] | None = None
        #: Set once the client stopped reading a stream the server holds open.
        self.hold_open = False
        self.release = asyncio.Event()

    async def handle(self, request: web.Request) -> web.StreamResponse:
        msg = await request.json()
        if "method" not in msg:
            self.answers.append(msg)
            self.answer_headers.append(dict(request.headers))
            self.answered.set()
            return web.Response(status=self.answer_status)
        self.seen.append(msg)
        if "id" not in msg:
            return web.Response(status=202)
        if msg["method"] == "initialize":
            result: Any = {"protocolVersion": msg["params"]["protocolVersion"], "capabilities": {}}
            return web.json_response(
                _msg(id=msg["id"], result=result), headers={"Mcp-Session-Id": "s-1"}
            )
        if msg["method"] == "tools/list":
            tools = [{"name": TOOL, "inputSchema": self.schema}]
            return web.json_response(_msg(id=msg["id"], result={"tools": tools}))
        assert msg["id"] == CALL_ID
        kind = "text/event-stream" if self.stream else "application/json"
        resp = web.StreamResponse(headers={"Content-Type": kind})
        await resp.prepare(request)
        for i, chunk in enumerate(self.chunks):
            if i == 1 and self.between is not None:
                await self.between()
            await resp.write(chunk)
        if self.hold_open:
            await self.release.wait()
        return resp

    def sent(self, method: str) -> int:
        return sum(m["method"] == method for m in self.seen)


@pytest_asyncio.fixture
async def server(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[tuple[Server, str]]:
    fake = Server()
    app = web.Application()
    app.router.add_post("/mcp", fake.handle)
    test_server = TestServer(app)
    await test_server.start_server()
    monkeypatch.setattr(calls, "_tools_cache", {})
    try:
        yield fake, str(test_server.make_url("/mcp"))
    finally:
        fake.release.set()
        await test_server.close()


async def _call(url: str) -> dict[str, Any]:
    call = asyncio.ensure_future(
        calls._session_call(url, TOKEN, "g", "atlassian", TOOL, {}, None, calls._Sent())
    )
    result, _status = await await_until(call, what="the tool call")
    return result


#: A batch whose ping holds an integer past the digits Python converts.
_LONG_NUMBER = _event([_msg(id="p", method="ping", params={"x": "@"}), ANSWER]).replace(
    b'"@"', b"9" * 5000
)

#: Each stream carries the answer after (or around) one kind of message, as whole bytes.
_FOUND = {
    "a ping with our id": _event(PING, ANSWER),
    "a ping with its own id": _event(_msg(id="p-1", method="ping"), ANSWER),
    "another request with our id": _event(_msg(id=CALL_ID, method="roots/list"), ANSWER),
    "a notification": _event(_msg(method="notifications/message", params={}), ANSWER),
    "progress": _event(_msg(method="notifications/progress", params={"progress": 1}), ANSWER),
    "a response with another id": _event(_msg(id=CALL_ID - 1, result={"content": []}), ANSWER),
    "a response with id true": _event(_msg(id=True, result={"content": []}), ANSWER),
    "a result with a null id": _event(_msg(id=None, result={"content": []}), ANSWER),
    "a batch": _event([_msg(id=CALL_ID, method="ping"), _msg(method="notifications/x"), ANSWER]),
    "an empty batch": _event([], ANSWER),
    "our id as text": _event({**ANSWER, "id": str(CALL_ID)}),
    "a null method on the answer": _event({**ANSWER, "method": None}),
    "empty data and a comment": b": hi\n\nid: 7\ndata:\n\ndata\n\n" + _event(ANSWER),
    "several data lines": b"event: message\n"
    + b"".join(b"data: " + ln.encode() + b"\n" for ln in json.dumps(ANSWER, indent=1).split("\n"))
    + b"\n",
    "no space after data:": b"data:" + json.dumps(ANSWER).encode() + b"\n\n",
    "an event that is not JSON": b"data: hello\n\n" + _event(3, "x", ANSWER),
    "CRLF lines": _event(PING, ANSWER).replace(b"\n", b"\r\n"),
    "CR lines": _event(PING, ANSWER).replace(b"\n", b"\r"),
    "CRLF then an LF blank line": _event(PING, ANSWER).replace(b"\n\n", b"\r\n\n"),
    "a number too long to read in another message": _LONG_NUMBER,
    "a byte order mark": b"\xef\xbb\xbf" + _event(ANSWER),
    "no blank line at the end": _event(ANSWER).rstrip(b"\n"),
}


@pytest.mark.parametrize("split", [False, True], ids=["whole", "byte-by-byte"])
@pytest.mark.parametrize("body", _FOUND.values(), ids=_FOUND.keys())
@pytest.mark.asyncio
async def test_the_answer_is_found_past_every_other_message(
    monkeypatch: pytest.MonkeyPatch, server: tuple[Server, str], body: bytes, split: bool
) -> None:
    fake, url = server
    fake.chunks = [body]
    if split:
        monkeypatch.setattr(mcp_reply, "_CHUNK", 1)
    assert await _call(url) == RESULT
    assert fake.sent("tools/call") == 1


@pytest.mark.parametrize(
    "body",
    [ANSWER, [PING, ANSWER], {**ANSWER, "id": str(CALL_ID)}],
    ids=["one object", "a batch with a ping", "our id as text"],
)
@pytest.mark.asyncio
async def test_a_json_body_is_read_by_the_same_rules(server: tuple[Server, str], body: Any) -> None:
    fake, url = server
    fake.stream = False
    fake.chunks = [json.dumps(body).encode()]
    assert await _call(url) == RESULT
    assert fake.sent("tools/call") == 1


@pytest.mark.parametrize("stream", [False, True], ids=["json", "event-stream"])
@pytest.mark.parametrize(
    "message",
    [PING, _msg(method="notifications/x"), _msg(id=9, result=RESULT), [], 3, None],
    ids=["a ping", "a notification", "another id", "an empty batch", "a number", "nothing"],
)
@pytest.mark.asyncio
async def test_a_reply_that_ends_without_an_answer_is_a_bad_reply_and_never_sent_again(
    server: tuple[Server, str], message: Any, stream: bool
) -> None:
    fake, url = server
    fake.stream = stream
    body = b"" if message is None else json.dumps(message).encode()
    fake.chunks = [b"id: 1\ndata: " + body + b"\n\n" if stream else body]
    with pytest.raises(calls.ConnectionCallError) as err:
        await _call(url)
    assert (err.value.status, err.value.code) == (502, "connection_bad_reply")
    assert fake.sent("tools/call") == 1


@pytest.mark.parametrize("stream", [False, True], ids=["json", "event-stream"])
@pytest.mark.parametrize("ident", [{}, {"id": None}, {"id": CALL_ID}], ids=["none", "null", "ours"])
@pytest.mark.asyncio
async def test_an_error_with_no_id_is_the_answer(
    server: tuple[Server, str], ident: dict[str, Any], stream: bool
) -> None:
    fake, url = server
    fake.stream = stream
    error = _msg(**ident, error={"code": -32600, "message": "bad request"})
    fake.chunks = [_event(error) if stream else json.dumps(error).encode()]
    with pytest.raises(calls.ConnectionCallError) as err:
        await _call(url)
    assert err.value.code == "connection_call_failed"
    assert err.value.message == "bad request"
    assert fake.sent("tools/call") == 1


@pytest.mark.asyncio
async def test_a_reply_the_client_cannot_read_is_not_safe_to_retry(
    server: tuple[Server, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _unreadable(resp: Any, ident: Any, on_request: Any) -> Any:
        if ident == CALL_ID:
            raise ValueError("chunk too big")
        return await mcp_reply.read_answer(resp, ident, on_request)

    _fake, url = server
    monkeypatch.setattr(calls, "read_answer", _unreadable)
    with pytest.raises(calls.ConnectionCallError) as err:
        await _call(url)
    assert err.value.code == "connection_bad_reply"


@pytest.mark.asyncio
async def test_a_ping_is_answered_while_the_call_waits(server: tuple[Server, str]) -> None:
    """The server sends its answer only once it has the reply to its ping."""
    fake, url = server
    fake.chunks = [_event(PING), _event(ANSWER)]
    fake.between = lambda: await_until(fake.answered, what="the answer to the server's request")
    assert await _call(url) == RESULT
    assert fake.answers == [_msg(id=CALL_ID, result={})]
    headers = fake.answer_headers[0]
    assert (headers["Authorization"], headers["Mcp-Session-Id"]) == (f"Bearer {TOKEN}", "s-1")
    assert fake.sent("tools/call") == 1


@pytest.mark.asyncio
async def test_another_request_is_told_the_method_is_not_found(
    server: tuple[Server, str],
) -> None:
    fake, url = server
    fake.chunks = [_event(_msg(id="r-1", method="sampling/createMessage")), _event(ANSWER)]
    fake.between = lambda: await_until(fake.answered, what="the answer to the server's request")
    assert await _call(url) == RESULT
    assert fake.answers == [_msg(id="r-1", error={"code": -32601, "message": "Method not found"})]


@pytest.mark.parametrize("status", [401, 500])
@pytest.mark.asyncio
async def test_a_refused_answer_to_a_ping_does_not_end_the_call(
    server: tuple[Server, str], status: int
) -> None:
    fake, url = server
    fake.answer_status = status
    fake.chunks = [_event(PING), _event(ANSWER)]
    fake.between = lambda: await_until(fake.answered, what="the answer to the server's request")
    assert await _call(url) == RESULT


@pytest.mark.asyncio
async def test_a_stream_left_open_is_read_up_to_the_answer(server: tuple[Server, str]) -> None:
    fake, url = server
    fake.chunks = [_event(ANSWER)]
    fake.hold_open = True
    assert await _call(url) == RESULT


@pytest.mark.asyncio
async def test_a_flood_of_pings_sends_a_bounded_number_of_answers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every answer hangs, so only the cap can stop more; leaving the session ends them."""
    posts = 0

    class Hanging:
        async def __aenter__(self) -> None:
            nonlocal posts
            posts += 1
            await asyncio.Event().wait()

        async def __aexit__(self, *_exc: object) -> None:
            return None

    async with aiohttp.ClientSession() as http:
        monkeypatch.setattr(http, "post", lambda *_a, **_k: Hanging())
        async with calls._Session(
            http, "https://vendor.test/mcp", TOKEN, None, calls._Sent()
        ) as session:
            for _ in range(100):
                session._on_request(PING)
            tasks = list(session._answers)
            await asyncio.sleep(0)
        assert posts == calls._MAX_ANSWERS == len(tasks)
        assert all(task.cancelled() for task in tasks)


_TEXT = {"type": "text", "text": "ok"}


@pytest.mark.parametrize(
    "result",
    [
        {},
        {"isError": False},
        {"content": None},
        {"content": "ok"},
        {"content": {"0": _TEXT}},
        {"content": None, "structuredContent": {}},
        {"content": [None]},
        {"content": ["ok"]},
        {"content": [_TEXT, [_TEXT]]},
        {"content": [{"text": "ok"}]},
        {"content": [{"type": 1}]},
        {"content": [{"type": "text"}]},
        {"content": [{"type": "text", "text": None}]},
        {"content": [{"type": "image", "data": "aGk="}]},
        {"content": [{"type": "audio", "mimeType": "audio/wav"}]},
        {"content": [{"type": "resource", "resource": "file:///a"}]},
        {"content": [{"type": "resource", "resource": {"text": "a"}}]},
        {"content": [{"type": "resource", "resource": {"uri": "file:///a"}}]},
        {"content": [{"type": "resource_link", "uri": "file:///a"}]},
        {"content": [], "structuredContent": None},
        {"content": [], "structuredContent": [1]},
        {"content": [], "isError": None},
        {"content": [], "isError": "false"},
        {"content": [], "isError": 0},
    ],
    ids=json.dumps,
)
def test_a_result_that_is_not_a_call_tool_result_is_a_bad_reply(result: dict[str, Any]) -> None:
    with pytest.raises(mcp_reply.BadReply):
        mcp_reply.tool_result(result)


@pytest.mark.parametrize(
    ("result", "handed_on"),
    [
        ({"content": []}, {"content": []}),
        ({"content": [_TEXT], "_meta": {"a": 1}}, {"content": [_TEXT]}),
        ({"structuredContent": {"a": 1}}, {"content": [], "structuredContent": {"a": 1}}),
        ({"content": [{"type": "later"}]}, {"content": [{"type": "later"}]}),
        *(
            ({"content": [block], "isError": True}, {"content": [block], "isError": True})
            for block in (
                {"type": "image", "data": "aGk=", "mimeType": "image/png"},
                {"type": "audio", "data": "aGk=", "mimeType": "audio/wav"},
                {"type": "resource", "resource": {"uri": "file:///a", "text": "a"}},
                {"type": "resource", "resource": {"uri": "file:///a", "blob": "aGk="}},
                {"type": "resource_link", "uri": "file:///a", "name": "a"},
            )
        ),
    ],
    ids=json.dumps,
)
def test_a_valid_result_is_handed_on_with_a_content_list(
    result: dict[str, Any], handed_on: dict[str, Any]
) -> None:
    assert mcp_reply.tool_result(result) == handed_on


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "schema",
    [{"type": "object", "allOf": [{}]}, {"$ref": "https://example.com/schema.json"}],
    ids=["a-rule-not-enforced", "a-remote-ref"],
)
async def test_a_schema_the_gateway_cannot_check_is_not_the_arguments_fault(
    server: tuple[Server, str], schema: dict[str, Any]
) -> None:
    fake, url = server
    fake.schema = schema
    with pytest.raises(calls.ConnectionCallError) as err:
        await _call(url)
    assert (err.value.status, err.value.code) == (502, "connection_tool_schema_unsupported")
    assert fake.sent("tools/list") == 1 and fake.sent("tools/call") == 0
