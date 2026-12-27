"""Entry grants: the owner makes one, an app on another machine trades it for a token.

The gateway fixture serves the real Crew API route table behind the relay-path rule, the
relay-header strip, the entry gate and token auth, on the gateway's own port and on the
entry port (``test_entry_gate._two_ports``). The owner makes the grant on the gateway's
own port with its bearer; the app trades the secret on the entry port, as it would
through the proxy in front of it.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import pytest_asyncio
import test_crew_api_app_credential as kit
from aiohttp.test_utils import make_mocked_request
from test_entry_gate import _two_ports
from token_auth_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _session_token,
    clear_nonces,
)

from kiro_crew import platform_compat
from kiro_crew.dashboard import (
    create_rate_limit,
    crew_api_auth,
    crew_api_entry_grants,
    crew_api_grant_requests,
)
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard import local_authorization_entry as entry
from kiro_crew.dashboard.token_auth import token_auth_middleware

# The fixtures of the app credential tests, registered here under their own names.
audit, clock, store = kit.audit, kit.clock, kit.store
_grant = kit._grant

OWNER = "owner"
GRANTS = "/v1/crew/owner/grants"
TOKEN = "/v1/crew/token"
FORM = {"Content-Type": "application/x-www-form-urlencoded"}
ENTRY_HOST = {"Host": "127.0.0.1"}


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _send(gateway, path: str, *, entry: bool, method: str = "GET", headers=None, data=None):
    return await gateway.client.session.request(
        method, gateway.url(path, entry=entry), headers=headers, data=data, allow_redirects=False
    )


@pytest.fixture
def sel_rows(monkeypatch, audit):
    """Every audit row the two new modules write, beside the app credential's."""
    rows = Mock(spec=["log_api_access"])
    monkeypatch.setattr(entry, "sel", lambda: rows)
    monkeypatch.setattr(crew_api_entry_grants, "sel", lambda: rows)
    return rows


@pytest_asyncio.fixture
async def gateway(monkeypatch, store, sel_rows):
    async for served in _two_ports(monkeypatch, token_auth_middleware()):
        served.store = store
        served.rows = sel_rows
        yield served


async def _create(gateway, body=None, headers=None):
    sent = {"kind": "entry", "client_name": "Ticket desk", "scopes": ["responses:write"]}
    if body is not None:
        sent = body
    return await _send(
        gateway,
        GRANTS,
        entry=False,
        method="POST",
        headers={
            **_bearer(_session_token(OWNER)),
            "Content-Type": "application/json",
            **(headers or {}),
        },
        data=json.dumps(sent),
    )


async def _made(gateway, **body) -> dict:
    resp = await _create(
        gateway,
        {"kind": "entry", "client_name": "Ticket desk", "scopes": ["responses:write"], **body},
    )
    assert resp.status == 201, await resp.text()
    return await resp.json()


async def _exchange(
    gateway, client_id: str, secret: str, *, entry_port=True, headers=None, form=None
):
    data = (
        form
        if form is not None
        else (f"grant_type=client_credentials&client_id={client_id}&client_secret={secret}")
    )
    return await _send(
        gateway,
        TOKEN,
        entry=entry_port,
        method="POST",
        headers={**FORM, **(ENTRY_HOST if entry_port else {}), **(headers or {})},
        data=data,
    )


async def _call(gateway, path: str, token: str, *, entry_port=True):
    return await _send(
        gateway,
        path,
        entry=entry_port,
        headers={**_bearer(token), **(ENTRY_HOST if entry_port else {})},
    )


async def _code(resp) -> str:
    return (await resp.json())["error"]["code"]


# ── the owner makes a grant ──────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_owner_makes_an_entry_grant_and_sees_its_secret_once(gateway) -> None:
    made = await _made(gateway, expires_in_days=30)
    grant = made["grant"]
    assert grant["kind"] == "entry"
    assert grant["scopes"] == ["responses:write"]
    assert grant["status"] == "active"
    assert grant["expires_at"] - grant["created_at"] == 30 * 24 * 3600
    assert entry.CLIENT_ID_RE.match(made["client_id"])
    assert entry.SECRET_RE.match(made["client_secret"])
    listed = await _send(gateway, GRANTS, entry=False, headers=_bearer(_session_token(OWNER)))
    rows = (await listed.json())["data"]
    assert [(r["id"], r["kind"], r["client_id"]) for r in rows] == [
        (grant["id"], "entry", made["client_id"])
    ]
    # The record and the list keep no secret: only its digest is stored.
    stored = Path(gateway.store._path).read_text(encoding="utf-8")
    assert made["client_secret"] not in stored
    assert made["client_secret"] not in json.dumps(rows)
    assert la._digest(made["client_secret"]) in stored
    assert "public_key" not in json.loads(stored)["grants"][grant["id"]]


def test_a_wait_for_the_records_lock_takes_nothing_off_a_grants_lifetime(
    store, clock, sel_rows, monkeypatch
) -> None:
    take = platform_compat.open_lock_file

    def after_a_wait(path):
        clock.now += 9
        return take(path)

    monkeypatch.setattr(platform_compat, "open_lock_file", after_a_wait)
    terms = entry.EntryTerms("Ticket desk", ["responses:write"], [], {}, days=1)
    grant, _client_id, _secret = entry.create(store, terms, caller=OWNER)
    assert grant["created_at"] == int(clock.now)
    assert grant["expires_at"] == int(clock.now + 24 * 3600)


@pytest.mark.asyncio
async def test_a_grant_lasts_ninety_days_when_the_owner_does_not_say(gateway) -> None:
    grant = (await _made(gateway))["grant"]
    assert grant["expires_at"] - grant["created_at"] == entry.DEFAULT_DAYS * 24 * 3600


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [
        pytest.param({"client_name": "x", "scopes": ["responses:write"]}, id="no-kind"),
        pytest.param(
            {"kind": "local", "client_name": "x", "scopes": ["responses:write"]}, id="kind-local"
        ),
        pytest.param(
            {"kind": "entry", "client_name": "", "scopes": ["responses:write"]}, id="empty-name"
        ),
        pytest.param(
            {"kind": "entry", "client_name": "a\nb", "scopes": ["responses:write"]},
            id="newline-name",
        ),
        pytest.param({"kind": "entry", "client_name": "x", "scopes": []}, id="no-scope"),
        pytest.param(
            {"kind": "entry", "client_name": "x", "scopes": ["memory:read"]}, id="entitled-scope"
        ),
        pytest.param(
            {"kind": "entry", "client_name": "x", "scopes": ["grants:manage"]}, id="owner-scope"
        ),
        pytest.param(
            {"kind": "entry", "client_name": "x", "scopes": ["responses:write", "responses:write"]},
            id="scope-twice",
        ),
        pytest.param(
            {
                "kind": "entry",
                "client_name": "x",
                "scopes": ["responses:write"],
                "expires_in_days": 0,
            },
            id="days-0",
        ),
        pytest.param(
            {
                "kind": "entry",
                "client_name": "x",
                "scopes": ["responses:write"],
                "expires_in_days": 366,
            },
            id="days-366",
        ),
        pytest.param(
            {
                "kind": "entry",
                "client_name": "x",
                "scopes": ["responses:write"],
                "expires_in_days": True,
            },
            id="days-bool",
        ),
        pytest.param(
            {
                "kind": "entry",
                "client_name": "x",
                "scopes": ["responses:write"],
                "expires_in_days": 1.5,
            },
            id="days-float",
        ),
        pytest.param(
            {"kind": "entry", "client_name": "x", "scopes": ["bots:chat"], "bots": ["helper"]},
            id="bots-chat",
        ),
        pytest.param(
            {"kind": "entry", "client_name": "x", "scopes": ["chats:list"], "chat_titles": "no"},
            id="titles",
        ),
        pytest.param(
            {"kind": "entry", "client_name": "x", "scopes": ["bots:read"], "bots": ["no such bot"]},
            id="bad-bot",
        ),
        pytest.param([], id="not-an-object"),
    ],
)
async def test_terms_the_gateway_cannot_give_are_400_and_make_nothing(gateway, body) -> None:
    resp = await _create(gateway, body)
    assert resp.status == 400, await resp.text()
    assert gateway.store.grants() == []


@pytest.mark.asyncio
async def test_a_misspelt_field_is_400_and_makes_no_grant_on_the_defaults(gateway) -> None:
    resp = await _create(
        gateway,
        {
            "kind": "entry",
            "client_name": "x",
            "scopes": ["responses:write"],
            "expire_in_days": 7,
            "a_later_unknown": 1,
        },
    )
    assert resp.status == 400, await resp.text()
    # The first unknown field in sorted order is named.
    error = (await resp.json())["error"]
    assert error["code"] == "invalid_request"
    assert error["message"] == "unknown field: a_later_unknown"
    assert gateway.store.grants() == []


@pytest.mark.asyncio
async def test_a_bot_the_kiro_crew_does_not_have_is_400(gateway, monkeypatch) -> None:
    async def roster():
        return {"helper": "mem_helper"}

    monkeypatch.setattr(crew_api_entry_grants, "_existing_bots", roster)
    resp = await _create(
        gateway, {"kind": "entry", "client_name": "x", "scopes": ["bots:read"], "bots": ["other"]}
    )
    assert resp.status == 400
    made = await _made(gateway, scopes=["bots:read"], bots=["helper"])
    assert made["grant"]["bots"] == {"mode": "selected", "ids": ["helper"]}


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", ["bots:chat", "bots:wake"])
async def test_an_entry_grant_cannot_hold_a_scope_its_route_does_not_serve_it(
    gateway, monkeypatch, scope
) -> None:
    # bots:chat: an app on another machine may be a third party's product, and the rule
    # that keeps such a grant to Bots whose unasked tools are read-only is not built.
    # bots:wake: the wake route wakes Bots only for a local grant.
    async def roster():
        return {"helper": "mem_helper"}

    monkeypatch.setattr(crew_api_entry_grants, "_existing_bots", roster)
    resp = await _create(
        gateway,
        {
            "kind": "entry",
            "client_name": "x",
            "scopes": ["bots:read", scope],
            "bots": ["helper"],
        },
    )
    assert resp.status == 400
    body = await resp.json()
    assert body["error"]["code"] == "invalid_request"
    assert scope in body["error"]["message"]
    assert gateway.store.grants() == []
    assert scope not in entry.SCOPES


@pytest.mark.asyncio
async def test_a_body_over_four_kib_is_400(gateway) -> None:
    body = {"kind": "entry", "client_name": "x", "scopes": ["responses:write"], "pad": "x" * 5000}
    assert (await _create(gateway, body)).status == 400


@pytest.mark.asyncio
async def test_only_the_host_owner_makes_one_and_never_through_the_entry_port(
    gateway, store, clock
) -> None:
    app_token = _grant(store, clock)["access_token"]
    sent = json.dumps({"kind": "entry", "client_name": "x", "scopes": ["responses:write"]})
    as_app = await _send(
        gateway,
        GRANTS,
        entry=False,
        method="POST",
        headers={**_bearer(app_token), "Content-Type": "application/json"},
        data=sent,
    )
    on_entry = await _send(
        gateway,
        GRANTS,
        entry=True,
        method="POST",
        headers={
            **_bearer(_session_token(OWNER)),
            **ENTRY_HOST,
            "Content-Type": "application/json",
        },
        data=sent,
    )
    nobody = await _send(
        gateway,
        GRANTS,
        entry=False,
        method="POST",
        headers={"Content-Type": "application/json"},
        data=sent,
    )
    assert (as_app.status, on_entry.status, nobody.status) == (403, 403, 401)
    assert [g["kind"] for g in store.grants()] == ["local"]


# ── the app trades it for a token ────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_app_trades_the_secret_on_the_entry_port_and_calls_with_the_token(
    gateway,
) -> None:
    made = await _made(gateway)
    resp = await _exchange(gateway, made["client_id"], made["client_secret"])
    assert resp.status == 200, await resp.text()
    assert resp.headers["Cache-Control"] == "no-store"
    assert resp.headers["X-Request-Id"].startswith("req_")
    assert resp.headers["Crew-API-Version"]
    token = await resp.json()
    assert token["token_type"] == "Bearer"
    assert token["expires_in"] == la.ACCESS_TTL_SECS
    assert token["grant_id"] == made["grant"]["id"]
    assert "refresh_token" not in token
    # The entry port's loopback origin is no address for an app on another machine.
    assert "crew_endpoint" not in token
    own = await _call(gateway, "/v1/crew/grant", token["access_token"])
    assert own.status == 200
    assert (await own.json())["id"] == made["grant"]["id"]
    assert (await _call(gateway, "/v1/models", token["access_token"])).status == 200


@pytest.mark.asyncio
async def test_an_oauth_field_the_route_does_not_read_is_ignored(gateway) -> None:
    # RFC 6749 section 3.2: a token endpoint ignores parameters it does not know, so a
    # client library that adds scope is served the grant's own scope.
    made = await _made(gateway)
    form = (
        f"grant_type=client_credentials&client_id={made['client_id']}"
        f"&client_secret={made['client_secret']}&scope=grants:manage"
    )
    resp = await _exchange(gateway, "", "", form=form)
    assert resp.status == 200, await resp.text()
    assert (await resp.json())["scope"] == "responses:write"


@pytest.mark.asyncio
async def test_an_entry_token_is_401_off_the_entry_port(gateway) -> None:
    made = await _made(gateway)
    token = (await (await _exchange(gateway, made["client_id"], made["client_secret"])).json())[
        "access_token"
    ]
    assert (await _call(gateway, "/v1/crew/grant", token, entry_port=False)).status == 401
    reasons = [c.kwargs["error"] for c in crew_api_auth.sel().log_api_access.call_args_list]
    assert "not-entry-port" in reasons


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "headers",
    [
        pytest.param({}, id="plain"),
        pytest.param({"X-Forwarded-For": "203.0.113.7"}, id="forwarded"),
        pytest.param({"X-Forwarded-For": "127.0.0.1", "X-Real-IP": "::1"}, id="claims-loopback"),
    ],
)
async def test_the_exchange_is_a_credential_route_on_the_gateways_own_port(
    gateway, headers
) -> None:
    made = await _made(gateway)
    resp = await _exchange(
        gateway, made["client_id"], made["client_secret"], entry_port=False, headers=headers
    )
    # The token gate answers it as any Crew API route called without a credential.
    assert resp.status == 401
    assert await _code(resp) == "invalid_token"
    assert "access_token" not in await resp.text()


@pytest.mark.asyncio
async def test_the_exchange_is_404_on_a_direct_local_request_and_through_the_relay(
    monkeypatch,
) -> None:
    """Past token auth, the handler itself answers anything but the entry port 404."""
    direct = await crew_api_entry_grants.api_token(make_mocked_request("POST", TOKEN, headers=FORM))
    assert direct.status == 404
    monkeypatch.setattr(crew_api_entry_grants, "is_entry_request", lambda request: True)
    monkeypatch.setattr(crew_api_entry_grants, "published_relay_caller", lambda request: object())
    relayed = await crew_api_entry_grants.api_token(
        make_mocked_request("POST", TOKEN, headers=FORM)
    )
    assert relayed.status == 404


async def _refused_bodies(gateway, client_id: str, secret: str) -> tuple[int, str]:
    resp = await _exchange(gateway, client_id, secret)
    body = await resp.json()
    body["error"].pop("request_id")
    return resp.status, json.dumps(body, sort_keys=True)


@pytest.mark.asyncio
async def test_every_failure_is_the_same_401_and_only_the_audit_row_says_why(
    gateway, clock
) -> None:
    good = await _made(gateway)
    paused = await _made(gateway)
    revoked = await _made(gateway)
    expired = await _made(gateway, expires_in_days=1)
    owner = _bearer(_session_token(OWNER))
    assert (
        await _send(
            gateway,
            f"{GRANTS}/{paused['grant']['id']}",
            entry=False,
            method="PATCH",
            headers={**owner, "Content-Type": "application/json"},
            data=json.dumps({"status": "paused"}),
        )
    ).status == 200
    assert (
        await _send(
            gateway,
            f"{GRANTS}/{revoked['grant']['id']}",
            entry=False,
            method="DELETE",
            headers=owner,
        )
    ).status == 200
    clock.now += 24 * 3600 + 1
    # The longer grants are still in date.
    wrong = good["client_secret"][:-1] + ("A" if good["client_secret"][-1] != "A" else "B")
    cases = {
        "unknown_or_revoked": ("ent_" + "a" * 16, good["client_secret"]),
        "bad_secret": (good["client_id"], wrong),
        "malformed": (good["client_id"], "not-a-secret"),
        "paused": (paused["client_id"], paused["client_secret"]),
        "expired": (expired["client_id"], expired["client_secret"]),
        "revoked": (revoked["client_id"], revoked["client_secret"]),
    }
    answers = {name: await _refused_bodies(gateway, *pair) for name, pair in cases.items()}
    assert len(set(answers.values())) == 1
    status, body = next(iter(answers.values()))
    assert status == 401
    assert json.loads(body)["error"]["code"] == "invalid_client"
    reasons = [
        c.kwargs["error"]
        for c in gateway.rows.log_api_access.call_args_list
        if c.kwargs.get("operation") == "crew_api.token"
    ]
    assert reasons == [
        "unknown_or_revoked",
        "bad_secret",
        "malformed",
        "paused",
        "expired",
        "unknown_or_revoked",
    ]
    # And the good one still works.
    assert (await _exchange(gateway, good["client_id"], good["client_secret"])).status == 200


@pytest.mark.asyncio
async def test_pause_and_revoke_refuse_the_next_request(gateway) -> None:
    made = await _made(gateway)
    token = (await (await _exchange(gateway, made["client_id"], made["client_secret"])).json())[
        "access_token"
    ]
    owner = {**_bearer(_session_token(OWNER)), "Content-Type": "application/json"}
    path = f"{GRANTS}/{made['grant']['id']}"
    assert (
        await _send(
            gateway,
            path,
            entry=False,
            method="PATCH",
            headers=owner,
            data=json.dumps({"status": "paused"}),
        )
    ).status == 200
    paused = await _call(gateway, "/v1/models", token)
    assert (paused.status, await _code(paused)) == (403, "grant_paused")
    assert (await _exchange(gateway, made["client_id"], made["client_secret"])).status == 401
    assert (
        await _send(gateway, f"{path}/resume", entry=False, method="POST", headers=owner)
    ).status == 200
    assert (await _call(gateway, "/v1/models", token)).status == 200
    assert (await _send(gateway, path, entry=False, method="DELETE", headers=owner)).status == 200
    assert (await _call(gateway, "/v1/models", token)).status == 401
    assert (await _exchange(gateway, made["client_id"], made["client_secret"])).status == 401


# ── the failure limit ────────────────────────────────────────────────────────


CLIENT_LIMIT = create_rate_limit.MAX_ENTRY_TOKEN_CLIENT_FAILURES_PER_WINDOW
PEER_LIMIT = create_rate_limit.MAX_ENTRY_TOKEN_PEER_FAILURES_PER_WINDOW


@pytest.fixture
def limit_clock(monkeypatch) -> dict[str, float]:
    """The clock the token route hands the shared limiter, which starts empty.

    conftest empties its buckets but not its last sweep time, which an earlier test may
    have set from the real clock; ``reset_for_tests`` clears both."""
    create_rate_limit.reset_for_tests()
    clock = {"now": 5000.0}
    monkeypatch.setattr(crew_api_entry_grants, "_now", lambda: clock["now"])
    return clock


def test_the_budgets_are_ten_per_client_id_and_a_hundred_per_peer_in_five_minutes() -> None:
    assert (CLIENT_LIMIT, PEER_LIMIT, create_rate_limit.WINDOW_SECS) == (10, 100, 300)


@pytest.mark.asyncio
async def test_a_throttled_client_id_answers_429_to_a_wrong_secret_and_serves_the_right_one(
    gateway, limit_clock
) -> None:
    made = await _made(gateway)
    wrong = "ecs_" + "B" * 43
    for _ in range(CLIENT_LIMIT):
        assert (
            await _exchange(
                gateway, made["client_id"], wrong, headers={"X-Forwarded-For": "198.51.100.1"}
            )
        ).status == 401
    held = await _exchange(gateway, made["client_id"], wrong)
    assert (held.status, await _code(held)) == (429, "rate_limited")
    assert 0 < int(held.headers["Retry-After"]) <= create_rate_limit.WINDOW_SECS + 1
    # The secret is 256 random bits the gateway made, so the count never refuses it.
    assert (await _exchange(gateway, made["client_id"], made["client_secret"])).status == 200
    # A key at its limit counts no more: the 429 above spent nothing.
    bucket = create_rate_limit._buckets[
        (create_rate_limit.ENTRY_TOKEN_CLIENT_FAILURE, f"client:{made['client_id']}")
    ]
    assert len(bucket) == CLIENT_LIMIT
    limit_clock["now"] += create_rate_limit.WINDOW_SECS + 1
    assert (await _exchange(gateway, made["client_id"], wrong)).status == 401


@pytest.mark.asyncio
async def test_a_stranger_who_knows_the_client_id_cannot_lock_the_real_app_out(
    gateway, limit_clock
) -> None:
    made = await _made(gateway)
    # Ten wrong secrets for this client id from one source, not the app's.
    for _ in range(CLIENT_LIMIT):
        for verb, key in (
            (create_rate_limit.ENTRY_TOKEN_CLIENT_FAILURE, f"client:{made['client_id']}"),
            (create_rate_limit.ENTRY_TOKEN_PEER_FAILURE, "peer:198.51.100.7"),
        ):
            assert create_rate_limit.allow_create(verb, key, now=limit_clock["now"])
    assert not create_rate_limit.has_create_budget(
        create_rate_limit.ENTRY_TOKEN_CLIENT_FAILURE,
        f"client:{made['client_id']}",
        now=limit_clock["now"],
    )
    # The real app, from another source, sends the right secret and gets a token.
    served = await _exchange(gateway, made["client_id"], made["client_secret"])
    assert served.status == 200
    assert (await served.json())["access_token"]


@pytest.mark.asyncio
async def test_the_peer_limit_counts_every_client_id_and_ignores_forwarding_headers(
    gateway, limit_clock
) -> None:
    made = await _made(gateway)
    for n in range(PEER_LIMIT):
        # A new client id and a new claimed address each time: the socket's peer is one.
        forged = {
            "X-Forwarded-For": f"198.51.100.{n}",
            "X-Real-IP": f"203.0.113.{n}",
            "Forwarded": f"for=192.0.2.{n}",
        }
        assert (
            await _exchange(gateway, "ent_" + f"{n:016d}", "ecs_" + "C" * 43, headers=forged)
        ).status == 401
    held = await _exchange(
        gateway, "ent_" + "N" * 16, "ecs_" + "C" * 43, headers={"X-Forwarded-For": "192.0.2.200"}
    )
    assert held.status == 429
    # A peer that waits still gets a token for the right secret.
    assert (await _exchange(gateway, made["client_id"], made["client_secret"])).status == 200


@pytest.mark.asyncio
async def test_a_malformed_client_id_is_one_placeholder_key_and_aged_keys_are_forgotten(
    gateway, limit_clock
) -> None:
    for malformed in ("ent_" + "L" * 500, "not an id", ""):
        assert (await _exchange(gateway, malformed, "ecs_" + "E" * 43)).status == 401
    verb = create_rate_limit.ENTRY_TOKEN_CLIENT_FAILURE
    keys = [key for (v, key) in create_rate_limit._buckets if v == verb]
    assert keys == ["client:malformed"]
    assert len(create_rate_limit._buckets[(verb, "client:malformed")]) == 3
    # The shared sweep drops a key once its every failure has left the window.
    later = limit_clock["now"] + create_rate_limit.WINDOW_SECS + 120
    assert create_rate_limit.allow_create(
        create_rate_limit.ENTRY_TOKEN_PEER_FAILURE, "peer:other", now=later
    )
    assert [key for (v, key) in create_rate_limit._buckets if v == verb] == []


# ── the body ─────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("form", "headers"),
    [
        pytest.param(
            "grant_type=client_credentials&client_id=x&client_secret=" + "y" * 2000,
            FORM,
            id="over-1kib",
        ),
        pytest.param(
            '{"grant_type": "client_credentials"}', {"Content-Type": "application/json"}, id="json"
        ),
        pytest.param("client_id=x&client_secret=y", FORM, id="no-grant-type"),
        pytest.param(
            "grant_type=password&client_id=x&client_secret=y", FORM, id="other-grant-type"
        ),
        pytest.param(
            "grant_type=client_credentials&client_id=a&client_id=b&client_secret=y",
            FORM,
            id="field-twice",
        ),
        pytest.param(b"grant_type=client_credentials&\xff=1", FORM, id="not-utf8"),
    ],
)
async def test_a_body_that_is_not_one_small_form_is_400(gateway, form, headers) -> None:
    resp = await _send(
        gateway, TOKEN, entry=True, method="POST", headers={**ENTRY_HOST, **headers}, data=form
    )
    assert resp.status == 400
    assert "access_token" not in await resp.text()


# ── nothing changes for the other credentials ────────────────────────────────


@pytest.mark.asyncio
async def test_a_local_grant_token_stays_401_through_the_entry_port(gateway, store, clock) -> None:
    token = _grant(store, clock)["access_token"]
    assert (await _call(gateway, "/v1/crew/grant", token, entry_port=False)).status == 200
    assert (await _call(gateway, "/v1/crew/grant", token)).status == 401


@pytest.mark.asyncio
async def test_an_installed_apps_token_stays_401_through_the_entry_port(
    gateway, store, clock, monkeypatch
) -> None:
    token = _grant(store, clock)["access_token"]
    real = store.verify

    def as_installed(credential):
        found = real(credential)
        return (
            None
            if found is None
            else la.LocalCredential(**{**found.__dict__, "kind": la.KIND_INSTALLED, "app": "notes"})
        )

    monkeypatch.setattr(store, "verify", as_installed)
    assert (await _call(gateway, "/v1/crew/grant", token)).status == 401


@pytest.mark.asyncio
async def test_a_local_grant_secret_shape_buys_nothing_at_the_exchange(
    gateway, store, clock
) -> None:
    tokens = _grant(store, clock)
    grant_client = store.grants()[0]["client_id"]
    resp = await _exchange(gateway, grant_client, tokens["refresh_token"])
    assert resp.status == 401


# ── no secret leaves the answer that shows it ────────────────────────────────


@pytest.mark.asyncio
async def test_the_secret_is_in_no_audit_row_and_no_log_line(gateway, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    made = await _made(gateway)
    secret = made["client_secret"]
    await _exchange(gateway, made["client_id"], secret)
    await _exchange(gateway, made["client_id"], secret[:-1] + "Z")
    rows = [json.dumps(c.kwargs, default=str) for c in gateway.rows.log_api_access.call_args_list]
    rows += [
        json.dumps(c.kwargs, default=str) for c in crew_api_auth.sel().log_api_access.call_args_list
    ]
    assert rows
    assert not [r for r in rows if secret in r or secret[4:20] in r]
    assert secret not in caplog.text


@pytest.mark.asyncio
async def test_a_full_placeholder_budget_never_throttles_a_well_formed_client_id(
    gateway, limit_clock
) -> None:
    made = await _made(gateway)
    wrong = "ecs_" + "F" * 43
    for n in range(CLIENT_LIMIT):
        assert (await _exchange(gateway, f"bad-{n}", wrong)).status == 401
    assert (await _exchange(gateway, "bad-again", wrong)).status == 429
    # The well-formed id has its own budget: its wrong secret is 401, its right one 200.
    assert (await _exchange(gateway, made["client_id"], wrong)).status == 401
    assert (await _exchange(gateway, made["client_id"], made["client_secret"])).status == 200


@pytest.mark.asyncio
async def test_malformed_failures_still_count_toward_the_peer_limit(gateway, limit_clock) -> None:
    made = await _made(gateway)
    wrong = "ecs_" + "G" * 43
    peer = create_rate_limit.ENTRY_TOKEN_PEER_FAILURE
    for n in range(CLIENT_LIMIT):
        assert (await _exchange(gateway, f"bad-{n}", wrong)).status == 401
    # Each malformed failure was counted against the peer too. Past the placeholder's
    # own limit a malformed one is 429 and spends nothing, so other ids fill the rest.
    (peer_key,) = [key for (v, key) in create_rate_limit._buckets if v == peer]
    assert len(create_rate_limit._buckets[(peer, peer_key)]) == CLIENT_LIMIT
    for n in range(PEER_LIMIT - CLIENT_LIMIT):
        assert (await _exchange(gateway, "ent_" + f"{n:016d}", wrong)).status == 401
    held = await _exchange(gateway, made["client_id"], wrong)
    assert (held.status, await _code(held)) == (429, "rate_limited")
    assert held.headers["Retry-After"] == str(int(create_rate_limit.WINDOW_SECS))


@pytest.mark.asyncio
@pytest.mark.parametrize("which", ["the-real-secret", "a-secret-shape"])
async def test_a_secret_sent_as_the_client_id_reaches_no_row_log_key_or_answer(
    gateway, limit_clock, caplog, which
) -> None:
    caplog.set_level(logging.DEBUG)
    made = await _made(gateway)
    sent = made["client_secret"] if which == "the-real-secret" else "ecs_" + "S" * 43
    # The fields swapped: the secret in client_id, the client id in client_secret.
    resp = await _exchange(gateway, sent, made["client_id"])
    answer = await resp.text()
    assert resp.status == 401
    rows = [
        c.kwargs
        for c in gateway.rows.log_api_access.call_args_list
        if c.kwargs.get("operation") == "crew_api.token"
    ]
    assert [(r["caller"], r["error"]) for r in rows] == [("client:malformed", "malformed")]
    keys = [key for (_verb, key) in create_rate_limit._buckets]
    seen = json.dumps([rows, keys], default=str) + caplog.text + answer
    assert sent not in seen and sent[4:20] not in seen
    assert made["client_id"] not in answer


def test_an_unknown_client_id_is_compared_like_a_known_one(store, monkeypatch) -> None:
    seen: list[tuple[str, str]] = []
    real = entry.hmac.compare_digest

    def spy(a, b):
        seen.append((a, b))
        return real(a, b)

    monkeypatch.setattr(entry.hmac, "compare_digest", spy)
    monkeypatch.setattr(entry, "sel", lambda: Mock(spec=["log_api_access"]))
    for client_id in ("ent_" + "q" * 16, "not an id"):
        with pytest.raises(entry.Refused):
            entry.access_token(store, client_id, "ecs_" + "D" * 43, "http://127.0.0.1")
    assert len(seen) == 2
    assert all(b == entry._NO_DIGEST for _a, b in seen)


def test_an_entry_grant_that_lists_chats_has_its_stream_prepared_when_made(
    tmp_path, clock, monkeypatch
) -> None:
    from kiro_crew.dashboard.crew_api_instance_events import InstanceLog

    log = InstanceLog(directory=tmp_path / "instance")
    store = la.LocalAuthorization(
        tmp_path / "grants" / "state.json", kit.KEY, clock, instance_events=log
    )
    monkeypatch.setattr(entry, "sel", lambda: Mock(spec=["log_api_access"]))
    listing, _, _ = entry.create(store, entry.EntryTerms("A", ["chats:list"], [], {}), caller=OWNER)
    other, _, _ = entry.create(
        store, entry.EntryTerms("B", ["responses:write"], [], {}), caller=OWNER
    )
    assert log.prepared(listing["grant_id"])
    assert not log.prepared(other["grant_id"])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", GRANTS),
        ("POST", f"{GRANTS}/g1/renew"),
        ("PATCH", f"{GRANTS}/g1"),
        ("POST", "/v1/crew/owner/grant-requests/r1/decision"),
    ],
)
async def test_a_body_nested_too_deep_for_the_parser_is_400(
    monkeypatch, gateway, method, path
) -> None:
    # Python 3.10 and 3.11 raise this within the size limit; later versions parse deeper.
    deep = SimpleNamespace(loads=Mock(side_effect=RecursionError))
    monkeypatch.setattr(crew_api_grant_requests, "json", deep)
    resp = await _send(
        gateway,
        path,
        entry=False,
        method=method,
        headers={**_bearer(_session_token(OWNER)), "Content-Type": "application/json"},
        data=b"[" * 4000,
    )
    assert resp.status == 400
    assert (await resp.json())["error"]["code"] == "invalid_request"
    deep.loads.assert_called_once()
