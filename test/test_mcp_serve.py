"""``kirocrew mcp serve``: an MCP client outside Kiro Crew lists the Bots and asks one.

Every request goes through the peer-proven opener ``mcp_serve_grant`` imports, which
these tests replace with :class:`_Gateway`: it answers the Crew API routes the tools call
and records each request. The server's grant is :class:`_FakeGrant`, approved unless a
test says the owner has not answered; ``test_mcp_serve_grant.py`` covers the grant's own
flow. A turn's stream is a list of SSE frames, or a stream that holds until the test
lets it end, so a turn that outlives one call's wait is built, not timed.
"""

from __future__ import annotations

import argparse
import io
import json
import signal
import threading
import urllib.error
from typing import Any

import pytest

from kiro_crew import cli_commands_mcp, cli_parser_gateway, constants, mcp_serve, mcp_serve_grant
from kiro_crew.config.sections_limits import CHAT_TURN_TIMEOUT_MAX
from kiro_crew.dashboard import crew_api_app_turn, crew_api_response_records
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
    """Stands in for ``gateway_tcp_urlopen``: routes by method and path."""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        #: ``(method, path prefix)`` -> what to answer: bytes, a stream, an exception, or
        #: a function of the request's socket timeout that returns one of those.
        self.routes: dict[tuple[str, str], list[Any]] = {}

    def answer(self, method: str, path: str, *answers: Any) -> None:
        self.routes[(method, path)] = list(answers)

    def __call__(self, req: Any, port: int, timeout: float, *, operation: str) -> Any:
        url = req.full_url.removeprefix(f"http://127.0.0.1:{port}")
        # The grant is the server's only credential: no request asks for the owner's.
        assert not url.startswith("/api/token/local")
        assert req.get_header("X-local-secret") is None
        assert operation == "mcp_serve_crew_api"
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


class _FakeGrant:
    """The server's grant: approved, waiting for the owner, or refused.

    An approved one hands out ``acc-1``, then ``acc-2`` after a refresh, and so on.
    """

    def __init__(self, *, waiting: str = "", asked_now: bool = False, refused: str = "") -> None:
        self.waiting = waiting
        self.asked_now = asked_now
        self.refused = refused
        #: What ``bearer`` raises, as a sign-in cut off mid-answer does.
        self.fails: BaseException | None = None
        self.issued = 0
        self.refreshes = 0
        self.revoked = False

    @property
    def granted(self) -> bool:
        return not (self.waiting or self.refused)

    def bearer(self) -> str:
        if self.refused:
            raise mcp_serve_grant.Refused(self.refused)
        if self.waiting:
            raise mcp_serve_grant.Waiting(self.waiting, asked_now=self.asked_now)
        if self.fails is not None:
            raise self.fails
        self.issued = self.issued or 1
        return f"acc-{self.issued}"

    def refreshed(self, stale: str) -> str:
        self.refreshes += 1
        self.issued += 1
        return f"acc-{self.issued}"

    def revoke(self) -> None:
        self.revoked = True


def _refusal(status: int, body: dict[str, Any]) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(
        "http://127.0.0.1/", status, "refused", {}, io.BytesIO(json.dumps(body).encode())
    )


def _expired() -> urllib.error.HTTPError:
    error = {"code": "invalid_token", "message": "The access token has expired."}
    return _refusal(401, {"error": error})


@pytest.fixture
def gateway(monkeypatch: pytest.MonkeyPatch) -> _Gateway:
    fake = _Gateway()
    monkeypatch.setattr(mcp_serve_grant, "gateway_tcp_urlopen", fake)
    return fake


def _server(port: int = 5476, grant: Any = None) -> mcp_serve.BotsServer:
    """A server for the Bot ``research``, whose grant is *grant*: approved by default."""
    server = mcp_serve.BotsServer(port, ("research",))
    server._grant = grant if grant is not None else _FakeGrant()
    return server


def _served(
    monkeypatch: pytest.MonkeyPatch,
    grant: Any,
    bots: tuple[str, ...] = ("research",),
) -> dict[str, Any]:
    """``run_mcp_server`` for *bots* with *grant*, as the stdio loop gets it."""
    served: dict[str, Any] = {}

    def loop(name: str, version: str, list_tools: Any, call_tool: Any, **kw: Any) -> None:
        served.update(
            tools=[tool["name"] for tool in list_tools()], call=call_tool, loop_options=kw
        )

    monkeypatch.setattr(mcp_serve, "run_mcp_stdio_loop", loop)
    monkeypatch.setattr(mcp_serve, "resolve_client_port", lambda cli_port: 5476)
    monkeypatch.setattr(mcp_serve, "LocalGrant", lambda port, names: grant)
    mcp_serve.run_mcp_server(bots)
    return served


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
    server = _server()

    reply = _ask(server, {"bot": "research", "message": "Capital of France?"})
    wait_until(reply._turn.done.is_set)
    text = _settle(reply, manual_clock)

    assert gateway.requests == [
        {
            "method": "POST",
            "url": "/v1/responses",
            "body": {"model": "research", "input": "Capital of France?", "stream": True},
            "auth": "Bearer acc-1",
        }
    ]
    hex_id = RESPONSE_ID.removeprefix("resp_")
    assert text.splitlines() == [
        "bot: research",
        f"response_id: {RESPONSE_ID}",
        f"dashboard: session resp-g-{hex_id}, in Sessions (Older Sessions once it ends)",
        f"conversation: {CONVERSATION_ID} (pass it to ask_bot to continue)",
        "",
        "Paris is the capital.",
    ]
    # An ended turn is not held: get_reply reads it from the gateway's record.
    assert server._turns == {}


def test_the_dashboard_line_names_the_session_the_gateway_runs_a_grants_turn_in():
    assert mcp_serve._SESSION_PREFIX == crew_api_app_turn.GRANT_SLOT_PREFIX


def test_ask_bot_sends_nothing_until_the_loop_steps_the_call(gateway: _Gateway, manual_clock):
    """A call the stdio loop turns away before it parks it has started no turn."""
    gateway.answer("POST", "/v1/responses", _created() + _completed("ok"))
    grant = _FakeGrant()
    server = _server(grant=grant)

    reply = server.call("ask_bot", {"bot": "research", "message": "hi"})
    assert isinstance(reply, DeferredTool)
    assert gateway.requests == [] and grant.issued == 0

    reply.step()
    wait_until(reply._turn.done.is_set)
    assert [r["url"] for r in gateway.requests] == ["/v1/responses"]


@pytest.mark.parametrize(
    ("name", "args"),
    [
        ("list_bots", {}),
        ("ask_bot", {"bot": "research", "message": "hi"}),
        ("get_reply", {"response_id": RESPONSE_ID}),
    ],
)
def test_with_no_bot_named_each_tool_asks_for_one(gateway: _Gateway, name: str, args: dict):
    assert mcp_serve.BotsServer(5476).call(name, args) == (
        "Error: this server names no Bot to ask. Add --bot and a Bot's name to its command "
        "in the MCP client's config, once for each Bot, for example kirocrew mcp serve --bot "
        "research. Then restart the client."
    )
    assert gateway.requests == []


def test_the_call_that_asks_for_the_grant_answers_at_once_how_the_owner_approves_it(
    gateway: _Gateway,
):
    grant = _FakeGrant(waiting="the owner of this Kiro Crew has not approved it", asked_now=True)

    call = _server(grant=grant).call("ask_bot", {"bot": "research", "message": "hi"})

    assert isinstance(call, DeferredTool)
    assert call.step() == "Error: the owner of this Kiro Crew has not approved it"
    assert gateway.requests == []


def test_a_later_call_waits_for_the_owner_then_runs_its_tool(
    gateway: _Gateway, manual_clock, monkeypatch: pytest.MonkeyPatch
):
    manual_clock.install(monkeypatch, mcp_serve)
    gateway.answer("POST", "/v1/responses", _created() + _completed("Approved and answered."))
    grant = _FakeGrant(waiting="not approved yet")
    call = _server(grant=grant).call("ask_bot", {"bot": "research", "message": "hi"})
    assert isinstance(call, DeferredTool)

    assert call.step() is None and gateway.requests == []
    grant.waiting = ""
    first = call.step()
    # The tool's own call now runs the turn; settle it once the turn has ended.
    wait_until(lambda: call._then is not None and call._then._turn.done.is_set())

    text = first if first is not None else _settle(call, manual_clock)
    assert text.endswith("\n\nApproved and answered.")
    assert [r["auth"] for r in gateway.requests] == ["Bearer acc-1"]


def test_a_later_call_answers_again_when_the_owner_does_not_answer_within_the_wait(
    gateway: _Gateway, manual_clock, monkeypatch: pytest.MonkeyPatch
):
    manual_clock.install(monkeypatch, mcp_serve)
    grant = _FakeGrant(waiting="not approved yet")

    call = _server(grant=grant).call("list_bots", {})

    assert _settle(call, manual_clock) == "Error: not approved yet"
    assert sum(manual_clock.sleeps) >= mcp_serve.WAIT_SECS
    assert gateway.requests == []


@pytest.mark.parametrize(
    ("granted_at", "answered_at"),
    [(60.0, mcp_serve.WAIT_SECS), (85.0, 85.0 + mcp_serve.LATE_GRANT_SECS)],
    ids=["mid-wait", "at-its-end"],
)
def test_a_call_that_waited_for_the_owner_waits_for_its_reply_only_for_the_rest_of_its_wait(
    gateway: _Gateway, manual_clock, monkeypatch: pytest.MonkeyPatch, granted_at, answered_at
):
    """One call has one wait, so the client hears from it within its 120 s. An owner who
    answers near its end still leaves the turn the seconds it needs to start."""
    manual_clock.install(monkeypatch, mcp_serve)
    stream = _HeldStream(_completed("Done after the wait."))
    gateway.answer("POST", "/v1/responses", stream)
    grant = _FakeGrant(waiting="not approved yet")
    server = _server(grant=grant)
    call = server.call("ask_bot", {"bot": "research", "message": "Clean the build"})
    began = manual_clock.monotonic()
    assert call.step() is None

    manual_clock.advance(granted_at)
    grant.waiting = ""
    assert call.step() is None
    wait_until(lambda: RESPONSE_ID in server._turns)
    running = _settle(call, manual_clock)

    assert manual_clock.monotonic() - began == answered_at
    assert running.splitlines()[-1] == (
        "The Bot is still working, and it may be waiting for an approval in the Kiro "
        "Crew dashboard. Call get_reply with this response_id to wait again."
    )
    stream.release.set()
    wait_until(call._then._turn.done.is_set)


def test_a_call_given_up_while_it_waits_for_the_owner_is_retried_and_sends_nothing(
    gateway: _Gateway,
):
    gateway.answer("POST", "/v1/responses", _created() + _completed("ok"))
    grant = _FakeGrant(waiting="not approved yet")
    call = _server(grant=grant).call("ask_bot", {"bot": "research", "message": "hi"})
    assert isinstance(call, DeferredTool)

    assert call.abandon() is None
    grant.waiting = ""
    assert call.step() is None

    assert gateway.requests == []


def test_a_grant_that_cannot_come_is_answered_in_its_own_words(gateway: _Gateway):
    grant = _FakeGrant(refused="the owner denied this server's grant request")

    call = _server(grant=grant).call("list_bots", {})

    assert isinstance(call, DeferredTool)
    assert call.step() == "Error: the owner denied this server's grant request"
    assert gateway.requests == []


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
    server = _server()

    reply = _ask(server, {"bot": "research", "message": "How did the build go?"})
    wait_until(reply._turn.done.is_set)
    lines = _settle(reply, manual_clock).splitlines()

    assert lines[0] == "bot: research"
    assert lines[-2:] == ["", "Error: the build failed."]


def test_a_failed_turn_answers_its_error_first_then_its_ids(gateway: _Gateway, manual_clock):
    failed = dict(_response("failed"), error={"code": "server_error", "message": "no model"})
    stream = _created() + _frame({"type": "response.failed", "response": failed})
    gateway.answer("POST", "/v1/responses", stream)
    server = _server()

    reply = _ask(server, {"bot": "research", "message": "hi"})
    wait_until(reply._turn.done.is_set)
    lines = _settle(reply, manual_clock).splitlines()

    assert lines[:3] == ["Error: the Bot's turn failed: no model", "", "bot: research"]
    assert f"conversation: {CONVERSATION_ID} (pass it to ask_bot to continue)" in lines


class _ResetStream(_Body):
    """A stream whose connection is reset after what it read."""

    def __iter__(self) -> Any:
        yield from self.getvalue().splitlines(keepends=True)
        raise ConnectionResetError(104, "Connection reset by peer")


def test_a_stream_cut_after_the_turn_started_names_the_turn_that_did_not_finish(
    gateway: _Gateway, manual_clock
):
    gateway.answer("POST", "/v1/responses", _ResetStream(_created()))
    server = _server()

    reply = _ask(server, {"bot": "research", "message": "hi"})
    wait_until(reply._turn.done.is_set)
    lines = _settle(reply, manual_clock).splitlines()

    assert lines[0] == (
        "Error: the Bot's turn did not finish: the connection to Kiro Crew was lost "
        "(ConnectionResetError)"
    )
    assert f"response_id: {RESPONSE_ID}" in lines


def test_a_conversation_id_continues_that_conversation(gateway: _Gateway, manual_clock):
    gateway.answer("POST", "/v1/responses", _created() + _completed("You asked about France."))
    server = _server()

    reply = _ask(
        server, {"bot": "research", "message": "What did I ask?", "conversation": CONVERSATION_ID}
    )
    wait_until(reply._turn.done.is_set)

    assert _settle(reply, manual_clock).endswith("\n\nYou asked about France.")
    assert gateway.requests[0]["body"]["conversation"] == CONVERSATION_ID


def test_a_turn_past_the_wait_names_ids_without_reading_approvals_and_get_reply_returns_it(
    gateway: _Gateway, manual_clock, monkeypatch: pytest.MonkeyPatch
):
    manual_clock.install(monkeypatch, mcp_serve)
    stream = _HeldStream(_completed("Done after the approval."))
    gateway.answer("POST", "/v1/responses", stream)
    server = _server()

    reply = _ask(server, {"bot": "research", "message": "Clean the build"})
    # The turn is held once its ids are in: get_reply below reads it from there.
    wait_until(lambda: RESPONSE_ID in server._turns)
    running = _settle(reply, manual_clock)

    assert running.splitlines()[0] == "bot: research"
    assert running.splitlines()[-1] == (
        "The Bot is still working, and it may be waiting for an approval in the Kiro "
        "Crew dashboard. Call get_reply with this response_id to wait again."
    )
    assert f"response_id: {RESPONSE_ID}" in running.splitlines()
    assert not any(request["url"].startswith("/v1/crew/approvals") for request in gateway.requests)

    again = server.call("get_reply", {"response_id": RESPONSE_ID})
    stream.release.set()
    wait_until(again._turn.done.is_set)
    assert _settle(again, manual_clock).endswith("\n\nDone after the approval.")
    assert stream.closed.is_set()


class _CutStream(_Body):
    """A stream that ends in the error its socket raises after reading nothing for a
    whole timeout."""

    def __iter__(self) -> Any:
        yield from self.getvalue().splitlines(keepends=True)
        raise TimeoutError("timed out")


def test_a_turn_silent_for_as_long_as_a_turn_may_run_still_brings_its_reply(
    gateway: _Gateway, manual_clock
):
    # The gateway sends nothing while a Bot makes tool calls without reply text, for at
    # most the longest a turn may run.
    silence = CHAT_TURN_TIMEOUT_MAX

    def stream(timeout: float) -> Any:
        if timeout <= silence:
            return _CutStream(_created())
        return _Body(_created() + _completed("Built and tested."))

    gateway.answer("POST", "/v1/responses", stream)
    server = _server()

    reply = _ask(server, {"bot": "research", "message": "Build it and run the tests"})
    wait_until(reply._turn.done.is_set)

    assert _settle(reply, manual_clock).endswith("\n\nBuilt and tested.")


@pytest.mark.parametrize(
    ("error", "answer"),
    [
        (
            mcp_serve_grant.Refused("the connection to Kiro Crew was lost (IncompleteRead)"),
            "the connection to Kiro Crew was lost (IncompleteRead)",
        ),
        # Any other failure the turn thread meets must still end the call's wait.
        (RuntimeError("unexpected"), "the request to Kiro Crew failed (RuntimeError)"),
    ],
)
def test_a_sign_in_cut_off_mid_answer_still_ends_the_call_at_once(
    gateway: _Gateway, manual_clock, error: BaseException, answer: str
):
    grant = _FakeGrant()
    grant.fails = error
    server = _server(grant=grant)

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
    server = _server()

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
    reply = mcp_serve._Reply(_server(), turn)

    reply.cancel()

    assert turn._abandoned


def test_a_call_abandoned_before_its_first_step_is_retried_and_never_sends_its_turn(
    gateway: _Gateway,
):
    gateway.answer("POST", "/v1/responses", _created() + _completed("ok"))
    grant = _FakeGrant()
    server = _server(grant=grant)
    reply = server.call("ask_bot", {"bot": "research", "message": "hi"})
    assert isinstance(reply, mcp_serve._Reply)

    assert reply.abandon() is None
    reply.step()

    assert gateway.requests == [] and grant.issued == 0


def test_a_call_abandoned_after_its_turn_started_names_the_turn_and_invites_no_retry(
    gateway: _Gateway,
):
    stream = _HeldStream(_completed("Done."))
    gateway.answer("POST", "/v1/responses", stream)
    server = _server()
    reply = _ask(server, {"bot": "research", "message": "Clean the build"})
    wait_until(lambda: RESPONSE_ID in server._turns)

    text = reply.abandon()
    stream.release.set()
    wait_until(stream.closed.is_set)

    assert text is not None
    assert text.splitlines()[0] == (
        "Error: this server stopped waiting before the Bot's turn finished. A retry "
        "would send the message again, so check the turn in the Kiro Crew dashboard first."
    )
    assert "get_reply" not in text
    assert f"response_id: {RESPONSE_ID}" in text.splitlines()
    assert [r["url"] for r in gateway.requests] == ["/v1/responses"]


def test_a_call_abandoned_while_its_turn_starts_stops_the_turn_and_invites_no_retry(
    gateway: _Gateway,
):
    stream = _LateStream()
    gateway.answer("POST", "/v1/responses", stream)
    server = _server()
    reply = _ask(server, {"bot": "research", "message": "hi"})
    wait_until(lambda: gateway.requests)

    text = reply.abandon()
    stream.release.set()
    wait_until(stream.closed.is_set)

    assert text == (
        "Error: this server stopped waiting before Kiro Crew started the Bot's turn. "
        "If it starts later, it is stopped at once. Check the dashboard before you "
        "send the message again.\n\nbot: research"
    )
    assert reply._turn.response_id == "" and server._turns == {}


def test_get_reply_reads_a_turn_this_process_does_not_hold_from_the_gateway(gateway: _Gateway):
    gateway.answer(
        "GET", f"/v1/responses/{RESPONSE_ID}", json.dumps(_response("completed", "Kept.")).encode()
    )

    text = _server().call("get_reply", {"response_id": RESPONSE_ID})

    assert isinstance(text, str) and text.endswith("\n\nKept.")
    assert f"conversation: {CONVERSATION_ID} (pass it to ask_bot to continue)" in text


def test_get_reply_for_a_running_turn_this_process_did_not_start_says_where_it_shows(
    gateway: _Gateway,
):
    gateway.answer(
        "GET", f"/v1/responses/{RESPONSE_ID}", json.dumps(_response("in_progress")).encode()
    )

    text = _server().call("get_reply", {"response_id": RESPONSE_ID})

    assert isinstance(text, str)
    assert text.splitlines()[-1] == (
        "This turn is still running, and this MCP server did not start it, so it cannot "
        "wait for it. Its reply shows in the Kiro Crew dashboard."
    )
    assert f"response_id: {RESPONSE_ID}" in text.splitlines()


def test_a_served_get_reply_sends_nothing_for_an_id_that_names_another_route(
    gateway: _Gateway, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.delenv("KIROCREW_SPAWNED", raising=False)
    served = _served(monkeypatch, _FakeGrant())

    answer = served["call"]("get_reply", {"response_id": "../crew/bots"})

    assert answer.startswith("Error:")
    assert gateway.requests == []


def test_a_served_ask_bot_and_get_reply_with_healthy_ids_reach_the_gateway(
    gateway: _Gateway, manual_clock, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.delenv("KIROCREW_SPAWNED", raising=False)
    gateway.answer("POST", "/v1/responses", _created() + _completed("Served."))
    gateway.answer(
        "GET", f"/v1/responses/{RESPONSE_ID}", json.dumps(_response("completed", "Kept.")).encode()
    )
    served = _served(monkeypatch, _FakeGrant())

    asked = served["call"](
        "ask_bot", {"bot": "research", "message": "hi", "conversation": CONVERSATION_ID}
    )
    assert isinstance(asked, DeferredTool)
    assert _settle(asked, manual_clock).endswith("\n\nServed.")
    read = served["call"]("get_reply", {"response_id": RESPONSE_ID})

    assert isinstance(read, str) and read.endswith("\n\nKept.")
    assert [r["url"] for r in gateway.requests] == [
        "/v1/responses",
        f"/v1/responses/{RESPONSE_ID}",
    ]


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
    answer = _server().call("get_reply", {"response_id": response_id})

    assert isinstance(answer, str) and answer.startswith("Error: get_reply takes")
    assert gateway.requests == []


def test_get_reply_takes_the_gateways_own_response_id_shape():
    assert mcp_serve._RESPONSE_ID_RE.pattern == crew_api_response_records._ID_RE.pattern


def test_an_access_token_that_ended_on_the_way_is_refreshed_once_and_the_request_sent_again(
    gateway: _Gateway, manual_clock
):
    gateway.answer("POST", "/v1/responses", _expired(), _created() + _completed("ok"))
    server = _server()

    reply = _ask(server, {"bot": "research", "message": "hi"})
    wait_until(reply._turn.done.is_set)

    assert _settle(reply, manual_clock).endswith("\n\nok")
    assert [r["auth"] for r in gateway.requests] == ["Bearer acc-1", "Bearer acc-2"]
    assert server._grant.refreshes == 1


def test_a_second_401_after_the_refresh_ends_the_call_in_the_gateways_words(
    gateway: _Gateway, manual_clock
):
    gateway.answer("POST", "/v1/responses", _expired(), _expired())
    server = _server()

    reply = _ask(server, {"bot": "research", "message": "hi"})
    wait_until(reply._turn.done.is_set)

    assert _settle(reply, manual_clock) == "Error: The access token has expired."
    assert [r["auth"] for r in gateway.requests] == ["Bearer acc-1", "Bearer acc-2"]
    assert server._grant.refreshes == 1


@pytest.mark.parametrize(
    ("status", "code", "message"),
    [
        (401, "token_revoked", "The grant was revoked."),
        (403, "grant_paused", "The grant is paused."),
    ],
)
def test_a_revoked_or_paused_grant_is_answered_in_the_gateways_words_with_no_refresh(
    gateway: _Gateway, status: int, code: str, message: str
):
    gateway.answer(
        "GET", "/v1/crew/bots", _refusal(status, {"error": {"code": code, "message": message}})
    )
    server = _server()

    assert server.call("list_bots", {}) == f"Error: {message}"
    assert server._grant.refreshes == 0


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
    server = _server()

    reply = _ask(server, {"bot": "nobody", "message": "hi"})
    wait_until(reply._turn.done.is_set)

    assert _settle(reply, manual_clock) == (
        "Error: no agent or Bot has that name. This server can ask only the Bots its grant "
        "holds: list_bots names them."
    )


def test_a_gateway_that_is_not_running_is_named(gateway: _Gateway):
    refused = urllib.error.URLError(ConnectionRefusedError(111, "Connection refused"))
    gateway.answer("GET", "/v1/crew/bots", refused)

    assert _server(6123).call("list_bots", {}) == (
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

    text = _server().call("list_bots", {})

    assert text.splitlines() == [
        "The Kiro Crew Bots this server may ask (pass a name to ask_bot):",
        "- research (busy): Finds sources",
        "- writer (idle)",
    ]
    assert [r["url"] for r in gateway.requests] == [
        "/v1/crew/bots?limit=100",
        "/v1/crew/bots?limit=100&after=research",
    ]
    assert {r["auth"] for r in gateway.requests} == {"Bearer acc-1"}


def test_list_bots_says_when_it_stops_with_more_bots_to_read(gateway: _Gateway):
    page = {"data": [{"id": "research", "status": "idle"}], "has_more": True}
    gateway.answer("GET", "/v1/crew/bots", json.dumps(page).encode())

    text = _server().call("list_bots", {})

    assert len(gateway.requests) == mcp_serve._BOT_PAGES
    assert text.splitlines()[-1] == (
        f"This shows the first {mcp_serve._BOT_PAGES} Bots, and there are more. ask_bot also "
        "takes the name of a Bot not shown here."
    )


def test_list_bots_at_its_row_cap_keeps_whole_rows_under_the_reply_cap_and_counts_the_rest(
    gateway: _Gateway,
):
    """A full roster of the longest names, each with a long description: every description
    kept is cut, no name is, and the rows past the tool-reply cut are counted."""
    size, total = mcp_serve._BOT_PAGE_SIZE, mcp_serve._BOT_PAGES * mcp_serve._BOT_PAGE_SIZE
    names = [f"bot-{i:04d}-".ljust(constants.MAX_SHORT_STRING, "n") for i in range(total)]
    pages = [
        {
            "data": [
                {"id": name, "status": "idle", "description": "d" * 5_000}
                for name in names[start : start + size]
            ],
            "has_more": start + size < total,
        }
        for start in range(0, total, size)
    ]
    gateway.answer("GET", "/v1/crew/bots", *(json.dumps(page).encode() for page in pages))

    text = _server().call("list_bots", {})

    assert len(text) <= MAX_RESPONSE_LEN
    assert build_tool_response(text)["content"][0]["text"] == text
    lines = text.splitlines()
    shown = lines[1:-1]
    description = "d" * (mcp_serve._DESCRIPTION_CHARS - 1) + "…"
    assert 0 < len(shown) < total
    assert shown == [f"- {name} (idle): {description}" for name in names[: len(shown)]]
    assert lines[-1] == (
        f"This shows the first {len(shown)} Bots. {total - len(shown)} more were left out to "
        f"keep this answer under {MAX_RESPONSE_LEN:,} characters. ask_bot also takes the name "
        "of a Bot not shown here."
    )


def test_ask_bot_accepts_the_full_member_name_limit_and_refuses_one_more(
    gateway: _Gateway, manual_clock, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.delenv("KIROCREW_SPAWNED", raising=False)
    longest = "n" * constants.MAX_SHORT_STRING
    gateway.answer("POST", "/v1/responses", _created() + _completed("Accepted."))
    served = _served(monkeypatch, _FakeGrant(), (longest,))

    accepted = served["call"]("ask_bot", {"bot": longest, "message": "hi"})
    assert isinstance(accepted, DeferredTool)
    assert _settle(accepted, manual_clock).endswith("\n\nAccepted.")
    refused = served["call"]("ask_bot", {"bot": longest + "n", "message": "hi"})

    assert isinstance(refused, str) and refused.startswith("Error:")
    assert [request["body"]["model"] for request in gateway.requests] == [longest]


@pytest.mark.parametrize("spawned", [True, False])
def test_a_process_kiro_crew_started_lists_no_tools(monkeypatch: pytest.MonkeyPatch, spawned):
    if spawned:
        monkeypatch.setenv("KIROCREW_SPAWNED", "1")
    else:
        monkeypatch.delenv("KIROCREW_SPAWNED", raising=False)

    served = _served(monkeypatch, _FakeGrant())

    if spawned:
        assert served["tools"] == []
        assert served["call"]("list_bots", {}).startswith("Error:")
        assert served["loop_options"]["signal_cleanup"] is None
    else:
        assert served["tools"] == ["list_bots", "ask_bot", "get_reply"]
        assert callable(served["loop_options"]["signal_cleanup"])


def test_the_server_gives_its_grant_up_when_the_client_closes_it(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("KIROCREW_SPAWNED", raising=False)
    grant = _FakeGrant()

    _served(monkeypatch, grant)

    assert grant.revoked


def test_a_signal_during_the_revoke_after_the_client_closes_it_is_held_off(
    monkeypatch: pytest.MonkeyPatch,
):
    """The stdio loop puts the earlier SIGINT and SIGTERM handlers back when stdin ends,
    so the revoke that follows must not be cut short by either signal."""
    monkeypatch.delenv("KIROCREW_SPAWNED", raising=False)
    grant = _FakeGrant()
    during: list[tuple[Any, Any]] = []
    monkeypatch.setattr(
        grant,
        "revoke",
        lambda: during.append((signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM))),
    )
    before = (signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM))

    _served(monkeypatch, grant)

    assert during == [(signal.SIG_IGN, signal.SIG_IGN)]
    assert (signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM)) == before


def _parse(*argv: str) -> argparse.Namespace:
    """*argv* as ``kirocrew`` parses its ``mcp`` command."""
    parser = argparse.ArgumentParser()
    cli_parser_gateway.register_mcp_parser(parser.add_subparsers(dest="command"))
    return parser.parse_args(list(argv))


def test_kirocrew_mcp_serve_parses_into_the_mcp_handler_namespace():
    args = _parse("mcp", "serve")

    assert (args.command, args.mcp_action, args.bot) == ("mcp", "serve", [])


def test_kirocrew_mcp_serve_passes_each_bot_to_the_server(monkeypatch: pytest.MonkeyPatch):
    given: list[Any] = []
    monkeypatch.setattr(mcp_serve, "run_mcp_server", given.append)

    assert (
        cli_commands_mcp.mcp_cmd(_parse("mcp", "serve", "--bot", "research", "--bot", "writer"))
        == 0
    )

    assert given == [["research", "writer"]]


@pytest.mark.parametrize("spawned", [True, False])
def test_kirocrew_mcp_serve_runs_the_server_and_writes_nothing_to_stdout(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], spawned: bool
):
    """stdout is the client's MCP channel, so any other byte there breaks the client."""
    served: list[str] = []
    monkeypatch.setattr(
        mcp_serve, "run_mcp_stdio_loop", lambda name, *_args, **_kw: served.append(name)
    )
    monkeypatch.setattr(mcp_serve, "resolve_client_port", lambda cli_port: 5476)
    if spawned:
        monkeypatch.setenv("KIROCREW_SPAWNED", "1")
    else:
        monkeypatch.delenv("KIROCREW_SPAWNED", raising=False)

    assert cli_commands_mcp.mcp_cmd(_parse("mcp", "serve", "--bot", "research")) == 0

    assert served == [mcp_serve.SERVER_NAME]
    assert capsys.readouterr().out == ""


def test_http_error_reason_reads_a_crew_api_refusal():
    refusal = _refusal(404, {"error": {"code": "not_found", "message": "no such response"}})

    assert http_error_reason(refusal) == "no such response"
