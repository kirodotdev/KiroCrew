"""``POST /v1/crew/bots``: an installed App makes a Bot from one of its own agents, and
no other caller makes one.

Two layers, as in ``test_crew_api_github_commands``. Token auth is driven with
credentials a real local authorization issued (an installed App's grant and a local
one), to show which reach the handler. The handler is then called with what token auth
published. The Bot itself is made by ``ctx.members.create``, which has its own tests
(``test_app_members_sdk``); here it is a recorder.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import threading
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest
import test_crew_api_app_credential as kit
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from aiohttp.web_urldispatcher import UrlMappingMatchInfo
from token_auth_helpers import clear_nonces  # noqa: F401 -- autouse fixture

from kiro_crew import edition_locks
from kiro_crew.apps import (
    app_members_agent,
    app_members_sdk,
    crew_api_grant,
    host_exec_grants,
    protected_app_state,
)
from kiro_crew.apps.manifest_sections import Permissions
from kiro_crew.dashboard import crew_api_bot_create as route
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard import local_authorization_entry as entry
from kiro_crew.dashboard import local_authorization_installed as installed
from kiro_crew.dashboard.crew_api_scopes import CREDENTIAL_KEY

audit, clock, store = kit.audit, kit.clock, kit.store

OWNER = "U_HOST_OWNER"
APP_A, APP_B = "triage-app", "other-app"
INSTALL = "i" * 64
REAL_PREVIEW_ON = edition_locks.preview_on
REAL_BOT_ROW = route._bot_row

pytestmark = pytest.mark.asyncio


@pytest.fixture
def world(monkeypatch) -> SimpleNamespace:
    """Two installed Apps, the preview, their manifests and approvals, and a recording create."""
    from kiro_crew.apps import manager

    w = SimpleNamespace(
        preview=True,
        enabled={APP_A, APP_B},
        manifests={
            APP_A: {"crewApi": ["bots:create", "bots:read"], "members": True},
            APP_B: {"crewApi": ["bots:read"], "members": True},
        },
        approved={},
        creates=[],
        undone=[],
        refuse="",
        during_create=None,
        during_refused=None,
        shipped={APP_A: {"triager", "t"}, APP_B: {"triager", "t"}},
        install=INSTALL,
    )
    monkeypatch.setattr(
        edition_locks,
        "preview_on",
        lambda name, cfg=None: (
            w.preview if name == crew_api_grant.PREVIEW_NAME else REAL_PREVIEW_ON(name, cfg)
        ),
    )
    monkeypatch.setattr(crew_api_grant, "install_of", lambda name: w.install)
    monkeypatch.setattr(crew_api_grant, "_tree_may_exist", lambda name: name in w.manifests)

    def _manifest(name):
        raw = w.manifests.get(name)
        return None if raw is None else SimpleNamespace(permissions=Permissions.from_dict(raw))

    def _staged(name, family, read):
        return w.approved.get((name, family), read())

    monkeypatch.setattr(manager, "get_app_manifest", _manifest)
    monkeypatch.setattr(manager, "staged_app_grants", _staged)
    monkeypatch.setattr(manager, "_known_app_grants", _staged)
    monkeypatch.setattr(protected_app_state, "read_grants_text", lambda name: None)
    monkeypatch.setattr(host_exec_grants, "host_exec_granted", lambda name: name in w.enabled)

    class _Members:
        def __init__(self, app_name: str, http_app: Any, *, on_denied: Any = None) -> None:
            self.app = app_name
            self.on_denied = on_denied or (lambda write: write())

        async def create(self, name: str, *, description: str = "", agent: str = ""):
            w.creates.append((self.app, name, description, agent))
            if w.during_refused:
                w.during_refused()
            if w.refuse:
                # The real SDK's ``denied`` row of its refusal, through the hook it is given.
                self.on_denied(lambda: _sdk_row(self.app, w.refuse))
                raise app_members_sdk.AppMemberRefused(w.refuse)
            if w.during_create:
                w.during_create()
            return app_members_sdk.AppMember("m-1", name, "", "")

        async def _undo_create(self, member) -> None:
            w.undone.append((self.app, member.member_id))

    monkeypatch.setattr(app_members_sdk, "AppMembersSDK", _Members)
    monkeypatch.setattr(
        app_members_agent, "is_own_agent", lambda app, agent: agent in w.shipped[app]
    )
    monkeypatch.setattr(
        route,
        "_bot_row",
        lambda name, member_id, app: {"id": name, "object": "bot", "status": "idle"},
    )
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: Mock(spec=["log_api_access"]))
    monkeypatch.setattr(installed, "sel", lambda: Mock(spec=["log_api_access"]))
    return w


def _sdk_row(app: str, code: str) -> None:
    from kiro_crew.sel import sel

    sel().log_api_access(
        caller=f"app:{app}",
        operation="app_member_create",
        outcome="denied",
        source="app_context",
        resources="",
        error=code,
    )


def _installed_token(store, app: str) -> str:
    scopes = crew_api_grant._approved_now(app)
    assert scopes is not None
    installed.turn_on(
        store, app, installed.InstalledTerms(app, scopes[0], INSTALL), caller="app_enable"
    )
    return installed.access_token(store, app, kit.ISSUER)["access_token"]


class _Body:
    """A request body read in chunks, as a chunked or a sized body arrives."""

    def __init__(self, data: bytes) -> None:
        self._data = data

    async def iter_chunked(self, size: int):
        for start in range(0, len(self._data), size):
            yield self._data[start : start + size]


def _request(body: Any, token: str = "", *, chunked: bool = False):
    app = web.Application()
    app["state"] = SimpleNamespace(owner_id=OWNER, _slots={})
    data = body if isinstance(body, bytes) else json.dumps(body).encode()
    headers = {"Transfer-Encoding": "chunked"} if chunked else {"Content-Length": str(len(data))}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = make_mocked_request(
        "POST",
        route.PATH,
        headers=headers,
        app=app,
        payload=_Body(data),
        transport=Mock(
            get_extra_info=lambda name, default=None: (
                ("127.0.0.1", 5476) if name in ("peername", "sockname") else default
            )
        ),
    )
    resource = app.router.add_post(route.PATH, route.api_bot_create)
    request._match_info = UrlMappingMatchInfo({}, resource)
    request._match_info.add_app(app)
    request._read_bytes = data
    request["app"] = ""
    request["user"] = OWNER
    return request


def _as_app(request, store, token: str):
    credential = store.verify(token)
    assert credential is not None
    request["user"] = f"app:{credential.grant_id}"
    request["app"] = f"local-grant:{credential.grant_id}"
    request["is_dashboard_user"] = False
    request[CREDENTIAL_KEY] = credential
    return request


async def _call(request) -> tuple[int, Any]:
    response = await route.api_bot_create(request)
    assert response.headers["Crew-API-Version"] == "1.0"
    return response.status, json.loads(response.body)


async def _app_creates(store, app: str, body: Any) -> tuple[int, Any]:
    token = _installed_token(store, app)
    return await _call(_as_app(_request(body, token), store, token))


# ── who reaches it ────────────────────────────────────────────────────────────


async def test_an_installed_app_makes_a_bot_from_its_own_agent(store, world) -> None:
    status, body = await _app_creates(store, APP_A, {"template": "triager", "name": "Triage"})
    assert status == 201, body
    assert (body["id"], body["object"]) == ("Triage", "bot")
    # The App is the grant's own, never a name the request carried.
    assert world.creates == [(APP_A, "Triage", "", "triager")]


def _drop(world, key: str) -> None:
    world.manifests[APP_A] = {k: v for k, v in world.manifests[APP_A].items() if k != key}


def _approve(world, family: str, value: Any) -> None:
    world.approved[(APP_A, family)] = value


def _revoke(world, store, clock) -> None:
    installed.remove(store, APP_A, caller="app_uninstall")


#: Everything a create is judged on before the Bot is made, each lost while it is made:
#: how it goes, and the check's own answer.
LOST = {
    "token expired": (lambda w, s, c: setattr(c, "now", c.now + 3600), 401, "invalid_token"),
    "grant revoked": (_revoke, 401, "token_revoked"),
    "app reinstalled": (lambda w, s, c: setattr(w, "install", "j" * 64), 403, "grant_paused"),
    "app turned off": (lambda w, s, c: w.enabled.discard(APP_A), 403, "grant_paused"),
    "preview off": (lambda w, s, c: setattr(w, "preview", False), 403, "grant_paused"),
    "scope not declared": (
        lambda w, s, c: w.manifests[APP_A].update(crewApi=["bots:read"]),
        403,
        "insufficient_scope",
    ),
    "scope not approved": (
        lambda w, s, c: _approve(w, crew_api_grant.GRANT_FAMILY, ["bots:read"]),
        403,
        "insufficient_scope",
    ),
    "members not declared": (lambda w, s, c: _drop(w, "members"), 403, "entitlement_required"),
    "members not approved": (
        lambda w, s, c: _approve(w, "members", []),
        403,
        "entitlement_required",
    ),
    "agent not shipped": (lambda w, s, c: w.shipped[APP_A].clear(), 404, "not_found"),
}


@pytest.mark.parametrize("lost", LOST)
async def test_what_goes_while_the_bot_is_made_keeps_no_bot(store, clock, world, lost) -> None:
    go, status, code = LOST[lost]
    world.during_create = lambda: go(world, store, clock)
    got, body = await _app_creates(store, APP_A, {"template": "triager", "name": "Triage"})
    assert (got, body["error"]["code"]) == (status, code), body
    assert "id" not in body
    assert len(world.creates) == 1 and world.undone == [(APP_A, "m-1")]


@pytest.mark.parametrize(
    "when, row", [("before", "token-invalid"), ("while made", "token-invalid")]
)
async def test_a_grant_record_that_cannot_be_read_leaves_one_denied_row(
    store, world, monkeypatch, when, row
) -> None:
    from kiro_crew.dashboard import crew_api_auth

    sink = Mock(spec=["log_api_access"])
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: sink)
    monkeypatch.setattr(crew_api_auth, "sel", lambda: sink)
    token = _installed_token(store, APP_A)
    request = _as_app(_request({"template": "triager", "name": "Triage"}, token), store, token)

    def _breaks() -> None:
        monkeypatch.setattr(store, "verify", Mock(side_effect=OSError("disk")))

    if when == "before":
        _breaks()
    else:
        world.during_create = _breaks
    status, body = await _call(request)
    assert (status, body["error"]["code"]) == (401, "invalid_token")
    made = 0 if when == "before" else 1
    assert (len(world.creates), world.undone) == (made, [(APP_A, "m-1")] * made)
    rows = [call.kwargs for call in sink.log_api_access.call_args_list]
    assert [found["error"] for found in rows if found["outcome"] == "denied"] == [row]


@pytest.mark.parametrize("change", ["grant_id", "kind", "app"])
async def test_another_credential_after_the_create_keeps_no_bot(
    store, world, monkeypatch, change
) -> None:
    from kiro_crew.dashboard import crew_api_auth

    other = {"grant_id": "g-other", "kind": la.KIND_LOCAL, "app": APP_B}[change]
    real = crew_api_auth.recheck_app_credential

    async def _swapped(request, **kwargs):
        answer = await real(request, **kwargs)
        if world.creates:
            request[CREDENTIAL_KEY] = dataclasses.replace(
                request[CREDENTIAL_KEY], **{change: other}
            )
        return answer

    monkeypatch.setattr(crew_api_auth, "recheck_app_credential", _swapped)
    status, body = await _app_creates(store, APP_A, {"template": "triager", "name": "Triage"})
    assert status == (401 if change == "grant_id" else 403), body
    assert world.undone == [(APP_A, "m-1")]


async def test_a_create_that_cannot_be_judged_again_keeps_no_bot(store, world, monkeypatch) -> None:
    real = route._app_refusal

    def _broken(app, template):
        if world.creates:
            raise OSError("disk")
        return real(app, template)

    monkeypatch.setattr(route, "_app_refusal", _broken)
    status, body = await _app_creates(store, APP_A, {"template": "triager", "name": "Triage"})
    assert (status, body["error"]["code"]) == (503, "instance_unavailable")
    assert world.undone == [(APP_A, "m-1")]


async def test_a_handler_cancelled_after_the_write_still_takes_the_bot_back(
    store, clock, world, monkeypatch
) -> None:
    """A gateway that stops while the new Bot's row is read, its token expired meanwhile."""
    loop = asyncio.get_running_loop()

    def _row(name, member_id, app):
        # Queued before this thread's own result, so the cancel lands on the read.
        loop.call_soon_threadsafe(call.cancel)
        return {"id": name}

    monkeypatch.setattr(route, "_bot_row", _row)
    world.during_create = lambda: setattr(clock, "now", clock.now + 3600)
    call = asyncio.ensure_future(
        _app_creates(store, APP_A, {"template": "triager", "name": "Triage"})
    )
    with pytest.raises(asyncio.CancelledError):
        await call
    assert len(world.creates) == 1 and world.undone == [(APP_A, "m-1")]


async def test_the_app_is_judged_off_the_event_loop_before_and_after(
    store, world, monkeypatch
) -> None:
    threads = []
    real = route._app_refusal

    def _seen(app, template):
        threads.append((len(world.creates), threading.current_thread()))
        return real(app, template)

    monkeypatch.setattr(route, "_app_refusal", _seen)
    status, _ = await _app_creates(store, APP_A, {"template": "triager", "name": "Triage"})
    assert (status, [made for made, _ in threads]) == (201, [0, 1])
    assert all(t is not threading.main_thread() for _, t in threads)


@pytest.mark.parametrize("lost", ["members not declared", "agent not shipped"])
async def test_what_is_gone_before_the_create_makes_nothing(store, clock, world, lost) -> None:
    go, status, code = LOST[lost]
    go(world, store, clock)
    got, body = await _app_creates(store, APP_A, {"template": "triager", "name": "Triage"})
    assert (got, body["error"]["code"], world.creates) == (status, code, [])


async def test_a_bot_whose_row_cannot_be_read_is_not_answered_as_made(
    store, world, monkeypatch
) -> None:
    def _gone(name, member_id, app):
        raise KeyError(name)

    monkeypatch.setattr(route, "_bot_row", _gone)
    status, body = await _app_creates(store, APP_A, {"template": "triager", "name": "Triage"})
    assert (status, body["error"]["code"]) == (503, "instance_unavailable")


@pytest.mark.parametrize(
    "found", [None, {"member_id": "m-2", "source": APP_A}, {"member_id": "m-1", "source": APP_B}]
)
def test_the_row_is_only_the_bot_this_create_made(monkeypatch, found) -> None:
    from kiro_crew.config import loader

    agents = {} if found is None else {"Triage": SimpleNamespace(**found)}
    monkeypatch.setattr(
        loader.KiroCrewConfig, "load", classmethod(lambda cls: SimpleNamespace(agents=agents))
    )
    with pytest.raises(KeyError):
        REAL_BOT_ROW("Triage", "m-1", APP_A)


async def test_a_chunked_body_is_read_and_held_to_the_cap(store, world) -> None:
    token = _installed_token(store, APP_A)
    ok = _as_app(
        _request({"template": "triager", "name": "Triage"}, token, chunked=True), store, token
    )
    assert (await _call(ok))[0] == 201
    big = _as_app(_request(b"x" * (route.BODY_MAX + 1), token, chunked=True), store, token)
    status, body = await _call(big)
    assert (status, body["error"]["code"]) == (413, "payload_too_large")


async def test_the_token_auth_admits_an_installed_grant_and_refuses_a_local_one(
    store, clock, world
) -> None:
    good = _installed_token(store, APP_A)
    resp, _, ran = await kit._send(path=route.PATH, method="POST", headers=kit._bearer(good))
    assert (resp.status, ran) == (200, True)
    # A local grant cannot even ask for the scope or the entitlement.
    for ask in ({"scope": "bots:create"}, {"scope": "bots:create", "entitlements": "bots.create"}):
        kind, location = store.authorize(
            {
                "response_type": "code",
                "client_id": APP_A,
                "client_name": "Imitator",
                "redirect_uri": kit.REDIRECT,
                "state": "xyz",
                "code_challenge": kit.CHALLENGE,
                "code_challenge_method": "S256",
                **ask,
            }
        )
        assert kind == "redirect" and "error=" in location
    assert store.pending() == []
    local = kit._grant(store, clock, client_id=APP_A, scope="bots:read")["access_token"]
    resp, _, ran = await kit._send(path=route.PATH, method="POST", headers=kit._bearer(local))
    assert (resp.status, ran, kit._error(resp)["code"]) == (403, False, "entitlement_required")


async def test_an_app_whose_manifest_lacks_bots_create_is_refused(store, world) -> None:
    token = _installed_token(store, APP_B)
    resp, _, ran = await kit._send(path=route.PATH, method="POST", headers=kit._bearer(token))
    assert (resp.status, ran) == (403, False)
    assert world.creates == []


async def test_a_local_credential_handed_to_the_handler_is_refused(store, clock, world) -> None:
    tokens = kit._grant(store, clock, client_id=APP_A, scope="bots:read")
    request = _as_app(_request({"template": "t", "name": "n"}), store, tokens["access_token"])
    credential = request[CREDENTIAL_KEY]
    request[CREDENTIAL_KEY] = la.LocalCredential(
        client_id=APP_A,
        grant_id=credential.grant_id,
        scopes=frozenset({"bots:create"}),
        namespace=credential.namespace,
        entitlements=frozenset({"bots.create"}),
    )
    status, body = await _call(request)
    assert (status, body["error"]["code"], world.creates) == (403, "entitlement_required", [])


async def test_the_owners_session_makes_no_bot_here(store, world) -> None:
    request = _request({"template": "t", "name": "n"})
    request["is_dashboard_user"] = True
    status, body = await _call(request)
    assert (status, body["error"]["code"], world.creates) == (422, "capability_unavailable", [])


async def _token_of(caller: str, store, clock) -> str:
    if caller == la.KIND_INSTALLED:
        return _installed_token(store, APP_A)
    if caller == la.KIND_LOCAL:
        return kit._grant(store, clock, client_id=APP_A, scope="bots:read")["access_token"]
    terms = entry.EntryTerms(client_name="Notes", scopes=("bots:read",), bots=(), identities={})
    _, client_id, secret = entry.create(store, terms, caller=OWNER)
    return entry.access_token(store, client_id, secret, kit.ISSUER)[1]["access_token"]


@pytest.mark.parametrize(
    "caller, preview, answer",
    [
        (la.KIND_LOCAL, False, (404, "not_found")),
        (la.KIND_LOCAL, True, (403, "entitlement_required")),
        (la.KIND_ENTRY, False, (404, "not_found")),
        (la.KIND_ENTRY, True, (403, "entitlement_required")),
        (la.KIND_INSTALLED, False, (403, "grant_paused")),
        (la.KIND_INSTALLED, True, None),
    ],
)
async def test_what_each_kind_of_caller_is_told_with_the_preview_off_and_on(
    store, clock, world, monkeypatch, caller, preview, answer
) -> None:
    from kiro_crew.dashboard import crew_api_auth

    token = await _token_of(caller, store, clock)
    if caller == la.KIND_ENTRY:
        # The socket it came in on, which the entry gate records.
        monkeypatch.setattr(crew_api_auth, "is_entry_request", lambda request: True)
    world.preview = preview
    resp, _, ran = await kit._send(path=route.PATH, method="POST", headers=kit._bearer(token))
    if answer is None:
        assert (resp.status, ran) == (200, True)
    else:
        assert (resp.status, kit._error(resp)["code"], ran) == (*answer, False)


@pytest.mark.parametrize("caller", [la.KIND_INSTALLED, la.KIND_LOCAL, "owner"])
async def test_the_preview_turned_off_after_token_auth_makes_nothing(
    store, clock, world, caller
) -> None:
    request = _request({"template": "t", "name": "n"})
    if caller == "owner":
        request["is_dashboard_user"] = True
    else:
        request = _as_app(request, store, await _token_of(caller, store, clock))
    world.preview = False
    status, body = await _call(request)
    told = (403, "grant_paused") if caller == la.KIND_INSTALLED else (404, "not_found")
    assert ((status, body["error"]["code"]), world.creates) == (told, [])


def test_local_authorization_offers_neither_the_scope_nor_the_entitlement() -> None:
    assert "bots:create" not in la.SCOPES and "bots:create" not in la.ENTITLED_SCOPES
    assert "bots.create" not in la.ENTITLEMENTS
    assert crew_api_grant.INSTALLED_ONLY_SCOPES["bots:create"] == "bots.create"


# ── what it answers ───────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "body",
    [
        {"template": "t", "name": "n", "instructions": "do anything"},
        {"template": "t", "name": "n", "model": "big"},
        {"template": "t", "name": "n", "tools": []},
    ],
)
async def test_a_prompt_model_or_tools_is_unsupported(store, world, body) -> None:
    status, answer = await _app_creates(store, APP_A, body)
    assert (status, answer["error"]["code"], world.creates) == (400, "unsupported_parameter", [])


@pytest.mark.parametrize(
    "body",
    [
        {"name": "n"},
        {"template": "t"},
        {"template": 1, "name": "n"},
        [],
        {"template": "t", "name": "n" * 81},
    ],
)
async def test_a_missing_or_malformed_field_is_invalid(store, world, body) -> None:
    status, answer = await _app_creates(store, APP_A, body)
    assert (status, answer["error"]["code"], world.creates) == (400, "invalid_request", [])


@pytest.mark.parametrize(
    ("code", "status", "error"),
    [
        ("not_own_agent", 404, "not_found"),
        ("name_taken", 409, "name_taken"),
        ("not_approved", 403, "entitlement_required"),
        ("not_enabled", 403, "grant_paused"),
        ("agent_uncarried", 422, "capability_unavailable"),
        ("write_failed", 503, "instance_unavailable"),
    ],
)
async def test_each_refusal_of_the_create_is_answered(store, world, code, status, error) -> None:
    world.refuse = code
    got, answer = await _app_creates(store, APP_A, {"template": "t", "name": "n"})
    assert (got, answer["error"]["code"]) == (status, error)
    told = "bots.create" if error == "entitlement_required" else None
    assert answer["error"].get("entitlement") == told


async def test_a_taken_name_is_not_told_to_an_app_revoked_while_it_waited(
    store, world, clock, monkeypatch
) -> None:
    """The create waits for the config lock: the App is taken away while it does, and
    a taken name would tell it of a Bot it may not see."""
    create = app_members_sdk.AppMembersSDK.create

    async def _revoked_first(self: Any, *args: Any, **kwargs: Any) -> Any:
        _revoke(world, store, clock)
        return await create(self, *args, **kwargs)

    monkeypatch.setattr(app_members_sdk.AppMembersSDK, "create", _revoked_first)
    world.refuse = "name_taken"
    status, body = await _app_creates(store, APP_A, {"template": "t", "name": "n"})
    assert status == 401, body
    assert "taken" not in json.dumps(body)


async def test_a_refusal_of_the_make_is_judged_by_the_members_grant_too(
    store, world, monkeypatch
) -> None:
    """The App may make no Bots by the time the make is refused for another reason."""
    create = app_members_sdk.AppMembersSDK.create

    async def _dropped_first(self: Any, *args: Any, **kwargs: Any) -> Any:
        _drop(world, "members")
        return await create(self, *args, **kwargs)

    monkeypatch.setattr(app_members_sdk.AppMembersSDK, "create", _dropped_first)
    world.refuse = "agent_uncarried"
    status, body = await _app_creates(store, APP_A, {"template": "t", "name": "n"})
    assert (status, body["error"]["code"]) == (403, "entitlement_required"), body


async def test_an_unexpected_failure_of_the_create_is_a_contract_error(store, world) -> None:
    def _boom():
        raise OSError("disk")

    world.during_create = _boom
    status, body = await _app_creates(store, APP_A, {"template": "t", "name": "n"})
    assert (status, body["error"]["code"]) == (500, "internal_error")


async def test_a_body_that_is_not_its_encoding_is_invalid(store, world) -> None:
    token = _installed_token(store, APP_A)
    request = _as_app(_request(b"hello", token), store, token)

    async def _broken(size):
        raise web.RequestPayloadError("Can not decode content-encoding: gzip")
        yield b""

    request._payload.iter_chunked = _broken
    status, body = await _call(request)
    assert (status, body["error"]["code"], world.creates) == (400, "invalid_request", [])


# ── the Bots it made join its range ──────────────────────────────────────────


def _roster(**agents: tuple[str, str]) -> Any:
    return SimpleNamespace(
        degraded_sections=set(),
        agents={
            name: SimpleNamespace(source=source, member_id=member_id)
            for name, (source, member_id) in agents.items()
        },
    )


def test_own_bot_names_are_the_apps_bots_that_still_hold_their_id(monkeypatch) -> None:
    monkeypatch.setattr(app_members_sdk, "grant_refusal", lambda name: "")
    cfg = _roster(mine=(APP_A, "m-1"), theirs=(APP_B, "m-2"), person=("kirocrew", "m-3"))
    now_is = {"mine": "m-1", "theirs": "m-2", "person": "m-3"}
    assert crew_api_grant.own_bot_names(APP_A, cfg, now_is) == ["mine"]
    # A Bot re-made under the name holds another id.
    assert crew_api_grant.own_bot_names(APP_A, cfg, {"mine": "m-9"}) == []


def test_own_bot_names_are_none_once_the_members_grant_is_gone(monkeypatch) -> None:
    monkeypatch.setattr(app_members_sdk, "grant_refusal", lambda name: "not_approved")
    cfg = _roster(mine=(APP_A, "m-1"))
    assert crew_api_grant.own_bot_names(APP_A, cfg, {"mine": "m-1"}) == []


async def test_a_grant_with_bots_create_reaches_the_bots_its_app_made(
    store, world, monkeypatch
) -> None:
    from kiro_crew.config import loader

    _installed_token(store, APP_A)
    (view,) = store.grants()
    cfg = _roster(mine=(APP_A, "m-1"), other=(APP_B, "m-2"))
    monkeypatch.setattr(loader.KiroCrewConfig, "load", classmethod(lambda cls: cfg))
    monkeypatch.setattr(app_members_sdk, "grant_refusal", lambda name: "")
    monkeypatch.setattr(crew_api_grant, "ticked_bot_names", lambda name, now_is: [])
    now_is = {"mine": "m-1", "other": "m-2"}
    assert store.bots_in_range(view["grant_id"], now_is) == ["mine"]
    # Without bots:create the App's own Bots are not added.
    world.approved[(APP_A, crew_api_grant.GRANT_FAMILY)] = ["bots:read"]
    assert store.bots_in_range(view["grant_id"], now_is) == []


@pytest.mark.parametrize("endpoint", ["app", "owner"])
@pytest.mark.parametrize(
    "ticked, made, shown",
    [
        (["picked"], [], {"mode": "selected", "ids": ["picked"]}),
        ([], ["mine"], {"mode": "app_created", "ids": ["mine"]}),
        (
            ["picked"],
            ["mine"],
            {"mode": "selected", "ids": ["picked"], "app_created_ids": ["mine"]},
        ),
        # The owner also ticked a Bot the App made: it is a picked one.
        (["mine"], ["mine"], {"mode": "selected", "ids": ["mine"]}),
    ],
    ids=["ticked", "made", "both", "ticked-and-made"],
)
async def test_reading_the_grant_tells_the_bots_it_made_from_the_ticked_ones(
    store, world, monkeypatch, endpoint, ticked, made, shown
) -> None:
    from kiro_crew.apps import routes_bot_grants
    from kiro_crew.config import loader
    from kiro_crew.dashboard import crew_api_grant_requests, crew_api_grant_self

    token = _installed_token(store, APP_A)
    cfg = _roster(picked=("kirocrew", "m-1"), mine=(APP_A, "m-2"))
    monkeypatch.setattr(loader.KiroCrewConfig, "load", classmethod(lambda cls: cfg))
    monkeypatch.setattr(crew_api_grant, "ticked_bot_names", lambda name, now_is: list(ticked))
    monkeypatch.setattr(crew_api_grant, "own_bot_names", lambda name, config, now_is: list(made))
    monkeypatch.setattr(la, "gateway_local_authorization", lambda: store)
    request = _as_app(_request({}, token), store, token)
    if endpoint == "app":
        answer = await crew_api_grant_self.api_grant_self(request)
        row = json.loads(answer.body)
    else:

        async def _is_the_owner(request, operation):
            return None

        monkeypatch.setattr(crew_api_grant_requests, "_host_owner_refusal", _is_the_owner)
        answer = await crew_api_grant_requests.list_grants(request)
        (row,) = json.loads(answer.body)["data"]
    assert row["bots"] == shown
    # The App's page names every Bot it made beside the ticks.
    # A ticked one stays named: unticking it would not end the App's access.
    assert routes_bot_grants._view(APP_A)["appCreatedBots"] == made
    # What it may use is both, whatever the grant view calls them.
    now_is = {"picked": "m-1", "mine": "m-2"}
    in_range = store.bots_in_range(row["id"], now_is)
    assert in_range == [*shown["ids"], *shown.get("app_created_ids", [])]


#: Each way the App's grant stops reaching the Bots the App made.
UNUSABLE = {
    "paused": lambda w, s, c, grant_id: s.update(grant_id, pause=True, bots=None, caller=OWNER),
    "expired": lambda w, s, c, grant_id: setattr(
        c, "now", s._load()["grants"][grant_id]["expires_at"] + 1
    ),
    "revoked": lambda w, s, c, grant_id: _revoke(w, s, c),
    "app turned off": lambda w, s, c, grant_id: w.enabled.discard(APP_A),
    "app reinstalled": lambda w, s, c, grant_id: setattr(w, "install", "j" * 64),
    "preview off": lambda w, s, c, grant_id: setattr(w, "preview", False),
    "no Bot permission": lambda w, s, c, grant_id: _approve(
        w, crew_api_grant.GRANT_FAMILY, ["bots:create"]
    ),
    "roster damaged": lambda w, s, c, grant_id: w.roster.degraded_sections.add("agents"),
}


@pytest.mark.parametrize("gone", UNUSABLE)
async def test_the_app_page_names_no_made_bot_the_grant_cannot_reach(
    store, clock, world, monkeypatch, gone
) -> None:
    from kiro_crew.apps import routes_bot_grants
    from kiro_crew.config import loader

    world.roster = _roster(mine=(APP_A, "m-1"))
    monkeypatch.setattr(loader.KiroCrewConfig, "load", classmethod(lambda cls: world.roster))
    monkeypatch.setattr(crew_api_grant, "own_bot_names", lambda name, config, now_is: ["mine"])
    monkeypatch.setattr(la, "gateway_local_authorization", lambda: store)
    _installed_token(store, APP_A)
    (grant_id,) = store._load()["grants"]
    assert routes_bot_grants._view(APP_A)["appCreatedBots"] == ["mine"]
    UNUSABLE[gone](world, store, clock, grant_id)
    assert routes_bot_grants._view(APP_A)["appCreatedBots"] == []
