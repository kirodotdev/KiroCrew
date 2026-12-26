"""Tests for Crew-owned KAS auth: the vault probe and the callback answer.

Both driven against a real :class:`TokenStore` rooted in a temp data home: the
spawn-time vault probe (``kiro_crew.auth.bridge.vault_holds_identity``, plus the
runtime's off-loop wrapper in :mod:`kiro_crew.acp.kas_host_auth`) and the
callback answer (``answer_get_access_token``). The provider's own resolve/refresh
behavior is covered in ``test_kas_auth_flows.py``; here the network is never
touched — a stored token that is still far from expiry is returned without a
refresh, and the failure mapping is exercised by construction.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

from kiro_crew.acp.kas_host_auth import (
    HostAuthCallbackError,
    answer_get_access_token,
    vault_holds_identity_off_loop,
)
from kiro_crew.auth.bridge import (
    describe_vault_identity,
    vault_holds_identity,
    vault_identity_fingerprint,
)
from kiro_crew.auth.store import KasToken, TokenStore, TokenStoreError


def _token(identity: str = "social", *, expires_in: int = 3600, **overrides) -> KasToken:
    kwargs = dict(
        access_token="at-value",
        expires_at=datetime.now(timezone.utc) + timedelta(seconds=expires_in),
        provider="Google",
        identity=identity,
        refresh_token="rt-value",
        profile_arn="arn:aws:codewhisperer:us-east-1:1:profile/x",
    )
    kwargs.update(overrides)
    return KasToken(**kwargs)


@pytest.fixture
def data_home(tmp_path):
    """Point the seam's vault root (``bridge.data_home``) at a temp directory."""
    home = tmp_path / "data-home"
    home.mkdir()
    with patch("kiro_crew.auth.bridge.data_home", return_value=home):
        yield home


class TestVaultProbe:
    def test_empty_vault_is_no_identity(self, data_home):
        assert vault_holds_identity() is False

    def test_stored_identity_is_detected(self, data_home):
        TokenStore(data_home).save(_token())
        assert vault_holds_identity() is True

    def test_expired_but_refreshable_identity_still_counts(self, data_home):
        """The probe asks "is anyone signed in", not "is the token live": an
        expired access token with a refresh token is exactly what the provider
        refreshes on the first callback, so the spawn must be Crew-owned."""
        TokenStore(data_home).save(_token(expires_in=-60))
        assert vault_holds_identity() is True

    def test_a_lapsed_identity_is_not_signed_in_and_never_falls_back(self, data_home, caplog):
        """A stored entry is the sign-in even when it cannot answer a callback:
        the spawn stays Crew-owned, so it reports "not signed in" instead of
        running as kiro-cli's account. The WARNING says how to sign in again and
        that removing the entry hands over to kiro-cli; it never shows the token."""
        TokenStore(data_home).save(_token(expires_in=-60, refresh_token=None))
        assert vault_holds_identity() is True
        assert "kas login --provider idc" in caplog.text
        assert "kas logout" in caplog.text and "kiro-cli's sign-in" in caplog.text
        assert "at-value" not in caplog.text

    def test_warn_false_keeps_the_verdict_and_logs_at_debug(self, data_home, caplog):
        """A timer-driven caller asks the same question without repeating the
        spawn-time WARNING: same verdicts, diagnostics at DEBUG."""
        TokenStore(data_home).save(_token(expires_in=-60, refresh_token=None))
        with caplog.at_level("DEBUG", logger="kiro_crew.auth.bridge"):
            assert vault_holds_identity(warn=False) is True
            with patch(
                "kiro_crew.auth.store.TokenStore.resolve",
                side_effect=TokenStoreError("refusing linked token-store directory"),
            ):
                assert vault_holds_identity(warn=False) is True
        bridge_records = [r for r in caplog.records if r.name == "kiro_crew.auth.bridge"]
        assert [r.levelname for r in bridge_records] == ["DEBUG", "DEBUG"]
        assert "at-value" not in caplog.text
        caplog.clear()
        # The default still warns, for the spawn and doctor.
        with caplog.at_level("DEBUG", logger="kiro_crew.auth.bridge"):
            assert vault_holds_identity() is True
        assert [r.levelname for r in caplog.records if r.name == "kiro_crew.auth.bridge"] == [
            "WARNING"
        ]
        TokenStore(data_home).save(_token())
        assert vault_holds_identity(warn=False) is True

    def test_describe_is_token_free_and_names_the_usability_fields(self, data_home):
        assert describe_vault_identity() is None
        TokenStore(data_home).save(_token())
        line = describe_vault_identity()
        assert line is not None
        assert line.startswith("social/Google")
        assert "refresh token present" in line and "usable" in line
        # The EXACT suffix, not just the word: doctor's vault-owned auth row keys
        # its health glyph on endswith("-> usable") (cli_doctor._doctor_agent_auth),
        # so a reword here would silently flip healthy rows to a warning there.
        assert line.endswith("-> usable")
        assert "at-value" not in line and "rt-value" not in line
        TokenStore(data_home).save(_token(expires_in=-60, refresh_token=None))
        line = describe_vault_identity()
        assert line is not None
        assert "access token expired" in line and "NOT usable" in line
        assert not line.endswith("-> usable")

    def test_describe_dates_a_lapsed_client_registration(self, data_home):
        """SSO-OIDC refuses a refresh past the client registration's expiry with a
        bare invalid_client, so doctor names the date and does not call it usable,
        before the refusal and after it; a registration still in date changes nothing."""
        store = TokenStore(data_home)
        tok = _token(identity="builder_id", provider="BuilderId", client_id="c", client_secret="s")
        tok.client_secret_expires_at = int(
            datetime(2026, 1, 31, 12, tzinfo=timezone.utc).timestamp()
        )
        store.save(tok)
        line = describe_vault_identity()
        assert line is not None
        assert "client registration expired on 2026-01-31" in line
        assert line.endswith("-> cannot renew -- sign in again from the dashboard or sign out")
        store.mark_refresh_rejected("builder_id")
        line = describe_vault_identity()
        assert line is not None and "client registration expired on 2026-01-31" in line
        assert line.endswith("-> sign-in expired -- sign in again from the dashboard or sign out")
        tok.client_secret_expires_at = int(
            (datetime.now(timezone.utc) + timedelta(days=30)).timestamp()
        )
        store.save(tok)
        line = describe_vault_identity()
        assert line is not None and line.endswith("-> usable")
        assert "client registration" not in line

    def test_describe_reports_issuer_rejection_without_changing_the_spawn_verdict(self, data_home):
        """A refresh the issuer refused is a diagnosis for the user, not a demotion:
        doctor says so and names the remedy, while the spawn-time predicate still
        chooses the Crew identity (a refresh token is present). Nothing hands the
        spawn back to kiro-cli's login behind the user's back."""
        store = TokenStore(data_home)
        store.save(_token(expires_in=-60))
        store.mark_refresh_rejected("social")
        line = describe_vault_identity()
        assert line is not None
        assert "refresh REJECTED by issuer" in line
        assert "sign-in expired" in line and "sign in again" in line
        # Doctor keys its vault-owned glyph on endswith("-> usable"): this verdict
        # must never carry that suffix, or a rejected sign-in renders green there.
        assert not line.endswith("-> usable")
        assert "at-value" not in line and "rt-value" not in line
        assert vault_holds_identity() is True

    def test_an_unreadable_vault_entry_keeps_the_spawn_crew_owned(self, data_home, caplog):
        """A stored entry that cannot be read is not signed in, never a silent
        switch to kiro-cli's account: the spawn stays Crew-owned and fails there."""
        TokenStore(data_home).save(_token())
        with patch(
            "kiro_crew.auth.store.TokenStore.resolve",
            side_effect=TokenStoreError("refusing linked token-store directory"),
        ):
            assert vault_holds_identity() is True
        assert "Crew-owned" in caplog.text
        assert "kas logout" in caplog.text

    def test_describe_names_a_vault_it_cannot_read(self, data_home):
        """The spawn stays Crew-owned on a vault it cannot read, so the doctor line
        says the vault could not be read instead of printing nothing."""
        TokenStore(data_home).save(_token())
        with patch(
            "kiro_crew.auth.store.TokenStore.resolve",
            side_effect=TokenStoreError("refusing linked token-store directory"),
        ):
            assert vault_holds_identity() is True
            line = describe_vault_identity()
        assert line == "sign-in vault could not be read -> NOT usable -- sign in again or sign out"

    def test_describe_keeps_the_store_records_for_a_vault_it_cannot_read(self, data_home, caplog):
        """The line is added to the store's own records for an unreadable vault, not put
        in their place: the read that logs them still runs first."""
        store = TokenStore(data_home)
        store.save(_token())
        store._vault._store_path.write_bytes(b"not a vault")
        with caplog.at_level("WARNING", logger="kiro_crew.auth.store"):
            line = describe_vault_identity()
        assert line == "sign-in vault could not be read -> NOT usable -- sign in again or sign out"
        assert any(
            r.name == "kiro_crew.auth.store" and "failed to read KAS token" in r.getMessage()
            for r in caplog.records
        )

    def test_only_the_spawn_probe_beside_a_stored_entry_reads_kiro_clis_store(
        self, data_home, monkeypatch
    ):
        """kiro-cli's store cannot change the verdict, and each read of it writes an
        SEL row: a timer probe never reads it, and the spawn-time probe reads it only
        beside a stored entry, for the two-accounts warning."""
        from kiro_crew import lts_sign_in

        reads: list[str] = []

        def _read_store():
            reads.append("read")
            return None

        monkeypatch.setattr(lts_sign_in, "_read_kiro_cli_entry", _read_store)
        assert vault_holds_identity(warn=False) is False
        assert vault_holds_identity() is False
        assert reads == []
        TokenStore(data_home).save(_token())
        assert vault_holds_identity(warn=False) is True
        assert reads == []
        assert vault_holds_identity() is True
        assert reads == ["read"]

    def test_unexpected_error_degrades_to_no_identity(self, data_home):
        with patch("kiro_crew.auth.store.TokenStore.resolve", side_effect=RuntimeError("boom")):
            assert vault_holds_identity() is False

    @pytest.mark.asyncio
    async def test_off_loop_variant_agrees(self, data_home):
        assert await vault_holds_identity_off_loop() is False
        TokenStore(data_home).save(_token())
        assert await vault_holds_identity_off_loop() is True


class TestVaultFingerprint:
    """The vault's contribution to identity-change detection."""

    def test_empty_vault_is_absent(self, data_home):
        assert vault_identity_fingerprint() == ""

    def test_stable_across_refresh_but_not_across_account(self, data_home):
        store = TokenStore(data_home)
        store.save(_token())
        before = vault_identity_fingerprint()
        assert before and "at-value" not in before and "rt-value" not in before
        # A refresh rotates the secrets and the expiry: same account, same digest.
        store.save(_token(access_token="at-2", refresh_token="rt-2", expires_in=7200))
        assert vault_identity_fingerprint() == before
        # A different account (provider / profile) is a different digest.
        store.save(
            _token(provider="Github", profile_arn="arn:aws:codewhisperer:us-east-1:2:profile/y")
        )
        assert vault_identity_fingerprint() != before
        # Sign-out returns to absent.
        store.delete("social")
        assert vault_identity_fingerprint() == ""

    def test_unreadable_vault_is_absent(self, data_home):
        TokenStore(data_home).save(_token())
        with patch("kiro_crew.auth.store.TokenStore.resolve", side_effect=RuntimeError("boom")):
            assert vault_identity_fingerprint() == ""

    @pytest.mark.asyncio
    async def test_a_crew_sign_out_is_an_identity_change_for_the_sweep(self, data_home, tmp_path):
        """What makes an incomplete post-logout retirement retry: the gateway's
        identity fingerprint moves when the vault empties, so the per-turn check
        re-sweeps until the sweep completes -- same path as a kiro-cli logout."""
        from kiro_crew import kiro_prerequisite as kp

        service = kp.KiroPrerequisiteService(
            home=tmp_path / "cli-home", environ={}, platform_name="linux"
        )
        TokenStore(data_home).save(_token())
        changed, live = await service.identity_changed_since_sessions()
        assert changed is True and live != ""  # unset baseline reports changed
        service.note_sessions_reconciled(live)
        changed, _ = await service.identity_changed_since_sessions()
        assert changed is False

        TokenStore(data_home).delete("social")  # Crew sign-out
        changed, live_after = await service.identity_changed_since_sessions()
        assert changed is True
        assert live_after == ""  # no identity anywhere: never reconciled, re-swept each turn


class TestCallbackAnswer:
    @pytest.mark.asyncio
    async def test_renders_the_covenant_shape_without_the_refresh_token(self, data_home):
        TokenStore(data_home).save(_token())
        resp = await answer_get_access_token()
        assert resp["accessToken"] == "at-value"
        assert resp["provider"] == "Google"
        assert resp["profileArn"].startswith("arn:aws:codewhisperer:")
        assert "expiresAt" in resp
        assert "refreshToken" not in resp
        assert "rt-value" not in str(resp)

    @pytest.mark.asyncio
    async def test_no_identity_is_a_token_free_error(self, data_home):
        with pytest.raises(HostAuthCallbackError) as excinfo:
            await answer_get_access_token()
        assert str(excinfo.value) == "not signed in to Kiro Crew"

    @pytest.mark.asyncio
    async def test_an_ambient_api_key_never_answers_for_the_vault(self, data_home, monkeypatch):
        """Vault only: with the vault empty (signed out) and KIRO_API_KEY set in the
        gateway's environment, the callback still refuses -- the key is not the
        identity the operator signed out of, and it is not an OIDC bearer."""
        monkeypatch.setenv("KIRO_API_KEY", "ambient-key")
        with pytest.raises(HostAuthCallbackError) as excinfo:
            await answer_get_access_token()
        assert str(excinfo.value) == "not signed in to Kiro Crew"

    @pytest.mark.asyncio
    async def test_vault_error_is_categorized_not_echoed(self, data_home, caplog):
        with patch(
            "kiro_crew.auth.store.TokenStore.resolve",
            side_effect=TokenStoreError("refusing linked token-store directory: /secret/path"),
        ):
            with pytest.raises(HostAuthCallbackError) as excinfo:
                await answer_get_access_token()
        assert str(excinfo.value) == "sign-in vault error"
        assert "/secret/path" not in str(excinfo.value)
        assert "/secret/path" in caplog.text

    @pytest.mark.asyncio
    async def test_unexpected_failure_exposes_only_its_type(self, data_home, caplog):
        """A refresh endpoint's response body could ride on an exception
        message; neither the engine nor the log gets it."""
        TokenStore(data_home).save(_token())

        class Exploding(Exception):
            pass

        with patch(
            "kiro_crew.auth.bridge.handle_get_access_token",
            side_effect=Exploding("body: at-value rt-value"),
        ):
            with pytest.raises(HostAuthCallbackError) as excinfo:
                await answer_get_access_token()
        assert str(excinfo.value) == "refresh failed"
        assert "rt-value" not in caplog.text
        assert "Exploding" in caplog.text
