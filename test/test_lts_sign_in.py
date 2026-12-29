"""The LTS build's one sign-in (RFC D4): Crew's own vault sign-in.

The vault is a real ``TokenStore`` in a temporary directory.
"""

from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from kiro_crew import lts_sign_in as sign_in
from kiro_crew.auth.store import KasToken, TokenStore

_ARN = "arn:aws:codewhisperer:us-east-1:123456789012:profile/ABCDEFGHIJKL"
_OTHER_ARN = "arn:aws:codewhisperer:us-east-1:210987654321:profile/ZYXWVUTSRQPO"
#: The real store locator, kept before the floor seam swaps it for a missing path.
_REAL_KIRO_CLI_STORE = sign_in._kiro_cli_store


@pytest.fixture(name="store")
def store_fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TokenStore:
    store = TokenStore(tmp_path / "vault")
    monkeypatch.setattr("kiro_crew.auth.bridge.default_token_store", lambda: store)
    monkeypatch.delenv("KIRO_API_KEY", raising=False)
    return store


@pytest.fixture(name="vault")
def vault_fixture(store: TokenStore):
    def save(
        profile_arn: str | None = _ARN,
        *,
        auth_method: str = "identity_center",
        expires_in: float = 3600,
        refresh_token: str | None = "refresh",
        start_url: str = "",
        region: str | None = None,
    ) -> None:
        store.save(
            KasToken(
                access_token="vault-access",
                expires_at=datetime.now(timezone.utc) + timedelta(seconds=expires_in),
                provider="Enterprise",
                identity=auth_method,
                refresh_token=refresh_token,
                profile_arn=profile_arn,
                auth_method=auth_method,
                token_endpoint="https://idp.example.invalid/token",
                region=region,
                extra={"start_url": start_url} if start_url else {},
            )
        )

    return save


@pytest.fixture(name="kiro_cli")
def kiro_cli_fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Write a kiro-cli store the resolver reads, and return its path."""
    import json
    import sqlite3

    path = tmp_path / "kiro-cli" / "data.sqlite3"
    monkeypatch.setattr(sign_in, "_kiro_cli_store", lambda: path)

    def save(
        profile_arn: str | None = _ARN,
        *,
        expires_in: float = 3600,
        key: str = "kirocli:odic:token",
        token_row: bool = True,
        raw_token: str | None = None,
    ) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            path.unlink()
        con = sqlite3.connect(path)
        con.execute("CREATE TABLE auth_kv (key TEXT PRIMARY KEY, value TEXT)")
        con.execute("CREATE TABLE state (key TEXT PRIMARY KEY, value TEXT)")
        if profile_arn:
            con.execute(
                "INSERT INTO state VALUES (?, ?)",
                ("api.codewhisperer.profile", json.dumps({"arn": profile_arn})),
            )
        if token_row:
            expires = datetime.now(timezone.utc) + timedelta(seconds=expires_in)
            value = raw_token or json.dumps(
                {"access_token": "cli-access", "expires_at": expires.isoformat()}
            )
            con.execute("INSERT INTO auth_kv VALUES (?, ?)", (key, value))
        con.commit()
        con.close()
        return path

    return save


@pytest.fixture(name="unpinned")
def unpinned_fixture(monkeypatch: pytest.MonkeyPatch):
    from kiro_crew.platform import enterprise_policy_fetch as epf

    monkeypatch.setattr(epf, "_pinned", "")
    monkeypatch.delenv(epf.PROFILE_PIN_ENV, raising=False)
    monkeypatch.setattr(epf, "cache_only_process", lambda: False)
    return epf


def _cause(**kwargs) -> str:
    with pytest.raises(sign_in.SignInError) as exc:
        sign_in.resolve(**kwargs)
    return exc.value.cause


class TestSelection:
    def test_a_vault_sign_in_is_the_sign_in(self, vault) -> None:
        vault()
        found = sign_in.resolve()
        assert (found.source, found.profile_arn, found.token) == (sign_in.Source.VAULT, _ARN, "")

    def test_the_token_read_returns_the_vault_token(self, vault) -> None:
        vault()
        found = sign_in.resolve(with_token=True)
        assert (found.token, found.profile_arn, found.token_type) == ("vault-access", _ARN, "")

    def test_an_external_idp_sign_in_sends_its_token_type(self, vault) -> None:
        vault(auth_method="external_idp")
        assert sign_in.resolve(with_token=True).token_type == sign_in.TOKEN_TYPE_EXTERNAL_IDP

    def test_an_empty_vault_is_not_signed_in(self, store) -> None:
        with pytest.raises(sign_in.SignInError) as exc:
            sign_in.resolve()
        assert exc.value.cause == sign_in.CAUSE_NO_SIGN_IN
        assert "kas login --provider idc" in str(exc.value)

    def test_no_profile_is_not_an_organisation_account(self, vault) -> None:
        vault(None, auth_method="external_idp")
        assert _cause() == sign_in.CAUSE_NOT_ELIGIBLE

    def test_an_unreadable_vault_fails_closed(self, monkeypatch) -> None:
        class Broken:
            def holds_no_identity(self) -> bool:
                raise OSError("unreadable")

        monkeypatch.setattr("kiro_crew.auth.bridge.default_token_store", lambda: Broken())
        assert _cause() == sign_in.CAUSE_SIGN_IN_UNUSABLE

    def test_the_result_is_frozen_and_never_prints_the_token(self, vault) -> None:
        vault()
        found = sign_in.resolve(with_token=True)
        assert "vault-access" not in repr(found)
        with pytest.raises(AttributeError):
            found.profile_arn = _OTHER_ARN  # type: ignore[misc]

    def test_lts_with_neither_sign_in_names_only_crews_sign_in(self, store) -> None:
        # RFC D4: an LTS build never sends the user to kiro-cli.
        with pytest.raises(sign_in.SignInError) as exc:
            sign_in.resolve(policy=sign_in.LTS)
        assert exc.value.cause == sign_in.CAUSE_NO_SIGN_IN
        assert str(exc.value) == (
            f"no Kiro sign-in was found; sign in with `{sign_in.vault_sign_in_command()}` "
            "followed by your organisation's start URL"
        )
        assert "kiro-cli" not in _prose(exc.value)

    def test_neither_sign_in_names_both_ways_to_sign_in(self, store) -> None:
        with pytest.raises(sign_in.SignInError) as exc:
            sign_in.resolve(policy=sign_in.OSS)
        assert exc.value.cause == sign_in.CAUSE_NO_SIGN_IN
        assert "`kiro-cli login`" in str(exc.value)
        assert "kas login --provider idc" in str(exc.value)


def _prose(exc: BaseException) -> str:
    """*exc*'s message without the sign-in command, whose launcher path is this host's.

    A checkout path can hold ``kiro-cli`` (a worktree named for the removal), which
    says nothing about whether the message sends the user to kiro-cli.
    """
    return str(exc).replace(sign_in.vault_sign_in_command(), "")


class TestLapsed:
    def test_a_lapsed_vault_is_not_signed_in_but_names_its_account(self, vault) -> None:
        vault(expires_in=-3600, refresh_token=None, auth_method="external_idp")
        chosen = sign_in.select()
        assert chosen.profile_arn == _ARN and chosen.problem is not None
        with pytest.raises(sign_in.SignInError) as exc:
            sign_in.resolve(with_token=True)
        assert exc.value.cause == sign_in.CAUSE_SIGN_IN_UNUSABLE
        assert "kas login --provider idc" in str(exc.value)
        assert "kiro-cli" not in _prose(exc.value)

    def test_a_lapsed_vault_in_oss_says_logout_hands_over_to_kiro_cli(self, vault) -> None:
        vault(expires_in=-3600, refresh_token=None, auth_method="external_idp")
        with pytest.raises(sign_in.SignInError) as exc:
            sign_in.resolve(policy=sign_in.OSS)
        assert "kas logout" in str(exc.value) and "kiro-cli's sign-in instead" in str(exc.value)

    def test_an_unreadable_vault_in_lts_names_only_crews_sign_in(self, monkeypatch) -> None:
        class Broken:
            def holds_no_identity(self) -> bool:
                raise OSError("unreadable")

        monkeypatch.setattr("kiro_crew.auth.bridge.default_token_store", lambda: Broken())
        for policy, names_kiro_cli in ((sign_in.LTS, False), (sign_in.OSS, True)):
            with pytest.raises(sign_in.SignInError) as exc:
                sign_in.resolve(policy=policy)
            assert exc.value.cause == sign_in.CAUSE_SIGN_IN_UNUSABLE
            assert ("kiro-cli" in _prose(exc.value)) is names_kiro_cli

    def test_a_refused_refresh_is_unusable(self, vault, store) -> None:
        vault(expires_in=-3600)
        store.mark_refresh_rejected("identity_center")
        assert _cause() == sign_in.CAUSE_SIGN_IN_UNUSABLE

    def test_an_expired_token_not_yet_refused_still_counts(self, vault) -> None:
        vault(expires_in=-3600)
        assert sign_in.resolve().source == sign_in.Source.VAULT


class TestKiroCli:
    """kiro-cli's own sign-in: the second source, read only when the vault holds none."""

    def test_kiro_cli_only_is_the_sign_in(self, store, kiro_cli) -> None:
        kiro_cli()
        for policy in (sign_in.LTS, sign_in.OSS):
            found = sign_in.resolve(policy=policy)
            assert (found.source, found.profile_arn) == (sign_in.Source.KIRO_CLI, _ARN)

    def test_the_token_read_returns_kiro_clis_token(self, store, kiro_cli) -> None:
        kiro_cli(key="kirocli:external-idp:token")
        found = sign_in.resolve(with_token=True)
        assert (found.token, found.token_type) == ("cli-access", sign_in.TOKEN_TYPE_EXTERNAL_IDP)
        assert "cli-access" not in repr(found)

    def test_an_expired_kiro_cli_token_is_not_signed_in(self, store, kiro_cli) -> None:
        kiro_cli(expires_in=-60)
        assert sign_in.select().problem is not None
        with pytest.raises(sign_in.SignInError) as exc:
            sign_in.resolve()
        assert exc.value.cause == sign_in.CAUSE_SIGN_IN_UNUSABLE
        # LTS names only Kiro Crew's own sign-in (RFC D4).
        assert "kas login --provider idc" in str(exc.value)
        assert "kiro-cli login" not in str(exc.value)

    def test_an_expired_kiro_cli_token_names_kiro_cli_login_in_oss(self, store, kiro_cli) -> None:
        kiro_cli(expires_in=-60)
        with pytest.raises(sign_in.SignInError) as exc:
            sign_in.resolve(policy=sign_in.OSS)
        assert str(exc.value) == (
            "kiro-cli's own sign-in has expired; sign in again with `kiro-cli login`"
        )

    @pytest.mark.parametrize("policy", ["LTS", "OSS"])
    def test_a_damaged_store_names_the_edition_s_sign_in(self, store, kiro_cli, policy) -> None:
        kiro_cli().write_bytes(b"SQLite format 3\x00" + b"\xff" * 4096)
        with pytest.raises(sign_in.SignInError) as exc:
            sign_in.resolve(policy=getattr(sign_in, policy))
        assert exc.value.cause == sign_in.CAUSE_SIGN_IN_UNUSABLE
        assert exc.value.source is sign_in.Source.KIRO_CLI
        if policy == "LTS":
            assert "kiro-cli login" not in str(exc.value)
            assert "kas login --provider idc" in str(exc.value)
        else:
            assert str(exc.value) == (
                "kiro-cli's own sign-in could not be read; sign in again with `kiro-cli login`"
            )

    def test_a_store_with_no_token_row_is_no_sign_in(self, store, kiro_cli) -> None:
        kiro_cli(token_row=False)
        assert _cause() == sign_in.CAUSE_NO_SIGN_IN

    def test_a_damaged_store_is_unusable_not_absent(self, store, kiro_cli) -> None:
        # SQLite opens a damaged file read-only without complaint; the query fails.
        kiro_cli().write_bytes(b"SQLite format 3\x00" + b"\xff" * 4096)
        with pytest.raises(sign_in.SignInError) as exc:
            sign_in.resolve()
        assert exc.value.cause == sign_in.CAUSE_SIGN_IN_UNUSABLE
        assert exc.value.source is sign_in.Source.KIRO_CLI

    def test_a_store_that_cannot_be_reached_is_unusable_not_absent(
        self, store, kiro_cli, monkeypatch
    ) -> None:
        store_path = kiro_cli()

        class Denied:
            """``os`` as the resolver sees it, with the store's lstat refused."""

            def __getattr__(self, name):
                return getattr(os, name)

            @staticmethod
            def lstat(path):
                if Path(path) == store_path:
                    raise PermissionError("denied")
                return os.lstat(path)

        monkeypatch.setattr(sign_in, "os", Denied())
        assert _cause() == sign_in.CAUSE_SIGN_IN_UNUSABLE

    def test_an_anchor_that_cannot_be_reached_is_unusable_not_absent(
        self, store, kiro_cli, tmp_path, monkeypatch
    ) -> None:
        # Windows: Local is absent, Roaming exists but cannot be reached. The
        # selector would pick the absent Local anchor; the resolver must not.
        local, roaming = tmp_path / "Local" / "data.sqlite3", tmp_path / "Roaming" / "data.sqlite3"
        monkeypatch.setattr(sign_in, "_kiro_cli_store", _REAL_KIRO_CLI_STORE)
        monkeypatch.setattr(
            "kiro_crew.identity_stores.kiro_cli_store_candidates", lambda *_a: (local, roaming)
        )
        monkeypatch.setattr("kiro_crew.identity_stores.selected_store", lambda *_a: local)

        class Denied:
            def __getattr__(self, name):
                return getattr(os, name)

            @staticmethod
            def lstat(path):
                if Path(path) == roaming:
                    raise PermissionError("denied")
                return os.lstat(path)

        monkeypatch.setattr(sign_in, "os", Denied())
        assert _cause() == sign_in.CAUSE_SIGN_IN_UNUSABLE

    def test_an_emptied_store_file_is_unusable_not_absent(self, store, kiro_cli) -> None:
        # SQLite reads a zero-length file as a database with no tables.
        kiro_cli().write_bytes(b"")
        assert _cause() == sign_in.CAUSE_SIGN_IN_UNUSABLE

    def test_the_store_read_is_audited_under_a_registered_id(self) -> None:
        from kiro_crew import hooks

        assert sign_in.KIRO_CLI_STORE_READ_ID in hooks._AUDIT_ONLY_READ_IDS

    @staticmethod
    def _store_audits(monkeypatch: pytest.MonkeyPatch) -> list[str]:
        from kiro_crew import hooks

        outcomes: list[str] = []
        real = hooks.emit_internal_read_audit

        def emit(read_id: str, outcome: str) -> bool:
            if read_id == sign_in.KIRO_CLI_STORE_READ_ID:
                outcomes.append(outcome)
            return real(read_id, outcome)

        monkeypatch.setattr(hooks, "emit_internal_read_audit", emit)
        return outcomes

    def test_one_block_reads_the_store_once_and_audits_that_read(
        self, store, kiro_cli, monkeypatch
    ) -> None:
        audits = self._store_audits(monkeypatch)
        kiro_cli()
        with sign_in.one_kiro_cli_store_read():
            assert sign_in.resolve().source is sign_in.Source.KIRO_CLI
            assert sign_in.resolve(with_token=True).token == "cli-access"
        assert audits == ["success"]
        # Nothing outlives the block: the next answer reads and audits again.
        assert sign_in.resolve().source is sign_in.Source.KIRO_CLI
        assert audits == ["success", "success"]

    def test_a_failed_read_in_a_block_is_read_again(self, store, kiro_cli, monkeypatch) -> None:
        audits = self._store_audits(monkeypatch)
        kiro_cli().write_bytes(b"SQLite format 3\x00" + b"\xff" * 4096)
        with sign_in.one_kiro_cli_store_read():
            assert _cause() == sign_in.CAUSE_SIGN_IN_UNUSABLE
            assert _cause() == sign_in.CAUSE_SIGN_IN_UNUSABLE
        assert audits == ["unreadable", "unreadable"]

    def test_a_malformed_token_row_is_unusable_not_absent(self, store, kiro_cli) -> None:
        kiro_cli(raw_token="{not json")
        assert _cause() == sign_in.CAUSE_SIGN_IN_UNUSABLE

    def test_a_builder_id_sign_in_counts_in_oss_only(self, store, kiro_cli) -> None:
        kiro_cli(profile_arn=None)
        assert sign_in.resolve(policy=sign_in.OSS).source is sign_in.Source.KIRO_CLI
        # LTS: kiro-cli's sign-in is only a fallback, and one with no profile cannot
        # serve, so an empty vault beside it is "no sign-in" that points at Crew's own.
        with pytest.raises(sign_in.SignInError) as exc:
            sign_in.resolve()
        assert exc.value.cause == sign_in.CAUSE_NO_SIGN_IN
        assert exc.value.source is sign_in.Source.KIRO_CLI
        assert "kiro-cli's own sign-in has no profile" in str(exc.value)
        assert "kas login --provider idc" in str(exc.value)

    def test_a_builder_id_kiro_cli_beside_an_empty_vault_gets_the_sign_in_screen(
        self, store, kiro_cli, monkeypatch
    ) -> None:
        from kiro_crew import lts_signin_gateway as signin
        from kiro_crew.platform import enterprise_policy_fetch as epf
        from kiro_crew.platform.context import PlatformCompositionError

        kiro_cli(profile_arn=None)
        monkeypatch.setattr("kiro_crew.edition.EDITION", "lts")
        monkeypatch.delenv("KIROCREW_SANDBOX_ACTIVE", raising=False)
        monkeypatch.setattr(epf, "_last_failure", ("", ""))
        # The rules fetch refuses, and the start serves the sign-in screen instead
        # of exiting: signing in to Kiro Crew is the fix.
        with pytest.raises(epf.EnterprisePolicyError) as exc:
            epf.signed_in_identity()
        assert exc.value.cause == sign_in.CAUSE_NO_SIGN_IN
        assert not signin.signed_in()
        assert signin.applies(PlatformCompositionError(f"rules not loaded: {exc.value}"))

    def test_a_builder_id_kiro_cli_never_shadows_the_vault(self, vault, kiro_cli) -> None:
        vault()
        kiro_cli(profile_arn=None)
        found = sign_in.resolve(with_token=True)
        assert (found.source, found.token) == (sign_in.Source.VAULT, "vault-access")

    def test_both_present_the_vault_wins(self, vault, kiro_cli) -> None:
        vault()
        kiro_cli()
        for policy in (sign_in.LTS, sign_in.OSS):
            assert sign_in.resolve(policy=policy).source is sign_in.Source.VAULT
        assert sign_in.resolve(with_token=True).token == "vault-access"

    def test_a_lapsed_vault_never_falls_back_to_kiro_cli(self, vault, kiro_cli) -> None:
        vault(expires_in=-3600, refresh_token=None)
        kiro_cli()
        chosen = sign_in.select(policy=sign_in.OSS)
        assert chosen.source is sign_in.Source.VAULT and chosen.problem is not None
        assert "kas logout" in str(chosen.problem)
        assert "kiro-cli's sign-in" in str(chosen.problem)

    def test_two_accounts_lts_refuses_naming_both(self, vault, kiro_cli) -> None:
        vault()
        kiro_cli(profile_arn=_OTHER_ARN)
        with pytest.raises(sign_in.SignInError) as exc:
            sign_in.resolve()
        assert exc.value.cause == sign_in.CAUSE_SIGN_INS_DISAGREE
        assert _ARN in str(exc.value) and _OTHER_ARN in str(exc.value)

    def test_two_accounts_oss_uses_the_vault_and_warns_once(
        self, vault, kiro_cli, caplog, monkeypatch
    ) -> None:
        monkeypatch.setattr(sign_in, "_warned_mismatches", set())
        vault()
        kiro_cli(profile_arn=_OTHER_ARN)
        with caplog.at_level("WARNING", logger="kiro_crew.lts_sign_in"):
            assert sign_in.resolve(policy=sign_in.OSS).source is sign_in.Source.VAULT
            assert sign_in.resolve(policy=sign_in.OSS).source is sign_in.Source.VAULT
        warnings = [r for r in caplog.records if "different accounts" in r.getMessage()]
        assert len(warnings) == 1
        assert _ARN in warnings[0].getMessage() and _OTHER_ARN in warnings[0].getMessage()

    def test_an_unreadable_kiro_cli_store_beside_the_vault_decides_nothing(
        self, vault, kiro_cli
    ) -> None:
        vault()
        kiro_cli().write_bytes(b"SQLite format 3\x00" + b"\xff" * 4096)
        assert sign_in.resolve().source is sign_in.Source.VAULT

    def test_the_spawn_owner_follows_the_pick(self, vault, kiro_cli) -> None:
        from kiro_crew.auth.bridge import vault_holds_identity

        kiro_cli()
        assert vault_holds_identity() is False
        vault()
        assert vault_holds_identity() is True


class TestAccountLock:
    def test_a_damaged_kiro_cli_store_never_stops_the_gateway(
        self, store, kiro_cli, unpinned, monkeypatch
    ) -> None:
        from kiro_crew.platform.context import PlatformCompositionError

        epf = unpinned
        stops: list[int] = []
        monkeypatch.setattr(
            "kiro_crew.platform.policy_distribution.central_ceiling_installed", lambda: True
        )
        monkeypatch.setattr(epf.signal, "raise_signal", lambda sig: stops.append(sig))
        path = kiro_cli()
        assert epf.pinned_scope()
        path.write_bytes(b"SQLite format 3\x00" + b"\xff" * 4096)
        with pytest.raises(PlatformCompositionError) as exc:
            epf.assert_signed_in_unchanged()
        assert epf.ACCOUNT_CHANGED not in str(exc.value)
        assert stops == []

    def test_a_kiro_cli_sign_out_is_an_account_change(
        self, store, kiro_cli, unpinned, monkeypatch
    ) -> None:
        from kiro_crew.platform.context import PlatformCompositionError

        epf = unpinned
        monkeypatch.setattr(
            "kiro_crew.platform.policy_distribution.central_ceiling_installed", lambda: False
        )
        path = kiro_cli()
        assert epf.pinned_scope()
        path.unlink()
        with pytest.raises(PlatformCompositionError) as exc:
            epf.assert_signed_in_unchanged()
        assert epf.ACCOUNT_CHANGED in str(exc.value)

    def test_a_lapsed_sign_in_is_not_an_account_change(self, vault, unpinned) -> None:
        epf = unpinned
        vault()
        pin = epf.pinned_scope()
        vault(expires_in=-3600, refresh_token=None, auth_method="external_idp")
        assert epf.signed_in_scope() == pin
        epf.assert_signed_in_unchanged()  # does not raise, does not stop the gateway
        with pytest.raises(epf.EnterprisePolicyError) as exc:
            epf.signed_in_identity()
        assert exc.value.cause == sign_in.CAUSE_SIGN_IN_UNUSABLE

    def test_an_unreadable_vault_is_not_an_account_change(
        self, vault, unpinned, monkeypatch
    ) -> None:
        from kiro_crew.platform.context import PlatformCompositionError

        epf = unpinned
        stops: list[int] = []
        monkeypatch.setattr(
            "kiro_crew.platform.policy_distribution.central_ceiling_installed", lambda: True
        )
        monkeypatch.setattr(epf.signal, "raise_signal", lambda sig: stops.append(sig))
        vault()
        epf.pinned_scope()

        class Broken:
            def holds_no_identity(self) -> bool:
                raise OSError("unreadable")

        monkeypatch.setattr("kiro_crew.auth.bridge.default_token_store", lambda: Broken())
        with pytest.raises(PlatformCompositionError) as exc:
            epf.assert_signed_in_unchanged()
        assert epf.ACCOUNT_CHANGED not in str(exc.value)
        assert stops == []

    def test_a_never_pinned_start_is_never_called_an_account_change(
        self, vault, unpinned, monkeypatch
    ) -> None:
        from kiro_crew.platform.context import PlatformCompositionError

        epf = unpinned
        monkeypatch.setattr(epf, "signed_in_scope", lambda: "")  # pin read raced a sign-in
        vault()
        with pytest.raises(PlatformCompositionError) as exc:
            epf.assert_signed_in_unchanged()
        assert epf.ACCOUNT_CHANGED not in str(exc.value)

    def test_the_lock_and_the_fetch_name_the_same_account(self, vault) -> None:
        from kiro_crew.platform import enterprise_policy_fetch as epf

        vault()
        assert epf.signed_in_scope() == epf.profile_scope(epf.signed_in_identity().profile_arn)


class TestLoginSource:
    @pytest.mark.asyncio
    async def test_it_follows_a_sign_out(self, vault, store) -> None:
        vault()
        source = sign_in.SignInLoginSource()
        assert source.authenticated
        store.delete("identity_center")
        assert await source.login_verified(max_age_secs=0) is False
        assert not source.authenticated

    @pytest.mark.asyncio
    async def test_a_refusal_whose_marker_write_fails_still_closes_the_gate(
        self, vault, store, monkeypatch
    ) -> None:
        # A full disk: the marker file cannot be written, the refusal still counts.
        vault(expires_in=-3600)
        source = sign_in.SignInLoginSource()
        assert source.authenticated

        def full_disk(*_args, **_kwargs):
            raise OSError(28, "No space left on device")

        monkeypatch.setattr(Path, "write_text", full_disk)
        store.mark_refresh_rejected("identity_center", "refresh")
        assert store.refresh_rejected("identity_center") is None  # no marker landed
        assert await source.login_verified(max_age_secs=0) is False

    @pytest.mark.asyncio
    async def test_a_new_sign_in_after_a_refusal_in_memory_is_not_refused(
        self, vault, store, monkeypatch
    ) -> None:
        vault(expires_in=-3600)

        def full_disk(*_args, **_kwargs):
            raise OSError(28, "No space left on device")

        # Only the disk stub is scoped; the fixtures' own patches stay in place.
        with monkeypatch.context() as disk:
            disk.setattr(Path, "write_text", full_disk)
            store.mark_refresh_rejected("identity_center", "refresh")
        vault(expires_in=-3600, refresh_token="a-new-refresh")
        assert sign_in.SignInLoginSource().authenticated

    @pytest.mark.asyncio
    async def test_an_unreadable_refusal_marker_closes_the_gate(self, vault, store) -> None:
        vault(expires_in=-3600)
        source = sign_in.SignInLoginSource()
        assert source.authenticated
        # A marker that exists but cannot be read is not "not refused".
        store._refresh_rejected_path("identity_center").mkdir(parents=True)
        assert await source.login_verified(max_age_secs=0) is False

    def test_kas_login_and_the_gate_agree_on_an_empty_refusal_marker(self, vault, store) -> None:
        # A refusal write cut short leaves an empty marker: the gate closes, and
        # `kas login` must not answer "already signed in" over it.
        from kiro_crew.auth.whoami import resolve_signed_in

        vault(expires_in=-3600)
        path = store._refresh_rejected_path("identity_center")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("", encoding="utf-8")
        assert not sign_in.SignInLoginSource().authenticated
        assert resolve_signed_in(store) is None

    @pytest.mark.asyncio
    async def test_a_refused_refresh_closes_the_gate(self, vault, store) -> None:
        vault(expires_in=-3600)
        source = sign_in.SignInLoginSource()
        assert source.authenticated
        store.mark_refresh_rejected("identity_center")
        assert await source.login_verified(max_age_secs=0) is False

    @pytest.mark.asyncio
    async def test_an_account_switch_closes_the_gate(self, vault, unpinned) -> None:
        vault(_ARN)
        source = sign_in.SignInLoginSource()
        assert source.authenticated  # pins _ARN
        vault(_OTHER_ARN)
        assert await source.login_verified(max_age_secs=0) is False

    @pytest.mark.asyncio
    async def test_a_new_sign_in_reopens_on_the_next_check(self, vault, store) -> None:
        source = sign_in.SignInLoginSource()
        assert not source.authenticated
        # The closed watch's own budget is 60 s; a sign-in must not wait it out.
        assert await source.login_verified(max_age_secs=60) is False
        vault()
        assert await source.login_verified(max_age_secs=60) is True

    @pytest.mark.asyncio
    async def test_a_signed_in_source_keeps_its_read_within_the_age(self, vault, store) -> None:
        vault()
        source = sign_in.SignInLoginSource()
        store.delete("identity_center")
        assert await source.login_verified(max_age_secs=60) is True

    def test_the_sign_in_command_never_carries_a_placeholder(self, store) -> None:
        # The shell reads `<` and `>` as redirects, so a copied placeholder fails.
        for text in (
            sign_in.vault_sign_in_command(),
            sign_in.sign_in_hint(),
            sign_in.sign_in_command()[0],
        ):
            assert "<" not in text and ">" not in text
        assert sign_in.sign_in_command() == (sign_in.vault_sign_in_command(), False)

    def test_the_sign_in_command_names_this_installs_launcher(self, store, monkeypatch) -> None:
        # A desktop AppImage puts no `kirocrew` on PATH: the bare name would fail.
        launcher = "/tmp/.mount_Kiro Crew/usr/bin/kirocrew"
        monkeypatch.setattr(sign_in.sys, "platform", "linux")
        monkeypatch.setattr("kiro_crew.agent._resolve_kirocrew_bin", lambda: launcher)
        command, _ = sign_in.sign_in_command()
        assert command == f"'{launcher}' kas login --provider idc --start-url"
        assert sign_in.sign_in_hint().startswith(f"`'{launcher}' kas login")
        assert "<" not in command and ">" not in command

    def test_posix_renders_with_shlex_join(self) -> None:
        argv = ["/opt/Kiro Crew/bin/kirocrew", "kas", "login", "--start-url", "https://a/start"]
        assert sign_in.render_command(argv, platform="linux") == (
            "'/opt/Kiro Crew/bin/kirocrew' kas login --start-url https://a/start"
        )

    def test_windows_renders_a_powershell_call_for_a_path_with_spaces(self) -> None:
        # A quoted path alone is a string to PowerShell; `&` runs it.
        argv = [r"C:\Program Files\Kiro Crew\kirocrew.exe", "kas", "login", "--provider", "idc"]
        assert sign_in.render_command(argv, platform="win32") == (
            r"& 'C:\Program Files\Kiro Crew\kirocrew.exe' kas login --provider idc"
        )

    def test_windows_doubles_a_quote_inside_the_path(self) -> None:
        argv = [r"C:\Users\O'Brien\kirocrew.exe", "kas", "login"]
        assert sign_in.render_command(argv, platform="win32") == (
            r"& 'C:\Users\O''Brien\kirocrew.exe' kas login"
        )

    def test_windows_command_for_this_install_is_the_powershell_form(
        self, store, monkeypatch
    ) -> None:
        monkeypatch.setattr(sign_in.sys, "platform", "win32")
        monkeypatch.setattr(
            "kiro_crew.agent._resolve_kirocrew_bin", lambda: r"C:\Program Files\Kiro\kirocrew.exe"
        )
        assert sign_in.vault_sign_in_command() == (
            r"& 'C:\Program Files\Kiro\kirocrew.exe' kas login --provider idc --start-url"
        )

    def test_the_sign_in_command_falls_back_to_the_bare_name(self, store, monkeypatch) -> None:
        def broken() -> str:
            raise OSError("no install")

        monkeypatch.setattr("kiro_crew.agent._resolve_kirocrew_bin", broken)
        # Rendered for a POSIX shell here; the Windows form has its own tests.
        monkeypatch.setattr(sign_in.sys, "platform", "linux")
        assert sign_in.sign_in_command() == (sign_in.BARE_SIGN_IN_COMMAND, False)

    def test_the_sign_in_command_names_the_recorded_start_url(self, vault) -> None:
        # A lapsed sign-in still records its start URL, so the command runs as copied.
        url = "https://acme.awsapps.com/start"
        vault(expires_in=-3600, refresh_token=None, start_url=url)
        assert sign_in.sign_in_command() == (f"{sign_in.vault_sign_in_command()} {url}", True)

    def test_the_sign_in_command_keeps_the_stored_region(self, vault) -> None:
        # Without --region, `kas login` starts the sign-in in us-east-1.
        url = "https://acme.awsapps.com/start"
        vault(expires_in=-3600, refresh_token=None, start_url=url, region="eu-west-1")
        command, complete = sign_in.sign_in_command()
        assert complete
        assert command == f"{sign_in.vault_sign_in_command()} {url} --region eu-west-1"
        assert "<" not in command and ">" not in command

    def test_an_unsafe_stored_region_is_left_out(self, vault) -> None:
        url = "https://acme.awsapps.com/start"
        vault(start_url=url, region="eu-west-1; echo hi")
        assert sign_in.sign_in_command() == (f"{sign_in.vault_sign_in_command()} {url}", True)

    def test_an_unsafe_recorded_start_url_is_never_put_in_the_command(self, vault) -> None:
        vault(start_url="https://x.example/start; echo hi > out")
        assert sign_in.sign_in_command() == (sign_in.vault_sign_in_command(), False)

    def test_describe_reports_the_sign_in(self, vault) -> None:
        vault()
        line = sign_in.describe()
        assert line.startswith("✅") and "Kiro Crew's own sign-in" in line and _ARN in line

    def test_describe_reports_no_sign_in(self, store) -> None:
        assert sign_in.describe().startswith("❌ no Kiro sign-in was found")


class TestDoctor:
    def test_an_lts_doctor_reports_the_sign_in(self, vault, monkeypatch, capsys) -> None:
        from kiro_crew import cli_doctor

        monkeypatch.setattr("kiro_crew.edition.EDITION", "lts")
        vault()
        issues: list[str] = []
        cli_doctor._doctor_lts_sign_in(issues)
        out = capsys.readouterr().out
        assert "sign-in:" in out and "Kiro Crew's own sign-in" in out and _ARN in out
        assert issues == []

    def test_an_lts_doctor_with_no_sign_in_is_an_issue(self, store, monkeypatch, capsys) -> None:
        from kiro_crew import cli_doctor

        monkeypatch.setattr("kiro_crew.edition.EDITION", "lts")
        issues: list[str] = []
        cli_doctor._doctor_lts_sign_in(issues)
        assert "no Kiro sign-in was found" in capsys.readouterr().out
        assert issues and issues[0].startswith("LTS sign-in: no Kiro sign-in")

    @pytest.mark.parametrize(
        ("confined", "printed", "absent", "counted"),
        [
            (
                True,
                "sign-in: ⏭  skipped — {denied} is not readable from this shell",
                "kas logout",
                0,
            ),
            (False, "Kiro Crew's own sign-in could not be read; sign in again", "skipped", 1),
        ],
        ids=["agent-shell", "own-terminal"],
    )
    def test_a_vault_the_sandbox_hides_is_a_skip_from_its_shell(
        self, store, tmp_path, monkeypatch, capsys, confined, printed, absent, counted
    ) -> None:
        """From an agent's shell the sandbox refuses the vault read, so the row is a
        skip with no sign-out remedy and no issue; from the user's own terminal a
        refused read is still a refusal the build will not start on."""
        import errno

        from kiro_crew import cli_doctor
        from kiro_crew.doctor_checks import confinement

        monkeypatch.setattr("kiro_crew.edition.EDITION", "lts")
        denied = str(tmp_path / "vault" / "kas" / ".vault" / "secrets.enc")

        def refused() -> bool:
            raise PermissionError(errno.EPERM, "Operation not permitted", denied)

        monkeypatch.setattr(store, "holds_no_identity", refused)
        monkeypatch.setattr(confinement, "_doctor_vantage_confined", lambda: confined)
        issues: list[str] = []
        cli_doctor._doctor_lts_sign_in(issues)
        out = capsys.readouterr().out
        assert printed.format(denied=repr(denied)) in out
        assert absent not in out
        assert len(issues) == counted

    def test_a_vault_probe_that_cannot_load_keeps_the_refusal(self, monkeypatch, capsys) -> None:
        """A broken install's vault module (the cryptography wheel) is no hidden vault:
        the refusal row and its issue stay, and doctor goes on."""
        from kiro_crew import cli_doctor

        row = "❌ Kiro Crew's own sign-in could not be read"
        monkeypatch.setattr("kiro_crew.edition.EDITION", "lts")
        monkeypatch.setattr(sign_in, "describe", lambda: row)
        monkeypatch.setitem(sys.modules, "kiro_crew.auth.bridge", None)
        issues: list[str] = []
        cli_doctor._doctor_lts_sign_in(issues)
        assert f"sign-in:     {row}" in capsys.readouterr().out
        assert len(issues) == 1

    def test_an_oss_doctor_prints_no_sign_in_row(self, store, capsys) -> None:
        from kiro_crew import cli_doctor

        issues: list[str] = []
        cli_doctor._doctor_lts_sign_in(issues)
        assert capsys.readouterr().out == "" and issues == []


class TestEditionFree:
    def test_the_resolver_does_not_read_the_edition(self) -> None:
        """Callers decide when it applies, so an oss caller can reuse it as-is."""
        import ast
        import inspect

        tree = ast.parse(inspect.getsource(sign_in))
        names = {
            alias.name
            for node in ast.walk(tree)
            if isinstance(node, (ast.Import, ast.ImportFrom))
            for alias in node.names
        } | {node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
        assert "edition" not in names and "kiro_crew.edition" not in names

    def test_the_resolver_answers_in_an_oss_build(self, vault) -> None:
        vault()
        assert sign_in.select().source == sign_in.Source.VAULT  # EDITION is oss here

    @pytest.mark.asyncio
    async def test_the_gate_wiring_builds_no_source_in_oss(self) -> None:
        from kiro_crew.dashboard.lts_gate_middleware import lts_login_source

        assert await lts_login_source() is None


class TestStoredSignIns:
    """Both stored sign-ins, kept apart, for a surface that says which one is used."""

    @pytest.mark.parametrize(
        "vault_kind, vault_arn, cli_kind, cli_arn, expected",
        [
            ("identity_center", _ARN, "aws", _ARN, True),
            ("identity_center", _ARN, "aws", _OTHER_ARN, False),
            # No two ARNs to compare: a different kind is a different account.
            ("builder_id", "", "social", "", False),
            ("builder_id", "", "external_idp", _ARN, False),
            ("social", _ARN, "aws", "", False),
            # A Builder ID has no profile; a kiro-cli sign-in that names one is another account.
            ("builder_id", "", "aws", _ARN, False),
            # Nothing tells one Builder ID from another.
            ("builder_id", "", "aws", "", None),
            ("identity_center", _ARN, "aws", "", None),
            ("social", "", "social", "", None),
        ],
    )
    def test_the_verdict(self, vault_kind, vault_arn, cli_kind, cli_arn, expected) -> None:
        assert sign_in.same_account(vault_kind, vault_arn, cli_kind, cli_arn) is expected

    @pytest.mark.parametrize(
        "named, expected",
        [
            # Without ARNs, names can still prove two accounts differ.
            ({"vault_type": "BuilderId", "cli_type": "IamIdentityCenter"}, False),
            ({"vault_type": "BuilderId", "cli_type": "BuilderId"}, None),
            # A social kind with no provider named decides nothing.
            ({"vault_type": "BuilderId", "cli_type": "Social"}, None),
            ({"vault_portal": "one.awsapps.com", "cli_portal": "TWO.awsapps.com"}, False),
            ({"vault_portal": "one.awsapps.com", "cli_portal": "ONE.awsapps.com"}, None),
            ({"vault_portal": "one.awsapps.com"}, None),
        ],
    )
    def test_the_names_decide_where_the_arns_cannot(self, named, expected) -> None:
        assert sign_in.same_account("builder_id", "", "aws", "", **named) is expected

    @pytest.mark.parametrize(
        "vault_kind, cli_kind, named, expected",
        [
            ("social", "social", {}, None),
            ("social", "social", {"vault_type": "SocialGoogle", "cli_type": "SocialGoogle"}, None),
            ("social", "social", {"vault_type": "SocialGoogle", "cli_type": "SocialGithub"}, False),
            ("", "", {"vault_type": "SocialGoogle", "cli_type": "SocialGoogle"}, None),
            ("social", "social", {"vault_type": "Social", "cli_type": "SocialGoogle"}, None),
            ("social", "aws", {}, False),
            (
                "identity_center",
                "aws",
                {"vault_type": "BuilderId", "cli_type": "IamIdentityCenter"},
                False,
            ),
            (
                "identity_center",
                "aws",
                {"vault_portal": "one.awsapps.com", "cli_portal": "two.awsapps.com"},
                False,
            ),
            (
                "identity_center",
                "aws",
                {"vault_portal": "one.awsapps.com", "cli_portal": "ONE.awsapps.com"},
                True,
            ),
        ],
    )
    def test_equal_arns_respect_kind_names_and_portals(
        self, vault_kind, cli_kind, named, expected
    ) -> None:
        assert sign_in.same_account(vault_kind, _ARN, cli_kind, _ARN, **named) is expected

    @pytest.mark.parametrize("kind", ["identity_center", "external_idp"])
    def test_equal_organization_profile_arns_count_as_one_account(self, kind) -> None:
        # One organization can share this ARN. Calling two people one account only
        # leaves the two-accounts notice out; it never claims a wrong account.
        assert sign_in.same_account(kind, _ARN, kind, _ARN) is True

    def test_different_social_arns_are_different_accounts(self) -> None:
        assert sign_in.same_account("social", _ARN, "social", _OTHER_ARN) is False

    def test_a_kiro_cli_builder_id_beside_a_vault_builder_id_is_unknown(self) -> None:
        from kiro_crew.auth.provider import BUILDER_ID_PROFILE_ARN

        assert sign_in.same_account("builder_id", "", "aws", BUILDER_ID_PROFILE_ARN) is None

    def test_nothing_stored(self, store, kiro_cli) -> None:
        found = sign_in.stored_sign_ins()
        assert (found.vault, found.kiro_cli) == (None, None)
        assert found.vault_readable and found.kiro_cli_readable

    def test_only_kiro_cli(self, store, kiro_cli) -> None:
        kiro_cli(key="kirocli:social:token")
        found = sign_in.stored_sign_ins()
        assert found.vault is None
        assert (found.kiro_cli.kind, found.kiro_cli.live) == ("social", True)

    def test_both_for_two_accounts(self, vault, kiro_cli) -> None:
        vault()
        kiro_cli(profile_arn=_OTHER_ARN)
        found = sign_in.stored_sign_ins()
        assert (found.vault.kind, found.kiro_cli.kind) == ("identity_center", "aws")
        assert (
            sign_in.same_account(
                found.vault.kind,
                found.vault.profile_arn,
                found.kiro_cli.kind,
                found.kiro_cli.profile_arn,
            )
            is False
        )

    def test_a_lapsed_kiro_cli_sign_in_is_stored_and_not_live(self, store, kiro_cli) -> None:
        kiro_cli(expires_in=-60)
        found = sign_in.stored_sign_ins()
        assert found.kiro_cli is not None and found.kiro_cli.live is False

    def test_an_unreadable_kiro_cli_store_is_unknown_not_signed_out(self, vault, kiro_cli) -> None:
        vault()
        kiro_cli().write_bytes(b"SQLite format 3\x00" + b"\xff" * 4096)
        found = sign_in.stored_sign_ins()
        assert found.kiro_cli is None and found.kiro_cli_readable is False
        assert found.vault is not None

    def test_the_answer_prints_no_token_or_arn(self, vault, kiro_cli) -> None:
        vault()
        kiro_cli(profile_arn=_OTHER_ARN)
        printed = repr(sign_in.stored_sign_ins())
        for secret in ("vault-access", "cli-access", _ARN, _OTHER_ARN):
            assert secret not in printed

    def test_the_stamp_changes_with_the_stored_entry(self, store, kiro_cli) -> None:
        kiro_cli()
        first = sign_in.stored_sign_ins().kiro_cli.stamp
        kiro_cli(profile_arn=_OTHER_ARN)
        assert first and sign_in.stored_sign_ins().kiro_cli.stamp != first

    def test_oss_warns_once_about_a_builder_id_beside_another_account(
        self, vault, kiro_cli, caplog, monkeypatch
    ) -> None:
        monkeypatch.setattr(sign_in, "_warned_mismatches", set())
        vault(None, auth_method="builder_id")
        kiro_cli(profile_arn=_OTHER_ARN)
        with caplog.at_level("WARNING", logger="kiro_crew.lts_sign_in"):
            assert sign_in.select(policy=sign_in.OSS).source is sign_in.Source.VAULT
            assert sign_in.select(policy=sign_in.OSS).source is sign_in.Source.VAULT
        warnings = [r for r in caplog.records if "different accounts" in r.getMessage()]
        assert len(warnings) == 1
        assert _OTHER_ARN not in warnings[0].getMessage()

    def test_lts_still_refuses_only_on_two_different_profiles(self, vault, kiro_cli) -> None:
        vault()
        kiro_cli(profile_arn=None, key="kirocli:social:token")
        assert sign_in.select().source is sign_in.Source.VAULT

    def test_sign_in_command_rejects_trailing_newline_in_start_url(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from types import SimpleNamespace

        stored_url = "https://example-org.awsapps.com/start"
        monkeypatch.setattr(
            "kiro_crew.auth.bridge.default_token_store",
            lambda: SimpleNamespace(resolve=lambda: SimpleNamespace(region="us-east-1")),
        )
        monkeypatch.setattr(
            "kiro_crew.auth.whoami.recorded_start_url",
            lambda _tok: stored_url,
        )
        cmd, has_url = sign_in.sign_in_command()
        assert has_url is True and stored_url in cmd

        monkeypatch.setattr(
            "kiro_crew.auth.whoami.recorded_start_url",
            lambda _tok: stored_url + "\n",
        )
        assert sign_in.sign_in_command() == (sign_in.vault_sign_in_command(), False)
