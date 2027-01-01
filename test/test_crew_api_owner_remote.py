"""The owner's own credential for a program on another machine (grant kind ``owner_remote``).

Three harnesses. The gate tests serve the real route table behind the real entry gate and
token auth on both ports (``test_entry_gate._two_ports``) and stop a request that token
auth lets in before its handler. The turn tests run ``POST /v1/responses`` around the
stand-in turn of ``test_crew_api_responses.py``. The Bot tests run the real Bot handlers
over a seeded config, as ``test_crew_api_owner_bot_config.py`` does.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
from dataclasses import fields as dataclass_fields
from itertools import combinations
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, Mock

import aiohttp
import pytest
import pytest_asyncio
import test_autonudge_authz_cov80 as nudge_tests
import test_crew_api_app_credential as kit
import test_crew_api_app_turn as app_turn_tests
import test_crew_api_grant_turn as grant_tests
import test_crew_api_owner_bot_config as bot_tests
import test_crew_api_responses as turn_tests
import test_crew_api_responses_json_schema as json_tests
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request
from chat_test_helpers import _make_app, _make_state
from guide_route_helpers import run_guide_app
from member_goals_helpers import ORDINARY
from test_background_approval_routing import _make_gateway
from test_crew_api_approvals import _native
from test_crew_api_response_cancel import _approval, _Running, _running
from test_entry_gate import _two_ports
from token_auth_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _session_token,
    clear_nonces,
)

from kiro_crew import cli_grants, member_memory_auth, platform_compat
from kiro_crew.apps import backend
from kiro_crew.apps.backend_runtime import ports
from kiro_crew.apps.backend_runtime.tracking import AppProcess
from kiro_crew.config.sections_session import KiroCrewAgentConfig
from kiro_crew.dashboard import (
    crew_api_entry_grants,
    crew_api_instance,
    crew_api_owner_bot_config,
    crew_api_owner_bot_register,
    crew_api_owner_remote,
    crew_api_responses,
    crewmate_approval,
    deny_override,
    handlers,
)
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard import local_authorization_entry as entry
from kiro_crew.dashboard import (
    session_approvals,
)
from kiro_crew.dashboard.chat_delivery import COMMANDS_OFF_META_KEY, EXPANSIONS_OFF_META_KEY
from kiro_crew.dashboard.chat_turn import tool_approval
from kiro_crew.dashboard.chat_utils import TEXT_INJECTED_META_KEY
from kiro_crew.dashboard.crew_api_conversations import CONVERSATIONS_KEY
from kiro_crew.dashboard.crew_api_errors import is_owner_path
from kiro_crew.dashboard.crew_api_file_records import STORE_KEY as FILES_KEY
from kiro_crew.dashboard.crew_api_file_records import FileStore
from kiro_crew.dashboard.crew_api_response_records import STORE_KEY
from kiro_crew.dashboard.handlers import core
from kiro_crew.dashboard.routes import sessions
from kiro_crew.dashboard.slowloris import HEADER_READ_TIMEOUT, SlowlorisServer
from kiro_crew.dashboard.token_auth import token_auth_middleware
from kiro_crew.hooks import TOOL_AUTO_APPROVE, ToolHookResult
from kiro_crew.llm_helpers import LLMEvent
from kiro_crew.shared_crew.contracts import SSM_REQUEST_KEY
from kiro_crew.testing.wait import async_wait_until

audit, clock, store = kit.audit, kit.clock, kit.store
bot = bot_tests.bot
grants, app_client = grant_tests.grants, grant_tests.client
_REMOTE_SLOT = "resp-r-" + "1" * 32

OWNER = "owner"
GRANTS = "/v1/crew/owner/grants"
BACKGROUND = {**turn_tests.ASK, "background": True}
ENTRY_HOST = {"Host": "127.0.0.1"}
DAY = 24 * 3600
BOT = "/v1/crew/owner/bots/{slug}"
APPROVAL = "/v1/crew/owner/approvals"
#: The list, written out a second time. A change to one alone fails here, so a route is
#: never added to what this credential reaches without a person reading both.
PINNED = {
    "responses:write": {
        ("POST", "/v1/responses"),
        ("GET", "/v1/responses/{response_id}"),
        ("GET", "/v1/responses/{response_id}/input_items"),
        ("POST", "/v1/responses/{response_id}/cancel"),
        ("GET", "/v1/models"),
    },
    "approvals:answer": {
        ("GET", APPROVAL),
        ("GET", APPROVAL + "/{approval_id}"),
        ("POST", APPROVAL + "/{approval_id}/decision"),
    },
    "bots:manage": {("GET", BOT), ("PUT", BOT), ("PATCH", BOT), ("DELETE", BOT)},
    "owner:read": {
        ("GET", "/v1/crew/owner/bots"),
        ("GET", BOT),
        ("GET", BOT + "/goals"),
        ("GET", "/v1/crew/info"),
    },
    "bots:restart": {("POST", BOT + "/restart"), ("GET", BOT + "/health")},
}
ALL = sorted(PINNED)
#: Every set of scopes a create takes: ``bots:restart`` comes only with ``bots:manage``.
SETS = [
    list(held)
    for size in range(1, len(ALL) + 1)
    for held in combinations(ALL, size)
    if "bots:restart" not in held or "bots:manage" in held
]


# ── the list ─────────────────────────────────────────────────────────────────


def test_the_list_is_the_one_written_here() -> None:
    assert {scope: set(keys) for scope, keys in crew_api_owner_remote.ROUTES.items()} == PINNED


@pytest.mark.parametrize("word", ["grant", "token", "terminal", "secret", "setting", "config"])
def test_no_listed_route_is_of_a_kind_it_must_never_reach(word) -> None:
    assert not [path for _m, path in crew_api_owner_remote.LISTED if word in path]


def test_the_command_offers_the_scopes_and_days_the_route_takes() -> None:
    assert cli_grants.REMOTE_SCOPES == crew_api_owner_remote.SCOPES
    assert cli_grants.REMOTE_NEEDS_MANAGE == crew_api_owner_remote.NEEDS_MANAGE
    assert cli_grants.REMOTE_DAYS == entry.REMOTE_DEFAULT_DAYS == 30
    assert cli_grants.REMOTE_DAYS_MAX == entry.REMOTE_MAX_DAYS == 90


def test_the_published_create_schema_takes_what_the_route_takes() -> None:
    spec = Path(__file__).resolve().parents[1] / "packages/crew-sdk/spec/crew-api.openapi.json"
    schemas = json.loads(spec.read_text(encoding="utf-8"))["components"]["schemas"]
    remote = schemas["CreateOwnerRemoteGrantRequest"]
    props = remote["properties"]
    assert remote["additionalProperties"] is False
    assert set(props) == {"kind", "client_name", "scopes", "expires_in_days"}
    assert props["kind"]["enum"] == [la.KIND_OWNER_REMOTE]
    assert props["scopes"]["items"]["enum"] == list(crew_api_owner_remote.SCOPES)
    days = props["expires_in_days"]
    assert (days["minimum"], days["maximum"]) == (1, entry.REMOTE_MAX_DAYS)
    refs = [one["$ref"].rsplit("/", 1)[-1] for one in schemas["CreateGrantRequest"]["oneOf"]]
    assert refs == ["CreateEntryGrantRequest", "CreateOwnerRemoteGrantRequest"]


# ── the gate, over both ports ────────────────────────────────────────────────


@web.middleware
async def _let_in(request: web.Request, handler):
    """Stop a remote credential that token auth let in: the handlers have their own tests.
    ``X-Test-Ssm`` sets the mark the SSM gate leaves on a request it admitted, and
    ``X-Test-Serve`` runs the handler."""
    if "X-Test-Ssm" in request.headers:
        request[SSM_REQUEST_KEY] = True
    remote = request.get(crew_api_owner_remote.REMOTE_KEY)
    if remote is None or "X-Test-Serve" in request.headers:
        return await handler(request)
    return web.json_response(
        {"in": True, "user": request["user"], "admin": request["is_dashboard_user"]}
    )


@pytest_asyncio.fixture
async def gateway(monkeypatch, store, audit):
    rows = Mock(spec=["log_api_access"])
    monkeypatch.setattr(entry, "sel", lambda: rows)
    monkeypatch.setattr(crew_api_entry_grants, "sel", lambda: rows)
    async for served in _two_ports(monkeypatch, token_auth_middleware(), inner=(_let_in,)):
        served.store, served.rows, served.audit = store, rows, audit
        yield served


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _send(gateway, method, path, *, at_entry=True, token="", headers=None, data=None):
    return await gateway.client.session.request(
        method,
        gateway.url(path, entry=at_entry),
        headers={
            **(_bearer(token) if token else {}),
            **(ENTRY_HOST if at_entry else {}),
            **(headers or {}),
        },
        data=data,
        allow_redirects=False,
    )


async def _create(gateway, *, headers=None, at_entry=False, **body):
    return await _send(
        gateway,
        "POST",
        GRANTS,
        at_entry=at_entry,
        token=_session_token(OWNER),
        headers={"Content-Type": "application/json", **(headers or {})},
        data=json.dumps(
            {"kind": "owner_remote", "client_name": "Night runner", "scopes": ALL, **body}
        ),
    )


async def _made(gateway, **body) -> dict[str, Any]:
    resp = await _create(gateway, **body)
    assert resp.status == 201, await resp.text()
    return await resp.json()


async def _token(gateway, made) -> str:
    resp = await _send(
        gateway,
        "POST",
        "/v1/crew/token",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        data=(
            f"grant_type=client_credentials&client_id={made['client_id']}"
            f"&client_secret={made['client_secret']}"
        ),
    )
    assert resp.status == 200, await resp.text()
    answered = await resp.json()
    assert answered["expires_in"] == 300
    return answered["access_token"]


async def _code(resp) -> tuple[int, str]:
    return resp.status, (await resp.json())["error"]["code"]


def _registered(gateway) -> list[tuple[str, str]]:
    return [
        (route.method, route.resource.canonical)
        for route in gateway.client.app.router.routes()
        if route.method not in ("HEAD", "*") and route.resource.canonical.startswith("/v1/")
    ]


def _concrete(path: str) -> str:
    return path.replace("{", "").replace("}", "")


@pytest.mark.asyncio
async def test_only_a_listed_route_lets_the_credential_in(gateway) -> None:
    """Every registered route, read from the table: a new one is refused until listed."""
    token = await _token(gateway, await _made(gateway))
    let_in = set()
    for method, path in _registered(gateway):
        resp = await _send(gateway, method, _concrete(path), token=token)
        if resp.status == 200 and (await resp.json()).get("in"):
            let_in.add((method, path))
        elif is_owner_path(path):
            assert await _code(resp) == (403, "owner_only"), (method, path)
        else:
            assert resp.status >= 400, (method, path)
    assert let_in == {key for keys in PINNED.values() for key in keys}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "key",
    [
        ("GET", "/v1/crew/chats"),
        ("POST", "/v1/crew/chats"),
        ("GET", "/v1/crew/chats/{chat_id}/items"),
        ("GET", "/v1/crew/chats/{chat_id}/stream"),
    ],
    ids=" ".join,
)
async def test_it_opens_and_reads_no_chat_of_the_owners(gateway, key) -> None:
    """With every scope. The routes are registered here, so the refusal is the list's."""
    assert key in _registered(gateway)
    token = await _token(gateway, await _made(gateway))
    resp = await _send(gateway, key[0], _concrete(key[1]), token=token)
    assert await _code(resp) == (403, "owner_only")
    assert (
        await _send(gateway, key[0], _concrete(key[1]), at_entry=False, token=token)
    ).status == 401


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", ALL)
async def test_a_scope_opens_its_own_routes_and_no_other_listed_one(gateway, scope) -> None:
    # ``bots:restart`` is given only together with ``bots:manage``.
    held = [scope, "bots:manage"] if scope == "bots:restart" else [scope]
    token = await _token(gateway, await _made(gateway, scopes=held))
    opened = set().union(*(PINNED[name] for name in held))
    for method, path in sorted({key for keys in PINNED.values() for key in keys}):
        resp = await _send(gateway, method, _concrete(path), token=token)
        if (method, path) in opened:
            assert resp.status == 200, (method, path)
        else:
            assert await _code(resp) == (403, "insufficient_scope"), (method, path)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scopes",
    SETS,
    ids="+".join,
)
async def test_no_set_of_scopes_is_told_the_capabilities(gateway, scopes) -> None:
    """That route describes the owner's or an app's reach, never this credential's. What it
    may do is its scopes, and the one thing it is told of this Kiro Crew is ``info``."""
    token = await _token(gateway, await _made(gateway, scopes=scopes))
    serve = {"X-Test-Serve": "1"}
    path = crew_api_instance.CAPABILITIES_PATH
    resp = await _send(gateway, "GET", path, token=token, headers=serve)
    assert await _code(resp) == (403, "owner_only")
    resp = await _send(gateway, "GET", "/v1/crew/info", token=token, headers=serve)
    if "owner:read" not in scopes:
        assert await _code(resp) == (403, "insufficient_scope")
        return
    told = await resp.json()
    assert (resp.status, set(told)) == (200, {"id", "form", "api_version"}), told
    assert told["api_version"] == crew_api_instance.CREW_API_VERSION


@pytest.mark.asyncio
async def test_the_owners_session_is_still_refused_an_owner_route_on_the_entry_port(
    gateway,
) -> None:
    for method, path in _registered(gateway):
        if is_owner_path(path):
            resp = await _send(gateway, method, _concrete(path), token=_session_token(OWNER))
            assert await _code(resp) == (403, "owner_only"), (method, path)


@pytest.mark.asyncio
async def test_an_entry_grants_token_is_still_refused_every_owner_route(gateway) -> None:
    made = await _made(gateway, kind="entry", scopes=["responses:write"])
    token = await _token(gateway, made)
    for method, path in _registered(gateway):
        if is_owner_path(path):
            resp = await _send(gateway, method, _concrete(path), token=token)
            assert await _code(resp) == (403, "owner_only"), (method, path)


@pytest.mark.asyncio
async def test_the_token_works_on_the_entry_port_alone(gateway) -> None:
    token = await _token(gateway, await _made(gateway))
    assert (await _send(gateway, "GET", APPROVAL, token=token)).status == 200
    resp = await _send(gateway, "GET", APPROVAL, token=token, at_entry=False)
    assert resp.status == 401


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "headers",
    [
        {"X-Forwarded-For": "127.0.0.1"},
        {"X-Forwarded-User": OWNER},
        {"Tailscale-User-Login": OWNER},
        {"Forwarded": "for=127.0.0.1"},
    ],
)
async def test_an_ingress_header_opens_nothing(gateway, headers) -> None:
    resp = await _send(gateway, "GET", APPROVAL, headers=headers)
    assert resp.status in (401, 403)
    token = await _token(gateway, await _made(gateway, scopes=["owner:read"]))
    resp = await _send(gateway, "GET", APPROVAL, token=token, headers=headers)
    assert await _code(resp) == (403, "insufficient_scope")


@pytest.mark.asyncio
async def test_the_caller_is_named_and_is_never_the_owner(gateway) -> None:
    made = await _made(gateway)
    resp = await _send(gateway, "GET", APPROVAL, token=await _token(gateway, made))
    who = f"owner-remote:{made['grant']['id']}"
    assert await resp.json() == {"in": True, "user": who, "admin": False}


@pytest.mark.asyncio
async def test_every_use_is_audited_by_credential_and_no_row_holds_a_secret(
    gateway, caplog, monkeypatch
) -> None:
    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: gateway.audit)  # the entry gate's own rows
    made = await _made(gateway, scopes=["approvals:answer"])
    token = await _token(gateway, made)
    # Let in, refused by token auth for its scope, then refused by the entry gate twice.
    paths = (APPROVAL, "/v1/crew/owner/bots", GRANTS, "/api/agents")
    for path in paths:
        await _send(gateway, "GET", path, token=token)
    who = f"owner-remote:{made['grant']['id']}"
    rows = [c.kwargs for c in gateway.audit.log_api_access.call_args_list]
    mine = [r for r in rows if r["caller"] == who]
    assert [r["outcome"] for r in mine] == ["allowed", "denied", "denied", "denied"]
    for row, path in zip(mine, paths, strict=True):
        assert row["resources"].endswith(f" GET {path}")
        assert made["client_id"] in row["resources"]
        assert "name=Night runner" in row["resources"]
    stored = Path(gateway.store._path).read_text(encoding="utf-8")
    written = f"{rows}{gateway.rows.log_api_access.call_args_list}{caplog.text}{stored}"
    assert made["client_secret"] not in written
    assert token not in written
    assert la._digest(made["client_secret"]) in stored


@pytest.mark.asyncio
async def test_a_revoke_ends_the_token_already_traded_and_the_secret(gateway) -> None:
    made = await _made(gateway)
    token = await _token(gateway, made)
    assert (await _send(gateway, "GET", APPROVAL, token=token)).status == 200
    assert gateway.store.revoke_grant(made["grant"]["id"], caller=OWNER)
    assert (await _send(gateway, "GET", APPROVAL, token=token)).status == 401
    with pytest.raises(AssertionError):
        await _token(gateway, made)


@pytest.mark.asyncio
async def test_a_token_and_a_grant_past_their_time_are_401(gateway, clock) -> None:
    made = await _made(gateway, expires_in_days=1)
    token = await _token(gateway, made)
    clock.now += 301
    assert (await _send(gateway, "GET", APPROVAL, token=token)).status == 401
    token = await _token(gateway, made)
    clock.now += DAY
    assert (await _send(gateway, "GET", APPROVAL, token=token)).status == 401
    with pytest.raises(AssertionError):
        await _token(gateway, made)


# ── making one ───────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_grant_lasts_thirty_days_unless_the_owner_says_and_names_its_kind(gateway) -> None:
    grant = (await _made(gateway))["grant"]
    assert grant["kind"] == "owner_remote"
    assert grant["expires_at"] - grant["created_at"] == 30 * DAY
    assert (await _made(gateway, expires_in_days=90))["grant"]["scopes"] == ALL


@pytest.mark.asyncio
async def test_every_answer_the_owner_reads_says_it_may_use_every_bot(gateway) -> None:
    """Made, listed, paused, resumed and renewed: none says a list of Bots bounds it."""
    made = (await _made(gateway))["grant"]
    path = f"{GRANTS}/{made['id']}"
    owner = {"token": _session_token(OWNER), "at_entry": False}
    typed = {"headers": {"Content-Type": "application/json"}}
    listed = await (await _send(gateway, "GET", GRANTS, **owner)).json()
    paused = await _send(gateway, "PATCH", path, data='{"status": "paused"}', **owner, **typed)
    resumed = await _send(gateway, "POST", f"{path}/resume", data="{}", **owner, **typed)
    renewed = await (await _renew(gateway, made["id"])).json()
    rows = [made, *listed["data"], await paused.json(), await resumed.json(), renewed["grant"]]
    assert [(row["id"], row["bots"]) for row in rows] == [(made["id"], {"mode": "all"})] * 5
    entrys = (await _made(gateway, kind="entry", scopes=["bots:read"]))["grant"]
    assert entrys["bots"] == {"mode": "selected", "ids": []}


@pytest.mark.asyncio
async def test_a_whole_number_of_days_may_be_written_with_a_point(gateway) -> None:
    """``30.0`` is an integer to JSON Schema, so to the contract too."""
    made = await _made(gateway, expires_in_days=2.0)
    assert made["grant"]["expires_at"] - made["grant"]["created_at"] == 2 * DAY
    assert (await _renew(gateway, made["grant"]["id"], {"expires_in_days": 3.0})).status == 200


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("body", "says"),
    [
        ({"scopes": ["cards:answer"]}, "scopes"),
        ({"scopes": ["responses:write", "cards:answer"]}, "scopes"),
        ({"scopes": []}, "scopes"),
        ({"scopes": ["grants:manage"]}, "scopes"),
        ({"scopes": ["conversations:read"]}, "scopes"),
        ({"scopes": ["owner:read", "owner:read"]}, "scopes"),
        ({"scopes": ["bots:restart"]}, "bots:manage"),
        ({"scopes": ["bots:restart", "owner:read"]}, "bots:manage"),
        ({"expires_in_days": 91}, "1 to 90"),
        ({"expires_in_days": 0}, "1 to 90"),
        ({"bots": ["writer"]}, "no bots"),
        ({"bots": []}, "no bots"),
        ({"chat_titles": True}, "no bots and no chat_titles"),
        ({"chat_titles": None}, "no bots and no chat_titles"),
        ({"client_name": ""}, "client_name"),
        ({"client_name": "   "}, "not a space"),
    ],
)
async def test_terms_it_does_not_take_are_refused_and_nothing_is_made(
    gateway, monkeypatch, body, says
) -> None:
    async def _bots() -> dict[str, str]:
        return {"writer": "m-writer"}

    monkeypatch.setattr(crew_api_entry_grants, "_existing_bots", _bots)
    resp = await _create(gateway, **body)
    assert resp.status == 400
    assert says in (await resp.json())["error"]["message"]
    assert (
        not Path(gateway.store._path).exists()
        or not json.loads(Path(gateway.store._path).read_text(encoding="utf-8"))["grants"]
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body", [{"bots": {"ids": []}}, {"entitlements": []}, {"workspace_roots": []}]
)
async def test_a_list_it_does_not_hold_is_not_narrowed_and_nothing_changes(gateway, body) -> None:
    made = await _made(gateway)
    record = Path(gateway.store._path)
    before = record.read_bytes()
    resp = await _send(
        gateway,
        "PATCH",
        f"{GRANTS}/{made['grant']['id']}",
        at_entry=False,
        token=_session_token(OWNER),
        headers={"Content-Type": "application/json"},
        data=json.dumps({"status": "paused", **body}),
    )
    assert await _code(resp) == (422, "capability_unavailable")
    assert record.read_bytes() == before


@pytest.mark.asyncio
async def test_it_is_made_on_this_machine_only(gateway) -> None:
    resp = await _create(gateway, headers={"X-Forwarded-For": "203.0.113.9"})
    assert resp.status in (401, 403)
    assert await _code(await _create(gateway, at_entry=True)) == (403, "owner_only")
    token = await _token(gateway, await _made(gateway))
    resp = await _send(gateway, "POST", GRANTS, token=token, data="{}")
    assert await _code(resp) == (403, "owner_only")


@pytest.mark.skipif(platform_compat.IS_WINDOWS, reason="AF_UNIX transport is POSIX-only")
@pytest.mark.asyncio
@pytest.mark.parametrize("pidfd", [True, False])
async def test_it_is_made_and_renewed_over_the_gateways_own_unix_socket(
    gateway, short_sock_dir, monkeypatch, pidfd
) -> None:
    """The CLI's transport: ``request.remote`` is empty there, and the kernel names the user.
    Without a pidfd (Linux before 6.5) the gateway's own connection handler notes the caller."""
    if not pidfd:
        monkeypatch.setattr(platform_compat, "unix_socket_peer_pidfd", lambda _sock: -1)
    sock = str(short_sock_dir / "gateway.sock")
    runner = web.ServerRunner(
        SlowlorisServer.from_server(gateway.client.server.runner.server, HEADER_READ_TIMEOUT)
    )
    await runner.setup()
    await web.UnixSite(runner, sock).start()
    owner = _bearer(_session_token(OWNER))
    terms = {"kind": "owner_remote", "client_name": "Night runner", "scopes": ALL}
    async with aiohttp.ClientSession(connector=aiohttp.UnixConnector(sock)) as session:

        async def post(path, body, **headers):
            async with session.post(
                f"http://localhost{path}", json=body, headers={**owner, **headers}
            ) as resp:
                return resp.status, await resp.json()

        status, made = await post(GRANTS, terms)
        assert status == 201, made
        renew = f"{GRANTS}/{made['grant']['id']}/renew"
        assert (await post(renew, {}))[0] == 200
        forwarded = {"X-Forwarded-For": "203.0.113.9"}
        for path, body in ((GRANTS, terms), (renew, {})):
            assert (await post(path, body, **forwarded))[0] in (401, 403)
        # Another OS user, or one the kernel does not name, is not this machine's owner.
        monkeypatch.setattr(core, "check_peer_is_self", lambda _sock: None)
        rows = Mock(spec=["log_api_access"])
        monkeypatch.setattr(crew_api_entry_grants, "sel", lambda: rows)
        for path, body in ((GRANTS, terms), (renew, {})):
            status, refused = await post(path, body)
            assert (status, refused["error"]["code"]) == (403, "owner_only")
        kept = [call.kwargs for call in rows.log_api_access.call_args_list]
        assert [(row["operation"], row["outcome"], row["forwarded"]) for row in kept] == [
            ("crew_api.grants.create", "denied", False),
            ("crew_api.grants.renew", "denied", False),
        ]
    await runner.cleanup()


# ── renewing one ─────────────────────────────────────────────────────────────


async def _renew(gateway, grant_id, body=None, *, at_entry=False, headers=None, token=""):
    return await _send(
        gateway,
        "POST",
        f"{GRANTS}/{grant_id}/renew",
        at_entry=at_entry,
        token=token or _session_token(OWNER),
        headers={"Content-Type": "application/json", **(headers or {})},
        data=json.dumps({} if body is None else body),
    )


async def _status(gateway, token) -> int:
    return (await _send(gateway, "GET", APPROVAL, token=token)).status


@pytest.mark.asyncio
async def test_a_renewal_ends_the_old_secret_and_tokens_and_keeps_the_grant(gateway, clock) -> None:
    made = await _made(gateway)
    grant_id = made["grant"]["id"]
    old = await _token(gateway, made)
    before = gateway.store.verify(old)
    clock.now += DAY
    old = await _token(gateway, made)
    assert await _status(gateway, old) == 200
    resp = await _renew(gateway, grant_id, {"expires_in_days": 60})
    assert (resp.status, resp.headers["Cache-Control"]) == (200, "no-store")
    renewed = await resp.json()
    assert renewed["grant"] == {
        **made["grant"],
        "expires_at": made["grant"]["created_at"] + 61 * DAY,
    }
    assert renewed["client_id"] == made["client_id"]
    assert renewed["client_secret"] != made["client_secret"]
    assert await _status(gateway, old) == 401
    with pytest.raises(AssertionError):
        await _token(gateway, made)
    new = await _token(gateway, renewed)
    assert await _status(gateway, new) == 200
    after = gateway.store.verify(new)
    assert crew_api_owner_remote.source_of(after) == crew_api_owner_remote.source_of(before)
    # A request let in before the renewal is told no at its next check.
    stopped = crew_api_owner_remote.stopped
    assert stopped(before, gateway.store) and not stopped(after, gateway.store)
    # A second renewal ends the first one's tokens too.
    assert (await _renew(gateway, grant_id)).status == 200
    assert await _status(gateway, new) == 401


@pytest.mark.asyncio
async def test_a_renewal_is_audited_and_its_secret_is_kept_nowhere(gateway, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    made = await _made(gateway)
    renewed = await (await _renew(gateway, made["grant"]["id"])).json()
    rows = [c.kwargs for c in gateway.rows.log_api_access.call_args_list]
    asked, done = [r for r in rows if r["operation"] == "local_auth.entry.renew"]
    assert (asked["caller"], asked["outcome"], asked["critical"]) == (OWNER, "requested", True)
    assert (done["caller"], done["outcome"]) == (OWNER, "renewed")
    assert f"grant={made['grant']['id']} " in done["resources"]
    stored = Path(gateway.store._path).read_text(encoding="utf-8")
    assert renewed["client_secret"] not in f"{rows}{caplog.text}{stored}"
    assert la._digest(renewed["client_secret"]) in stored
    assert la._digest(made["client_secret"]) not in stored


@pytest.mark.asyncio
async def test_a_write_that_fails_is_not_audited_as_done(gateway, monkeypatch) -> None:
    made = await _made(gateway)
    gateway.rows.log_api_access.reset_mock()

    def full(*_args: Any) -> None:
        raise OSError("no space left on device")

    monkeypatch.setattr(gateway.store, "_write", full)
    with pytest.raises(OSError):
        entry.renew(gateway.store, made["grant"]["id"], 30, caller=OWNER)
    terms = entry.EntryTerms("Other", ["owner:read"], [], {}, kind=la.KIND_OWNER_REMOTE, days=30)
    with pytest.raises(OSError):
        entry.create(gateway.store, terms, caller=OWNER)
    rows = [c.kwargs for c in gateway.rows.log_api_access.call_args_list]
    assert [(r["operation"], r["outcome"]) for r in rows] == [
        ("local_auth.entry.renew", "requested"),
        ("local_auth.entry.create", "requested"),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("fails", ["audit", "write"])
async def test_a_renewal_that_fails_changes_nothing(gateway, monkeypatch, fails) -> None:
    made = await _made(gateway)
    with monkeypatch.context() as patch:
        if fails == "audit":
            patch.setattr(gateway.rows.log_api_access, "side_effect", OSError("the log is full"))
        else:
            patch.setattr(la, "atomic_write", Mock(side_effect=OSError("the disk is full")))
        assert (await _renew(gateway, made["grant"]["id"])).status == 503
    token = await _token(gateway, made)
    assert await _status(gateway, token) == 200
    # The check before a turn and before an answer reads memory, not the record.
    assert not crew_api_owner_remote.stopped(gateway.store.verify(token), gateway.store)


@pytest.mark.asyncio
async def test_an_expired_grant_stays_listed_and_can_be_renewed(gateway, clock) -> None:
    made = await _made(gateway, expires_in_days=1)
    grant_id = made["grant"]["id"]
    clock.now += 40 * DAY
    # Another write of the record does not drop it.
    other = await _made(gateway)

    async def listed(query="") -> list[str]:
        resp = await _send(
            gateway, "GET", GRANTS + query, at_entry=False, token=_session_token(OWNER)
        )
        return [row["id"] for row in (await resp.json())["data"]]

    assert await listed() == [grant_id, other["grant"]["id"]]
    assert await listed("?status=active") == [other["grant"]["id"]]
    with pytest.raises(AssertionError):
        await _token(gateway, made)
    renewed = await (await _renew(gateway, grant_id)).json()
    assert await _status(gateway, await _token(gateway, renewed)) == 200
    assert await listed("?status=active") == [grant_id, other["grant"]["id"]]


@pytest.mark.asyncio
async def test_the_end_of_a_grant_is_the_one_the_record_holds_now(gateway, clock) -> None:
    made = await _made(gateway, expires_in_days=30)
    grant_id = made["grant"]["id"]
    assert gateway.store.ends_at(grant_id) == clock.now + 30 * DAY
    for days in (1, 60):  # nearer, then later
        assert (await _renew(gateway, grant_id, {"expires_in_days": days})).status == 200
        assert gateway.store.ends_at(grant_id) == clock.now + days * DAY
    clock.now += 60 * DAY
    assert gateway.store.ends_at(grant_id) == 0
    assert (await _renew(gateway, grant_id)).status == 200
    assert gateway.store.ends_at(grant_id) > clock.now
    assert gateway.store.update(grant_id, pause=True, bots=None, caller=OWNER)
    assert gateway.store.ends_at(grant_id) == 0
    assert gateway.store.resume(grant_id, caller=OWNER)
    assert gateway.store.ends_at(grant_id) > clock.now
    assert gateway.store.revoke_grant(grant_id, caller=OWNER)
    assert gateway.store.ends_at(grant_id) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("expired", [False, True])
async def test_a_revoked_grant_cannot_be_renewed(gateway, clock, expired) -> None:
    made = await _made(gateway, expires_in_days=1)
    if expired:
        clock.now += 2 * DAY
    assert gateway.store.revoke_grant(made["grant"]["id"], caller=OWNER)
    assert await _code(await _renew(gateway, made["grant"]["id"])) == (404, "not_found")
    assert await _code(await _renew(gateway, "grt_nobodyhasthis001")) == (404, "not_found")
    with pytest.raises(AssertionError):
        await _token(gateway, made)


@pytest.mark.asyncio
async def test_a_paused_grant_stays_paused_when_renewed(gateway) -> None:
    made = await _made(gateway)
    grant_id = made["grant"]["id"]
    assert gateway.store.update(grant_id, pause=True, bots=None, caller=OWNER)
    renewed = await (await _renew(gateway, grant_id)).json()
    assert renewed["grant"]["status"] == "paused"
    with pytest.raises(AssertionError):
        await _token(gateway, renewed)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [
        {"expires_in_days": 91},
        {"expires_in_days": 0},
        {"expires_in_days": "9"},
        {"expires_in_days": 1.5},
        {"expires_in_days": True},
        {"scopes": ALL},
        7,
    ],
)
async def test_a_renewal_takes_days_alone(gateway, body) -> None:
    made = await _made(gateway)
    resp = await _renew(gateway, made["grant"]["id"], body)
    assert await _code(resp) == (400, "invalid_request")
    assert await _status(gateway, await _token(gateway, made)) == 200


@pytest.mark.asyncio
async def test_a_chunked_renewal_is_read_and_capped_on_the_bytes_received(gateway) -> None:
    made = await _made(gateway)

    async def renew(body: bytes):
        async def chunks():
            yield body

        return await _send(
            gateway,
            "POST",
            f"{GRANTS}/{made['grant']['id']}/renew",
            at_entry=False,
            token=_session_token(OWNER),
            headers={"Content-Type": "application/json"},
            data=chunks(),
        )

    assert await _code(await renew(b"{}" + b" " * 8192)) == (400, "invalid_request")
    assert (await renew(b"{}")).status == 200


@pytest.mark.asyncio
async def test_a_token_exchange_is_audited_with_the_grants_name(gateway) -> None:
    made = await _made(gateway)
    resp = await _send(
        gateway,
        "POST",
        "/v1/crew/token",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        data=(
            f"grant_type=client_credentials&client_id={made['client_id']}"
            f"&client_secret={made['client_secret']}"
        ),
    )
    assert resp.status == 200
    assert "Night runner" not in await resp.text()
    rows = [c.kwargs for c in gateway.rows.log_api_access.call_args_list]
    [row] = [r for r in rows if r["operation"] == "crew_api.token"]
    assert row["resources"] == f"/v1/crew/token grant={made['grant']['id']} name=Night runner"


@pytest.mark.asyncio
async def test_no_other_kind_of_grant_is_renewed(gateway) -> None:
    made = await _made(gateway, kind="entry", scopes=["responses:write"])
    resp = await _renew(gateway, made["grant"]["id"])
    assert await _code(resp) == (400, "invalid_request")
    await _token(gateway, made)


@pytest.mark.asyncio
async def test_it_is_renewed_on_this_machine_only(gateway) -> None:
    made = await _made(gateway)
    grant_id = made["grant"]["id"]
    resp = await _renew(gateway, grant_id, headers={"X-Forwarded-For": "203.0.113.9"})
    assert resp.status in (401, 403)
    assert await _code(await _renew(gateway, grant_id, at_entry=True)) == (403, "owner_only")
    token = await _token(gateway, made)
    resp = await _renew(gateway, grant_id, at_entry=True, token=token)
    assert await _code(resp) == (403, "owner_only")
    assert await _status(gateway, token) == 200


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "who",
    ["terminal", "ssm guest", "container", "app backend", "adopted backend", "unread pidfile"],
)
async def test_only_a_process_of_the_owner_here_makes_and_renews_one(
    gateway, who, monkeypatch
) -> None:
    """All six send the owner's session from this machine's loopback with no forwarding
    header. The terminal is this test's own process, judged by the real check."""
    grant_id = (await _made(gateway))["grant"]["id"]
    headers = {}
    if who == "ssm guest":
        headers = {"X-Test-Ssm": "1"}
    elif who == "container":
        monkeypatch.setattr(member_memory_auth, "_verified_host_process", lambda _pid: False)
    elif who == "app backend":
        monkeypatch.setattr(member_memory_auth, "_gateway_spawned_app_backend", lambda _p: "notes")
    elif who == "adopted backend":
        me = os.getpid()
        started = {me: ports._proc_start_time(me)}
        adopted = AppProcess("notes", adopted_pids=[me], adopted_start_times=started)
        monkeypatch.setattr(backend, "_processes", {"notes": adopted})
    elif who == "unread pidfile":
        monkeypatch.setattr(ports, "_read_pidfile_for_update", lambda: None)
    before = Path(gateway.store._path).read_text(encoding="utf-8")
    made = await _create(gateway, headers=headers)
    renewed = await _renew(gateway, grant_id, headers=headers)
    if who == "terminal":
        assert (made.status, renewed.status) == (201, 200)
        return
    assert await _code(made) == (403, "owner_only")
    assert await _code(renewed) == (403, "owner_only")
    assert Path(gateway.store._path).read_text(encoding="utf-8") == before


# ── a turn ───────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "under_the_key",
    [None, "", "owner_remote", object(), {"scopes": ALL}, MagicMock(scopes=ALL)],
)
def test_nothing_but_a_verified_remote_credential_is_admitted(under_the_key) -> None:
    request = make_mocked_request("GET", APPROVAL)
    request[crew_api_owner_remote.REMOTE_KEY] = under_the_key
    assert crew_api_owner_remote.admitted(request) is None


CREDENTIAL = la.LocalCredential(
    grant_id="grt_remote0000000001",
    client_id="ent_x",
    scopes=frozenset(ALL),
    namespace=la.NAMESPACE,
    kind=la.KIND_OWNER_REMOTE,
    client_name="Night runner",
    expires_at=time.time() + DAY,
)
AS_REMOTE = {"X-Test-Remote": "1"}
SOURCE = f"owner-remote:{CREDENTIAL.grant_id}"


def _publish(request, credential=CREDENTIAL) -> None:
    """What token auth publishes for an admitted remote credential."""
    request["user"] = request["app"] = crew_api_owner_remote.source_of(credential)
    request["is_dashboard_user"] = False
    request[crew_api_owner_remote.REMOTE_KEY] = credential


@pytest.fixture
def held() -> SimpleNamespace:
    """The credential the requests below carry, the grants stopped so far, how often its
    grant was renewed, and when the record says the grant ends (``0``: it has)."""
    return SimpleNamespace(credential=CREDENTIAL, stopped=set(), renewals=0, ends_at=lambda: 0)


def _with(**changes) -> la.LocalCredential:
    held = {f.name: getattr(CREDENTIAL, f.name) for f in dataclass_fields(CREDENTIAL)}
    return la.LocalCredential(**{**held, **changes})


@pytest_asyncio.fixture
async def client(tmp_path, monkeypatch, held):
    plain = turn_tests._identity

    @web.middleware
    async def _identity(request, handler):
        if "X-Test-Remote" not in request.headers:
            return await plain(request, handler)
        _publish(request, held.credential)
        return await handler(request)

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setattr(turn_tests, "_identity", _identity)
    spec = ["stopped_in_memory", "works_now", "revoke_asked", "revoke_grant", "ends_at", "_clock"]
    grants = Mock(spec=spec)
    grants.revoke_asked.return_value = False
    grants.works_now.side_effect = lambda grant_id: grant_id not in held.stopped
    grants._clock.side_effect = time.time
    grants.stopped_in_memory.side_effect = lambda grant_id, renewals: (
        grant_id in held.stopped or renewals < held.renewals
    )
    grants.ends_at.side_effect = lambda _grant_id: held.ends_at()
    grants.revoke_grant.side_effect = lambda grant_id, **_kw: not held.stopped.add(grant_id)
    monkeypatch.setattr(la, "gateway_local_authorization", lambda: grants)
    async for served in turn_tests.client.__wrapped__(tmp_path, monkeypatch):
        yield served


async def _ask_remote(client, body=None):
    return await turn_tests._ask(client, body, headers=AS_REMOTE)


@pytest.mark.asyncio
async def test_a_turn_runs_and_is_the_credentials_alone(client) -> None:
    response, body = await _ask_remote(client)
    assert response.status == 200, body
    ran = client.turn.entered[-1]
    # A first word that is a command, or a mention, is text: no person typed it.
    assert ran["kwargs"]["_commands_off"] is True
    assert ran["kwargs"]["_expansions_off"] is True
    assert ran["kwargs"]["_directive_user_origin"] is False
    assert ran["kwargs"]["_directive_owner_origin"] is False
    meta = ran["slot"].messages[0]["meta"]
    assert (ran["slot"].workspace, ran["slot"]._workspace_from_bot) == ("default", False)
    for mark in (TEXT_INJECTED_META_KEY, COMMANDS_OFF_META_KEY, EXPANSIONS_OFF_META_KEY):
        assert meta[mark] is True
    path = f"/v1/responses/{body['id']}"
    assert (await client.get(path, headers=AS_REMOTE)).status == 200
    assert (await client.get(path, headers=turn_tests.AS_OWNER)).status == 404
    _response, owners = await turn_tests._ask(client)
    assert (await client.get(f"/v1/responses/{owners['id']}", headers=AS_REMOTE)).status == 404


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["input_file", "input_image"])
async def test_a_part_it_can_upload_no_file_for_is_422(client, kind) -> None:
    """Not 404: no id could work, for this credential uploads no file."""
    assert ("POST", "/v1/files") not in crew_api_owner_remote.LISTED
    assert isinstance(client.app[FILES_KEY], FileStore)
    part = {"type": kind, "file_id": "file_" + "a" * 24}
    asked = {**turn_tests.ASK, "input": [{"role": "user", "content": [part]}]}
    response, body = await _ask_remote(client, asked)
    assert (response.status, body["error"]["code"]) == (422, "capability_unavailable")
    assert client.turn.entered == []


@pytest.mark.asyncio
async def test_the_owners_own_turn_is_unchanged(client) -> None:
    assert (await turn_tests._ask(client))[0].status == 200
    kwargs = client.turn.entered[-1]["kwargs"]
    assert (kwargs["_commands_off"], kwargs["_expansions_off"]) == (False, False)
    assert kwargs["_directive_user_origin"] is True
    assert kwargs["_directive_owner_origin"] is True


@pytest.fixture
def modes(client, monkeypatch) -> SimpleNamespace:
    """``bot`` is the mode the Bot of every turn is on; ``ran``, whether each turn was on
    Trust and on Reads once it passed the seed of the real admission."""
    held = SimpleNamespace(bot="", ran=[])
    monkeypatch.setattr(crewmate_approval, "crewmate_name_for", lambda *_a: "bot")
    turn = json_tests._turn(client, monkeypatch, [])

    async def _run_chat(state, slot, message, **kwargs):
        config = SimpleNamespace(agents={"bot": SimpleNamespace(approval_mode=held.bot)})
        crewmate_approval.seed_for_turn(state, slot, config, None)
        held.ran.append((tool_approval._slot_is_trusted(slot), slot._trust_reads))
        await turn(state, slot, message, **kwargs)

    monkeypatch.setattr(turn_tests.responses, "_run_chat", _run_chat)
    return held


ON_TRUST = (True, False)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("mode", "opens"),
    [("", ON_TRUST), ("trust", ON_TRUST), ("trust_reads", (False, True)), ("normal", (False,) * 2)],
)
async def test_its_turn_opens_in_the_bots_mode_as_the_owners_does(
    client, modes, mode, opens
) -> None:
    """A Bot with no mode set is on ``trust``. The first request is the owner's own."""
    modes.bot = mode
    assert (await turn_tests._ask(client))[0].status == 200
    assert (await _ask_remote(client))[0].status == 200
    response, body = await _ask_remote(client, BACKGROUND)
    assert (response.status, body["status"]) == (200, "queued")
    await async_wait_until(lambda: not client.app[STORE_KEY].live, describe=lambda: "no end")
    assert modes.ran == [opens] * 3


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["revoke", "end"])
async def test_a_background_turn_stops_with_its_grant(client, held, end_clock, how) -> None:
    client.turn.release = asyncio.Event()
    held.ends_at = lambda: CREDENTIAL.expires_at
    _response, body = await _ask_remote(client, BACKGROUND)
    path = f"/v1/responses/{body['id']}"
    assert (await client.get(path, headers=turn_tests.AS_OWNER)).status == 404
    running = _Running(client, None, client.turn.entered[-1]["slot"], body["id"])
    running.engine()
    running.slot._trust = True  # a mode keeps no turn going
    if how == "revoke":
        grant = f"{GRANTS}/{CREDENTIAL.grant_id}"
        assert (await client.delete(grant, headers=turn_tests.AS_OWNER)).status == 200
    else:
        end_clock.now = CREDENTIAL.expires_at
    await async_wait_until(lambda: not client.app[STORE_KEY].live, describe=lambda: "no end")
    assert running.stops
    # Read as the program does once the owner renewed it.
    assert (await (await client.get(path, headers=AS_REMOTE)).json())["status"] == "cancelled"


@pytest.mark.asyncio
async def test_a_retry_runs_no_second_turn(client, modes) -> None:
    async def _keyed(key: str) -> str:
        headers = {**AS_REMOTE, "Idempotency-Key": key}
        response, body = await turn_tests._ask(client, headers=headers)
        assert response.status == 200, body
        return body["id"]

    first = await _keyed("k1")
    assert await _keyed("k1") == first
    assert len(modes.ran) == 1
    assert await _keyed("k2") != first
    assert len(modes.ran) == 2


@pytest.mark.asyncio
async def test_the_second_turn_of_a_json_schema_request_keeps_the_mode(client, modes) -> None:
    client.turn.results = [None, json_tests.GOOD]  # the first turn ends without its result
    response, body = await _ask_remote(client, json_tests.ASKED)
    assert (response.status, body["status"]) == (200, "completed"), body
    assert modes.ran == [ON_TRUST, ON_TRUST]


@pytest.mark.asyncio
@pytest.mark.parametrize("key", [_REMOTE_SLOT, "chat-1"], ids=["remote", "owner"])
@pytest.mark.parametrize("mode", ["", "_trust", "_trust_reads", "yolo"])
@pytest.mark.parametrize("meanwhile", [False, True], ids=["before", "while_it_runs"])
async def test_the_real_turn_asks_on_no_mode_and_not_on_one(tmp_path, key, mode, meanwhile) -> None:
    """The mode is on as the turn starts, or the owner turns it on once it was admitted."""
    state, engine = app_turn_tests._runner_state(tmp_path)
    slot = app_turn_tests._slot(key)
    slot._member_approval_seeded = True

    def _turn_on() -> None:
        if mode == "yolo":
            state.enable_yolo()
        elif mode:
            setattr(slot, mode, True)

    stream = app_turn_tests._set_stream

    def _set_stream(client, events):
        stream(client, events)
        inner = client.stream

        def _stream(*args, **kwargs):
            _turn_on()
            return inner(*args, **kwargs)

        client.stream = _stream

    with pytest.MonkeyPatch.context() as patched:
        if meanwhile:
            patched.setattr(app_turn_tests, "_set_stream", _set_stream)
        else:
            _turn_on()
        await app_turn_tests._one_permission_turn(state, engine, slot)
    asked = [m for m in slot.messages if m.get("role") == "permission"]
    assert (engine.approve_tool.await_count, len(asked)) == ((1, 0) if mode else (0, 1))


@pytest.mark.asyncio
async def test_the_owners_chat_keeps_its_own_mode_after_a_remote_turn(client, modes) -> None:
    chat = client.state.get_or_create_slot("chat-9")
    assert (await _ask_remote(client))[0].status == 200
    assert modes.ran == [ON_TRUST]
    assert (chat._trust, chat._trust_reads) == (False, False)


@pytest.mark.asyncio
@pytest.mark.parametrize("pressed", [_REMOTE_SLOT, "chat-9", None])
async def test_the_owners_trust_answers_its_waiting_card_as_any_chats(tmp_path, pressed) -> None:
    """A press on one chat answers the card that waits there, a press on all chats each."""
    state = _make_state(tmp_path)
    waiting = {}
    for key in (_REMOTE_SLOT, "chat-9"):
        slot = state.get_or_create_slot(key)
        waiting[key] = slot._approval_futures["call-1"] = asyncio.get_running_loop().create_future()
    body = {"mode": "trust", **({"slot": pressed} if pressed else {})}
    async with TestClient(TestServer(_make_app(state))) as http:
        response = await http.post("/api/chat/mode", json=body)
        assert response.status == 200, await response.text()
    reached = {pressed} if pressed else set(waiting)
    assert {key for key, future in waiting.items() if future.done()} == reached
    assert {
        key for key in waiting if tool_approval._slot_is_trusted(state.get_slot(key))
    } == reached


#: What turns a mode on, or keeps a yes for later calls, on the dashboard.
MODE_ROUTES = (
    ("POST", "/api/chat/mode"),
    ("POST", "/api/chat/all-chats-mode"),
    ("POST", "/api/chat/yolo-scope"),
    ("PATCH", "/api/chat/slots/{slot}/mode"),
    ("POST", "/api/chat/slots/{slot}/approve"),
)


@pytest.mark.asyncio
@pytest.mark.parametrize("route", MODE_ROUTES, ids=" ".join)
async def test_it_turns_no_mode_on(gateway, route) -> None:
    """With every scope, on either port. The control: the dashboard serves the route."""
    method, path = route
    dashboard = web.Application()
    sessions.register(dashboard)
    assert route in {(r.method, r.resource.canonical) for r in dashboard.router.routes()}
    token = await _token(gateway, await _made(gateway))
    for at_entry in (True, False):
        resp = await _send(gateway, method, _concrete(path), at_entry=at_entry, token=token)
        assert resp.status in (401, 403, 404)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [
        {"decision": "always"},
        {"decision": "allow_always"},
        {"decision": "trust"},
        {"decision": "allow", "always": True},
        {"decision": "allow", "scope": "session"},
    ],
    ids=json.dumps,
)
async def test_its_answer_is_kept_for_no_later_call(client, body) -> None:
    running = await _running(client, _ask_remote)
    future, approval_id = await _approval(client, running)
    path = f"{APPROVAL}/{approval_id}/decision"
    refused = await client.post(path, json=body, headers=AS_REMOTE)
    assert (refused.status, future.done()) == (400, False)
    # The one yes it has answers this call alone.
    allowed = await client.post(path, json={"decision": "allow"}, headers=AS_REMOTE)
    assert (allowed.status, future.result()) == (200, "approved")
    assert (running.slot._trust, running.slot._trust_reads) == (False, False)
    assert session_approvals.kinds_of(running.slot) == frozenset()
    await running.release()


@pytest.mark.asyncio
async def test_it_cannot_allow_what_a_security_rule_refused(client) -> None:
    """The card of a denied command, one held for a person included, is the dashboard's."""
    running = await _running(client, _ask_remote)
    mark = {deny_override.DENY_OVERRIDE_META_KEY: "mkfs.*"}
    future = _native(client.state, "rid", slot_key=running.slot.key, **mark)
    (waiting,) = (await (await client.get(APPROVAL, headers=AS_REMOTE)).json())["data"]
    path = f"{APPROVAL}/{waiting['id']}/decision"
    answered = await client.post(path, json={"decision": "allow"}, headers=AS_REMOTE)
    assert await _code(answered) == (403, "approval_requires_dashboard")
    assert not future.done()
    await running.release()


@pytest.mark.asyncio
@pytest.mark.parametrize("asked", [turn_tests.ASK, BACKGROUND], ids=["foreground", "background"])
async def test_the_session_is_closed_when_the_turn_ends(client, asked) -> None:
    """Its engine goes with it, and so does what the engine started for the turn. The
    control: the owner's own turn leaves its session to the idle sweep."""
    client.state.sessions.destroy = destroy = AsyncMock()
    assert (await turn_tests._ask(client))[0].status == 200
    assert not turn_tests.responses._RELEASING
    destroy.assert_not_awaited()
    assert (await _ask_remote(client, asked))[0].status == 200
    await async_wait_until(lambda: len(client.turn.entered) == 2, describe=lambda: "not run")
    key = client.turn.entered[-1]["slot"].key
    assert key.startswith("resp-r-")
    await async_wait_until(lambda: destroy.await_count == 1, describe=lambda: "not closed")
    destroy.assert_awaited_once_with(f"dashboard:{key}")


@pytest.mark.asyncio
async def test_a_later_turn_has_the_turns_before_it_after_their_session_closed(client) -> None:
    """What a turn is told comes from the saved conversation, never from the old session."""
    client.state.sessions.destroy = destroy = AsyncMock()
    _response, first = await _ask_remote(client)
    await async_wait_until(lambda: destroy.await_count == 1, describe=lambda: "not closed")
    later = {**turn_tests.ASK, "input": "and then?", "previous_response_id": first["id"]}
    response, second = await _ask_remote(client, later)
    assert (response.status, second["conversation"]) == (200, first["conversation"]), second
    before, after = client.turn.entered
    assert before["slot"].key != after["slot"].key
    assert "[Previous user message] hello" in after["message"]
    assert "[Previous assistant response] Done." in after["message"]


@pytest.mark.asyncio
async def test_an_apps_session_stays_open_when_its_turn_ends(app_client) -> None:
    """The owner's own turn is the control in the test of the close above."""
    app_client.state.sessions.destroy = destroy = AsyncMock()
    response, body = await grant_tests._ask(app_client)
    assert response.status == 200, body
    # A close is in this set from before the answer until it is done.
    assert not turn_tests.responses._RELEASING
    destroy.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("remote", [False, True])
async def test_a_turn_sets_no_later_wake(remote) -> None:
    """A wake would open its session again, also after a revoke."""
    key = _REMOTE_SLOT if remote else "resp-1"
    slot = SimpleNamespace(
        key=key, workspace="default", mode="", memory_mode="persistent", is_closing=False
    )
    service = nudge_tests.RecordingSvc()
    _loop, error, status = await nudge_tests.authorize_and_add_nudge(
        svc=service,
        state=nudge_tests._state(slots={key: slot}),
        slot_key=key,
        message="look again",
        source="mcp-directive",
        initiator_slot_key=key,
    )
    assert (len(service.added), status) == ((0, 403) if remote else (1, 200)), error


@pytest.mark.asyncio
async def test_a_tool_a_hook_approves_runs_without_asking(tmp_path) -> None:
    """The limit of the rule above: what the owner approved in advance does not ask."""
    builder = MagicMock()
    builder.hooks.on_tool_call.return_value = ToolHookResult(action=TOOL_AUTO_APPROVE)
    builder.build_message.return_value = ("hello", None)
    state, engine = app_turn_tests._runner_state(tmp_path, context_builder=builder)
    slot = app_turn_tests._slot(_REMOTE_SLOT)
    slot._member_approval_seeded = True
    await app_turn_tests._one_permission_turn(state, engine, slot)
    engine.approve_tool.assert_awaited_once_with("req-cov-1")
    assert not [m for m in slot.messages if m.get("role") == "permission"]


@pytest.mark.asyncio
async def test_a_grant_stopped_after_the_request_was_read_starts_no_turn(
    client, held, monkeypatch
) -> None:
    """The check once the body is in has passed; the one before the turn's records has not."""
    audit = turn_tests.responses._audit

    async def _audited(*args, **kwargs):
        await audit(*args, **kwargs)
        held.stopped.add(CREDENTIAL.grant_id)

    monkeypatch.setattr(turn_tests.responses, "_audit", _audited)
    made = Mock(wraps=client.app[CONVERSATIONS_KEY].create)
    client.app[CONVERSATIONS_KEY].create = made
    response, body = await _ask_remote(client)
    assert (response.status, body["error"]["code"]) == (401, "token_revoked")
    assert client.turn.entered == []
    assert client.app[STORE_KEY].live == {}
    made.assert_not_called()  # nor a conversation, which the instance streams announce


@pytest.mark.asyncio
@pytest.mark.parametrize("removable", [True, False])
async def test_a_grant_stopped_while_its_conversation_was_made_leaves_none(
    client, held, monkeypatch, removable
) -> None:
    kept = client.app[CONVERSATIONS_KEY]
    create = kept.create
    made: list[str] = []

    def _created(*args, **kwargs):
        record = create(*args, **kwargs)
        made.append(record["id"])
        held.stopped.add(CREDENTIAL.grant_id)
        return record

    monkeypatch.setattr(kept, "create", _created)
    if not removable:
        monkeypatch.setattr(kept, "delete", Mock(side_effect=OSError("the disk is full")))
    response, body = await _ask_remote(client)
    assert (response.status, body["error"]["code"]) == (401, "token_revoked")
    assert client.turn.entered == []
    (conversation_id,) = made
    assert kept._path(conversation_id).exists() is not removable
    assert not kept.is_busy(conversation_id)


@pytest.mark.asyncio
async def test_a_grant_stopped_before_a_later_turn_keeps_the_callers_conversation(
    client, held, monkeypatch
) -> None:
    kept = client.app[CONVERSATIONS_KEY]
    # Both turns read one time, so the record is compared on what the refused turn
    # writes to it and not on the second each turn ran in.
    now = time.time()
    monkeypatch.setattr(kept, "clock", lambda: now)
    response, first = await _ask_remote(client)
    assert response.status == 200, first
    (record,) = kept._dir().glob("conv_*")
    before = record.read_bytes()
    audit = turn_tests.responses._audit

    async def _audited(*args, **kwargs):
        await audit(*args, **kwargs)
        held.stopped.add(CREDENTIAL.grant_id)

    monkeypatch.setattr(turn_tests.responses, "_audit", _audited)
    later = {**turn_tests.ASK, "previous_response_id": first["id"]}
    response, body = await _ask_remote(client, later)
    assert (response.status, body["error"]["code"]) == (401, "token_revoked")
    assert record.read_bytes() == before


@pytest.mark.asyncio
async def test_a_grant_stopped_while_the_request_was_read_reads_and_keeps_nothing(
    client, held, monkeypatch
) -> None:
    """Neither the answer of an earlier request nor a conversation kept for longer."""
    keyed = {**AS_REMOTE, "Idempotency-Key": "k1"}
    response, first = await turn_tests._ask(client, headers=keyed)
    assert response.status == 200, first
    continued = Mock(wraps=turn_tests.responses._continued)
    monkeypatch.setattr(turn_tests.responses, "_continued", continued)
    held.stopped.add(CREDENTIAL.grant_id)
    later = {**turn_tests.ASK, "previous_response_id": first["id"]}
    for body, headers in ((turn_tests.ASK, keyed), (later, AS_REMOTE)):
        response, answered = await turn_tests._ask(client, body, headers=headers)
        assert (response.status, answered["error"]["code"]) == (401, "token_revoked")
    continued.assert_not_called()
    assert len(client.turn.entered) == 1


@pytest.mark.asyncio
async def test_a_revoke_stops_the_running_turn_and_its_approval(client) -> None:
    running = await _running(client, _ask_remote)
    future, _approval_id = await _approval(client, running)
    revoked = await client.delete(f"{GRANTS}/{CREDENTIAL.grant_id}", headers=turn_tests.AS_OWNER)
    assert revoked.status == 200
    assert (await running.answer())["status"] == "cancelled"
    assert future.result() == "rejected_once"


@pytest.mark.asyncio
async def test_a_request_let_in_before_a_renewal_starts_no_turn(client, held) -> None:
    held.renewals = 1
    response, body = await _ask_remote(client)
    assert (response.status, body["error"]["code"]) == (401, "token_revoked")
    assert client.turn.entered == []
    held.credential = _with(renewals=1)
    assert (await _ask_remote(client))[0].status == 200


def _unreadable() -> float:
    raise OSError("the record cannot be read")


@pytest.fixture
def end_clock(monkeypatch) -> SimpleNamespace:
    """The clock the wait for a grant's end reads, moved by the test, and no wait between reads."""
    clock = SimpleNamespace(now=time.time())
    monkeypatch.setattr(crew_api_responses, "time", SimpleNamespace(time=lambda: clock.now))
    monkeypatch.setattr(crew_api_responses, "_END_READ_SECS", 0)
    return clock


@pytest.mark.asyncio
@pytest.mark.parametrize("readable", [True, False])
async def test_the_grants_end_stops_the_running_turn(client, held, end_clock, readable) -> None:
    reads: list[float] = []

    def _ends_at() -> float:
        reads.append(end_clock.now)
        return CREDENTIAL.expires_at if readable else _unreadable()

    held.ends_at = _ends_at
    running = await _running(client, _ask_remote)
    await async_wait_until(lambda: len(reads) >= 2, describe=lambda: "the end is not read again")
    assert running.stops == []
    end_clock.now = CREDENTIAL.expires_at
    await async_wait_until(lambda: bool(running.stops), describe=lambda: "no stop at expiry")
    assert (await running.answer())["status"] == "cancelled"


@pytest.mark.asyncio
@pytest.mark.parametrize("moved", [-DAY / 2, DAY])
async def test_a_turn_stops_at_the_new_end_of_a_renewed_grant(
    client, held, end_clock, moved
) -> None:
    """A renewal may bring the end nearer as well as move it away."""
    new_end = CREDENTIAL.expires_at + moved
    reads: list[float] = []

    def _ends_at() -> float:
        reads.append(end_clock.now)
        return new_end

    held.ends_at = _ends_at
    running = await _running(client, _ask_remote)
    await async_wait_until(lambda: bool(reads), describe=lambda: "the end is not read")
    end_clock.now = new_end - 1
    await async_wait_until(lambda: reads[-1] == new_end - 1, describe=lambda: "no later read")
    assert running.stops == []
    end_clock.now = new_end
    await async_wait_until(lambda: bool(running.stops), describe=lambda: "no stop at the new end")
    assert (await running.answer())["status"] == "cancelled"


@pytest.mark.asyncio
async def test_an_approval_is_not_answered_once_the_grant_has_ended(client, held) -> None:
    """The token was good when the request came in; the grant ended before the answer."""
    running = await _running(client)  # the owner's own turn
    future, approval_id = await _approval(client, running)
    held.credential = _with(expires_at=time.time() - 1)
    answered = await client.post(
        f"{APPROVAL}/{approval_id}/decision", json={"decision": "allow"}, headers=AS_REMOTE
    )
    assert (answered.status, (await answered.json())["error"]["code"]) == (401, "token_revoked")
    assert not future.done()
    await running.release()


@pytest.mark.asyncio
async def test_another_callers_revoke_and_cancel_leave_the_turn(client) -> None:
    running = await _running(client, _ask_remote)
    cancel = f"/v1/responses/{running.id}/cancel"
    assert (await client.post(cancel, headers=turn_tests.AS_OWNER)).status == 404
    assert (
        await client.delete(f"{GRANTS}/grt_other000000001", headers=turn_tests.AS_OWNER)
    ).status == 200
    assert running.stops == []
    assert (await client.post(cancel, headers=AS_REMOTE)).status == 200
    assert (await running.answer())["status"] == "cancelled"


@pytest.mark.asyncio
@pytest.mark.parametrize("synced", [True, False])
@pytest.mark.parametrize("how", ["pause", "revoke"])
async def test_a_written_stop_ends_the_running_turn(
    client, held, tmp_path, monkeypatch, how, synced
) -> None:
    """Also when the stop was written and its sync failed: that call stops the turn."""
    rows = Mock(spec=["log_api_access"])
    monkeypatch.setattr(la, "sel", lambda: rows)
    monkeypatch.setattr(entry, "sel", lambda: rows)
    store = la.LocalAuthorization(tmp_path / "local-grants" / "state.json", b"k" * 32)
    monkeypatch.setattr(la, "gateway_local_authorization", lambda: store)
    terms = entry.EntryTerms("Night runner", ALL, [], {}, kind=la.KIND_OWNER_REMOTE)
    grant = entry.create(store, terms, caller=OWNER)[0]
    held.credential = _with(grant_id=grant["grant_id"], expires_at=float(grant["expires_at"]))
    running = await _running(client, _ask_remote)

    async def stop():
        path = f"{GRANTS}/{grant['grant_id']}"
        if how == "revoke":
            return await client.delete(path, headers=turn_tests.AS_OWNER)
        return await client.patch(path, json={"status": "paused"}, headers=turn_tests.AS_OWNER)

    if not synced:
        with monkeypatch.context() as patch:
            patch.setattr(la, "fsync_dir", Mock(side_effect=OSError("the disk is full")))
            assert (await stop()).status == 503
        assert len(running.stops) == 1
    assert (await stop()).status == 200
    assert len(running.stops) == 1
    assert (await running.answer())["status"] == "cancelled"


@pytest.fixture
def made_on(client, monkeypatch) -> list[int]:
    """The thread of each call that makes the grants' store, which reads files."""
    threads: list[int] = []
    make = la.gateway_local_authorization

    def _make():
        threads.append(threading.get_ident())
        return make()

    monkeypatch.setattr(la, "gateway_local_authorization", _make)
    return threads


@pytest.mark.asyncio
async def test_a_turn_start_makes_the_store_off_the_loop(client, made_on) -> None:
    assert (await _ask_remote(client))[0].status == 200
    assert made_on and threading.get_ident() not in made_on


@pytest.mark.asyncio
async def test_an_approval_answer_makes_the_store_off_the_loop(client, made_on) -> None:
    running = await _running(client)  # the owner's own turn
    _future, approval_id = await _approval(client, running)
    made_on.clear()
    answered = await client.post(
        f"{APPROVAL}/{approval_id}/decision", json={"decision": "allow"}, headers=AS_REMOTE
    )
    assert answered.status == 200, await answered.text()
    assert made_on and threading.get_ident() not in made_on
    await running.release()


@pytest.mark.asyncio
async def test_the_expiry_watch_makes_the_store_off_the_loop(
    client, held, end_clock, made_on
) -> None:
    held.ends_at = lambda: CREDENTIAL.expires_at
    running = await _running(client, _ask_remote)
    made_on.clear()
    await async_wait_until(lambda: len(made_on) >= 2, describe=lambda: "the end is not read")
    assert threading.get_ident() not in made_on
    await running.release()


@pytest.mark.asyncio
@pytest.mark.parametrize("stopped", [False, True])
async def test_it_answers_an_approval_unless_its_grant_was_stopped(client, held, stopped) -> None:
    running = await _running(client)  # the owner's own turn
    future, approval_id = await _approval(client, running)
    if stopped:
        held.stopped.add(CREDENTIAL.grant_id)
    answered = await client.post(
        f"{APPROVAL}/{approval_id}/decision", json={"decision": "allow"}, headers=AS_REMOTE
    )
    body = await answered.json()
    if stopped:
        assert (answered.status, body["error"]["code"]) == (401, "token_revoked")
        assert not future.done()
    else:
        assert answered.status == 200, body
        assert future.done()
        assert body["decided_by"]["principal"] == SOURCE
    await running.release()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["workflow", "spawn"])
async def test_it_reads_and_answers_the_approval_of_a_start(client, kind) -> None:
    """The terms the owner reads name these starts (``cli_grants_held._REMOTE_MEANS``)."""
    gateway = _make_gateway()
    gateway.dashboard_state = client.state
    gateway._dashboard_client_attached = lambda: True  # with none the start is refused, not listed
    # As ``subagent_wiring`` builds it for a sub-agent's start and a workflow's.
    ask = gateway._interactive_approval(
        "subagent", slot_resolver=lambda _request_id: "", raise_when_unreachable=True
    )
    title = f"{kind}: tidy the notes"
    event = LLMEvent(kind="permission_request", request_id=f"{kind}:0a1b2c3d", title=title)
    start = asyncio.ensure_future(ask(event))
    await async_wait_until(
        lambda: start.done() or bool(client.state._pending_approvals),
        describe=lambda: "the start asked nobody",
    )
    listed = await client.get(APPROVAL, headers=AS_REMOTE)
    (waiting,) = (await listed.json())["data"]
    assert waiting["tool"] == title
    answered = await client.post(
        f"{APPROVAL}/{waiting['id']}/decision", json={"decision": "allow"}, headers=AS_REMOTE
    )
    assert answered.status == 200, await answered.text()
    assert await start is True


# ── Bots ─────────────────────────────────────────────────────────────────────

NEW = "night-bot"
TERMS = {"approval_mode": "normal", "model": "claude-sonnet-4", "description": "Runs"}


def _as(credential, handler):
    async def _served(request):
        _publish(request, credential)
        return await handler(request)

    return _served


def _bots(bot, method, name, body=None, credential=CREDENTIAL, suffix="", go=None):
    """One Bot route, as *credential* or as the owner when it is ``None``. *go* sends the
    request in place of the plain one."""
    routes = [
        (m, p, h if credential is None else _as(credential, h))
        for m, p, h in bot_tests._owner_routes()
    ]
    create = ("POST", "/api/agents", handlers.api_kirocrew_agents_create)

    async def plain(client):
        sent = await client.request(
            method, BOT.format(slug=name) + suffix, json=body, headers={"X-Test-Auth": "owner"}
        )
        return sent.status, await sent.json()

    return run_guide_app(
        go or plain, bot["state"], extra_routes=[*bot_tests.TWINS, create, *routes]
    )


def _refusal(answered) -> tuple[int, str, str | None]:
    status, body = answered
    return status, body["error"]["code"], body["error"].get("param")


def test_it_makes_changes_and_deletes_its_own_bot(bot) -> None:
    status, made = _bots(bot, "PUT", NEW, TERMS)
    assert status == 201, made
    stored = bot_tests._stored(NEW)
    # A new Bot runs its own copy of the default template, under its own name.
    assert (stored.source, stored.approval_mode, stored.kiro_agent) == (SOURCE, "normal", NEW)
    assert _bots(bot, "PUT", NEW, TERMS)[1]["created"] is False
    status, read = _bots(bot, "GET", made["slug"])
    assert (status, read["source"]) == (200, SOURCE)
    status, changed = _bots(bot, "PATCH", made["slug"], {"display_name": "Night"})
    assert status == 200, changed
    assert bot_tests._stored(NEW).display_name == "Night"
    status, gone = _bots(bot, "DELETE", made["slug"])
    assert status == 200, gone
    assert bot_tests._stored(NEW) is None


@pytest.mark.parametrize("method", ["PATCH", "DELETE"])
def test_a_bot_it_did_not_make_is_403_and_stays_as_it_was(bot, method) -> None:
    before = bot_tests._stored(ORDINARY)
    body = {"description": "taken"} if method == "PATCH" else None
    assert _refusal(_bots(bot, method, bot["slug"], body)) == (403, "insufficient_scope", "slug")
    assert bot_tests._stored(ORDINARY) == before
    # Another credential's Bot is no more its own than the owner's.
    made = _bots(bot, "PUT", NEW, TERMS)[1]
    other = _with(grant_id="grt_remote00000002")
    answered = _bots(bot, method, made["slug"], body, credential=other)
    assert _refusal(answered) == (403, "insufficient_scope", "slug")
    assert bot_tests._stored(NEW).description == "Runs"
    # A renewed credential keeps its grant id, so the Bot is still its own.
    assert _bots(bot, method, made["slug"], body, credential=_with(renewals=1))[0] == 200


#: How an installed App's own Bot is recorded: ``source`` is the App's name.
APP = "notes-app"


def _take_over(source: str = "user") -> None:
    """Another writer gives the Bot to someone else; its member id stays."""
    cfg = bot_tests.KiroCrewConfig.load()
    cfg.agents[NEW].source = source
    cfg.save()
    bot_tests._invalidate_config_cache()


@pytest.mark.parametrize("method", ["PATCH", "DELETE"])
def test_a_bot_an_app_made_is_403_and_stays_the_apps(bot, method) -> None:
    made = _bots(bot, "PUT", NEW, TERMS)[1]
    _take_over(APP)
    before = bot_tests._stored(NEW)
    body = {"description": "taken"} if method == "PATCH" else None
    answered = _bots(bot, method, made["slug"], body)
    assert _refusal(answered) == (403, "insufficient_scope", "slug")
    assert bot_tests._stored(NEW) == before


@pytest.mark.parametrize("credential", [CREDENTIAL, None], ids=["remote", "owner"])
@pytest.mark.parametrize("source", ["user", APP])
@pytest.mark.parametrize("lock", ["gateway", "file"])
@pytest.mark.parametrize("method", ["PATCH", "DELETE"])
def test_a_bot_taken_over_after_the_check_is_not_written(
    bot, monkeypatch, method, lock, source, credential
) -> None:
    """The change lands after ``_not_its_bot`` passed, before the write takes the *lock*:
    the gateway's own, or the one on the file. The control: the owner's write goes on."""
    made = _bots(bot, "PUT", NEW, TERMS)[1]
    if lock == "gateway":
        check = crew_api_owner_bot_config._not_its_bot

        async def _checked(request, agent):
            refused = await check(request, agent)
            _take_over(source)
            return refused

        monkeypatch.setattr(crew_api_owner_bot_config, "_not_its_bot", _checked)
    else:
        name = "persist_member_config" if method == "PATCH" else "update_config_locked"
        write = getattr(handlers.agents, name)

        def _written(*args, **kwargs):
            _take_over(source)
            return write(*args, **kwargs)

        monkeypatch.setattr(handlers.agents, name, _written)
    body = {"description": "changed"} if method == "PATCH" else None
    status, answered = _bots(bot, method, made["slug"], body, credential=credential)
    stored = bot_tests._stored(NEW)
    if credential is None:
        assert status == 200, answered
        assert stored is None if method == "DELETE" else stored.description == "changed"
        return
    assert status == 409, answered
    assert answered["error"]["code"] == "changed_since_apply"
    assert (stored.source, stored.description) == (source, "Runs")


@pytest.fixture
def own(store, clock, monkeypatch) -> la.LocalCredential:
    """The credential of a grant on the real record, which :func:`_end` can end."""
    monkeypatch.setattr(entry, "sel", lambda: Mock(spec=["log_api_access"]))
    terms = entry.EntryTerms("Night runner", ALL, [], {}, None, 1, la.KIND_OWNER_REMOTE)
    grant = entry.create(store, terms, caller=OWNER)[0]
    assert grant["expires_at"] == clock.now + DAY
    return _with(grant_id=grant["grant_id"], expires_at=float(grant["expires_at"]))


def _end(how: str, store, clock, grant_id: str) -> None:
    if how == "expired":
        clock.now += DAY
        return
    assert store.revoke_grant(grant_id, caller=OWNER)
    if how == "dropped":
        # The first write after the revoked grant's last token drops it, the next one had it
        # in no record at all.
        clock.now += la.ACCESS_TTL_SECS + 1
        for name in ("one", "two"):
            entry.create(
                store, entry.EntryTerms(name, ["bots:read"], [], {}, None, 1), caller=OWNER
            )


def _on_disk() -> dict[str, bytes | None]:
    """The Bot config, each Bot's own agent file and every memory store and workspace."""
    from kiro_crew.config.loader import config_path
    from kiro_crew.config.paths import mate_agents_dir
    from kiro_crew.memory_stores import memory_stores_root

    held: dict[str, bytes | None] = {"config": config_path().read_bytes()}
    held.update((str(p), p.read_bytes()) for p in mate_agents_dir().glob("*.json"))
    # Each store's directory; the root's own dot entries (a lock, the backups) are no Bot's.
    held.update((str(p), None) for p in memory_stores_root().glob("[!.]*"))
    held.update((str(p), None) for p in (config_path().parent / "workspaces").glob("*"))
    return held


def _bots_with_a_slow_body(bot, monkeypatch, method, name, body, credential, meanwhile):
    """:func:`_bots`, with *meanwhile* run once the route reads the body, before its end."""
    from kiro_crew.dashboard.handlers import _shared

    reading: list[asyncio.Event] = []
    owner, reads = (
        (_shared, "read_capped_body")
        if method == "PUT"
        else (crew_api_owner_bot_config, "_overlay_refusal")
    )
    step = getattr(owner, reads)

    async def _reached(*args, **kwargs):
        # The check on whose Bot it is has passed; the body is read next.
        reading[0].set()
        return await step(*args, **kwargs)

    monkeypatch.setattr(owner, reads, _reached)

    async def _sent():
        raw = json.dumps(body).encode()
        yield raw[:5]
        await reading[0].wait()
        meanwhile()
        yield raw[5:]

    async def go(client):
        reading.append(asyncio.Event())
        sent = await client.request(
            method,
            BOT.format(slug=name),
            data=_sent(),
            headers={"X-Test-Auth": "owner", "Content-Type": "application/json"},
        )
        return sent.status, await sent.json()

    return _bots(bot, method, name, credential=credential, go=go)


@pytest.mark.parametrize("how", ["revoked", "dropped", "expired"])
@pytest.mark.parametrize("method", ["PUT", "PATCH"])
def test_a_grant_ended_while_the_body_arrives_writes_no_bot(
    bot, store, clock, own, monkeypatch, method, how
) -> None:
    name, body = NEW, TERMS
    if method == "PATCH":
        name, body = _bots(bot, "PUT", NEW, TERMS, credential=own)[1]["slug"], {"description": "x"}
    before = _on_disk()
    answered = _bots_with_a_slow_body(
        bot, monkeypatch, method, name, body, own, lambda: _end(how, store, clock, own.grant_id)
    )
    assert answered[0] == 401, answered
    assert _refusal(answered) == (401, "token_revoked", None)
    assert _on_disk() == before


def test_a_grant_ended_while_the_body_arrives_reads_no_bot(
    bot, store, clock, own, monkeypatch
) -> None:
    """A ``PUT`` of a Bot that is there answers with its name and slug."""
    assert _bots(bot, "PUT", NEW, TERMS, credential=own)[0] == 201
    answered = _bots_with_a_slow_body(
        bot,
        monkeypatch,
        "PUT",
        NEW,
        TERMS,
        own,
        lambda: _end("revoked", store, clock, own.grant_id),
    )
    assert _refusal(answered) == (401, "token_revoked", None)


@pytest.mark.parametrize("how", ["revoked", "dropped", "expired"])
@pytest.mark.parametrize("method", ["PUT", "PATCH", "DELETE"])
def test_a_grant_ended_right_before_the_locked_write_writes_no_bot(
    bot, store, clock, own, monkeypatch, method, how
) -> None:
    from kiro_crew.config import loader

    name = NEW
    if method != "PUT":
        name = _bots(bot, "PUT", NEW, TERMS, credential=own)[1]["slug"]
    before = _on_disk()
    # The writers reach the file through this one step; the delete binds its own name.
    owner = handlers.agents if method == "DELETE" else loader
    write = owner.update_config_locked
    ended: list[str] = []

    def _write(*args, **kwargs):
        if not ended:
            ended.append(how)
            _end(how, store, clock, own.grant_id)
        return write(*args, **kwargs)

    monkeypatch.setattr(owner, "update_config_locked", _write)
    body = {"PUT": TERMS, "PATCH": {"description": "x"}, "DELETE": None}[method]
    answered = _bots(bot, method, name, body, credential=own)
    assert answered[0] == 401, answered
    assert _refusal(answered) == (401, "token_revoked", None)
    assert ended
    assert _on_disk() == before


@pytest.mark.parametrize("method", ["PUT", "PATCH", "DELETE"])
def test_the_owners_own_bot_write_asks_no_grant(bot, own, monkeypatch, method) -> None:
    name = NEW
    if method != "PUT":
        name = _bots(bot, "PUT", NEW, TERMS, credential=own)[1]["slug"]
    asked = Mock(side_effect=AssertionError("no grant is asked for the owner"))
    monkeypatch.setattr(la, "gateway_local_authorization", asked)
    body = {"PUT": {**TERMS, "kiro_agent": "kirocrew"}, "PATCH": {"description": "x"}}.get(method)
    status, answered = _bots(bot, method, name, body, credential=None)
    assert status == (201 if method == "PUT" else 200), answered
    asked.assert_not_called()


#: Every field a Bot route takes or a Bot's record holds, and whether the credential may
#: set it. A field added to either place fails the next test until a person sorts it here,
#: and is refused meanwhile.
ALLOWED_FIELDS = {"display_name", "description", "model", "approval_mode"}
REFUSED_FIELDS = {
    # runs something, adds a tool or names a place
    "kiro_agent",
    "expected_kiro_agent",
    "acp_backend",
    "workspace",
    "triggers",
    "worker_model",
    "worker_reasoning_effort",
    "max_workers",
    "worker_conducts",
    # the gateway's own record of who made it
    "source",
    # the owner's own view and tuning
    "expected_approval_mode",
    "starters",
    "avatar",
    "reasoning_effort",
    "autocompact_pct",
    "session_color",
    "starred",
    "star_order",
    "dashboard_card_send",
    "show_sessions_in_list",
}


def test_every_bot_field_a_route_takes_is_sorted() -> None:
    taken = crew_api_owner_bot_config.PATCH_FIELDS | crew_api_owner_bot_register.REGISTER_FIELDS
    assert taken == ALLOWED_FIELDS | REFUSED_FIELDS
    assert crew_api_owner_remote.BOT_FIELDS == ALLOWED_FIELDS


@pytest.mark.parametrize("creating", [True, False])
def test_every_other_field_is_refused_one_nobody_knows_yet_included(creating) -> None:
    held = {f.name for f in dataclass_fields(KiroCrewAgentConfig)}
    for name in (
        held | REFUSED_FIELDS | {"hooks", "mcp_servers", "a_later_field"}
    ) - ALLOWED_FIELDS:
        found = crew_api_owner_remote.bot_fields_refusal(
            {"approval_mode": "normal", name: "x"}, creating=creating
        )
        assert found is not None and (found[0], found[2]) == (403, name)


@pytest.mark.parametrize("field", sorted(REFUSED_FIELDS))
def test_a_refused_field_makes_and_changes_nothing(bot, field) -> None:
    body = {**TERMS, field: "x"}
    assert _refusal(_bots(bot, "PUT", NEW, body)) == (403, "insufficient_scope", field)
    assert bot_tests._stored(NEW) is None


@pytest.mark.parametrize("mode", ["trust", "trust_reads", "", None, "Normal"])
def test_no_mode_but_normal_is_given(bot, mode) -> None:
    body = {**TERMS, "approval_mode": mode}
    refused = (403, "insufficient_scope", "approval_mode")
    assert _refusal(_bots(bot, "PUT", NEW, body)) == refused
    made = _bots(bot, "PUT", NEW, TERMS)[1]
    assert _refusal(_bots(bot, "PATCH", made["slug"], {"approval_mode": mode})) == refused
    assert bot_tests._stored(NEW).approval_mode == "normal"


def test_a_create_must_name_its_mode(bot) -> None:
    answered = _bots(bot, "PUT", NEW, {"model": "claude-sonnet-4"})
    assert _refusal(answered) == (400, "invalid_request", "approval_mode")
    assert bot_tests._stored(NEW) is None


def test_the_avatar_route_stays_the_owners(bot) -> None:
    assert _refusal(_bots(bot, "POST", bot["slug"], suffix="/avatar"))[:2] == (403, "owner_only")
