"""``kirocrew mcp serve``: an MCP client outside Kiro Crew lists the Bots and asks one.

Every request goes through the peer-proven opener the module imports, which these tests
replace with :class:`_Gateway`: it answers the Crew API routes the tools call and
records each request. A turn's stream is a list of SSE frames, or a stream that holds
until the test lets it end, so a turn that outlives one call's wait is built, not timed.
"""

from __future__ import annotations

import http.client
import io
import json
import threading
import urllib.error
from typing import Any

import pytest

from kiro_crew import mcp_serve
from kiro_crew.config.sections_limits import CHAT_TURN_TIMEOUT_MAX
from kiro_crew.dashboard import crew_api_response_records
from kiro_crew.loopback_http import http_error_reason
from kiro_crew.mcp_shared import DeferredTool, build_tool_response, drive_deferred
from kiro_crew.testing import wait
from kiro_crew.testing.wait import wait_until
from kiro_crew.validation import MAX_RESPONSE_LEN

RESPONSE_ID = "resp_" + "a" * 32
CONVERSATION_ID = "conv_" + "b" * 32


def _frame(event: dict[str, Any]) -> bytes:
    return f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode()


def _response(status: str, text: str = "") -> dict[str, Any]:
    output = []
    if text:
        content = [{"type": "output_text", "text": text, "annotations": []}]
        output.append({"type": "message", "role": "assistant", "content": content})
    return {
        "id": RESPONSE_ID,
        "object": "response",
        "status": status,
        "model": "research",
        "output": output,
        "conversation": {"id": CONVERSATION_ID},
    }


def _created() -> bytes:
    return _frame({"type": "response.created", "response": _response("in_progress")})


def _completed(text: str) -> bytes:
    return _frame({"type": "response.completed", "response": _response("completed", text)})


class _Body(io.BytesIO):
    """A response body: read whole, or line by line as a stream."""


class _Broken(_Body):
    """A body whose read raises *error*, as a connection cut mid-answer does."""

    def __init__(self, error: BaseException) -> None:
        super().__init__(b"")
        self._error = error

    def read(self, *_args: Any) -> bytes:
        raise self._error


class _LateStream:
    """A turn's stream that sends ``response.created`` only once released."""

    def __init__(self) -> None:
        self.release = threading.Event()
        self.closed = threading.Event()

    def __iter__(self) -> Any:
        assert self.release.wait(wait.default_timeout()), "the test never released the stream"
        yield from (_created() + _completed("too late")).splitlines(keepends=True)

    def close(self) -> None:
        self.closed.set()


class _HeldStream:
    """A turn's stream that sends ``response.created`` and holds until released."""

    def __init__(self, rest: bytes) -> None:
        self.release = threading.Event()
        self._rest = rest
        self.closed = threading.Event()

    def __iter__(self) -> Any:
        yield from _created().splitlines(keepends=True)
        assert self.release.wait(wait.default_timeout()), "the test never released the stream"
        yield from self._rest.splitlines(keepends=True)

    def close(self) -> None:
        self.closed.set()


class _Gateway:
    """Stands in for ``_owner_verified_secret_urlopen``: routes by method and path."""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.minted = 0
        #: What reading the sign-in's body raises, when set.
        self.mint_breaks: BaseException | None = None
        #: ``(method, path prefix)`` -> what to answer: bytes, a stream, an exception, or
        #: a function of the request's socket timeout that returns one of those.
        self.routes: dict[tuple[str, str], list[Any]] = {}

    def answer(self, method: str, path: str, *answers: Any) -> None:
        self.routes[(method, path)] = list(answers)

    def __call__(self, req: Any, port: int, timeout: float, *, operation: str) -> Any:
        url = req.full_url.removeprefix(f"http://127.0.0.1:{port}")
        if url.startswith("/api/token/local"):
            assert req.get_header("X-local-secret") == "local-secret"
            self.minted += 1
            if self.mint_breaks is not None:
                return _Broken(self.mint_breaks)
            return _Body(json.dumps({"token": f"tok-{self.minted}", "expires_in": 3600}).encode())
        body = json.loads(req.data) if req.data else None
        self.requests.append(
            {
                "method": req.get_method(),
                "url": url,
                "body": body,
                "auth": req.get_header("Authorization"),
            }
        )
        for (method, prefix), answers in self.routes.items():
            if method == req.get_method() and url.startswith(prefix):
                answer = answers.pop(0) if len(answers) > 1 else answers[0]
                if callable(answer):
                    answer = answer(timeout)
                if isinstance(answer, BaseException):
                    raise answer
                return _Body(answer) if isinstance(answer, bytes) else answer
        raise AssertionError(f"no route for {req.get_method()} {url}")


def _refusal(status: int, body: dict[str, Any]) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(
        "http://127.0.0.1/", status, "refused", {}, io.BytesIO(json.dumps(body).encode())
    )


@pytest.fixture
def gateway(monkeypatch: pytest.MonkeyPatch) -> _Gateway:
    fake = _Gateway()
    monkeypatch.setattr(mcp_serve, "_owner_verified_secret_urlopen", fake)
    monkeypatch.setattr(mcp_serve, "read_local_secret", lambda port, dial_host: "local-secret")
    return fake


def _settle(result: "str | DeferredTool", clock: Any) -> str:
    return drive_deferred(result, clock=clock) if isinstance(result, DeferredTool) else result


def _ask(server: mcp_serve.BotsServer, args: dict[str, Any]) -> Any:
    """``ask_bot`` as the stdio loop runs it: the call, then its first step, which
    starts the turn."""
    reply = server.call("ask_bot", args)
    assert isinstance(reply, DeferredTool)
    reply.step()
    return reply


def test_ask_bot_answers_the_bots_reply_and_where_the_chat_is(gateway: _Gateway, manual_clock):
    gateway.answer("POST", "/v1/responses", _created() + _completed("Paris is the capital."))
    server = mcp_serve.BotsServer(5476)

    reply = _ask(server, {"bot": "research", "message": "Capital of France?"})
    wait_until(reply._turn.done.is_set)
    text = _settle(reply, manual_clock)

    assert gateway.requests == [
        {
            "method": "POST",
            "url": "/v1/responses",
            "body": {"model": "research", "input": "Capital of France?", "stream": True},
            "auth": "Bearer tok-1",
        }
    ]
    hex_id = RESPONSE_ID.removeprefix("resp_")
    assert text.splitlines() == [
        "bot: research",
        f"response_id: {RESPONSE_ID}",
        f"dashboard: session resp-{hex_id}, in Sessions (Older Sessions once it ends)",
        f"conversation: {CONVERSATION_ID} (pass it to ask_bot to continue)",
        "",
        "Paris is the capital.",
    ]
    # An ended turn is not held: get_reply reads it from the gateway's record.
    assert server._turns == {}


def test_ask_bot_sends_nothing_until_the_loop_steps_the_call(gateway: _Gateway, manual_clock):
    """A call the stdio loop turns away before it parks it has started no turn."""
    gateway.answer("POST", "/v1/responses", _created() + _completed("ok"))
    server = mcp_serve.BotsServer(5476)

    reply = server.call("ask_bot", {"bot": "research", "message": "hi"})
    assert isinstance(reply, DeferredTool)
    assert gateway.requests == [] and gateway.minted == 0

    reply.step()
    wait_until(reply._turn.done.is_set)
    assert [r["url"] for r in gateway.requests] == ["/v1/responses"]


def test_a_long_reply_keeps_its_ids_when_the_tool_response_is_truncated():
    turn = mcp_serve._Turn("research")
    turn.response_id = RESPONSE_ID
    turn.conversation_id = CONVERSATION_ID

    answer = mcp_serve._answer(turn, "x" * (MAX_RESPONSE_LEN + 1))
    assert len(answer) > MAX_RESPONSE_LEN
    sent = build_tool_response(answer)["content"][0]["text"]

    assert f"response_id: {RESPONSE_ID}" in sent
    assert f"conversation: {CONVERSATION_ID}" in sent


def test_a_reply_that_starts_with_error_is_still_the_bots_answer(gateway: _Gateway, manual_clock):
    """Only this server's own errors start with ``Error:``, which the stdio loop reads as
    ``isError``. A Bot's reply comes after its ids, whatever its first word."""
    gateway.answer("POST", "/v1/responses", _created() + _completed("Error: the build failed."))
    server = mcp_serve.BotsServer(5476)

    reply = _ask(server, {"bot": "research", "message": "How did the build go?"})
    wait_until(reply._turn.done.is_set)
    lines = _settle(reply, manual_clock).splitlines()

    assert lines[0] == "bot: research"
    assert lines[-2:] == ["", "Error: the build failed."]


def test_a_failed_turn_answers_its_error_first_then_its_ids(gateway: _Gateway, manual_clock):
    failed = dict(_response("failed"), error={"code": "server_error", "message": "no model"})
    stream = _created() + _frame({"type": "response.failed", "response": failed})
    gateway.answer("POST", "/v1/responses", stream)
    server = mcp_serve.BotsServer(5476)

    reply = _ask(server, {"bot": "research", "message": "hi"})
    wait_until(reply._turn.done.is_set)
    lines = _settle(reply, manual_clock).splitlines()

    assert lines[:3] == ["Error: the Bot's turn failed: no model", "", "bot: research"]
    assert f"conversation: {CONVERSATION_ID} (pass it to ask_bot to continue)" in lines


def test_a_conversation_id_continues_that_conversation(gateway: _Gateway, manual_clock):
    gateway.answer("POST", "/v1/responses", _created() + _completed("You asked about France."))
    server = mcp_serve.BotsServer(5476)

    reply = _ask(
        server, {"bot": "research", "message": "What did I ask?", "conversation": CONVERSATION_ID}
    )
    wait_until(reply._turn.done.is_set)

    assert _settle(reply, manual_clock).endswith("\n\nYou asked about France.")
    assert gateway.requests[0]["body"]["conversation"] == CONVERSATION_ID


@pytest.mark.parametrize(("has_more", "named"), [(False, "shell"), (True, "shell and other tools")])
def test_a_turn_past_the_wait_says_who_it_waits_for_and_get_reply_returns_it(
    gateway: _Gateway, manual_clock, monkeypatch: pytest.MonkeyPatch, has_more, named
):
    manual_clock.install(monkeypatch, mcp_serve)
    stream = _HeldStream(_completed("Done after the approval."))
    gateway.answer("POST", "/v1/responses", stream)
    pending = {
        "object": "list",
        "data": [{"tool": "shell", "state": "pending"}],
        "has_more": has_more,
    }
    gateway.answer("GET", "/v1/crew/approvals", json.dumps(pending).encode())
    server = mcp_serve.BotsServer(5476)

    reply = _ask(server, {"bot": "research", "message": "Clean the build"})
    wait_until(lambda: reply._turn.response_id)
    running = _settle(reply, manual_clock)

    assert running.splitlines()[0] == "bot: research"
    assert running.splitlines()[-1] == (
        "The Bot is still working. Call get_reply with this response_id to wait again. "
        f"It is waiting for the person to approve {named} in the Kiro Crew dashboard. "
        "Tell the person; only they can answer it."
    )
    assert gateway.requests[-1]["url"] == f"/v1/crew/approvals?conversation={CONVERSATION_ID}"
    assert f"response_id: {RESPONSE_ID}" in running.splitlines()

    again = server.call("get_reply", {"response_id": RESPONSE_ID})
    stream.release.set()
    wait_until(again._turn.done.is_set)
    assert _settle(again, manual_clock).endswith("\n\nDone after the approval.")
    assert stream.closed.is_set()


def test_an_approval_read_cut_mid_answer_still_names_the_running_turn(
    gateway: _Gateway, manual_clock, monkeypatch: pytest.MonkeyPatch
):
    """Without the ids the client could only ask again, and run the turn twice."""
    manual_clock.install(monkeypatch, mcp_serve)
    stream = _HeldStream(_completed("done"))
    gateway.answer("POST", "/v1/responses", stream)
    gateway.answer("GET", "/v1/crew/approvals", _Broken(http.client.IncompleteRead(b"")))
    server = mcp_serve.BotsServer(5476)

    reply = _ask(server, {"bot": "research", "message": "Clean the build"})
    wait_until(lambda: reply._turn.response_id)
    running = _settle(reply, manual_clock)
    stream.release.set()
    wait_until(stream.closed.is_set)

    assert f"response_id: {RESPONSE_ID}" in running.splitlines()
    assert running.splitlines()[-1] == (
        "The Bot is still working. Call get_reply with this response_id to wait again."
    )


class _CutStream(_Body):
    """A stream that ends in the error its socket raises after reading nothing for a
    whole timeout."""

    def __iter__(self) -> Any:
        yield from super().__iter__()
        raise TimeoutError("timed out")


def test_a_turn_silent_for_as_long_as_a_turn_may_run_still_brings_its_reply(
    gateway: _Gateway, manual_clock
):
    # The gateway sends nothing while a Bot makes tool calls without reply text, for at
    # most the longest a turn may run.
    silence = CHAT_TURN_TIMEOUT_MAX

    def stream(timeout: float) -> Any:
        if timeout < silence:
            return _CutStream(_created())
        return _Body(_created() + _completed("Built and tested."))

    gateway.answer("POST", "/v1/responses", stream)
    server = mcp_serve.BotsServer(5476)

    reply = _ask(server, {"bot": "research", "message": "Build it and run the tests"})
    wait_until(reply._turn.done.is_set)

    assert _settle(reply, manual_clock).endswith("\n\nBuilt and tested.")


@pytest.mark.parametrize(
    ("error", "answer"),
    [
        (http.client.IncompleteRead(b""), "the connection to Kiro Crew was lost (IncompleteRead)"),
        # Any other failure the turn thread meets must still end the call's wait.
        (RuntimeError("unexpected"), "the request to Kiro Crew failed (RuntimeError)"),
    ],
)
def test_a_sign_in_cut_off_mid_answer_still_ends_the_call_at_once(
    gateway: _Gateway, manual_clock, error: BaseException, answer: str
):
    gateway.mint_breaks = error
    server = mcp_serve.BotsServer(5476)

    reply = _ask(server, {"bot": "research", "message": "hi"})
    wait_until(reply._turn.done.is_set)

    assert _settle(reply, manual_clock) == f"Error: {answer}"
    assert gateway.requests == []


def test_a_turn_that_starts_after_the_wait_gave_up_is_stopped(
    gateway: _Gateway, manual_clock, monkeypatch: pytest.MonkeyPatch
):
    manual_clock.install(monkeypatch, mcp_serve)
    stream = _LateStream()
    gateway.answer("POST", "/v1/responses", stream)
    server = mcp_serve.BotsServer(5476)

    reply = _ask(server, {"bot": "research", "message": "hi"})
    wait_until(lambda: gateway.requests)
    gave_up = _settle(reply, manual_clock)
    stream.release.set()
    wait_until(stream.closed.is_set)

    assert gave_up == (
        "Error: Kiro Crew did not start the Bot's turn within 90 seconds. "
        "If it starts later, it is stopped at once."
    )
    assert reply._turn.response_id == "" and server._turns == {}


def test_cancelling_an_unstarted_turn_abandons_it():
    turn = mcp_serve._Turn("research")
    reply = mcp_serve._Reply(mcp_serve.BotsServer(5476), turn)

    reply.cancel()

    assert turn._abandoned


def test_get_reply_reads_a_turn_this_process_does_not_hold_from_the_gateway(gateway: _Gateway):
    gateway.answer(
        "GET", f"/v1/responses/{RESPONSE_ID}", json.dumps(_response("completed", "Kept.")).encode()
    )
    server = mcp_serve.BotsServer(5476)

    text = server.call("get_reply", {"response_id": RESPONSE_ID})

    assert isinstance(text, str) and text.endswith("\n\nKept.")
    assert f"conversation: {CONVERSATION_ID} (pass it to ask_bot to continue)" in text


def test_a_served_get_reply_sends_nothing_for_an_id_that_names_another_route(
    gateway: _Gateway, monkeypatch: pytest.MonkeyPatch
):
    served: dict[str, Any] = {}

    def loop(name: str, version: str, list_tools: Any, call_tool: Any, **_kw: Any) -> None:
        served["call"] = call_tool

    monkeypatch.setattr(mcp_serve, "run_mcp_stdio_loop", loop)
    monkeypatch.setattr(mcp_serve, "resolve_client_port", lambda cli_port: 5476)
    monkeypatch.delenv("KIROCREW_SPAWNED", raising=False)
    mcp_serve.run_mcp_server()

    answer = served["call"]("get_reply", {"response_id": "../crew/bots"})

    assert answer.startswith("Error:")
    assert gateway.requests == [] and gateway.minted == 0


@pytest.mark.parametrize(
    "response_id",
    [
        RESPONSE_ID + "/../../crew/bots",
        "resp_../crew/bots",
        "../crew/bots",
        # The schema's "$" matches before a final newline under the validator's re.search.
        RESPONSE_ID + "\n",
    ],
)
def test_get_reply_sends_nothing_for_an_id_the_gateway_never_gives(
    gateway: _Gateway, response_id: str
):
    answer = mcp_serve.BotsServer(5476).call("get_reply", {"response_id": response_id})

    assert isinstance(answer, str) and answer.startswith("Error:")
    assert gateway.requests == [] and gateway.minted == 0


def test_get_reply_takes_the_gateways_own_response_id_shape():
    assert mcp_serve._RESPONSE_ID_RE.pattern == crew_api_response_records._ID_RE.pattern


def test_a_refused_bearer_is_replaced_once_and_the_request_sent_again(
    gateway: _Gateway, manual_clock
):
    gateway.answer(
        "POST",
        "/v1/responses",
        _refusal(401, {"error": {"code": "invalid_token", "message": "expired"}}),
        _created() + _completed("ok"),
    )
    server = mcp_serve.BotsServer(5476)

    reply = _ask(server, {"bot": "research", "message": "hi"})
    wait_until(reply._turn.done.is_set)

    assert _settle(reply, manual_clock).endswith("\n\nok")
    assert [r["auth"] for r in gateway.requests] == ["Bearer tok-1", "Bearer tok-2"]


def test_a_refusal_is_answered_as_an_error_in_the_gateways_words(gateway: _Gateway, manual_clock):
    gateway.answer(
        "POST",
        "/v1/responses",
        _refusal(
            404,
            {
                "error": {
                    "type": "invalid_request_error",
                    "code": "model_not_found",
                    "message": "no agent or Bot has that name",
                    "param": None,
                }
            },
        ),
    )
    server = mcp_serve.BotsServer(5476)

    reply = _ask(server, {"bot": "nobody", "message": "hi"})
    wait_until(reply._turn.done.is_set)

    assert _settle(reply, manual_clock) == "Error: no agent or Bot has that name"


def test_a_gateway_that_is_not_running_is_named(gateway: _Gateway, monkeypatch):
    monkeypatch.setattr(mcp_serve, "read_local_secret", lambda port, dial_host: "")

    assert mcp_serve.BotsServer(6123).call("list_bots", {}) == (
        "Error: Kiro Crew is not running on port 6123. Start it with `kirocrew gateway`, "
        "then try again."
    )


def test_list_bots_reads_every_page(gateway: _Gateway):
    first = {
        "data": [{"id": "research", "status": "busy", "description": "Finds sources"}],
        "has_more": True,
    }
    second = {"data": [{"id": "writer", "status": "idle"}], "has_more": False}
    gateway.answer("GET", "/v1/crew/bots", json.dumps(first).encode(), json.dumps(second).encode())

    text = mcp_serve.BotsServer(5476).call("list_bots", {})

    assert text.splitlines() == [
        "The person's Kiro Crew Bots (pass a name to ask_bot):",
        "- research (busy): Finds sources",
        "- writer (idle)",
    ]
    assert [r["url"] for r in gateway.requests] == [
        "/v1/crew/bots?limit=100",
        "/v1/crew/bots?limit=100&after=research",
    ]


def test_list_bots_says_when_it_stops_with_more_bots_to_read(gateway: _Gateway):
    page = {"data": [{"id": "research", "status": "idle"}], "has_more": True}
    gateway.answer("GET", "/v1/crew/bots", json.dumps(page).encode())

    text = mcp_serve.BotsServer(5476).call("list_bots", {})

    assert len(gateway.requests) == mcp_serve._BOT_PAGES
    assert text.splitlines()[-1] == (
        f"This shows the first {mcp_serve._BOT_PAGES} Bots, and there are more. ask_bot also "
        "takes the name of a Bot not shown here."
    )


@pytest.mark.parametrize("spawned", [True, False])
def test_a_process_kiro_crew_started_lists_no_tools(monkeypatch: pytest.MonkeyPatch, spawned):
    served: dict[str, Any] = {}

    def loop(name: str, version: str, list_tools: Any, call_tool: Any, **_kw: Any) -> None:
        served.update(tools=[tool["name"] for tool in list_tools()], call=call_tool)

    monkeypatch.setattr(mcp_serve, "run_mcp_stdio_loop", loop)
    monkeypatch.setattr(mcp_serve, "resolve_client_port", lambda cli_port: 5476)
    if spawned:
        monkeypatch.setenv("KIROCREW_SPAWNED", "1")
    else:
        monkeypatch.delenv("KIROCREW_SPAWNED", raising=False)

    mcp_serve.run_mcp_server()

    if spawned:
        assert served["tools"] == []
        assert served["call"]("list_bots", {}).startswith("Error:")
    else:
        assert served["tools"] == ["list_bots", "ask_bot", "get_reply"]


def test_http_error_reason_reads_a_crew_api_refusal():
    refusal = _refusal(404, {"error": {"code": "not_found", "message": "no such response"}})

    assert http_error_reason(refusal) == "no such response"
