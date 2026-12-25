"""The app API proxy forwards the path its checks judged, escaped once.

aiohttp percent-decodes the request path before ``handle_app_api_proxy`` reads it,
and the proxy's ``..`` guard and memory provider route refusal judge that decoded
string. These drive the REAL handler against a REAL backend that records what it
receives and verifies the v1 signature over its raw request-target, as a bundled
backend does: one decode there must give back exactly the judged path.
"""

from __future__ import annotations

from types import SimpleNamespace
from urllib.parse import quote

import pytest
import yarl
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.apps import routes
from kiro_crew.apps.proxy_auth import raw_request_target, verify_proxy_request

_SECRET = "test-secret"


def _manifest() -> SimpleNamespace:
    decl = SimpleNamespace(route="memory-provider")
    return SimpleNamespace(
        backend=SimpleNamespace(signedPrincipal=False),
        contributes=SimpleNamespace(memoryProviders=SimpleNamespace(usable=lambda: [decl])),
    )


async def _proxy(monkeypatch, sent: str) -> tuple[int, list[dict[str, object]]]:
    """GET ``/apps/demo/api/<sent>`` with *sent* verbatim; the status and what the backend got."""
    seen: list[dict[str, object]] = []

    async def record(request: web.Request) -> web.Response:
        target = raw_request_target(request)
        header = request.headers.get("X-KiroCrew-Proxy", "")
        signed = verify_proxy_request(header, method="GET", target=target, body=b"", secret=_SECRET)
        seen.append({"path": request.path, "target": target, "signed": signed})
        return web.json_response({"ok": True})

    backend_app = web.Application()
    backend_app.router.add_route("*", "/{tail:.*}", record)
    backend = TestServer(backend_app)
    await backend.start_server()
    base = f"http://127.0.0.1:{backend.port}"
    monkeypatch.setattr(routes, "is_app_enabled", lambda name: True)
    monkeypatch.setattr(routes, "_resolve_app_backend_url", lambda name: base)
    monkeypatch.setattr(routes, "_get_app_secret", lambda name: _SECRET)
    # Patched through the facade: it is the one place every holder of the name follows.
    monkeypatch.setattr(routes, "get_app_manifest", lambda name: _manifest())
    gateway_app = web.Application()
    gateway_app.router.add_route("*", "/apps/{name}/api/{path:.*}", routes.handle_app_api_proxy)
    gateway = TestClient(TestServer(gateway_app))
    await gateway.start_server()
    try:
        resp = await gateway.get(yarl.URL(f"/apps/demo/api/{sent}", encoded=True))
        return resp.status, seen
    finally:
        await gateway.close()
        await backend.close()


@pytest.mark.parametrize(
    ("sent", "judged"),
    [
        ("notes/a%3Fb", "notes/a?b"),
        ("notes/a%23b", "notes/a#b"),
        ("notes/a%09b", "notes/a\tb"),
        ("notes/a%0Db", "notes/a\rb"),
        ("notes/100%25", "notes/100%"),
        ("notes/my%20note.md", "notes/my note.md"),
        ("notes/caf%C3%A9.md", "notes/caf\u00e9.md"),
        ("x/%252E%252E/memory-provider/v1/put", "x/%2E%2E/memory-provider/v1/put"),
        ("memory-provider%09/v1/put", "memory-provider\t/v1/put"),
        ("memory-provider%0D/v1/put", "memory-provider\r/v1/put"),
    ],
)
@pytest.mark.asyncio
async def test_the_backend_receives_the_judged_path_escaped_once(monkeypatch, sent, judged) -> None:
    status, seen = await _proxy(monkeypatch, sent)
    assert status == 200
    assert seen == [
        {
            "path": f"/api/{judged}",
            "target": "/api/" + quote(judged, safe="/:@!$&'()*+,="),
            "signed": True,
        }
    ]


@pytest.mark.parametrize(
    ("sent", "status"),
    [
        ("memory-provider/v1/put", 403),
        ("notes/%2E%2E/memory-provider/v1/put", 400),
        # A decoded newline matches no ``{path:.*}`` route: the router answers 404 first.
        ("memory-provider%0A/v1/put", 404),
    ],
)
@pytest.mark.asyncio
async def test_the_existing_checks_refuse_before_forwarding(monkeypatch, sent, status) -> None:
    assert await _proxy(monkeypatch, sent) == (status, [])


@pytest.mark.parametrize(
    "sent",
    [
        "MEMORY-PROVIDER/v1/search",
        "Memory-Provider/v1/search",
        "memory-provideR",
        "%4DEMORY-PROVIDER/v1/put",
        "./Memory-PROVIDER//v1/put",
    ],
)
@pytest.mark.asyncio
async def test_a_provider_route_in_another_letter_case_is_refused(monkeypatch, sent) -> None:
    # A backend whose router ignores case serves these as its provider route.
    assert await _proxy(monkeypatch, sent) == (403, [])


@pytest.mark.parametrize(
    "sent",
    ["MEMORY-PROVIDER-UI/state", "Notes/Memory-Provider/v1/put", "MEMORY_PROVIDER/v1/put"],
)
@pytest.mark.asyncio
async def test_another_route_in_capitals_is_forwarded_as_sent(monkeypatch, sent) -> None:
    status, seen = await _proxy(monkeypatch, sent)
    assert status == 200
    assert [(row["target"], row["signed"]) for row in seen] == [(f"/api/{sent}", True)]


@pytest.mark.asyncio
async def test_an_ordinary_path_and_query_are_forwarded_byte_identical(monkeypatch) -> None:
    sent = "notes/a-b_c.d~e/f:g@h!$&'()*+,=?q=a%20b&page=2"
    status, seen = await _proxy(monkeypatch, sent)
    assert status == 200
    assert [(row["target"], row["signed"]) for row in seen] == [(f"/api/{sent}", True)]
