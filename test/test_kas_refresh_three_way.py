"""A refresh is "refused" only when the issuer names a dead grant.

Three outcomes for a failed token refresh, as kiro-cli has them:

* refused: SSO-OIDC or an external IdP names AccessDenied, UnauthorizedClient,
  ExpiredToken, InvalidGrant or InvalidClient (the social service: any
  400/401). The store records the refusal; only a new sign-in helps.
* transient: a 5xx, a 429, or a network failure. The KAS token callback tries
  three times, then tells the engine the login was kept.
* kept: any other 4xx (a proxy's 403, ``invalid_request``). Not retried, not
  recorded as a refusal, and the engine is told the status and that the login
  was kept.

The engine's ``forceRefresh`` on the callback renews the token this runtime
served, under the refresh lock, so many runtimes make one refresh.

Driven against a real :class:`TokenStore` in a temp data home; only the HTTP
answer is faked.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import aiohttp
import pytest

from kiro_crew.acp import kas_host_auth
from kiro_crew.acp.harness import kas as kas_harness
from kiro_crew.acp.kas_host_auth import HostAuthCallbackError, answer_get_access_token
from kiro_crew.acp.kas_transport import METHOD_KAS_AUTH_GET_ACCESS_TOKEN
from kiro_crew.acp.runtime import AcpRuntime
from kiro_crew.auth import refresh
from kiro_crew.auth.refresh import RefreshError, RefreshRejected, ensure_fresh
from kiro_crew.auth.store import KasToken, TokenStore
from kiro_crew.dashboard import sign_in_refresher

_OLD = "at-served"
_NEW = "at-renewed"


def _digest(access_token: str) -> str:
    # sha256 hex, spelled out so the test does not take it from the code under test.
    return hashlib.sha256(access_token.encode("utf-8")).hexdigest()


def _token(access_token: str = _OLD, *, identity: str = "identity_center", expires_in: int = 3600):
    extra: dict = {}
    if identity == "external_idp":
        extra_fields = {
            "auth_method": "external_idp",
            "token_endpoint": "https://idp.example/token",
            "client_id": "cid",
        }
    elif identity == "social":
        extra_fields = {"profile_arn": "arn:aws:codewhisperer:us-east-1:1:profile/x"}
    else:
        extra_fields = {
            "client_id": "cid",
            "client_secret": "cs",
            "client_secret_expires_at": int(
                (datetime.now(timezone.utc) + timedelta(days=30)).timestamp()
            ),
            "profile_arn": "arn:aws:codewhisperer:us-east-1:1:profile/x",
            "region": "us-east-1",
        }
    return KasToken(
        access_token=access_token,
        expires_at=datetime.now(timezone.utc) + timedelta(seconds=expires_in),
        provider="BuilderId" if identity == "identity_center" else "Google",
        identity=identity,
        refresh_token="rt-value",
        extra=extra,
        **extra_fields,
    )


_Body = str | bytes | aiohttp.ClientPayloadError


class _Resp:
    def __init__(self, status: int, body: _Body, headers: dict | None = None):
        self.status = status
        self._body = body
        self.headers = headers or {}

    async def text(self) -> str:
        if isinstance(self._body, BaseException):
            raise self._body
        # Strict UTF-8, as aiohttp decodes a body with no charset.
        return self._body.decode("utf-8") if isinstance(self._body, bytes) else self._body

    async def json(self):
        return json.loads(await self.text())

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _Session:
    """An aiohttp session stand-in that answers every POST with *answer*."""

    def __init__(self, status: int, body: _Body, headers: dict | None = None):
        self.answer = (status, body, headers)
        self.posts = 0

    def post(self, *args, **kwargs):
        self.posts += 1
        return _Resp(*self.answer)


async def _fail(token: KasToken, status: int, body: _Body, headers: dict | None = None):
    with pytest.raises(RefreshError) as excinfo:
        await refresh._refresh(token, session=_Session(status, body, headers))
    return excinfo.value


@pytest.fixture
def data_home(tmp_path):
    home = tmp_path / "data-home"
    home.mkdir()
    with patch("kiro_crew.auth.bridge.data_home", return_value=home):
        yield home


@pytest.fixture
def no_backoff(_floor_monkeypatch):
    """Zero backoff: these tests count tries and never time them."""
    _floor_monkeypatch.setattr(
        kas_host_auth, "REFRESH_RETRY_DELAYS_SECS", (0.0, 0.0)
    )  # flake-ok: zero backoff, the test counts tries and never waits


class TestSsoOidcRefusesOnlyNamedErrors:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "status, body, headers",
        [
            (400, '{"error": "invalid_grant"}', None),
            (400, '{"error": "expired_token"}', None),
            (401, '{"error": "invalid_client"}', None),
            (400, '{"__type": "com.amazonaws.ssooidc#AccessDeniedException"}', None),
            (400, "{}", {"x-amzn-ErrorType": "UnauthorizedClientException:http://x"}),
        ],
    )
    async def test_a_named_error_is_a_refusal(self, status, body, headers):
        exc = await _fail(_token(), status, body, headers)
        assert isinstance(exc, RefreshRejected)
        assert exc.status == status

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "status, body",
        [
            (403, "<html>Forbidden by proxy</html>"),
            (400, '{"error": "invalid_request"}'),
            (400, '{"error": "invalid_scope"}'),
            (400, '{"error": "slow_down"}'),
            (404, ""),
        ],
    )
    async def test_any_other_4xx_keeps_the_login(self, status, body):
        exc = await _fail(_token(), status, body)
        assert not isinstance(exc, RefreshRejected)
        assert exc.status == status

    @pytest.mark.asyncio
    @pytest.mark.parametrize("status", [500, 503, 429])
    async def test_a_5xx_or_429_is_not_a_refusal(self, status):
        exc = await _fail(_token(), status, '{"error": "invalid_grant"}' if status == 429 else "")
        assert not isinstance(exc, RefreshRejected)
        assert exc.status == status


class TestExternalIdpFollowsTheSameRule:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "status, body, refused",
        [
            (400, '{"error": "invalid_grant"}', True),
            (401, '{"error": "invalid_client"}', True),
            (400, '{"error": "invalid_request"}', False),
            (403, "blocked", False),
            (502, "", False),
        ],
    )
    async def test_only_a_named_error_refuses(self, status, body, refused):
        exc = await _fail(_token(identity="external_idp"), status, body)
        assert isinstance(exc, RefreshRejected) is refused
        assert exc.status == status


class TestTheStatusSurvives:
    @pytest.mark.asyncio
    async def test_an_external_idp_refusal_named_in_the_header(self):
        headers = {"x-amzn-ErrorType": "InvalidGrantException"}
        exc = await _fail(_token(identity="external_idp"), 400, "", headers)
        assert isinstance(exc, RefreshRejected)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("body", ["undecodable", "cut short"])
    async def test_an_unreadable_503_page_keeps_its_status(self, body):
        page = b"<html>\xe9chec</html>" if body == "undecodable" else aiohttp.ClientPayloadError()
        exc = await _fail(_token(), 503, page)
        assert exc.status == 503

    @pytest.mark.asyncio
    async def test_a_proxy_answer_is_never_a_refusal(self):
        class _ProxySession:
            def post(self, *args, **kwargs):
                raise aiohttp.ClientHttpProxyError(None, (), status=403, message="Forbidden")

        with pytest.raises(RefreshError) as excinfo:
            await refresh._refresh(_token(), session=_ProxySession())
        assert not isinstance(excinfo.value, RefreshRejected)
        assert excinfo.value.status == 403


class TestSocialKeepsItsStatusRule:
    """The social service names no OAuth error, so 400/401 are refusals; a 403 keeps
    the login (it answers 401 for an unknown token); 429 and 5xx stay transient."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "status, refused", [(400, True), (401, True), (403, False), (429, False), (503, False)]
    )
    async def test_status_decides(self, status, refused):
        exc = await _fail(_token(identity="social"), status, "nope")
        assert isinstance(exc, RefreshRejected) is refused
        assert exc.status == status

    @pytest.mark.asyncio
    async def test_truncated_social_400_keeps_the_login(self):
        exc = await _fail(_token(identity="social"), 400, aiohttp.ClientPayloadError())
        assert exc.status == 400
        assert not isinstance(exc, RefreshRejected)


def test_retry_stays_capped_after_many_failures():
    assert sign_in_refresher._retry("identity_center", "x", 2000) == (
        sign_in_refresher.IDLE_INTERVAL_SECS,
        2001,
    )


class TestAKeptLoginRecordsNoRefusal:
    @pytest.mark.asyncio
    async def test_a_proxy_403_clears_a_stored_refusal_marker(self, tmp_path, monkeypatch):
        """The slot-delete rule at the next sign-in keys on this marker: a proxy's
        403 must not make a working login look dead."""
        monkeypatch.setattr(refresh, "_held_failures", {})
        store = TokenStore(tmp_path)
        store.save(_token(expires_in=-60))
        store.mark_refresh_rejected("identity_center")
        assert store.refresh_rejected("identity_center") is not None
        with pytest.raises(RefreshError) as excinfo:
            await ensure_fresh(
                store, store.load("identity_center"), session=_Session(403, "Forbidden")
            )
        assert not isinstance(excinfo.value, RefreshRejected)
        assert store.refresh_rejected("identity_center") is None
        # The engine asks again at once: answered from memory, no second call.
        again = _Session(403, "Forbidden")
        with pytest.raises(RefreshError) as excinfo:
            await ensure_fresh(store, store.load("identity_center"), session=again)
        assert excinfo.value.status == 403 and again.posts == 0
        # Only the status is held, never the exception and its traceback.
        assert all(
            isinstance(v, (str, float, int)) for v in refresh._held_failures["identity_center"]
        )
        refresh._held_failures.clear()
        # A named refusal of the same token still records one.
        with pytest.raises(RefreshRejected):
            await ensure_fresh(
                store,
                store.load("identity_center"),
                session=_Session(400, '{"error": "invalid_grant"}'),
            )
        assert store.refresh_rejected("identity_center") is not None


def _refresh_outcomes(*outcomes):
    return patch("kiro_crew.auth.refresh._refresh", AsyncMock(side_effect=list(outcomes)))


class TestTheCallback:
    @pytest.mark.asyncio
    async def test_a_5xx_is_retried_and_then_served(self, data_home, no_backoff):
        TokenStore(data_home).save(_token(expires_in=-60))
        outcomes = (
            RefreshError("HTTP 503", status=503),
            RefreshError("HTTP 500", status=500),
            _token(_NEW),
        )
        with _refresh_outcomes(*outcomes) as fake:
            answer = await answer_get_access_token()
        assert answer["accessToken"] == _NEW
        assert fake.await_count == 3

    @pytest.mark.asyncio
    async def test_an_outage_says_the_login_was_kept(self, data_home, no_backoff):
        TokenStore(data_home).save(_token(expires_in=-60))
        outages = [RefreshError("HTTP 503 body-bytes", status=503)] * 3
        with _refresh_outcomes(*outages) as fake:
            with pytest.raises(HostAuthCallbackError) as excinfo:
                await answer_get_access_token()
        assert fake.await_count == 3
        text = str(excinfo.value)
        assert "login was kept" in text and "body-bytes" not in text
        assert TokenStore(data_home).load("identity_center") is not None

    @pytest.mark.asyncio
    async def test_another_4xx_is_not_retried_and_names_its_status(self, data_home, no_backoff):
        TokenStore(data_home).save(_token(expires_in=-60))
        failure = RefreshError("HTTP 403 <html>", status=403)
        with _refresh_outcomes(failure, _token(_NEW)) as fake:
            with pytest.raises(HostAuthCallbackError) as excinfo:
                await answer_get_access_token()
        assert fake.await_count == 1
        assert str(excinfo.value) == "refresh failed: HTTP 403. Your login was kept."

    @pytest.mark.asyncio
    async def test_a_refusal_is_not_called_kept(self, data_home, no_backoff):
        TokenStore(data_home).save(_token(expires_in=-60))
        refused = RefreshRejected("invalid_grant", status=400)
        with _refresh_outcomes(refused, _token(_NEW)) as fake:
            with pytest.raises(HostAuthCallbackError) as excinfo:
                await answer_get_access_token()
        assert fake.await_count == 1
        assert "kept" not in str(excinfo.value)


class TestForceRefresh:
    @pytest.mark.asyncio
    async def test_the_served_token_is_renewed_once_for_many_runtimes(self, data_home):
        """Two runtimes served the same token both say it was refused: the first
        renews it, the second finds a peer already did and makes no call."""
        TokenStore(data_home).save(_token())
        harness = SimpleNamespace(spawn_route=None)
        with _refresh_outcomes(_token(_NEW)) as fake:
            # Without the hint a live token is served as it is.
            plain = await kas_harness.KasHarness.answer_request(
                harness, METHOD_KAS_AUTH_GET_ACCESS_TOKEN
            )
            assert plain["accessToken"] == _OLD and fake.await_count == 0
            first = await kas_harness.KasHarness.answer_request(
                harness, METHOD_KAS_AUTH_GET_ACCESS_TOKEN, rejected_digest=_digest(_OLD)
            )
            second = await kas_harness.KasHarness.answer_request(
                harness, METHOD_KAS_AUTH_GET_ACCESS_TOKEN, rejected_digest=_digest(_OLD)
            )
        assert first["accessToken"] == second["accessToken"] == _NEW
        assert fake.await_count == 1

    @pytest.mark.asyncio
    async def test_a_short_lived_renewal_is_served_without_a_second_call(self, data_home):
        """A renewed token already inside the refresh margin is still the one served."""
        TokenStore(data_home).save(_token())
        with _refresh_outcomes(_token(_NEW, expires_in=60), _token("at-third")) as fake:
            answer = await kas_harness.KasHarness.answer_request(
                SimpleNamespace(spawn_route=None),
                METHOD_KAS_AUTH_GET_ACCESS_TOKEN,
                rejected_digest=_digest(_OLD),
            )
        assert answer["accessToken"] == _NEW
        assert fake.await_count == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "params, expected",
        [({"forceRefresh": True}, _digest(_OLD)), ({}, None), (None, None)],
    )
    async def test_the_runtime_reads_force_refresh_from_the_request(self, params, expected):
        seen: list = []

        async def _answer(method, *, rejected_digest=None):
            seen.append(rejected_digest)
            return {"accessToken": _NEW}

        runtime = SimpleNamespace(
            _harness=SimpleNamespace(answer_request=_answer),
            _kas_served_token_digest=_digest(_OLD),
            _kas_host_auth_failure_logged=None,
            _kas_host_auth_logged=True,
            _agent="a",
            _pid=1,
            send_response=AsyncMock(),
            send_error=AsyncMock(),
        )
        await AcpRuntime._answer_host_request(runtime, 7, METHOD_KAS_AUTH_GET_ACCESS_TOKEN, params)
        assert seen == [expected]
        assert runtime._kas_served_token_digest == _digest(_NEW)


class TestRetryAfter:
    """A 429 or 5xx naming ``Retry-After`` is not asked again sooner."""

    @pytest.mark.asyncio
    async def test_retry_after_is_read_from_the_issuer_answer(self):
        exc = await _fail(_token(), 429, "", {"Retry-After": "7"})
        assert exc.status == 429 and getattr(exc, "retry_after", None) == 7.0

    @pytest.mark.asyncio
    @pytest.mark.parametrize("raw", ["soon", "\u00b2", "-5", "1.5"])
    async def test_a_retry_after_that_is_not_whole_seconds_is_ignored(self, raw):
        exc = await _fail(_token(), 503, "", {"Retry-After": raw})
        assert exc.status == 503 and getattr(exc, "retry_after", "absent") is None

    @pytest.mark.asyncio
    async def test_a_huge_retry_after_is_capped(self):
        exc = await _fail(_token(), 503, "", {"Retry-After": "86400"})
        assert getattr(exc, "retry_after", None) == 300.0

    @pytest.mark.asyncio
    async def test_a_long_retry_after_is_not_retried_early_and_holds_that_long(
        self, data_home, no_backoff
    ):
        TokenStore(data_home).save(_token(expires_in=-60))
        throttled = RefreshError("HTTP 429", status=429)
        throttled.retry_after = 120.0
        with _refresh_outcomes(throttled, _token(_NEW)) as fake:
            with pytest.raises(HostAuthCallbackError):
                await answer_get_access_token()
            # 120s does not fit the callback's 10s window: no early second try.
            assert fake.await_count == 1
            # The next ask is answered from memory, for 120s rather than 30s.
            with pytest.raises(HostAuthCallbackError):
                await answer_get_access_token()
            assert fake.await_count == 1
        held = refresh._held_failures["identity_center"]
        assert len(held) == 4 and held[3] == 120.0

    @pytest.mark.asyncio
    async def test_a_short_retry_after_waits_that_long_before_the_next_try(
        self, data_home, no_backoff, monkeypatch
    ):
        TokenStore(data_home).save(_token(expires_in=-60))
        slept: list[float] = []

        async def _sleep(secs):
            slept.append(secs)

        # Only this module's name for asyncio: the event loop keeps the real sleep.
        import asyncio as _asyncio

        local = SimpleNamespace(**{**vars(_asyncio), "sleep": _sleep})
        monkeypatch.setattr(kas_host_auth, "asyncio", local)
        throttled = RefreshError("HTTP 429", status=429)
        throttled.retry_after = 2.0
        with _refresh_outcomes(throttled, _token(_NEW)):
            assert (await answer_get_access_token())["accessToken"] == _NEW
        assert slept == [2.0]
