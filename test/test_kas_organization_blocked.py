"""An organization's own network or key rule blocks Kiro: said as that, never as signed out."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from kiro_crew.acp import kas_host_auth, kas_refused_sign_in
from kiro_crew.acp.transport_errors import AcpError
from kiro_crew.acp_failover_chain import runtime_verdict
from kiro_crew.agent_sdk.kas_machine import raise_turn_error
from kiro_crew.auth import refresh, service
from kiro_crew.auth import store as store_module
from kiro_crew.auth.login import builder_id, control_plane
from kiro_crew.dashboard import kiro_readiness
from kiro_crew.dashboard.chat_turn.recovery import _terminal_error_meta
from kiro_crew.slack.gateway import _cron_auth_expiry
from kiro_crew.taskq.adapters import acp_provider
from kiro_crew.taskq.adapters.acp_provider import KIND_AUTH_FAILED
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_DENIED = {"error": "access_denied", "error_description": "Access denied"}
_BLOCKED = "organization_blocked"
_TEXT = (
    "Your organization's security settings are blocking Kiro. If you're not on your "
    "organization's network or VPN, connect and try again. If that doesn't help, ask your "
    "admin to allow Kiro."
)

#: An answer that names the organization's rule by its reason.
_RULES = [
    {**_DENIED, "reason": "A_NETWORK_RULE"},
    {**_DENIED, "reason": "KMS_AccessDeniedException"},
    {"error": "invalid_request", "reason": "KMS_DisabledException"},
]
#: The nearest answers that are something else.
_OTHERS = [
    _DENIED,  # the person declined
    {**_DENIED, "reason": ""},
    {**_DENIED, "error_description": "blocked by your organization's network policy"},
    {"error": "invalid_grant"},
    {"error": "invalid_request", "error_description": "Invalid request"},
]


class _Issuer:
    """A loopback stand-in for the sign-in service and Kiro's profile list."""

    def __init__(self) -> None:
        self.answers: dict[str, tuple[int, dict]] = {}
        self.renewals = 0
        app = web.Application()
        app.router.add_post("/{step:.*}", self._answer)
        self.server = TestServer(app)

    async def _answer(self, request: web.Request) -> web.Response:
        step = request.match_info["step"].rsplit("/", 1)[-1]
        self.renewals += step == "token"
        status, body = self.answers.get(step) or (200, _GOOD[step])
        return web.json_response(body, status=status)


_GOOD = {
    "register": {"clientId": "c", "clientSecret": "s", "clientSecretExpiresAt": 4102444800},
    "device_authorization": {
        "deviceCode": "d",
        "userCode": "U",
        "verificationUri": "https://example.com",
        "verificationUriComplete": "https://example.com",
    },
    "token": {"accessToken": "new", "refreshToken": "r", "expiresIn": 3600},
    "profiles": {"profiles": []},
}


@pytest.fixture
def issuer(monkeypatch):
    stand_in = _Issuer()

    def base(*_a):
        return str(stand_in.server.make_url("")).rstrip("/")

    monkeypatch.setattr(builder_id, "oidc_url", base)
    monkeypatch.setattr(refresh, "oidc_url", base)
    monkeypatch.setattr(control_plane, "control_plane_urls", lambda _r: [base() + "/profiles"])
    monkeypatch.setattr(service, "_relay_viewer_cps_url", _no_viewer)
    return stand_in


@pytest.fixture
def held_long(monkeypatch):
    """A block held for the whole test, so counting the issuer's calls needs no clock."""
    monkeypatch.setattr(refresh, "BLOCKED_HOLD_SECS", FALLBACK_TIMEOUT_SECS)


async def _no_viewer() -> str:
    return ""


def _token() -> store_module.KasToken:
    return store_module.KasToken(
        access_token="old",
        expires_at=datetime.now(timezone.utc) - timedelta(hours=1),
        provider="Enterprise",
        identity="identity_center",
        refresh_token="r",
        profile_arn="arn:aws:codewhisperer:us-east-1:000000000000:profile/MADEUP",
        region="us-east-1",
        client_id="c",
        client_secret="s",
        client_secret_expires_at=4102444800,
    )


async def _sign_in(login: service.KasLoginService) -> dict:
    begun = await login.begin_device("idc", start_url="https://example.awsapps.com/start")
    return await login.poll_device(begun["login_id"])


@pytest.mark.asyncio
@pytest.mark.parametrize("body", _RULES)
async def test_a_rule_met_while_signing_in_is_named(tmp_path, issuer, body):
    login = service.KasLoginService(store_module.TokenStore(tmp_path))
    async with issuer.server:
        issuer.answers = {"token": (400, body)}
        assert await _sign_in(login) == {"status": "error", "code": _BLOCKED}
        for step in ("register", "device_authorization"):
            issuer.answers = {step: (400, body)}
            with pytest.raises(builder_id.BuilderIdAuthError) as refused:
                await _sign_in(login)
            assert str(refused.value) == _TEXT
        await login.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("body", _OTHERS)
async def test_another_refusal_is_not_blamed_on_the_organization(tmp_path, issuer, body):
    login = service.KasLoginService(store_module.TokenStore(tmp_path))
    async with issuer.server:
        issuer.answers = {"token": (400, body)}
        assert "code" not in await _sign_in(login)
        await login.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("reason", "code"),
    [
        ("KMS_AccessDeniedException", _BLOCKED),
        ("KmsExample", _BLOCKED),
        ("Other", "profile_lookup_failed"),
    ],
)
async def test_a_key_rule_met_while_listing_profiles_is_named(tmp_path, issuer, reason, code):
    login = service.KasLoginService(store_module.TokenStore(tmp_path))
    issuer.answers = {"profiles": (400, {"__type": "AccessDeniedException", "reason": reason})}
    async with issuer.server:
        assert (await _sign_in(login))["code"] == code
        await login.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("body", _RULES)
async def test_a_blocked_renewal_keeps_the_sign_in_and_says_why(tmp_path, issuer, held_long, body):
    vault = store_module.TokenStore(tmp_path)
    vault.save(_token())
    issuer.answers = {"token": (400, body)}
    async with issuer.server, refresh.aiohttp.ClientSession() as session:
        for _ in range(2):  # The second answer is held, and says the same.
            with pytest.raises(refresh.RefreshBlockedByOrganization):
                await refresh.ensure_fresh(vault, vault.load("identity_center"), session=session)
        assert issuer.renewals == 1
        assert vault.refresh_rejected("identity_center") is None
        assert _turn_error_meta(not_renewed=True) == {"notice": _BLOCKED}
        assert _gate_refusal() == _TEXT

        # Back on an allowed network: the same refresh token renews, and nothing stays.
        issuer.answers = {}
        refresh._held_failures.clear()
        renewed = await refresh.ensure_fresh(vault, vault.load("identity_center"), session=session)
    assert renewed.access_token == "new"
    assert _turn_error_meta()["kind"] == "auth_required"


@pytest.mark.asyncio
async def test_a_refused_renewal_after_a_block_asks_for_a_sign_in(tmp_path, issuer):
    vault = store_module.TokenStore(tmp_path)
    vault.save(_token())
    async with issuer.server, refresh.aiohttp.ClientSession() as session:
        for body in (_RULES[0], {"error": "invalid_grant"}):
            issuer.answers = {"token": (400, body)}
            refresh._held_failures.clear()
            with pytest.raises(refresh.RefreshError):
                await refresh.ensure_fresh(vault, vault.load("identity_center"), session=session)
    assert vault.refresh_rejected("identity_center") is not None
    assert _turn_error_meta()["kind"] == "auth_required"


@pytest.mark.asyncio
@pytest.mark.parametrize("refused", [False, True])
async def test_a_block_does_not_outlive_another_sign_in(tmp_path, issuer, refused):
    vault = store_module.TokenStore(tmp_path)
    vault.save(_token())
    issuer.answers = {"token": (400, _RULES[0])}
    async with issuer.server, refresh.aiohttp.ClientSession() as session:
        with pytest.raises(refresh.RefreshBlockedByOrganization):
            await refresh.ensure_fresh(vault, vault.load("identity_center"), session=session)
    if refused:
        vault.mark_refresh_rejected("builder_id", "other")
    else:
        vault.save(replace(_token(), identity="builder_id", provider="BuilderId"))
    assert _turn_error_meta()["kind"] == "auth_required"


@pytest.mark.asyncio
async def test_the_engine_hears_the_rule_until_the_issuer_says_something_else(
    tmp_path, issuer, held_long, monkeypatch
):
    monkeypatch.setattr("kiro_crew.auth.bridge.data_home", lambda: tmp_path)
    monkeypatch.setattr(
        kas_host_auth, "REFRESH_RETRY_DELAYS_SECS", ()  # flake-ok: no retry, so no wait
    )
    store_module.TokenStore(tmp_path).save(_token())
    issuer.answers = {"token": (400, _RULES[0])}
    async with issuer.server:
        for _ in range(3):  # Held after the first: one request, the same reason each time.
            with pytest.raises(kas_host_auth.HostSignInNotRenewed):
                await kas_host_auth.answer_from_vault()
            assert _turn_error_meta(not_renewed=True) == {"notice": _BLOCKED}
            assert _gate_refusal() == _TEXT
        assert issuer.renewals == 1

        # An outage after the block is an outage, held as one.
        issuer.answers = {"token": (503, {})}
        refresh._held_failures.clear()
        for _ in range(3):
            with pytest.raises(kas_host_auth.HostSignInNotRenewed):
                await kas_host_auth.answer_from_vault()
            assert _turn_error_meta(not_renewed=True) == {"notice": "sign_in_not_renewed"}
        assert issuer.renewals == 2


_KEY_RULE = {"__type": "AccessDeniedException", "reason": "KMS_AccessDeniedException"}
_LISTED = {
    "profiles": [
        {"arn": "arn:aws:codewhisperer:us-east-1:000000000000:profile/MADEUP", "profileName": "n"}
    ]
}


async def _choice(tmp_path, issuer) -> str:
    """The code a stored sign-in's profile choice is refused with."""
    vault = store_module.TokenStore(tmp_path)
    vault.save(replace(_token(), expires_at=datetime.now(timezone.utc) + timedelta(hours=1)))
    login = service.KasLoginService(vault)
    try:
        with pytest.raises(service.ProfileChoiceUnavailable) as refused:
            await login.begin_profile_choice()
    finally:
        await login.close()
    return refused.value.code


@pytest.mark.asyncio
async def test_a_key_rule_met_at_the_relay_viewer_is_named(tmp_path, issuer, monkeypatch):
    async def viewer() -> str:
        return str(issuer.server.make_url("/viewer"))

    monkeypatch.setattr(service, "_relay_viewer_cps_url", viewer)
    monkeypatch.setattr(control_plane.kiro_cps_hosts, "cps_url_matches_region", lambda *_a: True)
    issuer.answers = {"viewer": (400, _KEY_RULE)}  # Kiro's own hosts list nothing.
    async with issuer.server:
        assert await _choice(tmp_path, issuer) == _BLOCKED


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("answer", "code"), [(_KEY_RULE, _BLOCKED), ({"__type": "Other"}, "profile_lookup_failed")]
)
async def test_a_key_rule_that_leaves_no_choice_is_named(
    tmp_path, issuer, monkeypatch, answer, code
):
    monkeypatch.setattr(
        control_plane,
        "control_plane_urls",
        lambda _r: [str(issuer.server.make_url(p)) for p in ("/one", "/two")],
    )
    issuer.answers = {"one": (200, _LISTED), "two": (400, answer)}
    async with issuer.server:
        assert await _choice(tmp_path, issuer) == code


@pytest.mark.asyncio
async def test_a_blocked_forced_renewal_is_named_while_the_token_is_live(
    tmp_path, issuer, monkeypatch
):
    monkeypatch.setattr("kiro_crew.auth.bridge.data_home", lambda: tmp_path)
    live = replace(_token(), expires_at=datetime.now(timezone.utc) + timedelta(hours=1))
    store_module.TokenStore(tmp_path).save(live)
    issuer.answers = {"token": (400, _RULES[0])}
    runtime = SimpleNamespace(
        _kas_host_auth=True, _kas_served_token_digest=kas_host_auth.token_digest("old")
    )
    refused = AcpError("Access denied.")
    refused.auth_required = True
    async with issuer.server:
        checked = await kas_refused_sign_in._checked(runtime, refused)
    assert checked is not None and dict(_terminal_error_meta(checked) or {}) == {"notice": _BLOCKED}


@pytest.mark.asyncio
async def test_a_try_right_after_connecting_asks_the_issuer_again(tmp_path, issuer):
    vault = store_module.TokenStore(tmp_path)
    vault.save(_token())
    issuer.answers = {"token": (400, _RULES[0])}
    async with issuer.server, refresh.aiohttp.ClientSession() as session:
        with pytest.raises(refresh.RefreshBlockedByOrganization):
            await refresh.ensure_fresh(vault, vault.load("identity_center"), session=session)
        digest, at, status, hold = refresh._held_failures["identity_center"]
        assert hold == refresh.BLOCKED_HOLD_SECS <= 2
        # That long later, on the organization's network.
        refresh._held_failures["identity_center"] = (digest, at - hold, status, hold)
        issuer.answers = {}
        renewed = await refresh.ensure_fresh(vault, vault.load("identity_center"), session=session)
    assert renewed.access_token == "new"


@pytest.mark.asyncio
async def test_a_line_that_drops_while_connecting_is_not_called_blocked(
    tmp_path, issuer, monkeypatch
):
    vault = store_module.TokenStore(tmp_path)
    vault.save(_token())
    issuer.answers = {"token": (400, _RULES[0])}
    async with issuer.server, refresh.aiohttp.ClientSession() as session:
        with pytest.raises(refresh.RefreshBlockedByOrganization):
            await refresh.ensure_fresh(vault, vault.load("identity_center"), session=session)
        refresh._held_failures.clear()
        down = AsyncMock(side_effect=refresh.aiohttp.ClientConnectionError())
        monkeypatch.setattr(refresh, "_refresh", down)
        with pytest.raises(refresh.aiohttp.ClientConnectionError):
            await refresh.ensure_fresh(vault, vault.load("identity_center"), session=session)
    assert _turn_error_meta(not_renewed=True) == {"notice": "sign_in_not_renewed"}


def test_background_work_counts_it_as_a_sign_in_problem():
    blocked = AcpError(_TEXT)
    blocked.organization_blocked = True
    signal = acp_provider.classify(blocked)
    assert signal is not None and signal.kind == KIND_AUTH_FAILED
    assert runtime_verdict(blocked) == "auth"
    job = SimpleNamespace(command=None, script=None)
    assert _cron_auth_expiry(job, blocked) is True


def _turn_error_meta(*, not_renewed: bool = False) -> dict:
    """The chat row of an engine that got no token from Crew."""
    frame = {
        "code": -32000,
        "message": "Not signed in.",
        "data": {"errorType": "SignInRequiredError"},
    }
    with pytest.raises(AcpError) as ended:
        raise_turn_error(
            SimpleNamespace(_kas_host_auth=True, _kas_sign_in_not_renewed=not_renewed),
            frame,
            None,
            backend="kas",
        )
    return dict(_terminal_error_meta(ended.value) or {})


def _gate_refusal() -> str:
    """What a send refused before its turn answers."""
    with patch.object(kiro_readiness, "_turn_on_kas_sync", return_value=True):
        return kiro_readiness._kas_turn_refusal_sync(
            "chat", True, None, may_replace=False, rewrites_history=False, not_renewed=True
        )
