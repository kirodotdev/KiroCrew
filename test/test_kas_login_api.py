"""Tests for the KAS-login HTTP surface: handlers (unit, faked request) + the
loopback callback listener (real socket, real aiohttp client).

Handlers are exercised without a running gateway: they only touch
``request.app['kas_login_service']`` and the JSON body, so a minimal fake
request object is enough to pin the HTTP contract, including the machine-
readable ``code`` on every non-2xx body.
"""

from __future__ import annotations

import asyncio
import json
import socket

import aiohttp
import pytest

from kiro_crew.auth.login.builder_id import StartUrlRejectedError
from kiro_crew.auth.login.portal import PortalAuthError, wait_for_callback
from kiro_crew.auth.service import (
    InvalidStartUrlError,
    KasLoginService,
    LoopbackUnavailableError,
    UnknownIdentityError,
    UnknownLoginError,
)
from kiro_crew.dashboard.handlers import kas_login
from kiro_crew.dashboard.handlers.kas_login import (
    api_kas_login_begin_device,
    api_kas_login_begin_loopback,
    api_kas_login_begin_profile_choice,
    api_kas_login_cancel,
    api_kas_login_logout,
    api_kas_login_poll,
    api_kas_login_status,
)
from kiro_crew.testing.wait import await_until


class _FakeState:
    owner_id = ""


class _FakeRequest:
    def __init__(self, service, body=None, *, owner=True):
        app = {"kas_login_service": service} if service is not None else {}
        app["state"] = _FakeState()
        self.app = app
        self._body = body
        self.path = "/api/kas-login"
        # is_owner_dashboard_request reads request["app"] (the app-scope claim, ""
        # for the dashboard owner) and request.get("user"); a local-owner subject
        # with an empty app scope is the owner.
        self._items = {"app": "", "user": "local-app" if owner else "someone-else"}

    def __getitem__(self, key):
        return self._items[key]

    def __contains__(self, key):
        return key in self._items

    async def json(self):
        if self._body is None:
            raise ValueError("no body")
        return self._body

    def get(self, key, default=""):
        return self._items.get(key, default)


class _StubService(KasLoginService):
    """Overrides the orchestration methods so handler tests need no store/network."""

    def __init__(self):  # deliberately skips parent init: handlers never reach it
        self.calls = []

    async def status(self):
        self.calls.append("status")
        return {
            "authenticated": False,
            "provider": "",
            "identity": "",
            "transport": "device",
            "expires_at": None,
            "expired": False,
            "has_refresh_token": False,
            "refresh_rejected": False,
            "usable": False,
        }

    async def begin_device(self, provider_str, *, start_url="", region="", replaces=""):
        self.calls.append(("begin", provider_str, replaces))
        if replaces and replaces not in ("social", "builder_id", "identity_center", "external_idp"):
            raise UnknownIdentityError(replaces)
        if provider_str == "facebook":
            raise ValueError(provider_str)
        if start_url == "malformed":
            malformed = InvalidStartUrlError("Start URL must use https.")
            malformed.reason = "not_https"
            raise malformed
        if start_url == "refused-by-aws":
            raise StartUrlRejectedError("AWS did not accept the start URL.")
        if start_url == "refused-in-region":
            bare = StartUrlRejectedError("AWS refused the sign-in.")
            bare.names_start_url = False
            raise bare
        return {
            "login_id": "lid-1",
            "user_code": "ABCD",
            "verification_uri_complete": "https://v?c=ABCD",
            "expires_at": "2026-01-01T00:00:00+00:00",
        }

    async def poll_device(self, login_id, profile_arn=None):
        self.calls.append(("poll", login_id))
        if login_id == "gone":
            raise UnknownLoginError(login_id)
        return {"status": "pending"}

    async def logout(self, identity):
        self.calls.append(("logout", identity))
        if identity != "social":
            raise ValueError(identity)

    async def begin_loopback(self, provider_str, *, replaces="", **_organization_hints):
        self.calls.append(("loopback", provider_str, replaces))
        if provider_str == "facebook":
            raise ValueError(provider_str)
        if provider_str == "github":
            raise LoopbackUnavailableError("every allowlisted port is busy")
        return {
            "login_id": "lid-lb",
            "auth_url": "https://app.kiro.dev/signin?state=s",
            "port": 8337,
            "expires_at": "2026-01-01T00:00:00+00:00",
        }

    async def cancel(self, login_id):
        self.calls.append(("cancel", login_id))


@pytest.fixture(autouse=True)
def _mute_sel(monkeypatch):
    # Audits must not write to the real SEL store from unit tests.
    class _NullSel:
        def log_api_access(self, **kwargs):
            pass

    monkeypatch.setattr(kas_login, "sel", lambda: _NullSel())


def _body(resp) -> dict:
    return json.loads(resp.text)


@pytest.mark.asyncio
async def test_all_handlers_503_with_code_when_service_unavailable(monkeypatch):
    # The service is built lazily on first request; if construction fails, the
    # handlers surface a coded 503 rather than crashing.
    def _boom(*_a, **_k):
        raise RuntimeError("no data home")

    monkeypatch.setattr(kas_login, "TokenStore", _boom)
    for handler, body in (
        (api_kas_login_status, None),
        (api_kas_login_begin_device, {"provider": "google"}),
        (api_kas_login_poll, {"login_id": "x"}),
        (api_kas_login_logout, {"identity": "social"}),
        (api_kas_login_begin_loopback, {"provider": "google"}),
        (api_kas_login_cancel, {"login_id": "x"}),
        (api_kas_login_begin_profile_choice, None),
    ):
        resp = await handler(_FakeRequest(None, body))
        assert resp.status == 503
        assert _body(resp)["code"] == "kas_login_unavailable"


@pytest.mark.asyncio
async def test_status_ok():
    resp = await api_kas_login_status(_FakeRequest(_StubService()))
    assert resp.status == 200
    body = _body(resp)
    assert body["transport"] == "device"
    # The usability fields the sign-in card renders are passed through as the
    # service answers them -- the handler adds nothing and hides nothing.
    for key in ("expires_at", "expired", "has_refresh_token", "refresh_rejected", "usable"):
        assert key in body


@pytest.mark.asyncio
@pytest.mark.parametrize("edition_name, organisation_only", [("lts", True), ("oss", False)])
async def test_status_says_whether_only_company_sso_can_start(
    monkeypatch, edition_name, organisation_only
):
    """The chooser hides the personal sign-ins on the edition whose checks refuse them."""
    monkeypatch.setattr("kiro_crew.edition.EDITION", edition_name)
    resp = await api_kas_login_status(_FakeRequest(_StubService()))
    assert _body(resp)["organisation_only"] is organisation_only


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["builder_id", "google", "github"])
async def test_an_lts_build_refuses_a_personal_sign_in_before_it_starts(monkeypatch, provider):
    """Stored in the vault, a Builder ID or social sign-in is the one LTS sign-in and
    the LTS checks refuse it, closing the gate on the whole dashboard. Neither
    transport may start one; company SSO still starts."""
    monkeypatch.setattr("kiro_crew.edition.EDITION", "lts")
    service = _StubService()
    for handler in (api_kas_login_begin_device, api_kas_login_begin_loopback):
        resp = await handler(_FakeRequest(service, {"provider": provider}))
        assert resp.status == 400, handler.__name__
        assert _body(resp)["code"] == "organisation_sign_in_required"
    assert service.calls == []
    resp = await api_kas_login_begin_device(
        _FakeRequest(service, {"provider": "idc", "start_url": "https://acme.awsapps.com/start"})
    )
    assert resp.status == 200
    assert service.calls == [("begin", "idc", "")]


@pytest.mark.asyncio
async def test_begin_device_ok():
    resp = await api_kas_login_begin_device(_FakeRequest(_StubService(), {"provider": "google"}))
    assert resp.status == 200
    assert _body(resp)["login_id"] == "lid-1"


@pytest.mark.asyncio
async def test_begin_passes_replaces_through_and_rejects_an_unknown_slot():
    """An account switch names the slot it replaces; the handler forwards it as-is
    on both transports and answers a coded 400 (not `invalid_provider`) when the
    slot is not one the store has."""
    svc = _StubService()
    resp = await api_kas_login_begin_device(
        _FakeRequest(svc, {"provider": "google", "replaces": "identity_center"})
    )
    assert resp.status == 200
    assert svc.calls[-1] == ("begin", "google", "identity_center")
    resp = await api_kas_login_begin_loopback(
        _FakeRequest(svc, {"provider": "google", "replaces": "builder_id"})
    )
    assert resp.status == 200
    assert svc.calls[-1] == ("loopback", "google", "builder_id")
    resp = await api_kas_login_begin_device(
        _FakeRequest(svc, {"provider": "google", "replaces": "../etc"})
    )
    assert resp.status == 400
    assert _body(resp)["code"] == "invalid_identity"


@pytest.mark.asyncio
async def test_begin_device_missing_and_unknown_provider():
    resp = await api_kas_login_begin_device(_FakeRequest(_StubService(), {}))
    assert resp.status == 400
    assert _body(resp)["code"] == "invalid_provider"

    resp = await api_kas_login_begin_device(_FakeRequest(_StubService(), {"provider": "facebook"}))
    assert resp.status == 400
    assert _body(resp)["code"] == "invalid_provider"


@pytest.mark.parametrize(
    "start_url, reason", [("malformed", "not_https"), ("refused-by-aws", "aws_rejected")]
)
@pytest.mark.asyncio
async def test_begin_device_bad_start_url_is_a_coded_400_with_the_reason(start_url, reason):
    """Whether Crew or AWS refuses the start URL, the form gets a 400 it can fix
    with the reason as the message, not a 502 that reads as an outage, and the
    reason's name, which the form says in the user's language."""
    resp = await api_kas_login_begin_device(
        _FakeRequest(_StubService(), {"provider": "idc", "start_url": start_url})
    )
    assert resp.status == 400
    body = _body(resp)
    assert body["code"] == "invalid_start_url"
    assert body.get("reason") == reason
    assert "start url" in body["error"].lower()


@pytest.mark.asyncio
async def test_begin_device_bare_aws_refusal_names_the_start_url_or_the_region():
    """AWS's bare "Invalid request" names neither field, so the form is told either
    may be wrong instead of having the start URL blamed alone."""
    resp = await api_kas_login_begin_device(
        _FakeRequest(_StubService(), {"provider": "idc", "start_url": "refused-in-region"})
    )
    assert resp.status == 400
    assert _body(resp)["code"] == "start_url_or_region_rejected"


@pytest.mark.asyncio
async def test_begin_device_malformed_json_is_400():
    resp = await api_kas_login_begin_device(_FakeRequest(_StubService(), None))
    assert resp.status == 400
    assert _body(resp)["code"] == "invalid_provider"


@pytest.mark.asyncio
async def test_poll_ok_and_missing_and_unknown():
    resp = await api_kas_login_poll(_FakeRequest(_StubService(), {"login_id": "lid-1"}))
    assert resp.status == 200
    assert _body(resp)["status"] == "pending"

    resp = await api_kas_login_poll(_FakeRequest(_StubService(), {}))
    assert resp.status == 400
    assert _body(resp)["code"] == "missing_login_id"

    resp = await api_kas_login_poll(_FakeRequest(_StubService(), {"login_id": "gone"}))
    assert resp.status == 404
    assert _body(resp)["code"] == "unknown_login_id"


@pytest.mark.asyncio
async def test_poll_answers_a_sign_out_during_the_login_as_the_begin_409():
    """The code the service returns when a sign-out (this gateway's or a shell's)
    landed while the login was pending must not reach the card as a plain
    terminal answer -- that path restarts the provider on the device flow."""

    class _SignedOut(_StubService):
        async def poll_device(self, login_id, profile_arn=None):
            return {"status": "error", "code": "signed_out_during_login"}

    resp = await api_kas_login_poll(_FakeRequest(_SignedOut(), {"login_id": "lid-1"}))
    assert resp.status == 409
    assert _body(resp)["code"] == "signed_out_during_login"


@pytest.mark.parametrize("code", ["no_kiro_profile", "profile_lookup_failed"])
@pytest.mark.asyncio
async def test_poll_passes_a_profile_failure_code_through_to_the_card(code):
    class _NoProfile(_StubService):
        async def poll_device(self, login_id, profile_arn=None):
            return {"status": "error", "code": code}

    resp = await api_kas_login_poll(_FakeRequest(_NoProfile(), {"login_id": "lid-1"}))
    assert resp.status == 200
    assert _body(resp) == {"status": "error", "code": code}


@pytest.mark.asyncio
async def test_logout_ok_and_invalid_identity():
    resp = await api_kas_login_logout(_FakeRequest(_StubService(), {"identity": "social"}))
    assert resp.status == 200
    assert _body(resp) == {"ok": True}

    resp = await api_kas_login_logout(_FakeRequest(_StubService(), {"identity": "bogus"}))
    assert resp.status == 400
    assert _body(resp)["code"] == "invalid_identity"


@pytest.mark.asyncio
async def test_logout_retires_running_identity_store_runtimes():
    """A sign-out sweeps running KAS processes that were spawned on the vault's
    identity (same remedy as an external kiro-cli logout); a sweep failure is
    logged, not surfaced -- the credential is already gone."""

    class _Sessions:
        def __init__(self, fail=False):
            self.calls = 0
            self.fail = fail

        async def retire_kiro_identity_sessions(self, *, fingerprint="", spare_children=False):
            assert fingerprint == ""
            assert spare_children is False
            self.calls += 1
            if self.fail:
                raise RuntimeError("sweep exploded")
            return ["k1"], True

    req = _FakeRequest(_StubService(), {"identity": "social"})
    req.app["state"].sessions = _Sessions()
    resp = await api_kas_login_logout(req)
    assert resp.status == 200
    assert req.app["state"].sessions.calls == 1

    req = _FakeRequest(_StubService(), {"identity": "social"})
    req.app["state"].sessions = _Sessions(fail=True)
    resp = await api_kas_login_logout(req)
    assert resp.status == 200
    assert _body(resp) == {"ok": True}

    # A failed delete never reaches the sweep: nothing to retire for.
    from kiro_crew.auth.store import TokenStoreError

    class _BrokenStoreService(_StubService):
        async def logout(self, identity):
            raise TokenStoreError("boom")

    req = _FakeRequest(_BrokenStoreService(), {"identity": "social"})
    req.app["state"].sessions = _Sessions()
    resp = await api_kas_login_logout(req)
    assert resp.status == 500
    assert req.app["state"].sessions.calls == 0


@pytest.mark.asyncio
async def test_credential_mutations_reject_non_owner():
    # begin/poll/logout mutate the machine-global Kiro credential, so a non-owner
    # dashboard caller must get an audited 403 and never reach the service.
    for handler, body in (
        (api_kas_login_begin_device, {"provider": "google"}),
        (api_kas_login_poll, {"login_id": "lid-1"}),
        (api_kas_login_logout, {"identity": "social"}),
        (api_kas_login_begin_loopback, {"provider": "google"}),
        (api_kas_login_cancel, {"login_id": "lid-lb"}),
        (api_kas_login_begin_profile_choice, None),
    ):
        svc = _StubService()
        resp = await handler(_FakeRequest(svc, body, owner=False))
        assert resp.status == 403
        assert _body(resp)["code"] == "owner_only"
        assert svc.calls == []  # short-circuited before the service


@pytest.mark.asyncio
async def test_logout_store_failure_returns_coded_500():
    from kiro_crew.auth.store import TokenStoreError

    class _BrokenStoreService(_StubService):
        async def logout(self, identity):
            raise TokenStoreError("could not delete KAS token social")

    resp = await api_kas_login_logout(_FakeRequest(_BrokenStoreService(), {"identity": "social"}))
    assert resp.status == 500
    assert _body(resp)["code"] == "logout_failed"


@pytest.mark.asyncio
async def test_status_refuses_non_owner():
    # Same owner gate as the sign-in routes: a non-owner dashboard caller gets an
    # audited 403 and the stored sign-in is never read.
    svc = _StubService()
    resp = await api_kas_login_status(_FakeRequest(svc, owner=False))
    assert resp.status == 403
    assert _body(resp)["code"] == "owner_only"
    assert svc.calls == []


_TEAMMATE = "teammate"


@pytest.fixture(name="teammate_and_audit")
def _teammate_and_audit(monkeypatch):
    """A Shared Crew teammate with owner rights is the caller named "teammate";
    every SEL row a handler writes is recorded."""
    from kiro_crew.shared_crew import teammate_access

    monkeypatch.setattr(
        teammate_access,
        "teammate_passes_owner_gate",
        lambda request: request.get("app") == "" and request.get("user") == _TEAMMATE,
    )
    rows: list[dict] = []

    class _RecordingSel:
        def log_api_access(self, **kwargs):
            rows.append(kwargs)

    monkeypatch.setattr(kas_login, "sel", lambda: _RecordingSel())
    return rows


class _NoNetwork:
    """A session that fails the test if a sign-in reaches the auth service."""

    def __getattr__(self, name):
        raise AssertionError(f"a refused sign-in must not reach the auth service ({name})")


_SIGN_IN_ROUTES = (
    (
        api_kas_login_begin_device,
        "kas_login_begin_device",
        {
            "provider": "idc",
            "start_url": "https://example.awsapps.com/start",
            "region": "us-east-1",
        },
    ),
    (
        api_kas_login_begin_device,
        "kas_login_begin_device",
        {"provider": "google", "replaces": "social"},
    ),
    (api_kas_login_begin_loopback, "kas_login_begin_loopback", {"provider": "idc"}),
    (api_kas_login_logout, "kas_login_logout", {"identity": "social"}),
)
_SIGN_IN_IDS = ("company-sign-in", "switch-account", "browser-sign-in", "sign-out")


@pytest.mark.asyncio
@pytest.mark.parametrize(("handler", "operation", "body"), _SIGN_IN_ROUTES, ids=_SIGN_IN_IDS)
async def test_a_teammate_cannot_sign_the_crew_in_or_out(
    tmp_path, teammate_and_audit, handler, operation, body
):
    # Which account the Crew runs as is the machine owner's choice: a teammate who
    # passes the owner gate gets one audited 403 ``owner_only``, and the stored
    # sign-in and the pending logins are left as they were.
    from datetime import datetime, timedelta, timezone

    from kiro_crew.auth.store import KasToken, TokenStore

    store = TokenStore(tmp_path)
    store.save(
        KasToken(
            access_token="at-stored",
            expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
            provider="Google",
            identity="social",
            refresh_token="rt-stored",
        )
    )
    before = store.resolve()
    service = KasLoginService(TokenStore(tmp_path), session=_NoNetwork())
    req = _FakeRequest(service, body)
    req._items["user"] = _TEAMMATE
    assert kas_login.is_owner_dashboard_request(req)
    resp = await handler(req)
    assert resp.status == 403
    assert _body(resp) == {
        "error": "Only the Crew's owner can sign this Crew in to Kiro or out of it.",
        "code": "owner_only",
    }
    assert [(r["caller"], r["operation"], r["outcome"]) for r in teammate_and_audit] == [
        (_TEAMMATE, operation, "denied")
    ]
    assert TokenStore(tmp_path).resolve() == before
    assert service._pending == {}


@pytest.mark.asyncio
@pytest.mark.parametrize(("handler", "operation", "body"), _SIGN_IN_ROUTES, ids=_SIGN_IN_IDS)
async def test_the_machine_owner_still_signs_the_crew_in_and_out(
    teammate_and_audit, handler, operation, body
):
    svc = _StubService()
    resp = await handler(_FakeRequest(svc, body))
    assert resp.status != 403
    assert svc.calls
    assert all(row["outcome"] != "denied" for row in teammate_and_audit)


@pytest.mark.asyncio
async def test_a_teammate_still_reads_polls_and_cancels_a_sign_in(teammate_and_audit):
    # The status read, the poll and the cancel keep the owner gate a teammate passes.
    class _Signing(_StubService):
        def is_profile_change(self, login_id):
            return False

    for handler, body in (
        (api_kas_login_status, None),
        (api_kas_login_poll, {"login_id": "lid-1"}),
        (api_kas_login_cancel, {"login_id": "lid-1"}),
    ):
        svc = _Signing()
        req = _FakeRequest(svc, body)
        req._items["user"] = _TEAMMATE
        resp = await handler(req)
        assert resp.status == 200
        assert svc.calls
    assert all(row["outcome"] != "denied" for row in teammate_and_audit)


def _request_as(user, *, body=None, owner_id="U_OWNER", app=""):
    """A request from *user* while *owner_id* is the configured owner."""
    svc = _StubService()
    req = _FakeRequest(svc, body)
    req.app["state"].owner_id = owner_id
    req._items = {"app": app, "user": user} if app is not None else {}
    return svc, req


@pytest.mark.asyncio
@pytest.mark.parametrize("subject", ["local-app", "local-startup"])
async def test_a_session_from_before_the_owner_is_told_to_sign_in_again(subject):
    # Signed in before an owner was configured: still refused on every route, and the
    # refusal is the 401 the other owner gates give it, so the dashboard asks for a
    # new sign-in. The service is never reached.
    for handler, body in (
        (api_kas_login_status, None),
        (api_kas_login_begin_device, {"provider": "google"}),
        (api_kas_login_poll, {"login_id": "lid-1"}),
        (api_kas_login_logout, {"identity": "social"}),
        (api_kas_login_begin_loopback, {"provider": "google"}),
        (api_kas_login_cancel, {"login_id": "lid-lb"}),
        (api_kas_login_begin_profile_choice, None),
    ):
        svc, req = _request_as(subject, body=body)
        resp = await handler(req)
        assert resp.status == 401
        assert _body(resp)["code"] == "stale_session_reauth"
        assert svc.calls == []


@pytest.mark.asyncio
async def test_with_an_owner_configured_only_the_owner_reads_the_status():
    # Another user, an app token and a caller with no credential keep 403
    # ``owner_only``; the owner's own new session passes.
    for user, app in (("U_SOMEONE_ELSE", ""), ("U_OWNER", "some-app"), ("", None)):
        svc, req = _request_as(user, app=app)
        resp = await api_kas_login_status(req)
        assert resp.status == 403
        assert _body(resp)["code"] == "owner_only"
        assert svc.calls == []

    svc, req = _request_as("U_OWNER")
    resp = await api_kas_login_status(req)
    assert resp.status == 200
    assert svc.calls == ["status"]


@pytest.mark.asyncio
async def test_begin_and_poll_return_502_on_transport_error():
    import aiohttp

    class _OfflineService(_StubService):
        async def begin_device(self, provider_str, *, start_url="", region="", replaces=""):
            raise aiohttp.ClientError("connection refused")

        async def poll_device(self, login_id, profile_arn=None):
            raise aiohttp.ClientError("connection refused")

    resp = await api_kas_login_begin_device(_FakeRequest(_OfflineService(), {"provider": "google"}))
    assert resp.status == 502
    assert _body(resp)["code"] == "auth_service_unreachable"

    resp = await api_kas_login_poll(_FakeRequest(_OfflineService(), {"login_id": "lid-1"}))
    assert resp.status == 502
    assert _body(resp)["code"] == "auth_service_unreachable"


@pytest.mark.asyncio
async def test_begin_answers_409_when_a_sign_out_landed_mid_begin():
    from kiro_crew.auth.service import SignedOutDuringLoginError

    class _SignedOutService(_StubService):
        async def begin_device(self, provider_str, *, start_url="", region="", replaces=""):
            raise SignedOutDuringLoginError()

        async def begin_loopback(self, provider_str, *, replaces="", **_organization_hints):
            raise SignedOutDuringLoginError()

    for handler in (api_kas_login_begin_device, api_kas_login_begin_loopback):
        resp = await handler(_FakeRequest(_SignedOutService(), {"provider": "google"}))
        assert resp.status == 409
        assert _body(resp)["code"] == "signed_out_during_login"


@pytest.mark.asyncio
async def test_status_store_failure_returns_coded_500():
    from kiro_crew.auth.store import TokenStoreError

    class _BrokenStoreService(_StubService):
        async def status(self):
            raise TokenStoreError("refusing linked token directory")

    resp = await api_kas_login_status(_FakeRequest(_BrokenStoreService()))
    assert resp.status == 500
    assert _body(resp)["code"] == "token_store_failed"


# ── loopback begin / cancel handlers ────────────────────────────────────────


@pytest.mark.asyncio
async def test_begin_loopback_ok_returns_portal_url_and_port():
    svc = _StubService()
    resp = await api_kas_login_begin_loopback(_FakeRequest(svc, {"provider": "google"}))
    assert resp.status == 200
    body = _body(resp)
    assert body["login_id"] == "lid-lb"
    assert body["auth_url"].startswith("https://")
    assert body["port"] == 8337
    assert svc.calls == [("loopback", "google", "")]


@pytest.mark.asyncio
async def test_begin_loopback_missing_unknown_and_malformed_provider_are_400():
    resp = await api_kas_login_begin_loopback(_FakeRequest(_StubService(), {}))
    assert resp.status == 400
    assert _body(resp)["code"] == "invalid_provider"

    resp = await api_kas_login_begin_loopback(
        _FakeRequest(_StubService(), {"provider": "facebook"})
    )
    assert resp.status == 400
    assert _body(resp)["code"] == "invalid_provider"

    resp = await api_kas_login_begin_loopback(_FakeRequest(_StubService(), None))
    assert resp.status == 400
    assert _body(resp)["code"] == "invalid_provider"


@pytest.mark.asyncio
async def test_begin_loopback_unavailable_is_coded_409():
    # The dashboard keys its device-code fallback off this exact status + code,
    # so the shape is a contract, not a courtesy.
    resp = await api_kas_login_begin_loopback(_FakeRequest(_StubService(), {"provider": "github"}))
    assert resp.status == 409
    assert _body(resp)["code"] == "loopback_unavailable"


@pytest.mark.asyncio
async def test_cancel_ok_and_missing_login_id():
    svc = _StubService()
    resp = await api_kas_login_cancel(_FakeRequest(svc, {"login_id": "lid-lb"}))
    assert resp.status == 200
    assert _body(resp) == {"ok": True}
    assert svc.calls == [("cancel", "lid-lb")]

    svc = _StubService()
    resp = await api_kas_login_cancel(_FakeRequest(svc, {}))
    assert resp.status == 400
    assert _body(resp)["code"] == "missing_login_id"
    assert svc.calls == []  # nothing to cancel, service untouched


@pytest.mark.asyncio
async def test_cancel_is_idempotent_for_unknown_login_id():
    # Cancel is called on every start-over path in the dashboard, including after
    # the login already finished or expired, so an unknown id is a no-op 200.
    svc = _StubService()
    resp = await api_kas_login_cancel(_FakeRequest(svc, {"login_id": "never-existed"}))
    assert resp.status == 200
    assert _body(resp) == {"ok": True}


# ── loopback callback listener ──────────────────────────────────────────────


def _bound_loopback() -> tuple[socket.socket, int]:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    return sock, sock.getsockname()[1]


async def _echo(callback: dict) -> dict:
    return callback


async def _hit(port: int, path: str, params: dict) -> None:
    async with aiohttp.ClientSession() as client:
        async with client.get(f"http://127.0.0.1:{port}{path}", params=params) as resp:
            assert resp.status == 200


@pytest.mark.asyncio
async def test_wait_for_callback_returns_query_fields():
    sock, port = _bound_loopback()
    task = asyncio.create_task(wait_for_callback(sock, port, "st-1", _echo, timeout_secs=10))
    await asyncio.sleep(0.05)  # let the listener start
    await _hit(port, "/oauth/callback", {"login_option": "google", "code": "c1", "state": "st-1"})
    result = await await_until(task, timeout=5)
    assert result["login_option"] == "google"
    assert result["code"] == "c1"
    assert result["state"] == "st-1"
    assert result["path"] == "/oauth/callback"


@pytest.mark.asyncio
async def test_wait_for_callback_accepts_signin_path():
    sock, port = _bound_loopback()
    task = asyncio.create_task(wait_for_callback(sock, port, "st-2", _echo, timeout_secs=10))
    await asyncio.sleep(0.05)
    await _hit(port, "/signin/callback", {"login_option": "github", "code": "c2", "state": "st-2"})
    result = await await_until(task, timeout=5)
    assert result["path"] == "/signin/callback"


@pytest.mark.asyncio
async def test_wait_for_callback_without_state_raises():
    sock, port = _bound_loopback()
    task = asyncio.create_task(wait_for_callback(sock, port, "expected", _echo, timeout_secs=10))
    await asyncio.sleep(0.05)
    await _hit(port, "/oauth/callback", {"login_option": "google", "code": "c"})
    with pytest.raises(PortalAuthError, match="carried no state"):
        await await_until(task, timeout=5)


@pytest.mark.asyncio
async def test_wait_for_callback_portal_error_raises():
    sock, port = _bound_loopback()
    task = asyncio.create_task(wait_for_callback(sock, port, "st", _echo, timeout_secs=10))
    await asyncio.sleep(0.05)
    await _hit(port, "/oauth/callback", {"error": "access_denied", "state": "st"})
    with pytest.raises(PortalAuthError, match="access_denied"):
        await await_until(task, timeout=5)


@pytest.mark.asyncio
async def test_wait_for_callback_times_out():
    sock, port = _bound_loopback()
    with pytest.raises(PortalAuthError, match="timed out"):
        await wait_for_callback(sock, port, "st", _echo, timeout_secs=0.2)


def test_handlers_package_does_not_import_kas_at_boot():
    """Gateway boot must not load the KAS auth subsystem (GPT: no-new-work-on-boot).

    Route registration uses lazy per-request wrappers; the kas_login module (and
    the crypto stack behind it) must only load on the first /api/kas-login hit.
    """
    import subprocess
    import sys

    code = (
        "import sys; import kiro_crew.dashboard.handlers; "
        "bad = [m for m in sys.modules if 'kas_login' in m or m.startswith('kiro_crew.auth')]; "
        "sys.exit(1 if bad else 0)"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, encoding="utf-8"
    )
    assert proc.returncode == 0, f"boot import pulled in KAS modules: {proc.stdout}{proc.stderr}"
