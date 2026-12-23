"""Every capped body read in Kiro Crew Server drains the body to its end.

``StreamReader.read(cap + 1)`` returns whatever is buffered, so a body sent in
several writes came back cut short. These tests send bodies in several writes:
a request whose later writes are held back until the server has the first one
buffered (so a single ``read`` would see only that), and responses streamed in
several drained writes.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any, AsyncIterator, Awaitable, Callable

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.connected_servers import client as private_client
from kiro_crew.kirocrew_server import api_common
from kiro_crew.kirocrew_server.oidc import MAX_RESPONSE_BYTES, HttpFetcher, OidcError
from kiro_crew.kirocrew_server.sandboxes import runners
from kiro_crew.stream_capped_read import read_capped
from kiro_crew.testing.wait import async_wait_until

pytestmark = pytest.mark.asyncio

#: A JSON object of about 20 KB, written in pieces of 5000 bytes.
_DOC = {"blob": "x" * 20_000}
_RAW = json.dumps(_DOC).encode()
_PIECES = [_RAW[i : i + 5000] for i in range(0, len(_RAW), 5000)]
_FREE_FORM = {"type": "object", "additionalProperties": True}


def _held_back_body(release: asyncio.Event) -> Callable[[], AsyncIterator[bytes]]:
    async def body() -> AsyncIterator[bytes]:
        yield _PIECES[0]
        await release.wait()
        for piece in _PIECES[1:]:
            yield piece

    return body


async def _post_held_back(read: Callable[[web.Request], Awaitable[Any]]) -> tuple[int, Any]:
    """POST ``_RAW`` with every write after the first held until the server holds
    the first; the handler then reads the body with ``read``."""
    release = asyncio.Event()

    async def handler(request: web.Request) -> web.Response:
        await async_wait_until(lambda: request.content.total_bytes >= len(_PIECES[0]))
        release.set()
        try:
            data = await read(request)
        except api_common.ApiError as exc:
            return web.json_response({"code": exc.code}, status=exc.status)
        except runners._Refused as exc:
            return exc.response
        return web.json_response({"size": len(data["blob"])})

    app = web.Application()
    app.router.add_post("/", handler)
    async with TestClient(TestServer(app)) as http:
        resp = await http.post(
            "/",
            data=_held_back_body(release)(),
            headers={"Content-Type": "application/json"},
        )
        return resp.status, await resp.json()


@pytest.mark.parametrize(
    "read",
    [
        lambda request: api_common.read_body(request, _FREE_FORM),
        runners._body,
    ],
    ids=["api_v1", "runner_api"],
)
async def test_a_request_body_sent_in_several_writes_is_read_whole(read: Any) -> None:
    assert await _post_held_back(read) == (200, {"size": len(_DOC["blob"])})


async def _streaming_server(pieces: list[bytes]) -> TestClient:
    async def handler(request: web.Request) -> web.StreamResponse:
        response = web.StreamResponse(headers={"Content-Type": "application/json"})
        await response.prepare(request)
        for piece in pieces:
            await response.write(piece)
            await response.drain()
        await response.write_eof()
        return response

    app = web.Application()
    app.router.add_get("/doc", handler)
    http = TestClient(TestServer(app))
    await http.start_server()
    return http


class _Loopback(HttpFetcher):
    def __init__(self, base: str) -> None:
        super().__init__()
        self._base = base

    def target(self, url: str) -> str:
        return self._base + "/doc"


async def test_a_provider_answer_in_several_writes_is_read_whole() -> None:
    big = json.dumps({"keys": [{"n": "y" * 70_000}]}).encode()
    http = await _streaming_server([big[i : i + 20_000] for i in range(0, len(big), 20_000)])
    fetcher = _Loopback(str(http.make_url("")).rstrip("/"))
    try:
        assert await fetcher.get_bytes("https://idp.test/doc", accept="*/*") == big
        assert await fetcher.get_json("https://idp.test/doc") == json.loads(big)
    finally:
        await fetcher.close()
        await http.close()


async def test_a_provider_answer_over_the_cap_is_refused() -> None:
    piece = b"z" * (MAX_RESPONSE_BYTES // 4)
    http = await _streaming_server([piece] * 5)
    fetcher = _Loopback(str(http.make_url("")).rstrip("/"))
    try:
        with pytest.raises(OidcError, match="provider_response_too_large"):
            await fetcher.get_bytes("https://idp.test/doc", accept="*/*")
    finally:
        await fetcher.close()
        await http.close()


async def test_a_connected_server_answer_in_several_writes_is_read_whole() -> None:
    big = json.dumps({"crews": [], "pad": "p" * 60_000}).encode()
    http = await _streaming_server([big[i : i + 20_000] for i in range(0, len(big), 20_000)])
    try:
        status, payload = await private_client._request("GET", str(http.make_url("/doc")))
    finally:
        await http.close()
    assert status == 200 and payload == json.loads(big)


async def test_read_capped_keeps_a_body_at_the_cap_and_marks_one_over_it() -> None:
    async def read(body: bytes, cap: int) -> bytes:
        held: dict[str, bytes] = {}

        async def handler(request: web.Request) -> web.Response:
            held["raw"] = await read_capped(request.content, cap)
            return web.Response()

        app = web.Application()
        app.router.add_post("/", handler)
        async with TestClient(TestServer(app)) as http:
            await http.post("/", data=body)
        return held["raw"]

    assert await read(b"a" * 100, 100) == b"a" * 100
    assert await read(b"a" * 300, 100) == b"a" * 101


async def test_the_held_back_request_really_is_split() -> None:
    """The fixture's premise: a single ``read`` sees only the first write."""

    async def single_read(request: web.Request) -> dict[str, str]:
        raw = await request.content.read(len(_RAW) + 1)
        return {"blob": raw.decode()}

    status, body = await _post_held_back(single_read)
    assert status == 200 and body["size"] < len(_DOC["blob"])
