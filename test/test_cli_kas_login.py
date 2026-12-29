"""``kirocrew kas login | whoami | logout | route``: the vault sign-in from a shell.

These verbs are what the cloud sign-in runs on a bundle-route box over SSM, so their
OUTPUT is a contract: the device prompt must parse through ``parse_login_output``
(URL + ``code:`` line), ``whoami --format json`` through ``parse_whoami_output``,
``route`` must spell the constant the remote scripts compare against, and the exit
codes must follow kiro-cli's. The login service is faked at its class seam; nothing
here reaches an issuer.
"""

from __future__ import annotations

import argparse
import errno
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from kiro_crew import cli_kas, cli_kas_login, http_proxy
from kiro_crew.auth.store import KasToken, TokenStore
from kiro_crew.auth.whoami import START_URL_EXTRA_KEY
from kiro_crew.cloud import login_vault
from kiro_crew.cloud.login import parse_login_output
from kiro_crew.cloud.login_target import parse_whoami_output

_FUTURE = datetime(2099, 1, 1, tzinfo=timezone.utc)


def _parse(*argv: str) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="kirocrew kas")
    cli_kas.add_kas_parser(parser)
    return parser.parse_args(list(argv))


def _token(identity="builder_id", provider="BuilderId") -> KasToken:
    return KasToken(
        access_token="atk-secret",
        expires_at=_FUTURE,
        provider=provider,
        identity=identity,
        refresh_token="rtk-secret",
        profile_arn="arn:aws:kiro:us-east-1:1:profile/p1",
    )


@pytest.fixture
def home_store(tmp_path, monkeypatch) -> TokenStore:
    """Point the verbs' ``default_token_store`` at a vault under tmp_path."""
    from kiro_crew.auth import bridge

    store = TokenStore(tmp_path)
    monkeypatch.setattr(bridge, "default_token_store", lambda: store)
    return store


class TestParser:
    def test_the_sign_in_verbs_are_reachable_under_kas(self):
        args = _parse("login", "--provider", "idc", "--start-url", "https://a.b/start")
        assert (args.kas_action, args.provider, args.start_url) == (
            "login",
            "idc",
            "https://a.b/start",
        )
        assert _parse("login").provider == "builder_id"
        assert _parse("whoami", "--format", "json").format == "json"
        assert _parse("logout").kas_action == "logout"
        assert _parse("route").kas_action == "route"

    def test_the_usage_line_names_every_verb(self, capsys):
        assert cli_kas.kas_cmd(argparse.Namespace(kas_action=None)) == 2
        err = capsys.readouterr().err
        for verb in ("login", "whoami", "logout", "route"):
            assert verb in err


class TestRoute:
    def test_the_spelling_the_remote_scripts_compare_against(self):
        """The box prints it, the SSM script tests ``$KC_ROUTE`` against it: one constant."""
        assert cli_kas_login.ROUTE_KAS_BUNDLE == login_vault.ROUTE_KAS_BUNDLE
        assert cli_kas_login.ROUTE_KAS_BUNDLE != cli_kas_login.ROUTE_KIRO_CLI
        # The "unknown" exit must stay apart from argparse's 2 (verb absent) and the
        # shell's 127 (kirocrew absent), which the remote scripts read as "no answer".
        assert cli_kas_login.ROUTE_UNKNOWN_EXIT == login_vault.ROUTE_UNKNOWN_EXIT
        assert cli_kas_login.ROUTE_UNKNOWN_EXIT not in (0, 2, 127)
        # A no-action `kas` call is argparse's 2 territory, never the unknown exit.
        assert cli_kas.kas_cmd(argparse.Namespace(kas_action=None)) == 2

    @pytest.mark.parametrize(
        "backend, bundle, expected",
        [
            ("kas", True, "kas-bundle"),
            # A saved agent.kas_bundle is ignored: KAS always runs Crew's own engine.
            ("kas", False, "kas-bundle"),
            # No harness runs kiro-cli, so Crew owns the Kiro sign-in on any default.
            ("kiro", True, "kas-bundle"),
            ("claude", True, "kas-bundle"),
        ],
    )
    def test_route_prints_the_owner(self, monkeypatch, capsys, backend, bundle, expected):
        from kiro_crew.config.loader import KiroCrewConfig

        class _Agent:
            acp_backend = backend
            kas_bundle = bundle

        class _Cfg:
            agent = _Agent()

        monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls: _Cfg()))
        assert cli_kas.kas_cmd(_parse("route")) == 0
        assert capsys.readouterr().out.strip() == expected

    def test_an_unreadable_config_is_a_readable_error_not_kiro_cli(self, monkeypatch, capsys):
        """Printed from this verb, a silent `kiro-cli` would send a bundle-route box
        down a branch it cannot run; the owner is UNKNOWN and the verb says why."""
        from kiro_crew.config.loader import KiroCrewConfig

        def _boom(cls):
            raise ValueError("Expecting value: line 1 column 1")

        monkeypatch.setattr(KiroCrewConfig, "load", classmethod(_boom))
        assert cli_kas.kas_cmd(_parse("route")) == cli_kas_login.ROUTE_UNKNOWN_EXIT == 1
        out = capsys.readouterr()
        assert out.out == ""
        assert "could not read the Kiro Crew config" in out.err
        assert "Expecting value" in out.err
        assert "fix the config" in out.err

    @pytest.mark.parametrize("flag", ["_base_unreadable", "_overlay_unreadable"])
    def test_a_degraded_load_is_refused_the_same_way(self, monkeypatch, capsys, flag):
        """The loader does not raise on a malformed config.json: it returns DEFAULTS
        with a flag set. Defaults say "kiro-cli" about a host that may be on the
        bundle route, and a sign-out acting on that would empty the wrong store."""
        from kiro_crew.config.loader import KiroCrewConfig

        class _Agent:
            acp_backend = "kas"
            kas_bundle = True

        class _Cfg:
            agent = _Agent()
            _base_unreadable = False
            _overlay_unreadable = False

        cfg = _Cfg()
        setattr(cfg, flag, True)
        monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls: cfg))
        assert cli_kas.kas_cmd(_parse("route")) == 1
        out = capsys.readouterr()
        assert out.out == ""
        assert "unparseable" in out.err
        assert ("config.json" if flag == "_base_unreadable" else "config.local.json") in out.err


class TestWhoami:
    def test_signed_out_exits_one_like_kiro_cli(self, home_store, capsys):
        assert cli_kas.kas_cmd(_parse("whoami", "--format", "json")) == 1
        out = capsys.readouterr()
        assert out.out == ""
        assert "Not signed in" in out.err

    def test_signed_out_with_the_key_as_the_sign_in_names_the_key(
        self, home_store, capsys, monkeypatch
    ):
        """The key is no stored sign-in: the answer and exit code stay, the text form
        adds what the engine runs on, and the JSON form (parsed by callers) adds nothing."""
        from kiro_crew.agent_sdk import engine_sign_in

        keyed = engine_sign_in.EngineSignIn(engine_sign_in.API_KEY, "key-id")
        monkeypatch.setattr(engine_sign_in, "engine_sign_in", lambda *a, **k: keyed)
        assert cli_kas.kas_cmd(_parse("whoami")) == 1
        out = capsys.readouterr()
        assert out.out == ""
        assert "Not signed in to Kiro Crew." in out.err
        assert "Kiro Agent signs in with KIRO_API_KEY" in out.err
        assert cli_kas.kas_cmd(_parse("whoami", "--format", "json")) == 1
        out = capsys.readouterr()
        assert out.out == "" and "KIRO_API_KEY" not in out.err

    def test_json_parses_through_the_cloud_whoami_parser(self, home_store, capsys):
        home_store.save(_token())
        assert cli_kas.kas_cmd(_parse("whoami", "--format", "json")) == 0
        out = capsys.readouterr().out
        assert parse_whoami_output(out) == {"account_type": "BuilderId"}
        assert "atk-secret" not in out and "rtk-secret" not in out

    def test_text_names_the_kind_and_never_the_token(self, home_store, capsys):
        home_store.save(_token("social", "Google"))
        assert cli_kas.kas_cmd(_parse("whoami")) == 0
        out = capsys.readouterr().out
        assert "SocialGoogle" in out
        assert "atk-secret" not in out and "rtk-secret" not in out

    def test_text_names_the_profile_arn_and_json_carries_none(self, home_store, capsys):
        token = _token("identity_center", "Enterprise")
        token.extra[START_URL_EXTRA_KEY] = "https://acme.awsapps.com/start"
        home_store.save(token)
        assert cli_kas.kas_cmd(_parse("whoami")) == 0
        lines = f"  start URL: https://acme.awsapps.com/start\n  profile:   {token.profile_arn}\n"
        assert lines in capsys.readouterr().out
        assert cli_kas.kas_cmd(_parse("whoami", "--format", "json")) == 0
        assert token.profile_arn not in capsys.readouterr().out


class TestLogout:
    def test_signed_out_is_a_clean_no_op_that_still_moves_the_generation(self, home_store, capsys):
        """A dashboard login may be pending over an empty vault; this sign-out must
        still refuse it when its code is approved, so the generation moves."""
        before = home_store.signout_generation()
        assert cli_kas.kas_cmd(_parse("logout")) == 0
        assert "nothing to sign out" in capsys.readouterr().out
        assert home_store.signout_generation() != before

    @pytest.mark.parametrize("stored", [False, True], ids=["empty-vault", "stored-sign-in"])
    def test_logout_says_the_key_still_signs_in_and_how_to_stop_it(
        self, home_store, capsys, monkeypatch, stored
    ):
        """RED on main: with the key as the built-in engine's sign-in after the
        sign-out, the verb said only "nothing to sign out" or "Signed out"."""
        from kiro_crew.agent_sdk import engine_sign_in

        keyed = engine_sign_in.EngineSignIn(engine_sign_in.API_KEY, "key-id")
        monkeypatch.setattr(engine_sign_in, "engine_sign_in", lambda *a, **k: keyed)
        if stored:
            home_store.save(_token())
        assert cli_kas.kas_cmd(_parse("logout")) == 0
        out = capsys.readouterr().out
        assert "Kiro Agent signs in with KIRO_API_KEY, so new chats run on the key" in out
        assert "`kirocrew config set agent.kas_api_key_sign_in false`" in out

    def test_logout_off_the_built_in_engine_names_no_key(self, home_store, capsys, monkeypatch):
        """On kiro-cli's relay the key reaches kiro-cli whatever the setting says, so
        the stop advice would be wrong there even when the bare key check says yes."""
        from types import SimpleNamespace

        from kiro_crew.agent_sdk import kas_bundle
        from kiro_crew.auth import bridge

        monkeypatch.setenv("KIRO_API_KEY", "FAKE-key-never-shown")
        monkeypatch.setattr(bridge, "api_key_sign_in_applies", lambda environ, **k: True)
        monkeypatch.setattr(kas_bundle, "kas_route", lambda *a, **k: SimpleNamespace(bundle=False))
        assert cli_kas.kas_cmd(_parse("logout")) == 0
        assert "KIRO_API_KEY" not in capsys.readouterr().out

    def test_logout_empties_every_slot(self, home_store, capsys):
        home_store.save(_token())
        home_store.save(_token("social", "Google"))
        assert cli_kas.kas_cmd(_parse("logout")) == 0
        assert home_store.resolve() is None
        assert "Signed out" in capsys.readouterr().out

    def test_logout_over_a_store_the_os_refuses_fails_loudly(self, home_store, capsys, monkeypatch):
        """macOS refusing secrets.enc must not read as an empty vault and a
        successful sign-out while the credential stays on disk."""
        import os
        from pathlib import Path

        home_store.save(_token())
        store_path = os.fspath(home_store._vault._store_path)
        real_stat = os.stat

        def _stat(path, *args, **kwargs):
            if os.fspath(path) == store_path:
                raise PermissionError(errno.EPERM, "Operation not permitted", store_path)
            return real_stat(path, *args, **kwargs)

        with monkeypatch.context() as mp:
            mp.setattr(os, "stat", _stat)
            # CPython 3.14's Path.exists: False on any OSError.
            mp.setattr(Path, "exists", lambda self, **_: os.path.exists(self))
            assert cli_kas.kas_cmd(_parse("logout")) == 1
        err = capsys.readouterr().err
        assert "sign-out did not complete" in err
        assert "Operation not permitted" in err
        assert home_store.resolve() is not None


class _FakeService:
    """Scripted stand-in for KasLoginService: begin answers once, poll replays a list."""

    polls: list[dict] = []
    begun: list[dict] = []
    picks: list[str | None] = []
    closed = 0

    def __init__(self, store):
        self.store = store

    async def begin_device(self, provider, *, start_url="", region="", replaces=""):
        from kiro_crew.auth.login.builder_id import StartUrlRejectedError
        from kiro_crew.auth.service import InvalidStartUrlError

        _FakeService.begun.append(
            {"provider": provider, "start_url": start_url, "region": region, "replaces": replaces}
        )
        if start_url.startswith("http://"):
            raise InvalidStartUrlError("Start URL must use https.")
        if "wrong-region" in start_url:
            raise StartUrlRejectedError("This usually means the region is wrong.")
        return {
            "login_id": "lid-1",
            "user_code": "WXYZ-1234",
            "verification_uri_complete": "https://device.sso.us-east-1.amazonaws.com/?user_code=WXYZ-1234",
            "expires_at": "2099-01-01T00:00:00+00:00",
        }

    async def poll_device(self, login_id, profile_arn=None):
        assert login_id == "lid-1"
        _FakeService.picks.append(profile_arn)
        return _FakeService.polls.pop(0)

    async def close(self):
        _FakeService.closed += 1


@pytest.fixture
def fake_service(monkeypatch):
    from kiro_crew.auth import service

    _FakeService.polls = []
    _FakeService.begun = []
    _FakeService.picks = []
    _FakeService.closed = 0
    monkeypatch.setattr(service, "KasLoginService", _FakeService)
    # No real waiting between polls: the cadence is the issuer's concern, not this test's.
    monkeypatch.setattr(cli_kas_login, "POLL_INTERVAL_SECS", 0)
    # No read of the test host's own proxy settings.
    monkeypatch.setattr(http_proxy, "sys", SimpleNamespace(platform="linux"))
    return _FakeService


class TestLogin:
    def test_the_prompt_parses_like_kiro_cli_output(self, home_store, fake_service, capsys):
        fake_service.polls = [
            {"status": "pending"},
            {"status": "authorized", "provider": "BuilderId"},
        ]
        assert cli_kas.kas_cmd(_parse("login")) == 0
        out = capsys.readouterr().out
        prompt = parse_login_output(out)
        assert prompt.url == "https://device.sso.us-east-1.amazonaws.com/?user_code=WXYZ-1234"
        assert prompt.code == "WXYZ-1234"
        assert not prompt.already_logged_in
        assert "Signed in to Kiro Crew" in out
        assert fake_service.closed == 1
        assert fake_service.begun == [
            {"provider": "builder_id", "start_url": "", "region": "", "replaces": ""}
        ]

    def test_a_profile_choice_uses_the_selected_profile_without_a_prompt(
        self, home_store, fake_service, capsys, monkeypatch
    ):
        """The terminal never asks: it sends ``selected`` back and names the profile."""
        monkeypatch.setattr("sys.stdin", None)
        profiles = [
            {"arn": "arn:p/first", "name": "First", "region": "us-east-1"},
            {"arn": "arn:p/current", "name": "Team B", "region": "eu-central-1"},
        ]
        fake_service.polls = [
            {"status": "pending"},
            {"status": "choose_profile", "profiles": profiles, "selected": "arn:p/current"},
            {"status": "authorized", "provider": "Enterprise"},
        ]
        args = _parse("login", "--provider", "idc", "--start-url", "https://acme.awsapps.com/start")
        assert cli_kas.kas_cmd(args) == 0
        assert fake_service.picks == [None, None, "arn:p/current"]
        lines = capsys.readouterr().out.splitlines()
        code_lines = [i for i, line in enumerate(lines) if line.startswith("code: ")]
        assert len(code_lines) == 1
        assert parse_login_output("\n".join(lines)).code == "WXYZ-1234"
        [used] = [i for i, line in enumerate(lines) if "Kiro profile" in line]
        assert used > code_lines[0]
        assert lines[used] == (
            "Using Kiro profile 'Team B'. To choose another profile, sign out and sign in "
            "again from the dashboard."
        )
        assert "Signed in to Kiro Crew" in lines[-1]

    def test_an_idc_login_forwards_its_start_url_and_region(self, home_store, fake_service):
        fake_service.polls = [{"status": "authorized", "provider": "Enterprise"}]
        args = _parse(
            "login",
            "--provider",
            "idc",
            "--start-url",
            "https://acme.awsapps.com/start",
            "--region",
            "eu-west-1",
        )
        assert cli_kas.kas_cmd(args) == 0
        assert fake_service.begun[0]["start_url"] == "https://acme.awsapps.com/start"
        assert fake_service.begun[0]["region"] == "eu-west-1"

    @pytest.mark.parametrize(
        "argv, stored, line",
        [
            ((), "BuilderId", "Signed in to Kiro Crew with AWS Builder ID."),
            (
                ("--provider", "idc", "--start-url", "acme.awsapps.com"),
                "Enterprise",
                "Signed in to Kiro Crew with IAM Identity Center (https://acme.awsapps.com/start).",
            ),
            (("--provider", "google"), "Google", "Signed in to Kiro Crew with Google."),
            (("--provider", "github"), "Github", "Signed in to Kiro Crew with GitHub."),
        ],
    )
    def test_the_confirmation_names_the_sign_in_method_in_plain_words(
        self, home_store, fake_service, capsys, argv, stored, line
    ):
        fake_service.polls = [{"status": "authorized", "provider": stored}]
        assert cli_kas.kas_cmd(_parse("login", *argv)) == 0
        out = capsys.readouterr().out
        assert line in out.splitlines()

    @pytest.mark.parametrize(
        "start_url, reason",
        [
            # Refused by Crew before AWS is called.
            ("http://acme.awsapps.com/start", "Start URL must use https."),
            # Refused by AWS: still the user's input to fix, not a service failure.
            ("https://wrong-region.awsapps.com/start", "the region is wrong"),
        ],
    )
    def test_an_unusable_start_url_is_a_usage_error_naming_why(
        self, home_store, fake_service, capsys, start_url, reason
    ):
        args = _parse("login", "--provider", "idc", "--start-url", start_url)
        assert cli_kas.kas_cmd(args) == 2
        err = capsys.readouterr().err
        assert reason in err
        assert "service refused" not in err

    def test_an_idc_login_without_a_start_url_is_a_usage_error(self, home_store, fake_service):
        assert cli_kas.kas_cmd(_parse("login", "--provider", "idc")) == 2
        assert fake_service.begun == []

    def test_a_start_url_without_idc_warns_and_signs_in_as_builder_id(
        self, home_store, fake_service, capsys
    ):
        # main accepts this line: begin_device hardcodes the Builder ID URL and
        # signs in as Builder ID, dropping the start URL. Keep that (exit 0), but
        # say the start URL was ignored rather than dropping it silently.
        fake_service.polls = [{"status": "authorized", "provider": "BuilderId"}]
        args = _parse("login", "--start-url", "https://acme.awsapps.com/start")
        assert cli_kas.kas_cmd(args) == 0
        err = capsys.readouterr().err
        assert "ignoring --start-url" in err
        # The sign-in still ran, as builder_id.
        assert fake_service.begun[0]["provider"] == "builder_id"

    def test_a_region_with_a_social_provider_warns_and_proceeds(
        self, home_store, fake_service, capsys
    ):
        fake_service.polls = [{"status": "authorized", "provider": "Google"}]
        args = _parse("login", "--provider", "google", "--region", "us-west-2")
        assert cli_kas.kas_cmd(args) == 0
        err = capsys.readouterr().err
        assert "ignoring --region" in err
        assert fake_service.begun[0]["provider"] == "google"

    @pytest.mark.parametrize("provider", ["builder_id", "google", "github"])
    def test_an_lts_build_starts_no_personal_sign_in(
        self, home_store, fake_service, capsys, monkeypatch, provider
    ):
        """The LTS checks refuse a Builder ID or social vault sign-in, so the verb's
        default (builder_id) must not store one; it names the company SSO command."""
        monkeypatch.setattr("kiro_crew.edition.EDITION", "lts")
        assert cli_kas.kas_cmd(_parse("login", "--provider", provider)) == 2
        err = capsys.readouterr().err
        assert "IAM Identity Center" in err
        assert "kas login --provider idc --start-url" in err
        assert fake_service.begun == []

    def test_an_lts_build_still_starts_company_sso(self, home_store, fake_service, monkeypatch):
        monkeypatch.setattr("kiro_crew.edition.EDITION", "lts")
        fake_service.polls = [{"status": "authorized", "provider": "Enterprise"}]
        args = _parse("login", "--provider", "idc", "--start-url", "https://acme.awsapps.com/start")
        assert cli_kas.kas_cmd(args) == 0
        assert [b["provider"] for b in fake_service.begun] == ["idc"]

    def test_a_live_sign_in_answers_already_signed_in(self, home_store, fake_service, capsys):
        """kiro-cli ignores a login over a live session; so does this, in words the
        cloud sign-in reads as ``already_logged_in`` and then verifies the identity of."""
        home_store.save(_token())
        assert cli_kas.kas_cmd(_parse("login")) == 0
        out = capsys.readouterr().out
        assert parse_login_output(out).already_logged_in
        assert fake_service.begun == []

    def test_a_lapsed_slot_is_named_as_the_one_this_login_replaces(self, home_store, fake_service):
        """A stale higher-priority slot would outrank the fresh sign-in at resolve time."""
        lapsed = KasToken(
            access_token="old",
            expires_at=datetime(2000, 1, 1, tzinfo=timezone.utc),
            provider="ExternalIdp",
            identity="external_idp",
            refresh_token=None,
        )
        home_store.save(lapsed)
        fake_service.polls = [{"status": "authorized", "provider": "BuilderId"}]
        assert cli_kas.kas_cmd(_parse("login")) == 0
        assert fake_service.begun[0]["replaces"] == "external_idp"

    def test_an_expired_code_is_a_failure_with_the_remedy(self, home_store, fake_service, capsys):
        fake_service.polls = [{"status": "expired"}]
        assert cli_kas.kas_cmd(_parse("login")) == 1
        assert "expired" in capsys.readouterr().err

    def test_a_lost_connection_while_polling_is_a_line_not_a_traceback(
        self, home_store, fake_service, capsys, monkeypatch
    ):
        import aiohttp

        async def _drop(self, login_id, profile_arn=None):
            raise aiohttp.ClientConnectionError("connection reset")

        monkeypatch.setattr(fake_service, "poll_device", _drop)
        assert cli_kas.kas_cmd(_parse("login")) == 1
        err = capsys.readouterr().err
        assert "lost contact with the sign-in service" in err
        assert "Traceback" not in err

    def test_an_unreachable_sign_in_service_names_the_host_and_the_cause(
        self, home_store, fake_service, capsys, monkeypatch
    ):
        """aiohttp's ``ssl:default [Multiple exceptions: [Errno 111] ...]`` is Python
        internals: the user reads the host, the cause in plain words and what to do."""
        import aiohttp

        async def _refused(self, provider, **kwargs):
            key = SimpleNamespace(host="oidc.us-east-1.amazonaws.com", port=443, ssl=True)
            both = "Multiple exceptions: [Errno 111] Connect call failed ('::1', 443, 0, 0)"
            raise aiohttp.ClientConnectorError(
                key, ConnectionRefusedError(errno.ECONNREFUSED, both)
            )

        monkeypatch.setattr(fake_service, "begin_device", _refused)
        assert cli_kas.kas_cmd(_parse("login")) == 1
        assert capsys.readouterr().err == (
            "❌ could not reach the sign-in service (oidc.us-east-1.amazonaws.com): "
            "connection refused.\n"
            "   Nothing was stored. Check your network connection, then run the command again.\n"
        )

    def test_a_proxy_that_cannot_be_used_is_named_instead_of_the_network(
        self, home_store, fake_service, capsys, monkeypatch
    ):
        async def _refused(self, provider, **kwargs):
            raise http_proxy.ProxyUnavailable("socks5://alice:secret@proxy.example:1080")

        monkeypatch.setattr(fake_service, "begin_device", _refused)
        assert cli_kas.kas_cmd(_parse("login")) == 1
        assert capsys.readouterr().err == (
            "❌ could not reach the sign-in service: Proxy configured but the HTTP clients "
            "cannot use it: socks5://proxy.example:1080; set an HTTP or HTTPS proxy.\n"
            "   Nothing was stored. Then run the command again.\n"
        )

    @pytest.mark.parametrize("step", ["begin_device", "poll_device"])
    @pytest.mark.parametrize(
        "platform, reader, name",
        [
            ("win32", "_pac_script_url", "Windows"),
            ("darwin", "_macos_pac_script_url", "macOS"),
        ],
    )
    def test_a_proxy_set_only_by_a_setup_script_is_named_instead_of_the_network(
        self, home_store, fake_service, capsys, monkeypatch, step, platform, reader, name
    ):
        import aiohttp

        async def _drop(self, *_args, **_kwargs):
            raise aiohttp.ClientConnectionError("boom")

        monkeypatch.setattr(fake_service, step, _drop)
        monkeypatch.setattr(http_proxy, "sys", SimpleNamespace(platform=platform))
        monkeypatch.setattr(http_proxy, "proxy_environment", dict)
        monkeypatch.setattr(http_proxy, "_system_proxies", dict)
        monkeypatch.setattr(http_proxy, reader, lambda: "http://pac.example/proxy.pac")
        assert cli_kas.kas_cmd(_parse("login")) == 1
        err = capsys.readouterr().err
        assert err.endswith(
            f": boom.\n   Nothing was stored. {name} proxy: only a setup script (PAC) is set, "
            "which Kiro Crew cannot run, so it connects directly; if this network needs a "
            "proxy, set HTTPS_PROXY to the proxy the script returns and NO_PROXY to the "
            "hosts it sends direct. Then run the command again.\n"
        )
        assert "Check your network connection" not in err

    def test_a_connect_timeout_keeps_the_host_its_text_names(
        self, home_store, fake_service, capsys, monkeypatch
    ):
        """aiohttp's connect timeout carries no ``host``; its text is the one place that
        names the host, so it stays the reason instead of a bare ``timed out``."""
        import aiohttp

        url = "https://oidc.us-east-1.amazonaws.com/client/register"

        async def _slow(self, provider, **kwargs):
            raise aiohttp.ConnectionTimeoutError(f"Connection timeout to host {url}")

        monkeypatch.setattr(fake_service, "begin_device", _slow)
        assert cli_kas.kas_cmd(_parse("login")) == 1
        assert capsys.readouterr().err.startswith(
            f"❌ could not reach the sign-in service: Connection timeout to host {url}.\n"
        )

    def test_a_sign_out_during_the_login_is_a_line_not_a_traceback(
        self, home_store, fake_service, capsys, monkeypatch
    ):
        from kiro_crew.auth.service import UnknownLoginError

        async def _gone(self, login_id, profile_arn=None):
            raise UnknownLoginError(login_id)

        monkeypatch.setattr(fake_service, "poll_device", _gone)
        assert cli_kas.kas_cmd(_parse("login")) == 1
        err = capsys.readouterr().err
        assert "cancelled by a sign-out" in err
        assert "Traceback" not in err

    def test_a_store_failure_is_a_failure_naming_its_code(self, home_store, fake_service, capsys):
        fake_service.polls = [{"status": "error", "code": "token_store_failed"}]
        assert cli_kas.kas_cmd(_parse("login")) == 1
        assert "token_store_failed" in capsys.readouterr().err

    @pytest.mark.parametrize(
        "code, says",
        [
            (
                "no_kiro_profile",
                "This account has no Kiro profile, so it can't run chats. "
                "Sign in with an account that has a Kiro subscription.",
            ),
            ("profile_lookup_failed", "The Kiro profile lookup failed. Run the command again."),
        ],
    )
    def test_a_profile_failure_prints_the_cards_plain_text(
        self, home_store, fake_service, capsys, code, says
    ):
        fake_service.polls = [{"status": "error", "code": code}]
        assert cli_kas.kas_cmd(_parse("login")) == 1
        err = capsys.readouterr().err
        assert says in err
        assert "Nothing was stored." in err
        if code == "profile_lookup_failed":
            assert "no Kiro profile" not in err

    def test_a_rate_limited_lookup_prints_its_own_line_and_not_a_failed_sign_in(
        self, home_store, fake_service, capsys
    ):
        fake_service.polls = [
            {
                "status": "error",
                "code": "profile_lookup_throttled",
                "refusal": {"status": 400, "type": "ThrottlingException"},
            }
        ]
        assert cli_kas.kas_cmd(_parse("login")) == 1
        err = capsys.readouterr().err.strip()
        assert len(err.splitlines()) == 1
        assert "(HTTP 400, ThrottlingException)" in err
        assert "too many requests" in err
        assert "Nothing is wrong with your account." in err
        assert "again later" in err
        assert "code:" not in err.lower()
        assert "sign-in failed" not in err

    def test_a_rate_limited_lookup_with_no_status_prints_no_empty_brackets(
        self, home_store, fake_service, capsys
    ):
        fake_service.polls = [{"status": "error", "code": "profile_lookup_throttled"}]
        assert cli_kas.kas_cmd(_parse("login")) == 1
        err = capsys.readouterr().err.strip()
        assert len(err.splitlines()) == 1
        assert "(" not in err and "{detail}" not in err

    @pytest.mark.parametrize(
        "refusal",
        [
            {"status": 400, "type": "AccessDeniedException"},
            {"status": 503, "type": "InternalServerException"},
            {"status": 200},
        ],
        ids=["refused", "error-of-its-own", "unreadable"],
    )
    def test_a_lookup_kiro_answered_prints_one_line_with_the_status_and_the_type(
        self, home_store, fake_service, capsys, refusal
    ):
        fake_service.polls = [
            {"status": "error", "code": "profile_lookup_failed", "refusal": refusal}
        ]
        assert cli_kas.kas_cmd(_parse("login")) == 1
        err = capsys.readouterr().err.strip()
        assert err == cli_kas_login._refusal_line(refusal)
        assert len(err.splitlines()) == 1
        assert f"HTTP {refusal['status']}" in err
        assert refusal.get("type", "") in err
        assert "code:" not in err.lower()

    @pytest.mark.parametrize("refusal", [None, {"status": 302}, {"status": "400"}, "400"])
    def test_a_lookup_with_no_answer_to_show_has_no_line_of_its_own(self, refusal):
        assert cli_kas_login._refusal_line(refusal) == ""

    def test_only_one_code_line_is_printed(self, home_store, fake_service, capsys):
        """``parse_login_output`` takes the FIRST ``code: ...`` match, so the waiting
        line must not read as a second code."""
        fake_service.polls = [{"status": "authorized", "provider": "BuilderId"}]
        cli_kas.kas_cmd(_parse("login"))
        out = capsys.readouterr().out
        assert out.lower().count("code:") == 1
