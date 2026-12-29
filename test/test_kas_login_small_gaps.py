"""Small Kiro sign-in gaps against kiro-cli: a lapsed client registration,
``whoami`` naming the key, and the social ``provider`` field.

Each test here fails on the code before the change and passes after it. Nothing here
reaches an issuer.
"""

from __future__ import annotations

import argparse
import time
from datetime import datetime, timezone

import pytest

from kiro_crew import cli_kas
from kiro_crew.auth.store import KasToken, TokenStore
from kiro_crew.auth.whoami import resolve_signed_in, whoami_document
from kiro_crew.cloud.login import parse_login_output

_PAST = datetime(2000, 1, 1, tzinfo=timezone.utc)
_FUTURE = datetime(2099, 1, 1, tzinfo=timezone.utc)
_ARN = "arn:aws:kiro:us-east-1:1:profile/p1"


def _parse(*argv: str) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="kirocrew kas")
    cli_kas.add_kas_parser(parser)
    return parser.parse_args(list(argv))


def _sso(*, lapse: int | None, expires_at: datetime = _PAST, identity="builder_id") -> KasToken:
    return KasToken(
        access_token="atk-secret",
        expires_at=expires_at,
        provider="BuilderId" if identity == "builder_id" else "Enterprise",
        identity=identity,
        refresh_token="rtk-secret",
        profile_arn=_ARN,
        region="us-east-1",
        client_id="cid",
        client_secret="csecret",
        client_secret_expires_at=lapse,
    )


def _social(provider="Github") -> KasToken:
    return KasToken(
        access_token="atk-secret",
        expires_at=_FUTURE,
        provider=provider,
        identity="social",
        refresh_token="rtk-social-secret",
        profile_arn=_ARN,
    )


@pytest.fixture
def home_store(tmp_path, monkeypatch) -> TokenStore:
    from kiro_crew.auth import bridge

    store = TokenStore(tmp_path)
    monkeypatch.setattr(bridge, "default_token_store", lambda: store)
    return store


# ── B4: an expired client registration cannot renew ──


class TestLapsedRegistration:
    def test_an_expired_token_on_a_lapsed_registration_is_not_usable(self):
        assert not _sso(lapse=int(time.time()) - 60).is_usable()

    def test_identity_center_lapses_the_same_way(self):
        assert not _sso(lapse=int(time.time()) - 60, identity="identity_center").is_usable()

    def test_a_live_registration_still_renews(self):
        assert _sso(lapse=int(time.time()) + 86400).is_usable()

    def test_an_access_token_still_inside_its_life_stays_usable(self):
        assert _sso(lapse=int(time.time()) - 60, expires_at=_FUTURE).is_usable()

    def test_login_starts_a_new_sign_in_over_a_slot_that_cannot_renew(
        self, home_store, capsys, monkeypatch
    ):
        """``kas login`` starts a sign-in over this slot, not "Already signed in"."""
        home_store.save(_sso(lapse=int(time.time()) - 60))
        assert resolve_signed_in(home_store) is None
        from kiro_crew import cli_kas_login

        started: list[str] = []

        async def _device_login(store, **kwargs):
            started.append(kwargs["replaces"])
            return 0

        monkeypatch.setattr(cli_kas_login, "_run_device_login", _device_login)
        assert cli_kas.kas_cmd(_parse("login")) == 0
        assert not parse_login_output(capsys.readouterr().out).already_logged_in
        assert started == ["builder_id"]


# ── A4: whoami names the key when agent.kas_api_key_first puts it first ──


class TestWhoamiNamesTheKey:
    def test_a_stored_sign_in_behind_the_key_says_the_key_runs(
        self, home_store, capsys, monkeypatch
    ):
        from kiro_crew.agent_sdk import engine_sign_in

        home_store.save(_social("Google"))
        keyed = engine_sign_in.EngineSignIn(engine_sign_in.API_KEY, "key-id")
        monkeypatch.setattr(engine_sign_in, "engine_sign_in", lambda *a, **k: keyed)
        assert cli_kas.kas_cmd(_parse("whoami")) == 0
        out = capsys.readouterr().out
        assert "Signed in to Kiro Crew: SocialGoogle" in out
        assert "New Kiro Agent chats on this host sign in with KIRO_API_KEY" in out

    def test_the_stored_sign_in_alone_names_no_key(self, home_store, capsys, monkeypatch):
        from kiro_crew.agent_sdk import engine_sign_in

        home_store.save(_social("Google"))
        own = engine_sign_in.EngineSignIn(engine_sign_in.LOGIN, "fp")
        monkeypatch.setattr(engine_sign_in, "engine_sign_in", lambda *a, **k: own)
        assert cli_kas.kas_cmd(_parse("whoami")) == 0
        assert "KIRO_API_KEY" not in capsys.readouterr().out


# ── A11: the social label keeps its readers and gains kiro-cli's provider ──


class TestSocialProviderField:
    def test_github_keeps_the_label_and_names_the_provider_as_kiro_cli_does(self):
        assert whoami_document(_social("Github")) == {
            "accountType": "SocialGithub",
            "provider": "GitHub",
        }

    def test_google(self):
        assert whoami_document(_social("Google")) == {
            "accountType": "SocialGoogle",
            "provider": "Google",
        }

    def test_a_non_social_document_has_no_provider(self):
        assert "provider" not in whoami_document(_sso(lapse=None, expires_at=_FUTURE))
