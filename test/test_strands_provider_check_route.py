"""``POST /api/strands-providers/test``: Test connection for one saved provider entry.

The claims: owner-only; the entry comes from the saved config by id; one tool-call
request goes to the entry's own wire and model; a redirect is never followed; the
answer is a code and a status, never the vendor's body or the key.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.dashboard.handlers import strands_provider_check as route


class _Vendor:
    """A stub vendor on loopback: records each request and answers as told."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, dict, dict]] = []
        self.answer: tuple[int, object, dict] = (200, {}, {})
        self.chunked = False
        self.app = web.Application()
        self.app.router.add_route("*", "/{tail:.*}", self.handle)

    async def handle(self, request: web.Request) -> web.StreamResponse:
        import asyncio
        import json as _json

        body = await request.json() if request.can_read_body else {}
        self.requests.append((request.path, dict(request.headers), body))
        status, payload, headers = self.answer
        if not self.chunked:
            return web.json_response(payload, status=status, headers=headers)
        # The reply in two network writes, so one read sees only the first half.
        text = _json.dumps(payload).encode()
        resp = web.StreamResponse(status=status, headers={"Content-Type": "application/json"})
        await resp.prepare(request)
        await resp.write(text[: len(text) // 2])
        await asyncio.sleep(0.2)
        await resp.write(text[len(text) // 2 :])
        await resp.write_eof()
        return resp


def _owner(user: str):
    @web.middleware
    async def middleware(request, handler):
        request["user"] = user
        request["app"] = ""
        request.app["state"].owner_id = ""
        return await handler(request)

    return middleware


def _gateway(user: str = "local-app") -> web.Application:
    app = web.Application(middlewares=[_owner(user)])
    app["state"] = MagicMock()
    app.router.add_post("/api/strands-providers/test", route.api_strands_provider_test)
    return app


@pytest_asyncio.fixture
async def vendor():
    stub = _Vendor()
    server = TestServer(stub.app, host="127.0.0.1")
    await server.start_server()
    stub.base = f"http://127.0.0.1:{server.port}"
    yield stub
    await server.close()


def _use(monkeypatch, entry: dict) -> None:
    monkeypatch.setattr(
        route, "_load_entry", lambda entry_id: entry if entry_id == entry["id"] else None
    )
    from kiro_crew.acp.harness import strands as strands_mod

    monkeypatch.setattr(
        strands_mod, "_strands_entry_env", lambda names: {k: "sk-test-key" for k in names}
    )


def _entry(base: str, **over: object) -> dict:
    entry = {
        "id": "relay",
        "preset": "",
        "wire": "openai-chat",
        "base_url": f"{base}/v1",
        "key": "secret://STRANDS_P_relay_KEY",
        "models": ["m1", "m2"],
        "region": "",
    }
    entry.update(over)
    return entry


async def _test(entry_id: str = "relay", user: str = "local-app"):
    async with TestClient(TestServer(_gateway(user))) as client:
        resp = await client.post("/api/strands-providers/test", json={"id": entry_id})
        return resp.status, await resp.json()


@pytest.mark.asyncio
async def test_a_tool_call_on_the_chat_wire_is_a_pass(monkeypatch, vendor) -> None:
    _use(monkeypatch, _entry(vendor.base))
    vendor.answer = (200, {"choices": [{"message": {"tool_calls": [{"id": "1"}]}}]}, {})
    status, body = await _test()
    assert (status, body) == (200, {"ok": True, "status": 200})
    path, headers, sent = vendor.requests[0]
    assert path == "/v1/chat/completions"
    assert headers["Authorization"] == "Bearer sk-test-key"
    assert sent["model"] == "m1" and sent["tools"][0]["function"]["name"] == "ping"


@pytest.mark.asyncio
async def test_each_wire_sends_to_its_own_path(monkeypatch, vendor) -> None:
    _use(monkeypatch, _entry(vendor.base, wire="openai-responses"))
    vendor.answer = (200, {"output": [{"type": "function_call"}]}, {})
    assert (await _test())[1]["ok"] is True
    _use(monkeypatch, _entry(vendor.base, wire="anthropic", base_url=f"{vendor.base}/anthropic"))
    vendor.answer = (200, {"content": [{"type": "tool_use"}]}, {})
    assert (await _test())[1]["ok"] is True
    assert [r[0] for r in vendor.requests] == ["/v1/responses", "/anthropic/v1/messages"]
    assert vendor.requests[1][1]["x-api-key"] == "sk-test-key"


@pytest.mark.asyncio
async def test_a_reply_split_across_reads_is_read_whole(monkeypatch, vendor) -> None:
    _use(monkeypatch, _entry(vendor.base))
    vendor.chunked = True
    vendor.answer = (200, {"choices": [{"message": {"tool_calls": [{"id": "1"}]}}]}, {})
    assert (await _test())[1] == {"ok": True, "status": 200}


@pytest.mark.asyncio
async def test_a_redirect_is_reported_never_followed(monkeypatch, vendor) -> None:
    _use(monkeypatch, _entry(vendor.base))
    vendor.answer = (307, {}, {"Location": f"{vendor.base}/elsewhere"})
    status, body = await _test()
    assert body == {"ok": False, "code": "redirect", "status": 307}
    assert len(vendor.requests) == 1


@pytest.mark.asyncio
async def test_a_refusal_never_echoes_the_vendor_body_or_the_key(monkeypatch, vendor) -> None:
    _use(monkeypatch, _entry(vendor.base))
    vendor.answer = (401, {"error": "bad key sk-test-key"}, {})
    status, body = await _test()
    assert body == {"ok": False, "code": "auth", "status": 401}
    assert "sk-test-key" not in str(body)


@pytest.mark.asyncio
async def test_an_answer_with_no_tool_call_says_so(monkeypatch, vendor) -> None:
    _use(monkeypatch, _entry(vendor.base))
    vendor.answer = (200, {"choices": [{"message": {"content": "hi"}}]}, {})
    assert (await _test())[1] == {"ok": False, "code": "no_tool_call", "status": 200}


@pytest.mark.asyncio
async def test_a_bad_url_is_refused_before_any_request(monkeypatch, vendor) -> None:
    _use(monkeypatch, _entry(vendor.base, base_url="http://203.0.113.9/v1"))
    assert (await _test())[1] == {"ok": False, "code": "url_refused"}
    assert vendor.requests == []


@pytest.mark.asyncio
async def test_an_unknown_entry_and_a_non_owner(monkeypatch, vendor) -> None:
    _use(monkeypatch, _entry(vendor.base))
    assert (await _test("gone"))[1] == {"ok": False, "code": "unknown_entry"}
    status, _ = await _test(user="teammate@example.com")
    assert status in (401, 403)
    assert vendor.requests == []


@pytest.mark.parametrize(
    ("status", "text", "verdict"),
    [
        (
            404,
            '{"error": {"message": "The model `m1` does not exist"}}',
            {"code": "model_not_found"},
        ),
        (
            400,
            '{"error": "Unsupported parameter: max_tokens"}',
            {"code": "field_rejected", "field": "max_tokens"},
        ),
        (502, "upstream down", {"code": "vendor_error"}),
    ],
)
def test_the_vendor_error_map(status: int, text: str, verdict: dict) -> None:
    sent = {"model": "m1", "max_tokens": 256, "tools": []}
    answer = route.strands_test_verdict("openai-chat", status, text, sent)
    assert answer == {"ok": False, "status": status, **verdict}


def test_an_anthropic_url_ending_in_v1_is_joined_as_the_gate_joins_it() -> None:
    entry = _entry(
        "https://api.example.com", wire="anthropic", base_url="https://api.example.com/anthropic/v1"
    )
    url, _headers, _body = route._request_for(entry, "k", {})
    assert url == "https://api.example.com/anthropic/v1/messages"


def test_a_chat_completions_test_sends_no_max_tokens() -> None:
    # Newer OpenAI models refuse max_tokens; the chat session sends none either.
    _url, _headers, body = route._request_for(_entry("https://api.example.com"), "k", {})
    assert "max_tokens" not in body and "max_completion_tokens" not in body
    assert body["tools"][0]["function"]["name"]


def test_the_preset_flags_shape_the_request() -> None:
    from kiro_crew.agent_sdk.drivers.acp import strands_provider_request_shape

    kimi = _entry("https://api.example.com", preset="moonshot", key="")
    shape, key = strands_provider_request_shape(kimi)
    assert key == ""
    _url, _headers, body = route._request_for(kimi, "k", shape)
    assert body["thinking"] == {"type": "enabled", "keep": "all"}
    minimax = _entry("https://api.example.com", preset="minimax", wire="anthropic", key="")
    _url, headers, _body = route._request_for(
        minimax, "k", strands_provider_request_shape(minimax)[0]
    )
    assert headers["Authorization"] == "Bearer k" and "x-api-key" not in headers


@pytest.mark.asyncio
async def test_the_session_never_reads_netrc_and_takes_the_proxy_explicitly(monkeypatch) -> None:
    seen: dict = {}

    class _Resp:
        status = 200

        class content:  # noqa: N801 -- mirrors aiohttp's attribute
            @staticmethod
            async def read(n: int) -> bytes:
                seen["read"] = seen.get("read", 0) + 1
                return b"" if seen["read"] > 1 else b'{"choices": []}'

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

    class _Session:
        def __init__(self, **kw):
            seen["trust_env"] = kw.get("trust_env")

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        def post(self, url, **kw):
            seen["proxy"] = kw.get("proxy")
            return _Resp()

    import kiro_crew.http_proxy as http_proxy

    monkeypatch.setattr(route.aiohttp, "ClientSession", _Session)
    monkeypatch.setattr(http_proxy, "resolve_proxy", lambda url: "http://proxy.example:3128")
    entry = _entry("https://api.example.com")
    await route._send(entry, "https://api.example.com/v1/chat/completions", {}, {})
    assert seen["trust_env"] is False and seen["proxy"] == "http://proxy.example:3128"
    await route._send(entry, "http://127.0.0.1:9/v1/chat/completions", {}, {})
    assert seen["trust_env"] is False and seen["proxy"] is None
