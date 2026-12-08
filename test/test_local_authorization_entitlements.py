"""Entitlements on a local grant: the app asks, the owner gives some or none, token auth
checks them before the scope, and the owner can take one back.

The store is ``dashboard/local_authorization.py``; the owner's routes are
``crew_api_grant_requests`` (the decision) and ``crew_api_grant_changes`` (the update);
the check is ``crew_api_scopes.refusal_for``, called by ``crew_api_auth``.
"""

from __future__ import annotations

import json
from urllib.parse import parse_qs, urlsplit

import pytest
from aiohttp import web
from test_crew_api_app_credential import _b64, _bearer, _error, _resigned, _send
from test_crew_api_app_credential import audit as _audit_fixture
from test_crew_api_app_credential import clear_nonces as _clear_nonces_fixture
from test_crew_api_app_credential import store as _app_store_fixture
from test_crew_api_grant_requests import AS_OWNER, GRANTS, _decision, _valid
from test_crew_api_grant_requests import client as _client_fixture
from test_local_authorization import ASK, ISSUER, REDIRECT, SUBJECT, VERIFIER, Clock

from kiro_crew.dashboard import crew_api_grant_changes as changes
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard.crew_api_scopes import refusal_for

audit = _audit_fixture
clear_nonces = _clear_nonces_fixture
app_store = _app_store_fixture
client = _client_fixture

SCHEDULES = "schedules:manage"
NOTIFY = "notifications:send"
#: Asks for two scopes that need an entitlement, with both entitlements.
ENTITLED_ASK = {
    **ASK,
    "scope": f"conversations:read {SCHEDULES} {NOTIFY}",
    "entitlements": "schedules.manage notifications.send",
}


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def store(tmp_path, clock, monkeypatch) -> la.LocalAuthorization:
    monkeypatch.setattr(la, "sel", lambda: _Silent())
    return la.LocalAuthorization(tmp_path / "local-grants" / "state.json", b"k" * 32, clock)


class _Silent:
    def log_api_access(self, **_row) -> None:
        return None


def _pending(store: la.LocalAuthorization, ask: dict[str, str]) -> str:
    kind, view = store.authorize(ask)
    assert kind == "created"
    return str(view["request_id"])


def _refused_as(store: la.LocalAuthorization, ask: dict[str, str]) -> str:
    kind, location = store.authorize(ask)
    assert kind == "redirect"
    return parse_qs(urlsplit(location).query)["error"][0]


def _redeem(store, clock, ask, request_id) -> dict:
    clock.now += la.POLL_INTERVAL_SECS
    kind, location = store.authorize({**ask, "request_id": request_id})
    assert kind == "redirect"
    code = parse_qs(urlsplit(location).query)["code"][0]
    return store.exchange_code(ask["client_id"], code, REDIRECT, VERIFIER, ISSUER)


def _granted(store, clock, ask=ENTITLED_ASK, **decision) -> dict:
    request_id = _pending(store, ask)
    store.decide(request_id, True, decision.pop("scopes", None), caller=SUBJECT, **decision)
    return _redeem(store, clock, ask, request_id)


def _claims(token: str) -> dict:
    body = token.split(".")[1]
    return json.loads(la._b64url_decode(body))


# ── asking ────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "change",
    [
        # A scope that needs an entitlement, asked without it.
        {"scope": f"conversations:read {SCHEDULES}"},
        # The two entitlements this store gives no app yet.
        {"scope": "memory:read", "entitlements": "memory.read memory.global"},
        {"scope": "conversations:read", "entitlements": "quota.elevated"},
        # Not an entitlement at all, and one asked twice.
        {"scope": "conversations:read", "entitlements": "secrets.read"},
        {"scope": SCHEDULES, "entitlements": "schedules.manage schedules.manage"},
    ],
)
def test_an_ask_the_store_cannot_give_is_sent_back_invalid_scope(store, change):
    assert _refused_as(store, {**ASK, **change}) == "invalid_scope"
    assert store.pending() == []


def test_the_owner_sees_what_was_asked_and_an_entitlement_alone_may_be_asked(store):
    request_id = _pending(store, {**ASK, "entitlements": "knowledge.read"})
    assert store.request(request_id)["requested_entitlements"] == ["knowledge.read"]
    # Without the parameter, nothing was asked.
    assert store.request(_pending(store, ASK))["requested_entitlements"] == []


def test_asking_again_must_name_the_same_entitlements(store, clock):
    first = {**ASK, "entitlements": "knowledge.read"}
    request_id = _pending(store, first)
    clock.now += la.POLL_INTERVAL_SECS
    for again in ({**ASK}, {**ASK, "entitlements": "knowledge.read schedules.manage"}):
        with pytest.raises(la.AuthError) as refused:
            store.authorize({**again, "request_id": request_id})
        assert refused.value.description == "the parameters differ from the first request"
    kind, _ = store.authorize({**first, "request_id": request_id})
    assert kind == "pending"


# ── giving ────────────────────────────────────────────────────────────


def test_left_out_the_owner_gives_no_entitlement_and_no_scope_that_needs_one(store, clock):
    tokens = _granted(store, clock)
    credential = store.verify(tokens["access_token"])
    assert credential is not None
    assert credential.entitlements == frozenset()
    assert credential.scopes == {"conversations:read"}
    assert _claims(tokens["access_token"])["ent"] == []


def test_the_owner_gives_some_of_what_was_asked(store, clock):
    tokens = _granted(store, clock, entitlements=["schedules.manage"])
    credential = store.verify(tokens["access_token"])
    assert credential.entitlements == {"schedules.manage"}
    assert credential.scopes == {"conversations:read", SCHEDULES}
    assert _claims(tokens["access_token"])["ent"] == ["schedules.manage"]
    (grant,) = store.grants()
    assert grant["entitlements"] == ["schedules.manage"]


@pytest.mark.parametrize(
    "given", [["knowledge.read"], ["schedules.manage", "schedules.manage"], ["memory.global"]]
)
def test_the_owner_cannot_give_an_entitlement_that_was_not_asked(store, given):
    request_id = _pending(store, ENTITLED_ASK)
    with pytest.raises(la.EntitlementsNotRequested):
        store.decide(request_id, True, caller=SUBJECT, entitlements=given)
    assert store.request(request_id)["status"] == "pending"


def test_a_scope_is_given_only_with_its_entitlement(store):
    request_id = _pending(store, ENTITLED_ASK)
    with pytest.raises(la.ScopeNeedsEntitlement, match="notifications.send"):
        store.decide(
            request_id,
            True,
            ["conversations:read", NOTIFY],
            caller=SUBJECT,
            entitlements=["schedules.manage"],
        )
    assert store.request(request_id)["status"] == "pending"


def test_a_denied_request_gives_nothing_whatever_the_owner_sent(store):
    request_id = _pending(store, ENTITLED_ASK)
    view = store.decide(request_id, False, caller=SUBJECT, entitlements=["secrets.read"])
    assert view["status"] == "denied" and "granted_entitlements" not in view


def test_a_record_written_without_entitlements_holds_none(store, clock, tmp_path):
    tokens = _granted(store, clock, entitlements=["schedules.manage"])
    path = tmp_path / "local-grants" / "state.json"
    record = json.loads(path.read_text(encoding="utf-8"))
    del record["grants"][tokens["grant_id"]]["entitlements"]
    path.write_text(json.dumps(record), encoding="utf-8")
    credential = store.verify(tokens["access_token"])
    assert credential is not None and credential.entitlements == frozenset()
    assert store.grants()[0]["entitlements"] == []


# ── checking ──────────────────────────────────────────────────────────


def test_the_token_is_never_trusted_alone(store, clock):
    """The ``ent`` claim is cut to what the grant's record holds on every request."""
    tokens = _granted(store, clock, entitlements=["schedules.manage", "notifications.send"])
    old = tokens["access_token"]
    assert store.verify(old).entitlements == {"schedules.manage", "notifications.send"}
    changed = store.update(
        tokens["grant_id"],
        pause=False,
        bots=None,
        entitlements=["notifications.send"],
        caller=SUBJECT,
    )
    assert changed is not None and changed[0]["entitlements"] == ["notifications.send"]
    # The same token, unchanged: the next check finds only what the grant holds.
    assert _claims(old)["ent"] == ["schedules.manage", "notifications.send"]
    credential = store.verify(old)
    assert credential.entitlements == {"notifications.send"}
    # Taking one back keeps the scope it unlocks; the check answers which is missing.
    assert SCHEDULES in credential.scopes
    refusal = refusal_for(
        ("GET", "/v1/crew/schedules"), credential.scopes, (), credential.entitlements
    )
    assert refusal is not None and (refusal.code, refusal.entitlement) == (
        "entitlement_required",
        "schedules.manage",
    )
    # A refreshed token carries only what the grant holds now.
    renewed = store.refresh(ASK["client_id"], tokens["refresh_token"], "", ISSUER)
    assert _claims(renewed["access_token"])["ent"] == ["notifications.send"]


def test_a_claim_the_grant_never_held_gives_nothing(store, clock):
    tokens = _granted(store, clock, entitlements=["schedules.manage"])
    # Signed with the gateway's own key, so only the grant's record can cut it down.
    wider = _resigned(store, tokens["access_token"], ent=list(la.ENTITLEMENTS))
    assert store.verify(wider).entitlements == {"schedules.manage"}


@pytest.mark.parametrize(
    "ent", [None, "schedules.manage", [1], {"schedules.manage": True}, ["schedules.manage", 2]]
)
def test_a_malformed_claim_is_no_entitlement(store, clock, ent):
    tokens = _granted(store, clock, entitlements=["schedules.manage"])
    credential = store.verify(_resigned(store, tokens["access_token"], ent=ent))
    assert credential is not None and credential.entitlements == frozenset()


def test_a_token_without_the_claim_holds_no_entitlement(store, clock):
    tokens = _granted(store, clock, entitlements=["schedules.manage"])
    head, body, _ = tokens["access_token"].split(".")
    claims = _claims(tokens["access_token"])
    del claims["ent"]
    body = _b64(claims)
    bare = f"{head}.{body}.{store._sign(f'{head}.{body}')}"
    assert store.verify(bare).entitlements == frozenset()


def test_the_entitlement_is_checked_before_the_scope_and_the_first_missing_is_named():
    recall = ("POST", "/v1/crew/memory/recall")
    # Neither entitlement nor the scope: the entitlement is named first.
    refusal = refusal_for(recall, set(), ())
    assert (refusal.code, refusal.entitlement) == ("entitlement_required", "memory.read")
    # One of two: the one still missing, in the spec's order.
    refusal = refusal_for(recall, {"memory:read"}, (), {"memory.read"})
    assert (refusal.code, refusal.entitlement) == ("entitlement_required", "memory.global")
    # Both entitlements, no scope: insufficient_scope.
    refusal = refusal_for(recall, set(), (), {"memory.read", "memory.global"})
    assert refusal.code == "insufficient_scope" and refusal.entitlement == ""
    # Both, and the scope: admitted by the table.
    assert refusal_for(recall, {"memory:read"}, (), {"memory.read", "memory.global"}) is None


# ── over HTTP: token auth ─────────────────────────────────────────────


def _schedules_router() -> web.UrlDispatcher:
    """A router holding a route that names an entitlement; the gateway serves none yet."""
    app = web.Application()

    async def _handler(_request):
        return web.Response(text="ok")

    app.router.add_get("/v1/crew/schedules", _handler)
    return app.router


@pytest.mark.asyncio
async def test_after_the_owner_takes_one_back_the_old_tokens_next_request_is_refused(
    app_store, audit
):
    clock = app_store._clock
    tokens = _granted(app_store, clock, entitlements=["schedules.manage"])
    headers = _bearer(tokens["access_token"])
    router = _schedules_router()
    # Held: the table lets it in, and only then is it refused for serving no app yet.
    resp, _, ran = await _send(router, path="/v1/crew/schedules", headers=headers)
    assert (resp.status, ran, _error(resp)["code"]) == (403, False, "owner_only")

    app_store.update(tokens["grant_id"], pause=False, bots=None, entitlements=[], caller=SUBJECT)
    resp, _, ran = await _send(router, path="/v1/crew/schedules", headers=headers)
    assert (resp.status, ran) == (403, False)
    error = _error(resp)
    assert (error["type"], error["code"], error["entitlement"]) == (
        "permission_error",
        "entitlement_required",
        "schedules.manage",
    )
    row = audit.log_api_access.call_args.kwargs
    assert (row["outcome"], row["error"]) == ("denied", "entitlement_required")


# ── over HTTP: the owner's routes ─────────────────────────────────────


async def _ask(client, ask=ENTITLED_ASK) -> str:
    asked = await client.get("/oauth/authorize", params=ask, headers={"Accept": "application/json"})
    assert asked.status == 202
    return str((await asked.json())["request_id"])


@pytest.mark.asyncio
async def test_the_decision_gives_none_when_entitlements_is_left_out(client):
    request_id = await _ask(client)
    answered = await client.post(
        _decision(request_id), json={"decision": "approve"}, headers=AS_OWNER
    )
    body = await answered.json()
    assert answered.status == 200
    _valid("GrantRequest", body)
    assert body["requested_entitlements"] == ["schedules.manage", "notifications.send"]
    assert body["granted_entitlements"] == []
    assert body["granted_scopes"] == ["conversations:read"]


@pytest.mark.asyncio
async def test_the_decision_answers_422_for_an_entitlement_not_asked(client):
    request_id = await _ask(client)
    answered = await client.post(
        _decision(request_id),
        json={"decision": "approve", "entitlements": ["knowledge.read"]},
        headers=AS_OWNER,
    )
    body = await answered.json()
    assert answered.status == 422
    _valid("Error", body)
    assert body["error"]["code"] == "entitlement_not_requested"
    assert client.store.request(request_id)["status"] == "pending"


@pytest.mark.asyncio
@pytest.mark.parametrize("sent", ["schedules.manage", [7], None])
async def test_a_decision_whose_entitlements_is_not_a_list_of_strings_is_400(client, sent):
    request_id = await _ask(client)
    answered = await client.post(
        _decision(request_id),
        json={"decision": "approve", "entitlements": sent},
        headers=AS_OWNER,
    )
    assert answered.status == 400
    assert (await answered.json())["error"]["code"] == "invalid_request"


@pytest.mark.asyncio
async def test_a_decision_giving_a_scope_without_its_entitlement_is_400_invalid_scope(client):
    request_id = await _ask(client)
    answered = await client.post(
        _decision(request_id),
        json={"decision": "approve", "scopes": [SCHEDULES], "entitlements": []},
        headers=AS_OWNER,
    )
    assert answered.status == 400
    assert (await answered.json())["error"]["code"] == "invalid_scope"


async def _approved(client, clock, entitlements) -> dict:
    request_id = await _ask(client)
    answered = await client.post(
        _decision(request_id),
        json={"decision": "approve", "entitlements": entitlements},
        headers=AS_OWNER,
    )
    assert answered.status == 200
    clock.now += la.POLL_INTERVAL_SECS
    sent = await client.get(
        "/oauth/authorize",
        params={**ENTITLED_ASK, "request_id": request_id},
        allow_redirects=False,
    )
    code = parse_qs(urlsplit(sent.headers["Location"]).query)["code"][0]
    form = {
        "grant_type": "authorization_code",
        "client_id": ASK["client_id"],
        "code": code,
        "redirect_uri": REDIRECT,
        "code_verifier": VERIFIER,
    }
    return await (await client.post("/oauth/token", data=form)).json()


@pytest.mark.asyncio
async def test_the_owner_lists_drops_and_cannot_add_entitlements(client, monkeypatch):
    async def _stop(_request, _grant_id):
        return 0

    monkeypatch.setattr(changes, "stop_turns_of_grant", _stop)
    clock = client.store._clock
    tokens = await _approved(client, clock, ["schedules.manage"])
    grant_id = tokens["grant_id"]
    listed = await (await client.get(GRANTS, headers=AS_OWNER)).json()
    assert listed["data"][0]["entitlements"] == ["schedules.manage"]

    one = f"{GRANTS}/{grant_id}"
    added = await client.patch(
        one, json={"entitlements": ["schedules.manage", "notifications.send"]}, headers=AS_OWNER
    )
    body = await added.json()
    assert added.status == 422
    _valid("Error", body)
    assert body["error"]["code"] == "entitlement_not_held"
    assert client.store.verify(tokens["access_token"]).entitlements == {"schedules.manage"}

    bad = await client.patch(one, json={"entitlements": "schedules.manage"}, headers=AS_OWNER)
    assert bad.status == 400

    dropped = await client.patch(one, json={"entitlements": []}, headers=AS_OWNER)
    body = await dropped.json()
    assert dropped.status == 200
    _valid("Grant", body)
    assert body["entitlements"] == [] and SCHEDULES in body["scopes"]
    assert client.store.verify(tokens["access_token"]).entitlements == frozenset()
    row = client.audit.log_api_access.call_args.kwargs
    assert (row["operation"], row["outcome"]) == ("local_auth.update_entitlements", "updated")
