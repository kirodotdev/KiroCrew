"""An organization's own network or key rule blocks Kiro: said as that, never as signed out."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from kiro_crew import pod_host_sign_in
from kiro_crew.acp import kas_host_auth, kas_refused_sign_in
from kiro_crew.acp.kas_transport import METHOD_KAS_AUTH_GET_ACCESS_TOKEN
from kiro_crew.acp.runtime import AcpRuntime
from kiro_crew.acp.transport_errors import AcpError
from kiro_crew.acp.types import ACP_BACKEND_KAS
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
_WHY = (
    "your organization's security rules don't allow this connection to Kiro. Connect to your "
    "organization's network or VPN, then try again. If that doesn't help, ask your admin to "
    "allow Kiro."
)
_TEXT = f"Your message failed because {_WHY}"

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
            assert str(refused.value) == f"You can't sign in because {_WHY}"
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

        # Back on an allowed network: the same refresh token renews, and nothing stays.
        issuer.answers = {}
        refresh._held_failures.clear()
        renewed = await refresh.ensure_fresh(vault, vault.load("identity_center"), session=session)
    assert renewed.access_token == "new"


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
            assert await _heard() == {"notice": _BLOCKED}
        assert issuer.renewals == 1

        # An outage after the block is an outage, held as one.
        issuer.answers = {"token": (503, {})}
        refresh._held_failures.clear()
        for _ in range(3):
            assert await _heard() == {"notice": "sign_in_not_renewed"}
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


@pytest.fixture
def live(tmp_path, monkeypatch):
    """A gateway whose stored token is live, though Kiro refused it. Returns its vault."""
    monkeypatch.setattr("kiro_crew.auth.bridge.data_home", lambda: tmp_path)
    vault = store_module.TokenStore(tmp_path)
    vault.save(replace(_token(), expires_at=datetime.now(timezone.utc) + timedelta(hours=1)))
    return vault


async def _refused_chat(*, bundle: bool = False) -> AcpError | None:
    """What a chat Kiro refused with the token "old" ends with, None for the sign-in card."""
    runtime = SimpleNamespace(
        _kas_host_auth=True,
        _kas_served_token_digest=kas_host_auth.token_digest("old"),
        kas_spawn_route=SimpleNamespace(bundle=bundle),
    )
    refused = AcpError("Access denied.")
    refused.auth_required = True
    return await kas_refused_sign_in._checked(runtime, refused)


@pytest.mark.asyncio
async def test_a_blocked_forced_renewal_is_named_while_the_token_is_live(issuer, live):
    issuer.answers = {"token": (400, _RULES[0])}
    async with issuer.server:
        ended = await _refused_chat()
    assert dict(_terminal_error_meta(ended) or {}) == {"notice": _BLOCKED}


@pytest.mark.asyncio
async def test_an_old_block_does_not_hide_a_new_sign_in(issuer, live, held_long):
    issuer.answers = {"token": (400, _RULES[0])}
    async with issuer.server:
        await _refused_chat()
        # Another process signs in, so nothing in this one hears of it but the vault.
        new = replace(live.load("identity_center"), access_token="new", refresh_token="r2")
        live.save(new)
        ended = await _refused_chat()
    assert ended is not None and ended.credential_reload is True
    assert ended.organization_blocked is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("host_says", "notice"),
    [
        ({"refused": False, "organization_blocked": True}, _BLOCKED),
        ({"refused": False}, "signed_in_refused"),  # an older host, or another failure
    ],
)
async def test_a_pod_on_its_hosts_sign_in_hears_the_hosts_block(
    tmp_path, monkeypatch, host_says, notice
):
    monkeypatch.setattr("kiro_crew.auth.bridge.data_home", lambda: tmp_path)  # holds nothing
    monkeypatch.setattr(pod_host_sign_in, "active", lambda: True)
    monkeypatch.setattr(pod_host_sign_in, "_pod_name", lambda: "pod")
    monkeypatch.setattr(pod_host_sign_in, "_post", lambda *_a: (200, host_says))
    lent = {"accessToken": "old", "expiresAt": "2099-01-01T00:00:00+00:00"}
    monkeypatch.setattr(pod_host_sign_in, "fetch_answer", lambda: lent)
    ended = await _refused_chat(bundle=True)
    assert dict(_terminal_error_meta(ended) or {}) == {"notice": notice}


@pytest.mark.asyncio
async def test_a_refused_send_names_the_rule(issuer, live):
    live.save(_token())  # past its expiry, so the check before a turn renews it
    issuer.answers = {"token": (400, _RULES[0])}
    with patch.object(kiro_readiness, "_turn_on_kas_sync", return_value=True):
        async with issuer.server:
            not_renewed: list[bool] = []
            assert not await kiro_readiness.kas_crew_signin_ready(
                "chat", True, config=None, not_renewed=not_renewed
            )
            text = kiro_readiness._kas_turn_refusal_sync(
                "chat",
                True,
                None,
                may_replace=False,
                rewrites_history=False,
                not_renewed=bool(not_renewed),
                organization_blocked=any(not_renewed),
            )
    assert not_renewed == [True] and text == _TEXT


@pytest.mark.asyncio
async def test_a_try_right_after_connecting_asks_the_issuer_again(tmp_path, issuer):
    vault = store_module.TokenStore(tmp_path)
    vault.save(_token())
    issuer.answers = {"token": (400, _RULES[0])}
    async with issuer.server, refresh.aiohttp.ClientSession() as session:
        with pytest.raises(refresh.RefreshBlockedByOrganization):
            await refresh.ensure_fresh(vault, vault.load("identity_center"), session=session)
        digest, at, *rest = refresh._held_failures["identity_center"]
        assert rest[1] == refresh.BLOCKED_HOLD_SECS <= 2
        # That long later, on the organization's network.
        refresh._held_failures["identity_center"] = (digest, at - rest[1], *rest)
        issuer.answers = {}
        renewed = await refresh.ensure_fresh(vault, vault.load("identity_center"), session=session)
    assert renewed.access_token == "new"


@pytest.mark.asyncio
async def test_a_line_that_drops_while_connecting_is_not_called_blocked(
    tmp_path, issuer, live, monkeypatch
):
    live.save(_token())
    issuer.answers = {"token": (400, _RULES[0])}
    async with issuer.server:
        assert await _heard() == {"notice": _BLOCKED}
    refresh._held_failures.clear()
    down = AsyncMock(side_effect=refresh.aiohttp.ClientConnectionError())
    monkeypatch.setattr(refresh, "_refresh", down)
    monkeypatch.setattr(
        kas_host_auth, "REFRESH_RETRY_DELAYS_SECS", ()  # flake-ok: no retry, so no wait
    )
    assert await _heard() == {"notice": "sign_in_not_renewed"}


def test_background_work_counts_it_as_a_sign_in_problem():
    blocked = AcpError(_TEXT)
    blocked.organization_blocked = True
    signal = acp_provider.classify(blocked)
    assert signal is not None and signal.kind == KIND_AUTH_FAILED
    assert runtime_verdict(blocked) == "auth"
    job = SimpleNamespace(command=None, script=None)
    assert _cron_auth_expiry(job, blocked) is True


async def _heard() -> dict:
    """The chat row of an engine whose request for the sign-in failed just now."""
    runtime = AcpRuntime(sandbox_mode="off")
    runtime._acp_backend = ACP_BACKEND_KAS
    runtime._kas_host_auth = True
    runtime.send_error = AsyncMock()
    await runtime._answer_host_request(1, METHOD_KAS_AUTH_GET_ACCESS_TOKEN, {})
    return _turn_error_meta(runtime)


def _turn_error_meta(runtime: object) -> dict:
    """The chat row of *runtime*'s engine, which got no token from Crew."""
    frame = {
        "code": -32000,
        "message": "Not signed in.",
        "data": {"errorType": "SignInRequiredError"},
    }
    with pytest.raises(AcpError) as ended:
        raise_turn_error(runtime, frame, None, backend="kas")
    return dict(_terminal_error_meta(ended.value) or {})
