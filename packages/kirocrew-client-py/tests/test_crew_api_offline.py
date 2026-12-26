"""Checks that need no gateway: the generated code against the spec, and the wrapper against a fake server."""

from __future__ import annotations

import asyncio
import inspect
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest

from kirocrew_client import (
    AsyncCrew,
    Crew,
    CrewApiError,
    CrewError,
    CrewResponseError,
    StreamClosedError,
    aio,
    api,
    astream_chat,
    astream_events,
    astream_response,
    models,
    stream_chat,
    stream_events,
    stream_response,
)

# The bundled spec and the operation names live beside the TypeScript client.
SDK = Path(__file__).resolve().parents[2] / "crew-sdk"
SPEC = json.loads((SDK / "spec" / "crew-api.openapi.json").read_text("utf-8"))
NAMES = json.loads((SDK / "tools" / "operation_names.json").read_text("utf-8"))
METHODS = ("get", "post", "put", "patch", "delete")
SPEC_OPS = {
    op["operationId"]: (method.upper(), path)
    for path, item in SPEC["paths"].items()
    for method, op in item.items()
    if method in METHODS
}


def _deref(node: dict[str, Any]) -> dict[str, Any]:
    while "$ref" in node:
        section, name = node["$ref"].removeprefix("#/components/").split("/", 1)
        node = SPEC["components"][section][name]
    return node


def _examples() -> list[tuple[str, str, Any]]:
    """(where, schema name, example) for every JSON example the spec gives with a named schema."""
    found = []
    for path, item in SPEC["paths"].items():
        for method, op in item.items():
            if method not in METHODS:
                continue
            for status, raw in op["responses"].items():
                media = (_deref(raw).get("content") or {}).get("application/json") or {}
                name = (media.get("schema") or {}).get("$ref", "").rsplit("/", 1)[-1]
                values = [media["example"]] if "example" in media else [e["value"] for e in (media.get("examples") or {}).values()]
                found += [(f"{method.upper()} {path} {status}", name, value) for value in values if name]
    return found


def _snake(name: str) -> str:
    return re.sub(r"(?<=[a-z0-9])([A-Z])", r"_\1", name).lower()


def test_one_function_per_spec_operation_blocking_and_async() -> None:
    assert len(SPEC_OPS) == len(NAMES) > 0
    assert {op.id for op in api.OPERATIONS.values()} == set(SPEC_OPS)
    for op_id, (method, path) in SPEC_OPS.items():
        name = _snake(op_id)
        assert (api.OPERATIONS[name].method, api.OPERATIONS[name].path) == (method, path)
        assert inspect.isfunction(getattr(api, name))
        assert inspect.iscoroutinefunction(getattr(aio, name))


def test_every_operation_name_is_a_listed_verb_then_a_noun() -> None:
    assert len(NAMES) == len(set(NAMES.values()))
    assert {op.spec_id: op.id for op in api.OPERATIONS.values()} == NAMES
    for new in NAMES.values():
        assert re.match(r"^(list|get|create|update|delete|decide|renew|revoke|cancel|resume|run|search|rotate|close|reopen)[A-Z][A-Za-z]+$", new), new


@pytest.mark.parametrize(("where", "name", "example"), _examples(), ids=lambda v: v if isinstance(v, str) else "")
def test_every_spec_example_parses_with_its_generated_model(where: str, name: str, example: Any) -> None:
    getattr(models, name).model_validate(example)


def _crew(handler: Any, **kw: Any) -> Crew:
    return Crew("http://crew.test", http_client=httpx.Client(transport=httpx.MockTransport(handler)), **kw)


@pytest.mark.parametrize("client_type", (Crew, AsyncCrew))
async def test_default_read_timeout_exceeds_maximum_event_wait(client_type: type[Crew] | type[AsyncCrew]) -> None:
    parameters = map(_deref, SPEC["paths"]["/v1/crew/events"]["get"]["parameters"])
    wait = next(p for p in parameters if p["name"] == "wait")
    crew = client_type()
    try:
        read_timeout = crew._http.timeout.read
        assert read_timeout is not None and read_timeout > wait["schema"]["maximum"]
    finally:
        if isinstance(crew, AsyncCrew):
            await crew.aclose()
        else:
            crew.close()


def test_a_call_sends_the_credential_the_version_and_the_escaped_path() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"id": "conv_1", "object": "conversation", "created_at": 1, "metadata": {}})

    crew = _crew(handler, token=lambda: "tok-1")
    api.get_conversation(crew, "conv/1", x_request_id="req_x")
    request = seen[0]
    assert request.url.raw_path == b"/v1/conversations/conv%2F1"
    assert request.headers["authorization"] == "Bearer tok-1"
    assert request.headers["crew-api-version"] == "1.0"
    assert request.headers["x-request-id"] == "req_x"


def test_token_callback_can_exchange_credentials_without_reentering_itself() -> None:
    seen: list[httpx.Request] = []
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/v1/crew/token":
            assert "authorization" not in request.headers
            return httpx.Response(
                200,
                json={
                    "access_token": "tok-exchanged",
                    "token_type": "Bearer",
                    "expires_in": 300,
                    "grant_id": "grt_test",
                    "scope": "models:read",
                },
            )
        assert request.headers["authorization"] == "Bearer tok-exchanged"
        return httpx.Response(200, json={"object": "list", "data": []})

    def token() -> str:
        nonlocal calls
        calls += 1
        assert calls == 1, "token exchange must not re-enter the token callback"
        return api.create_entry_token(
            crew, {"grant_type": "client_credentials", "client_id": "ent_test", "client_secret": "ecs_test"}
        ).access_token

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        crew = Crew("http://crew.test", token=token, http_client=http)
        assert api.list_models(crew).data == []

    assert calls == 1
    assert [(r.method, r.url.path) for r in seen] == [("POST", "/v1/crew/token"), ("GET", "/v1/models")]


def test_async_token_callback_can_exchange_credentials_without_reentering_itself() -> None:
    seen: list[httpx.Request] = []
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/v1/crew/token":
            assert "authorization" not in request.headers
            return httpx.Response(
                200,
                json={
                    "access_token": "tok-exchanged",
                    "token_type": "Bearer",
                    "expires_in": 300,
                    "grant_id": "grt_test",
                    "scope": "models:read",
                },
            )
        assert request.headers["authorization"] == "Bearer tok-exchanged"
        return httpx.Response(200, json={"object": "list", "data": []})

    async def run() -> None:
        async def token() -> str:
            nonlocal calls
            calls += 1
            assert calls == 1, "token exchange must not re-enter the token callback"
            return (
                await aio.create_entry_token(
                    crew, {"grant_type": "client_credentials", "client_id": "ent_test", "client_secret": "ecs_test"}
                )
            ).access_token

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            crew = AsyncCrew("http://crew.test", token=token, http_client=http)
            assert (await aio.list_models(crew)).data == []

    asyncio.run(run())
    assert calls == 1
    assert [(r.method, r.url.path) for r in seen] == [("POST", "/v1/crew/token"), ("GET", "/v1/models")]


def test_a_refusal_raises_the_typed_error() -> None:
    body = {"error": {"type": "authentication_error", "code": "invalid_token", "message": "no", "param": None, "request_id": "req_1"}}
    crew = _crew(lambda request: httpx.Response(401, json=body))
    with pytest.raises(CrewApiError) as caught:
        api.list_models(crew)
    error = caught.value
    assert (error.status, error.code, error.type, error.request_id) == (401, "invalid_token", "authentication_error", "req_1")
    assert isinstance(error.body, models.Error)


def test_an_undocumented_status_still_raises_with_the_status() -> None:
    crew = _crew(lambda request: httpx.Response(418, text="teapot"))
    with pytest.raises(CrewApiError) as caught:
        api.list_models(crew)
    assert (caught.value.status, caught.value.code, caught.value.body) == (418, None, None)


def test_a_refusal_message_with_its_code_beside_it_is_no_oauth_error() -> None:
    prune = {"error": "Bots are being tidied; retry shortly.", "code": "prune_in_progress"}
    with pytest.raises(CrewApiError) as caught:
        api.list_models(_crew(lambda request: httpx.Response(503, json=prune)))
    error = caught.value
    assert (error.status, error.code, error.type, error.message) == (503, "prune_in_progress", None, prune["error"])

    # The local authorization routes repeat the OAuth error name as `code`.
    oauth = {"error": "invalid_grant", "error_description": "used", "code": "invalid_grant"}
    with pytest.raises(CrewApiError) as caught:
        api.list_models(_crew(lambda request: httpx.Response(400, json=oauth)))
    error = caught.value
    assert (error.code, error.type, error.message) == ("invalid_grant", "oauth_error", "used")


def test_a_success_body_off_the_spec_is_reported_as_such() -> None:
    crew = _crew(lambda request: httpx.Response(200, json={"object": "list"}))
    with pytest.raises(CrewResponseError):
        api.list_models(crew)


def test_stream_response_asks_for_a_stream_and_parses_each_event() -> None:
    sse = (
        ": keep-alive\n\n"
        'event: response.output_text.delta\ndata: {"type":"response.output_text.delta","sequence_number":4,"delta":"hi"}\n\n'
        'event: response.completed\ndata: {"type":"response.completed","sequence_number":5}\n\n'
    )
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, text=sse, headers={"content-type": "text/event-stream"})

    events = list(stream_response(_crew(handler, token="tok-1"), {"model": "agent", "input": "hello"}))
    assert [e.type for e in events] == ["response.output_text.delta", "response.completed"]
    assert events[0].delta == "hi"
    assert json.loads(seen[0].content)["stream"] is True
    assert seen[0].headers["accept"] == "text/event-stream"


def test_a_request_model_goes_out_under_the_spec_field_names() -> None:
    """A field renamed in Python (`schema_`) is sent under its spec name (`schema`)."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, text="", headers={"content-type": "text/event-stream"})

    fmt = {"type": "json_schema", "name": "reply", "schema": {"type": "object"}}
    body = models.CreateResponseRequest.model_validate({"model": "agent", "input": "hi", "text": {"format": fmt}})
    with pytest.raises(CrewResponseError):
        api.create_response(_crew(handler, token="tok-1"), body)
    list(stream_response(_crew(handler, token="tok-1"), body))
    assert len(seen) == 2
    for request in seen:
        assert json.loads(request.content)["text"]["format"]["schema"] == {"type": "object"}


def test_the_entry_grant_model_reads_and_sends_its_own_fields() -> None:
    """Code that builds an entry grant works on the model's named fields and passes it as it is."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(201, json={})

    body = models.CreateEntryGrantRequest(kind="entry", client_name="CI", scopes=["responses:write"])
    assert (body.client_name, body.scopes) == ("CI", ["responses:write"])
    with pytest.raises(CrewResponseError):
        api.create_owner_entry_grant(_crew(handler, token="tok-1"), body)
    assert json.loads(seen[0].content) == {"kind": "entry", "client_name": "CI", "scopes": ["responses:write"]}


def test_a_chat_is_created_with_the_key_and_no_body_and_the_201_is_its_row() -> None:
    seen: list[httpx.Request] = []
    row = {
        "id": "chat_" + "0" * 32,
        "object": "chat",
        "instance": "crew-1",
        "title": None,
        "model": "ada",
        "parent_id": None,
        "conductor": False,
        "created_at": 1,
        "last_turn_at": None,
        "last_activity_at": None,
        "status": "idle",
        "last_speaker": None,
    }

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(201, json=row)

    chat = api.create_chat(_crew(handler, token="tok-1"), idempotency_key="key-1")
    assert (chat.id, chat.title) == (row["id"], None)
    [request] = seen
    assert (request.method, request.url.path) == ("POST", "/v1/crew/chats")
    assert request.headers["idempotency-key"] == "key-1"
    assert request.content == b""


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (403, "lts_gate_closed"),
        (403, "origin_not_allowed"),
        (415, "unsupported_media_type"),
        (503, "instance_unavailable"),
        (503, "prune_in_progress"),
    ],
)
def test_a_refused_create_carries_the_error_the_spec_gives(status: int, code: str) -> None:
    media = _deref(SPEC["paths"]["/v1/crew/chats"]["post"]["responses"][str(status)])["content"]
    body = media["application/json"]["examples"][code]["value"]
    with pytest.raises(CrewApiError) as caught:
        api.create_chat(_crew(lambda request: httpx.Response(status, json=body)))
    error = caught.value
    assert (error.status, error.code, error.request_id) == (status, code, body["error"]["request_id"])
    assert isinstance(error.body, models.Error)


def test_a_chat_message_sends_the_text_and_the_key_and_reads_the_202() -> None:
    seen: list[httpx.Request] = []
    ids = {"id": "msg_" + "0" * 32, "chat": "chat_" + "0" * 32}
    answer = {**ids, "object": "chat.message", "status": "queued", "response_id": None}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(202, json=answer)

    crew = _crew(handler, token="tok-1")
    message = api.create_chat_message(crew, "chat_1", {"text": "hello"}, idempotency_key="key-1")
    assert (message.status, message.response_id) == ("queued", None)
    [request] = seen
    assert (request.method, request.url.path) == ("POST", "/v1/crew/chats/chat_1/messages")
    assert request.headers["idempotency-key"] == "key-1"
    assert json.loads(request.content) == {"text": "hello"}


def test_an_inbound_webhook_is_created_and_rotated_and_the_secrets_are_read() -> None:
    seen: list[httpx.Request] = []
    webhook = {
        "id": "wht_1",
        "object": "inbound_webhook",
        "label": "CI",
        "url": "http://127.0.0.1:5476/api/hooks/send",
        "target": {"kind": "new", "id": None, "label": None},
        "instruction": "",
        "enabled": True,
        "require_signature": False,
        "created_by": "owner",
        "created_at": 1,
        "last_used_at": None,
        "expires_at": None,
        "rotated_at": None,
        "previous_token_expires_at": None,
    }

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        status = 200 if request.url.path.endswith("/rotate") else 201
        body = {"webhook": webhook, "token": f"tok-{status}", "signing_secret": None}
        return httpx.Response(status, json=body)

    crew = _crew(handler, token="tok-1")
    sent = {"label": "CI", "target": {"kind": "new"}}
    made = api.create_inbound_webhook(crew, sent, idempotency_key="key-1")
    assert (made.token, made.webhook.id, made.webhook.target.kind) == ("tok-201", "wht_1", "new")
    rotated = api.rotate_inbound_webhook(crew, "wht_1", {"overlap_seconds": 60})
    assert rotated.token == "tok-200"
    assert [(r.method, r.url.path) for r in seen] == [
        ("POST", "/v1/crew/inbound-webhooks"),
        ("POST", "/v1/crew/inbound-webhooks/wht_1/rotate"),
    ]
    assert seen[0].headers["idempotency-key"] == "key-1"
    assert json.loads(seen[0].content) == sent


def test_a_file_upload_goes_out_as_multipart_with_its_name() -> None:
    seen: list[httpx.Request] = []
    stored = {
        "id": "file_" + "a" * 24,
        "object": "file",
        "bytes": 5,
        "created_at": 1,
        "expires_at": 2,
        "filename": "notes.txt",
        "mime_type": "text/plain",
        "purpose": "user_data",
    }

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(201, json=stored)

    made = api.create_file(
        _crew(handler, token="tok-1"), {"purpose": "user_data", "file": ("notes.txt", b"hello", "text/plain")}
    )
    assert made.id == stored["id"]
    request = seen[0]
    assert request.headers["content-type"].startswith("multipart/form-data; boundary=")
    sent = request.read()
    assert b'name="purpose"\r\n\r\nuser_data' in sent
    assert b'name="file"; filename="notes.txt"' in sent and b"\r\n\r\nhello\r\n" in sent


def test_a_multipart_body_without_a_file_part_is_refused_before_sending() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("nothing is sent")

    with pytest.raises(TypeError, match="file part"):
        api.create_file(_crew(handler, token="tok-1"), {"purpose": "user_data", "file": "hello"})


def test_a_refused_stream_raises_before_the_first_event() -> None:
    body = {"error": {"type": "rate_limit_error", "code": "rate_limited", "message": "slow down", "param": None}}
    crew = _crew(lambda request: httpx.Response(429, json=body, headers={"retry-after": "7"}))
    with pytest.raises(CrewApiError) as caught:
        list(stream_response(crew, {"model": "agent", "input": "hello"}))
    assert (caught.value.status, caught.value.code, caught.value.retry_after) == (429, "rate_limited", 7.0)


def test_openai_options_change_only_the_address_and_the_key() -> None:
    assert Crew("http://127.0.0.1:5476/", token="tok-1").openai_options() == {
        "base_url": "http://127.0.0.1:5476/v1",
        "api_key": "tok-1",
    }


def test_an_enum_value_the_client_has_never_seen_in_a_response_is_kept_not_refused() -> None:
    body = {"id": "resp_1", "object": "response", "created_at": 1, "status": "paused_for_review", "model": "agent", "output": []}
    crew = _crew(lambda request: httpx.Response(200, json=body))
    assert api.get_response(crew, "resp_1").status == "paused_for_review"
    grant = models.GrantBots.model_validate({"mode": "everything_new", "ids": []})
    assert grant.mode == "everything_new"


def test_a_nullable_enum_and_a_new_field_in_a_response_are_kept_not_refused() -> None:
    # A speaker the client does not know, and a field the spec does not name.
    chat = {
        "id": "chat_" + "0" * 32,
        "object": "chat",
        "instance": "local",
        "title": None,
        "model": None,
        "parent_id": None,
        "conductor": False,
        "created_at": None,
        "last_turn_at": None,
        "last_activity_at": None,
        "status": "idle",
        "last_speaker": "tool",
        "a_field_added_later": 1,
    }
    page = {"object": "list", "data": [chat], "has_more": False, "instances": []}
    crew = _crew(lambda request: httpx.Response(200, json=page))
    assert api.list_chats(crew).data[0].last_speaker == "tool"


def test_a_chat_closes_and_reopens() -> None:
    chat, worker = "chat_" + "1" * 32, "chat_" + "2" * 32
    sent: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(f"{request.method} {request.url.raw_path.decode()}")
        if request.url.path.endswith("/close"):
            body: dict[str, Any] = {"object": "chat.closed", "id": chat, "already_closed": False, "closed_workers": [worker]}
            return httpx.Response(200, json=body | {"failed_workers": []})
        return httpx.Response(200, json={"object": "chat.reopened", "id": chat, "already_open": False})

    crew = _crew(answer)
    assert api.close_chat(crew, chat).closed_workers == [worker]
    assert api.reopen_chat(crew, chat).already_open is False
    assert sent == [
        f"POST /v1/crew/chats/{chat}/close",
        f"POST /v1/crew/chats/{chat}/reopen",
    ]


def test_an_event_stream_that_ends_in_an_error_frame_raises_resync_required() -> None:
    error = {"error": {"type": "invalid_request_error", "code": "resync_required", "message": "read again", "param": None, "latest_seq": 9}}
    sse = (
        "id: 3\n\n"
        'id: 4\nevent: turn.started\ndata: {"seq":4,"event_id":"evt_4","type":"turn.started","conversation":"conv_1","created_at":1,"data":{}}\n\n'
        f"event: error\ndata: {json.dumps(error)}\n\n"
    )
    crew = _crew(lambda request: httpx.Response(200, text=sse, headers={"content-type": "text/event-stream"}), token="t")
    seen: list[int] = []
    with pytest.raises(CrewApiError) as caught:
        for event in stream_events(crew, since=3):
            seen.append(event.seq)
    assert (caught.value.status, caught.value.code, caught.value.raw["error"]["latest_seq"]) == (410, "resync_required", 9)
    assert seen == [4]


def test_stream_events_names_one_chat_or_one_conversation_and_refuses_both_without_sending() -> None:
    seen: list[tuple[str, list[tuple[str, str]]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.path, request.url.params.multi_items()))
        return httpx.Response(200, text="", headers={"content-type": "text/event-stream"})

    filters: list[dict[str, Any]] = [{"chat": "chat 1&x", "bot": ["bot_1", "bot_2"], "since": 42}, {"conversation": "conv_1"}, {}]
    both = {"conversation": "conv_1", "chat": "chat_1"}
    crew = _crew(handler, token="t")
    for chosen in filters:
        assert list(stream_events(crew, **chosen)) == []
    with pytest.raises(ValueError, match="cannot be combined"):
        stream_events(crew, **both)

    async def run() -> None:
        async with _acrew(handler, token="t") as acrew:
            for chosen in filters:
                assert [event async for event in astream_events(acrew, **chosen)] == []
            with pytest.raises(ValueError, match="cannot be combined"):
                astream_events(acrew, **both)

    asyncio.run(run())
    queries = [[("chat", "chat 1&x"), ("bot", "bot_1"), ("bot", "bot_2"), ("since", "42")], [("conversation", "conv_1")], []]
    assert seen == [("/v1/crew/events", query) for query in queries] * 2


def test_a_responses_stream_error_event_is_yielded_not_raised() -> None:
    sse = 'event: error\ndata: {"type":"error","sequence_number":2,"code":"internal_error","message":"engine stopped","param":null}\n\n'
    crew = _crew(lambda request: httpx.Response(200, text=sse, headers={"content-type": "text/event-stream"}), token="t")
    assert [e.type for e in stream_response(crew, {"model": "agent", "input": "hi"})] == ["error"]


def test_an_event_off_the_spec_is_a_crew_response_error() -> None:
    sse = 'event: response.completed\ndata: {"type":"no_such_event"}\n\n'
    crew = _crew(lambda request: httpx.Response(200, text=sse, headers={"content-type": "text/event-stream"}), token="t")
    with pytest.raises(CrewResponseError):
        list(stream_response(crew, {"model": "agent", "input": "hi"}))


def test_a_success_that_is_not_json_is_a_crew_response_error() -> None:
    crew = _crew(lambda request: httpx.Response(200, text="<html></html>", headers={"content-type": "text/html"}))
    with pytest.raises(CrewResponseError):
        api.list_models(crew)


def test_an_enum_in_a_request_stays_strict() -> None:
    with pytest.raises(ValueError):
        models.OwnerApprovalDecision(decision="maybe")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        models.OwnerApprovalDecision.model_validate({"decision": "allow_always"})


def test_a_bots_servers_decode_whatever_an_app_registered() -> None:
    """No launch line, empty arguments, and a place or state a later server names."""
    row = {"object": "crew.bot_mcp_server", "revision": "r1", "status": {"state": "not_checked"}}
    kept = {"set": True, "stored_in": "app_registration"}
    data = [
        {**row, "name": "notes:args", "command": "/n", "args": [], "env": {}},
        {**row, "name": "notes:text", "command": "/n", "args": ["80"], "env": {"PORT": kept}},
        {**row, "name": "notes:none"},
        {**row, "name": "later", "url": "https://a.example.com/", "headers": {"A": {"set": True, "stored_in": "somewhere_new"}}},
    ]
    listed = models.OwnerBotMcpServerList.model_validate({"object": "list", "revision": "r1", "data": data})
    assert [server.args for server in listed.data] == [[], ["80"], None, None]
    assert listed.data[1].env and listed.data[1].env["PORT"].stored_in == "app_registration"
    assert listed.data[2].command is None and listed.data[2].env is None
    assert listed.data[3].headers and listed.data[3].headers["A"].stored_in == "somewhere_new"


def _acrew(handler: Any, **kw: Any) -> AsyncCrew:
    return AsyncCrew("http://crew.test", http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)), **kw)


def test_the_async_call_sends_the_same_request_and_raises_the_same_error() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if "authorization" not in request.headers:
            return httpx.Response(401, json={"error": {"type": "authentication_error", "code": "invalid_token", "message": "no"}})
        return httpx.Response(200, json={"object": "list", "data": [{"id": "agent", "object": "model", "owned_by": "owner"}]})

    async def token() -> str:
        return "tok-async"

    async def run() -> None:
        async with _acrew(handler, token=token) as crew:
            listed = await aio.list_models(crew)
            assert [model.id for model in listed.data] == ["agent"]
        async with _acrew(handler) as crew:
            with pytest.raises(CrewApiError) as caught:
                await aio.list_models(crew)
            assert (caught.value.status, caught.value.code) == (401, "invalid_token")

    asyncio.run(run())
    assert seen[0].headers["authorization"] == "Bearer tok-async"
    assert seen[0].headers["crew-api-version"] == "1.0"


def test_the_async_stream_yields_each_event_and_sends_once() -> None:
    sse = (
        'event: response.output_text.delta\ndata: {"type":"response.output_text.delta","sequence_number":1,"delta":"hi"}\n\n'
        'event: response.completed\ndata: {"type":"response.completed","sequence_number":2}\n\n'
    )
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, text=sse, headers={"content-type": "text/event-stream"})

    async def run() -> list[str]:
        async with _acrew(handler, token="tok-1") as crew:
            return [event.type async for event in astream_response(crew, {"model": "agent", "input": "hello"})]

    assert asyncio.run(run()) == ["response.output_text.delta", "response.completed"]
    assert len(seen) == 1
    assert json.loads(seen[0].content)["stream"] is True


def test_the_app_kit_client_still_imports_from_the_same_package() -> None:
    from kirocrew_client import GATEWAY_CONFIG_KEYS, ErrorCode, KiroCrewClient, KiroCrewError, WsClient, WsEvent
    from kirocrew_client.client import KiroCrewClient as direct

    assert KiroCrewClient is direct
    assert all((GATEWAY_CONFIG_KEYS, ErrorCode, KiroCrewError, WsClient, WsEvent))


def test_the_crew_api_client_loads_without_aiohttp() -> None:
    """Only the App Kit client needs aiohttp, and it loads on first use."""
    code = "import sys, kirocrew_client; kirocrew_client.api.list_models; print('aiohttp' in sys.modules)"
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stderr[-600:]
    assert done.stdout.strip() == "False"


def test_the_app_kit_client_loads_without_the_crew_api_models() -> None:
    """Importing the three App Kit modules loads neither pydantic nor httpx nor the generated code."""
    code = (
        "import sys\n"
        "import kirocrew_client.client, kirocrew_client.errors, kirocrew_client.ws_client\n"
        "from kirocrew_client import KiroCrewClient, KiroCrewError, ErrorCode, WsClient, WsEvent\n"
        "loaded = [m for m in ('pydantic', 'httpx', 'kirocrew_client._generated') if m in sys.modules]\n"
        "print(loaded)\n"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stderr[-600:]
    assert done.stdout.strip() == "[]"


def test_the_app_kit_modules_are_still_attributes_of_the_package() -> None:
    """`import kirocrew_client` then `kirocrew_client.client` worked when __init__ imported it eagerly."""
    code = (
        "import kirocrew_client\n"
        "print(kirocrew_client.client.KiroCrewClient.__name__, kirocrew_client.errors.KiroCrewError.__name__,"
        " kirocrew_client.ws_client.WsClient.__name__)\n"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stderr[-600:]
    assert done.stdout.split() == ["KiroCrewClient", "KiroCrewError", "WsClient"]


def test_an_unknown_name_is_an_attribute_error() -> None:
    import kirocrew_client

    with pytest.raises(AttributeError):
        kirocrew_client.NoSuchName  # noqa: B018


@pytest.mark.parametrize("resume", [False, True])
def test_stream_chat_sends_the_path_and_cursor_and_yields_before_the_end(resume: bool) -> None:
    seen: list[httpx.Request] = []
    read_end = False

    class Body(httpx.SyncByteStream):
        def __iter__(self):
            nonlocal read_end
            yield b'event: response.output_text.delta\ndata: {"type":"response.output_text.delta","sequence_number":1,"delta":"hi"}\n\n'
            read_end = True
            yield b'event: response.completed\ndata: {"type":"response.completed","sequence_number":2}\n\n'

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, stream=Body(), headers={"content-type": "text/event-stream"})

    with _crew(handler, token="tok-1") as crew:
        events = stream_chat(
            crew,
            "chat/1",
            response_id="resp_1" if resume else None,
            starting_after=0 if resume else None,
        )
        first = next(events)
        assert (first.type, first.delta) == ("response.output_text.delta", "hi")
        assert not read_end
        assert [event.type for event in events] == ["response.completed"]
    assert len(seen) == 1
    request = seen[0]
    assert request.method == "GET"
    assert request.url.raw_path.split(b"?")[0] == b"/v1/crew/chats/chat%2F1/stream"
    assert dict(request.url.params) == ({"response_id": "resp_1", "starting_after": "0"} if resume else {})
    assert request.headers["accept"] == "text/event-stream"
    assert request.headers["authorization"] == "Bearer tok-1"
    assert request.headers["crew-api-version"] == "1.0"
    assert request.content == b""


def _frame(kind: str, sequence_number: int, **fields: Any) -> bytes:
    return f"event: {kind}\ndata: {json.dumps({'type': kind, 'sequence_number': sequence_number, **fields})}\n\n".encode()


def _run(status: str) -> dict[str, Any]:
    return {"id": "resp_1", "object": "response", "created_at": 0, "model": "agent", "output": [], "status": status}


_CUT = _frame("response.created", 0, response=_run("in_progress")) + _frame("response.output_text.delta", 1, delta="hi")
_ENDED = _CUT + _frame("response.completed", 2, response=_run("completed"))


def _sse(body: bytes) -> httpx.Response:
    return httpx.Response(200, content=body, headers={"content-type": "text/event-stream"})


def test_stream_chat_raises_stream_closed_when_the_stream_ends_before_a_terminal_event() -> None:
    seen: list[httpx.Request] = []
    types: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return _sse(_CUT)

    with _crew(handler) as crew:
        with pytest.raises(StreamClosedError) as caught:
            for event in stream_chat(crew, "chat_1"):
                types.append(event.type)
    assert (caught.value.response_id, caught.value.sequence_number) == ("resp_1", 1)
    assert isinstance(caught.value, CrewError)
    assert types == ["response.created", "response.output_text.delta"]
    assert len(seen) == 1


def test_stream_chat_ends_without_an_error_after_its_terminal_event() -> None:
    with _crew(lambda request: _sse(_ENDED)) as crew:
        types = [event.type for event in stream_chat(crew, "chat_1")]
    assert types == ["response.created", "response.output_text.delta", "response.completed"]


def test_stream_chat_reads_crew_message_ids_as_a_list() -> None:
    running = {**_run("in_progress"), "crew": {"message_ids": ["msg_a", "msg_b"]}}
    body = _frame("response.created", 0, response=running)
    body += _frame("response.completed", 1, response=_run("completed"))
    with _crew(lambda request: _sse(body)) as crew:
        created = next(iter(stream_chat(crew, "chat_1")))
    assert created.type == "response.created" and created.response and created.response.crew
    assert created.response.crew.message_ids == ["msg_a", "msg_b"]


def test_astream_chat_raises_stream_closed_when_the_stream_ends_before_a_terminal_event() -> None:
    seen: list[httpx.Request] = []
    types: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return _sse(_CUT)

    async def run() -> StreamClosedError:
        async with _acrew(handler) as crew:
            with pytest.raises(StreamClosedError) as caught:
                async for event in astream_chat(crew, "chat_1"):
                    types.append(event.type)
        return caught.value

    error = asyncio.run(run())
    assert (error.response_id, error.sequence_number) == ("resp_1", 1)
    assert types == ["response.created", "response.output_text.delta"]
    assert len(seen) == 1


def test_astream_chat_ends_without_an_error_after_its_terminal_event() -> None:
    async def run() -> list[str]:
        async with _acrew(lambda request: _sse(_ENDED)) as crew:
            return [event.type async for event in astream_chat(crew, "chat_1")]

    assert asyncio.run(run()) == ["response.created", "response.output_text.delta", "response.completed"]


@pytest.mark.parametrize("terminal", ["response.completed", "response.failed", "response.incomplete"])
def test_stream_chat_stops_before_a_read_error_after_its_terminal_event(terminal: str) -> None:
    closed = False

    class Body(httpx.SyncByteStream):
        def __iter__(self):
            yield _CUT + _frame(terminal, 2)
            raise httpx.ReadError("connection reset after terminal event")

        def close(self) -> None:
            nonlocal closed
            closed = True

    with _crew(lambda request: httpx.Response(200, stream=Body())) as crew:
        types = [event.type for event in stream_chat(crew, "chat_1")]
        assert types == ["response.created", "response.output_text.delta", terminal]
        assert closed


@pytest.mark.parametrize("terminal", ["response.completed", "response.failed", "response.incomplete"])
def test_astream_chat_stops_before_a_read_error_after_its_terminal_event(terminal: str) -> None:
    closed = False

    class Body(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield _CUT + _frame(terminal, 2)
            raise httpx.ReadError("connection reset after terminal event")

        async def aclose(self) -> None:
            nonlocal closed
            closed = True

    async def run() -> None:
        async with _acrew(lambda request: httpx.Response(200, stream=Body())) as crew:
            types = [event.type async for event in astream_chat(crew, "chat_1")]
            assert types == ["response.created", "response.output_text.delta", terminal]

    asyncio.run(run())


def test_stream_chat_raises_a_404_before_any_event_without_retrying() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            404,
            json={
                "error": {
                    "type": "invalid_request_error",
                    "code": "turn_not_running",
                    "message": "idle",
                }
            },
        )

    with _crew(handler) as crew:
        with pytest.raises(CrewApiError) as caught:
            next(stream_chat(crew, "chat_1"))
    assert (caught.value.status, caught.value.code) == (404, "turn_not_running")
    assert len(seen) == 1


@pytest.mark.parametrize("resume", [False, True])
def test_astream_chat_sends_the_path_and_cursor_and_yields_before_the_end(resume: bool) -> None:
    seen: list[httpx.Request] = []
    read_end = False

    class Body(httpx.AsyncByteStream):
        async def __aiter__(self):
            nonlocal read_end
            yield b'event: response.output_text.delta\ndata: {"type":"response.output_text.delta","sequence_number":1,"delta":"hi"}\n\n'
            read_end = True
            yield b'event: response.completed\ndata: {"type":"response.completed","sequence_number":2}\n\n'

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, stream=Body(), headers={"content-type": "text/event-stream"})

    async def run() -> None:
        async with _acrew(handler, token="tok-1") as crew:
            events = astream_chat(
                crew,
                "chat/1",
                response_id="resp_1" if resume else None,
                starting_after=0 if resume else None,
            )
            first = await events.__anext__()
            assert (first.type, first.delta) == ("response.output_text.delta", "hi")
            assert not read_end
            assert [event.type async for event in events] == ["response.completed"]

    asyncio.run(run())
    assert len(seen) == 1
    request = seen[0]
    assert request.method == "GET"
    assert request.url.raw_path.split(b"?")[0] == b"/v1/crew/chats/chat%2F1/stream"
    assert dict(request.url.params) == ({"response_id": "resp_1", "starting_after": "0"} if resume else {})
    assert request.headers["accept"] == "text/event-stream"
    assert request.headers["authorization"] == "Bearer tok-1"
    assert request.headers["crew-api-version"] == "1.0"
    assert request.content == b""


def test_astream_chat_raises_a_404_before_any_event_without_retrying() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            404,
            json={
                "error": {
                    "type": "invalid_request_error",
                    "code": "turn_not_running",
                    "message": "idle",
                }
            },
        )

    async def run() -> None:
        async with _acrew(handler) as crew:
            with pytest.raises(CrewApiError) as caught:
                await astream_chat(crew, "chat_1").__anext__()
        assert (caught.value.status, caught.value.code) == (404, "turn_not_running")

    asyncio.run(run())
    assert len(seen) == 1


def test_a_schedule_update_offers_only_what_the_gateway_takes() -> None:
    # A one-shot's time is set only when it is made: an update of at is refused.
    assert models.UpdateScheduleRequest.model_validate({"schedule": {"cron": "0 9 * * *"}}).schedule
    with pytest.raises(ValueError):
        models.UpdateScheduleRequest.model_validate({"schedule": {"at": 1_900_000_000}})
    with pytest.raises(ValueError):
        models.UpdateScheduleRequest.model_validate(
            {"schedule": {"every_secs": 60, "at": 1_900_000_000}}
        )
    assert models.CreateScheduleRequest.model_validate(
        {"name": "n", "model": "m", "message": "x", "schedule": {"at": 1_900_000_000}}
    ).schedule
