"""A pod's bundled KAS engine borrows the host's Crew sign-in (``pod_host_sign_in``).

The host half runs as a real aiohttp app on a real unix socket in a temp
directory, and the pod half (:func:`kiro_crew.pod_host_sign_in.fetch_answer`)
dials it with its own unix-only client, so the kernel's peer credentials are
the real ones: this test process is both the pod's gateway and the host. What
names "the pod's gateway" -- the pod unit's main pid -- is the one seam patched,
since no service manager runs here. The vault is a real :class:`TokenStore`.
"""

from __future__ import annotations

import asyncio
import os
import sys
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import pytest_asyncio
from aiohttp import ClientSession, web

from kiro_crew import pod_host_sign_in as phs
from kiro_crew.acp import kas_host_auth, kas_route
from kiro_crew.acp.kas_host_auth import HostAuthCallbackError, answer_get_access_token
from kiro_crew.apps.core_route_grants import RouteGrant
from kiro_crew.auth import refresh as refresh_mod
from kiro_crew.auth.store import KasToken, TokenStore
from kiro_crew.dashboard import create_rate_limit
from kiro_crew.dashboard.handlers import pod_host_sign_in as handler
from kiro_crew.dashboard.token_auth_paths import _exact_method_bypass
from kiro_crew.testing.ids import UNALLOCATABLE_PID

pytestmark = pytest.mark.skipif(
    sys.platform not in ("linux", "darwin"), reason="the host answers on a unix socket only"
)

POD = "p6-test"

#: The only keys a lent answer may carry.
FIVE_KEYS = {"accessToken", "expiresAt", "profileArn", "provider", "authMethod"}

#: Secrets a stored sign-in holds that must never be lent.
_SECRETS = dict(client_id="host-client-id", client_secret="host-client-secret")


def _token(**overrides) -> KasToken:
    kwargs = dict(
        access_token="host-access-token",
        expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        provider="Google",
        identity="social",
        refresh_token="host-refresh-token",
        profile_arn="arn:aws:codewhisperer:us-east-1:1:profile/x",
    )
    kwargs.update(overrides)
    return KasToken(**kwargs)


def test_ready_asks_the_host_once_per_window_and_never_reports_a_refusal_as_ready(monkeypatch):
    """A gate that rewrites no history, asked every turn, spends one request per window."""
    calls = []

    def lend(route, body):
        calls.append(route)
        return 200, {"accessToken": "lent", "expiresAt": "2030-01-01T00:00:00+00:00"}

    monkeypatch.setattr(phs, "_pod_name", lambda: POD)
    monkeypatch.setattr(phs, "_post", lend)
    assert phs.ready(fresh=False) and phs.ready(fresh=False) and phs.ready(fresh=False)
    assert calls == [phs.TOKEN_ROUTE]
    # A destructive rerun asks the host fresh, whatever the cache says.
    assert phs.ready()
    assert calls == [phs.TOKEN_ROUTE, phs.TOKEN_ROUTE]
    monkeypatch.setattr(phs, "_post", lambda route, body: (429, {"code": "rate_limited"}))
    with pytest.raises(phs.HostSignInError):
        phs.fetch_answer()
    assert phs.ready(fresh=False) is False
    assert phs.ready(fresh=False) is False


def test_a_refusal_is_repeated_for_a_backoff_without_asking_the_host(monkeypatch):
    """An engine retrying against a signed-out host spends no host budget meanwhile."""
    calls = []

    def refuse(route, body):
        calls.append(route)
        return 409, {"code": "host_not_signed_in"}

    monkeypatch.setattr(phs, "_pod_name", lambda: POD)
    monkeypatch.setattr(phs, "_post", refuse)
    for _ in range(5):
        with pytest.raises(phs.HostSignInError, match="kirocrew kas login"):
            phs.fetch_answer()
    assert phs.ready() is False
    assert calls == [phs.TOKEN_ROUTE]
    monkeypatch.setattr(phs, "_refused_until", 0.0)  # the backoff has passed
    with pytest.raises(phs.HostSignInError):
        phs.fetch_answer()
    assert calls == [phs.TOKEN_ROUTE, phs.TOKEN_ROUTE]


def test_a_blocked_pod_that_keeps_asking_stays_under_the_hosts_limit(monkeypatch):
    now, asked, limited, blocked = [1000.0], [], [], [True]
    verb = create_rate_limit.POD_HOST_SIGN_IN_TOKEN

    def host(route, body):
        asked.append(now[0] - 1000.0)
        if not create_rate_limit.allow_create(verb, POD, now=now[0]):
            limited.append(now[0])
            return 429, {"code": "rate_limited"}
        if blocked[0]:
            return 503, {"code": "organization_blocked"}
        return 200, {"accessToken": "lent", "expiresAt": "2099-01-01T00:00:00+00:00"}

    monkeypatch.setattr(phs, "_pod_name", lambda: POD)
    monkeypatch.setattr(phs, "_post", host)
    monkeypatch.setattr(phs, "time", SimpleNamespace(monotonic=lambda: now[0]))
    window = create_rate_limit.WINDOW_SECS
    # An engine asks twice a second while it has no token.
    while now[0] < 1000.0 + 2 * window:
        with pytest.raises(phs.HostOrganizationBlocked):
            phs.fetch_answer()
        now[0] += 0.5
    assert asked[:6] == [0, 2, 6, 14, 29, 44]  # held 2, 4, 8, then 15 seconds
    assert not limited
    busiest = max(sum(t <= u <= t + window for u in asked) for t in asked)
    assert busiest < create_rate_limit.MAX_POD_HOST_SIGN_IN_PER_WINDOW
    # Any other answer ends the row, so the next block is held for 2 seconds again.
    now[0] += phs.REFUSAL_BACKOFF_SECS
    blocked[0] = False
    assert phs.fetch_answer()["accessToken"] == "lent"
    blocked[0] = True
    with pytest.raises(phs.HostOrganizationBlocked):
        phs.fetch_answer()
    assert phs._refused_until == now[0] + 2


def test_a_lend_near_its_expiry_or_a_refused_sign_in_is_not_cached(monkeypatch):
    from datetime import datetime, timedelta, timezone

    calls = []
    soon = (datetime.now(timezone.utc) + timedelta(seconds=60)).isoformat()

    def lend(route, body):
        calls.append(route)
        if route == phs.REFUSED_ROUTE:
            return 200, {"refused": True}
        return 200, {"accessToken": "lent", "expiresAt": expires}

    monkeypatch.setattr(phs, "_pod_name", lambda: POD)
    monkeypatch.setattr(phs, "_post", lend)
    expires = soon
    assert phs.ready(fresh=False) and phs.ready(fresh=False)
    assert calls == [phs.TOKEN_ROUTE, phs.TOKEN_ROUTE]
    expires = "2030-01-01T00:00:00Z"
    assert phs.ready(fresh=False) and phs.ready(fresh=False)
    assert calls.count(phs.TOKEN_ROUTE) == 3
    assert phs.ask_refused(None) is True
    assert phs.ready(fresh=False)
    assert calls.count(phs.TOKEN_ROUTE) == 4


@pytest.fixture
def data_home(tmp_path):
    home = tmp_path / "data-home"
    home.mkdir()
    with patch("kiro_crew.auth.bridge.data_home", return_value=home):
        yield home


@pytest.fixture
def host_on():
    """The host side's switches all on, and this process as pod POD's gateway."""
    with (
        patch.object(phs, "live_preview_on", return_value=True),
        patch(
            "kiro_crew.apps.core_route_grants.core_route_grant",
            return_value=RouteGrant(holder="dev-fleet"),
        ),
        patch("kiro_crew.pod.runtime.main_pid", return_value=os.getpid()),
        # This one process plays the pod too, so its KIROCREW_POD says nothing here.
        patch.object(handler, "_this_gateway_is_a_pod", return_value=False),
    ):
        yield


@pytest_asyncio.fixture
async def host_socket(short_sock_dir):
    """The two host routes on a real unix socket, as the gateway registers them."""
    path = short_sock_dir / "dashboard-5476.sock"
    app = web.Application()
    app.router.add_post(phs.TOKEN_ROUTE, handler.api_pod_host_sign_in_token)
    app.router.add_post(phs.REFUSED_ROUTE, handler.api_pod_host_sign_in_refused)
    runner = web.AppRunner(app)
    try:
        await runner.setup()
        await web.UnixSite(runner, str(path)).start()
        yield path
    finally:
        await runner.cleanup()


@pytest.fixture
def in_pod(monkeypatch, tmp_path, host_socket):
    """This process as a pod gateway named POD, given the host's socket."""
    monkeypatch.setenv("KIROCREW_POD", "1")
    monkeypatch.setenv(phs.SOCKET_ENV, str(host_socket))
    monkeypatch.setattr(phs, "_pod_name", lambda: POD)
    return host_socket


async def _fetch() -> dict:
    return await asyncio.to_thread(phs.fetch_answer)


class TestTheHostLendsOnlyAnAccessToken:
    @pytest.mark.asyncio
    async def test_the_pod_gets_the_token_its_expiry_and_its_account_metadata_only(
        self, data_home, host_on, in_pod
    ):
        TokenStore(data_home).save(_token(**_SECRETS))
        answer = await _fetch()
        assert set(answer) <= FIVE_KEYS
        assert {"accessToken", "expiresAt", "profileArn", "provider"} <= set(answer)
        assert answer["accessToken"] == "host-access-token"
        assert answer["profileArn"] == "arn:aws:codewhisperer:us-east-1:1:profile/x"
        for secret in ("host-refresh-token", "host-client-secret"):
            assert secret not in repr(answer)

    @pytest.mark.asyncio
    async def test_the_catalog_key_is_the_lent_account_and_moves_with_it(
        self, data_home, host_on, in_pod
    ):
        """No key before a lend; each lend names the host account, kept from the engine."""
        from kiro_crew.auth.bridge import vault_identity_fingerprint

        assert phs.catalog_identity() == ""
        TokenStore(data_home).save(_token())
        answer = await _fetch()
        assert set(answer) <= FIVE_KEYS
        first = phs.catalog_identity()
        assert first == "pod-host-sign-in:" + vault_identity_fingerprint()
        TokenStore(data_home).save(
            _token(profile_arn="arn:aws:codewhisperer:us-east-1:2:profile/y")
        )
        await _fetch()
        assert phs.catalog_identity() not in ("", first)

    @pytest.mark.asyncio
    async def test_a_switch_while_the_vault_answers_names_no_account(
        self, data_home, host_on, in_pod
    ):
        """The token may be either account's, so the lend names neither."""
        from kiro_crew.agent_sdk import kas_vault_answer

        TokenStore(data_home).save(_token())
        real = kas_vault_answer.answer_from_vault

        async def switching():
            answer = await real()
            TokenStore(data_home).save(_token(profile_arn="arn:aws:codewhisperer:us-east-1:2:p/y"))
            return answer

        with patch("kiro_crew.agent_sdk.kas_vault_answer.answer_from_vault", switching):
            status, body = await asyncio.to_thread(phs._post, phs.TOKEN_ROUTE, {"pod": POD})
        assert status == 200 and body["accessToken"] == "host-access-token"
        assert phs.IDENTITY_KEY not in body

    @pytest.mark.asyncio
    async def test_the_host_body_carries_only_the_five_keys(self, data_home, host_on, in_pod):
        """Even an answer builder that offered more is cut to the five keys on the host."""
        offered = {
            "accessToken": "a",
            "expiresAt": "2030-01-01T00:00:00+00:00",
            "profileArn": "arn",
            "provider": "Enterprise",
            "authMethod": "IdC",
            "refreshToken": "host-refresh-token",
            "clientSecret": "host-client-secret",
            "clientId": "client",
            "extra": "x",
        }
        with patch("kiro_crew.agent_sdk.kas_vault_answer.answer_from_vault", return_value=offered):
            status, body = await asyncio.to_thread(phs._post, phs.TOKEN_ROUTE, {"pod": POD})
        assert status == 200
        assert set(body) == FIVE_KEYS

    def test_the_pod_side_cut_keeps_the_same_five_keys(self):
        assert set(phs.ANSWER_KEYS) == FIVE_KEYS
        cut = phs.filter_answer({k: "v" for k in (*FIVE_KEYS, "refreshToken", "clientSecret")})
        assert set(cut) == FIVE_KEYS

    @pytest.mark.asyncio
    async def test_a_host_with_no_crew_sign_in_refuses_and_names_kas_login(
        self, data_home, host_on, in_pod
    ):
        status, body = await asyncio.to_thread(phs._post, phs.TOKEN_ROUTE, {"pod": POD})
        assert status == 409 and body["code"] == "host_not_signed_in"
        assert "kirocrew kas login" in body["error"]
        with pytest.raises(phs.HostSignInError, match="kirocrew kas login"):
            await _fetch()

    @pytest.mark.asyncio
    async def test_a_company_sign_in_is_never_lent(self, data_home, host_on, in_pod):
        """No local agent may run on an edition's sign-in, so no pod is lent one."""
        TokenStore(data_home).save(_token())
        with (
            patch("kiro_crew.auth.login.endpoints.stored_sign_in_registered", return_value=True),
            patch("kiro_crew.agent_sdk.kas_vault_answer.answer_from_vault") as vault,
        ):
            status, body = await asyncio.to_thread(phs._post, phs.TOKEN_ROUTE, {"pod": POD})
        assert status == 403 and body["code"] == "host_sign_in_not_lendable"
        assert "accessToken" not in body
        vault.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_switch_to_a_company_sign_in_mid_answer_is_not_lent(
        self, data_home, host_on, in_pod
    ):
        """The check runs again once the vault has answered, so a switch in between is refused."""
        TokenStore(data_home).save(_token())
        with patch(
            "kiro_crew.auth.login.endpoints.stored_sign_in_registered", side_effect=[False, True]
        ):
            status, body = await asyncio.to_thread(phs._post, phs.TOKEN_ROUTE, {"pod": POD})
        assert status == 403 and body["code"] == "host_sign_in_not_lendable"
        assert "accessToken" not in body

    @pytest.mark.asyncio
    async def test_a_host_kiro_cli_sign_in_or_api_key_is_never_lent(
        self, data_home, host_on, in_pod, monkeypatch
    ):
        monkeypatch.setenv("KIRO_API_KEY", "ambient-key")
        status, body = await asyncio.to_thread(phs._post, phs.TOKEN_ROUTE, {"pod": POD})
        assert status == 409 and "ambient-key" not in repr(body)


class TestOnlyThatPodsGatewayIsAnswered:
    @pytest.mark.asyncio
    async def test_another_pods_name_is_refused(self, data_home, host_on, in_pod):
        """This process is POD's gateway; it is no other pod's."""
        TokenStore(data_home).save(_token())
        with patch(
            "kiro_crew.pod.runtime.main_pid",
            side_effect=lambda cfg, name: os.getpid() if name == POD else os.getpid() + 1,
        ):
            status, body = await asyncio.to_thread(phs._post, phs.TOKEN_ROUTE, {"pod": "other-pod"})
        assert status == 403 and body["code"] == "not_pod_gateway"

    @pytest.mark.asyncio
    async def test_a_pod_that_is_down_gets_nothing(self, data_home, host_on, in_pod):
        TokenStore(data_home).save(_token())
        with patch("kiro_crew.pod.runtime.main_pid", return_value=None):
            status, body = await asyncio.to_thread(phs._post, phs.TOKEN_ROUTE, {"pod": POD})
        assert status == 403 and body["code"] == "pod_not_running"

    @pytest.mark.asyncio
    async def test_an_unreadable_pod_unit_is_a_coded_refusal(self, data_home, host_on, in_pod):
        """launchd's reader raises a RuntimeError, not a PodError: still a 403, not a 500."""
        TokenStore(data_home).save(_token())
        with patch("kiro_crew.pod.runtime.main_pid", side_effect=RuntimeError("launchctl")):
            status, body = await asyncio.to_thread(phs._post, phs.TOKEN_ROUTE, {"pod": POD})
        assert status == 403 and body["code"] == "pod_unit_unreadable"

    @pytest.mark.asyncio
    async def test_a_process_in_another_namespace_is_refused(self, data_home, host_on, in_pod):
        """A sandboxed shell inside the pod runs in its own namespaces."""
        TokenStore(data_home).save(_token())
        with (
            patch("kiro_crew.platform_compat.process_namespaces_match", return_value=False),
            patch("kiro_crew.platform_compat.process_is_sandboxed", return_value=True),
        ):
            status, body = await asyncio.to_thread(phs._post, phs.TOKEN_ROUTE, {"pod": POD})
        assert status == 403 and body["code"] == "sandboxed_peer"

    @pytest.mark.asyncio
    async def test_without_the_dev_fleet_grant_nothing_is_lent(self, data_home, host_on, in_pod):
        TokenStore(data_home).save(_token())
        with patch("kiro_crew.apps.core_route_grants.core_route_grant", return_value=RouteGrant()):
            status, body = await asyncio.to_thread(phs._post, phs.TOKEN_ROUTE, {"pod": POD})
        assert status == 403 and body["code"] == "app_not_enabled"

    @pytest.mark.asyncio
    async def test_a_tcp_request_is_refused(self, data_home, host_on):
        TokenStore(data_home).save(_token())
        app = web.Application()
        app.router.add_post(phs.TOKEN_ROUTE, handler.api_pod_host_sign_in_token)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = runner.addresses[0][1]
        try:
            async with ClientSession() as session:
                url = f"http://127.0.0.1:{port}{phs.TOKEN_ROUTE}"
                async with session.post(url, json={"pod": POD}) as resp:
                    assert resp.status == 403
                    assert (await resp.json())["code"] == "unix_socket_only"
        finally:
            await runner.cleanup()

    @pytest.mark.asyncio
    async def test_the_rate_limit_bounds_a_looping_pod(self, data_home, host_on, in_pod):
        TokenStore(data_home).save(_token())
        with patch.dict(create_rate_limit._BUDGETS, {create_rate_limit.POD_HOST_SIGN_IN_TOKEN: 2}):
            codes = [
                (await asyncio.to_thread(phs._post, phs.TOKEN_ROUTE, {"pod": POD}))[0]
                for _ in range(3)
            ]
        assert codes == [200, 200, 429]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("route", [phs.TOKEN_ROUTE, phs.REFUSED_ROUTE])
    async def test_a_refused_peer_spends_only_its_own_budget(
        self, data_home, host_on, in_pod, route
    ):
        TokenStore(data_home).save(_token())
        budgets = {verb: 2 for verb in handler._RATE_VERBS.values()}
        with patch.dict(create_rate_limit._BUDGETS, budgets):
            with (
                patch.object(handler, "_peer_pid", return_value=UNALLOCATABLE_PID),
                patch.object(handler, "_not_pod_gateway", return_value="not_pod_gateway") as check,
            ):
                replies = [
                    await asyncio.to_thread(phs._post, route, {"pod": POD}) for _ in range(3)
                ]
            assert [(status, body["code"]) for status, body in replies] == [
                (403, "not_pod_gateway"),
                (403, "not_pod_gateway"),
                (429, "rate_limited"),
            ]
            assert check.call_count == 2
            codes = [(await asyncio.to_thread(phs._post, route, {"pod": POD}))[0] for _ in range(3)]
        assert codes == [200, 200, 429]

    def test_each_route_has_its_own_budget_in_the_shared_limiter(self):
        verbs = handler._RATE_VERBS
        assert set(verbs) == {"token", "refused"}
        assert len(set(verbs.values())) == 2
        assert all(create_rate_limit._BUDGETS.get(verb) for verb in verbs.values())

    @pytest.mark.asyncio
    async def test_every_lend_is_audited(self, data_home, host_on, in_pod):
        TokenStore(data_home).save(_token())
        with patch.object(handler, "_audit") as audit:
            await _fetch()
        audit.assert_called_once()
        assert audit.call_args.args[:3] == ("token", POD, "granted")
        assert "host-access-token" not in repr(audit.call_args)


class TestPreviewOff:
    @pytest.mark.asyncio
    async def test_the_host_answers_not_found_with_the_preview_off(
        self, data_home, host_on, in_pod
    ):
        TokenStore(data_home).save(_token())
        with patch.object(phs, "live_preview_on", return_value=False):
            status, body = await asyncio.to_thread(phs._post, phs.TOKEN_ROUTE, {"pod": POD})
        assert status == 404 and "accessToken" not in (body or {})

    @pytest.mark.parametrize("on", [True, False])
    def test_token_auth_lets_the_routes_through_only_with_the_preview_on(self, on):
        with patch.object(phs, "live_preview_on", return_value=on):
            assert _exact_method_bypass(phs.TOKEN_ROUTE, "POST") is on
            assert _exact_method_bypass(phs.REFUSED_ROUTE, "POST") is on
            assert _exact_method_bypass(phs.TOKEN_ROUTE, "GET") is False

    def test_an_lts_build_reads_the_preview_off(self):
        from types import SimpleNamespace

        cfg = SimpleNamespace(dashboard=SimpleNamespace(feature_previews={phs.PREVIEW_NAME: True}))
        assert phs.preview_on(cfg) is True
        with patch("kiro_crew.edition_locks.local_enable_locked", return_value=True):
            assert phs.preview_on(cfg) is False

    @pytest.mark.asyncio
    async def test_a_pod_given_no_host_socket_answers_as_before(self, data_home, monkeypatch):
        monkeypatch.setenv("KIROCREW_POD", "1")
        monkeypatch.delenv(phs.SOCKET_ENV, raising=False)
        with patch.object(phs, "fetch_answer") as fetch:
            with pytest.raises(HostAuthCallbackError, match="not signed in to Kiro Crew"):
                await answer_get_access_token(bundle=True)
        fetch.assert_not_called()
        assert kas_route.crew_sign_in_starts_spawn() is False


class TestBundleOnly:
    @pytest.fixture
    def pod_env(self, monkeypatch, tmp_path):
        monkeypatch.setenv("KIROCREW_POD", "1")
        monkeypatch.setenv(phs.SOCKET_ENV, str(tmp_path / "dashboard-5476.sock"))

    @pytest.mark.asyncio
    async def test_a_bundle_engine_in_a_pod_with_an_empty_vault_asks_the_host(
        self, data_home, pod_env
    ):
        lent = {"accessToken": "a", "expiresAt": "2030-01-01T00:00:00+00:00"}
        with patch.object(phs, "fetch_answer", return_value=lent) as fetch:
            assert await answer_get_access_token(bundle=True) == lent
        fetch.assert_called_once()

    @pytest.mark.asyncio
    async def test_a_relay_engine_never_asks_the_host(self, data_home, pod_env):
        with patch.object(phs, "fetch_answer") as fetch:
            with pytest.raises(HostAuthCallbackError, match="not signed in to Kiro Crew"):
                await answer_get_access_token(bundle=False)
        fetch.assert_not_called()

    @pytest.mark.asyncio
    async def test_the_pods_own_sign_in_wins(self, data_home, pod_env):
        TokenStore(data_home).save(_token(access_token="pod-own"))
        with patch.object(phs, "fetch_answer") as fetch:
            assert (await answer_get_access_token(bundle=True))["accessToken"] == "pod-own"
        fetch.assert_not_called()

    def test_the_engine_route_sees_the_hosts_sign_in(self, data_home, pod_env):
        from kiro_crew.auth.bridge import vault_holds_identity

        assert kas_route._crew_holds_usable_sign_in() is True
        assert kas_route.crew_sign_in_starts_spawn() is True
        # The pod's own vault is still empty: the host lends the sign-in.
        assert vault_holds_identity() is False

    @pytest.mark.asyncio
    @pytest.mark.parametrize("lends", [True, False])
    @pytest.mark.parametrize("live_route", [None, True])
    async def test_readiness_checks_the_host_off_the_loop(
        self, data_home, pod_env, lends, live_route
    ):
        from kiro_crew.dashboard import kiro_readiness

        def host_answer(route, body):
            with pytest.raises(RuntimeError, match="no running event loop"):
                asyncio.get_running_loop()
            assert route == phs.TOKEN_ROUTE
            if lends:
                return 200, {"accessToken": "lent", "expiresAt": "2030-01-01T00:00:00+00:00"}
            return 409, {"code": "host_not_signed_in"}

        with (
            patch.object(kiro_readiness, "_kas_bundle_turn_sync", return_value=True),
            patch.object(phs, "_post", side_effect=host_answer) as post,
        ):
            assert await kiro_readiness.kas_crew_signin_ready(None, live_route) is lends
        post.assert_called_once()

    @pytest.mark.asyncio
    async def test_a_host_refusal_refuses_the_turn_instead_of_falling_to_kiro_cli(
        self, data_home, pod_env
    ):
        """A destructive rerun on a borrowed bundle must not pass on kiro-cli's sign-in."""
        from kiro_crew.dashboard import kiro_readiness

        with (
            patch.object(kiro_readiness, "_kas_bundle_turn_sync", return_value=True),
            patch.object(kiro_readiness, "_stored_sign_in_registered", return_value=False),
            patch.object(kiro_readiness, "_machine_configured", return_value=False),
            patch.object(phs, "_post", return_value=(403, {"code": "app_not_enabled"})),
        ):
            verdict, text = await kiro_readiness.kas_turn_verdict(None, None)
        assert verdict == kiro_readiness.KAS_TURN_REFUSED
        assert text == "host sign-in refused (app_not_enabled)"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("signed_in", [True, False])
    async def test_readiness_outside_a_pod_still_uses_only_the_vault(
        self, data_home, pod_env, monkeypatch, signed_in
    ):
        from kiro_crew.dashboard import kiro_readiness

        monkeypatch.delenv("KIROCREW_POD")
        if signed_in:
            TokenStore(data_home).save(_token())
        with patch.object(phs, "fetch_answer") as fetch:
            assert await kiro_readiness.kas_crew_signin_ready(None, True) is signed_in
        fetch.assert_not_called()

    @pytest.mark.asyncio
    async def test_readiness_keeps_the_pods_own_identity(self, data_home, pod_env):
        from kiro_crew.dashboard import kiro_readiness

        TokenStore(data_home).save(_token())
        with patch.object(phs, "fetch_answer") as fetch:
            assert await kiro_readiness.kas_crew_signin_ready(None, True) is True
        fetch.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("live_route", [None, False])
    async def test_readiness_keeps_the_plain_relay_gate(self, data_home, pod_env, live_route):
        from kiro_crew.dashboard import kiro_readiness

        with (
            patch.object(kiro_readiness, "_kas_bundle_turn_sync", return_value=False),
            patch.object(phs, "fetch_answer") as fetch,
        ):
            assert await kiro_readiness.kas_crew_signin_ready(None, live_route) is False
        fetch.assert_not_called()

    @pytest.mark.asyncio
    async def test_readiness_does_not_borrow_after_a_vault_failure(self, data_home, pod_env):
        from kiro_crew.auth.refresh import RefreshRejected
        from kiro_crew.dashboard import kiro_readiness

        with (
            patch("kiro_crew.auth.provider.KasAuthProvider.current", side_effect=RefreshRejected),
            patch.object(phs, "fetch_answer") as fetch,
        ):
            assert await kiro_readiness.kas_crew_signin_ready(None, True) is False
        fetch.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("active", [True, False])
    async def test_model_availability_uses_the_borrowed_source(
        self, data_home, pod_env, monkeypatch, active
    ):
        import json
        from types import SimpleNamespace

        from kiro_crew.dashboard.handlers import models_kas_bundle as models

        if not active:
            monkeypatch.delenv(phs.SOCKET_ENV)
        with (
            patch.object(models, "_bundle_installed", return_value=True),
            patch("kiro_crew.dashboard.handlers.models_cold_probe.start_cold_model_probe") as probe,
            patch.object(phs, "fetch_answer") as fetch,
        ):
            response = await models.api_models_kas_bundle(SimpleNamespace(app={}))
        assert response.status == (200 if active else 503)
        body = json.loads(response.body)
        if active:
            assert [row["model_name"] for row in body] == ["auto"]
            probe.assert_called_once()
        else:
            assert body["code"] == models.KAS_BUNDLE_SIGN_IN_REQUIRED_CODE
            probe.assert_not_called()
        # Availability is a presence check; only readiness or a turn asks for a token.
        fetch.assert_not_called()

    @pytest.mark.parametrize("signed_in", [True, False])
    @pytest.mark.parametrize("active", [True, False])
    def test_catalog_uses_the_borrowed_key_only_for_an_empty_vault(
        self, data_home, pod_env, monkeypatch, signed_in, active
    ):
        from kiro_crew.agent_sdk import kas_model_catalog as catalog
        from kiro_crew.auth.bridge import vault_identity_fingerprint

        if not active:
            monkeypatch.delenv(phs.SOCKET_ENV)
        if signed_in:
            TokenStore(data_home).save(_token())
        assert phs.catalog_identity() == ""
        monkeypatch.setattr(phs, "_lent_identity", "a" * 64)
        borrowed = phs.catalog_identity()
        assert bool(borrowed) is active
        assert catalog.vault_identity() == (vault_identity_fingerprint() if signed_in else borrowed)

    @pytest.mark.asyncio
    async def test_a_catalog_stamped_with_the_borrowed_key_is_served(
        self, data_home, pod_env, monkeypatch
    ):
        import json
        from types import SimpleNamespace

        from kiro_crew.agent_sdk import kas_model_catalog as catalog
        from kiro_crew.dashboard.handlers import models_kas_bundle as models

        monkeypatch.setattr(catalog, "_recorded", None)
        monkeypatch.setattr(catalog, "_recorded_identity", "")
        monkeypatch.setattr(phs, "_lent_identity", "a" * 64)
        identity = catalog.vault_identity()
        assert identity.startswith("pod-host-sign-in:")
        options = [{"value": "auto"}, {"value": "model-x"}]
        assert catalog.record_catalog(
            {"configOptions": [{"id": "model", "type": "select", "options": options}]},
            "kas",
            identity=identity,
        )
        with (
            patch.object(models, "_bundle_installed", return_value=True),
            patch("kiro_crew.model_registry.refresh_kiro_catalog", return_value=(False, False)),
            patch("kiro_crew.dashboard.handlers.models_cold_probe.start_cold_model_probe") as probe,
        ):
            response = await models.api_models_kas_bundle(SimpleNamespace(app={}))
        assert response.status == 200
        assert [row["model_name"] for row in json.loads(response.body)] == ["auto", "model-x"]
        probe.assert_not_called()
        # A lend naming another host account moves the key off those rows.
        monkeypatch.setattr(phs, "_lent_identity", "b" * 64)
        assert catalog.vault_identity() != identity
        assert catalog.recorded_catalog_snapshot(catalog.vault_identity()) is None

    @pytest.mark.asyncio
    async def test_the_refused_question_goes_to_the_host_for_a_bundle_only(
        self, data_home, pod_env
    ):
        with patch.object(phs, "ask_refused", return_value=True) as ask:
            assert await kas_host_auth.sign_in_refused("0" * 64, bundle=True) is True
            ask.assert_called_once_with("0" * 64)
            ask.reset_mock()
            assert await kas_host_auth.sign_in_refused("0" * 64, bundle=False) is True
        ask.assert_not_called()


class TestRefusedRoute:
    @pytest.mark.asyncio
    async def test_the_host_answers_from_its_own_vault(self, data_home, host_on, in_pod):
        TokenStore(data_home).save(_token())
        assert await asyncio.to_thread(phs.ask_refused, None) is False

    @pytest.mark.asyncio
    async def test_the_host_says_when_the_organization_blocks_its_renewal(
        self, data_home, host_on, in_pod
    ):
        TokenStore(data_home).save(_token())
        served = kas_host_auth.token_digest(TokenStore(data_home).resolve().access_token)
        blocked = refresh_mod.RefreshBlockedByOrganization("blocked", status=400)
        with patch("kiro_crew.auth.refresh._refresh", side_effect=blocked):
            with pytest.raises(phs.HostOrganizationBlocked):
                await asyncio.to_thread(phs.ask_refused, served)
        # The next renewal's answer is its own.
        refresh_mod._held_failures.clear()
        failed = refresh_mod.RefreshError("down", status=503)
        with patch("kiro_crew.auth.refresh._refresh", side_effect=failed):
            assert await asyncio.to_thread(phs.ask_refused, served) is False

    @pytest.mark.asyncio
    async def test_a_token_the_host_cannot_renew_names_the_organization(
        self, data_home, host_on, in_pod, monkeypatch
    ):
        from kiro_crew.auth.organization_block import ORGANIZATION_BLOCKED_TEXT

        past = datetime.now(timezone.utc) - timedelta(minutes=5)
        TokenStore(data_home).save(replace(_token(), expires_at=past))
        blocked = refresh_mod.RefreshBlockedByOrganization("blocked", status=400)
        with patch("kiro_crew.auth.refresh._refresh", side_effect=blocked):
            for _ in range(2):  # asked, then repeated from the pod's own hold
                with pytest.raises(phs.HostOrganizationBlocked):
                    await asyncio.to_thread(phs.fetch_answer)
            # A turn's own check says the same words.
            assert await asyncio.to_thread(phs.ready) is False
            assert phs.last_refusal() == ORGANIZATION_BLOCKED_TEXT
        # Connected, once the hold has passed.
        monkeypatch.setattr(phs, "_refused_until", 0.0)
        refresh_mod._held_failures.clear()
        with patch("kiro_crew.auth.refresh._refresh", return_value=_token()):
            assert (await asyncio.to_thread(phs.fetch_answer))["accessToken"]

    @pytest.mark.asyncio
    async def test_an_empty_host_vault_reads_as_refused(self, data_home, host_on, in_pod):
        assert await asyncio.to_thread(phs.ask_refused, None) is True

    @pytest.mark.asyncio
    async def test_a_down_pod_hears_nothing_and_keeps_its_retryable_error(
        self, data_home, host_on, in_pod
    ):
        with patch("kiro_crew.pod.runtime.main_pid", return_value=None):
            assert await asyncio.to_thread(phs.ask_refused, None) is False


class TestPodSideSocket:
    @pytest.mark.parametrize(
        "value",
        ["", "relative/dashboard-5476.sock", "/tmp/other.sock", "/tmp/dashboard-x.sock"],
    )
    def test_anything_but_a_dashboard_socket_path_is_inert(self, monkeypatch, value):
        monkeypatch.setenv("KIROCREW_POD", "1")
        monkeypatch.setenv(phs.SOCKET_ENV, value)
        assert phs.active() is False

    def test_outside_a_pod_the_socket_is_ignored(self, monkeypatch):
        monkeypatch.delenv("KIROCREW_POD", raising=False)
        monkeypatch.setenv(phs.SOCKET_ENV, str(Path("/x/dashboard-5476.sock")))
        assert phs.active() is False


class TestTheHarnessNamesItsRoute:
    """The KAS harness tells the answer which route its engine runs on."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("bundle", [True, False])
    async def test_the_spawn_route_decides_whether_a_host_may_answer(self, bundle):
        from types import SimpleNamespace

        from kiro_crew.acp.harness import kas as kas_harness

        harness = SimpleNamespace(spawn_route=kas_route.KasRoute(bundle=bundle))
        with patch.object(kas_harness, "answer_get_access_token", return_value={}) as answer:
            await kas_harness.KasHarness.answer_request(
                harness, kas_harness.METHOD_KAS_AUTH_GET_ACCESS_TOKEN
            )
        answer.assert_called_once_with(bundle=bundle)

    @pytest.mark.asyncio
    async def test_a_harness_with_no_route_yet_is_not_a_bundle(self):
        from types import SimpleNamespace

        from kiro_crew.acp.harness import kas as kas_harness

        with patch.object(kas_harness, "answer_get_access_token", return_value={}) as answer:
            await kas_harness.KasHarness.answer_request(
                SimpleNamespace(spawn_route=None), kas_harness.METHOD_KAS_AUTH_GET_ACCESS_TOKEN
            )
        answer.assert_called_once_with(bundle=False)


class TestTheWiring:
    """The host gives a pod its socket, and Dev Fleet's grant opens the routes."""

    def test_dev_fleet_declares_the_route_grant(self):
        """Read from the permissions Dev Fleet's pin row froze, which the pinned tree's
        ``app.json`` is compared with."""
        import json

        from kiro_crew.apps import builtin_adoption_pins
        from kiro_crew.apps.core_route_grants import entry_grants_route

        document = json.loads(builtin_adoption_pins._PINS_PATH.read_text(encoding="utf-8"))
        (row,) = [row for row in document["pins"] if row.get("name") == "dev-fleet"]
        entries = row["deletedCopy"]["permissions"]["api"]
        for route in (phs.TOKEN_ROUTE, phs.REFUSED_ROUTE):
            assert any(entry_grants_route(e, route, handler.NAMESPACE) for e in entries)

    @pytest.fixture
    def host_dashboard_socket(self, short_sock_dir, monkeypatch):
        import socket as socket_mod

        path = short_sock_dir / "dashboard-5476.sock"
        sock = socket_mod.socket(socket_mod.AF_UNIX)
        sock.bind(str(path))
        monkeypatch.setattr("kiro_crew.dashboard.urls.dashboard_socket_path", lambda p: path)
        monkeypatch.setattr(
            "kiro_crew.apps.core_route_grants.core_route_grant",
            lambda route, ns: RouteGrant(holder="dev-fleet"),
        )
        monkeypatch.delenv("KIROCREW_POD", raising=False)
        try:
            yield path
        finally:
            sock.close()

    def test_a_pod_env_gets_the_host_socket_only_with_the_preview_on(self, host_dashboard_socket):
        env = {phs.SOCKET_ENV: "/inherited/dashboard-1.sock"}
        with patch.object(phs, "preview_on", return_value=True):
            phs.apply_to_pod_env(env, 5476, str(host_dashboard_socket.parent))
        assert env[phs.SOCKET_ENV] == str(host_dashboard_socket)
        with patch.object(phs, "preview_on", return_value=False):
            phs.apply_to_pod_env(env, 5476, str(host_dashboard_socket.parent))
        assert phs.SOCKET_ENV not in env

    def test_without_an_app_grant_a_pod_gets_no_socket_and_signs_in_by_itself(
        self, host_dashboard_socket, monkeypatch
    ):
        monkeypatch.setattr(
            "kiro_crew.apps.core_route_grants.core_route_grant", lambda route, ns: RouteGrant()
        )
        env = {phs.SOCKET_ENV: "/inherited/dashboard-1.sock"}
        with patch.object(phs, "preview_on", return_value=True):
            phs.apply_to_pod_env(env, 5476, str(host_dashboard_socket.parent))
        assert phs.SOCKET_ENV not in env

    def test_a_pod_never_hands_its_own_pods_a_socket(self, host_dashboard_socket, monkeypatch):
        monkeypatch.setenv("KIROCREW_POD", "1")
        env: dict[str, str] = {}
        with patch.object(phs, "preview_on", return_value=True):
            phs.apply_to_pod_env(env, 5476, str(host_dashboard_socket.parent))
        assert phs.SOCKET_ENV not in env

    def test_build_pod_env_applies_it(self, tmp_path):
        from kiro_crew.pod import runtime
        from kiro_crew.pod.config import PodConfig

        with patch.object(phs, "apply_to_pod_env") as apply:
            runtime.build_pod_env(PodConfig.load(), tmp_path / "home", 7000, tmp_path)
        assert apply.call_count == 1
        assert apply.call_args.args[2] == "", "no recorded host home lends nothing"

    def test_an_empty_or_relative_host_home_gives_no_socket(self, host_dashboard_socket):
        for home in ("", "relative/home"):
            env = {phs.SOCKET_ENV: "/inherited/dashboard-1.sock"}
            with patch.object(phs, "preview_on", return_value=True):
                phs.apply_to_pod_env(env, 5476, home)
            assert phs.SOCKET_ENV not in env

    def test_a_host_on_its_own_data_home_lends_through_pod_up_and_the_boot(
        self, short_sock_dir, tmp_path, monkeypatch
    ):
        """The unit boots with a clean environment, so it reads the DEFAULT data home.

        The lend decision must follow the home of the host that ran ``pod up``,
        which ``pod up`` records in the pod's env file for the boot.
        """
        import json
        import socket as socket_mod

        from kiro_crew.pod import runtime
        from kiro_crew.pod.config import PodConfig

        recorder = getattr(phs, "host_home_for_pod", None)
        assert recorder is not None, "pod up must record the host's data home for the boot"
        host_home = short_sock_dir.resolve()
        # A flat workspace string is a write-back migration the loader would make.
        host_config = {
            "dashboard": {"feature_previews": {phs.PREVIEW_NAME: True}},
            "workspaces": {"demo": str(tmp_path)},
        }
        config_file = host_home / "config.json"
        config_file.write_text(json.dumps(host_config), encoding="utf-8")
        config_bytes = config_file.read_bytes()
        sock = socket_mod.socket(socket_mod.AF_UNIX)
        sock.bind(str(host_home / "dashboard-5476.sock"))
        monkeypatch.setattr(
            "kiro_crew.apps.core_route_grants.core_route_grant",
            lambda route, ns: RouteGrant(holder="dev-fleet"),
        )
        monkeypatch.delenv("KIROCREW_POD", raising=False)
        monkeypatch.setenv("KIROCREW_POD_LIVE_PORT", "5476")
        monkeypatch.setenv("KIROCREW_HOME", str(host_home))
        try:
            recorded = recorder()
            assert recorded == str(host_home)
            # The boot's own environment: another data home, where the preview is off.
            monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "default"))
            env = runtime.build_pod_env(
                PodConfig.load(), tmp_path / "pod", 7000, tmp_path, host_home=recorded
            )
            assert env.get(phs.SOCKET_ENV) == str(host_home / "dashboard-5476.sock")
            assert config_file.read_bytes() == config_bytes, "the boot must not rewrite it"
            env = runtime.build_pod_env(PodConfig.load(), tmp_path / "pod", 7000, tmp_path)
            assert phs.SOCKET_ENV not in env
        finally:
            sock.close()

    def test_a_pod_records_no_host_home_for_its_own_pods(self, monkeypatch):
        recorder = getattr(phs, "host_home_for_pod", None)
        assert recorder is not None, "pod up must record the host's data home for the boot"
        monkeypatch.setenv("KIROCREW_POD", "1")
        assert recorder() == ""

    def test_the_boot_passes_the_recorded_home_to_the_pod_env(self, tmp_path, monkeypatch):
        from kiro_crew.pod import provision as prov
        from kiro_crew.pod import runtime as rt
        from kiro_crew.pod.config import PodConfig

        class _Reached(BaseException):
            pass

        def _capture(*_args, **kwargs):
            raise _Reached(kwargs.get("host_home"))

        monkeypatch.setenv("HOME", str(tmp_path / "home"))
        monkeypatch.setenv("KIROCREW_POD_ROOT", str(tmp_path / "pod-root"))
        monkeypatch.setenv("KIROCREW_POD_ENV_DIR", str(tmp_path / "pods"))
        monkeypatch.setattr(rt, "IS_MACOS", False)
        monkeypatch.setattr(rt, "IS_WINDOWS", False)
        cfg = PodConfig.load()
        checkout = tmp_path / "checkout"
        binary = prov.venv_bin(checkout)
        binary.parent.mkdir(parents=True)
        binary.write_text("#!/bin/sh\n")
        binary.chmod(0o755)
        (checkout / "src" / "kiro_crew" / "static" / "dist").mkdir(parents=True)
        rt.write_env_file(cfg, "wt", {"CHECKOUT": str(checkout), phs.HOST_HOME_KEY: "/host/home"})
        monkeypatch.setattr(rt, "derive_port", lambda *_a, **_k: 7811)
        monkeypatch.setattr(rt, "_seed_pod_os_home", lambda *_a, **_k: None)
        monkeypatch.setattr(rt, "build_pod_env", _capture)
        with pytest.raises(_Reached) as reached:
            rt.boot(cfg, "wt")
        assert reached.value.args == ("/host/home",)


def test_a_sign_in_whose_refresh_was_refused_is_not_lendable(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.auth.bridge.data_home", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.auth.login.endpoints.stored_sign_in_registered", lambda: False)
    store = TokenStore(tmp_path)
    store.save(_token(expires_at=datetime.now(timezone.utc) - timedelta(minutes=5)))
    # Lapsed with a refresh token: the host renews it when a pod asks.
    assert phs.host_can_lend() is True
    store.mark_refresh_rejected("social", "host-refresh-token")
    assert phs.host_can_lend() is False


def test_a_lapsed_sign_in_missing_what_its_refresh_needs_is_not_lendable(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.auth.bridge.data_home", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.auth.login.endpoints.stored_sign_in_registered", lambda: False)
    builder = dict(provider="BuilderId", identity="builder_id", refresh_token="r")
    store = TokenStore(tmp_path)
    # A fresh access token serves without a refresh, whatever the refresh would need.
    store.save(_token(**builder))
    assert phs.host_can_lend() is True
    # Due for a refresh, with no client credentials to make it: nothing to lend.
    store.save(_token(expires_at=datetime.now(timezone.utc) - timedelta(minutes=5), **builder))
    assert phs.host_can_lend() is False
    # With its client registration, but one that has lapsed: no refresh either.
    lapsed = int((datetime.now(timezone.utc) - timedelta(days=1)).timestamp())
    for secret_expiry, lendable in ((lapsed, False), (lapsed + 3 * 86400, True)):
        store.save(
            _token(
                expires_at=datetime.now(timezone.utc) - timedelta(minutes=5),
                client_id="c",
                client_secret="s",
                client_secret_expires_at=secret_expiry,
                **builder,
            )
        )
        assert phs.host_can_lend() is lendable
