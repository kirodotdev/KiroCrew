"""An installed App's Crew API grant: made on the owner's enable, judged like any grant.

The gateway gives an App the owner turned on a grant of kind ``installed``
(``dashboard/local_authorization_installed.py``), kept in step with the App's lifecycle
(``apps/crew_api_grant.py``). Its token is a local authorization access token, so token
auth judges it with the same code; what is pinned here is what differs: who can make
one, the per-request check of the owner's enable, the exchange that hands it out, and
the Owner routes' answers for it.
"""

from __future__ import annotations

import asyncio
import json
import logging
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from app_manager_helpers import app_home_fixture  # noqa: F401 - fixture
from test_crew_api_app_credential import (
    CHALLENGE,
    ISSUER,
    REDIRECT,
    _bearer,
    _error,
    _grant,
    _send,
)
from test_crew_api_app_credential import audit as _audit_fixture
from test_crew_api_app_credential import clear_nonces as _clear_nonces_fixture
from test_crew_api_app_credential import clock as _clock_fixture
from test_crew_api_app_credential import store as _store_fixture

from kiro_crew import edition_locks
from kiro_crew.apps import crew_api_grant, host_exec_grants
from kiro_crew.apps.manifest_sections import Permissions
from kiro_crew.dashboard import app_crew_api_token
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard import local_authorization_installed as installed

#: The gateway's own reader of the switch, before any test here replaces it.
REAL_PREVIEW_ON = edition_locks.preview_on
REAL_INSTALL_OF = crew_api_grant.install_of

audit = _audit_fixture
clear_nonces = _clear_nonces_fixture
clock = _clock_fixture
store = _store_fixture

APP = "notes-app"
OWNER = "U_HOST_OWNER"
SECRET = "s" * 64
BOTS = ["alpha"]
IDS = {"alpha": "m-alpha", "beta": "m-beta"}
#: The first install of :data:`APP`: the identity of its gateway secret :data:`SECRET`.
INSTALL = crew_api_grant.install_digest(SECRET)


def installed_preview(read):
    """A reader of every Feature Preview that answers ``installed_app_crew_api`` with
    *read(cfg)* and every other preview with the gateway's own reader."""
    return lambda name, cfg=None: (
        read(cfg) if name == crew_api_grant.PREVIEW_NAME else REAL_PREVIEW_ON(name, cfg)
    )


@pytest.fixture(autouse=True)
def preview(request, _floor_monkeypatch) -> dict[str, bool]:
    """The ``installed_app_crew_api`` feature preview: on for every test here but the
    ones that read the real switch from the config (:class:`TestWithThePreviewOff`)."""
    state = {"on": True}
    if not getattr(request.cls, "reads_the_real_preview", False):
        _floor_monkeypatch.setattr(
            edition_locks, "preview_on", installed_preview(lambda cfg: state["on"])
        )
        # Each App here is installed as :data:`INSTALL`, unless a test says otherwise.
        _floor_monkeypatch.setattr(crew_api_grant, "install_of", lambda name: INSTALL)
    return state


@pytest.fixture(autouse=True)
def ticked(_floor_monkeypatch) -> dict[str, list[str]]:
    """The Bots ticked on each App's page, by member id, as ``bot_grant_store`` keeps them."""
    pages: dict[str, list[str]] = {APP: ["m-alpha"]}
    from kiro_crew.apps import bot_grants

    _floor_monkeypatch.setattr(
        bot_grants, "app_granted_bots", lambda name: tuple(pages.get(name, []))
    )
    # The roster: each Bot a turn can name, with its member id.
    _floor_monkeypatch.setattr(la, "bot_identities", lambda config: dict(IDS))
    return pages


@pytest.fixture
def enabled(monkeypatch) -> set[str]:
    """The Apps whose owner-enable marker is present: what ``host_exec_granted`` reads."""
    from kiro_crew.apps import manager

    monkeypatch.setattr(
        manager,
        "get_app_manifest",
        lambda name: SimpleNamespace(
            permissions=Permissions(crewApi=list(installed.INSTALLED_SCOPES))
        ),
    )
    monkeypatch.setattr(manager, "staged_app_grants", lambda name, family, read: read())
    monkeypatch.setattr(manager, "_known_app_grants", lambda name, family, read: read())
    names: set[str] = {APP}
    monkeypatch.setattr(host_exec_grants, "host_exec_granted", lambda name: name in names)
    # The App's folder is there, as its stubbed manifest says.
    real_tree = crew_api_grant._tree_may_exist
    monkeypatch.setattr(
        crew_api_grant, "_tree_may_exist", lambda name: name == APP or real_tree(name)
    )
    return names


@pytest.fixture
def rows(monkeypatch) -> Mock:
    """The audit rows the installed grant module writes."""
    rows = Mock(spec=["log_api_access"])
    monkeypatch.setattr(installed, "sel", lambda: rows)
    return rows


def _terms(*scopes: str, install: str = INSTALL) -> installed.InstalledTerms:
    return installed.InstalledTerms("Notes", list(scopes), install)


def _on(store, *scopes: str, install: str = INSTALL) -> str:
    grant_id = installed.turn_on(store, APP, _terms(*scopes, install=install), caller="app_enable")
    assert grant_id is not None
    return grant_id


def _token(store) -> str:
    return installed.access_token(store, APP, ISSUER)["access_token"]


def _record(store) -> dict:
    return json.loads(store._path.read_text(encoding="utf-8"))


# ── the grant and its token ───────────────────────────────────────────────────


def test_the_owners_enable_makes_a_grant_of_kind_installed_with_the_approved_scopes(
    store, enabled, rows
):
    grant_id = _on(store, "responses:write", "conversations:read", "bots:chat")
    (view,) = store.grants()
    assert (view["grant_id"], view["kind"], view["client_id"]) == (grant_id, "installed", APP)
    assert view["scopes"] == ["responses:write", "conversations:read", "bots:chat"]
    assert view["bots"] == {"mode": "selected", "ids": BOTS}
    assert (view["memory"], view["expires_at"], view["status"]) == ("read", None, "active")
    stored = _record(store)["grants"][grant_id]
    assert (stored["kind"], stored["app"], stored["bots_chat_terms"]) == (
        "installed",
        APP,
        la.BOTS_CHAT_TERMS,
    )
    assert rows.log_api_access.call_args.kwargs["operation"] == "local_auth.installed.create"
    # The grant may run its ticked Bot, which is the same Bot it was when ticked.
    assert store.bots_a_turn_may_run(grant_id, IDS) == BOTS
    assert store.bots_a_turn_may_run(grant_id, {"alpha": "m-other"}) == []


def test_a_scope_an_installed_grant_may_not_hold_is_dropped_from_the_manifest_and_grant(
    store, enabled, rows
):
    declared = ["bots:wake", "notifications:send", "chats:list", 3, "artifacts:read"]
    parsed = Permissions.from_dict({"crewApi": declared})
    assert parsed.crewApi == ["artifacts:read"]
    assert crew_api_grant.declared_scopes("bots:chat") == []
    _on(store, *[s for s in declared if isinstance(s, str)])
    assert store.grants()[0]["scopes"] == ["artifacts:read"]


def test_no_approved_scope_makes_no_grant(store, enabled, rows):
    assert installed.turn_on(store, APP, _terms(), caller="app_enable") is None
    assert store.grants() == []
    with pytest.raises(installed.NoInstalledGrant) as none:
        installed.access_token(store, APP, ISSUER)
    assert none.value.reason == installed.NO_GRANT


def test_the_token_verifies_with_the_grants_scopes_and_has_no_refresh_token(store, enabled, rows):
    grant_id = _on(store, "responses:write", "conversations:read")
    issued = installed.access_token(store, APP, ISSUER)
    assert "refresh_token" not in issued
    assert (issued["expires_in"], issued["grant_id"]) == (la.ACCESS_TTL_SECS, grant_id)
    credential = store.verify(issued["access_token"])
    assert credential is not None and credential.paused is False
    assert credential.scopes == {"responses:write", "conversations:read"}
    # The refresh grant never serves an installed grant, even with a MAC the gateway made.
    forged = store._refresh_token(grant_id, 0)
    with pytest.raises(la.AuthError):
        store.refresh(APP, forged, "", ISSUER)


def test_turning_the_app_off_pauses_the_grant_and_turning_it_on_resumes_it(store, enabled, rows):
    grant_id = _on(store, "responses:write")
    token = _token(store)
    assert installed.turn_off(store, APP, caller="app_lifecycle") == grant_id
    assert store.grant(grant_id)["pause"]["by"] == la.PAUSED_BY_APP_OFF
    assert store.verify(token).paused is True
    with pytest.raises(installed.NoInstalledGrant) as paused:
        installed.access_token(store, APP, ISSUER)
    assert paused.value.reason == installed.PAUSED
    # The owner cannot resume a grant whose App is off; only the App's enable can.
    with pytest.raises(la.PausedByAppOff):
        store.resume(grant_id, caller=OWNER)
    assert _on(store, "responses:write") == grant_id
    assert store.grant(grant_id)["status"] == "active"
    assert store.verify(token).paused is False


def test_a_disabled_apps_token_is_refused_even_when_the_pause_was_never_written(
    store, enabled, rows
):
    grant_id = _on(store, "responses:write", "bots:chat")
    token = _token(store)
    # The disable removed the owner-enable marker, and the pause write did not land.
    enabled.discard(APP)
    assert store.grant(grant_id)["status"] == "active"
    assert store.verify(token).paused is True
    assert store.bots_a_turn_may_run(grant_id, IDS) == []
    with pytest.raises(installed.NoInstalledGrant):
        installed.access_token(store, APP, ISSUER)


@pytest.mark.asyncio
async def test_token_auth_answers_grant_paused_for_a_disabled_app_with_no_pause_written(
    store, clock, audit, enabled, rows
):
    _on(store, "responses:write", "conversations:read")
    headers = _bearer(_token(store))
    resp, _, ran = await _send(path="/v1/conversations", headers=headers)
    assert (resp.status, ran) == (200, True)
    enabled.discard(APP)
    resp, _, ran = await _send(path="/v1/conversations", headers=headers)
    assert (resp.status, ran) == (403, False)
    assert _error(resp)["code"] == "grant_paused"


def test_an_owner_pause_survives_turning_the_app_off_and_on(store, enabled, rows):
    grant_id = _on(store, "responses:write")
    store.update(grant_id, pause=True, bots=None, caller=OWNER)
    installed.turn_off(store, APP, caller="app_lifecycle")
    _on(store, "responses:write")
    assert store.grant(grant_id)["pause"]["by"] == la.PAUSED_BY_USER


def test_removing_the_app_revokes_its_grant_for_good(store, clock, enabled, rows):
    grant_id = _on(store, "responses:write")
    token = _token(store)
    assert installed.remove(store, APP, caller="app_lifecycle") == [grant_id]
    assert store.verify(token) is None
    assert store.refused_as(token) == (la.REVOKED, grant_id)
    # Once the last token it issued has run out, the record is dropped too.
    clock.now += la.ACCESS_TTL_SECS + 1
    store._save(store._load(), clock.now)
    assert grant_id not in _record(store)["grants"]
    assert store.verify(token) is None
    # A reinstall under the same name gets a new grant; the old token stays refused.
    assert _on(store, "responses:write") != grant_id
    assert store.verify(token) is None


def test_an_owner_revoke_takes_the_credential_and_only_the_next_enable_makes_a_new_one(
    store, enabled, rows
):
    grant_id = _on(store, "responses:write")
    assert store.revoke_grant(grant_id, caller=OWNER) is True
    with pytest.raises(installed.NoInstalledGrant) as none:
        installed.access_token(store, APP, ISSUER)
    assert none.value.reason == installed.NO_GRANT
    # A record write that is not an enable makes none.
    installed.narrow(store, APP, ["responses:write"], caller="app_lifecycle")
    assert store.grants() == []
    assert _on(store, "responses:write") != grant_id


def test_one_app_has_one_live_grant(store, enabled, rows):
    first = _on(store, "responses:write")
    again = _on(store, "responses:write", "conversations:read")
    assert again == first
    assert [g["grant_id"] for g in store.grants()] == [first]


def test_narrowing_never_adds_or_resumes(store, enabled, rows):
    grant_id = _on(store, "responses:write", "conversations:read")
    installed.turn_off(store, APP, caller="app_lifecycle")
    installed.narrow(store, APP, ["responses:write", "artifacts:read"], caller="app_lifecycle")
    view = store.grant(grant_id)
    assert (view["scopes"], view["status"]) == (["responses:write"], "paused")
    installed.narrow(store, APP, [], caller="app_lifecycle")
    assert store.grants() == []


# ── no request chooses the kind ───────────────────────────────────────────────


def test_local_authorization_never_makes_an_installed_grant_whatever_the_request_says(
    store, clock, enabled
):
    ask = {
        "response_type": "code",
        # A local client may name itself after an App: it is still not that App's grant.
        "client_id": APP,
        "client_name": "Notes",
        "redirect_uri": REDIRECT,
        "scope": "responses:write",
        "state": "xyz",
        "code_challenge": CHALLENGE,
        "code_challenge_method": "S256",
        "kind": "installed",
        "app": APP,
    }
    kind, view = store.authorize(ask)
    assert kind == "created"
    store.decide(str(view["request_id"]), True, None, caller=OWNER)
    clock.now += la.POLL_INTERVAL_SECS
    kind, location = store.authorize({**ask, "request_id": str(view["request_id"])})
    code = location.split("code=")[1].split("&")[0]
    tokens = store.exchange_code(APP, code, REDIRECT, "v" * 43, ISSUER)
    stored = _record(store)["grants"][tokens["grant_id"]]
    assert "kind" not in stored and "app" not in stored
    assert store.grant(tokens["grant_id"])["kind"] == "local"
    with pytest.raises(installed.NoInstalledGrant):
        installed.access_token(store, APP, ISSUER)
    # Revoking every grant of the App leaves the local one alone.
    assert installed.remove(store, APP, caller="app_lifecycle") == []
    assert store.verify(tokens["access_token"]) is not None


def test_an_owner_patch_of_an_installed_grants_bots_is_refused(store, enabled, rows):
    grant_id = _on(store, "bots:read")
    with pytest.raises(la.InstalledGrantField):
        store.update(grant_id, pause=False, bots=[], caller=OWNER)
    with pytest.raises(la.InstalledGrantField):
        store.update(grant_id, pause=False, bots=None, entitlements=[], caller=OWNER)
    assert store.update(grant_id, pause=True, bots=None, caller=OWNER)[1] is True


# ── another grant's things ────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_an_installed_grants_token_names_its_own_grant_and_no_other(
    store, clock, enabled, rows
):
    local = _grant(store, clock)
    grant_id = _on(store, "responses:write", "conversations:read")
    _, request, ran = await _send(path="/v1/conversations", headers=_bearer(_token(store)))
    assert ran is True
    published = {c.args[0]: c.args[1] for c in request.__setitem__.call_args_list}
    assert published["app"] == f"local-grant:{grant_id}" != f"local-grant:{local['grant_id']}"
    assert published["user"] == f"app:{grant_id}"


# ── the exchange ──────────────────────────────────────────────────────────────


@pytest_asyncio.fixture
async def exchange(monkeypatch, store, enabled, rows):
    """A client of ``POST /api/apps/{name}/token`` whose secret check knows :data:`SECRET`."""
    from kiro_crew.dashboard import token_auth
    from kiro_crew.dashboard.handlers import core

    monkeypatch.setattr(token_auth, "validate_app_secret", lambda name, s: s == SECRET)
    sent = Mock(spec=["log_api_access"])
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: sent)
    app = web.Application()
    app.router.add_post("/api/apps/{name}/token", core.api_app_token)
    client = TestClient(TestServer(app))
    await client.start_server()
    client.audit = sent  # type: ignore[attr-defined]
    try:
        yield client
    finally:
        await client.close()


async def _post(client, body=None, secret=SECRET, raw: bytes | None = None):
    headers = {"X-App-Secret": secret, "Content-Type": "application/json"}
    data = raw if raw is not None else (None if body is None else json.dumps(body))
    resp = await client.post(f"/api/apps/{APP}/token", headers=headers, data=data)
    return resp.status, await resp.json()


@pytest.mark.asyncio
async def test_the_exchange_gives_a_crew_api_token_only_for_the_crew_api_audience(
    exchange, store, caplog
):
    _on(store, "responses:write")
    caplog.set_level(logging.DEBUG)
    status, body = await _post(exchange, {"audience": "crew-api"})
    assert status == 200 and set(body) == {
        "access_token",
        "token_type",
        "expires_in",
        "scope",
        "crew_endpoint",
        "grant_id",
    }
    assert store.verify(body["access_token"]) is not None
    row = exchange.audit.log_api_access.call_args.kwargs
    assert (row["operation"], row["outcome"]) == ("app_token_exchange", "granted")
    assert "audience=crew-api" in row["resources"]
    logged = caplog.text + repr(exchange.audit.log_api_access.call_args_list)
    assert body["access_token"] not in logged and SECRET not in logged
    # No body, or a body without audience, is the App Kit token as before.
    for empty in (None, {}):
        status, body = await _post(exchange, empty)
        assert status == 200 and set(body) == {"token", "expires_in"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "raw",
    [
        b'{"audience": "crew-ap"}',
        b'{"audience": null}',
        b'{"audience": ["crew-api"]}',
        b'["crew-api"]',
        b"audience=crew-api",
        b'{"audience": "crew-api"',
        b'{"audience": "crew-api", "pad": "' + b"x" * 2048 + b'"}',
        b"\xff\xfe",
        b'{"scope": "x"}',
        b"[" * 1000,
    ],
)
async def test_a_body_that_does_not_ask_for_the_crew_api_gets_the_app_kit_token_as_before(
    exchange, store, raw
):
    """Only ``{"audience": "crew-api"}`` changes the exchange: an App that sends anything
    else gets what it got before the preview existed, and never a Crew API token."""
    _on(store, "responses:write")
    status, body = await _post(exchange, raw=raw)
    assert status == 200 and set(body) == {"token", "expires_in"}


@pytest.mark.asyncio
async def test_a_wrong_secret_gets_nothing_before_the_body_is_read(exchange, store):
    _on(store, "responses:write")
    status, body = await _post(exchange, {"audience": "crew-api"}, secret="wrong")
    assert status == 403 and "access_token" not in body


@pytest.mark.asyncio
async def test_no_grant_or_a_paused_grant_is_refused_with_no_token(exchange, store):
    status, body = await _post(exchange, {"audience": "crew-api"})
    assert (status, body["code"]) == (403, "crew_api_grant_missing")
    assert "access_token" not in body
    _on(store, "responses:write")
    installed.turn_off(store, APP, caller="app_lifecycle")
    status, body = await _post(exchange, {"audience": "crew-api"})
    assert (status, body["code"]) == (403, "grant_paused")
    assert "access_token" not in body


def test_the_in_process_token_needs_the_owners_enable(store, enabled, rows, monkeypatch):
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: Mock(spec=["log_api_access"]))
    _on(store, "responses:write")
    token = app_crew_api_token.issue_in_process_crew_api_token(APP, ISSUER)
    assert store.verify(token) is not None
    enabled.discard(APP)
    assert app_crew_api_token.issue_in_process_crew_api_token(APP, ISSUER) == ""


# ── the App lifecycle hooks ───────────────────────────────────────────────────


@pytest.fixture
def lifecycle(monkeypatch, store, enabled, rows):
    """The hooks, reading an approved set and ticked Bots this test sets."""
    approved: dict[str, list[str]] = {APP: ["responses:write", "conversations:read"]}
    monkeypatch.setattr(crew_api_grant, "_store", lambda: store)
    monkeypatch.setattr(
        crew_api_grant, "_approved_now", lambda name: (list(approved.get(name, [])), "Notes")
    )
    monkeypatch.setattr(crew_api_grant, "install_of", lambda name: INSTALL)
    return approved


def test_only_the_enable_hook_makes_a_grant(lifecycle, store):
    crew_api_grant.after_record_write(APP, True)
    assert store.grants() == []
    crew_api_grant.after_enable(APP)
    assert store.grants()[0]["kind"] == "installed"


def test_a_record_write_that_reads_enabled_never_resumes_or_widens(lifecycle, store):
    crew_api_grant.after_enable(APP)
    crew_api_grant.after_record_write(APP, False)
    lifecycle[APP] = ["responses:write", "conversations:read", "artifacts:read"]
    # A forged installed.json reading enabled, on a boot re-registration.
    crew_api_grant.after_record_write(APP, True)
    (view,) = store.grants()
    assert view["status"] == "paused"
    assert view["scopes"] == ["responses:write", "conversations:read"]
    crew_api_grant.after_enable(APP)
    (view,) = store.grants()
    assert (view["status"], view["scopes"][-1]) == ("active", "artifacts:read")


def test_an_update_that_drops_a_scope_narrows_the_grant(lifecycle, store):
    crew_api_grant.after_enable(APP)
    lifecycle[APP] = ["responses:write"]
    crew_api_grant.after_record_write(APP, True)
    assert store.grants()[0]["scopes"] == ["responses:write"]


def test_uninstall_revokes_and_a_failing_hook_is_swallowed(lifecycle, store, monkeypatch, caplog):
    crew_api_grant.after_enable(APP)
    crew_api_grant.after_uninstall(APP)
    assert store.grants() == []

    def broken():
        raise OSError("disk")

    monkeypatch.setattr(crew_api_grant, "_store", broken)
    caplog.set_level(logging.WARNING)
    crew_api_grant.after_enable(APP)
    assert "OSError" in caplog.text and "disk" not in caplog.text


# ── the Owner routes ──────────────────────────────────────────────────────────


async def _owner_call(monkeypatch, handler, method: str, path: str, body=None):
    from kiro_crew.dashboard import crew_api_grant_changes

    async def admit(request, operation):
        return None

    monkeypatch.setattr(crew_api_grant_changes, "_host_owner_refusal", admit)
    app = web.Application()
    app.router.add_route(method, path, handler)
    app.middlewares.append(_as_owner)
    client = TestClient(TestServer(app))
    await client.start_server()
    try:
        url = path.replace("{grant_id}", _owner_call.grant_id)  # type: ignore[attr-defined]
        resp = await client.request(method, url, json=body)
        return resp.status, await resp.json()
    finally:
        await client.close()


@web.middleware
async def _as_owner(request, handler):
    request["user"] = OWNER
    return await handler(request)


@pytest.mark.asyncio
async def test_the_owner_routes_answer_409_and_422_for_an_installed_grant(
    monkeypatch, store, enabled, rows
):
    from kiro_crew.dashboard import crew_api_grant_changes as changes

    monkeypatch.setattr(changes, "stop_turns_of_grant", lambda request, grant_id: _none())
    _owner_call.grant_id = _on(store, "bots:read")  # type: ignore[attr-defined]
    path = "/v1/crew/owner/grants/{grant_id}"
    status, body = await _owner_call(
        monkeypatch, changes.update_grant, "PATCH", path, {"bots": {"ids": []}}
    )
    assert (status, body["code"]) == (422, "capability_unavailable")
    installed.turn_off(store, APP, caller="app_lifecycle")
    status, body = await _owner_call(monkeypatch, changes.resume_grant, "POST", path + "/resume")
    assert (status, body["code"]) == (409, "app_off")
    status, body = await _owner_call(
        monkeypatch, changes.update_grant, "PATCH", path, {"status": "paused"}
    )
    assert (status, body["kind"], body["pause"]["by"]) == (200, "installed", "app_off")


async def _none() -> int:
    return 0


# ── the feature preview ───────────────────────────────────────────────────────


def test_turning_the_preview_off_holds_an_existing_grant_and_on_again_frees_it(
    store, enabled, rows, preview
):
    grant_id = _on(store, "responses:write", "bots:chat")
    token = _token(store)
    preview["on"] = False
    assert store.verify(token).paused is True
    assert store.bots_a_turn_may_run(grant_id, IDS) == []
    with pytest.raises(installed.NoInstalledGrant):
        installed.access_token(store, APP, ISSUER)
    assert app_crew_api_token.issue_in_process_crew_api_token(APP, ISSUER) == ""
    # A local grant does not read the preview.
    preview["on"] = True
    assert store.verify(token).paused is False
    assert store.bots_a_turn_may_run(grant_id, IDS) == BOTS


def test_with_the_preview_off_the_hooks_make_nothing_but_still_pause_and_revoke(
    lifecycle, store, preview
):
    preview["on"] = False
    crew_api_grant.after_enable(APP)
    assert store.grants() == []
    preview["on"] = True
    crew_api_grant.after_enable(APP)
    preview["on"] = False
    crew_api_grant.after_record_write(APP, False)
    assert store.grants()[0]["status"] == "paused"
    crew_api_grant.after_enable(APP)
    assert store.grants()[0]["status"] == "paused"
    crew_api_grant.after_uninstall(APP)
    assert store.grants() == []


@pytest.mark.asyncio
async def test_the_app_kit_recheck_after_the_body_runs_off_the_loop(exchange, store, monkeypatch):
    from kiro_crew.dashboard import app_crew_api_token

    on_loop: list[bool] = []

    def recheck(name, presented_install):
        # A running loop in this thread means the sealed-record reads block the gateway.
        try:
            asyncio.get_running_loop()
            on_loop.append(True)
        except RuntimeError:
            on_loop.append(False)
        return True

    monkeypatch.setattr(app_crew_api_token, "still_this_install", recheck)
    _on(store, "responses:write")
    status, answer = await _post(exchange, {})
    assert status == 200 and set(answer) == {"token", "expires_in"}
    assert on_loop == [False]


@pytest.mark.asyncio
async def test_with_the_preview_on_a_request_with_no_body_reads_nothing_and_is_rechecked(
    exchange, store, monkeypatch
):
    """What every App Kit client sends: no body. Nothing is read, and the install it
    proved is still checked before the App Kit token is minted."""
    from kiro_crew.dashboard import app_crew_api_token

    async def untouched(*_args, **_kwargs):
        raise AssertionError("the exchange read the body of a request that has none")

    rechecked: list[str] = []

    def recheck(name, presented_install):
        rechecked.append(name)
        return True

    monkeypatch.setattr(app_crew_api_token, "requested_audience", untouched)
    monkeypatch.setattr(app_crew_api_token, "still_this_install", recheck)
    _on(store, "responses:write")
    status, answer = await _post(exchange)
    assert status == 200 and set(answer) == {"token", "expires_in"}
    assert rechecked == [APP]
    monkeypatch.setattr(app_crew_api_token, "still_this_install", lambda *_a: False)
    status, answer = await _post(exchange)
    assert (status, answer["code"]) == (403, "invalid_secret")


@pytest.mark.asyncio
async def test_with_the_preview_off_the_exchange_reads_no_body_and_serves_the_old_token(
    exchange, store, preview, monkeypatch
):
    from kiro_crew.dashboard import app_crew_api_token

    async def no_body_read(request):
        raise AssertionError("the exchange read the body with the preview off")

    monkeypatch.setattr(app_crew_api_token, "requested_audience", no_body_read)
    _on(store, "responses:write")
    preview["on"] = False
    for body in ({"audience": "crew-api"}, None):
        status, answer = await _post(exchange, body)
        assert status == 200 and set(answer) == {"token", "expires_in"}


class TestWithThePreviewOff:
    """The real App lifecycle, with the preview read from the config as the gateway does.

    On is the default, and an App that does not
    declare ``permissions.crewApi`` runs exactly as it does with the switch off: the
    same results and no Crew API grant. Turned off by the owner, an App that declares it
    runs as one that does not. Turned on, the same steps make, pause, resume and revoke
    its grant; turned off again, the App works as before.
    """

    reads_the_real_preview = True

    @pytest.fixture(autouse=True)
    def _a_gateway_on_app_home(self, _floor_monkeypatch, app_home):
        # The gateway runs unsandboxed; a test host may itself be a sandbox.
        from kiro_crew import member_records

        _floor_monkeypatch.delenv(member_records._IN_SANDBOX_MARKER, raising=False)
        # The token auth family's autouse fixture points the loader at tmp_path; the
        # App lifecycle reads the config the App home holds.
        _floor_monkeypatch.setattr("kiro_crew.config.loader.config_dir", lambda: app_home)

    @staticmethod
    def _sources(tmp_path):
        from app_manager_helpers import _make_app_source

        plain = _make_app_source(tmp_path / "a", name="plain-app")
        crew = _make_app_source(
            tmp_path / "b", name="crew-app", permissions={"crewApi": ["responses:write"]}
        )
        return plain, crew

    @staticmethod
    def _grants(home) -> dict:
        from kiro_crew import member_records

        path = member_records.records_dir(la.LOCAL_GRANTS_KIND) / "state.json"
        return json.loads(path.read_text(encoding="utf-8"))["grants"] if path.exists() else {}

    @staticmethod
    def _run(name: str) -> list[dict]:
        from kiro_crew.apps.manager import disable_app, enable_app, uninstall_app

        steps = [enable_app(name), disable_app(name), enable_app(name), uninstall_app(name)]
        return [json.loads(json.dumps(r.to_dict()).replace(name, "<app>")) for r in steps]

    @staticmethod
    def _switch(app_home, on: bool) -> None:
        """Save the owner's own value of the switch, as the Feature previews page does."""
        path = app_home / "config.json"
        saved = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        dashboard = saved.setdefault("dashboard", {})
        dashboard.setdefault("feature_previews", {})["installed_app_crew_api"] = on
        path.write_text(json.dumps(saved), encoding="utf-8")

    def test_on_by_default_an_app_without_crew_api_runs_as_with_the_switch_off(
        self, tmp_path, app_home
    ):
        from kiro_crew.apps.manager import install_app

        saved = json.loads((app_home / "config.json").read_text(encoding="utf-8"))
        assert "installed_app_crew_api" not in saved.get("dashboard", {}).get(
            "feature_previews", {}
        )
        assert edition_locks.preview_on(crew_api_grant.PREVIEW_NAME) is True
        plain, _ = self._sources(tmp_path)
        assert install_app(plain).ok
        on_steps = self._run("plain-app")
        assert all(step["ok"] for step in on_steps)
        assert self._grants(app_home) == {}
        self._switch(app_home, False)
        assert edition_locks.preview_on(crew_api_grant.PREVIEW_NAME) is False
        assert install_app(plain).ok
        assert self._run("plain-app") == on_steps
        assert self._grants(app_home) == {}

    def test_on_by_default_only_an_app_that_declares_crew_api_gets_a_grant(
        self, tmp_path, app_home
    ):
        from kiro_crew.apps.manager import enable_app, install_app

        plain, crew = self._sources(tmp_path)
        assert install_app(plain).ok and install_app(crew).ok
        assert enable_app("plain-app").ok and enable_app("crew-app").ok
        (grant,) = self._grants(app_home).values()
        assert (grant["app"], grant["kind"], grant["status"]) == ("crew-app", "installed", "active")

    def test_turned_off_an_app_that_declares_crew_api_runs_as_one_that_does_not(
        self, tmp_path, app_home
    ):
        from kiro_crew.apps.manager import install_app

        self._switch(app_home, False)
        plain, crew = self._sources(tmp_path)
        assert install_app(plain).ok and install_app(crew).ok
        plain_steps, crew_steps = self._run("plain-app"), self._run("crew-app")
        assert all(step["ok"] for step in plain_steps)
        assert crew_steps == plain_steps
        assert self._grants(app_home) == {}
        assert edition_locks.preview_on(crew_api_grant.PREVIEW_NAME) is False

    def test_on_off_on_makes_holds_and_frees_the_grant(self, tmp_path, app_home, monkeypatch):
        from kiro_crew.apps.manager import disable_app, enable_app, install_app

        switch = {"on": True}
        # The gateway's own reader of the switch, given the setting this test turns.
        real = REAL_PREVIEW_ON
        monkeypatch.setattr(
            edition_locks,
            "preview_on",
            installed_preview(
                lambda cfg: real(
                    crew_api_grant.PREVIEW_NAME,
                    _settings({"installed_app_crew_api": switch["on"]}),
                )
            ),
        )
        _, crew = self._sources(tmp_path)
        assert install_app(crew).ok
        assert enable_app("crew-app").ok
        (grant_id,) = self._grants(app_home)
        store = la.gateway_local_authorization()
        token = installed.access_token(store, "crew-app", ISSUER)["access_token"]
        assert store.verify(token).paused is False
        switch["on"] = False
        assert store.verify(token).paused is True
        # Off, the App's own lifecycle is as before, and a disable still pauses.
        assert disable_app("crew-app").ok and enable_app("crew-app").ok
        assert self._grants(app_home)[grant_id]["pause"]["by"] == la.PAUSED_BY_APP_OFF
        switch["on"] = True
        assert enable_app("crew-app").ok
        assert self._grants(app_home)[grant_id]["status"] == "active"
        assert store.verify(token).paused is False


class TestARealUpdate:
    """``update_app`` writes the App's record while its tree swap is open, when the
    approved set reads as empty. The grant comes out of the update narrowed only by
    what the new manifest drops, never revoked by that empty read."""

    @pytest.fixture(autouse=True)
    def _a_gateway_on_app_home(self, _floor_monkeypatch, app_home):
        from kiro_crew import member_records

        _floor_monkeypatch.delenv(member_records._IN_SANDBOX_MARKER, raising=False)
        _floor_monkeypatch.setattr("kiro_crew.config.loader.config_dir", lambda: app_home)

    @staticmethod
    def _source(tmp_path, version: str, *scopes: str):
        from app_manager_helpers import _make_app_source

        return _make_app_source(
            tmp_path / version,
            name="crew-app",
            version=version,
            permissions={"crewApi": list(scopes)},
        )

    def test_an_update_keeps_the_grant_and_one_that_drops_a_scope_narrows_it(self, tmp_path):
        from kiro_crew.apps.manager import enable_app, install_app, update_app

        both = ("responses:write", "conversations:read")
        assert install_app(self._source(tmp_path, "1.0.0", *both)).ok
        assert enable_app("crew-app").ok
        store = la.gateway_local_authorization()
        (before,) = store.grants()
        assert (before["status"], before["scopes"]) == ("active", list(both))

        assert update_app(self._source(tmp_path, "1.1.0", *both)).ok
        (kept,) = store.grants()
        assert (kept["grant_id"], kept["status"], kept["scopes"]) == (
            before["grant_id"],
            "active",
            list(both),
        )

        assert update_app(self._source(tmp_path, "1.2.0", "responses:write")).ok
        (narrowed,) = store.grants()
        assert (narrowed["grant_id"], narrowed["status"], narrowed["scopes"]) == (
            before["grant_id"],
            "active",
            ["responses:write"],
        )

    @pytest.fixture
    def live_grant(self, tmp_path, ticked):
        from kiro_crew.apps import manager

        scopes = ["responses:write", "bots:chat", "bots:read"]
        assert manager.install_app(self._source(tmp_path, "1.0.0", *scopes)).ok
        assert manager.enable_app("crew-app").ok
        ticked["crew-app"] = ["m-alpha"]
        store = la.gateway_local_authorization()
        (view,) = store.grants()
        token = installed.access_token(store, "crew-app", ISSUER)["access_token"]
        return store, view["grant_id"], token

    @pytest.mark.parametrize("site", ["issue", "in_process", "verify", "turn", "bots"])
    @pytest.mark.parametrize("withdraw_from", ["manifest", "approval"])
    def test_live_scopes_withdraw_authority_without_a_narrow_write(
        self, live_grant, monkeypatch, site, withdraw_from
    ):
        from kiro_crew.apps import manager

        store, gid, old_token = live_grant
        # Keeping bots:read must not let the turn borrow its Bot visibility.
        kept = ["responses:write", "bots:read"] if site == "turn" else ["responses:write"]
        if withdraw_from == "manifest":
            path = manager.app_dir("crew-app") / "app.json"
            manifest = json.loads(path.read_text())
            manifest["permissions"]["crewApi"] = kept
            path.write_text(json.dumps(manifest))
        else:
            manager._write_approved_grants("crew-app", {"crewApi": kept})
        # The lifecycle completes even when persistence of the narrower grant fails.
        write = Mock(side_effect=OSError("disk full"))
        monkeypatch.setattr(store, "_write", write)
        monkeypatch.setattr(crew_api_grant, "_store", lambda: store)
        crew_api_grant.after_record_write("crew-app", True)
        write.assert_called_once()
        assert "bots:chat" in _record(store)["grants"][gid]["scopes"]
        if site == "issue":
            issued = installed.access_token(store, "crew-app", ISSUER)
            assert issued["scope"] == "responses:write"
            assert store._claims(issued["access_token"])["scope"] == "responses:write"
        elif site == "in_process":
            token = app_crew_api_token.issue_in_process_crew_api_token("crew-app", ISSUER)
            assert store._claims(token)["scope"] == "responses:write"
        elif site == "verify":
            assert store.verify(old_token).scopes == {"responses:write"}
        elif site == "turn":
            assert store.bots_in_range(gid, IDS) == BOTS
            assert store.bots_a_turn_may_run(gid, IDS) == []
        else:
            assert store.bots_in_range(gid, IDS) == []

    def test_the_live_approval_is_never_read_under_the_record_lock(self, live_grant, monkeypatch):
        from kiro_crew.apps import manager

        store, gid, _token = live_grant
        manager._write_approved_grants("crew-app", {"crewApi": ["responses:write"]})
        real = crew_api_grant._approved_now
        held: list[bool] = []

        def watched(name):
            held.append(la._LOCK.locked())
            return real(name)

        monkeypatch.setattr(crew_api_grant, "_approved_now", watched)
        paused, _ = store.update(gid, pause=True, bots=None, caller=OWNER)
        resumed = store.resume(gid, caller=OWNER)
        (listed,) = store.grants()
        assert held and not any(held)
        # The owner and the App see what the grant may use now, not the stored list.
        assert paused["scopes"] == resumed["scopes"] == listed["scopes"] == ["responses:write"]

    def test_an_uninstall_that_fails_before_it_commits_keeps_the_grant(
        self, live_grant, monkeypatch
    ):
        from kiro_crew.apps import manager

        store, gid, _token = live_grant
        manager.app_data_dir("crew-app")

        def held_open(src, dst, *args, **kwargs):
            # A running backend holds a file in the data directory (Windows).
            raise OSError("the file is in use")

        # The facade propagates this patch to every manager owner that binds it.
        monkeypatch.setattr(manager, "rename_with_retry", held_open)
        assert not manager.uninstall_app("crew-app", keep_data=True).ok
        assert manager.get_app("crew-app") is not None
        # The App stays, so its grant stays, with the id its conversations are bound to.
        assert crew_api_grant.installed_grant_id("crew-app") == gid
        assert _record(store)["grants"][gid]["status"] == la.ACTIVE

    def test_an_earlier_install_s_grant_reads_nothing_of_the_replacement(
        self, live_grant, monkeypatch
    ):
        store, gid, token = live_grant
        assert store.verify(token).scopes == {"responses:write", "bots:chat", "bots:read"}
        # The name now holds another install, with the same approvals and ticked Bots.
        monkeypatch.setattr(crew_api_grant, "install_of", lambda name: "a-new-install")
        grant = _record(store)["grants"][gid]
        assert la._effective_scopes(grant) == []
        # Its token is paused, so the one route it reaches is its own grant's view.
        assert store.verify(token).paused
        (view,) = store.grants()
        assert view["scopes"] == [] and view["bots"]["ids"] == []
        assert store.bots_in_range(gid, IDS) == []

    @pytest.mark.parametrize("unreadable", ["record", "secret"])
    def test_a_start_keeps_the_grant_of_an_app_it_cannot_read(
        self, live_grant, monkeypatch, unreadable
    ):
        from kiro_crew.apps import manager

        store, gid, _token = live_grant
        if unreadable == "record":
            (manager.app_dir("crew-app") / "installed.json").write_text("{not json")
        else:
            # The install identity cannot be read (``install_of`` answers ``None``).
            monkeypatch.setattr(crew_api_grant, "install_of", lambda name: None)
        crew_api_grant.reconcile_at_start(manager.list_apps())
        # The App may still be there: the grant and its id stay for when it reads again.
        assert _record(store)["grants"][gid]["status"] == la.ACTIVE

    def test_a_start_revokes_the_grant_of_an_app_whose_folder_is_gone(self, live_grant):
        import shutil

        from kiro_crew.apps import manager

        store, gid, _token = live_grant
        shutil.rmtree(manager.app_dir("crew-app"))
        crew_api_grant.reconcile_at_start(manager.list_apps())
        assert _record(store)["grants"][gid]["status"] == "revoked"

    @pytest.mark.asyncio
    async def test_the_start_reconcile_holds_each_app_s_lifecycle_lock(
        self, live_grant, monkeypatch
    ):
        import shutil

        from kiro_crew.apps import manager

        store, gid, _token = live_grant
        seen: list[bool] = []
        real = crew_api_grant.reconcile_at_start

        def reconcile(apps):
            seen.append(manager.app_lifecycle_lock("other-app").locked())
            real(apps)

        monkeypatch.setattr(crew_api_grant, "reconcile_at_start", reconcile)
        # The App is gone and another one is listed: its lock is held while the grant ends.
        monkeypatch.setattr(manager, "list_apps", lambda: [{"name": "other-app"}])
        shutil.rmtree(manager.app_dir("crew-app"))
        from kiro_crew.testing.wait import await_until

        await await_until(
            asyncio.ensure_future(crew_api_grant.reconcile_after_listen()),
            what="the start reconcile",
        )
        # It ran under the listed App's lock, and the lock is let go after it.
        assert seen == [True]
        assert not manager.app_lifecycle_lock("other-app").locked()
        assert _record(store)["grants"][gid]["status"] == "revoked"

    def test_live_scopes_match_and_never_widen_the_stored_grant(self, live_grant):
        store, gid, token = live_grant
        scopes = {"responses:write", "bots:chat", "bots:read"}
        assert store.verify(token).scopes == scopes
        assert store.bots_a_turn_may_run(gid, IDS) == BOTS
        installed.narrow(store, "crew-app", ["responses:write"], caller="app_lifecycle")
        assert set(crew_api_grant._approved_now("crew-app")[0]) == scopes
        assert installed.access_token(store, "crew-app", ISSUER)["scope"] == "responses:write"
        assert store.verify(token).scopes == {"responses:write"}
        assert store.bots_a_turn_may_run(gid, IDS) == []

    @pytest.mark.parametrize("failure", ["missing", "unreadable", "swap"])
    def test_live_scopes_fail_closed_and_recover(self, live_grant, monkeypatch, failure):
        from kiro_crew.apps import manager

        store, gid, token = live_grant
        with monkeypatch.context() as patch:
            if failure == "missing":
                patch.setattr(manager, "get_app_manifest", lambda name: None)
            elif failure == "unreadable":
                patch.setattr(manager, "_known_app_grants", Mock(side_effect=OSError("disk full")))
            else:
                patch.setattr(manager, "_tree_swap_state", lambda name: (1, None, 0))
            assert installed.access_token(store, "crew-app", ISSUER)["scope"] == ""
            assert store.verify(token).scopes == set()
            assert store.bots_a_turn_may_run(gid, IDS) == []
            assert store.bots_in_range(gid, IDS) == []
        assert store.verify(token).scopes == {"responses:write", "bots:chat", "bots:read"}
        assert store.bots_a_turn_may_run(gid, IDS) == BOTS

    @pytest.mark.parametrize("hook", ["after_record_write", "after_enable"])
    @pytest.mark.parametrize("failure", ["unreadable", "unparsable"])
    def test_unavailable_approval_keeps_the_grant_and_recovers(
        self, live_grant, monkeypatch, hook, failure
    ):
        from kiro_crew.apps import protected_app_state

        store, gid, token = live_grant
        before = _record(store)["grants"][gid]
        with monkeypatch.context() as patch:
            reader = (
                Mock(side_effect=PermissionError("approval unavailable"))
                if failure == "unreadable"
                else Mock(return_value="{not json")
            )
            patch.setattr(protected_app_state, "read_grants_text", reader)
            if hook == "after_record_write":
                crew_api_grant.after_record_write("crew-app", True)
            else:
                crew_api_grant.after_enable("crew-app")
            assert _record(store)["grants"][gid] == before
            assert crew_api_grant.installed_grant_id("crew-app") == gid
            assert la._effective_scopes(before) == []
            assert installed.access_token(store, "crew-app", ISSUER)["scope"] == ""
            assert store.verify(token).scopes == set()
        # Readable again: the same grant, so the same token reaches what it reached before.
        assert store.verify(token).grant_id == gid
        assert store.verify(token).scopes == set(before["scopes"])
        assert store.bots_a_turn_may_run(gid, IDS) == BOTS

    @pytest.mark.parametrize("hook", ["pause", "remove"])
    @pytest.mark.parametrize("failure", ["unreadable", "unparsable"])
    def test_pause_and_remove_do_not_read_the_approval(
        self, live_grant, monkeypatch, hook, failure
    ):
        from kiro_crew.apps import protected_app_state

        store, gid, _token = live_grant
        reader = (
            Mock(side_effect=PermissionError("approval unavailable"))
            if failure == "unreadable"
            else Mock(return_value="{not json")
        )
        monkeypatch.setattr(protected_app_state, "read_grants_text", reader)
        # The owner's disable and uninstall act on the grant whatever the approval says.
        if hook == "pause":
            crew_api_grant.after_record_write("crew-app", False)
            assert _record(store)["grants"][gid]["status"] == la.PAUSED
        else:
            crew_api_grant.after_uninstall("crew-app")
            assert _record(store)["grants"][gid]["status"] == "revoked"
        reader.assert_not_called()

    @pytest.mark.parametrize("text", [None, '{"crewApi": []}'])
    def test_confirmed_empty_approval_still_revokes_the_grant(self, live_grant, monkeypatch, text):
        from kiro_crew.apps import protected_app_state

        store, gid, _token = live_grant
        monkeypatch.setattr(protected_app_state, "read_grants_text", lambda name: text)
        crew_api_grant.after_record_write("crew-app", True)
        assert _record(store)["grants"][gid]["status"] == "revoked"

    def test_a_reregistration_that_rolls_back_leaves_the_grant_as_it_was(
        self, tmp_path, monkeypatch
    ):
        from kiro_crew.apps import manager as app_manager
        from kiro_crew.apps.manager import enable_app, register_external_app

        both = ["responses:write", "conversations:read"]
        manifest = {
            "name": "crew-app",
            "version": "1.0.0",
            "displayName": "Crew App",
            "description": "d",
            "author": "tester",
            "permissions": {"crewApi": both},
        }
        assert register_external_app("crew-app", "1.0.0", "Crew App", manifest_data=manifest).ok
        assert enable_app("crew-app").ok
        store = la.gateway_local_authorization()
        (before,) = store.grants()
        assert (before["status"], before["scopes"]) == ("active", both)

        # Drops one scope and adds one: the registration writes the narrowed approved
        # set and the record before the manifest, so a failed manifest write rolls back
        # after the record hook has run.
        changed = ["conversations:read", "artifacts:read"]
        narrower = {**manifest, "version": "1.1.0", "permissions": {"crewApi": changed}}
        real_write = app_manager.atomic_write
        failed = []

        def manifest_write_fails_once(path, text, *args, **kwargs):
            if path.name == "app.json" and not failed:
                failed.append(path)
                raise OSError("disk full")
            return real_write(path, text, *args, **kwargs)

        monkeypatch.setattr(app_manager, "atomic_write", manifest_write_fails_once)
        result = register_external_app("crew-app", "1.1.0", "Crew App", manifest_data=narrower)
        assert not result.ok and failed
        (after,) = store.grants()
        assert (after["grant_id"], after["status"], after["scopes"]) == (
            before["grant_id"],
            "active",
            both,
        )

        # The same re-registration that commits narrows the grant once: the dropped
        # scope leaves it, and the added one waits for the owner.
        monkeypatch.setattr(app_manager, "atomic_write", real_write)
        assert register_external_app("crew-app", "1.1.0", "Crew App", manifest_data=narrower).ok
        (narrowed,) = store.grants()
        assert (narrowed["grant_id"], narrowed["status"], narrowed["scopes"]) == (
            before["grant_id"],
            "active",
            ["conversations:read"],
        )


def _settings(previews: dict) -> object:
    from types import SimpleNamespace

    return SimpleNamespace(dashboard=SimpleNamespace(feature_previews=previews))


def test_the_switch_is_on_only_for_a_stored_true():
    def real(cfg):
        return REAL_PREVIEW_ON(crew_api_grant.PREVIEW_NAME, cfg)

    assert real(_settings({"installed_app_crew_api": True})) is True
    for value in (False, "true", 1, None):
        assert real(_settings({"installed_app_crew_api": value})) is False
    assert real(_settings({})) is False
    assert real(object()) is False


# ── Bots, uninstall and reconcile ─────────────────────────────────────────────


def test_the_grants_bots_are_the_ones_ticked_now_and_an_untick_is_refused_next_request(
    store, enabled, rows, ticked
):
    grant_id = _on(store, "responses:write", "bots:chat", "bots:read")
    assert store.bots_a_turn_may_run(grant_id, IDS) == ["alpha"]
    # The page keeps member ids; the grant answers with the names a turn uses.
    ticked[APP] = ["m-beta", "m-alpha", "m-gone"]
    assert store.bots_in_range(grant_id, IDS) == ["beta", "alpha"]
    assert store.grant(grant_id)["bots"]["ids"] == ["beta", "alpha"]
    ticked[APP] = ["m-beta"]
    assert store.bots_a_turn_may_run(grant_id, IDS) == ["beta"]
    # A Bot deleted and made again under the same name is another Bot.
    assert store.bots_in_range(grant_id, {"beta": "m-new"}) == []


@pytest.mark.asyncio
async def test_after_an_untick_a_turn_with_that_bot_is_refused(store, clock, enabled, rows, ticked):
    from kiro_crew.dashboard import crew_api_grant_turn

    grant_id = _on(store, "responses:write", "bots:chat")
    credential = store.verify(_token(store))
    assert crew_api_grant_turn.admit(credential, "alpha").grant_id == grant_id
    ticked[APP] = []
    with pytest.raises(crew_api_grant_turn.TurnRefused):
        crew_api_grant_turn.admit(credential, "alpha")


def test_a_failed_revoke_at_uninstall_leaves_no_usable_token_and_a_reinstall_gets_a_new_grant(
    store, enabled, rows, monkeypatch, caplog
):
    first = _on(store, "responses:write")
    token = _token(store)
    sent = Mock(spec=["log_api_access"])
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: sent)
    monkeypatch.setattr(crew_api_grant, "_store", lambda: store)

    def no_write(*args, **kwargs):
        raise OSError("disk full")

    with monkeypatch.context() as broken:
        broken.setattr(installed, "remove", no_write)
        caplog.set_level(logging.WARNING)
        crew_api_grant.after_uninstall(APP)  # does not raise: the uninstall goes on
    row = sent.log_api_access.call_args.kwargs
    assert (row["operation"], row["outcome"], row["error"]) == (
        "local_auth.installed.revoke",
        "failed",
        "OSError",
    )
    assert row["resources"] == f"grant={first} app={APP}"
    assert "disk full" not in caplog.text and token not in caplog.text
    # The uninstall removed the owner-enable marker: the token is refused at once.
    enabled.discard(APP)
    assert store.verify(token).paused is True
    # A reinstall under the same name gets a new grant; the old one is revoked.
    enabled.add(APP)
    second = _on(store, "responses:write", install="2026-12-11T00:00:00Z")
    assert second != first
    assert store.verify(token) is None
    assert store.refused_as(token) == (la.REVOKED, first)


def test_the_gateway_start_revokes_a_removed_apps_grant_and_pauses_one_that_is_off(
    store, enabled, rows, monkeypatch
):
    monkeypatch.setattr(crew_api_grant, "_store", lambda: store)
    gone = _on(store, "responses:write")
    other = installed.turn_on(store, "other-app", _terms("responses:write"), caller="app_enable")
    installs = {"other-app": INSTALL}
    monkeypatch.setattr(crew_api_grant, "install_of", lambda name: installs.get(name))
    monkeypatch.setattr(crew_api_grant, "_tree_may_exist", lambda name: name in installs)
    # notes-app is uninstalled; other-app is installed but off.
    crew_api_grant.reconcile_at_start([{"name": "other-app"}])
    assert store.grant(gone) is None
    assert store.grant(other)["pause"]["by"] == la.PAUSED_BY_APP_OFF
    # A start never makes or resumes a grant.
    enabled.add("other-app")
    crew_api_grant.reconcile_at_start([{"name": "other-app"}])
    assert store.grant(other)["status"] == "paused"


def test_a_start_keeps_a_grant_made_after_it_read_the_record(store, enabled):
    gone = _on(store, "responses:write")
    late: list[str] = []

    def still_there(name):
        # The window after the first read: an App the start never listed is enabled.
        enabled.add("late-app")
        late.append(
            installed.turn_on(store, "late-app", _terms("responses:write"), caller="app_enable")
        )
        return False

    ended = installed.reconcile(store, {}, enabled, caller="app_start", still_there=still_there)
    assert ended == [gone]
    assert store.grant(gone) is None
    # The start judged only the grants it read; the later one is the enable's to keep.
    assert store.grant(late[0])["status"] == la.ACTIVE


@pytest.mark.asyncio
async def test_the_audience_body_is_read_to_its_end(monkeypatch):
    from aiohttp import streams

    class _Protocol:
        _reading_paused = False

        def pause_reading(self, **kwargs):
            pass

        def resume_reading(self, **kwargs):
            pass

    stream = streams.StreamReader(_Protocol(), 2**16, loop=asyncio.get_running_loop())
    for chunk in (b"  ", b'{"audience":', b' "crew-api"}'):
        stream.feed_data(chunk)
    stream.feed_eof()
    request = Mock(content=stream, content_length=None)
    assert await app_crew_api_token.requested_audience(request) == "crew-api"


def test_a_token_is_never_issued_for_a_grant_made_for_an_earlier_install(
    store, enabled, rows, monkeypatch
):
    _on(store, "responses:write")
    monkeypatch.setattr(crew_api_grant, "install_of", lambda name: "2026-12-11T00:00:00Z")
    with pytest.raises(installed.NoInstalledGrant) as refused:
        installed.access_token(store, APP, ISSUER)
    assert refused.value.reason == installed.NO_GRANT


def test_a_reregistered_apps_new_install_cannot_use_the_old_installs_grant(
    store, enabled, rows, monkeypatch
):
    """The case the uninstall left behind: its revoke failed, and the name was
    registered again, which writes the owner-enable marker without an enable."""
    grant_id = _on(store, "responses:write", "bots:chat")
    token = _token(store)
    monkeypatch.setattr(crew_api_grant, "install_of", lambda name: "a-new-install")
    assert store.verify(token).paused is True
    assert store.bots_a_turn_may_run(grant_id, IDS) == []
    with pytest.raises(installed.NoInstalledGrant):
        installed.access_token(store, APP, ISSUER)


def test_the_install_identity_is_the_apps_secret_and_none_without_one(monkeypatch):
    from kiro_crew.apps import protected_app_state

    secrets = {"a": "s1"}
    monkeypatch.setattr(protected_app_state, "read_secret", lambda name: secrets.get(name))
    first = REAL_INSTALL_OF("a")
    secrets["a"] = "s2"
    assert first and REAL_INSTALL_OF("a") not in (None, first)
    assert REAL_INSTALL_OF("b") is None
