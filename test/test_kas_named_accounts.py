"""Named Kiro sign-ins on the KAS route, Phase 1a (``kas-auth.md``, Named sign-ins).

Per-account token stores under ``kas/accounts/<id>``, the ``agent.kas_accounts``
labels, ``kirocrew kas login|whoami|logout --account`` and ``kas accounts``, the
``account`` field on ``/api/kas-login/*``, the refresher per account, and the hosts
that refuse named accounts. Every test runs on a data home under ``tmp_path``; no
issuer is reached (the device flow is faked at the ``KasLoginService`` seam).
"""

from __future__ import annotations

import argparse
import asyncio
import os
import stat
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path

import pytest

from kiro_crew import cli_kas, cli_kas_login, kas_accounts
from kiro_crew.auth import bridge
from kiro_crew.auth.service import KasLoginService
from kiro_crew.auth.store import KasToken, TokenStore, TokenStoreError
from kiro_crew.config.kas_accounts_field import coerce_kas_accounts
from kiro_crew.testing.links import make_dir_link

_FUTURE = datetime(2099, 1, 1, tzinfo=timezone.utc)
_POSIX = sys.platform != "win32"


def _token(identity="builder_id", provider="BuilderId", **kw) -> KasToken:
    return KasToken(
        access_token=kw.pop("access_token", "atk-secret"),
        expires_at=kw.pop("expires_at", _FUTURE),
        provider=provider,
        identity=identity,
        refresh_token="rtk-secret",
        profile_arn="arn:aws:kiro:us-east-1:1:profile/p1",
        **kw,
    )


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    """A data home of its own, with every not-offered detector off."""
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    for name in ("_machine_mode", "_workload_identity", "_pod_host", "_lts"):
        monkeypatch.setattr(kas_accounts, name, lambda: False)
    return tmp_path


def _run(*argv: str) -> int:
    parser = argparse.ArgumentParser(prog="kirocrew kas")
    cli_kas.add_kas_parser(parser)
    result = cli_kas_login.kas_login_cmd(parser.parse_args(list(argv)))
    assert result is not None
    return result


# ── the store: id rules, layout, path safety ──────────────────────────────────


class TestStore:
    @pytest.mark.parametrize(
        "bad",
        ["", "Acme", "../x", "a/b", "a\\b", ".", "..", "a.b", "a" * 33, "x\n", " a", None]
        + ["con", "nul", "aux", "com1", "lpt9"],
    )
    def test_the_constructor_refuses_any_id_but_system_or_the_pattern(self, tmp_path, bad):
        with pytest.raises(ValueError):
            TokenStore(tmp_path, account=bad)  # type: ignore[arg-type]
        assert not (tmp_path / "kas").exists()

    def test_a_named_store_lives_under_kas_accounts_and_never_meets_system(self, tmp_path):
        system, acme = TokenStore(tmp_path), TokenStore(tmp_path, account="acme")
        acme.save(_token(access_token="acme-token"))
        assert (tmp_path / "kas" / "accounts" / "acme" / ".vault" / "secrets.enc").is_file()
        assert system.resolve() is None
        system.save(_token(access_token="system-token"))
        assert acme.resolve().access_token == "acme-token"
        assert system.resolve().access_token == "system-token"

    @pytest.mark.skipif(not _POSIX, reason="POSIX mode bits")
    def test_every_new_level_is_created_owner_only(self, tmp_path):
        old = os.umask(0o022)
        try:
            TokenStore(tmp_path, account="acme").save(_token())
        finally:
            os.umask(old)
        for level in ("kas", "kas/accounts", "kas/accounts/acme"):
            assert stat.S_IMODE((tmp_path / level).stat().st_mode) == 0o700, level

    @pytest.mark.parametrize(
        "planted", ["kas/accounts", "kas/accounts/acme", "kas/accounts/acme/.vault"]
    )
    def test_a_planted_link_at_any_level_is_refused_and_nothing_crosses_it(self, tmp_path, planted):
        outside = tmp_path / "agent-readable"
        outside.mkdir()
        link = tmp_path / planted
        link.parent.mkdir(parents=True, exist_ok=True)
        make_dir_link(link, outside)
        store = TokenStore(tmp_path, account="acme")
        with pytest.raises(TokenStoreError):
            store.save(_token())
        with pytest.raises(TokenStoreError):
            store.holds_no_identity()
        with pytest.raises(TokenStoreError):
            store.load("builder_id")
        assert list(outside.iterdir()) == []

    def test_removing_an_id_never_added_creates_nothing(self, home):
        assert kas_accounts.remove("never-added") is False
        assert not (home / "kas").exists()

    @pytest.mark.skipif(
        not _POSIX,
        reason="Windows cannot rename a directory holding the open sign-out lock",
    )
    def test_removal_rechecks_the_levels_right_before_deleting(self, home, monkeypatch):
        kas_accounts.set_label("acme", "Acme")
        TokenStore(home, account="acme").save(_token())
        outside = home / "agent-readable"
        (outside / ".vault").mkdir(parents=True)
        (outside / ".vault" / "keep").write_text("x", encoding="utf-8")
        real_bump = TokenStore.bump_signout_generation

        def _bump_then_swap(self):
            real_bump(self)
            account_dir = home / "kas" / "accounts" / "acme"
            account_dir.rename(home / "moved-aside")
            make_dir_link(account_dir, outside)

        monkeypatch.setattr(TokenStore, "bump_signout_generation", _bump_then_swap)
        with pytest.raises(TokenStoreError):
            kas_accounts.remove("acme")
        assert (outside / ".vault" / "keep").is_file()
        assert kas_accounts.labels() == {"acme": "Acme"}

    def test_system_use_creates_no_kas_accounts_entry(self, tmp_path):
        store = TokenStore(tmp_path)
        store.save(_token())
        store.bump_signin_generation()
        store.with_signout_lock(lambda: None)
        store.mark_refresh_rejected("builder_id")
        store.bump_signout_generation()
        store.delete("builder_id")
        assert sorted(p.name for p in (tmp_path / "kas").iterdir()) == [
            ".vault",
            "refresh-builder_id.lock",
            "signed-in",
            "signed-out",
            "signout.lock",
        ]


class TestSystemFingerprintGolden:
    """With no named account the system fingerprint is what it was; a named sign-in
    beside it changes nothing."""

    #: The fingerprint of :func:`_fixture_token` with sign-in marker ``"g1"``. This PR
    #: leaves ``_identity_digest`` and ``vault_identity_claims`` as they are on the
    #: base, so this is the base's value; a change here moves every gateway's.
    GOLDEN = "25e17208f79ae1736c4bec898c7a9aea5218c9065eb42f1c035fefb834339a49"

    @staticmethod
    def _fixture_token() -> KasToken:
        return _token(
            identity="identity_center",
            provider="Enterprise",
            region="us-east-1",
            client_id="client-1",
            client_secret="secret-1",
        )

    def _fingerprint(self, home: Path) -> str:
        (home / "kas").mkdir(exist_ok=True)
        (home / "kas" / "signed-in").write_text("g1", encoding="utf-8")
        return bridge.vault_identity_fingerprint()

    def test_the_fingerprint_of_a_fixed_vault_is_pinned(self, home):
        TokenStore(home).save(self._fixture_token())
        assert self._fingerprint(home) == bridge._identity_digest(self._fixture_token(), "g1")
        assert self._fingerprint(home) == self.GOLDEN

    def test_a_named_sign_in_does_not_move_the_system_fingerprint(self, home):
        TokenStore(home).save(self._fixture_token())
        before = self._fingerprint(home)
        named = TokenStore(home, account="acme")
        named.bump_signin_generation()
        named.save(_token(identity="social", provider="Google"))
        assert self._fingerprint(home) == before


# ── config: one accessor, labels only ─────────────────────────────────────────


class TestLabels:
    def test_coercion_keeps_valid_labels_only(self):
        raw = {
            "labels": {
                "acme": " Acme ",
                "Bad": "x",
                "system": "s",
                "../x": "y",
                "e": "",
                "l": "x" * 65,
            },
            "default": "acme",
        }
        assert coerce_kas_accounts(raw) == {"labels": {"acme": "Acme"}}
        assert coerce_kas_accounts(None) == {} and coerce_kas_accounts({"labels": []}) == {}

    def test_set_label_round_trips_through_config_json(self, home):
        assert kas_accounts.labels() == {}
        kas_accounts.set_label("acme", "Acme (client)")
        assert kas_accounts.labels() == {"acme": "Acme (client)"}
        assert kas_accounts.exists("acme") and kas_accounts.exists("system")
        assert not kas_accounts.exists("corp")
        with pytest.raises(ValueError):
            kas_accounts.set_label("system", "x")

    def test_at_most_the_cap_of_named_accounts_is_kept_or_added(self, home, caplog):
        from kiro_crew.config.kas_accounts_field import MAX_NAMED_ACCOUNTS

        raw = {"labels": {f"a{n:02d}": "x" for n in range(MAX_NAMED_ACCOUNTS + 4)}}
        with caplog.at_level("WARNING", logger="kiro_crew.config.loader"):
            kept = coerce_kas_accounts(raw)["labels"]
        assert sorted(kept) == [f"a{n:02d}" for n in range(MAX_NAMED_ACCOUNTS)]
        assert "4 named account(s) past the limit of 16 were left out" in caplog.text
        for n in range(MAX_NAMED_ACCOUNTS):
            kas_accounts.set_label(f"a{n:02d}", "x")
        with pytest.raises(ValueError, match="at most"):
            kas_accounts.set_label("one-more", "x")
        kas_accounts.set_label("a00", "relabelled")
        assert kas_accounts.labels()["a00"] == "relabelled"
        assert "one-more" not in kas_accounts.labels()

    def test_a_config_that_cannot_be_written_is_a_coded_failure(self, home, monkeypatch, capsys):
        kas_accounts.set_label("acme", "Acme")

        def _refuse(**_kw):
            raise OSError("read-only file system")

        monkeypatch.setattr("kiro_crew.config.loader.update_config_locked", _refuse)
        with pytest.raises(kas_accounts.AccountsNotSaved):
            kas_accounts.set_label("corp", "Corp")
        from kiro_crew.config.loader_document import PendingEditBlocksSave

        def _pending(**_kw):
            raise PendingEditBlocksSave("a hand edit is waiting for review")

        monkeypatch.setattr("kiro_crew.config.loader.update_config_locked", _pending)
        assert _run("accounts", "remove", "acme") == 1
        assert "not fully removed" in capsys.readouterr().err
        monkeypatch.setattr("kiro_crew.config.loader.update_config_locked", _refuse)
        assert _run("login", "--account", "corp", "--label", "Corp") == 1
        assert "could not write the Kiro Crew config" in capsys.readouterr().err
        assert _run("accounts", "remove", "acme") == 1
        assert "not fully removed" in capsys.readouterr().err

    def test_the_cap_counts_labels_the_local_overlay_adds(self, home):
        import json

        from kiro_crew.config.kas_accounts_field import MAX_NAMED_ACCOUNTS

        local = {f"b{n:02d}": "x" for n in range(MAX_NAMED_ACCOUNTS)}
        (home / "config.local.json").write_text(
            json.dumps({"agent": {"kas_accounts": {"labels": local}}}), encoding="utf-8"
        )
        with pytest.raises(ValueError, match="at most"):
            kas_accounts.set_label("a-new", "New")
        assert sorted(kas_accounts.labels()) == sorted(local)

    def test_the_cap_is_rechecked_under_the_lock_over_the_merged_config(self, home, monkeypatch):
        import json

        from kiro_crew.config.kas_accounts_field import MAX_NAMED_ACCOUNTS

        local = {f"b{n:02d}": "x" for n in range(MAX_NAMED_ACCOUNTS - 1)}
        (home / "config.local.json").write_text(
            json.dumps({"agent": {"kas_accounts": {"labels": local}}}), encoding="utf-8"
        )
        kas_accounts.set_label("z-other", "Other")  # the add that won the race: 16 now
        real_labels = kas_accounts.labels
        reads: list[int] = []

        def _stale_first(*a, **kw):
            reads.append(1)
            return dict(local) if len(reads) == 1 else real_labels(*a, **kw)

        monkeypatch.setattr(kas_accounts, "labels", _stale_first)
        with pytest.raises(ValueError, match="at most"):
            kas_accounts.set_label("a-new", "New")
        assert sorted(real_labels()) == sorted([*local, "z-other"])

    def test_a_label_the_local_overlay_overrides_is_refused(self, home, capsys):
        import json

        (home / "config.local.json").write_text(
            json.dumps({"agent": {"kas_accounts": {"labels": {"acme": "Local"}}}}),
            encoding="utf-8",
        )
        assert _run("login", "--account", "acme", "--label", "Mine") == 1
        assert "config.local.json sets agent.kas_accounts" in capsys.readouterr().err

    def test_a_degraded_agent_section_is_unreadable_not_empty(self, home, monkeypatch):
        from kiro_crew.config.loader import KiroCrewConfig

        kas_accounts.set_label("acme", "Acme")
        real_load = KiroCrewConfig.load

        def _degraded(*a, **kw):
            cfg = real_load(*a, **kw)
            cfg._degraded_sections = frozenset({"agent"})
            assert "agent" in cfg.degraded_sections
            return cfg

        monkeypatch.setattr(KiroCrewConfig, "load", staticmethod(_degraded))
        with pytest.raises(kas_accounts.AccountsUnreadable):
            kas_accounts.labels()

    def test_an_unreadable_config_means_no_named_account(self, home, monkeypatch):
        def _boom():
            raise kas_accounts.AccountsUnreadable("broken")

        monkeypatch.setattr(kas_accounts, "labels", _boom)
        assert kas_accounts.exists("acme") is False
        for verb in ("login", "whoami", "logout"):
            assert _run(verb, "--account", "acme") == 1, verb
        assert TokenStore(home).holds_no_identity()


# ── hosts that do not offer named accounts ────────────────────────────────────


class TestNotOffered:
    @pytest.mark.parametrize(
        "detector,reason",
        [
            ("_machine_mode", "machine mode"),
            ("_workload_identity", "a workload-identity host"),
            ("_pod_host", "a pod that borrows its host's sign-in"),
            ("_lts", "the LTS build"),
        ],
    )
    def test_each_host_refuses_account(self, home, monkeypatch, capsys, detector, reason):
        kas_accounts.set_label("acme", "Acme")
        monkeypatch.setattr(kas_accounts, detector, lambda: True)
        assert kas_accounts.not_offered_reason() == reason
        for verb in (("login",), ("whoami",), ("logout",)):
            assert _run(*verb, "--account", "acme") == 2
            assert reason in capsys.readouterr().err

    def test_a_detector_that_fails_refuses(self, home, monkeypatch):
        def _boom():
            raise RuntimeError("probe broke")

        monkeypatch.setattr(kas_accounts, "_pod_host", _boom)
        assert kas_accounts.not_offered_reason() == "a pod that borrows its host's sign-in"

    def test_an_edition_start_url_is_refused_for_a_named_account(self, home, monkeypatch, capsys):
        kas_accounts.set_label("acme", "Acme")
        monkeypatch.setattr(kas_accounts, "edition_start_url", lambda url: True)
        code = _run(
            "login",
            "--account",
            "acme",
            "--provider",
            "idc",
            "--start-url",
            "https://acme.awsapps.com/start",
        )
        assert code == 2
        assert "not offered on this start URL" in capsys.readouterr().err

    @pytest.mark.parametrize(
        "typed",
        [
            "https://acme.awsapps.com/start",
            "acme.awsapps.com/start",
            "https://acme.awsapps.com/start/#/",
            "https://acme.awsapps.com",
            " https://acme.awsapps.com/start/ ",
        ],
    )
    def test_an_edition_start_url_is_matched_in_canonical_form(self, home, monkeypatch, typed):
        from kiro_crew.auth.login import endpoints

        edition = "https://acme.awsapps.com/start"
        monkeypatch.setattr(
            endpoints, "idc_profile", lambda url: object() if url == edition else None
        )
        assert kas_accounts.edition_start_url(typed) is True
        assert kas_accounts.edition_start_url("https://other.awsapps.com/start") is False
        assert kas_accounts.edition_start_url("not a url at all") is False

    def test_a_gateway_that_provisions_managed_boxes_is_not_refused(self, home, monkeypatch):
        monkeypatch.setattr("kiro_crew.managed_env.settings.lane_enabled", lambda: True)
        assert kas_accounts.not_offered_reason() == ""

    def test_a_refused_login_adds_no_account(self, home, monkeypatch, capsys):
        assert _run("login", "--account", "acme", "--label", "Acme", "--provider", "idc") == 2
        assert "requires --start-url" in capsys.readouterr().err
        monkeypatch.setattr(kas_accounts, "edition_start_url", lambda url: True)
        code = _run(
            "login",
            "--account",
            "acme",
            "--label",
            "Acme",
            "--provider",
            "idc",
            "--start-url",
            "https://acme.awsapps.com/start",
        )
        assert code == 2
        assert kas_accounts.labels() == {}
        assert _run("login", "--account", "acme", "--label", "A", "--region", "NOT_A_REGION") == 2
        assert "not an AWS region name" in capsys.readouterr().err
        code = _run(
            "login",
            "--account",
            "acme",
            "--label",
            "A",
            "--provider",
            "idc",
            "--start-url",
            "http://not-https.example/start",
        )
        assert code == 2
        assert kas_accounts.labels() == {}

    def test_the_remote_sign_in_path_names_no_account_and_reads_only_system(self, home):
        from kiro_crew.cloud import login_vault
        from kiro_crew.cloud.login_target import lapsed_local_vault_sign_in, local_vault_identity

        scripts = (
            login_vault.whoami_line(as_json=True),
            login_vault.whoami_line(as_json=False),
            login_vault.logout_lines(),
            login_vault.login_launch(log_path="/tmp/l", identity_provider="https://a/start"),
        )
        assert all("--account" not in script for script in scripts)
        kas_accounts.set_label("acme", "Acme")
        TokenStore(home, account="acme").save(_token())
        assert local_vault_identity() == {}
        TokenStore(home, account="acme").save(
            _token(identity="identity_center", expires_at=_FUTURE.replace(year=2000))
        )
        assert lapsed_local_vault_sign_in() == ""


# ── the CLI verbs ─────────────────────────────────────────────────────────────


class TestCli:
    def test_two_named_and_system_signed_in_and_one_signed_out(self, home, capsys):
        for account in ("acme", "corp"):
            kas_accounts.set_label(account, account.title())
            TokenStore(home, account=account).save(_token())
        TokenStore(home).save(_token())
        assert _run("logout", "--account", "acme") == 0
        assert "Signed out of Kiro account acme." in capsys.readouterr().out
        assert _run("whoami", "--account", "acme") == 1
        assert _run("whoami", "--account", "corp") == 0
        assert "Kiro account corp is signed in: BuilderId" in capsys.readouterr().out
        assert _run("whoami") == 0
        assert "Signed in to Kiro Crew: BuilderId" in capsys.readouterr().out

    def test_a_named_account_never_falls_back_to_the_system_vault(self, home, capsys):
        kas_accounts.set_label("acme", "Acme")
        TokenStore(home).save(_token())
        assert _run("whoami", "--account", "acme") == 1
        assert "Kiro account acme is not signed in." in capsys.readouterr().err
        kas_accounts.remove("acme")
        assert _run("whoami", "--account", "acme") == 2

    def test_an_unknown_or_malformed_account_is_refused(self, home, capsys):
        assert _run("whoami", "--account", "corp") == 2
        assert "no Kiro account 'corp'" in capsys.readouterr().err
        assert _run("logout", "--account", "../x") == 2
        assert "is not an account id" in capsys.readouterr().err
        assert not (home / "kas").exists()

    def test_login_adds_the_account_with_a_label_and_signs_into_its_vault(
        self, home, monkeypatch, capsys
    ):
        seen: dict = {}

        class _Fake:
            def __init__(self, store, *, still_exists=None):
                seen["account"], seen["still_exists"] = store.account, still_exists

            async def begin_device(self, provider, *, start_url="", region="", replaces=""):
                return {
                    "login_id": "L1",
                    "verification_uri_complete": "https://v/x",
                    "user_code": "ABCD-EFGH",
                    "expires_at": "soon",
                }

            async def poll_device(self, login_id, profile_arn=None):
                return {"status": "authorized", "provider": "BuilderId"}

            async def close(self):
                pass

        monkeypatch.setattr("kiro_crew.auth.service.KasLoginService", _Fake)
        monkeypatch.setattr(cli_kas_login, "POLL_INTERVAL_SECS", 0)
        assert _run("login", "--account", "acme") == 2
        assert "Add it with" in capsys.readouterr().err
        assert _run("login", "--account", "acme", "--label", "Acme") == 0
        assert kas_accounts.labels() == {"acme": "Acme"}
        assert seen["account"] == "acme" and seen["still_exists"]() is True
        kas_accounts.remove("acme")
        assert seen["still_exists"]() is False

    def test_a_linked_named_store_is_a_coded_failure_not_a_traceback(self, home, capsys):
        kas_accounts.set_label("acme", "Acme")
        outside = home / "agent-readable"
        outside.mkdir()
        (home / "kas" / "accounts").mkdir(parents=True)
        make_dir_link(home / "kas" / "accounts" / "acme", outside)
        # whoami reads an unreadable store as "not signed in", its answer on system too.
        assert _run("whoami", "--account", "acme") == 1
        capsys.readouterr()
        for verb in ("logout", "login"):
            assert _run(verb, "--account", "acme") == 1, verb
            assert "sign-in store of Kiro account acme cannot be used" in capsys.readouterr().err
        assert list(outside.iterdir()) == []

    def test_a_named_login_recovery_names_the_account(self, home, monkeypatch, capsys):
        class _Fake:
            def __init__(self, store, *, still_exists=None):
                pass

            async def begin_device(self, provider, *, start_url="", region="", replaces=""):
                return {
                    "login_id": "L1",
                    "verification_uri_complete": "https://v/x",
                    "user_code": "ABCD-EFGH",
                    "expires_at": "soon",
                }

            async def poll_device(self, login_id, profile_arn=None):
                return {
                    "status": "authorized",
                    "provider": "BuilderId",
                    "code": "previous_identity_not_removed",
                }

            async def close(self):
                pass

        monkeypatch.setattr("kiro_crew.auth.service.KasLoginService", _Fake)
        monkeypatch.setattr(cli_kas_login, "POLL_INTERVAL_SECS", 0)
        assert _run("login", "--account", "acme", "--label", "Acme") == 0
        assert "run `kirocrew kas logout --account acme`" in capsys.readouterr().err

    def test_accounts_list_and_remove(self, home, capsys):
        kas_accounts.set_label("acme", "Acme")
        kas_accounts.set_label("corp", "Corp")
        TokenStore(home, account="acme").save(_token())
        TokenStore(home).save(_token())
        assert _run("accounts", "list") == 0
        assert capsys.readouterr().out.splitlines() == [
            "acme\tAcme\tsigned in",
            "corp\tCorp\tnot signed in",
        ]
        assert _run("accounts", "remove", "acme") == 0
        assert "Removed Kiro account acme." in capsys.readouterr().out
        assert kas_accounts.labels() == {"corp": "Corp"}
        assert not (home / "kas" / "accounts" / "acme" / ".vault").exists()
        assert TokenStore(home).resolve() is not None
        assert _run("accounts", "remove", "acme") == 0
        assert "No Kiro account acme." in capsys.readouterr().out


# ── removal against a sign-in in flight ───────────────────────────────────────


class TestRemovalRace:
    def test_a_save_waiting_on_the_lock_rechecks_the_label_and_stores_nothing(self, home):
        kas_accounts.set_label("acme", "Acme")
        store = kas_accounts.store("acme")
        service = KasLoginService(store, still_exists=lambda: kas_accounts.exists("acme"))
        begun = store.signout_generation()
        result: dict = {}
        inside = threading.Event()

        def _save() -> None:
            result.update(asyncio.run(service._save_token(_token(), begun_gen=begun)))

        saver = threading.Thread(target=_save)

        def _remove_locked() -> None:
            inside.set()
            saver.start()
            # The save is now blocked on this same sign-out lock; drop the label
            # before letting it in, as remove() does.
            kas_accounts._update_config(kas_accounts._drop_label("acme"))

        store.with_signout_lock(_remove_locked)
        saver.join(timeout=30)
        assert inside.is_set() and not saver.is_alive()
        assert result == {"status": "error", "code": "signed_out_during_login"}
        assert store.resolve() is None

    def test_a_sign_in_begun_before_removal_cannot_bring_the_account_back(self, home):
        kas_accounts.set_label("acme", "Acme")
        store = kas_accounts.store("acme")
        service = KasLoginService(store, still_exists=lambda: kas_accounts.exists("acme"))
        begun = store.signout_generation()
        assert kas_accounts.remove("acme") is True
        result = asyncio.run(service._save_token(_token(), begun_gen=begun))
        assert result["code"] == "signed_out_during_login"
        assert store.resolve() is None
        # A re-added id does not take the earlier sign-in either: the marker moved.
        kas_accounts.set_label("acme", "Acme again")
        result = asyncio.run(service._save_token(_token(), begun_gen=begun))
        assert result["code"] == "signed_out_during_login"
        assert store.resolve() is None


# ── the dashboard routes ──────────────────────────────────────────────────────


class _Req:
    def __init__(self, app, body=None, query=None):
        self.app = app
        self._body = body
        self.query = query or {}
        self.path = "/api/kas-login"
        self._items = {"app": "", "user": "local-app"}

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


class _State:
    owner_id = ""


def _json(resp) -> dict:
    import json

    return json.loads(resp.body)


@pytest.fixture
def routes(home, monkeypatch):
    from kiro_crew.dashboard.handlers import kas_login

    class _Sel:
        def log_api_access(self, **_kw):
            pass

    monkeypatch.setattr(kas_login, "sel", lambda: _Sel())
    return kas_login


class TestRoutes:
    """The ``/api/kas-login/*`` routes take no account: they act on ``system`` only."""

    @pytest.mark.asyncio
    async def test_the_sign_in_routes_use_the_default_sign_in_only(self, routes, monkeypatch):
        kas_accounts.set_label("acme", "Acme")
        TokenStore(kas_accounts.data_home(), account="acme").save(_token())
        TokenStore(kas_accounts.data_home()).save(_token())

        async def _no_retire(_request):
            return None

        monkeypatch.setattr(routes, "_retire_runtimes_after_sign_out", _no_retire)
        monkeypatch.setattr(routes, "_close_browser_relay_crews", lambda: None)
        app = {"state": _State()}
        assert routes._service(_Req(app))._store.account == "system"
        resp = await routes.api_kas_login_logout(_Req(app, body={"identity": "builder_id"}))
        assert resp.status == 200
        assert TokenStore(kas_accounts.data_home()).resolve() is None
        assert TokenStore(kas_accounts.data_home(), account="acme").resolve() is not None
        assert not hasattr(routes, "_account_service")
