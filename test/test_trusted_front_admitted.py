"""The trusted-front port: who it admits, and as whom.

``dashboard/trusted_front``. The ``fronted`` fixture is a gateway on two loopback ports
(``trusted_front_helpers.serve``) whose trusted-front port has a configured owner
subject and front origin, and whose front verifier is a test double; ``barriered``
adds the host canonicalization, the ``Host`` barrier and the CSRF barrier.
"""

from __future__ import annotations

import ast
import json
import logging
from pathlib import Path
from types import SimpleNamespace

import aiohttp
import pytest
import pytest_asyncio
import test_crew_api_app_credential as kit
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from token_auth_helpers import _session_token, clear_nonces  # noqa: F401 -- autouse fixture
from trusted_front_helpers import (
    OWNER,
    PASS_HEADER,
    PROBE,
    REFUSED,
    SOCKET,
    SUBJECT,
    FakeVerifier,
    front_pass,
    install_verifier,
    refusal,
    serve,
)

from kiro_crew.dashboard import server, token_auth, trusted_front
from kiro_crew.dashboard.handlers._shared_access import _caller_bounds
from kiro_crew.dashboard.origin import TRUSTED_FRONT_REQUEST_KEY
from kiro_crew.dashboard.server_runtime.security_middleware import audit_actor
from kiro_crew.dashboard.trusted_front import (
    ENV_MODE,
    ENV_ORIGINS,
    ENV_OWNER_SUBJECT,
    ENV_PORT,
    Settings,
    TrustedFrontError,
    load_settings,
)
from kiro_crew.shared_crew import identity
from kiro_crew.shared_crew.contracts import Provenance
from kiro_crew.shared_crew.crew_mode import viewer_via

FRONT_ORIGIN = "https://front.example.test"
SIGNED = Settings(
    mode="signed", port=8444, owner_subject=SUBJECT, origins=frozenset({FRONT_ORIGIN})
)
#: The front's credential for the owner.
NAMED = front_pass()
#: The port with no front origin configured.
NO_ORIGINS = Settings(mode="signed", port=8444, owner_subject=SUBJECT)
#: A front on this machine's port 9000, its host in spellings the gate reads as
#: loopback; the last two are the unspecified address, which reaches this machine.
LOOPBACK_FRONTS = (
    "http://localhost:9000",
    "http://kirocrew.localhost:9000",
    "http://localhost.:9000",
    "http://127.0.0.2:9000",
    "http://[::ffff:127.0.0.1]:9000",
    "http://0.0.0.0:9000",
    "http://[::]:9000",
)

# The fixtures of the app credential tests, registered here under their own names.
audit, clock, store = kit.audit, kit.clock, kit.store


class _Rows:
    """Every security event log row written while a test runs."""

    def __init__(self) -> None:
        self.rows: list[dict] = []

    def log_api_access(self, **row) -> None:
        self.rows.append(row)

    def __getattr__(self, name):
        return lambda *args, **kwargs: None


@pytest.fixture
def rows(monkeypatch) -> _Rows:
    recorder = _Rows()
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: recorder)
    # Through the facade, which reaches every module that holds the name.
    monkeypatch.setattr(token_auth, "_sel_fn", lambda: recorder)
    return recorder


@pytest.fixture
def verifier(monkeypatch) -> FakeVerifier:
    """The verifier the edition composes, read through ``current_context()``."""
    return install_verifier(monkeypatch)


@pytest_asyncio.fixture
async def fronted(rows, verifier):
    async for served in serve(SIGNED):
        yield served


@pytest_asyncio.fixture
async def barriered(rows, verifier):
    async for served in serve(SIGNED, barriers=True):
        yield served


# ── the start ────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_start_never_names_the_owner_subject_in_the_log(monkeypatch, caplog) -> None:
    runner = web.AppRunner(web.Application())
    await runner.setup()
    sock = server._bind_once("127.0.0.1", 0)
    monkeypatch.setattr(server, "_bind_once", lambda host, port: sock)
    settings = Settings(
        mode="signed", port=sock.getsockname()[1], bind="127.0.0.1", owner_subject=SUBJECT
    )
    try:
        with caplog.at_level(logging.INFO, logger="kiro_crew.dashboard.trusted_front"):
            await trusted_front.start(trusted_front.GateRef(), runner, settings, {})
    finally:
        await runner.cleanup()
    said = [r for r in caplog.records if r.name == "kiro_crew.dashboard.trusted_front"]
    assert [r.levelno for r in said] == [logging.INFO]
    assert SUBJECT not in caplog.text


# ── the settings ─────────────────────────────────────────────────────────────


def _environ(**extra: str) -> dict[str, str]:
    return {ENV_MODE: "signed", ENV_PORT: "8444", **extra}


def test_the_owner_subject_is_kept_exactly_as_written() -> None:
    settings = load_settings(_environ(**{ENV_OWNER_SUBJECT: " Front-Subject "}))
    assert settings.owner_subject == " Front-Subject "


def test_no_owner_subject_is_named_in_the_log(caplog) -> None:
    with caplog.at_level("WARNING", logger="kiro_crew.dashboard.trusted_front"):
        assert load_settings(_environ()).owner_subject == ""
    assert ENV_OWNER_SUBJECT in caplog.text


def test_the_front_origins_are_read_and_normalized(monkeypatch) -> None:
    monkeypatch.setattr("kiro_crew.dashboard.urls.origin_permitted", lambda *a, **k: True)
    settings = load_settings(
        _environ(**{ENV_ORIGINS: " https://Front.Example.test:443 , http://localhost:3000,"})
    )
    assert settings.origins == frozenset({"https://front.example.test", "http://localhost:3000"})


@pytest.mark.parametrize("value", ["front.example.test", "ftp://front.example.test", "https://"])
def test_a_front_origin_that_is_no_origin_stops_the_start(value, monkeypatch) -> None:
    monkeypatch.setattr("kiro_crew.dashboard.urls.origin_permitted", lambda *a, **k: True)
    with pytest.raises(TrustedFrontError, match=ENV_ORIGINS):
        load_settings(_environ(**{ENV_ORIGINS: value}))


@pytest.mark.parametrize(
    "value",
    [
        "https://front.example.test/crew",
        "https://front.example.test/?next=1",
        "https://front.example.test#top",
        "https://owner@front.example.test",
        "https://front.example.test:0",
        "https://fr\u00f6nt.example.test",
        "https://front.example.test:99999",
        "https://front. example.test",
        "https://front.example.test:",
        "https://front.example.test\\x",
        "https://front.example.test;x",
        "https://%66ront.example.test",
        "https://front.\texample.test",
        "https://front.exa\nmple.test",
    ],
    ids=[
        "path",
        "query",
        "fragment",
        "user",
        "port 0",
        "not ASCII",
        "no such port",
        "a space",
        "no port after the colon",
        "a backslash",
        "a semicolon",
        "an escape",
        "a tab",
        "a line break",
    ],
)
def test_a_front_origin_with_more_than_an_origin_stops_the_start(value, monkeypatch) -> None:
    """The port would otherwise trust something other than what was written: the
    whole origin for a path, the default port for port 0, and a host no browser
    sends in that form."""
    monkeypatch.setattr("kiro_crew.dashboard.urls.origin_permitted", lambda *a, **k: True)
    with pytest.raises(TrustedFrontError, match=ENV_ORIGINS):
        load_settings(_environ(**{ENV_ORIGINS: value}))


def test_a_front_origin_may_end_in_one_slash(monkeypatch) -> None:
    monkeypatch.setattr("kiro_crew.dashboard.urls.origin_permitted", lambda *a, **k: True)
    settings = load_settings(_environ(**{ENV_ORIGINS: "https://front.example.test/"}))
    assert settings.origins == frozenset({"https://front.example.test"})


def test_a_front_origin_the_policy_refuses_is_not_trusted(monkeypatch) -> None:
    asked = []

    def _permitted(origin, *, audit_tool=""):
        asked.append((origin, audit_tool))
        return False

    monkeypatch.setattr("kiro_crew.dashboard.urls.origin_permitted", _permitted)
    settings = load_settings(_environ(**{ENV_ORIGINS: FRONT_ORIGIN}))
    assert settings.origins == frozenset()
    assert asked == [(FRONT_ORIGIN, "trusted_front_origin")]


# ── who is admitted ──────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_owner_the_front_names_is_the_owner_and_never_local(fronted, rows) -> None:
    resp = await fronted.send(PROBE, front=True, headers=NAMED)
    assert resp.status == 200
    assert "Set-Cookie" not in resp.headers
    body = await resp.json()
    assert body["user"] == OWNER and body["app"] == "" and body["auth_token"] == ""
    assert body["internal_auth"] is False
    assert body["direct_local"] is False and body["forwarded"] is True
    assert body["remote"] == trusted_front.TRUSTED_FRONT_REMOTE
    assert body["provenance"] == Provenance.TRUSTED_FRONT.value
    local = identity.local_operator_principal(OWNER)
    assert body["principal"] == local.id
    granted = [r for r in rows.rows if r.get("outcome") == "granted"]
    assert [r["caller"] for r in granted] == ["trusted-front"]


@pytest.mark.asyncio
async def test_the_credential_reaches_no_layer_handler_or_log(fronted, rows) -> None:
    resp = await fronted.send(PROBE, front=True, headers={**NAMED, "X-Other": "kept"})
    body = await resp.json()
    assert PASS_HEADER.lower() not in body["headers"]
    assert "x-other" in body["headers"]
    assert all(PASS_HEADER.lower() not in seen for seen in fronted.headers)
    assert not any(trusted_front._CREDENTIAL_KEY in key for key in body["state"])
    assert SUBJECT not in json.dumps(rows.rows)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "value",
    [
        SUBJECT.upper(),
        f"{SUBJECT}\u00a0",
        f"\u00a0{SUBJECT}",
        SUBJECT[:-1],
        f"{SUBJECT}1",
        SUBJECT.replace("0", "\u0030\u0301", 1),
        SUBJECT.replace("s", "\u0455", 1),
        "",
        OWNER,
    ],
    ids=[
        "case",
        "trailing-nbsp",
        "leading-nbsp",
        "prefix",
        "longer",
        "combining",
        "lookalike",
        "empty",
        "dashboard-subject",
    ],
)
async def test_anything_but_the_exact_owner_subject_is_refused(fronted, rows, value) -> None:
    resp = await fronted.send(PROBE, front=True, headers=front_pass(value))
    assert await refusal(resp) == REFUSED
    assert "Set-Cookie" not in resp.headers and "X-Auth-Required" not in resp.headers
    if value and value != OWNER:
        assert value.strip("\u00a0") not in json.dumps(rows.rows, ensure_ascii=False)


@pytest.mark.asyncio
async def test_an_owner_subject_configured_with_a_space_is_matched_only_with_it(
    rows, verifier
) -> None:
    spaced = Settings(**{**SIGNED.__dict__, "owner_subject": f"{SUBJECT} "})
    async for served in serve(spaced):
        resp = await served.send(PROBE, front=True, headers=NAMED)
        assert await refusal(resp) == REFUSED
        resp = await served.send(PROBE, front=True, headers=front_pass(f"{SUBJECT} "))
        assert resp.status == 200 and (await resp.json())["user"] == OWNER


@pytest.mark.asyncio
async def test_a_request_with_no_credential_is_refused_whoever_it_names(fronted, verifier) -> None:
    for headers in ({}, {"X-Forwarded-User": SUBJECT}, {"X-Forwarded-User": OWNER}):
        resp = await fronted.send(PROBE, front=True, headers=headers)
        assert await refusal(resp) == REFUSED
    assert verifier.seen == []


@pytest.mark.asyncio
async def test_with_no_owner_subject_configured_nobody_is_admitted(rows, verifier) -> None:
    unset = Settings(mode="signed", port=8444)
    async for served in serve(unset):
        for headers in (front_pass(""), {}, NAMED):
            resp = await served.send(PROBE, front=True, headers=headers)
            assert await refusal(resp) == REFUSED


@pytest.mark.asyncio
async def test_a_mode_that_is_not_signed_admits_nobody(rows, verifier) -> None:
    other = Settings(**{**SIGNED.__dict__, "mode": "not-signed"})
    async for served in serve(other):
        assert await refusal(await served.send(PROBE, front=True, headers=NAMED)) == REFUSED
    # The verifier is not asked about a request the port is not open for.
    assert verifier.seen == []


@pytest.mark.asyncio
async def test_no_crew_credential_beside_the_fronts_changes_who_is_admitted(fronted) -> None:
    """The owner's cookie, a query token and a bearer are not read on the port."""
    teammate = _session_token("someone-else")
    carried = {
        **NAMED,
        "Cookie": f"mc_token_{fronted.front_port}={teammate}",
        "Authorization": f"Bearer {teammate}",
    }
    resp = await fronted.send(f"{PROBE}?token={teammate}", front=True, headers=carried)
    body = await resp.json()
    assert resp.status == 200 and body["user"] == OWNER and body["auth_token"] == ""
    assert "Set-Cookie" not in resp.headers
    refused = await fronted.send(PROBE, front=True, headers={"Authorization": f"Bearer {teammate}"})
    assert await refusal(refused) == REFUSED


@pytest.mark.asyncio
@pytest.mark.parametrize("carrier", ["query", "cookie"])
async def test_a_crew_token_beside_the_credential_names_no_page_that_may_frame_the_answer(
    rows, verifier, carrier
) -> None:
    """Through the chain's own header policy: the admitted owner's answer stays ``'self'``."""
    token = _session_token(OWNER, extra={"embed_parent_port": "4321"})
    async for served in serve(SIGNED, policy=True):
        path = f"{PROBE}?token={token}" if carrier == "query" else PROBE
        cookie = {"Cookie": f"mc_token_{served.front_port}={token}"} if carrier == "cookie" else {}
        resp = await served.send(path, front=True, headers={**NAMED, **cookie})
        assert resp.status == 200 and (await resp.json())["user"] == OWNER
        policy = resp.headers["Content-Security-Policy"].split(";")
        ancestors = next(part.strip() for part in policy if "frame-ancestors" in part)
        assert ancestors == "frame-ancestors 'self'"


@pytest.mark.asyncio
async def test_the_credential_on_the_gateway_port_gains_nothing(fronted) -> None:
    resp = await fronted.send(PROBE, front=False, headers=NAMED)
    assert resp.status == 403 and resp.headers.get("X-Auth-Required") == "true"
    cookie = {"Cookie": f"mc_token_{fronted.client.port}={_session_token(OWNER)}"}
    owner = await fronted.send(PROBE, front=False, headers={**NAMED, **cookie})
    body = await owner.json()
    assert body["provenance"] == Provenance.LOCAL_OPERATOR.value
    assert PASS_HEADER.lower() in body["headers"]


@pytest.mark.asyncio
async def test_the_layer_still_refuses_a_local_route_for_the_owner(fronted) -> None:
    for path, code in (
        ("/api/token/local", "trusted_front_local_credential"),
        ("/api/strict", "trusted_front_local_only"),
        ("/api/instances", "instances_disabled"),
        ("/api/shutdown", "trusted_front_shutdown_refused"),
    ):
        resp = await fronted.send(path, front=True, method="POST", headers=NAMED)
        assert await refusal(resp) == (403, code)
    resp = await fronted.send(
        PROBE, front=True, headers={**NAMED, "X-Internal-Secret": "internal-secret-for-tests"}
    )
    assert await refusal(resp) == (403, "trusted_front_local_only")


# ── origin, Host and redirect ────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_post_from_the_front_origin_passes_and_any_other_is_refused(barriered) -> None:
    same = await barriered.send(
        PROBE, front=True, method="POST", headers={**NAMED, "Origin": FRONT_ORIGIN}
    )
    assert same.status == 200
    for origin in ("https://evil.example.test", f"http://127.0.0.1:{barriered.client.port}", ""):
        headers = {**NAMED, **({"Origin": origin} if origin else {})}
        resp = await barriered.send(PROBE, front=True, method="POST", headers=headers)
        assert resp.status == 403 and "CSRF" in await resp.text(), origin


@pytest.mark.asyncio
async def test_a_crew_api_bearer_does_not_skip_the_csrf_check_on_the_port(barriered) -> None:
    """The bearer exception holds only where token auth reads the bearer, not here."""
    bearer = {"Authorization": f"Bearer {_session_token(OWNER)}"}
    resp = await barriered.send(
        "/v1/models", front=True, method="POST", headers={**NAMED, **bearer}
    )
    assert resp.status == 403 and "CSRF" in await resp.text()
    own = await barriered.send("/v1/models", front=False, method="POST", headers=bearer)
    assert "CSRF" not in await own.text()


@pytest.mark.asyncio
async def test_the_front_origin_is_not_trusted_on_the_gateway_port(barriered) -> None:
    assert FRONT_ORIGIN not in barriered.client.app["allowed_origins"]
    cookie = {"Cookie": f"mc_token_{barriered.client.port}={_session_token(OWNER)}"}
    resp = await barriered.send(
        PROBE, front=False, method="POST", headers={**cookie, "Origin": FRONT_ORIGIN}
    )
    assert resp.status == 403 and "CSRF" in await resp.text()


@pytest.mark.asyncio
async def test_a_websocket_opens_from_the_front_origin_only(barriered) -> None:
    url = barriered.url(SOCKET, front=True)
    async with barriered.client.session.ws_connect(
        url, headers={**NAMED, "Origin": FRONT_ORIGIN}
    ) as ws:
        assert (await ws.receive()).data == OWNER
    for origin in ("https://evil.example.test", f"http://localhost:{barriered.client.port}"):
        with pytest.raises(aiohttp.WSServerHandshakeError) as refused:
            await barriered.client.session.ws_connect(url, headers={**NAMED, "Origin": origin})
        assert refused.value.status == 403


def _loopback_pairs(served) -> list[dict[str, str]]:
    """A loopback ``Origin`` that equals ``Host``: same-origin on the gateway's own port."""
    port = served.front_port
    return [
        {"Host": f"127.0.0.1:{port}", "Origin": f"http://127.0.0.1:{port}"},
        {"Host": "localhost:9999", "Origin": "http://localhost:9999"},
    ]


_ORIGIN_SETS = pytest.mark.parametrize(
    "origins", [frozenset(), frozenset({FRONT_ORIGIN})], ids=["none", "one"]
)


def _with_origins(origins: frozenset[str]) -> Settings:
    return Settings(mode="signed", port=8444, owner_subject=SUBJECT, origins=origins)


@pytest.mark.asyncio
@_ORIGIN_SETS
async def test_a_post_from_a_loopback_origin_equal_to_host_is_refused(
    rows, verifier, origins
) -> None:
    """Behind a front ``Host`` is what the front sends, so it proves no same origin."""
    async for served in serve(_with_origins(origins), barriers=True):
        for pair in _loopback_pairs(served):
            resp = await served.send(PROBE, front=True, method="POST", headers={**NAMED, **pair})
            assert resp.status == 403 and "CSRF" in await resp.text(), pair
        port = served.client.port + 1
        own = {"Host": f"127.0.0.1:{port}", "Origin": f"http://127.0.0.1:{port}"}
        cookie = {"Cookie": f"mc_token_{port}={_session_token(OWNER)}"}
        same = await served.send(PROBE, front=False, method="POST", headers={**own, **cookie})
        assert same.status == 200


@pytest.mark.asyncio
async def test_a_loopback_origin_passes_only_when_it_is_a_configured_front_origin(
    rows, verifier
) -> None:
    async for served in serve(_with_origins(frozenset({"http://localhost:9999"})), barriers=True):
        other, listed = _loopback_pairs(served)
        resp = await served.send(PROBE, front=True, method="POST", headers={**NAMED, **listed})
        assert resp.status == 200
        resp = await served.send(PROBE, front=True, method="POST", headers={**NAMED, **other})
        assert resp.status == 403 and "CSRF" in await resp.text()


@pytest.mark.asyncio
@_ORIGIN_SETS
async def test_a_websocket_from_a_loopback_origin_equal_to_host_is_refused(
    rows, verifier, origins
) -> None:
    async for served in serve(_with_origins(origins), barriers=True):
        url = served.url(SOCKET, front=True)
        for pair in _loopback_pairs(served):
            with pytest.raises(aiohttp.WSServerHandshakeError) as refused:
                await served.client.session.ws_connect(url, headers={**NAMED, **pair})
            assert refused.value.status == 403, pair


@pytest.mark.asyncio
@pytest.mark.parametrize("host", ["front.example.test", "FRONT.example.test:443", "127.0.0.1"])
async def test_the_front_origins_host_and_the_port_address_pass_the_host_barrier(
    barriered, host
) -> None:
    resp = await barriered.send(PROBE, front=True, headers={**NAMED, "Host": host})
    assert resp.status == 200


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "host", ["notes.apps.localhost", "kcr-abc.localhost", "other.example.test"]
)
async def test_another_host_is_refused_on_the_port(barriered, host) -> None:
    resp = await barriered.send(PROBE, front=True, headers={**NAMED, "Host": host})
    assert await refusal(resp) == (403, "trusted_front_host")


@pytest.mark.asyncio
async def test_a_page_load_is_not_redirected_to_the_gateways_own_name(barriered) -> None:
    page = {"Sec-Fetch-Dest": "document", "Host": "127.0.0.1"}
    own = await barriered.send(PROBE, front=False, headers=page)
    assert own.status == 302
    front = await barriered.send(PROBE, front=True, headers={**NAMED, **page})
    assert front.status == 200


@pytest.mark.asyncio
async def test_a_forwarded_https_scheme_is_honoured_on_the_port(fronted) -> None:
    resp = await fronted.send(PROBE, front=True, headers={**NAMED, "X-Forwarded-Proto": "https"})
    assert (await resp.json())["https"] is True
    plain = await fronted.send(PROBE, front=True, headers=NAMED)
    assert (await plain.json())["https"] is False


# ── what an admitted request may not do ──────────────────────────────────────


def _marked_owner():
    request = make_mocked_request("GET", PROBE, app=web.Application())
    request[TRUSTED_FRONT_REQUEST_KEY] = True
    request["user"] = OWNER
    request["app"] = ""
    request["auth_token"] = ""
    return request


def test_an_admitted_request_mints_no_bearer_link() -> None:
    assert _caller_bounds(_marked_owner()) == ({"no_refresh": "1"}, 0)


def test_the_audit_label_names_the_gate_and_the_forwarder() -> None:
    assert audit_actor(_marked_owner(), "dashboard_user") == "trusted-front_via_proxy"


def test_the_owner_through_the_front_is_one_person_with_the_owner_at_the_machine() -> None:
    principal = identity.trusted_front_principal(OWNER)
    local = identity.local_operator_principal(OWNER)
    assert principal.id == local.id
    assert principal.provenance is Provenance.TRUSTED_FRONT
    assert identity._people_principal(principal) == local
    assert identity.trusted_front_principal("").is_unknown
    assert viewer_via(principal) == "unknown"


@pytest.mark.asyncio
async def test_the_page_is_told_it_holds_no_token_session(fronted, monkeypatch) -> None:
    from kiro_crew.dashboard.handlers.auth_refresh import api_auth_me

    request = _marked_owner()
    request.app["port"] = 8444
    request.app["state"] = SimpleNamespace(owner_id=OWNER)
    stale = _session_token(OWNER)
    monkeypatch.setattr(type(request), "cookies", {"mc_token_8444": stale, "mc_refresh_8444": "x"})
    body = json.loads((await api_auth_me(request)).body)
    assert body["auth_method"] == "trusted_front"
    assert body["session_exp"] == 0 and body["refresh_exp"] == 0


@pytest.mark.asyncio
async def test_remote_control_is_shown_on_the_port_and_cannot_be_turned_off_there(
    rows, verifier, monkeypatch, tmp_path
) -> None:
    """Turned off through the front, it could only be turned on again at the machine."""
    from kiro_crew.config import live
    from kiro_crew.dashboard.handlers import remote_control as handler

    path = tmp_path / "config.json"
    path.write_text(json.dumps({"tunnel": {"relay_enabled": True}}), encoding="utf-8")
    monkeypatch.setattr("kiro_crew.config.loader.config_path", lambda: path)
    monkeypatch.setattr("kiro_crew.config.loader.config_local_path", lambda: tmp_path / "l.json")
    monkeypatch.setattr(live, "_WATCH", None)

    async def _owner(_request, _op):
        return None

    monkeypatch.setattr(handler, "require_owner_dashboard_request", _owner)
    monkeypatch.setattr(handler, "sel", lambda: rows)
    route = "/api/remote-control"
    served_routes = [
        ("GET", route, handler.api_remote_control_get),
        ("PUT", route, handler.api_remote_control_put),
    ]
    off = {"enabled": False}
    async for served in serve(SIGNED, routes=served_routes):
        shown = await (await served.send(route, front=True, headers=NAMED)).json()
        assert shown["requested"] is True and shown["relayed"] is True
        resp = await served.send(route, front=True, method="PUT", headers=NAMED, json=off)
        assert await refusal(resp) == (403, "relay_remote_control_refused")
        assert json.loads(path.read_text(encoding="utf-8"))["tunnel"]["relay_enabled"] is True
        denied = [row for row in rows.rows if row.get("operation") == handler._OPERATION]
        assert [(row["outcome"], row["resources"]) for row in denied] == [
            ("denied", "enabled=false reason=trusted-front")
        ]
        # The same owner at the machine can turn it off.
        cookie = {"Cookie": f"mc_token_{served.client.port}={_session_token(OWNER)}"}
        assert (await served.send(route, front=False, headers=cookie)).status == 200
        own = await served.send(route, front=False, method="PUT", headers=cookie, json=off)
        assert own.status == 200
        assert json.loads(path.read_text(encoding="utf-8"))["tunnel"]["relay_enabled"] is False


# ── no Crew credential is issued, read or revoked ────────────────────────────


@pytest.mark.asyncio
async def test_no_entry_grant_is_made_on_the_port(rows, verifier, store, monkeypatch) -> None:
    """Its client secret is honoured on the entry port long after the front session."""
    from kiro_crew.dashboard import crew_api_entry_grants
    from kiro_crew.dashboard import local_authorization_entry as entry

    monkeypatch.setattr(entry, "sel", lambda: rows)
    monkeypatch.setattr(crew_api_entry_grants, "sel", lambda: rows)
    grants = "/v1/crew/owner/grants"
    wanted = {"kind": "entry", "client_name": "Ticket desk", "scopes": ["responses:write"]}
    route = ("POST", grants, crew_api_entry_grants.create_entry_grant)
    async for served in serve(SIGNED, routes=[route]):
        resp = await served.send(grants, front=True, method="POST", headers=NAMED, json=wanted)
        assert "client_secret" not in await resp.text()
        assert await refusal(resp) == (403, "trusted_front_local_credential")
        cookie = {"Cookie": f"mc_token_{served.client.port}={_session_token(OWNER)}"}
        own = await served.send(grants, front=False, method="POST", headers=cookie, json=wanted)
        assert own.status == 201 and "client_secret" in await own.json()


@pytest.mark.asyncio
async def test_no_remote_grant_is_renewed_on_the_port(rows, verifier, store, monkeypatch) -> None:
    """A renewal answers the grant's new secret, and is made at the machine alone."""
    from kiro_crew import member_memory_auth
    from kiro_crew.dashboard import crew_api_entry_grants
    from kiro_crew.dashboard import local_authorization as la
    from kiro_crew.dashboard import local_authorization_entry as entry
    from kiro_crew.dashboard.crew_api_owner_remote import SCOPES

    monkeypatch.setattr(entry, "sel", lambda: rows)
    monkeypatch.setattr(crew_api_entry_grants, "sel", lambda: rows)
    # The caller's process passes for both calls, so only the port tells them apart.
    monkeypatch.setattr(member_memory_auth, "called_by_the_owners_own_process", lambda _: True)
    terms = entry.EntryTerms("Laptop", [SCOPES[0]], [], {}, None, 30, la.KIND_OWNER_REMOTE)
    view, _client_id, _secret = entry.create(store, terms, caller=OWNER)
    renew = f"/v1/crew/owner/grants/{view['grant_id']}/renew"
    route = ("POST", "/v1/crew/owner/grants/{grant_id}/renew", crew_api_entry_grants.renew_grant)
    async for served in serve(SIGNED, routes=[route]):
        resp = await served.send(renew, front=True, method="POST", headers=NAMED, json={})
        assert "client_secret" not in await resp.text()
        assert await refusal(resp) == (403, "owner_only")
        denied = [row for row in rows.rows if row.get("operation") == "crew_api.grants.renew"]
        assert [(row["outcome"], row["error"]) for row in denied] == [
            ("denied", "not-direct-local")
        ]
        # The same owner at the machine is answered the new secret.
        cookie = {"Cookie": f"mc_token_{served.client.port}={_session_token(OWNER)}"}
        own = await served.send(renew, front=False, method="POST", headers=cookie, json={})
        assert own.status == 200 and "client_secret" in await own.json()


@pytest.mark.asyncio
async def test_a_logout_on_the_port_reads_and_ends_no_crew_session(rows, verifier) -> None:
    from kiro_crew.dashboard.handlers.auth_refresh import api_auth_logout

    logout = "/api/auth/logout"
    session = _session_token(OWNER)
    async for served in serve(SIGNED, routes=[("POST", logout, api_auth_logout)]):
        carried = {**NAMED, "Cookie": f"mc_token_{served.front_port}={session}"}
        resp = await served.send(logout, front=True, method="POST", headers=carried)
        assert "Set-Cookie" not in resp.headers
        assert await refusal(resp) == (403, "trusted_front_local_credential")
        own = {"Cookie": f"mc_token_{served.client.port}={session}"}
        assert (await served.send(PROBE, front=False, headers=own)).status == 200


@pytest.mark.asyncio
async def test_no_hidden_value_is_revealed_on_the_port(rows, verifier, monkeypatch) -> None:
    """The reveal answers a stored credential in plain text, as the secrets vault does."""
    from kiro_crew.dashboard.handlers import redacted_reveal
    from kiro_crew.dashboard.kiro_relay.caller import (
        RELAY_CALLER_KEY,
        RelayCaller,
        RelayCallerKind,
    )

    monkeypatch.setattr(redacted_reveal, "_audit", lambda **row: True)
    reveal = "/api/security/redacted-value"
    asked = {"slot": "chat-1", "id": "not-a-handle"}
    route = ("POST", reveal, redacted_reveal.api_owner_value_reveal)
    async for served in serve(SIGNED, routes=[route]):
        resp = await served.send(reveal, front=True, method="POST", headers=NAMED, json=asked)
        assert await refusal(resp) == (403, "trusted_front_local_credential")
        # The owner at the machine still reaches the handler, which reads the body.
        cookie = {"Cookie": f"mc_token_{served.client.port}={_session_token(OWNER)}"}
        own = await served.send(reveal, front=False, method="POST", headers=cookie, json=asked)
        assert await refusal(own) == (400, "invalid_body")
    # The relayed owner is decided by the handler alone, which this port's rule
    # does not touch.
    relayed = _marked_owner()
    del relayed[TRUSTED_FRONT_REQUEST_KEY]
    relayed["is_dashboard_user"] = True
    relayed.app["state"] = SimpleNamespace(owner_id=OWNER)
    relayed[RELAY_CALLER_KEY] = RelayCaller(kiro_user_id="u-0001", kind=RelayCallerKind.OWNER)
    assert redacted_reveal._refusal(relayed) == ""


# ── the front origins are this dashboard, on every listener ──────────────────


def _front_app(settings: Settings = SIGNED) -> web.Application:
    app = web.Application()
    app["allowed_origins"] = {"http://127.0.0.1:5476"}
    app[trusted_front.TRUSTED_FRONT_APP_KEY] = trusted_front.GateRef(settings=settings)
    return app


def test_the_managed_browser_refuses_a_front_origin_as_this_dashboard() -> None:
    """Asked on any listener: the gate holds every origin the gateway is served on."""
    from kiro_crew.dashboard.handlers import browser_ops

    page = f"{FRONT_ORIGIN}/chat"
    own = browser_ops._own_origins(make_mocked_request("GET", PROBE, app=_front_app()))
    assert set(own) == {"http://127.0.0.1:5476", FRONT_ORIGIN}
    assert browser_ops.committed_url_allowed(page, own) is False
    assert browser_ops.committed_url_allowed("https://other.example.test/chat", own) is True
    # With no front configured the same address is any public site.
    plain = web.Application()
    plain["allowed_origins"] = {"http://127.0.0.1:5476"}
    without = browser_ops._own_origins(make_mocked_request("GET", PROBE, app=plain))
    assert set(without) == {"http://127.0.0.1:5476"}
    assert browser_ops.committed_url_allowed(page, without) is True
    # A caller with no app, an app's in-gateway code, has no origins of its own.
    assert browser_ops._own_origins(object()) == ()


def test_an_app_inside_the_gateway_is_held_to_the_front_origins(monkeypatch) -> None:
    from kiro_crew.browser_harness import url_gate
    from kiro_crew.dashboard.handlers import browser_ops

    caller = browser_ops.GatewayCaller("app:notes", http_app=_front_app())
    own = browser_ops._own_origins(caller)
    # The front origins, and none of the gateway's other origins.
    assert set(own) == {FRONT_ORIGIN}
    assert all(isinstance(origin, url_gate.NeverLocal) for origin in own)
    assert browser_ops.committed_url_allowed(f"{FRONT_ORIGIN}/chat", own) is False
    assert browser_ops.committed_url_allowed("https://other.example.test/chat", own) is True
    # A caller that names no Application, or one with the feature off, has none.
    assert browser_ops._own_origins(browser_ops.GatewayCaller("gateway")) == ()
    plain = browser_ops.GatewayCaller("app:notes", http_app=web.Application())
    assert browser_ops._own_origins(plain) == ()
    # A front on loopback that is also a listed preview is refused for an app too.
    listed = frozenset({"127.0.0.1:9000", "localhost:9000", "localhost:5173"})
    monkeypatch.setattr(browser_ops, "_local_origins_and_port", lambda: (listed, 5476))
    for front in LOOPBACK_FRONTS:
        local = Settings(
            mode="signed", port=8444, owner_subject=SUBJECT, origins=frozenset({front})
        )
        inside = browser_ops._own_origins(
            browser_ops.GatewayCaller("app:notes", http_app=_front_app(local))
        )
        for page in ("http://127.0.0.1:9000/", "http://localhost:9000/"):
            assert browser_ops.committed_url_allowed(page, inside) is False, (front, page)
        assert browser_ops.committed_url_allowed("http://localhost:5173/", inside) is True


@pytest.mark.parametrize("front", LOOPBACK_FRONTS)
def test_a_listed_local_preview_never_stands_for_a_front_origin(monkeypatch, front) -> None:
    """A front on this machine, in each spelling the gate reads as loopback or as the
    unspecified address: its port is refused under every listed loopback spelling."""
    from kiro_crew.dashboard.handlers import browser_ops

    listed = frozenset({"localhost:9000", "127.0.0.1:9000", "[::1]:9000", "localhost:5173"})
    monkeypatch.setattr(browser_ops, "_local_origins_and_port", lambda: (listed, 5476))
    settings = Settings(mode="signed", port=8444, owner_subject=SUBJECT, origins=frozenset({front}))
    app = _front_app(settings)
    # One of the gateway's other origins that is also a listed preview: a dev server.
    app["allowed_origins"].add("http://localhost:5173")
    own = browser_ops._own_origins(make_mocked_request("GET", PROBE, app=app))
    for page in (
        "http://localhost:9000/chat",
        "http://LOCALHOST:9000",
        "http://127.0.0.1:9000/",
        "http://[::1]:9000/x",
        "https://localhost:9000/",
    ):
        assert browser_ops.committed_url_allowed(page, own) is False, page
    # A listed preview that is no front origin opens.
    assert browser_ops.committed_url_allowed("http://localhost:5173/", own) is True
    # With no front configured the same address is a listed preview.
    without = browser_ops._own_origins(
        make_mocked_request("GET", PROBE, app=_front_app(NO_ORIGINS))
    )
    assert browser_ops.committed_url_allowed("http://localhost:9000/chat", without) is True


def _through_the_front(app: web.Application, forwarded: str, *, marked: bool = True):
    headers = {"Host": "127.0.0.1:8444", "X-Forwarded-Host": forwarded}
    request = make_mocked_request("GET", PROBE, app=app, headers=headers)
    if marked:
        request[TRUSTED_FRONT_REQUEST_KEY] = True
    return request


def test_a_sign_in_callback_through_the_front_names_the_front_origin(monkeypatch) -> None:
    """The front sends its loopback ``Host`` and the public one in ``X-Forwarded-Host``."""
    from kiro_crew.dashboard.handlers import wakatime

    app = _front_app()
    assert wakatime._forwarded_host(_through_the_front(app, "front.example.test")) == (
        "front.example.test"
    )
    assert wakatime._forwarded_host(_through_the_front(app, "FRONT.example.test:443")) == (
        "FRONT.example.test:443"
    )
    # A name that is neither a front origin's host nor a loopback name falls back
    # to ``Host``.
    for other in ("other.example.test", "front.example.test.evil.test"):
        assert wakatime._forwarded_host(_through_the_front(app, other)) == "127.0.0.1:8444"
    # Off the port a front origin is not this request's host.
    unmarked = _through_the_front(app, "front.example.test", marked=False)
    assert wakatime._forwarded_host(unmarked) == "127.0.0.1:8444"
    # With no front origin configured nothing is honoured on the port.
    bare = _front_app(Settings(mode="signed", port=8444, owner_subject=SUBJECT))
    assert wakatime._forwarded_host(_through_the_front(bare, "front.example.test")) == (
        "127.0.0.1:8444"
    )
    # Nor is a front origin the deployment lists and the origin policy refuses.
    listed = frozenset({"https://front.example.test"})
    refused = _front_app(
        Settings(mode="signed", port=8444, owner_subject=SUBJECT, listed_origins=listed)
    )
    assert wakatime._forwarded_host(_through_the_front(refused, "front.example.test")) == (
        "127.0.0.1:8444"
    )


# ── a copy of the request keeps its peer ─────────────────────────────────────

#: Copies made before the trusted-front layer runs, and the layer's own.
_COPIES_OUTSIDE_THE_LAYER = {
    "dashboard/kiro_relay/ingress.py",
    "dashboard/relay_headers.py",
    "dashboard/trusted_front.py",
}


def _keeps_the_peer(call: ast.Call) -> bool:
    return any(
        kw.arg == "remote" or (kw.arg is None and "trusted_front_peer(" in ast.unparse(kw.value))
        for kw in call.keywords
    )


def test_every_copy_of_a_request_inside_the_layer_keeps_the_peer() -> None:
    """aiohttp reads the socket's peer again on a copy, which is a loopback address."""
    package = Path(trusted_front.__file__).resolve().parents[1]
    dropped = []
    for path in sorted(package.rglob("*.py")):
        rel = path.relative_to(package).as_posix()
        if rel in _COPIES_OUTSIDE_THE_LAYER:
            continue
        source = path.read_text(encoding="utf-8")
        if ".clone(" not in source:
            continue
        for node in ast.walk(ast.parse(source)):
            copies = isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "clone"
            if copies and not _keeps_the_peer(node):
                dropped.append(f"{rel}:{node.lineno}")
    assert dropped == []


def test_a_copy_keeps_the_peer_of_a_request_on_the_port_and_of_no_other() -> None:
    from kiro_crew.dashboard.origin import is_loopback, trusted_front_peer

    marked = _marked_owner()
    assert trusted_front_peer(marked) == {"remote": trusted_front.TRUSTED_FRONT_REMOTE}
    copy = marked.clone(**trusted_front_peer(marked))
    assert copy.remote == trusted_front.TRUSTED_FRONT_REMOTE and not is_loopback(copy.remote)
    # A copy of that copy, and a copy whose peer was read off the socket again.
    assert copy.clone(**trusted_front_peer(copy)).remote == trusted_front.TRUSTED_FRONT_REMOTE
    reread = marked.clone()
    assert reread.clone(**trusted_front_peer(reread)).remote == trusted_front.TRUSTED_FRONT_REMOTE
    plain = make_mocked_request("GET", "/api/probe")
    assert trusted_front_peer(plain) == {}
