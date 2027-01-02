"""The trusted-front port: its settings, its listener and what a request on it is.

``dashboard/trusted_front``. The ``fronted`` fixture is a gateway on two loopback
ports (``trusted_front_helpers.serve``); ``plain`` is the same gateway with the
feature off.
"""

from __future__ import annotations

import errno
import json
import logging
import socket
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from multidict import CIMultiDict
from test_entry_gate import (
    _assert_nothing_left,
    _has_ipv6_loopback,
    _record_binds,
    _reserved_loopback_sockets,
)
from test_ssm_loopback_trust_sites import RAW_LOOPBACK_SITES
from token_auth_helpers import _session_token, clear_nonces  # noqa: F401 -- autouse fixture
from trusted_front_helpers import (
    INTERNAL_SECRET,
    OWNER,
    PROBE,
    REFUSED,
    STRICT,
    FakeVerifier,
    install_verifier,
    refusal,
    serve,
)

from kiro_crew import edition_locks
from kiro_crew.dashboard import origin, server, tailnet, trusted_front
from kiro_crew.dashboard.handlers.updates_step_up import _loopback_peer
from kiro_crew.dashboard.kiro_relay.limits import LOCAL_CREDENTIAL_HEADERS
from kiro_crew.dashboard.origin import (
    TRUSTED_FRONT_REQUEST_KEY,
    check_host,
    check_origin,
    is_direct_local_request,
    is_host_forwarded_request,
    is_proxied_request,
)
from kiro_crew.dashboard.tailnet import TailnetTrust
from kiro_crew.dashboard.trusted_front import (
    ENV_BIND,
    ENV_MODE,
    ENV_PORT,
    GateRef,
    Settings,
    TrustedFrontError,
    TrustedFrontGate,
    load_settings,
)
from kiro_crew.shared_crew.identity import derive_principal

#: The port with no owner subject configured: it admits nobody.
SIGNED = Settings(mode="signed", port=8444)


@pytest.fixture
def verifier(monkeypatch) -> FakeVerifier:
    """The verifier the edition composes, read through ``current_context()``."""
    return install_verifier(monkeypatch)


@pytest_asyncio.fixture
async def fronted(verifier):
    async for served in serve(SIGNED):
        yield served


@pytest_asyncio.fixture
async def plain():
    async for served in serve(None):
        yield served


@pytest_asyncio.fixture
async def runner():
    built = web.AppRunner(web.Application())
    await built.setup()
    try:
        yield built
    finally:
        await built.cleanup()


@pytest_asyncio.fixture
async def reserved_sockets(runner):
    """Sockets that stay bound; their sites stop before the reservations close."""
    with _reserved_loopback_sockets(ipv6=_has_ipv6_loopback()) as socks:
        try:
            yield socks
        finally:
            await runner.cleanup()


def _cookie(port: int) -> dict[str, str]:
    return {"Cookie": f"mc_token_{port}={_session_token(OWNER)}"}


# ── the settings ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize("environ", [{}, {ENV_MODE: ""}, {ENV_MODE: "off"}])
def test_no_mode_is_off_whatever_else_is_set(environ, caplog) -> None:
    with caplog.at_level(logging.WARNING, logger="kiro_crew.dashboard.trusted_front"):
        assert load_settings({**environ, ENV_PORT: "8444", ENV_BIND: "0.0.0.0"}) == Settings()
    assert ENV_MODE not in caplog.text


@pytest.mark.parametrize(
    "mode",
    ["header", "headers", "on", "1", "true", "off,signed", "sign ed"]
    + ["Signed", "SIGNED", " signed", "signed ", "signed\t", " off "],
)
def test_an_unknown_mode_is_off_and_never_another_mode(mode, caplog) -> None:
    """The two values are matched exactly as written: no trimming, no case folding."""
    with caplog.at_level(logging.WARNING, logger="kiro_crew.dashboard.trusted_front"):
        settings = load_settings({ENV_MODE: mode, ENV_PORT: "not-a-port", ENV_BIND: "0.0.0.0"})
    assert settings == Settings()
    assert ENV_MODE in caplog.text


def test_the_signed_mode_takes_the_port() -> None:
    read = load_settings({ENV_MODE: "signed", ENV_PORT: " 8444 "})
    assert read == Settings(mode="signed", port=8444)


@pytest.mark.parametrize("port", ["", "0", "80", "1023", "65536", "8444.0", "-1", "abc", "٨٤٤٤"])
def test_a_port_that_cannot_be_served_stops_the_start(port) -> None:
    with pytest.raises(TrustedFrontError, match=ENV_PORT):
        load_settings({ENV_MODE: "signed", ENV_PORT: port})


@pytest.mark.parametrize("bind", ["0.0.0.0", "::", "10.1.2.3", "fd00::5"])
def test_a_bind_address_that_is_not_loopback_stops_the_start(bind) -> None:
    with pytest.raises(TrustedFrontError, match="loopback only"):
        load_settings({ENV_MODE: "signed", ENV_PORT: "8444", ENV_BIND: bind})


@pytest.mark.parametrize(("bind", "bound"), [("127.0.0.1", "127.0.0.1"), ("::1", "::1")])
def test_the_port_may_be_bound_to_one_loopback_address(bind, bound) -> None:
    settings = load_settings({ENV_MODE: "signed", ENV_PORT: "8444", ENV_BIND: bind})
    assert settings.bind == bound


@pytest.mark.parametrize("bind", ["front.internal", "localhost"])
def test_a_bind_address_that_is_no_address_stops_the_start(bind) -> None:
    with pytest.raises(TrustedFrontError, match=ENV_BIND):
        load_settings({ENV_MODE: "signed", ENV_PORT: "8444", ENV_BIND: bind})


def test_the_bind_policy_is_never_asked_to_widen_the_port(monkeypatch) -> None:
    asked = []
    monkeypatch.setattr(
        "kiro_crew.dashboard.urls.bind_permitted", lambda *a, **k: asked.append(a) or True
    )
    with pytest.raises(TrustedFrontError, match="loopback only"):
        load_settings({ENV_MODE: "signed", ENV_PORT: "8444", ENV_BIND: "10.1.2.3"})
    assert asked == []


def test_the_gateway_bind_address_does_not_widen_the_port() -> None:
    environ = {ENV_MODE: "signed", ENV_PORT: "8444", "KIROCREW_BIND": "0.0.0.0"}
    assert load_settings(environ).bind == ""


def test_an_lts_build_ignores_the_mode(monkeypatch, caplog) -> None:
    monkeypatch.setattr("kiro_crew.edition.EDITION", "lts")
    edition_locks.reset_logged()
    try:
        with caplog.at_level(logging.WARNING, logger="kiro_crew.edition_locks"):
            assert load_settings({ENV_MODE: "signed", ENV_PORT: "8444"}) == Settings()
    finally:
        edition_locks.reset_logged()
    assert edition_locks.UNKEYED_LOCKS["trusted_front"] in caplog.text


@pytest.mark.parametrize(
    "name", ["the gateway's own port", "dashboard.entry_port", "dashboard.shared_crew.ssm_port"]
)
def test_the_port_must_differ_from_every_other_port_of_the_gateway(name) -> None:
    taken = {"the gateway's own port": 5476, "dashboard.entry_port": 0}
    taken[name] = 8444
    with pytest.raises(TrustedFrontError, match=name):
        trusted_front.check_ports(SIGNED, taken)


def test_a_port_that_is_not_in_use_is_no_clash() -> None:
    trusted_front.check_ports(SIGNED, {"dashboard.entry_port": 0, "ssm": None, "own": 5476})
    trusted_front.check_ports(Settings(), {"own": 0})


# ── the listener ─────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_off_binds_nothing(runner) -> None:
    ref = GateRef()
    assert await trusted_front.start(ref, runner, Settings(), {"own": 5476}) == []
    assert ref.gate is None
    assert runner.addresses == []


@pytest.mark.asyncio
async def test_both_loopback_addresses_are_bound_and_the_gate_is_set(
    runner, monkeypatch, reserved_sockets
) -> None:
    port = reserved_sockets["127.0.0.1"].getsockname()[1]
    asked = _record_binds(monkeypatch, reserved_sockets)
    ref = GateRef()
    settings = Settings(mode="signed", port=port)
    sites = await trusted_front.start(ref, runner, settings, {"own": 5476})
    assert asked[0] == ("127.0.0.1", port) and asked[1:] == [("::1", port)]
    assert len(sites) == len(reserved_sockets)
    assert ref.gate == TrustedFrontGate(port=port) and ref.settings is settings


@pytest.mark.asyncio
async def test_a_named_address_is_the_only_one_bound(runner, monkeypatch, reserved_sockets) -> None:
    port = reserved_sockets["127.0.0.1"].getsockname()[1]
    asked = _record_binds(monkeypatch, reserved_sockets)
    ref = GateRef()
    await trusted_front.start(ref, runner, Settings(mode="signed", port=port, bind="127.0.0.1"), {})
    assert asked == [("127.0.0.1", port)]
    assert ref.gate == TrustedFrontGate(port=port, bind="127.0.0.1")


@pytest.mark.asyncio
async def test_a_port_of_the_gateway_stops_the_start_and_binds_nothing(
    runner, monkeypatch, reserved_sockets
) -> None:
    port = reserved_sockets["127.0.0.1"].getsockname()[1]
    asked = _record_binds(monkeypatch, reserved_sockets)
    ref = GateRef()
    with pytest.raises(TrustedFrontError, match="dashboard.entry_port"):
        await trusted_front.start(
            ref, runner, Settings(mode="signed", port=port), {"dashboard.entry_port": port}
        )
    assert asked == []
    for sock in reserved_sockets.values():
        sock.close()
    _assert_nothing_left(runner, ref, port)


@pytest.mark.asyncio
async def test_a_port_already_in_use_stops_the_start_and_leaves_no_gate(runner) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as held:
        held.bind(("127.0.0.1", 0))
        held.listen()
        ref = GateRef()
        with pytest.raises(TrustedFrontError, match="could not bind"):
            await trusted_front.start(
                ref, runner, Settings(mode="signed", port=held.getsockname()[1]), {}
            )
    assert ref.gate is None
    assert runner.addresses == []


@pytest.mark.asyncio
async def test_an_ipv6_loopback_held_by_another_process_stops_the_start(
    runner, monkeypatch, reserved_sockets
) -> None:
    port = reserved_sockets["127.0.0.1"].getsockname()[1]
    real = reserved_sockets["127.0.0.1"]

    def _bind(host, asked_port):
        if host == "::1":
            raise OSError(errno.EADDRINUSE, "Address already in use")
        return real

    monkeypatch.setattr(server, "_bind_once", _bind)
    ref = GateRef()
    with pytest.raises(TrustedFrontError, match="could not bind"):
        await trusted_front.start(ref, runner, Settings(mode="signed", port=port), {})
    assert ref.gate is None
    assert real.fileno() == -1


def _environment(monkeypatch, environ: dict[str, str]) -> None:
    for name in (ENV_MODE, ENV_PORT, ENV_BIND):
        monkeypatch.delenv(name, raising=False)
    for name, value in environ.items():
        monkeypatch.setenv(name, value)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("environ", "asked"),
    [
        ({}, None),
        ({ENV_MODE: ""}, None),
        ({ENV_MODE: "off", ENV_PORT: "18444"}, None),
        ({ENV_PORT: "18444"}, None),
        ({ENV_MODE: "bogus", ENV_PORT: "18444"}, Settings()),
        ({ENV_MODE: "signed", ENV_PORT: "18444"}, Settings(mode="signed", port=18444)),
    ],
    ids=["unset", "empty", "off", "port-alone", "unknown", "signed"],
)
async def test_the_gateway_start_opens_the_port_the_environment_asks_for(
    environ, asked, tmp_path, monkeypatch
) -> None:
    """The listener itself is not bound here: the start hands it what it read.

    With no mode named the start reads no setting, holds no gate and puts no layer
    in the chain; an unknown mode is read, and then leaves the same nothing.
    """
    import test_dashboard_server_startup_coverage as harness

    _environment(monkeypatch, environ)
    opened = AsyncMock(return_value=[])
    monkeypatch.setattr(trusted_front, "start", opened)
    read = MagicMock(wraps=trusted_front.load_settings)
    monkeypatch.setattr(trusted_front, "load_settings", read)
    async with harness._dashboard(tmp_path, monkeypatch) as (started, _state, _spies):
        layers = [layer.__name__ for layer in started.app.middlewares]
        assert read.call_count == (0 if asked is None else 1)
        if asked is None or asked == Settings():
            assert opened.await_count == 0
            assert trusted_front.TRUSTED_FRONT_APP_KEY not in started.app
            assert "_trusted_front" not in layers
            return
        ref, on_runner, settings, taken = opened.await_args.args
        assert settings == asked and on_runner is started
        assert started.app[trusted_front.TRUSTED_FRONT_APP_KEY] is ref and ref.gate is None
        assert taken["the gateway's own port"] == harness._fake_reserved_socket().getsockname()[1]
        assert layers.index("_trusted_front") == layers.index("entry_gate_middleware") + 1


@pytest.mark.asyncio
async def test_a_port_the_gateway_already_uses_stops_the_start_before_any_backend(
    tmp_path, monkeypatch
) -> None:
    import test_dashboard_server_startup_coverage as harness

    reserved = harness._fake_reserved_socket()
    _environment(monkeypatch, {ENV_MODE: "signed", ENV_PORT: str(reserved.getsockname()[1])})
    spawn = MagicMock(return_value=[])
    try:
        with pytest.raises(TrustedFrontError, match="the gateway's own port"):
            await harness.TestStartDashboardWiring._start_dashboard_for_failure(
                tmp_path, monkeypatch, reserved_socket=reserved, backend_start_side_effect=spawn
            )
        spawn.assert_not_called()
        reserved.close.assert_called_once_with()
    finally:
        await harness._cancel_stray_tasks()


def _on_socket(sockname, *, gate=TrustedFrontGate(port=8444)):
    """A request double whose transport reports *sockname* (or raises it)."""
    app = web.Application()
    app[trusted_front.TRUSTED_FRONT_APP_KEY] = GateRef(gate=gate)
    request = make_mocked_request("GET", PROBE, app=app, headers={"Host": "127.0.0.1:8444"})
    transport = MagicMock()
    if isinstance(sockname, BaseException):
        transport.get_extra_info.side_effect = sockname
    else:
        transport.get_extra_info.side_effect = lambda key: (
            sockname if key == "sockname" else ("127.0.0.1", 50000) if key == "peername" else None
        )
    request.protocol.transport = transport
    return request


@pytest.mark.parametrize(
    ("bind", "sockname", "owned"),
    [
        ("", ("127.0.0.1", 8444), True),
        ("", ("::1", 8444, 0, 0), True),
        ("", ("127.0.0.1", 5476), False),
        ("", ("10.1.2.3", 8444), False),
        ("127.0.0.1", ("127.0.0.1", 8444), True),
        ("127.0.0.1", ("::1", 8444, 0, 0), False),
        ("127.0.0.1", ("127.0.0.2", 8444), False),
        ("127.0.0.2", ("127.0.0.2", 8444), True),
        ("127.0.0.2", ("127.0.0.1", 8444), False),
        ("::1", ("::1", 8444, 0, 0), True),
        ("::1", ("::1%lo", 8444, 0, 1), True),
        ("::1", ("127.0.0.1", 8444), False),
        ("", "/run/kirocrew/dashboard.sock", False),
        ("", ("not-an-address", 8444), False),
        ("", ("127.0.0.1",), False),
        ("", None, False),
    ],
)
def test_the_gate_owns_a_request_by_its_port_and_the_address_bound(bind, sockname, owned) -> None:
    gate = TrustedFrontGate(port=8444, bind=bind)
    assert gate.owns(_on_socket(sockname, gate=gate)) is owned


def test_a_gate_owns_nothing_without_a_transport() -> None:
    assert TrustedFrontGate(port=8444).owns(SimpleNamespace(transport=None)) is False
    assert TrustedFrontGate(port=8444).owns(_on_socket(OSError("unreadable"))) is False


@pytest.mark.asyncio
@pytest.mark.parametrize("sockname", [OSError("unreadable"), None, ("127.0.0.1",)])
async def test_an_unreadable_socket_address_is_refused_while_the_gate_is_set(
    monkeypatch, sockname
) -> None:
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: MagicMock())
    request = _on_socket(sockname)
    handler = MagicMock()
    layer = trusted_front.trusted_front_middleware(strict_internal_paths=frozenset())
    resp = await layer(request, handler)
    assert (resp.status, json.loads(resp.body)["code"]) == (400, "trusted_front_socket")
    handler.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("sockname", ["/run/kirocrew/dashboard.sock", ("127.0.0.1", 5476)])
async def test_a_request_off_the_port_is_served_as_it_arrived(sockname) -> None:
    request = _on_socket(sockname)
    seen = []

    async def handler(req):
        seen.append(req)
        return web.Response(text="served")

    layer = trusted_front.trusted_front_middleware(strict_internal_paths=frozenset())
    assert (await layer(request, handler)).text == "served"
    assert seen == [request] and TRUSTED_FRONT_REQUEST_KEY not in request


# ── off is off ───────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_with_the_feature_off_nothing_listens_and_the_gateway_answers_as_before(
    plain, fronted
) -> None:
    """The same requests on the gateway's own port, feature off and on, answer the same."""
    assert plain.front_port == 0 and plain.ref.gate is None
    sent = [
        {},
        {"X-Forwarded-User": OWNER},
        {"Authorization": "Bearer front-credential"},
        {"X-Internal-Secret": INTERNAL_SECRET},
    ]
    for served in (plain, fronted):
        answers = []
        for headers in sent:
            for path in (PROBE, STRICT, "/api/health"):
                resp = await served.send(path, front=False, headers=headers)
                answers.append((resp.status, await resp.text()))
        owner = await served.send(PROBE, front=False, headers=_cookie(served.client.port))
        body = await owner.json()
        answers.append((owner.status, body["user"], body["direct_local"], body["forwarded"]))
        served.answers = answers
        assert not any(seen["marked"] for seen in served.seen)
    assert plain.answers == fronted.answers
    assert plain.answers[-1] == (200, OWNER, True, False)


# ── the mark comes from the socket ───────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_request_on_the_port_is_marked_remote_whatever_it_says(fronted) -> None:
    """No forwarding header on either: only the port the request arrived on differs."""
    await fronted.send(PROBE, front=False)
    await fronted.send(PROBE, front=True)
    own, front = fronted.seen
    assert own == {
        "path": PROBE,
        "remote": "127.0.0.1",
        "marked": False,
        "direct_local": True,
        "forwarded": False,
    }
    assert front == {
        "path": PROBE,
        "remote": trusted_front.TRUSTED_FRONT_REMOTE,
        "marked": True,
        "direct_local": False,
        "forwarded": True,
    }


def _marked(*, remote: str = "127.0.0.1", headers=None, mark: bool = True, **state):
    """A request carrying the mark and the peer address a copy of it would read."""
    transport = SimpleNamespace(
        get_extra_info=lambda name, default=None: (
            (remote, 50000) if name == "peername" else default
        )
    )
    request = make_mocked_request(
        "POST",
        PROBE,
        headers=headers or {"Host": "localhost"},
        transport=transport,
        app=web.Application(),
    )
    if mark:
        request[TRUSTED_FRONT_REQUEST_KEY] = True
    for key, value in state.items():
        request[key] = value
    return request


def test_a_marked_request_is_never_local_even_from_a_loopback_peer() -> None:
    """A copy of the request reads the socket's peer again and keeps the mark."""
    request = _marked()
    assert request.remote == "127.0.0.1"
    assert is_direct_local_request(request) is False
    assert is_host_forwarded_request(request) is False
    assert is_proxied_request(request) is True
    assert _loopback_peer(request) is False
    unmarked = _marked(mark=False)
    assert is_direct_local_request(unmarked) is True and _loopback_peer(unmarked) is True


# ── every site that reads a peer address as "this machine" ───────────────────

#: Why each file that tests ``is_loopback(request.remote)`` cannot take a request on
#: the trusted-front port for this machine's own. The keys are the SSM listener's list
#: of those files, so a new site is classified here too. ``rewrite`` is the peer the
#: layer sets, which is no address; ``credential`` is a local secret or the
#: ``internal_auth`` mark, which no request on the port can carry.
RAW_SITE_DECISIONS = {
    "dashboard/origin.py": (
        "rewrite; is_direct_local_request and is_host_forwarded_request also read the mark"
    ),
    "dashboard/token_auth.py": "credential; admission returns before the token flow",
    "apps/local_caller_sdk.py": "credential: internal_auth is asked first",
    "dashboard/handlers/core.py": "credential: X-Local-Secret; the routes are remote limits",
    "dashboard/local_secret_routes.py": "credential: X-Local-Secret; remote limits",
    "dashboard/handlers/external_terminal.py": "credential: internal_auth",
    "dashboard/handlers/relay_viewer.py": "credential: X-Local-Secret; a remote limit",
    "dashboard/handlers/search_segment.py": "credential: internal_auth",
    "dashboard/handlers/computer_use.py": "credential: internal_auth; a strict internal path",
    "dashboard/handlers/updates_channel.py": "credential: X-Local-Secret; a remote limit",
    "dashboard/handlers/updates_step_up.py": "rewrite, and it reads the mark",
    "dashboard/tailnet.py": "rewrite: a forwarded tailnet peer needs a loopback peer",
    "dashboard/kiro_relay/ingress.py": "the layer refuses a relay handover on the port",
}


def test_every_raw_loopback_site_is_decided_for_the_trusted_front() -> None:
    assert set(RAW_SITE_DECISIONS) == set(RAW_LOOPBACK_SITES)


# ── beside the gateway's other listeners and names ───────────────────────────

FRONT = "https://front.example.test"


def _front_environ(**more: str) -> dict[str, str]:
    return {ENV_MODE: "signed", ENV_PORT: "8444", **more}


@pytest.mark.asyncio
async def test_the_first_stage_answers_nothing_that_arrived_on_another_port(
    tmp_path, monkeypatch
) -> None:
    """A staged start serves this port on the first stage's runner. A request there is
    the whole application's, whatever ``Host`` it names."""
    import asyncio

    from first_stage_helpers import opened

    from kiro_crew.testing.wait import async_wait_until

    async with opened(tmp_path, monkeypatch) as at:
        assert (await at.ask("/api/health")).status == 200
        other = socket.socket()
        other.bind(("127.0.0.1", 0))
        await web.SockSite(at.stage.runner, other).start()
        moved = at.stage.runner._moved
        before = len(moved._waiters)
        reader, writer = await asyncio.open_connection("127.0.0.1", other.getsockname()[1])
        answer = asyncio.ensure_future(reader.read())
        try:
            asked = f"GET /api/health HTTP/1.1\r\nHost: localhost:{at.stage.served_port}\r\n"
            writer.write((asked + "Connection: close\r\n\r\n").encode())
            await writer.drain()
            await async_wait_until(lambda: answer.done() or len(moved._waiters) > before)
            assert not answer.done(), answer.result()[:80]
        finally:
            answer.cancel()
            writer.close()


def test_a_pod_link_origin_is_not_trusted_on_the_port(monkeypatch) -> None:
    from kiro_crew.dashboard import urls

    monkeypatch.setenv("KIROCREW_POD", "1")
    tag = urls.pod_link_origin(5476, "a1b2c3d4e5f6")
    for mark, trusted in ((False, True), (True, False)):
        request = _marked(mark=mark, headers={"Host": "localhost", "Origin": tag})
        request.app["allowed_origins"] = {"http://localhost:5476"}
        request.app["port"] = 5476
        assert check_origin(request, require=True) is trusted, mark


def test_a_front_origin_the_policy_refuses_stays_this_dashboard_to_the_managed_browser(
    monkeypatch,
) -> None:
    monkeypatch.setattr("kiro_crew.dashboard.urls.origin_permitted", lambda *a, **k: False)
    settings = load_settings(_front_environ(**{trusted_front.ENV_ORIGINS: FRONT}))
    request = _marked(headers={"Host": "front.example.test", "Origin": FRONT})
    request.app[trusted_front.TRUSTED_FRONT_APP_KEY] = GateRef(settings=settings)
    request.app["allowed_origins"] = set()
    # Not trusted for a request, and still a name of this dashboard.
    assert check_origin(request, require=True) is False
    assert origin.trusted_front_origins(request.app) == {FRONT}


def test_a_policy_refresh_withdraws_a_front_origin_it_now_refuses(monkeypatch) -> None:
    permitted = {FRONT, "https://other.example.test"}

    def _permitted(asked, **_how) -> bool:
        return asked in permitted

    monkeypatch.setattr("kiro_crew.dashboard.urls.origin_permitted", _permitted)
    monkeypatch.setattr(origin, "origin_permitted", _permitted)
    listed = f"{FRONT},https://other.example.test"
    settings = load_settings(_front_environ(**{trusted_front.ENV_ORIGINS: listed}))
    request = _marked(headers={"Host": "front.example.test", "Origin": FRONT})
    request.app[trusted_front.TRUSTED_FRONT_APP_KEY] = ref = GateRef(settings=settings)
    request.app["allowed_origins"] = set()
    assert check_origin(request, require=True) is True
    permitted.discard(FRONT)
    loop = SimpleNamespace(call_soon_threadsafe=lambda change: change())
    origin.withdraw_trusted_front_origins(request.app, loop)
    assert check_origin(request, require=True) is False
    assert ref.settings.origins == {"https://other.example.test"}
    assert origin.trusted_front_origins(request.app) == {FRONT, "https://other.example.test"}
    # With the feature off there is nothing to ask and nothing to load.
    origin.withdraw_trusted_front_origins(web.Application(), loop)


@pytest.mark.parametrize(
    "listed", ["http://notes.apps.localhost:9000", "http://Notes.Apps.Localhost.:9000"]
)
def test_a_front_origin_that_names_an_app_web_origin_stops_the_start(listed, monkeypatch) -> None:
    monkeypatch.setattr("kiro_crew.dashboard.urls.origin_permitted", lambda *a, **k: True)
    with pytest.raises(TrustedFrontError, match=trusted_front.ENV_ORIGINS):
        load_settings(_front_environ(**{trusted_front.ENV_ORIGINS: listed}))


@pytest.mark.asyncio
async def test_the_gateway_start_reads_the_settings_off_the_event_loop(
    tmp_path, monkeypatch
) -> None:
    import threading

    import test_dashboard_server_startup_coverage as harness

    _environment(monkeypatch, {ENV_MODE: "signed", ENV_PORT: "18444"})
    monkeypatch.setattr(trusted_front, "start", AsyncMock(return_value=[]))
    threads = []
    real = trusted_front.load_settings

    def _read(environ):
        threads.append(threading.current_thread())
        return real(environ)

    monkeypatch.setattr(trusted_front, "load_settings", _read)
    async with harness._dashboard(tmp_path, monkeypatch):
        assert threads and threading.main_thread() not in threads


def _relay_viewer_origins() -> list[str]:
    from kiro_crew.relay_viewer import browser_origin as relay

    session = sorted(relay._SID_CHARS)[0] * relay._SID_LENGTH
    return [
        f"http://{relay.RELAY_ORIGIN_PREFIX}{session}{relay.RELAY_ORIGIN_SUFFIX}:5476",
        f"http://{relay.RELAY_ORIGIN_PREFIX}dashboard{relay.RELAY_ORIGIN_SUFFIX}",
    ]


@pytest.mark.parametrize("listed", _relay_viewer_origins(), ids=["a session", "no session"])
def test_a_front_origin_that_names_a_relay_viewer_origin_stops_the_start(
    listed, monkeypatch
) -> None:
    """The relay viewer answers such a ``Host`` before this port's admission does."""
    monkeypatch.setattr("kiro_crew.dashboard.urls.origin_permitted", lambda *a, **k: True)
    with pytest.raises(TrustedFrontError, match=trusted_front.ENV_ORIGINS):
        load_settings(_front_environ(**{trusted_front.ENV_ORIGINS: listed}))


# ── the port's listeners are kept up on Windows ──────────────────────────────


@pytest.mark.asyncio
async def test_the_gateway_start_hands_the_ports_listeners_to_their_guards(
    tmp_path, monkeypatch
) -> None:
    import test_dashboard_server_startup_coverage as harness

    _environment(monkeypatch, {ENV_MODE: "signed", ENV_PORT: "18444"})
    sites = [object(), object()]
    monkeypatch.setattr(trusted_front, "start", AsyncMock(return_value=sites))
    armed: list = []
    monkeypatch.setattr(
        trusted_front, "arm_listener_guards", lambda _runner, given, ref: armed.append((given, ref))
    )
    async with harness._dashboard(tmp_path, monkeypatch):
        assert len(armed) == 1 and armed[0][0] is sites
        assert isinstance(armed[0][1], trusted_front.GateRef)


class _Guard:
    """What the port asks of a listener guard, recorded."""

    def __init__(
        self, _runner, site, _stop, *, bind_factory, probe, on_listener_restored, on_give_up
    ):
        self.site, self.probe = site, probe
        self.restored, self.give_up = on_listener_restored, on_give_up
        self.armed = self.retired = False
        self.open = not getattr(site, "closed_early", False)

    def arm(self) -> None:
        self.armed = True

    def retire(self) -> None:
        self.retired = True

    def listener_open(self) -> bool:
        return self.open


def _listening() -> SimpleNamespace:
    return SimpleNamespace(_server=SimpleNamespace(sockets=[object()]))


@pytest.mark.asyncio
async def test_on_windows_each_listener_of_the_port_gets_a_guard(monkeypatch) -> None:
    """The recovery from a failed accept itself is the guard's own, and runs on
    Windows alone."""
    from kiro_crew.testing.wait import async_wait_until

    released: list = []
    monkeypatch.setattr(server, "ListenerGuard", _Guard)
    monkeypatch.setattr(server, "release_site", released.append)
    monkeypatch.setattr(trusted_front, "platform_compat", SimpleNamespace(IS_WINDOWS=True))
    first, second = _listening(), _listening()
    ref = trusted_front.GateRef()
    trusted_front.arm_listener_guards(object(), [first, SimpleNamespace(_server=None), second], ref)
    assert [guard.site for guard in ref.guards] == [first, second]
    assert all(guard.armed for guard in ref.guards)
    # A guard sends no request, which would need a credential.
    probe = ref.guards[0].probe
    assert await probe("127.0.0.1", 18444, timeout=1.0) is True  # flake-ok: nothing waits
    assert not trusted_front.listener_closed(ref)
    ref.guards[1].open = False
    assert trusted_front.listener_closed(ref)
    # A guard that cannot rebind closes both listeners, once.
    ref.guards[0].give_up("cannot rebind")
    await async_wait_until(lambda: bool(ref.closed))
    assert ref.closed == "cannot rebind" and released == [first, second]
    assert all(guard.retired for guard in ref.guards)
    ref.guards[1].give_up("once more")
    # A rebind that was under way lands after the close, and is closed too.
    ref.guards[1].restored()
    await async_wait_until(lambda: len(released) == 4)
    assert released == [first, second, first, second] and ref.closed == "cannot rebind"


@pytest.mark.asyncio
async def test_a_listener_closed_before_its_guard_was_armed_closes_the_port(monkeypatch) -> None:
    """Such a guard has no name to rebind. The gateway keeps serving its own port."""
    released: list = []
    monkeypatch.setattr(server, "ListenerGuard", _Guard)
    monkeypatch.setattr(server, "release_site", released.append)
    monkeypatch.setattr(trusted_front, "platform_compat", SimpleNamespace(IS_WINDOWS=True))
    first, early = _listening(), _listening()
    early.closed_early = True
    ref = trusted_front.GateRef()
    trusted_front.arm_listener_guards(object(), [first, early], ref)
    assert ref.closed and released == [first, early]
    assert all(guard.retired for guard in ref.guards)


def test_off_windows_the_port_arms_no_guard(monkeypatch) -> None:
    monkeypatch.setattr(server, "ListenerGuard", _Guard)
    monkeypatch.setattr(trusted_front, "platform_compat", SimpleNamespace(IS_WINDOWS=False))
    ref = trusted_front.GateRef()
    trusted_front.arm_listener_guards(object(), [_listening()], ref)
    assert ref.guards == [] and not trusted_front.listener_closed(ref)


@pytest.mark.asyncio
async def test_the_ports_guards_are_stopped_between_the_secondary_and_the_entry_guards() -> None:
    """The reverse of the order they were armed in."""
    stopped: list[str] = []

    def _named(name: str) -> SimpleNamespace:
        return SimpleNamespace(stop=lambda: stopped.append(name))

    app = web.Application()
    ref = app[trusted_front.TRUSTED_FRONT_APP_KEY] = trusted_front.GateRef()
    ref.guards.extend([_named("front 1"), _named("front 2")])
    state = SimpleNamespace(
        _listener_guard=_named("primary"),
        _entry_listener_guards=[_named("entry 1"), _named("entry 2")],
        _secondary_listener_guard=_named("secondary"),
    )
    server._register_listener_guard_shutdown(app, state)
    await app.on_cleanup[-1](app)
    assert stopped == ["secondary", "front 2", "front 1", "entry 2", "entry 1", "primary"]


@pytest.mark.asyncio
async def test_a_refusal_on_the_port_writes_its_audit_row_off_the_event_loop(
    fronted, monkeypatch
) -> None:
    import threading

    rows = []

    class _Log:
        def log_api_access(self, **row) -> None:
            rows.append((threading.current_thread(), row["error"]))

        def __getattr__(self, name):
            return lambda *args, **kwargs: None

    monkeypatch.setattr("kiro_crew.sel.sel", _Log)
    resp = await fronted.send(PROBE, front=True, headers={"Host": "crew.example.com"})
    assert resp.status == 403
    assert [code for _thread, code in rows] == ["trusted_front_host"]
    assert rows[0][0] is not threading.main_thread()


def test_the_peer_the_layer_sets_is_no_address() -> None:
    assert origin.is_loopback(trusted_front.TRUSTED_FRONT_REMOTE) is False
    request = _marked(remote=trusted_front.TRUSTED_FRONT_REMOTE)
    # origin.py: no Origin header and no Host header are trusted from loopback only.
    request.app["allowed_origins"] = {"http://localhost:5476"}
    assert check_origin(request, require=True) is False
    hostless = _marked(remote=trusted_front.TRUSTED_FRONT_REMOTE, headers={"X-Any": "1"})
    hostless.app["allowed_origins"] = {"http://localhost:5476"}
    assert "Host" not in hostless.headers and check_host(hostless) is False
    # shared_crew/identity.py: never the local operator.
    principal = derive_principal(
        internal=False,
        app="",
        token_subject=OWNER,
        serve_peer=None,
        direct_peer=None,
        remote=trusted_front.TRUSTED_FRONT_REMOTE,
        forwarded=True,
    )
    assert principal.is_unknown


def test_a_request_on_the_port_names_no_forwarded_tailnet_peer() -> None:
    trust = TailnetTrust(
        trust_identity=True, allowed_logins=("alice@example.com",), pin_scope="login"
    )
    double = SimpleNamespace(
        remote=trusted_front.TRUSTED_FRONT_REMOTE,
        headers=CIMultiDict({"X-Forwarded-For": "100.64.0.11"}),
        get=lambda key, default=None: default,
    )
    assert tailnet._forwarded_peer_candidate(double, trust) is None
    assert tailnet.is_forwarded_tailnet_request(double, trust) is False


# ── what the layer refuses ───────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("name", LOCAL_CREDENTIAL_HEADERS)
@pytest.mark.parametrize("path", [PROBE, STRICT, "/api/token/local"])
async def test_a_local_credential_header_is_refused_on_the_port(fronted, name, path) -> None:
    resp = await fronted.send(path, front=True, headers={name: INTERNAL_SECRET})
    assert await refusal(resp) == (403, "trusted_front_local_only")
    assert fronted.seen == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "code"),
    [
        (STRICT, "trusted_front_local_only"),
        (f"{STRICT}/child", "trusted_front_local_only"),
        ("/api/instances", "instances_disabled"),
        ("/api/instances/one", "instances_disabled"),
        ("/api/token/local", "trusted_front_local_credential"),
        ("/api/auth/refresh", "trusted_front_local_credential"),
        ("/api/secrets", "trusted_front_local_credential"),
        ("/api/shutdown", "trusted_front_shutdown_refused"),
        ("/api/probe//x", "trusted_front_path_noncanonical"),
        ("/api/%2e%2e/probe", "trusted_front_path_noncanonical"),
        ("/api/pro%2562e", "trusted_front_path_noncanonical"),
    ],
)
async def test_a_route_no_remote_caller_reaches_is_refused_on_the_port(fronted, path, code) -> None:
    resp = await fronted.send(path, front=True, method="POST", encoded=True)
    assert await refusal(resp) == (403, code)
    assert "relay" not in (await resp.json())["error"].lower()
    assert fronted.seen == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "host",
    [
        "notes.apps.localhost",
        "kcr-abc.localhost",
        "crew.example.com",
        "127.0.0.2",
        "10.1.2.3:8444",
        "[::2]",
        "localhost..",
        "127.0.0.1:8444:1",
    ],
)
async def test_a_host_that_does_not_name_the_address_of_the_port_is_refused(fronted, host) -> None:
    resp = await fronted.send(PROBE, front=True, headers={"Host": host})
    assert await refusal(resp) == (403, "trusted_front_host")
    assert fronted.seen == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "host", ["127.0.0.1", "127.0.0.1:1", "localhost", "LOCALHOST:8444", "localhost."]
)
async def test_a_host_that_names_the_address_of_the_port_passes_the_layer(fronted, host) -> None:
    resp = await fronted.send(PROBE, front=True, headers={"Host": host})
    assert await refusal(resp) == REFUSED
    assert [seen["marked"] for seen in fronted.seen] == [True]


class _AuditLog:
    """Stands in for the security event log: every call any caller makes on it."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple, dict]] = []

    def __getattr__(self, name: str):
        return lambda *args, **kwargs: self.calls.append((name, args, kwargs))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("prefix", "host"),
    [
        ("/instance-pane/", "crew.example.com"),
        ("/instance-doc/", "crew.example.com"),
        ("/instance-pane/", "127.0.0.1"),
        ("/instance-doc/", "127.0.0.1"),
    ],
)
async def test_a_refusal_on_the_port_keeps_a_path_capability_out_of_the_audit_row(
    fronted, monkeypatch, prefix, host
) -> None:
    log = _AuditLog()
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: log)
    capability = "cap-0123456789abcdef0123456789abcdef"
    resp = await fronted.send(f"{prefix}{capability}/page", front=True, headers={"Host": host})
    assert resp.status == 403
    assert capability not in repr(log.calls)
    if host == "crew.example.com":
        # The layer's own refusal: its row names the path with the capability masked.
        rows = [kwargs for name, _args, kwargs in log.calls if name == "log_api_access"]
        assert [row["resources"] for row in rows] == [f"{prefix}<pane-capability>/page"]
        assert rows[0]["error"] == "trusted_front_host"


# ── nobody is admitted ───────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_no_crew_credential_opens_the_port(fronted) -> None:
    """Each of these is served on the gateway's own port and refused on this one."""
    session = _session_token(OWNER)
    carried = [
        {},
        _cookie(fronted.front_port),
        _cookie(fronted.client.port),
        {"Authorization": f"Bearer {session}"},
        {"X-Forwarded-User": OWNER},
    ]
    for headers in carried:
        for path in (PROBE, "/api/health", "/"):
            resp = await fronted.send(path, front=True, headers=headers)
            assert await refusal(resp) == REFUSED, (headers, path)
            assert "Set-Cookie" not in resp.headers and "X-Auth-Required" not in resp.headers
    resp = await fronted.send(f"{PROBE}?token={session}", front=True)
    assert await refusal(resp) == REFUSED
    served = await fronted.send(PROBE, front=False, headers=_cookie(fronted.client.port))
    assert served.status == 200


def _frame_ancestors(resp) -> str:
    policy = resp.headers["Content-Security-Policy"]
    return next(part.strip() for part in policy.split(";") if "frame-ancestors" in part)


@pytest.mark.asyncio
@pytest.mark.parametrize("carrier", ["query", "cookie"])
async def test_a_crew_token_on_the_port_names_no_page_that_may_frame_the_answer(
    verifier, carrier
) -> None:
    """The header policy reads the parent port a Crew token names; not on this port."""
    token = _session_token(OWNER, extra={"embed_parent_port": "4321"})
    async for fronted in serve(SIGNED, policy=True):
        for front in (True, False):
            port = fronted.front_port if front else fronted.client.port
            path = f"{PROBE}?token={token}" if carrier == "query" else PROBE
            headers = {"Cookie": f"mc_token_{port}={token}"} if carrier == "cookie" else {}
            resp = await fronted.send(path, front=front, headers=headers)
            if front:
                assert await refusal(resp) == REFUSED
                assert _frame_ancestors(resp) == "frame-ancestors 'self'"
            else:
                assert "http://127.0.0.1:4321" in _frame_ancestors(resp)


@pytest.mark.asyncio
async def test_a_page_load_on_the_port_is_refused_and_never_redirected(verifier) -> None:
    """The canonical-host redirect of the gateway's own port would send the browser,
    before any refusal, to a name this port's listener may not hold alone."""
    page = {"Sec-Fetch-Dest": "document", "Host": "127.0.0.1"}
    async for served in serve(SIGNED, barriers=True):
        own = await served.send(PROBE, front=False, headers=page)
        assert own.status == 302
        front = await served.send(PROBE, front=True, headers=page)
        assert await refusal(front) == REFUSED
        assert "Location" not in front.headers


@pytest.mark.asyncio
async def test_token_auth_refuses_by_the_socket_when_the_layer_is_absent() -> None:
    """A chain built without the layer still reads no Crew credential on the port."""
    from kiro_crew.dashboard.token_auth import token_auth_middleware

    ref = GateRef(gate=TrustedFrontGate(port=8444))
    auth = token_auth_middleware(trusted_front=ref)
    request = _on_socket(("127.0.0.1", 8444))
    handler = MagicMock()
    resp = await auth(request, handler)
    assert (resp.status, json.loads(resp.body)["code"]) == REFUSED
    handler.assert_not_called()
