"""The error shape of the three chat ``POST`` routes when a layer in front refuses."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from yarl import URL

from kiro_crew.dashboard.crew_api_contract_refusals import contract_refusals_middleware
from kiro_crew.relay_viewer.browser_origin import _SID_CHARS, _SID_LENGTH

CREATE = "/v1/crew/chats"
SEND = "/v1/crew/chats/chat_1/messages"
CLOSE = "/v1/crew/chats/chat_1/close"
REOPEN = "/v1/crew/chats/chat_1/reopen"
CANCEL = "/v1/crew/chats/chat_1/cancel"
#: A route beside them that this layer leaves alone.
OTHER = "/v1/crew/chats/chat_1/other"
#: A well-formed relayed-Crew ``sid``, which the relay router serves itself.
_SID = (min(_SID_CHARS) * _SID_LENGTH).upper()

#: What a layer in front answers: its status, its body, and the code the client gets.
LAYERS = {
    "prune": (503, {"error": "tidying", "code": "prune_in_progress"}, "prune_in_progress"),
    "sign-in": (403, {"error": "locked", "code": "lts_gate_closed"}, "lts_gate_closed"),
    "relay": (403, {"error": "no", "code": "relay_not_owner"}, "relay_not_owner"),
    "host": (403, "Host header not allowed.", "origin_not_allowed"),
    "size": (413, {"error": "payload too large", "code": "payload_too_large"}, "payload_too_large"),
    "encoding": (415, {"error": "x", "code": "unsupported_content_encoding"}, None),
    "rate": (429, {"error": "slow down", "code": "session_create_rate"}, "session_create_rate"),
    "stopping": (503, {"error": "stopping", "code": "shutting_down"}, "shutting_down"),
}
RAISED = {
    403: web.HTTPForbidden,
    415: web.HTTPUnsupportedMediaType,
    429: web.HTTPTooManyRequests,
    503: web.HTTPServiceUnavailable,
}


def _app(answer: Any) -> web.Application:
    app = web.Application(middlewares=[contract_refusals_middleware])
    app.router.add_post(CREATE, answer)
    for action in ("messages", "close", "reopen", "cancel", "other"):
        app.router.add_post(f"/v1/crew/chats/{{chat_id}}/{action}", answer)
    app.router.add_get(CREATE, answer)
    app.router.add_get("/v1/crew/chats/{chat_id}/queue", answer)
    app.router.add_delete("/v1/crew/chats/{chat_id}/queue/{message_id}", answer)
    app.router.add_post("/v1/crew/chats/{chat_id}/queue/{message_id}/run", answer)
    return app


def _refusing(status: int, body: Any, how: str) -> Any:
    async def _answer(request: web.Request) -> web.StreamResponse:
        text = body if isinstance(body, str) else json.dumps(body)
        sent: dict[str, Any] = {
            "text": text,
            "content_type": "text/plain" if isinstance(body, str) else "application/json",
            "headers": {"Retry-After": "7", "X-Auth-Required": "true"},
        }
        if how == "raised":
            if status == 413:
                raise web.HTTPRequestEntityTooLarge(1, 2, **sent)
            raise RAISED[status](**sent)
        response = web.Response(status=status, **sent)
        response.set_cookie("seen", "1")
        return response

    return _answer


@pytest.mark.asyncio
@pytest.mark.parametrize("path", [CREATE, SEND, CANCEL, CLOSE, REOPEN])
@pytest.mark.parametrize("how", ["returned", "raised"])
@pytest.mark.parametrize("layer", LAYERS)
async def test_a_refusal_keeps_its_status_code_and_headers(path, how, layer) -> None:
    status, body, code = LAYERS[layer]
    async with TestClient(TestServer(_app(_refusing(status, body, how)))) as client:
        resp = await client.post(path)
        error = (await resp.json())["error"]
        assert (resp.status, error["code"]) == (status, code or body["code"])
        assert error["request_id"] == resp.headers["X-Request-Id"]
        assert resp.headers["Crew-API-Version"]
        assert resp.headers.getall("Retry-After") == ["7"]
        assert resp.headers["X-Auth-Required"] == "true"
        assert resp.content_type == "application/json"
        assert how == "raised" or resp.cookies["seen"].value == "1"


@pytest.mark.asyncio
async def test_another_route_and_another_web_origin_keep_their_answer() -> None:
    body = {"error": "no", "code": "x"}
    async with TestClient(TestServer(_app(_refusing(403, body, "returned")))) as client:
        for other in (
            await client.get(CREATE),
            await client.post(OTHER),
            await client.get("/v1/crew/chats/chat_1/queue"),
            await client.post("/v1/crew/chats/a%2Fmessages/other"),
            await client.post(CREATE, headers={"Host": "demo.apps.localhost:7777"}),
            await client.post(CREATE, headers={"Host": "kcr-1.localhost:7777"}),
            await client.post(CREATE, headers={"Host": f"KCR-{_SID}.LOCALHOST.:7777"}),
        ):
            assert (other.status, await other.json()) == (403, body)


@pytest.mark.asyncio
@pytest.mark.parametrize(("method", "path"), [("DELETE", "/msg_1"), ("POST", "/msg_1/run")])
async def test_the_queue_routes_that_change_something_are_covered(method, path) -> None:
    refusing = _refusing(403, "Origin not allowed.", "returned")
    async with TestClient(TestServer(_app(refusing))) as client:
        resp = await client.request(method, "/v1/crew/chats/chat_1/queue" + path)
        assert (resp.status, (await resp.json())["error"]["code"]) == (403, "origin_not_allowed")


@pytest.mark.asyncio
@pytest.mark.parametrize("host", ["kcr-editor.example", "KCR-EDITOR.EXAMPLE:7777"])
async def test_a_kcr_name_the_relay_router_does_not_take_is_refused_in_the_contracts_shape(
    host,
) -> None:
    refusing = _refusing(403, "Host header not allowed.", "returned")
    async with TestClient(TestServer(_app(refusing))) as client:
        resp = await client.post(CREATE, headers={"Host": host})
        error = (await resp.json())["error"]
        assert (resp.status, error["code"]) == (403, "origin_not_allowed")
        assert error["request_id"] == resp.headers["X-Request-Id"]


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/v1/crew/chats/a%2Fb/messages", "/v1/crew/ch%61ts/a/messages"])
async def test_a_path_the_router_takes_for_the_route_is_covered_however_it_is_spelled(path) -> None:
    refusing = _refusing(403, "Host header not allowed.", "returned")
    async with TestClient(TestServer(_app(refusing))) as client:
        resp = await client.post(URL(path, encoded=True))
        assert resp.status == 403, await resp.text()
        assert (await resp.json())["error"]["code"] == "origin_not_allowed"


@pytest.mark.asyncio
async def test_a_path_or_a_method_with_no_covered_route_keeps_its_answer() -> None:
    refusing = _refusing(403, "Host header not allowed.", "returned")
    async with TestClient(TestServer(_app(refusing))) as client:
        for method, path, status in (
            ("POST", "/v1/crew/chats/", 404),
            ("POST", "/v1/crew/chats/a/b/messages", 404),
            ("PUT", CREATE, 405),
            ("GET", SEND, 405),
        ):
            resp = await client.request(method, path)
            assert (resp.status, resp.content_type) == (status, "text/plain")


@pytest.mark.asyncio
@pytest.mark.parametrize("path", [CREATE, SEND, CANCEL])
async def test_a_success_and_a_contract_error_go_on_as_they_are(path) -> None:
    made = web.json_response({"id": "chat_1"}, status=201)
    error = {"error": {"type": "conflict_error", "code": "chat_busy", "final": "x"}}
    refused = web.json_response(error, status=409, headers={"Retry-After": "2"})
    answers = iter([made, refused])

    async def _answer(request: web.Request) -> web.StreamResponse:
        return next(answers)

    async with TestClient(TestServer(_app(_answer))) as client:
        resp = await client.post(path)
        assert (resp.status, await resp.json()) == (201, {"id": "chat_1"})
        resp = await client.post(path)
        assert (resp.status, await resp.json()) == (409, error)
        assert resp.headers["Retry-After"] == "2"


@pytest.mark.asyncio
@pytest.mark.parametrize("path", [CREATE, SEND, CANCEL])
async def test_an_error_nothing_caught_is_the_contracts_500(path) -> None:
    async def _answer(request: web.Request) -> web.StreamResponse:
        raise RuntimeError("secret path")

    async with TestClient(TestServer(_app(_answer))) as client:
        resp = await client.post(path)
        raw = await resp.text()
        assert (resp.status, json.loads(raw)["error"]["code"]) == (500, "internal_error")
        assert "secret path" not in raw


@pytest.mark.asyncio
@pytest.mark.parametrize("left", [ConnectionResetError, asyncio.CancelledError])
async def test_a_caller_that_left_or_a_stop_is_not_answered(left) -> None:
    from aiohttp.test_utils import make_mocked_request

    async def _handler(request: web.Request) -> web.StreamResponse:
        raise left()

    with pytest.raises(left):
        await contract_refusals_middleware(make_mocked_request("POST", CREATE), _handler)
