"""Credit usage and signed-in identity from Crew's own sign-in vault, with no kiro-cli on the host.

Covers the vault branch of ``_fetch_usage_bg`` (``_refresh_from_vault``) and the
account labels it publishes, the harness-scoped ownership verdict
(``_vault_owns_usage_sync``, including the bundle route), the vault answer of the
dashboard's identity door (``fetch_local_identity``), the readiness-gate bypass on
``/api/sessions/usage`` and its refresh route, and the single-credential API
client ``fetch_usage_limits_with_credential``.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import kiro_crew.dashboard.handlers.kiro_usage_api as api
import kiro_crew.dashboard.handlers.sessions as sessions_mod
from kiro_crew.testing.wait import await_until

_FP_A = "fp-a"
_FP_B = "fp-b"
_PAUSE_OFF = {"enabled": False, "percent": 90}
#: The vault's public claims for a Google sign-in, as ``vault_identity_claims`` returns them.
_CLAIMS = {"identity": "social", "provider": "Google"}
_USAGE = {
    "credits_plan": 1000.0,
    "credits_used": 42.0,
    "plan": "KIRO PRO",
    "_profile_arn": "arn:x",
}


def _cred(
    profile_arn: str | None = "arn:aws:codewhisperer:us-east-1:1:profile/p",
    auth_method: str | None = None,
):
    return SimpleNamespace(
        access_token="FAKE-access",
        profile_arn=profile_arn,
        auth_method=auth_method,
        expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
    )


@pytest.fixture(autouse=True)
def _reset():
    def reset():
        sessions_mod._usage_cache = {}
        sessions_mod._usage_cache_ts = 0.0
        sessions_mod._usage_fetching = False
        sessions_mod._usage_cache_vault_fp = ""
        sessions_mod._vault_signin_marker = None

    reset()
    yield
    reset()


#: The one sign-in helper the usage refresh asks, as the facade binds it.
_es = sessions_mod.engine_sign_in
#: A key's account key, in the shape ``engine_sign_in.api_key_identity`` gives.
_KEY_ID = _es.API_KEY_IDENTITY_PREFIX + "key-id"


def _keyed(*_args, **_kwargs):
    """``engine_sign_in``'s answer when ``KIRO_API_KEY`` signs the engine in."""
    return _es.EngineSignIn(_es.API_KEY, _KEY_ID)


def _vault(*, fps=(_FP_A, _FP_A), current=None, result=None):
    """Patch the vault seams: fingerprint sequence, provider, API client.

    One vault read serves both the fingerprint and the claims
    (``vault_identity_claims``), so the sequence is patched there: the
    before-read takes the first fingerprint, the after-read the second.
    """
    fp_iter = iter(fps)
    provider = MagicMock()
    provider.current = current or AsyncMock(return_value=_cred())
    if result is None:
        result = api.UsageResult(dict(_USAGE), api.AUTH_OK)
    return [
        patch(
            "kiro_crew.auth.bridge.vault_identity_claims",
            lambda: (next(fp_iter), dict(_CLAIMS)),
        ),
        patch("kiro_crew.auth.bridge.default_token_store", MagicMock()),
        patch("kiro_crew.auth.provider.KasAuthProvider", MagicMock(return_value=provider)),
        patch.object(
            sessions_mod.kiro_usage_api,
            "fetch_usage_limits_with_credential",
            MagicMock(return_value=result),
        ),
    ]


async def _run(patches, *, vault_owned=True):
    resolve = AsyncMock(return_value=None)
    for p in patches:
        p.start()
    try:
        with patch.object(sessions_mod, "_resolve_kiro_bin_for_spawn", resolve):
            await sessions_mod._fetch_usage_bg(vault_owned=vault_owned)
    finally:
        for p in reversed(patches):
            p.stop()
    return resolve


class TestRefreshFromVault:
    @pytest.mark.asyncio
    async def test_publishes_reading_without_kiro_cli(self):
        resolve = await _run(_vault())
        assert sessions_mod._usage_cache["credits_plan"] == 1000.0
        assert "_profile_arn" not in sessions_mod._usage_cache
        assert sessions_mod._usage_cache_vault_fp == _FP_A
        resolve.assert_not_called()

    @pytest.mark.asyncio
    async def test_reading_is_labelled_with_the_vault_account_kind(self):
        # The account modal's provider badge reads ``account_type`` in whoami's
        # vocabulary; on this path it comes from the vault's own claims, with no
        # kiro-cli spawned. No e-mail: the vault stores none, and an empty one
        # would read as "known blank".
        await _run(_vault())
        assert sessions_mod._usage_cache["account_type"] == "SocialGoogle"
        assert "email" not in sessions_mod._usage_cache
        assert "start_url" not in sessions_mod._usage_cache

    @pytest.mark.asyncio
    async def test_identity_center_reading_carries_whoami_parity_fields(self):
        # The account modal on the vault route shows what `kirocrew kas whoami`
        # and kiro-cli's whoami show -- the e-mail (from the API), the
        # account type and the Identity Center portal (from the vault).
        portal = "https://acme.awsapps.com/start"
        claims = {"identity": "identity_center", "provider": "Enterprise", "start_url": portal}
        usage = {**_USAGE, "email": "user@example.com", "account": "KiroProfile-us-east-1"}
        patches = _vault(result=api.UsageResult(usage, api.AUTH_OK))
        fp_iter = iter((_FP_A, _FP_A))
        patches[0] = patch(
            "kiro_crew.auth.bridge.vault_identity_claims", lambda: (next(fp_iter), dict(claims))
        )
        await _run(patches)
        cache = sessions_mod._usage_cache
        assert cache["email"] == "user@example.com"
        assert cache["account_type"] == "IamIdentityCenter"
        assert cache["start_url"] == portal
        assert cache["account"] == "KiroProfile-us-east-1"

    @pytest.mark.asyncio
    async def test_not_vault_owned_takes_kiro_cli_path(self):
        resolve = await _run(_vault(), vault_owned=False)
        resolve.assert_called_once()
        assert sessions_mod._usage_cache == {"available": False}

    @pytest.mark.asyncio
    async def test_identity_vanished_after_verdict_never_falls_back(self):
        # The handler skipped the kiro-cli readiness gate on a vault verdict; a
        # logout before the refresh reads the vault must not reach kiro-cli.
        resolve = await _run(_vault(fps=("",)))
        assert sessions_mod._usage_cache == {"available": False, "reason": "signin_required"}
        resolve.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("refusal", "reason", "kept_under"),
        [
            (api.AUTH_NO_CREDENTIAL, "api_key", ""),
            (api.AUTH_REJECTED, "api_key_no_credits", _KEY_ID),
            (api.AUTH_OTHER, "api_key", ""),
        ],
        ids=["no-key-read", "key-refused-400-or-401", "key-refused-403-or-unreachable"],
    )
    async def test_the_key_as_the_sign_in_names_the_key_not_a_sign_in(
        self, monkeypatch, refusal, reason, kept_under
    ):
        """With agent.kas_api_key_sign_in the engine signs in with the key and the
        vault is empty. When Kiro gives no reading for the key, the pill and /usage
        say Kiro Crew runs on a key and show no balance: never "sign in"."""
        monkeypatch.setattr(sessions_mod.engine_sign_in, "engine_sign_in", _keyed)
        monkeypatch.setattr(
            sessions_mod.kiro_usage_api_key,
            "fetch_usage_limits_with_api_key",
            lambda key: api.UsageResult(None, refusal),
        )
        with _stamps("s1"):
            resolve = await _run(_vault(fps=("",)))
        assert sessions_mod._usage_cache == {"available": False, "reason": reason}
        assert sessions_mod._vault_signin_marker == (sessions_mod._usage_cache, "s1")
        assert sessions_mod._usage_cache_vault_fp == kept_under
        resolve.assert_not_called()

    @pytest.mark.asyncio
    async def test_the_key_as_the_sign_in_shows_the_keys_seat(self, monkeypatch):
        """RED on main: nothing read a key's balance, so no number was shown."""
        self._key_reads(monkeypatch, dict(_USAGE, email="seat@example.com"))
        resolve = await _run(_vault(fps=("",)))
        usage = sessions_mod._usage_cache
        assert usage["credits_plan"] == 1000.0 and usage["credits_used"] == 42.0
        assert usage["account_type"] == "ApiKey" and usage["email"] == "seat@example.com"
        assert "_profile_arn" not in usage
        # Kept under the key's own account key, which the payload never carries.
        assert sessions_mod._usage_cache_vault_fp == _KEY_ID
        assert _KEY_ID not in json.dumps(usage)
        resolve.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_key_whose_plan_has_no_limit_says_so(self, monkeypatch):
        """The service answered for the key with credits used and no limit: the same
        notice any account gets, kept under the key's account key."""
        reads = self._key_reads(monkeypatch, None)
        reads.result = api.UsageResult(None, api.AUTH_OTHER, plan_without_limit=True)
        with _stamps("s1"):
            await _run(_vault(fps=("",)))
        assert sessions_mod._usage_cache == {"available": False, "reason": "plan_without_limit"}
        assert sessions_mod._usage_cache_vault_fp == _KEY_ID

    @pytest.mark.asyncio
    async def test_a_later_refusal_keeps_the_same_keys_reading_dimmed(self, monkeypatch):
        reads = self._key_reads(monkeypatch, dict(_USAGE))
        await _run(_vault(fps=("",)))
        reads.result = api.UsageResult(None, api.AUTH_OTHER)
        with _stamps("s1"):
            await _run(_vault(fps=("",)))
        assert sessions_mod._usage_cache["credits_plan"] == 1000.0
        assert sessions_mod._usage_cache["stale"] is True

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "now",
        [
            _es.EngineSignIn(_es.API_KEY, _KEY_ID + "-another"),
            _es.EngineSignIn(_es.LOGIN, _FP_A, key_ignored=True),
            _es.EngineSignIn(_es.NONE),
        ],
        ids=["key-swapped", "sign-in-added", "key-removed-or-setting-off"],
    )
    @pytest.mark.parametrize("refused", [False, True], ids=["reading", "refusal"])
    async def test_a_keys_reading_is_never_served_to_another_account(
        self, monkeypatch, now, refused
    ):
        """The cached reading, or refusal, is the first key's. Whatever signs the engine
        in next, the GET serves it as loading and refreshes now."""
        reads = self._key_reads(monkeypatch, dict(_USAGE))
        if refused:
            reads.result = api.UsageResult(None, api.AUTH_REJECTED)
        with _stamps("s1"):
            await _run(_vault(fps=("",)))
        sessions_mod._usage_cache_ts = 10**12  # fresh: the timer would not refresh
        monkeypatch.setattr(sessions_mod.engine_sign_in, "engine_sign_in", lambda *a, **k: now)
        fetch = AsyncMock(return_value=None)
        with (
            patch.object(sessions_mod, "_vault_owns_usage", AsyncMock(return_value=True)),
            patch.object(sessions_mod, "_fetch_usage_bg", fetch),
        ):
            resp = await sessions_mod.api_sessions_usage(_request())
            await asyncio.sleep(0)
        assert json.loads(resp.body) == {"usage": {}, "usage_pause": _PAUSE_OFF}
        fetch.assert_awaited_once_with(vault_owned=True)

    @pytest.mark.asyncio
    async def test_a_key_swapped_during_the_read_publishes_nothing(self, monkeypatch):
        reads = self._key_reads(monkeypatch, dict(_USAGE))
        swapped = _es.EngineSignIn(_es.API_KEY, _KEY_ID + "-another")
        reads.after_read = lambda: monkeypatch.setattr(
            sessions_mod.engine_sign_in, "engine_sign_in", lambda *a, **k: swapped
        )
        await _run(_vault(fps=("",)))
        assert sessions_mod._usage_cache == {}
        assert sessions_mod._usage_cache_vault_fp == ""

    @pytest.mark.asyncio
    async def test_a_keys_alert_record_is_kept_under_its_email_not_its_account_key(
        self, monkeypatch
    ):
        """The alert record is a file: nothing made from the key may name the account in it."""
        self._key_reads(monkeypatch, dict(_USAGE, email="seat@example.com"))
        await _run(_vault(fps=("",)))
        notify = AsyncMock()
        with (
            patch.object(sessions_mod.plan_credit_alerts, "enabled", AsyncMock(return_value=True)),
            patch.object(sessions_mod.plan_credit_alerts, "notify_if_crossed", notify),
            patch.object(sessions_mod, "_vault_owns_usage", AsyncMock(return_value=True)),
        ):
            await sessions_mod._alert_on_cached_reading(SimpleNamespace())
        notify.assert_awaited_once()
        assert notify.await_args.kwargs["vault_fp"] == ""
        assert notify.await_args.args[1]["email"] == "seat@example.com"

    @pytest.mark.asyncio
    async def test_a_stored_sign_in_beside_a_key_reads_the_sign_in(self, monkeypatch):
        """The sign-in wins: its reading is published and the key is never read."""
        login = _es.EngineSignIn(_es.LOGIN, _FP_A, key_ignored=True)
        monkeypatch.setattr(sessions_mod.engine_sign_in, "engine_sign_in", lambda *a, **k: login)
        key_read = MagicMock()
        monkeypatch.setattr(
            sessions_mod.kiro_usage_api_key, "fetch_usage_limits_with_api_key", key_read
        )
        await _run(_vault())
        assert sessions_mod._usage_cache["account_type"] == "SocialGoogle"
        assert sessions_mod._usage_cache_vault_fp == _FP_A
        key_read.assert_not_called()

    @staticmethod
    def _key_reads(monkeypatch, usage):
        """The key signs the engine in (account key ``_KEY_ID``) and Kiro answers *usage*."""
        reads = SimpleNamespace(result=api.UsageResult(usage, api.AUTH_OK), after_read=None)

        def fetch(key):
            if reads.after_read is not None:
                reads.after_read()
            return reads.result

        monkeypatch.setattr(sessions_mod.engine_sign_in, "engine_sign_in", _keyed)
        monkeypatch.setattr(
            sessions_mod.kiro_usage_api_key, "fetch_usage_limits_with_api_key", fetch
        )
        return reads

    @pytest.mark.asyncio
    async def test_signed_out_during_token_read_never_falls_back(self):
        from kiro_crew.auth.provider import NotAuthenticated

        current = AsyncMock(side_effect=NotAuthenticated("gone"))
        resolve = await _run(_vault(current=current))
        assert sessions_mod._usage_cache == {"available": False, "reason": "signin_required"}
        resolve.assert_not_called()

    @pytest.mark.asyncio
    async def test_identity_change_discards_reading(self):
        # A sign-in landing during the refresh: the popup shows the new account
        # loading (not "no reading"), and the next poll refreshes for it at once
        # instead of after the ten-minute interval.
        sessions_mod._usage_cache_ts = 10**12
        await _run(_vault(fps=(_FP_A, _FP_B)))
        assert sessions_mod._usage_cache == {}
        assert sessions_mod._usage_cache_ts == 0.0

    @pytest.mark.asyncio
    async def test_api_refusing_the_served_credential_is_no_reading_not_no_signin(self):
        # The vault served a live credential, the one the engine runs on, and
        # GetUsageLimits refused it. A fresh Company SSO sign-in kept the top bar on
        # "no active Kiro sign-in" because of this mapping; it is a failed read, and
        # the plain marker renders the "no balance reading yet" dash instead.
        resolve = await _run(_vault(result=api.UsageResult(None, api.AUTH_REJECTED)))
        assert sessions_mod._usage_cache == {"available": False}
        assert sessions_mod._vault_signin_marker is None
        resolve.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_plan_without_a_limit_reports_it(self):
        result = api.UsageResult(None, api.AUTH_OTHER, plan_without_limit=True)
        await _run(_vault(result=result))
        assert sessions_mod._usage_cache == {"available": False, "reason": "plan_without_limit"}
        # It describes that account, so it is published under its fingerprint.
        assert sessions_mod._usage_cache_vault_fp == _FP_A

    @pytest.mark.asyncio
    async def test_empty_vault_credential_reports_signin(self):
        resolve = await _run(_vault(result=api.UsageResult(None, api.AUTH_NO_CREDENTIAL)))
        assert sessions_mod._usage_cache == {"available": False, "reason": "signin_required"}
        resolve.assert_not_called()

    @pytest.mark.asyncio
    async def test_transient_refresh_failure_does_not_ask_for_signin(self):
        # An issuer 5xx or a network error after wake leaves the grant valid.
        current = AsyncMock(side_effect=RuntimeError("issuer unreachable"))
        resolve = await _run(_vault(current=current))
        assert sessions_mod._usage_cache == {"available": False}
        resolve.assert_not_called()

    @pytest.mark.asyncio
    async def test_rejected_refresh_reports_signin(self):
        from kiro_crew.auth.refresh import RefreshRejected

        current = AsyncMock(side_effect=RefreshRejected("social refresh failed: HTTP 400"))
        resolve = await _run(_vault(current=current))
        assert sessions_mod._usage_cache == {"available": False, "reason": "signin_required"}
        resolve.assert_not_called()

    @pytest.mark.asyncio
    async def test_blocked_refresh_reports_signin(self):
        # An entry is_usable passed on its refresh token alone, but a local
        # precondition (stored client credentials, a token endpoint) is missing:
        # permanent, so the pill names the remedy instead of a reasonless dash.
        from kiro_crew.auth.refresh import RefreshBlocked

        current = AsyncMock(
            side_effect=RefreshBlocked("SSO-OIDC refresh needs stored client credentials")
        )
        resolve = await _run(_vault(current=current))
        assert sessions_mod._usage_cache == {"available": False, "reason": "signin_required"}
        resolve.assert_not_called()

    @pytest.mark.asyncio
    async def test_failed_refresh_judges_against_the_identity_signed_in_now(self):
        # A's reading is cached. A's credential refresh fails, and while it waited
        # on the identity lock a sign-in replaced A with B. Judging the failure
        # against the pre-attempt fingerprint would keep A's balance on screen
        # (dimmed) under B; the adjacent read sees B and drops it, with no
        # sign-in prompt either, since the failure was A's.
        from kiro_crew.auth.refresh import RefreshRejected

        sessions_mod._usage_cache = {"credits_plan": 1000.0, "credits_used": 1.0}
        sessions_mod._usage_cache_vault_fp = _FP_A
        current = AsyncMock(side_effect=RefreshRejected("HTTP 400"))
        await _run(_vault(fps=(_FP_A, _FP_B), current=current))
        assert sessions_mod._usage_cache == {}
        assert sessions_mod._usage_cache_ts == 0.0

    @pytest.mark.asyncio
    async def test_failure_keeps_same_identity_reading_stale(self):
        sessions_mod._usage_cache = {"credits_plan": 1000.0, "credits_used": 1.0}
        sessions_mod._usage_cache_vault_fp = _FP_A
        await _run(_vault(result=api.UsageResult(None, api.AUTH_OTHER)))
        assert sessions_mod._usage_cache["stale"] is True
        assert sessions_mod._usage_cache["credits_used"] == 1.0

    @pytest.mark.asyncio
    async def test_failure_never_keeps_kiro_cli_reading(self):
        # A reading published by the kiro-cli path carries no vault fingerprint.
        sessions_mod._usage_cache = {"credits_plan": 1000.0, "credits_used": 1.0}
        await _run(_vault(result=api.UsageResult(None, api.AUTH_OTHER)))
        assert sessions_mod._usage_cache == {"available": False}


def _config(backend: str, *, kas_bundle: bool = False):
    return SimpleNamespace(agent=SimpleNamespace(acp_backend=backend, kas_bundle=kas_bundle))


class TestVaultOwnership:
    """The vault owns usage only for the harness that draws its credential from it."""

    @pytest.mark.parametrize("saved_bundle", [False, True], ids=["bundle-off", "bundle-on"])
    @pytest.mark.parametrize("vault_holds", [False, True], ids=["signed-out", "signed-in"])
    def test_kas_owns_whatever_the_vault_holds(self, saved_bundle, vault_holds):
        # Every KAS spawn runs the engine without kiro-cli and its token callback
        # reaches Crew alone, so the vault is the only credential there is: signed
        # in or not, and whatever a saved ``agent.kas_bundle`` says, the kiro-cli
        # gate has nothing to say about it. A signed-out vault then reports
        # ``signin_required`` from the vault path, never the kiro-cli gate's 503.
        with (
            patch(
                "kiro_crew.config.loader.KiroCrewConfig.load",
                return_value=_config("kas", kas_bundle=saved_bundle),
            ),
            self._holds(vault_holds) as holds,
            self._takes_bundle(False) as takes,
        ):
            assert sessions_mod._vault_owns_usage_sync() is True
        holds.assert_not_called()
        takes.assert_not_called()

    def test_kiro_cli_backend_with_bundle_flag_never_owns(self):
        # ``kas_bundle`` is ignored; it grants the vault nothing on another harness.
        with (
            patch(
                "kiro_crew.config.loader.KiroCrewConfig.load",
                return_value=_config("kiro", kas_bundle=True),
            ),
            self._holds(True) as holds,
        ):
            assert sessions_mod._vault_owns_usage_sync() is False
        holds.assert_not_called()

    @staticmethod
    def _holds(value: bool):
        return patch("kiro_crew.auth.bridge.vault_holds_identity", MagicMock(return_value=value))

    def test_kiro_cli_backend_never_owns_even_with_vault_identity(self):
        # A leftover Crew sign-in must not relabel a kiro-cli user's usage.
        with (
            patch("kiro_crew.config.loader.KiroCrewConfig.load", return_value=_config("kiro")),
            self._holds(True) as holds,
        ):
            assert sessions_mod._vault_owns_usage_sync() is False
        holds.assert_not_called()

    @staticmethod
    def _takes_bundle(value: bool):
        return patch(
            "kiro_crew.agent_sdk.kas_bundle.kas_spawn_takes_bundle",
            MagicMock(return_value=value),
        )

    def test_kiro_cli_backend_never_asks_the_route(self):
        with (
            patch("kiro_crew.config.loader.KiroCrewConfig.load", return_value=_config("kiro")),
            self._holds(False),
            self._takes_bundle(True) as takes,
        ):
            assert sessions_mod._vault_owns_usage_sync() is False
        takes.assert_not_called()

    def test_a_stored_kiro_harness_owns_through_a_real_load(self):
        # A ``config.json`` that still names the removed Kiro CLI harness runs on
        # KAS (``backend_from_stored``), and the load already resolves it, so the
        # vault owns the reading with no remap of its own.
        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.config.loader_locations import config_path

        config_path().write_text(json.dumps({"agent": {"acp_backend": "kiro"}}), encoding="utf-8")
        assert KiroCrewConfig.load().agent.acp_backend == "kas"
        assert KiroCrewConfig.load().to_dict()["agent"]["acp_backend"] == "kas"
        assert sessions_mod._vault_owns_usage_sync() is True

    def test_unreadable_config_keeps_gated_path(self):
        with patch("kiro_crew.config.loader.KiroCrewConfig.load", side_effect=OSError("nope")):
            assert sessions_mod._vault_owns_usage_sync() is False


class TestIdentityDoor:
    """``fetch_local_identity`` answers from the vault whenever the vault owns the credential."""

    @pytest.mark.asyncio
    async def test_vault_owned_answers_from_the_vault_and_spawns_nothing(self):
        resolve = AsyncMock(return_value="/bin/kiro-cli")
        whoami = AsyncMock(return_value={"email": "cli@example.com"})
        answer = AsyncMock(return_value={"account_type": "BuilderId"})
        with (
            patch.object(sessions_mod, "_vault_owns_usage", AsyncMock(return_value=True)),
            patch.object(sessions_mod, "vault_identity", answer),
            patch.object(sessions_mod, "_resolve_kiro_bin_for_spawn", resolve),
            patch.object(sessions_mod, "_fetch_whoami_or_none", whoami),
        ):
            assert await sessions_mod.fetch_local_identity() == {"account_type": "BuilderId"}
        # A kiro-cli on PATH is NOT consulted: its login is not the account the
        # sessions here run as.
        resolve.assert_not_called()
        whoami.assert_not_called()

    @pytest.mark.asyncio
    async def test_vault_owned_but_signed_out_is_nothing_to_inherit(self):
        # The bundle route with a PROVEN empty vault: ``{}`` (a READ answer, no
        # sign-in to inherit), never a kiro-cli whoami.
        resolve = AsyncMock(return_value="/bin/kiro-cli")
        with (
            patch.object(sessions_mod, "_vault_owns_usage", AsyncMock(return_value=True)),
            patch.object(sessions_mod, "vault_identity", AsyncMock(return_value={})),
            patch.object(sessions_mod, "_resolve_kiro_bin_for_spawn", resolve),
        ):
            assert await sessions_mod.fetch_local_identity() == {}
        resolve.assert_not_called()

    @pytest.mark.asyncio
    async def test_vault_owned_but_unreadable_is_unknown(self):
        # An unreadable vault is ``None`` (unknown), the same answer as a whoami
        # that could not run: the launch form must not propose the default target
        # as if the vault had been read -- and kiro-cli is still never asked.
        resolve = AsyncMock(return_value="/bin/kiro-cli")
        with (
            patch.object(sessions_mod, "_vault_owns_usage", AsyncMock(return_value=True)),
            patch.object(sessions_mod, "vault_identity", AsyncMock(return_value=None)),
            patch.object(sessions_mod, "_resolve_kiro_bin_for_spawn", resolve),
        ):
            assert await sessions_mod.fetch_local_identity() is None
        resolve.assert_not_called()

    @pytest.mark.asyncio
    async def test_not_vault_owned_keeps_kiro_cli_whoami(self):
        whoami = AsyncMock(return_value={"email": "cli@example.com"})
        snapshot = AsyncMock()
        with (
            patch.object(sessions_mod, "_vault_owns_usage", AsyncMock(return_value=False)),
            patch.object(sessions_mod, "vault_identity", snapshot),
            patch.object(
                sessions_mod, "_resolve_kiro_bin_for_spawn", AsyncMock(return_value="/bin/kiro-cli")
            ),
            patch.object(sessions_mod, "_fetch_whoami_or_none", whoami),
        ):
            assert await sessions_mod.fetch_local_identity() == {"email": "cli@example.com"}
        whoami.assert_awaited_once_with("/bin/kiro-cli")
        snapshot.assert_not_called()


def _request(method="GET", path="/api/sessions/usage"):
    from aiohttp import web
    from aiohttp.test_utils import make_mocked_request

    app = web.Application()
    app["state"] = SimpleNamespace(_background_tasks=set())
    return make_mocked_request(method, path, app=app)


class TestUsageGateBypass:
    @pytest.mark.asyncio
    async def test_vault_owned_skips_kiro_readiness_gate(self):
        gate = AsyncMock(return_value="BLOCKED")
        sessions_mod._usage_cache_ts = 10**12  # fresh: no background refresh
        sessions_mod._usage_cache = {"credits_plan": 5.0}
        with (
            patch.object(sessions_mod, "_vault_owns_usage", AsyncMock(return_value=True)),
            patch.object(sessions_mod, "reject_if_kiro_unverified", gate),
        ):
            resp = await sessions_mod.api_sessions_usage(_request())
        gate.assert_not_called()
        assert resp.status == 200

    @pytest.mark.asyncio
    async def test_fresh_reading_for_another_identity_is_never_served(self):
        # Account A's reading is cached; the Crew sign-in switches to B inside
        # the refresh interval. The GET must not hand A's credits to B.
        sessions_mod._usage_cache_ts = 10**12  # fresh: the timer would not refresh
        sessions_mod._usage_cache = {"credits_plan": 5.0, "credits_used": 1.0}
        sessions_mod._usage_cache_vault_fp = _FP_A
        fetch = AsyncMock(return_value=None)
        with (
            patch.object(sessions_mod, "_vault_owns_usage", AsyncMock(return_value=True)),
            patch("kiro_crew.auth.bridge.vault_identity_fingerprint", return_value=_FP_B),
            patch.object(sessions_mod, "_fetch_usage_bg", fetch),
        ):
            resp = await sessions_mod.api_sessions_usage(_request())
            await asyncio.sleep(0)
        assert json.loads(resp.body) == {"usage": {}, "usage_pause": _PAUSE_OFF}
        fetch.assert_awaited_once_with(vault_owned=True)

    @pytest.mark.asyncio
    async def test_a_sign_in_change_drops_the_old_accounts_usage_hold(self):
        # A's spent window held background passes; B signed in between refreshes.
        from kiro_crew import usage_limit_pause

        usage_limit_pause.note_hold(10**12)
        sessions_mod._usage_cache_ts = 10**12
        sessions_mod._usage_cache = {"credits_plan": 5.0, "credits_used": 1.0}
        sessions_mod._usage_cache_vault_fp = _FP_A
        with (
            patch.object(sessions_mod, "_vault_owns_usage", AsyncMock(return_value=True)),
            patch("kiro_crew.auth.bridge.vault_identity_fingerprint", return_value=_FP_B),
            patch.object(sessions_mod, "_fetch_usage_bg", AsyncMock(return_value=None)),
        ):
            await sessions_mod.api_sessions_usage(_request())
        assert usage_limit_pause.hold_until() is None

    def test_publishing_another_accounts_reading_drops_the_old_hold(self):
        # A Refresh after the switch publishes B's reading with no foreign GET first.
        from kiro_crew import usage_limit_pause

        reading = {"credits_plan": 5.0, "credits_used": 1.0}
        sessions_mod._publish_usage(dict(reading), vault_fp=_FP_A)
        usage_limit_pause.note_hold(10**12)
        sessions_mod._publish_usage(dict(reading), vault_fp=_FP_A)
        assert usage_limit_pause.hold_until() == 10**12  # the same account keeps it
        sessions_mod._publish_usage(dict(reading), vault_fp=_FP_B)
        assert usage_limit_pause.hold_until() is None

    @pytest.mark.parametrize("reason", ["plan_without_limit", "api_key", None])
    def test_another_account_with_no_reading_drops_the_old_hold(self, monkeypatch, reason):
        # B has no balance to show: its marker still ends A's hold. Only an answer wakes A's work.
        from kiro_crew import usage_limit_pause

        monkeypatch.setattr("kiro_crew.taskq.dependency._current", coordinator := MagicMock())
        reading = {"credits_plan": 5.0, "credits_used": 1.0}
        spent = [{"name": "w", "percent": 100.0, "resets_at": 10**12}]
        sessions_mod._publish_usage({**reading, "windows": spent}, vault_fp=_FP_A)
        usage_limit_pause.note_hold(10**12, from_usage=True)
        sessions_mod._cache_vault_failure(_FP_A, reason)
        assert usage_limit_pause.hold_until() == 10**12  # the same account keeps it
        sessions_mod._cache_vault_failure(_FP_B, reason)
        assert usage_limit_pause.hold_until() is None
        assert coordinator.recovered.called is (reason == "plan_without_limit")
        sessions_mod._publish_usage(reading, vault_fp=_FP_B)
        coordinator.recovered.assert_called_once_with(usage_limit_pause.SCOPE)

    @pytest.mark.parametrize("back_to, held", [(_FP_A, True), (_FP_B, False)])
    def test_a_signed_out_marker_between_two_accounts_hides_no_change(self, back_to, held):
        from kiro_crew import usage_limit_pause

        reading = {"credits_plan": 5.0, "credits_used": 1.0}
        sessions_mod._publish_usage(dict(reading), vault_fp=_FP_A)
        usage_limit_pause.note_hold(10**12)
        sessions_mod._cache_vault_failure("", "signin_required")
        sessions_mod._publish_usage(dict(reading), vault_fp=back_to)
        assert (usage_limit_pause.hold_until() is not None) is held

    @pytest.mark.asyncio
    async def test_sign_in_change_during_a_refresh_is_refreshed_by_the_next_poll(self):
        # The refresh read A, then the sign-in to B landed. The next poll must
        # show B loading and fetch B now, not serve "no reading" for ten minutes.
        await _run(_vault(fps=(_FP_A, _FP_B)))
        request = _request()
        fetch = AsyncMock(return_value=None)
        with (
            patch.object(sessions_mod, "_vault_owns_usage", AsyncMock(return_value=True)),
            patch.object(sessions_mod, "_fetch_usage_bg", fetch),
        ):
            resp = await sessions_mod.api_sessions_usage(request)
            await await_until(
                asyncio.gather(*request.app["state"]._background_tasks), what="usage refresh"
            )
        assert json.loads(resp.body) == {"usage": {}, "usage_pause": _PAUSE_OFF}
        fetch.assert_awaited_once_with(vault_owned=True)

    @pytest.mark.asyncio
    async def test_a_no_limit_marker_for_another_identity_is_never_served(self):
        # A's plan has no limit; the Crew sign-in switches to B inside the
        # refresh interval. The GET must not tell B that its plan has none: it
        # serves B as loading, like any other reading of another identity.
        sessions_mod._usage_cache_ts = 10**12  # fresh: the timer would not refresh
        sessions_mod._usage_cache = {"available": False, "reason": "plan_without_limit"}
        sessions_mod._usage_cache_vault_fp = _FP_A
        fetch = AsyncMock(return_value=None)
        with (
            patch.object(sessions_mod, "_vault_owns_usage", AsyncMock(return_value=True)),
            patch("kiro_crew.auth.bridge.vault_identity_fingerprint", return_value=_FP_B),
            patch.object(sessions_mod, "_fetch_usage_bg", fetch),
        ):
            resp = await sessions_mod.api_sessions_usage(_request())
            await asyncio.sleep(0)
        assert json.loads(resp.body) == {"usage": {}, "usage_pause": _PAUSE_OFF}
        fetch.assert_awaited_once_with(vault_owned=True)

    @pytest.mark.asyncio
    async def test_get_judges_the_snapshot_it_serves_not_the_live_cache(self):
        # A's reading is cached when the GET starts. During the GET's awaited
        # fingerprint read, B's refresh publishes B's reading (and fingerprint).
        # A check against the live globals would pass (B == B) while the handler
        # still holds A's payload; the snapshot check sees A's fingerprint
        # against the current B and refuses to serve it.
        sessions_mod._usage_cache_ts = 10**12
        sessions_mod._usage_cache = {"credits_plan": 5.0, "credits_used": 1.0}
        sessions_mod._usage_cache_vault_fp = _FP_A
        b_reading = {"credits_plan": 7.0, "credits_used": 2.0}

        def fingerprint_while_b_publishes():
            sessions_mod._publish_usage(dict(b_reading), vault_fp=_FP_B)
            return _FP_B

        fetch = AsyncMock(return_value=None)
        with (
            patch.object(sessions_mod, "_vault_owns_usage", AsyncMock(return_value=True)),
            patch(
                "kiro_crew.auth.bridge.vault_identity_fingerprint",
                fingerprint_while_b_publishes,
            ),
            patch.object(sessions_mod, "_fetch_usage_bg", fetch),
        ):
            resp = await sessions_mod.api_sessions_usage(_request())
            await asyncio.sleep(0)
        assert json.loads(resp.body) == {"usage": {}, "usage_pause": _PAUSE_OFF}
        # B's freshly published reading is left in place for the next poll.
        assert sessions_mod._usage_cache == b_reading
        assert sessions_mod._usage_cache_vault_fp == _FP_B

    @pytest.mark.asyncio
    async def test_kiro_cli_reading_is_foreign_to_a_signed_out_bundle_vault(self):
        # The kiro-cli path published a reading (no vault fingerprint); the user
        # then turns the bundle route on while the vault is empty. Both
        # fingerprints are "", and equality would keep kiro-cli's account's
        # balance on screen as the bundle route's for a whole refresh interval.
        sessions_mod._usage_cache_ts = 10**12  # fresh: the timer would not refresh
        sessions_mod._usage_cache = {"credits_plan": 5.0, "credits_used": 1.0}
        sessions_mod._usage_cache_vault_fp = ""
        fetch = AsyncMock(return_value=None)
        fingerprint = MagicMock(return_value="")
        with (
            patch.object(sessions_mod, "_vault_owns_usage", AsyncMock(return_value=True)),
            patch("kiro_crew.auth.bridge.vault_identity_fingerprint", fingerprint),
            patch.object(sessions_mod, "_fetch_usage_bg", fetch),
        ):
            resp = await sessions_mod.api_sessions_usage(_request())
            await asyncio.sleep(0)
        assert json.loads(resp.body) == {"usage": {}, "usage_pause": _PAUSE_OFF}
        fetch.assert_awaited_once_with(vault_owned=True)
        # Decided from the payload's own provenance, with no vault read needed.
        fingerprint.assert_not_called()

    @pytest.mark.asyncio
    async def test_vault_reading_is_never_served_once_vault_stops_owning(self):
        # The vault published account A's reading; the user then signs out of
        # Crew (or leaves KAS). The kiro-cli path must not serve A's credits.
        sessions_mod._usage_cache_ts = 10**12  # fresh: the timer would not refresh
        sessions_mod._usage_cache = {"credits_plan": 5.0, "credits_used": 1.0}
        sessions_mod._usage_cache_vault_fp = _FP_A
        gate = AsyncMock(return_value=None)
        fetch = AsyncMock(return_value=None)
        with (
            patch.object(sessions_mod, "_vault_owns_usage", AsyncMock(return_value=False)),
            patch.object(sessions_mod, "reject_if_kiro_unverified", gate),
            patch.object(sessions_mod, "_fetch_usage_bg", fetch),
        ):
            resp = await sessions_mod.api_sessions_usage(_request())
            await asyncio.sleep(0)
        gate.assert_awaited_once()
        assert json.loads(resp.body) == {"usage": {}, "usage_pause": _PAUSE_OFF}
        fetch.assert_awaited_once_with(vault_owned=False)
        # Dropped, so the kiro-cli path can never preserve it as its own.
        assert sessions_mod._usage_cache == {}
        assert sessions_mod._usage_cache_vault_fp == ""

    @pytest.mark.asyncio
    async def test_kiro_cli_reading_is_served_when_vault_does_not_own(self):
        sessions_mod._usage_cache_ts = 10**12
        sessions_mod._usage_cache = {"credits_plan": 5.0}
        fetch = AsyncMock(return_value=None)
        with (
            patch.object(sessions_mod, "_vault_owns_usage", AsyncMock(return_value=False)),
            patch.object(sessions_mod, "reject_if_kiro_unverified", AsyncMock(return_value=None)),
            patch.object(sessions_mod, "_fetch_usage_bg", fetch),
        ):
            resp = await sessions_mod.api_sessions_usage(_request())
        assert json.loads(resp.body) == {
            "usage": {"credits_plan": 5.0},
            "usage_pause": _PAUSE_OFF,
        }
        fetch.assert_not_called()

    @pytest.mark.asyncio
    async def test_fresh_reading_for_same_identity_is_served(self):
        sessions_mod._usage_cache_ts = 10**12
        sessions_mod._usage_cache = {"credits_plan": 5.0}
        sessions_mod._usage_cache_vault_fp = _FP_A
        fetch = AsyncMock(return_value=None)
        with (
            patch.object(sessions_mod, "_vault_owns_usage", AsyncMock(return_value=True)),
            patch("kiro_crew.auth.bridge.vault_identity_fingerprint", return_value=_FP_A),
            patch.object(sessions_mod, "_fetch_usage_bg", fetch),
        ):
            resp = await sessions_mod.api_sessions_usage(_request())
        assert json.loads(resp.body) == {
            "usage": {"credits_plan": 5.0},
            "usage_pause": _PAUSE_OFF,
        }
        fetch.assert_not_called()

    @pytest.mark.asyncio
    async def test_not_vault_owned_keeps_gate(self):
        blocked = MagicMock()
        gate = AsyncMock(return_value=blocked)
        with (
            patch.object(sessions_mod, "_vault_owns_usage", AsyncMock(return_value=False)),
            patch.object(sessions_mod, "reject_if_kiro_unverified", gate),
        ):
            resp = await sessions_mod.api_sessions_usage(_request())
        assert resp is blocked

    @pytest.mark.asyncio
    async def test_refresh_route_carries_vault_verdict_into_refresh(self):
        fetch = AsyncMock(return_value=None)
        gate = AsyncMock(return_value="BLOCKED")
        with (
            patch.object(sessions_mod, "_vault_owns_usage", AsyncMock(return_value=True)),
            patch.object(sessions_mod, "reject_if_kiro_unverified", gate),
            patch.object(sessions_mod, "_fetch_usage_bg", fetch),
        ):
            await sessions_mod.api_sessions_usage_refresh(
                _request("POST", "/api/sessions/usage/refresh")
            )
        gate.assert_not_called()
        fetch.assert_awaited_once_with(vault_owned=True)


def _stamps(*values):
    """Patch the vault write stamp to return ``values`` in order (last one repeats)."""
    seq = list(values)

    def stamp():
        return seq.pop(0) if len(seq) > 1 else seq[0]

    return patch.object(sessions_mod, "_vault_write_stamp", AsyncMock(side_effect=stamp))


class TestSigninMarkerAfterResignIn:
    """A "sign in again" marker must not outlive a sign-in by a whole interval."""

    async def _poll(self):
        fetch = AsyncMock(return_value=None)
        with (
            patch.object(sessions_mod, "_vault_owns_usage", AsyncMock(return_value=True)),
            patch.object(sessions_mod, "_fetch_usage_bg", fetch),
        ):
            resp = await sessions_mod.api_sessions_usage(_request())
            await asyncio.sleep(0)
        return resp, fetch

    @pytest.mark.asyncio
    async def test_failed_refresh_records_the_stamp_taken_before_it(self):
        current = AsyncMock(side_effect=sessions_mod_not_authenticated())
        with _stamps("s1", "s2"):
            await _run(_vault(current=current))
        assert sessions_mod._usage_cache == {"available": False, "reason": "signin_required"}
        marker = sessions_mod._vault_signin_marker
        assert marker is not None and marker[0] is sessions_mod._usage_cache
        assert marker[1] == "s1"

    @pytest.mark.asyncio
    async def test_marker_refreshes_at_once_after_the_vault_is_rewritten(self):
        current = AsyncMock(side_effect=sessions_mod_not_authenticated())
        with _stamps("s1"):
            await _run(_vault(current=current))
        sessions_mod._usage_cache_ts = 10**12  # fresh: the timer would not refresh
        with _stamps("s2"):  # the user signed in again: the vault was rewritten
            resp, fetch = await self._poll()
        # Served as loading until the refresh replaces the marker.
        assert json.loads(resp.body)["usage"] == {}
        fetch.assert_awaited_once_with(vault_owned=True)

    @pytest.mark.asyncio
    async def test_sso_sign_out_then_google_sign_in_serves_loading(self):
        # Signed out of company SSO: the refresh caches "sign in again".
        current = AsyncMock(side_effect=sessions_mod_not_authenticated())
        with _stamps("s1"):
            await _run(_vault(current=current))
        sessions_mod._usage_cache_ts = 10**12
        with _stamps("s1"):
            resp, _fetch_ = await self._poll()
        assert json.loads(resp.body)["usage"]["reason"] == "signin_required"
        # Signed in with Google: the next poll must not say the sign-in lapsed.
        with _stamps("s2"):
            resp, fetch = await self._poll()
        assert json.loads(resp.body)["usage"] == {}
        fetch.assert_awaited_once_with(vault_owned=True)

    @pytest.mark.asyncio
    async def test_unchanged_vault_does_not_refresh_on_every_poll(self):
        current = AsyncMock(side_effect=sessions_mod_not_authenticated())
        with _stamps("s1"):
            await _run(_vault(current=current))
        sessions_mod._usage_cache_ts = 10**12
        with _stamps("s1"):
            _resp_, fetch = await self._poll()
        fetch.assert_not_called()

    @pytest.mark.asyncio
    async def test_the_keys_marker_refreshes_on_a_vault_write_only(self, monkeypatch):
        # A sign-in wins over the key: the pill must not keep naming the key.
        monkeypatch.setattr(sessions_mod.engine_sign_in, "engine_sign_in", _keyed)
        with _stamps("s1"):
            await _run(_vault(fps=("",)))
        sessions_mod._usage_cache_ts = 10**12
        with _stamps("s1"):
            _resp_, fetch = await self._poll()
        fetch.assert_not_called()
        with _stamps("s2"):
            resp, fetch = await self._poll()
        assert json.loads(resp.body)["usage"] == {}
        fetch.assert_awaited_once_with(vault_owned=True)

    @pytest.mark.asyncio
    async def test_kiro_cli_marker_refreshes_once_the_vault_owns_usage(self):
        # kiro-cli's "sign in again" says nothing about Crew's own sign-in.
        sessions_mod._usage_cache = {"available": False, "reason": "signin_required"}
        sessions_mod._usage_cache_ts = 10**12
        stamp = AsyncMock(return_value="s1")
        with patch.object(sessions_mod, "_vault_write_stamp", stamp):
            _resp_, fetch = await self._poll()
        fetch.assert_awaited_once_with(vault_owned=True)
        stamp.assert_not_called()

    @pytest.mark.asyncio
    async def test_other_markers_never_read_the_stamp(self):
        sessions_mod._usage_cache = {"available": False}
        sessions_mod._usage_cache_ts = 10**12
        stamp = AsyncMock(return_value="s1")
        with patch.object(sessions_mod, "_vault_write_stamp", stamp):
            _resp_, fetch = await self._poll()
        fetch.assert_not_called()
        stamp.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_later_publish_drops_the_marker(self):
        current = AsyncMock(side_effect=sessions_mod_not_authenticated())
        with _stamps("s1"):
            await _run(_vault(current=current))
        sessions_mod._publish_usage({"credits_plan": 5.0}, vault_fp=_FP_A)
        assert sessions_mod._vault_signin_marker is None


def sessions_mod_not_authenticated():
    from kiro_crew.auth.provider import NotAuthenticated

    return NotAuthenticated("signed out")


class TestTokenStoreWriteStamp:
    def test_absent_vault(self, tmp_path):
        from kiro_crew.auth.store import TokenStore

        assert TokenStore(tmp_path).write_stamp() == "absent"

    def test_changes_when_the_vault_is_rewritten(self, tmp_path):
        from kiro_crew.auth.store import TokenStore

        store = TokenStore(tmp_path)
        store._vault.set_sync("social", "one")
        first = store.write_stamp()
        assert first not in ("", "absent")
        assert store.write_stamp() == first
        store._vault.set_sync("social", "two")
        assert store.write_stamp() != first


def _resp(status, body):
    r = MagicMock()
    r.status_code = status
    r.json.return_value = body
    return r


_CREDIT_BODY = {
    "usageBreakdownList": [{"resourceType": "CREDIT", "currentUsage": 42.0, "usageLimit": 1000.0}],
}


class TestFetchWithCredential:
    @pytest.fixture(autouse=True)
    def _clear_caches(self):
        api._PROFILE_ARN_CACHE.clear()
        api._PROFILE_NAME_CACHE.clear()

    def test_uses_stored_arn_and_maps_response(self):
        arn = "arn:aws:codewhisperer:us-east-1:1:profile/p"
        posted = []

        def fake_post(token, target, payload, *, endpoint=None, token_type=""):
            posted.append((target, payload))
            if target == api._TARGET_LIST_PROFILES:
                return _resp(200, {"profiles": [{"arn": arn, "profileName": "Team"}]})
            return _resp(200, _CREDIT_BODY)

        with patch.object(api, "_post", fake_post):
            result = api.fetch_usage_limits_with_credential("FAKE-tok", arn)
        assert result.auth_state == api.AUTH_OK
        assert result.usage["credits_plan"] == 1000.0
        assert result.usage["_profile_arn"] == arn
        assert result.usage["account"] == "Team"
        assert posted[-1] == (
            api._TARGET_GET_USAGE,
            {"origin": "AI_EDITOR", "profileArn": arn, "isEmailRequired": True},
        )

    def test_vault_reading_carries_the_account_email(self):
        # The vault stores no e-mail, so the vault credential asks GetUsageLimits
        # for it the way kiro-cli does; the modal shows it as kiro-cli's whoami does.
        body = {**_CREDIT_BODY, "userInfo": {"userId": "u-1", "email": "user@example.com"}}
        with patch.object(api, "_post", lambda *a, **k: _resp(200, body)):
            result = api.fetch_usage_limits_with_credential(
                "FAKE-tok", "arn:aws:codewhisperer:us-east-1:1:profile/p"
            )
        assert result.usage["email"] == "user@example.com"

    def test_vault_reading_carries_the_user_id(self):
        # The id the account panel offers to copy, as the Kiro IDE does.
        uid = "d-9067925563.04b8f448-3001-708a-1831-96bcd0844c50"
        body = {**_CREDIT_BODY, "userInfo": {"userId": uid, "email": "user@example.com"}}
        with patch.object(api, "_post", lambda *a, **k: _resp(200, body)):
            result = api.fetch_usage_limits_with_credential(
                "FAKE-tok", "arn:aws:codewhisperer:us-east-1:1:profile/p"
            )
        assert result.usage["user_id"] == uid

    @pytest.mark.parametrize(
        "user_info",
        [None, {"userId": ""}, {"userId": 42}, {"userId": "a b"}, {"userId": "x" * 129}, "nope"],
    )
    def test_unusable_user_id_is_left_out(self, user_info):
        body = dict(_CREDIT_BODY)
        if user_info is not None:
            body["userInfo"] = user_info
        with patch.object(api, "_post", lambda *a, **k: _resp(200, body)):
            result = api.fetch_usage_limits_with_credential(
                "FAKE-tok", "arn:aws:codewhisperer:us-east-1:1:profile/p"
            )
        assert result.usage["credits_plan"] == 1000.0
        assert "user_id" not in result.usage

    @pytest.mark.parametrize(
        "user_info",
        [
            None,
            {"userId": "u-1"},
            {"email": ""},
            {"email": 42},
            {"email": "no-at-sign"},
            {"email": "a b@example.com"},
            {"email": "x" * 250 + "@example.com"},
            "not-a-dict",
        ],
    )
    def test_unusable_email_is_left_out(self, user_info):
        body = dict(_CREDIT_BODY)
        if user_info is not None:
            body["userInfo"] = user_info
        with patch.object(api, "_post", lambda *a, **k: _resp(200, body)):
            result = api.fetch_usage_limits_with_credential(
                "FAKE-tok", "arn:aws:codewhisperer:us-east-1:1:profile/p"
            )
        assert result.usage["credits_plan"] == 1000.0
        assert "email" not in result.usage

    def test_discovered_candidates_do_not_ask_for_email(self):
        # The kiro-cli path names the account from whoami; its request is unchanged.
        posted = []

        def fake_post(token, target, payload, *, endpoint=None, token_type=""):
            posted.append(payload)
            return _resp(200, {**_CREDIT_BODY, "userInfo": {"email": "user@example.com"}})

        with patch.object(api, "_post", fake_post):
            attempt = api._get_usage("FAKE-tok", None, name_anchor=None, endpoint="e")
        assert posted == [{"origin": "AI_EDITOR", "profileArn": api._BUILDER_ID_PROFILE_ARN}]
        assert "email" not in attempt.result.usage

    def test_service_refusing_the_email_flag_still_yields_the_reading(self):
        # Builder ID (no ARN). If the service answers 400 to isEmailRequired, the
        # reading must not be lost: one retry without the flag, no e-mail shown.
        posted = []

        def fake_post(token, target, payload, *, endpoint=None, token_type=""):
            if target == api._TARGET_LIST_PROFILES:
                return _resp(200, {"profiles": []})
            posted.append(payload)
            if payload.get("isEmailRequired"):
                return _resp(400, {"__type": "ValidationException"})
            return _resp(200, _CREDIT_BODY)

        with patch.object(api, "_post", fake_post):
            result = api.fetch_usage_limits_with_credential("FAKE-tok", None)
        assert result.auth_state == api.AUTH_OK
        assert result.usage["credits_plan"] == 1000.0
        assert "email" not in result.usage
        builder = api._BUILDER_ID_PROFILE_ARN
        assert posted == [
            {"origin": "AI_EDITOR", "profileArn": builder, "isEmailRequired": True},
            {"origin": "AI_EDITOR", "profileArn": builder},
        ]

    @pytest.mark.parametrize(
        "kind",
        [
            "example.controlplane#AccessDeniedException",
            "example.controlplane#UnauthorizedException",
            "AccessDeniedException",
        ],
    )
    def test_a_400_refusing_the_token_is_auth_rejected_and_not_retried(self, kind):
        # The control plane answers a dead token with a 400 AccessDeniedException
        # where the CodeWhisperer runtime host answers 401. That is a sign-in to renew, and
        # asking again without isEmailRequired would only resend the dead token.
        posted = []

        def fake_post(token, target, payload, *, endpoint=None, token_type=""):
            if target == api._TARGET_GET_USAGE:
                posted.append(payload)
            return _resp(400, {"__type": kind, "message": "Invalid token"})

        with patch.object(api, "_post", fake_post):
            result = api.fetch_usage_limits_with_credential("FAKE-tok", None)
        assert result == api.UsageResult(None, api.AUTH_REJECTED)
        assert len(posted) == 1

    def test_a_400_validation_error_is_not_auth_rejected(self):
        # A malformed request is not a dead sign-in: no "sign in again".
        def fake_post(token, target, payload, *, endpoint=None, token_type=""):
            return _resp(
                400,
                {
                    "__type": "example.controlplane#ValidationException",
                    "message": "Invalid profileArn.",
                },
            )

        with patch.object(api, "_post", fake_post):
            result = api.fetch_usage_limits_with_credential("FAKE-tok", None)
        assert result == api.UsageResult(None, api.AUTH_OTHER)

    def test_no_listed_profile_reads_with_the_builder_id_profile(self):
        # The control plane refuses a read that names no profile, so a Builder ID
        # credential (no stored ARN, none listed) must send the fixed Builder ID
        # profile kiro-cli sends; the reading itself still reports no profile.
        posted = []

        def fake_post(token, target, payload, *, endpoint=None, token_type=""):
            if target == api._TARGET_LIST_PROFILES:
                return _resp(200, {"profiles": []})
            posted.append((payload, endpoint))
            return _resp(200, _CREDIT_BODY)

        with patch.object(api, "_post", fake_post):
            result = api.fetch_usage_limits_with_credential("FAKE-tok", None)
        assert result.auth_state == api.AUTH_OK
        assert result.usage["_profile_arn"] is None
        assert posted == [
            (
                {
                    "origin": "AI_EDITOR",
                    "profileArn": api._BUILDER_ID_PROFILE_ARN,
                    "isEmailRequired": True,
                },
                api._USAGE_ENDPOINTS["us-east-1"],
            )
        ]

    @pytest.mark.parametrize("status", [401, 403, 500])
    def test_other_failures_are_not_retried_without_the_flag(self, status):
        posted = []

        def fake_post(token, target, payload, *, endpoint=None, token_type=""):
            if target == api._TARGET_LIST_PROFILES:
                return _resp(200, {"profiles": []})
            posted.append(payload)
            return _resp(status, {})

        with patch.object(api, "_post", fake_post):
            result = api.fetch_usage_limits_with_credential("FAKE-tok", None)
        assert result.usage is None
        assert len(posted) == 1
        assert result.auth_state == (api.AUTH_REJECTED if status == 401 else api.AUTH_OTHER)

    def test_no_stored_arn_uses_listed_profile_and_its_region(self):
        region = next(r for r in api._USAGE_ENDPOINTS if r != api._DEFAULT_USAGE_REGION)
        arn = f"arn:aws:codewhisperer:{region}:1:profile/q"

        def fake_post(token, target, payload, *, endpoint=None, token_type=""):
            if target == api._TARGET_LIST_PROFILES:
                return _resp(200, {"profiles": [{"arn": arn}]})
            assert payload["profileArn"] == arn
            assert endpoint == api._USAGE_ENDPOINTS[region]
            return _resp(200, _CREDIT_BODY)

        with patch.object(api, "_post", fake_post):
            result = api.fetch_usage_limits_with_credential("FAKE-tok", None)
        assert result.usage["_profile_arn"] == arn

    def test_401_is_auth_rejected(self):
        with patch.object(api, "_post", lambda *a, **k: _resp(401, {})):
            result = api.fetch_usage_limits_with_credential("FAKE-tok", None)
        assert result == api.UsageResult(None, api.AUTH_REJECTED)

    def test_transport_error_is_other_and_never_raises(self):
        def boom(*a, **k):
            raise api._RequestError("dns")

        with patch.object(api, "_post", boom):
            result = api.fetch_usage_limits_with_credential("FAKE-tok", None)
        assert result == api.UsageResult(None, api.AUTH_OTHER)

    def test_empty_token_is_no_credential(self):
        assert api.fetch_usage_limits_with_credential("", None).auth_state == api.AUTH_NO_CREDENTIAL


class TestVaultExternalIdpTokenType:
    """An External IdP vault sign-in reads usage with ``TokenType: EXTERNAL_IDP``."""

    @pytest.fixture(autouse=True)
    def _clear_caches(self):
        api._PROFILE_ARN_CACHE.clear()
        api._PROFILE_NAME_CACHE.clear()

    def test_token_type_rides_both_calls(self):
        sent = []

        def fake_post(token, target, payload, *, endpoint=None, token_type=""):
            sent.append((target, token_type))
            if target == api._TARGET_LIST_PROFILES:
                return _resp(200, {"profiles": [{"arn": "arn:x"}]})
            return _resp(200, _CREDIT_BODY)

        with patch.object(api, "_post", fake_post):
            result = api.fetch_usage_limits_with_credential(
                "FAKE-tok", None, token_type=api.TOKEN_TYPE_EXTERNAL_IDP
            )
        assert result.auth_state == api.AUTH_OK
        assert {t for t, _ in sent} == {api._TARGET_LIST_PROFILES, api._TARGET_GET_USAGE}
        assert all(tt == "EXTERNAL_IDP" for _, tt in sent)

    @pytest.mark.parametrize(
        "auth_method, token_type", [("external_idp", "EXTERNAL_IDP"), (None, "")]
    )
    @pytest.mark.asyncio
    async def test_vault_refresh_passes_the_credential_token_type(self, auth_method, token_type):
        patches = _vault(current=AsyncMock(return_value=_cred(auth_method=auth_method)))
        fetch = MagicMock(return_value=api.UsageResult(dict(_USAGE), api.AUTH_OK))
        patches[-1] = patch.object(
            sessions_mod.kiro_usage_api, "fetch_usage_limits_with_credential", fetch
        )
        await _run(patches)
        fetch.assert_called_once()
        assert fetch.call_args.kwargs["token_type"] == token_type
