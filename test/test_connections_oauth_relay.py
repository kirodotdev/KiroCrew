"""Tests for the Connections OAuth return-address relay."""

from __future__ import annotations

import asyncio
import errno
import json
import logging
import struct
from socket import SO_LINGER, SOL_SOCKET
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from dashboard_owner_helpers import as_owner
from named_cases_helpers import named_cases

from kiro_crew.dashboard.handlers import connections


@pytest.mark.parametrize(
    "value",
    [
        *named_cases(
            "test_return_address_validation_rejects_non_loopback_or_incomplete_urls",
            "value",
            [
                "https://127.0.0.1:43123/?code=x",
                "http://10.0.0.5:43123/?code=x",
                "http://127.0.0.1:80/?code=x",
                "http://127.0.0.1/?code=x",
                "http://127.0.0.1:43123/",
                "http://user@127.0.0.1:43123/?code=x",
                "http://127.0.0.1:43123/?code=x#fragment",
                "http://127.0.0.1:43123/?code=x%0d%0aHost:evil",
            ],
        ),
        *named_cases(
            "test_scheme_default_does_not_widen_containment",
            "value",
            [
                # The http:// default must not admit anything the strict form refuses.
                "10.0.0.5:43123/?code=x",
                "evil.example:43123/?code=x",
                "127.0.0.1:80/?code=x",
                "127.0.0.1/?code=x",
                # An explicit non-http scheme stays rejected — no rewrite to http.
                "ftp://127.0.0.1:43123/?code=x",
            ],
        ),
    ],
)
def test_return_address_validation_keeps_loopback_containment(value):
    assert connections._validated_loopback_return_address(value) is None


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "[::1]"])
def test_return_address_validation_accepts_runtime_callback_shape(host):
    value = f"http://{host}:43123/callback?code=one-time&state=opaque"
    callback = connections._validated_loopback_return_address(value)
    assert callback is not None
    assert callback.port == 43123
    assert callback.request_target == "/callback?code=one-time&state=opaque"


@pytest.mark.parametrize(
    ("query", "forwarded"),
    [
        (
            "state=opaque&code=one-time&client_id=coda-app&unexpected=value",
            "state=opaque&code=one-time",
        ),
        ("%63ode=one-time&client_id=coda-app", "%63ode=one-time"),
    ],
)
def test_return_address_validation_drops_keys_outside_the_callback_set(query, forwarded):
    """Coda's callback adds ``client_id``: the paste is accepted, and only the
    OAuth callback keys, matched as decoded, reach the listener."""
    callback = connections._validated_loopback_return_address(
        f"http://127.0.0.1:43123/oauth/callback?{query}"
    )
    assert callback is not None
    assert callback.request_target == f"/oauth/callback?{forwarded}"


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "[::1]"])
def test_return_address_validation_defaults_missing_scheme_to_http(host):
    """iOS Safari copies address-bar URLs without the scheme; the
    scheme-less paste must validate as if it carried http://."""
    value = f"{host}:43123/callback?code=one-time&state=opaque"
    callback = connections._validated_loopback_return_address(value)
    assert callback is not None
    assert callback.port == 43123
    assert callback.request_target == "/callback?code=one-time&state=opaque"


@pytest.mark.asyncio
async def test_relay_delivers_to_loopback_without_following_redirects(monkeypatch):
    received: list[dict[str, str]] = []

    async def callback(request: web.Request) -> web.Response:
        received.append(dict(request.query))
        return web.Response(status=200)

    callback_app = web.Application()
    callback_app.router.add_get("/callback", callback)
    callback_server = TestServer(callback_app, host="127.0.0.1")
    await callback_server.start_server()

    relay_app = web.Application()
    relay_app.router.add_post("/api/mcp/oauth/relay", connections.api_mcp_oauth_relay)
    as_owner(relay_app)
    relay_client = TestClient(TestServer(relay_app))
    await relay_client.start_server()
    audit = MagicMock()
    monkeypatch.setattr(connections, "sel", lambda: audit)

    try:
        return_address = str(callback_server.make_url("/callback?code=one-time&state=opaque"))
        response = await relay_client.post(
            "/api/mcp/oauth/relay",
            json={"server": "notion", "redirect_url": return_address},
        )
        assert response.status == 200
        assert await response.json() == {"ok": True}
        assert received == [{"code": "one-time", "state": "opaque"}]
        audit.log_api_access.assert_called_once_with(
            caller="dashboard",
            operation="mcp_oauth_callback_relay",
            outcome="completed",
            resources="notion",
        )
    finally:
        await relay_client.close()
        await callback_server.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [None, [], "not-an-object"])
async def test_relay_rejects_valid_non_object_json(body):
    relay_app = web.Application()
    relay_app.router.add_post("/api/mcp/oauth/relay", connections.api_mcp_oauth_relay)
    as_owner(relay_app)
    relay_client = TestClient(TestServer(relay_app))
    await relay_client.start_server()
    try:
        response = await relay_client.post(
            "/api/mcp/oauth/relay",
            data=json.dumps(body),
            headers={"Content-Type": "application/json"},
        )
        assert response.status == 400
        assert await response.json() == {
            "error": "request body must be an object",
            "code": "invalid_request_body",
        }
    finally:
        await relay_client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "slug",
    ["Not A Slug", ".leading-dot", "has..traversal", "a" * 129, ""],
)
async def test_relay_rejects_malformed_slug_before_network(monkeypatch, slug):
    """The server name is still shape/length-bounded so it stays a safe SEL audit label.

    The Connections-registry membership gate is gone (user-added and
    self-hosted MCP servers must relay too), and the accepted shape is now the SAME
    one user-added servers pass at add time (_is_valid_mcp_name: uppercase, ``_``,
    ``.``, ``:``, ``@`` allowed, ≤128 chars) so a name the add path accepted can
    also relay. A name outside even that shape — spaces, a leading dot, ``..``
    traversal, over-long — is still refused before any network dial, since it
    would otherwise become attacker-controlled audit-log content.
    """
    relay_app = web.Application()
    relay_app.router.add_post("/api/mcp/oauth/relay", connections.api_mcp_oauth_relay)
    as_owner(relay_app)
    relay_client = TestClient(TestServer(relay_app))
    await relay_client.start_server()
    audit = MagicMock()
    monkeypatch.setattr(connections, "sel", lambda: audit)

    try:
        response = await relay_client.post(
            "/api/mcp/oauth/relay",
            json={"server": slug, "redirect_url": "http://127.0.0.1:43123/?code=x"},
        )
        assert response.status == 400
        assert (await response.json())["code"] == "invalid_server"
        audit.log_api_access.assert_not_called()
    finally:
        await relay_client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["myServer", "@org/tools", "svc_v2.beta:eu"])
async def test_relay_accepts_user_added_name_shapes(monkeypatch, name):
    """Names the add path accepts (_is_valid_mcp_name) get past relay validation.

    The Design review on this PR found the relay kept the registry's
    lowercase-hyphen slug regex, so ``myServer`` / ``@org/tools`` — valid
    user-added server names, exactly the population that must relay — 400ed as
    ``invalid_server`` before the relay could run. These names must now clear
    the name check; the request then proceeds to return-address validation.
    The address deliberately uses a sub-1024 port, which the validator rejects
    BEFORE any socket dial — so this test can never contact a real local
    service, and reaching ``invalid_loopback_return_address`` proves the
    failure is not the name.
    """
    relay_app = web.Application()
    relay_app.router.add_post("/api/mcp/oauth/relay", connections.api_mcp_oauth_relay)
    as_owner(relay_app)
    relay_client = TestClient(TestServer(relay_app))
    await relay_client.start_server()
    audit = MagicMock()
    monkeypatch.setattr(connections, "sel", lambda: audit)

    try:
        response = await relay_client.post(
            "/api/mcp/oauth/relay",
            json={"server": name, "redirect_url": "http://127.0.0.1:80/?code=x"},
        )
        body = await response.json()
        # The name check passed: the request got as far as return-address
        # validation (which rejects the privileged port with no dial). A name
        # failure would have answered ``invalid_server`` before reaching it.
        assert body.get("code") == "invalid_loopback_return_address"
    finally:
        await relay_client.close()


@pytest.mark.asyncio
async def test_relay_delivers_for_a_user_added_non_registry_server(monkeypatch):
    """A user-added / self-hosted server (not in the Connections registry) relays.

    The relay is not gated on get_provider,
    so a well-formed slug the registry has never heard of reaches the loopback
    listener and its code is delivered, exactly as a curated provider's would be.
    """
    received: list[dict[str, str]] = []

    async def callback(request: web.Request) -> web.Response:
        received.append(dict(request.query))
        return web.Response(status=200)

    callback_app = web.Application()
    callback_app.router.add_get("/callback", callback)
    callback_server = TestServer(callback_app, host="127.0.0.1")
    await callback_server.start_server()

    relay_app = web.Application()
    relay_app.router.add_post("/api/mcp/oauth/relay", connections.api_mcp_oauth_relay)
    as_owner(relay_app)
    relay_client = TestClient(TestServer(relay_app))
    await relay_client.start_server()
    audit = MagicMock()
    monkeypatch.setattr(connections, "sel", lambda: audit)
    # Prove the registry genuinely does not know this slug, so the success below
    # cannot be a registry hit in disguise.
    assert connections.get_provider("my-self-hosted-mcp") is None

    try:
        return_address = str(callback_server.make_url("/callback?code=one-time&state=opaque"))
        response = await relay_client.post(
            "/api/mcp/oauth/relay",
            json={"server": "my-self-hosted-mcp", "redirect_url": return_address},
        )
        assert response.status == 200
        assert await response.json() == {"ok": True}
        assert received == [{"code": "one-time", "state": "opaque"}]
        audit.log_api_access.assert_called_once_with(
            caller="dashboard",
            operation="mcp_oauth_callback_relay",
            outcome="completed",
            resources="my-self-hosted-mcp",
        )
    finally:
        await relay_client.close()
        await callback_server.close()


@pytest.mark.asyncio
async def test_relay_rejects_non_loopback_before_network(monkeypatch):
    relay_app = web.Application()
    relay_app.router.add_post("/api/mcp/oauth/relay", connections.api_mcp_oauth_relay)
    as_owner(relay_app)
    relay_client = TestClient(TestServer(relay_app))
    await relay_client.start_server()
    audit = MagicMock()
    monkeypatch.setattr(connections, "sel", lambda: audit)

    try:
        response = await relay_client.post(
            "/api/mcp/oauth/relay",
            json={"server": "notion", "redirect_url": "http://10.0.0.5:43123/?code=x"},
        )
        assert response.status == 400
        assert (await response.json())["code"] == "invalid_loopback_return_address"
        audit.log_api_access.assert_not_called()
    finally:
        await relay_client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "code",
    [
        pytest.param("\ud83d", id="half-a-surrogate-pair"),
        pytest.param("\U0001f600", id="whole-emoji"),
    ],
)
async def test_relay_refuses_a_lone_surrogate_like_any_unusable_address(monkeypatch, code):
    """JSON can escape half of a surrogate pair, which has no UTF-8 form: the
    paste gets the route's coded 400, as a whole emoji does, not a bare 500."""
    relay_app = web.Application()
    relay_app.router.add_post("/api/mcp/oauth/relay", connections.api_mcp_oauth_relay)
    as_owner(relay_app)
    relay_client = TestClient(TestServer(relay_app))
    await relay_client.start_server()
    audit = MagicMock()
    monkeypatch.setattr(connections, "sel", lambda: audit)

    redirect_url = f"http://127.0.0.1:8976/callback?code={code}"

    try:
        response = await relay_client.post(
            "/api/mcp/oauth/relay", json={"server": "notion", "redirect_url": redirect_url}
        )
        assert response.status == 400
        assert (await response.json())["code"] == "invalid_loopback_return_address"
        audit.log_api_access.assert_not_called()
    finally:
        await relay_client.close()


@pytest.mark.asyncio
async def test_relay_sends_bracketed_ipv6_host_header(monkeypatch):
    captured: dict[str, bytes] = {}

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        captured["request"] = await reader.readuntil(b"\r\n\r\n")
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
        await writer.drain()
        writer.close()

    try:
        callback_server = await asyncio.start_server(handle, "::1", 0)
    except OSError:
        pytest.skip("IPv6 loopback unavailable in this environment")
    port = callback_server.sockets[0].getsockname()[1]

    relay_app = web.Application()
    relay_app.router.add_post("/api/mcp/oauth/relay", connections.api_mcp_oauth_relay)
    as_owner(relay_app)
    relay_client = TestClient(TestServer(relay_app))
    await relay_client.start_server()
    audit = MagicMock()
    monkeypatch.setattr(connections, "sel", lambda: audit)

    try:
        response = await relay_client.post(
            "/api/mcp/oauth/relay",
            json={"server": "notion", "redirect_url": f"http://[::1]:{port}/?code=one-time"},
        )
        assert response.status == 200
        assert await response.json() == {"ok": True}
        # RFC 7230 §5.4: IPv6 literals in Host MUST be bracketed.
        assert f"Host: [::1]:{port}".encode("ascii") in captured["request"]
    finally:
        await relay_client.close()
        callback_server.close()
        await callback_server.wait_closed()


async def _post_relay(port: int, host: str = "127.0.0.1") -> tuple[int, dict]:
    """Drive the relay endpoint against a loopback port and return (status, body)."""
    relay_app = web.Application()
    relay_app.router.add_post("/api/mcp/oauth/relay", connections.api_mcp_oauth_relay)
    as_owner(relay_app)
    relay_client = TestClient(TestServer(relay_app))
    await relay_client.start_server()
    try:
        response = await relay_client.post(
            "/api/mcp/oauth/relay",
            json={"server": "notion", "redirect_url": f"http://{host}:{port}/?code=one-time"},
        )
        return response.status, await response.json()
    finally:
        await relay_client.close()


@pytest.mark.parametrize(
    ("host", "dial_hosts"),
    [
        ("127.0.0.1", ("127.0.0.1",)),
        ("[::1]", ("::1",)),
        ("localhost", ("::1", "127.0.0.1")),
        ("LOCALHOST", ("::1", "127.0.0.1")),
    ],
)
def test_only_a_localhost_paste_names_both_loopback_families(host, dial_hosts):
    """A literal names its own address; ``localhost`` names whichever one the
    minting client's resolver put first, so the relay must be able to try both."""
    callback = connections._validated_loopback_return_address(
        f"http://{host}:43123/oauth/callback?code=one-time&state=opaque"
    )
    assert callback is not None
    assert callback.dial_hosts == dial_hosts


@pytest.mark.asyncio
@pytest.mark.ipv6_required
async def test_a_localhost_paste_reaches_a_listener_bound_to_ipv6_loopback_only(monkeypatch):
    """KAS binds its callback listener to ``localhost``, which Node resolves to
    ``[::1]`` alone on macOS. A ``localhost`` paste must reach that live listener,
    not be answered with ``approval_superseded``."""
    received: list[bytes] = []

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        received.append(await reader.readuntil(b"\r\n\r\n"))
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
        await writer.drain()
        writer.close()

    try:
        callback_server = await asyncio.start_server(handle, "::1", 0)
    except OSError:
        pytest.skip("IPv6 loopback unavailable in this environment")
    port = int(callback_server.sockets[0].getsockname()[1])
    monkeypatch.setattr(connections, "sel", lambda: MagicMock())

    try:
        status, body = await _post_relay(port, host="localhost")
    finally:
        callback_server.close()
        await callback_server.wait_closed()

    assert (status, body) == (200, {"ok": True})
    assert len(received) == 1
    assert received[0].startswith(b"GET /?code=one-time HTTP/1.1\r\n")


def _scripted_dial(outcomes: dict[str, object], dialled: list[str]):
    """An ``_open_loopback_connection`` that answers each host from *outcomes*:
    an exception instance is raised, ``"real"`` dials for real."""

    async def dial(host: str, port: int):
        dialled.append(host)
        outcome = outcomes[host]
        if outcome == "real":
            return await asyncio.open_connection(host, port)
        assert isinstance(outcome, BaseException)
        raise outcome

    return dial


@pytest.mark.asyncio
async def test_a_localhost_paste_falls_back_to_ipv4_when_ipv6_refuses(monkeypatch):
    """Where the client's resolver put ``127.0.0.1`` first, the ``::1`` refusal is
    not the verdict: the IPv4 listener still gets the code."""

    async def callback(_request: web.Request) -> web.Response:
        return web.Response(status=200)

    callback_app = web.Application()
    callback_app.router.add_get("/", callback)
    callback_server = TestServer(callback_app, host="127.0.0.1")
    await callback_server.start_server()
    dialled: list[str] = []
    monkeypatch.setattr(connections, "sel", lambda: MagicMock())
    monkeypatch.setattr(
        connections,
        "_open_loopback_connection",
        _scripted_dial({"::1": ConnectionRefusedError(), "127.0.0.1": "real"}, dialled),
    )

    try:
        status, body = await _post_relay(int(callback_server.port or 0), host="localhost")
    finally:
        await callback_server.close()

    assert (status, body) == (200, {"ok": True})
    assert dialled == ["::1", "127.0.0.1"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "ipv6_absence",
    [
        ConnectionRefusedError(),
        OSError(errno.EADDRNOTAVAIL, "Can't assign requested address"),
        OSError(errno.EAFNOSUPPORT, "Address family not supported"),
        OSError(errno.ENETUNREACH, "Network is unreachable"),
    ],
    ids=["refused", "EADDRNOTAVAIL", "EAFNOSUPPORT", "ENETUNREACH"],
)
async def test_a_localhost_paste_is_spent_only_when_both_families_prove_absence(
    monkeypatch, caplog, ipv6_absence
):
    """An IPv4-only host answers the ``::1`` dial with a family-absent errno rather
    than a refusal. That proves absence just as well, so a dead ``localhost`` port
    there keeps the spent-approval verdict it had when only IPv4 was dialled."""
    dialled: list[str] = []
    audit = MagicMock()
    monkeypatch.setattr(connections, "sel", lambda: audit)
    monkeypatch.setattr(
        connections,
        "_open_loopback_connection",
        _scripted_dial({"::1": ipv6_absence, "127.0.0.1": ConnectionRefusedError()}, dialled),
    )
    caplog.set_level(logging.INFO, logger=connections.logger.name)

    status, body = await _post_relay(43123, host="localhost")

    assert status == 409
    assert body["code"] == "approval_superseded"
    assert dialled == ["::1", "127.0.0.1"]
    assert audit.log_api_access.call_args.kwargs["outcome"] == "denied"
    lines = _relay_log_lines(caplog)
    assert [r.levelno for r in lines] == [logging.WARNING]
    assert "no local callback listener on ::1 or 127.0.0.1" in lines[0].getMessage()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "inconclusive",
    [TimeoutError(), OSError(errno.ECONNRESET, "Connection reset by peer")],
    ids=["timeout", "ECONNRESET"],
)
async def test_a_localhost_paste_with_an_inconclusive_dial_stays_a_delivery_failure(
    monkeypatch, inconclusive
):
    """A refusal on one family and a timeout or reset on the other does not prove
    the listener absent, so it must not be reported as a spent approval."""
    audit = MagicMock()
    monkeypatch.setattr(connections, "sel", lambda: audit)
    monkeypatch.setattr(
        connections,
        "_open_loopback_connection",
        _scripted_dial({"::1": ConnectionRefusedError(), "127.0.0.1": inconclusive}, []),
    )

    status, body = await _post_relay(43123, host="localhost")

    assert status == 502
    assert body["code"] == "oauth_callback_unreachable"
    assert audit.log_api_access.call_args.kwargs["outcome"] == "failed"


@pytest.mark.asyncio
@pytest.mark.parametrize(("host", "dialled_host"), [("127.0.0.1", "127.0.0.1"), ("[::1]", "::1")])
async def test_a_literal_paste_dials_only_its_own_address(monkeypatch, host, dialled_host):
    """Only ``localhost`` widens the dial; a literal keeps its single address."""
    dialled: list[str] = []
    monkeypatch.setattr(connections, "sel", lambda: MagicMock())
    monkeypatch.setattr(
        connections,
        "_open_loopback_connection",
        _scripted_dial({dialled_host: ConnectionRefusedError()}, dialled),
    )

    status, body = await _post_relay(43123, host=host)

    assert status == 409
    assert body["code"] == "approval_superseded"
    assert dialled == [dialled_host]


@pytest.mark.asyncio
async def test_a_port_nothing_is_bound_to_is_reported_as_an_expired_approval(monkeypatch):
    """A refused dial means the code is unredeemable, not that the paste was wrong.

    The loopback listener and the PKCE verifier are created by the process that
    minted the authorize URL and die with it, so a port the kernel reports as
    unbound proves the approval is spent. Answering with the delivery-failure
    message sends the user back to re-paste an address that cannot ever work.
    """

    async def refuse_connection(_host: str, _port: int):
        raise ConnectionRefusedError("test callback listener is absent")

    audit = MagicMock()
    monkeypatch.setattr(connections, "sel", lambda: audit)
    monkeypatch.setattr(connections, "_open_loopback_connection", refuse_connection)

    status, body = await _post_relay(43123)

    assert status == 409
    assert body["code"] == "approval_superseded"
    audit.log_api_access.assert_called_once_with(
        caller="dashboard",
        operation="mcp_oauth_callback_relay",
        outcome="denied",
        resources="notion",
    )


def test_the_relay_outwaits_the_sign_in_page_hold():
    """A Kiro Crew callback answers only once its swap settles, so the relay waits longer."""
    from kiro_crew.connections import crew_oauth

    assert connections._CALLBACK_STATUS_TIMEOUT_SECS > crew_oauth._CALLBACK_PAGE_WAIT_SECS


def test_the_handler_does_not_load_crew_oauth_at_import():
    """The relay reads its wait from ``callback_timing``, keeping Crew OAuth off the boot path."""
    import ast
    import inspect

    tree = ast.parse(inspect.getsource(connections))
    top_level = [
        node.module if isinstance(node, ast.ImportFrom) else alias.name
        for node in tree.body
        if isinstance(node, (ast.Import, ast.ImportFrom))
        for alias in node.names
    ]
    assert "kiro_crew.connections.crew_oauth" not in top_level


@pytest.mark.asyncio
async def test_a_listener_that_accepts_but_never_answers_stays_a_delivery_failure(monkeypatch):
    """Accepting the connection proves the listener is there, so it is not expired.

    Only a refused dial may reach the expired-approval verdict. A slow or wedged
    listener that already accepted still holds the verifier, so calling its
    approval spent would discard a redeemable one.
    """
    accepted: list[asyncio.StreamWriter] = []

    async def accept_and_stall(_reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        accepted.append(writer)
        await asyncio.Event().wait()

    listener = await asyncio.start_server(accept_and_stall, "127.0.0.1", 0)
    port = int(listener.sockets[0].getsockname()[1])
    audit = MagicMock()
    monkeypatch.setattr(connections, "sel", lambda: audit)
    # The read bound is what this exercises; 0 makes it expire at once, with no
    # real clock in the test.
    monkeypatch.setattr(connections, "_CALLBACK_STATUS_TIMEOUT_SECS", 0)

    try:
        status, body = await _post_relay(port)
    finally:
        for writer in accepted:
            writer.close()
        listener.close()
        await listener.wait_closed()

    assert accepted, "the listener never accepted, so this is not the case under test"
    assert status == 502
    assert body["code"] == "oauth_callback_unreachable"
    assert audit.log_api_access.call_args.kwargs["outcome"] == "failed"


@pytest.mark.asyncio
async def test_a_listener_that_resets_mid_exchange_stays_a_delivery_failure(monkeypatch):
    """A reset after accept is a transport failure against a listener that exists."""

    async def accept_and_reset(_reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        socket = writer.get_extra_info("socket")
        if socket is not None:
            socket.setsockopt(SOL_SOCKET, SO_LINGER, struct.pack("ii", 1, 0))
        writer.close()

    listener = await asyncio.start_server(accept_and_reset, "127.0.0.1", 0)
    port = int(listener.sockets[0].getsockname()[1])
    audit = MagicMock()
    monkeypatch.setattr(connections, "sel", lambda: audit)

    try:
        status, body = await _post_relay(port)
    finally:
        listener.close()
        await listener.wait_closed()

    assert status == 502
    assert body["code"] == "oauth_callback_unreachable"
    assert audit.log_api_access.call_args.kwargs["outcome"] == "failed"


@pytest.mark.asyncio
async def test_a_non_http_responder_stays_a_delivery_failure(monkeypatch):
    """Something answered, just not in HTTP — a live port, so not an expired approval."""

    async def garble(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readuntil(b"\r\n\r\n")
        writer.write(b"NOT-HTTP hello\r\n")
        await writer.drain()
        writer.close()

    listener = await asyncio.start_server(garble, "127.0.0.1", 0)
    port = int(listener.sockets[0].getsockname()[1])
    audit = MagicMock()
    monkeypatch.setattr(connections, "sel", lambda: audit)

    try:
        status, body = await _post_relay(port)
    finally:
        listener.close()
        await listener.wait_closed()

    assert status == 502
    assert body["code"] == "oauth_callback_unreachable"
    assert audit.log_api_access.call_args.kwargs["outcome"] == "failed"


@pytest.mark.asyncio
async def test_a_live_listener_that_rejects_the_code_stays_a_delivery_failure(monkeypatch):
    """A 4xx from the listener proves it is alive, so it keeps the 502 verdict."""

    async def callback(_request: web.Request) -> web.Response:
        return web.Response(status=400)

    callback_app = web.Application()
    callback_app.router.add_get("/", callback)
    callback_server = TestServer(callback_app, host="127.0.0.1")
    await callback_server.start_server()
    audit = MagicMock()
    monkeypatch.setattr(connections, "sel", lambda: audit)

    try:
        status, body = await _post_relay(int(callback_server.port or 0))
    finally:
        await callback_server.close()

    assert status == 502
    assert body["code"] == "oauth_callback_rejected"
    assert audit.log_api_access.call_args.kwargs["outcome"] == "failed"


def _relay_log_lines(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [
        r
        for r in caplog.records
        if r.name == connections.logger.name and "MCP OAuth relay" in r.getMessage()
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("listener_status", "level", "fragment"),
    [
        (
            200,
            logging.INFO,
            "code delivered to the local callback status=200; "
            "the listener finishes the token exchange",
        ),
        (400, logging.WARNING, "local callback rejected the return address status=400"),
    ],
)
async def test_every_relay_outcome_leaves_a_gateway_log_line(
    monkeypatch, caplog, listener_status, level, fragment
):
    """The audit log alone cannot tell an operator which side of the paste-back
    failed, so each outcome must also reach the gateway log, without the code."""

    async def callback(_request: web.Request) -> web.Response:
        return web.Response(status=listener_status)

    callback_app = web.Application()
    callback_app.router.add_get("/", callback)
    callback_server = TestServer(callback_app, host="127.0.0.1")
    await callback_server.start_server()
    monkeypatch.setattr(connections, "sel", lambda: MagicMock())
    caplog.set_level(logging.INFO, logger=connections.logger.name)

    try:
        await _post_relay(int(callback_server.port or 0))
    finally:
        await callback_server.close()

    lines = _relay_log_lines(caplog)
    assert len(lines) == 1
    assert lines[0].levelno == level
    message = lines[0].getMessage()
    assert message.startswith("MCP OAuth relay for notion: ")
    assert fragment in message
    assert "one-time" not in message


@pytest.mark.asyncio
async def test_a_spent_listener_leaves_a_gateway_log_line(monkeypatch, caplog):
    async def refuse_connection(_host: str, _port: int):
        raise ConnectionRefusedError("test callback listener is absent")

    monkeypatch.setattr(connections, "sel", lambda: MagicMock())
    monkeypatch.setattr(connections, "_open_loopback_connection", refuse_connection)
    caplog.set_level(logging.INFO, logger=connections.logger.name)

    await _post_relay(43123)

    lines = _relay_log_lines(caplog)
    assert [r.levelno for r in lines] == [logging.WARNING]
    assert "no local callback listener" in lines[0].getMessage()
