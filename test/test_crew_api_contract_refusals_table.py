"""Every ``Host`` and ``Origin`` a chat message can carry, through the gateway's own chain.

The dashboard's real middleware chain in front of the real send route, over a real socket.
A refusal is in the contract's shape unless the ``Host`` names an App's or a relayed Crew's
web origin, whose own router answers it.
"""

from __future__ import annotations

import asyncio
import gzip
import json
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from test_crew_api_chat_send import OWNER, _app, _texts, crew  # noqa: F401
from token_auth_helpers import _session_token

from kiro_crew.apps.app_web_origin import parse_app_host
from kiro_crew.dashboard import server
from kiro_crew.dashboard.crew_api_chat_names import MESSAGES_PATH
from kiro_crew.dashboard.crew_api_errors import contract_error, request_id_for
from kiro_crew.relay_viewer.browser_origin import _SID_CHARS, _SID_LENGTH, parse_relay_host

_SID = min(_SID_CHARS) * _SID_LENGTH
_BODY = b'{"text": "hello"}'

SERVED, HOST, ROUTER = "served", "the Host check", "a web origin's router"
#: Each kind of ``Host`` (``{port}`` is the gateway's), and which layer decides it.
#: ``None`` sends no ``Host`` at all.
HOSTS: dict[str, tuple[str | None, str]] = {
    "loopback": ("127.0.0.1:{port}", SERVED),
    "allowed name": ("localhost:{port}", SERVED),
    "allowed, upper case": ("LOCALHOST:{port}", SERVED),
    "allowed, root dot": ("localhost.:{port}", SERVED),
    "empty": ("", SERVED),
    "absent": (None, SERVED),
    "not allowed": ("evil.example", HOST),
    "not allowed, port": ("evil.example:{port}", HOST),
    "broken brackets": ("[::1", HOST),
    "broken port": ("localhost:x", HOST),
    "relayed Crew": (f"kcr-{_SID}.localhost:{{port}}", ROUTER),
    "relayed Crew, upper case": (f"KCR-{_SID.upper()}.LOCALHOST:{{port}}", ROUTER),
    "relayed Crew, no port": (f"kcr-{_SID}.localhost", ROUTER),
    "relayed Crew, bad sid": ("kcr-1.localhost:{port}", ROUTER),
    "relayed Crew, broken port": ("kcr-1.localhost:x", ROUTER),
    "kcr- elsewhere": ("kcr-editor.example", HOST),
    "kcr- elsewhere, upper case": ("KCR-EDITOR.EXAMPLE:{port}", HOST),
    "kcr- alone": ("kcr-", HOST),
    "kcr- before the suffix": (f"kcr-{_SID}.localhost.evil.example", HOST),
    "App": ("demo.apps.localhost:{port}", ROUTER),
    "App, upper case": ("DEMO.APPS.LOCALHOST:{port}", ROUTER),
    "App, bad name": ("a_b.apps.localhost:{port}", ROUTER),
    "App, broken port": ("demo.apps.localhost:x", ROUTER),
    "App suffix elsewhere": ("demo.apps.localhost.evil.example", HOST),
    "App suffix alone": ("apps.localhost", HOST),
}
#: Each kind of ``Origin``, and whether the Origin check lets it pass.
ORIGINS: dict[str, tuple[str | None, bool]] = {
    "own": ("http://127.0.0.1:{port}", True),
    "allowed name": ("http://localhost:{port}", True),
    "absent, from this computer": (None, True),
    "another site": ("https://evil.example", False),
    "another port": ("http://127.0.0.1:1", False),
    "opaque": ("null", False),
    "not a URL": ("evil", False),
    "an App's": ("http://demo.apps.localhost:{port}", False),
}


class _Gateway:
    """The chain and the route on one port; :meth:`send` writes the request itself."""

    def __init__(self, crew: Any, port: int, chat: str) -> None:  # noqa: F811
        self.crew, self.port, self.chat = crew, port, chat
        self.token = _session_token(OWNER)

    async def send(
        self,
        host: str | None,
        origin: str | None = None,
        *,
        body: bytes = _BODY,
        length: int | None = None,
        signed_in: str = "cookie",
        path: str = MESSAGES_PATH,
        method: str = "POST",
        **headers: str,
    ) -> tuple[int, dict[str, str], Any]:
        """The answer's status, headers (lower-case names) and body, parsed when JSON."""
        lines = [f"{method} {path.replace('{chat_id}', self.chat)} HTTP/1.1"]
        if host is None:
            # Only HTTP/1.0 may leave the header out.
            lines[0] = lines[0].replace("1.1", "1.0")
        else:
            lines.append("Host: " + host.format(port=self.port))
        if origin is not None:
            lines.append("Origin: " + origin.format(port=self.port))
        if signed_in == "cookie":
            # Named by the port the ``Host`` names, else by the chain's own, which is 0 here.
            names = {f"mc_token_{port}" for port in (self.port, 0)}
            lines.append("Cookie: " + "; ".join(f"{name}={self.token}" for name in sorted(names)))
        elif signed_in == "bearer":
            lines.append(f"Authorization: Bearer {self.token}")
        lines += [
            "Content-Type: application/json",
            f"Content-Length: {len(body) if length is None else length}",
            "Connection: close",
            *(f"{name.replace('_', '-')}: {value}" for name, value in headers.items()),
        ]
        reader, writer = await asyncio.open_connection("127.0.0.1", self.port)
        try:
            writer.write("\r\n".join(lines).encode() + b"\r\n\r\n" + body)
            await writer.drain()
            raw = await asyncio.wait_for(reader.read(), timeout=30)
        finally:
            writer.close()
        head, _, rest = raw.partition(b"\r\n\r\n")
        first, *fields = head.decode("latin-1").split("\r\n")
        got = {k.lower(): v.strip() for k, _, v in (field.partition(":") for field in fields)}
        text = rest.decode()
        if "chunked" in got.get("transfer-encoding", ""):
            raise AssertionError("a chunked answer")
        parsed = json.loads(text) if "json" in got.get("content-type", "") else text
        return int(first.split()[1]), got, parsed


def _is_contract(answer: tuple[int, dict[str, str], Any]) -> bool:
    _status, headers, body = answer
    error = body.get("error") if isinstance(body, dict) else None
    return (
        isinstance(error, dict)
        and bool(error.get("code"))
        and error.get("request_id") == headers.get("x-request-id") is not None
        and "crew-api-version" in headers
    )


async def _serve(
    crew: Any, monkeypatch: pytest.MonkeyPatch, *, started: bool = True  # noqa: F811
) -> TestServer:
    async def _no_audit(*_args: Any) -> None:
        return None

    monkeypatch.setattr(server, "_audit_denied", _no_audit)
    app = _app(crew)
    server._install_dashboard_middlewares(
        app,
        deny_audit_middleware=server._make_deny_audit_middleware("dashboard_user"),
        host_canonical_redirect=server._dashboard_canonical_redirect(True, crew.state),
        host_validation_middleware=server._make_host_validation_middleware("dashboard_user"),
        csrf_middleware=server._make_csrf_middleware("dashboard_user"),
        internal_secret="per-boot",
        port=0,
        local_only=True,
        tailnet_trust=None,
        tailnet_host="",
        configured_host="127.0.0.1",
        dashboard_url="",
    )
    server._register_crewmate_prune_gate(app, crew.state)
    if started:
        crew.state.crewmate_prune_settled.set()
    served = TestServer(app, host="127.0.0.1")
    await served.start_server()
    app["allowed_origins"] |= {
        f"http://127.0.0.1:{served.port}",
        f"http://localhost:{served.port}",
    }
    return served


def test_the_routers_and_the_table_agree_on_which_names_they_take() -> None:
    for kind, (host, layer) in HOSTS.items():
        named = (host or "").format(port=7777)
        taken = parse_app_host(named) is not None or parse_relay_host(named) is not None
        assert taken is (layer is ROUTER), kind


@pytest.mark.asyncio
@pytest.mark.parametrize("host_kind", HOSTS)
async def test_every_host_with_every_origin(crew, monkeypatch, host_kind) -> None:  # noqa: F811
    host, layer = HOSTS[host_kind]
    slot, chat = crew.chat()
    served = await _serve(crew, monkeypatch)
    try:
        gateway = _Gateway(crew, served.port, chat)
        for origin_kind, (origin, allowed) in ORIGINS.items():
            cell = (host_kind, origin_kind)
            answer = await gateway.send(host, origin)
            status, _headers, body = answer
            if layer is ROUTER:
                assert 400 <= status < 500 and not _is_contract(answer), (cell, answer)
            elif layer is HOST or not allowed:
                assert _is_contract(answer), (cell, answer)
                assert (status, body["error"]["code"]) == (403, "origin_not_allowed"), cell
            else:
                assert status == 202, (cell, answer)
            # A bearer alone is no page's doing, so its Origin is not asked about.
            answer = await gateway.send(host, origin, signed_in="bearer")
            if layer is SERVED:
                assert answer[0] == 202, (cell, answer)
            else:
                assert _is_contract(answer) is (layer is HOST), (cell, answer)
        await crew.settle(slot)
        sent = 0 if layer is not SERVED else len(ORIGINS) + sum(a for _, a in ORIGINS.values())
        assert _texts(slot) == ["hello"] * sent
    finally:
        await served.close()


#: What else a layer can refuse, for a ``Host`` that passes: its status and code.
REFUSED = {
    "compressed": (415, "unsupported_content_encoding"),
    "too large": (413, "payload_too_large"),
    "starting up": (503, "prune_in_progress"),
    "not signed in": (401, "invalid_token"),
    "too many": (429, "session_create_rate"),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("host_kind", ["loopback", "not allowed", "kcr- elsewhere", "App"])
@pytest.mark.parametrize("why", REFUSED)
async def test_every_other_refusal_with_each_kind_of_host(
    crew, monkeypatch, why, host_kind  # noqa: F811
) -> None:
    host, layer = HOSTS[host_kind]
    slot, chat = crew.chat()
    sent: dict[str, Any] = {}
    if why == "compressed":
        sent = {"body": gzip.compress(_BODY), "Content_Encoding": "gzip"}
    elif why == "too large":
        sent = {"body": b" " * (1024 * 1024 + 1)}
    elif why == "not signed in":
        sent = {"signed_in": ""}
    elif why == "starting up":
        monkeypatch.setattr(
            server,
            "_CREWMATE_PRUNE_GATE_TIMEOUT_S",
            0.01,  # flake-ok: the prune never settles here, so the budget always expires
        )
    elif why == "too many":

        async def _limited(_request: web.Request) -> web.StreamResponse:
            body = {"error": "slow down", "code": "session_create_rate"}
            return web.json_response(body, status=429, headers={"Retry-After": "7"})

        monkeypatch.setattr("kiro_crew.dashboard.chat_handlers.api_chat", _limited)
    served = await _serve(crew, monkeypatch, started=why != "starting up")
    try:
        gateway = _Gateway(crew, served.port, chat)
        answer = await gateway.send(host, "http://127.0.0.1:{port}", **sent)
        status, headers, body = answer
        assert _is_contract(answer) is (layer is not ROUTER), answer
        if layer is HOST:
            assert (status, body["error"]["code"]) == (403, "origin_not_allowed"), answer
        elif layer is SERVED:
            want, code = REFUSED[why]
            assert (status, body["error"]["code"]) == (want, code), answer
            assert why != "too many" or headers["retry-after"] == "7"
        assert _texts(slot) == []
    finally:
        await served.close()


ROUTED, NO_ROUTE, SERVER = "the send route", "no route", "the HTTP server"
#: Each spelling of the request line, who takes it, and the status with an allowed ``Host``.
PATHS: dict[str, tuple[str, str, str, int]] = {
    "plain": ("POST", MESSAGES_PATH, ROUTED, 202),
    "encoded slash in the id": ("POST", "/v1/crew/chats/a%2Fb/messages", ROUTED, 404),
    "encoded space in the id": ("POST", "/v1/crew/chats/a%20b/messages", ROUTED, 404),
    "encoded newline in the id": ("POST", "/v1/crew/chats/a%0Ab/messages", ROUTED, 404),
    "encoded percent in the id": ("POST", "/v1/crew/chats/a%252Fb/messages", ROUTED, 404),
    "encoded letter in the route": ("POST", "/v1/crew/ch%61ts/{chat_id}/messages", ROUTED, 202),
    "a query": ("POST", MESSAGES_PATH + "?a=1", ROUTED, 202),
    "a long id": ("POST", f"/v1/crew/chats/{'a' * 4000}/messages", ROUTED, 404),
    "an id past the line limit": ("POST", f"/v1/crew/chats/{'a' * 9000}/messages", SERVER, 400),
    "a double slash": ("POST", "/v1/crew/chats//messages", NO_ROUTE, 404),
    "a slash more": ("POST", "/v1//crew/chats/{chat_id}/messages", NO_ROUTE, 404),
    "a slash at the end": ("POST", MESSAGES_PATH + "/", NO_ROUTE, 404),
    "upper case": ("POST", "/v1/crew/CHATS/{chat_id}/messages", NO_ROUTE, 404),
    "an unknown path": ("POST", "/v1/crew/chats/{chat_id}/nothing", NO_ROUTE, 404),
    "another method": ("PUT", MESSAGES_PATH, NO_ROUTE, 405),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", PATHS)
async def test_every_spelling_of_the_request_line(crew, monkeypatch, kind) -> None:  # noqa: F811
    """What the router takes for the route is refused in the contract's shape, and only that."""
    method, path, taker, status = PATHS[kind]
    slot, chat = crew.chat()
    served = await _serve(crew, monkeypatch)
    try:
        gateway = _Gateway(crew, served.port, chat)
        answer = await gateway.send("127.0.0.1:{port}", path=path, method=method)
        assert answer[0] == status, answer
        # A 405 on a Crew API path has the contract's shape from the route owner already.
        shaped = status == 405 or (taker is ROUTED and status >= 400)
        assert _is_contract(answer) is shaped, answer
        answer = await gateway.send("evil.example", path=path, method=method)
        assert answer[0] == (400 if taker is SERVER else 403), answer
        assert _is_contract(answer) is (taker is ROUTED), answer
        await crew.settle(slot)
    finally:
        await served.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("host_kind", ["loopback", "not allowed"])
async def test_an_unknown_expect_is_first(crew, monkeypatch, host_kind) -> None:  # noqa: F811
    """aiohttp answers it itself, before any layer: the contract does not cover it."""
    _slot, chat = crew.chat()
    served = await _serve(crew, monkeypatch)
    try:
        answer = await _Gateway(crew, served.port, chat).send(HOSTS[host_kind][0], Expect="foo")
        assert answer[0] == 417 and not _is_contract(answer), answer
    finally:
        await served.close()


def test_a_contract_error_is_what_the_table_calls_one() -> None:
    from aiohttp.test_utils import make_mocked_request

    request = make_mocked_request("POST", "/v1/crew/chats")
    made = contract_error(403, "origin_not_allowed", "no", request_id_for(request))
    headers = {k.lower(): v for k, v in made.headers.items()}
    assert _is_contract((403, headers, json.loads(made.body)))
    assert not _is_contract((403, headers, {"error": "no", "code": "x"}))
