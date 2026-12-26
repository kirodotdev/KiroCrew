"""Kiro Crew copies kiro-cli's Kiro sign-in into its own, by itself, once per install.

kiro-cli's store is a real SQLite file and the vault a real ``TokenStore``, both
in the test's temporary directory. The start conditions that are not about the
vault (default data home, edition context, a chat that needs a sign-in) hold by
default; each test that is about one of them turns it off.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from kiro_crew.agent_sdk import kas_bundle as kas_bundle_module
from kiro_crew.auth import kiro_cli_adopt as adopt
from kiro_crew.auth.store import KasToken, TokenStore

_ARN = "arn:aws:codewhisperer:us-east-1:123456789012:profile/ABCDEFGHIJKL"
_COMPANY = "https://company.awsapps.com/start"
_HOST = "company.awsapps.com"
_BUILDER_ID = "https://view.awsapps.com/start"

# The real answers, before the fixture below replaces them for every test.
_REAL_EDITION_CONTEXT_READY = adopt._edition_context_ready
_REAL_CHAT_NEEDS_SIGN_IN = kas_bundle_module.chat_needs_sign_in


@pytest.fixture(autouse=True)
def _own_sel_root(sel_private_root):
    """Each read is audited before it is used; a private SEL root has no other writer."""
    yield


@pytest.fixture(autouse=True)
def _this_start_may_copy(_floor_monkeypatch: pytest.MonkeyPatch):
    _floor_monkeypatch.setattr("kiro_crew.edition.is_lts", lambda: False)
    _floor_monkeypatch.setattr("kiro_crew.workload_identity.active", lambda *a, **k: False)
    _floor_monkeypatch.setattr("kiro_crew.pod_host_sign_in.active", lambda: False)
    _floor_monkeypatch.setattr(
        "kiro_crew.agent_sdk.kas_machine.configured_machine_auth", lambda: None
    )
    _floor_monkeypatch.setattr("kiro_crew.beacon.is_default_home", lambda: True)
    _floor_monkeypatch.setattr(adopt, "_edition_context_ready", lambda: True)
    _floor_monkeypatch.setattr("kiro_crew.agent_sdk.kas_bundle.chat_needs_sign_in", lambda: True)
    _floor_monkeypatch.setattr(adopt, "edition_manages", lambda start_url: False)
    _floor_monkeypatch.setattr(
        "kiro_crew.agent_sdk.kas_bundle.kiro_cli_identity_store_is_relocated", lambda: False
    )


@pytest.fixture(name="vault")
def vault_fixture(tmp_path: Path) -> TokenStore:
    return TokenStore(tmp_path / "vault")


@pytest.fixture(name="kiro_cli")
def kiro_cli_fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    path = tmp_path / "kiro-cli" / "data.sqlite3"
    monkeypatch.setattr(adopt, "_store_path", lambda: path)

    def write(
        *,
        prefix: str = "kirocli",
        start_url: str = _COMPANY,
        profile_arn: str | None = _ARN,
        refresh_token: str | None = "cli-refresh",
        registration: bool = True,
        registration_flow: str = "DeviceCode",
        secret_expires: str = "2099-01-01T00:00:00Z",
        scopes: list[str] | None = None,
        region: str = "us-east-1",
        expires_in: timedelta = timedelta(hours=1),
        live_social: bool = False,
    ) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            path.unlink()
        con = sqlite3.connect(path)
        with con:
            con.execute("CREATE TABLE auth_kv (key TEXT PRIMARY KEY, value TEXT)")
            con.execute("CREATE TABLE state (key TEXT PRIMARY KEY, value TEXT)")
            token = {
                "access_token": "cli-access",
                "expires_at": (datetime.now(timezone.utc) + expires_in).isoformat(),
                "region": region,
                "start_url": start_url,
                "oauth_flow": "device_code",
                "scopes": scopes or ["codewhisperer:completions"],
            }
            if refresh_token is not None:
                token["refresh_token"] = refresh_token
            con.execute(
                "INSERT INTO auth_kv VALUES (?, ?)", (f"{prefix}:odic:token", json.dumps(token))
            )
            if registration:
                con.execute(
                    "INSERT INTO auth_kv VALUES (?, ?)",
                    (
                        f"{prefix}:odic:device-registration",
                        json.dumps(
                            {
                                "client_id": "cli-client",
                                "client_secret": "cli-secret",
                                "client_secret_expires_at": secret_expires,
                                "region": region,
                                "oauth_flow": registration_flow,
                                "scopes": scopes or ["codewhisperer:completions"],
                            }
                        ),
                    ),
                )
            if live_social:
                social = {
                    "access_token": "cli-social-access",
                    "refresh_token": "cli-social-refresh",
                    "expires_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
                }
                con.execute(
                    "INSERT INTO auth_kv VALUES (?, ?)",
                    ("kirocli:social:token", json.dumps(social)),
                )
            if profile_arn:
                con.execute(
                    "INSERT INTO state VALUES (?, ?)",
                    ("api.codewhisperer.profile", json.dumps({"arn": profile_arn})),
                )
        con.close()
        return path

    return write


def _lapsed_vault_entry(vault: TokenStore) -> None:
    vault.save(
        KasToken(
            access_token="old",
            expires_at=datetime.now(timezone.utc) - timedelta(days=1),
            provider="Enterprise",
            identity="identity_center",
            profile_arn=_ARN,
        )
    )


def _signed_out_before_the_markers(vault: TokenStore) -> None:
    """A sign-in and sign-out on a release older than both generation markers."""
    _lapsed_vault_entry(vault)
    vault.delete("identity_center")


def _reads(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    reads: list[str] = []

    def audit(read_id, outcome):
        reads.append(read_id)
        return True

    monkeypatch.setattr("kiro_crew.hooks.emit_internal_read_audit", audit)
    return reads


def test_a_company_sign_in_is_copied_into_a_vault_that_never_held_one(vault, kiro_cli) -> None:
    store_file = kiro_cli()
    before = store_file.read_bytes()

    assert adopt.copy_at_start(vault) == adopt.COPIED

    saved = vault.load("identity_center")
    assert saved is not None
    assert (saved.access_token, saved.refresh_token) == ("cli-access", "cli-refresh")
    assert (saved.client_id, saved.client_secret) == ("cli-client", "cli-secret")
    assert saved.profile_arn == _ARN and saved.provider == "Enterprise"
    assert saved.region == "us-east-1" and saved.refresh_blocker() == ""
    assert saved.extra["start_url"] == _COMPANY
    # kiro-cli's store is only read.
    assert store_file.read_bytes() == before
    assert adopt.copied_notice(vault) == _HOST


def test_it_never_copies_again_once_it_copied(vault, kiro_cli) -> None:
    kiro_cli()
    assert adopt.copy_at_start(vault) == adopt.COPIED
    kiro_cli(start_url=_BUILDER_ID, profile_arn=None)

    assert adopt.copy_at_start(vault) == adopt.USED
    assert vault.load("builder_id") is None


def test_it_never_copies_after_a_sign_out(vault, kiro_cli) -> None:
    kiro_cli()
    assert adopt.copy_at_start(vault) == adopt.COPIED

    def sign_out() -> None:
        vault.delete("identity_center")
        vault.bump_signout_generation()

    vault.with_signout_lock(sign_out)
    assert vault.holds_no_identity()

    assert adopt.copy_at_start(vault) == adopt.USED
    assert vault.holds_no_identity()


def test_a_sign_out_from_before_the_markers_counts_as_a_sign_in_held(vault, kiro_cli) -> None:
    kiro_cli()
    _signed_out_before_the_markers(vault)
    # What the "never held" test alone would have read as a fresh install.
    assert vault.holds_no_identity()
    assert vault.signin_generation() == vault.signout_generation() == ""

    assert adopt.copy_at_start(vault) == adopt.USED
    assert vault.holds_no_identity()


@pytest.mark.parametrize("marker", ["bump_signin_generation", "bump_signout_generation"])
def test_a_generation_marker_alone_counts_as_a_sign_in_held(vault, kiro_cli, marker) -> None:
    kiro_cli()
    getattr(vault, marker)()

    assert adopt.copy_at_start(vault) == adopt.USED
    assert vault.holds_no_identity()


def test_a_start_that_copies_nothing_uses_nothing_up(vault, kiro_cli) -> None:
    assert adopt.copy_at_start(vault) == adopt.NOTHING
    kiro_cli(registration=False)
    assert adopt.copy_at_start(vault) == adopt.NOTHING

    kiro_cli()
    assert adopt.copy_at_start(vault) == adopt.COPIED


def test_a_builder_id_sign_in_needs_no_profile(vault, kiro_cli) -> None:
    kiro_cli(start_url=_BUILDER_ID, profile_arn=None)

    assert adopt.copy_at_start(vault) == adopt.COPIED
    saved = vault.load("builder_id")
    assert saved is not None and saved.provider == "BuilderId" and saved.profile_arn is None
    assert adopt.copied_notice(vault) == ""


def test_amazon_q_cli_key_names_are_read(vault, kiro_cli) -> None:
    kiro_cli(prefix="codewhisperer")

    assert adopt.copy_at_start(vault) == adopt.COPIED


def test_an_older_sign_in_beside_the_live_one_is_never_copied(vault, kiro_cli) -> None:
    # kiro-cli signs in with the live social row; the expired company row it kept
    # can still renew, and is still not the account kiro-cli uses.
    kiro_cli(expires_in=timedelta(hours=-1), live_social=True)

    assert adopt.copy_at_start(vault) == adopt.NOTHING
    assert vault.load("identity_center") is None


def test_the_expired_row_is_copied_when_no_other_row_is_live(vault, kiro_cli) -> None:
    kiro_cli(expires_in=timedelta(hours=-1))

    assert adopt.copy_at_start(vault) == adopt.COPIED


@pytest.mark.parametrize(
    "off",
    [
        ("kiro_crew.beacon.is_default_home", lambda: False),
        ("kiro_crew.auth.kiro_cli_adopt._edition_context_ready", lambda: False),
        ("kiro_crew.agent_sdk.kas_bundle.chat_needs_sign_in", lambda: False),
        ("kiro_crew.edition.is_lts", lambda: True),
        ("kiro_crew.pod_host_sign_in.active", lambda: True),
    ],
    ids=["test-home", "no-edition-context", "no-chat-needs-it", "lts", "pod"],
)
def test_a_start_that_may_not_copy_never_reads_kiro_cli(vault, kiro_cli, monkeypatch, off) -> None:
    kiro_cli()
    reads = _reads(monkeypatch)
    monkeypatch.setattr(*off)

    assert adopt.copy_at_start(vault) == adopt.SKIPPED
    assert reads == [] and vault.never_written()


def test_an_edition_profile_without_its_context_may_not_copy(monkeypatch) -> None:
    def no_context():
        raise RuntimeError("edition profile, no context installed")

    monkeypatch.setattr("kiro_crew.platform.context.current_context", no_context)
    assert _REAL_EDITION_CONTEXT_READY() is False
    monkeypatch.setattr("kiro_crew.platform.context.current_context", lambda: object())
    assert _REAL_EDITION_CONTEXT_READY() is True


def test_a_linked_kas_directory_is_never_written(tmp_path, kiro_cli) -> None:
    real = tmp_path / "elsewhere"
    real.mkdir()
    (tmp_path / "home").mkdir()
    (tmp_path / "home" / "kas").symlink_to(real, target_is_directory=True)
    kiro_cli()

    assert adopt.copy_at_start(TokenStore(tmp_path / "home")) == adopt.SKIPPED
    assert list(real.iterdir()) == []


def test_a_sign_out_during_the_copy_is_never_undone(vault, kiro_cli, monkeypatch) -> None:
    kiro_cli()
    real_read = adopt.read_kiro_cli_sign_in

    def read_then_sign_out():
        token = real_read()
        # ``kirocrew kas logout`` lands while kiro-cli's store is being read.
        vault.bump_signout_generation()
        return token

    monkeypatch.setattr(adopt, "read_kiro_cli_sign_in", read_then_sign_out)

    assert adopt.copy_at_start(vault) == adopt.USED
    assert vault.holds_no_identity()
    assert adopt.copied_notice(vault) is None


def test_a_sign_in_during_the_copy_is_never_overwritten(vault, kiro_cli, monkeypatch) -> None:
    kiro_cli()
    real_read = adopt.read_kiro_cli_sign_in

    def read_then_sign_in():
        token = real_read()
        vault.bump_signin_generation()
        _lapsed_vault_entry(vault)
        return token

    monkeypatch.setattr(adopt, "read_kiro_cli_sign_in", read_then_sign_in)

    assert adopt.copy_at_start(vault) == adopt.USED
    assert vault.load("identity_center").access_token == "old"


def test_a_vault_that_cannot_be_saved_reports_the_failure(vault, kiro_cli, monkeypatch) -> None:
    from kiro_crew.auth.store import TokenStoreError

    kiro_cli()

    def refuse(token):
        raise TokenStoreError("disk full")

    monkeypatch.setattr(vault, "save", refuse)

    assert adopt.copy_at_start(vault) == adopt.STORE_FAILED
    assert adopt.copied_notice(vault) is None


@pytest.mark.parametrize(
    "shape",
    [
        {"refresh_token": None},
        {"registration": False},
        {"registration_flow": "Pkce"},
        {"secret_expires": "2001-01-01T00:00:00Z"},
        {"profile_arn": None},
        {"region": "evil.example.com/x"},
        {"region": "us-east-1.evil.example"},
        {"start_url": "https://company.awsapps.com/start x"},
    ],
    ids=[
        "no-refresh-token",
        "no-registration",
        "other-flow",
        "secret-lapsed",
        "no-profile",
        "region-path",
        "region-host",
        "not-a-start-url",
    ],
)
def test_a_sign_in_that_cannot_renew_is_not_copied(vault, kiro_cli, shape) -> None:
    kiro_cli(**shape)

    assert adopt.copy_at_start(vault) == adopt.NOTHING
    assert vault.never_written()


def test_a_read_that_cannot_be_audited_is_dropped(vault, kiro_cli, monkeypatch) -> None:
    kiro_cli()
    monkeypatch.setattr("kiro_crew.hooks.emit_internal_read_audit", lambda *a: False)

    assert adopt.copy_at_start(vault) == adopt.NOTHING


def test_no_secret_reaches_the_log(vault, kiro_cli, caplog) -> None:
    kiro_cli()
    caplog.set_level("DEBUG")

    adopt.copy_at_start(vault)

    for secret in ("cli-access", "cli-refresh", "cli-secret", "cli-client", _ARN):
        assert secret not in caplog.text


def test_the_read_id_is_registered_for_audit() -> None:
    from kiro_crew.hooks import _AUDIT_ONLY_READ_IDS

    assert adopt.READ_ID in _AUDIT_ONLY_READ_IDS


def test_a_portal_an_edition_manages_is_not_copied(vault, kiro_cli, monkeypatch) -> None:
    kiro_cli()
    monkeypatch.setattr(adopt, "edition_manages", lambda url: url.startswith(_COMPANY))

    assert adopt.copy_at_start(vault) == adopt.NOTHING
    kiro_cli(start_url=_BUILDER_ID, profile_arn=None)
    assert adopt.copy_at_start(vault) == adopt.COPIED


def test_an_edition_that_cannot_answer_copies_no_company_sign_in(
    vault, kiro_cli, monkeypatch
) -> None:
    kiro_cli()
    monkeypatch.setattr(adopt, "edition_manages", lambda url: None)

    assert adopt.copy_at_start(vault) == adopt.NOTHING


def test_the_managed_portal_check_uses_the_canonical_start_url(
    vault, kiro_cli, monkeypatch
) -> None:
    asked: list[str] = []
    monkeypatch.setattr(adopt, "edition_manages", lambda url: asked.append(url) or True)
    kiro_cli(start_url="https://Company.AWSAPPS.com/start/#/")

    assert adopt.copy_at_start(vault) == adopt.NOTHING
    assert asked == [_COMPANY]


def test_a_relocated_kiro_cli_store_is_not_copied(vault, kiro_cli, monkeypatch) -> None:
    # A leftover at the fixed path while kiro-cli keeps its live store elsewhere.
    kiro_cli()
    monkeypatch.setattr(
        "kiro_crew.agent_sdk.kas_bundle.kiro_cli_identity_store_is_relocated", lambda: True
    )

    assert adopt.copy_at_start(vault) == adopt.NOTHING


def test_the_gateway_start_copies_on_the_gateways_own_vault(vault, kiro_cli, monkeypatch) -> None:
    kiro_cli()
    monkeypatch.setattr("kiro_crew.auth.bridge.default_token_store", lambda: vault)

    assert adopt.copy_at_gateway_start() == adopt.COPIED


def test_the_gateway_start_runs_the_copy() -> None:
    import inspect

    from kiro_crew.dashboard.server_runtime import maintenance

    assert "copy_at_gateway_start()" in inspect.getsource(maintenance._kick_kiro_cli_carry_over)


# ── the banner ──


def test_the_banner_shows_until_the_owner_closes_it(vault, kiro_cli) -> None:
    assert adopt.copied_notice(vault) is None
    kiro_cli()
    adopt.copy_at_start(vault)
    assert adopt.copied_notice(vault) == _HOST

    assert adopt.close_copied_notice(vault) is True
    assert adopt.copied_notice(vault) is None
    assert adopt.close_copied_notice(vault) is True
    assert adopt.copied_notice(vault) is None


def test_the_banner_goes_once_another_sign_in_replaces_the_copy(vault, kiro_cli) -> None:
    kiro_cli()
    adopt.copy_at_start(vault)

    # Switch account: every sign-in moves the generation the copy recorded.
    vault.bump_signin_generation()

    assert adopt.copied_notice(vault) is None


def test_the_banner_goes_once_the_owner_signs_out(vault, kiro_cli) -> None:
    kiro_cli()
    adopt.copy_at_start(vault)

    # A sign-out moves only the sign-out generation (KasLoginService.logout).
    vault.bump_signout_generation()

    assert adopt.copied_notice(vault) is None


def test_the_banner_marker_is_never_written_without_a_copy(vault, kiro_cli) -> None:
    kiro_cli()
    vault.bump_signout_generation()
    adopt.copy_at_start(vault)

    assert not (vault.kas_dir() / adopt.COPIED_MARKER).exists()


class _State:
    owner_id = ""


class _Request:
    """The two claims the owner gates read: the app scope and the caller."""

    def __init__(self, user: str, headers: dict[str, str] | None = None) -> None:
        self.app = {"state": _State()}
        self.path = "/api/kas-bundle/kiro-cli-copied/dismiss"
        self.headers = headers or {}
        self._items = {"app": "", "user": user}

    def __getitem__(self, key):
        return self._items[key]

    def __contains__(self, key):
        return key in self._items

    def get(self, key, default=""):
        return self._items.get(key, default)


def test_the_bundle_status_shows_the_banner_only_to_the_machine_owner(
    vault, kiro_cli, monkeypatch
) -> None:
    from kiro_crew.dashboard.handlers import kas_bundle

    kiro_cli()
    adopt.copy_at_start(vault)
    monkeypatch.setattr("kiro_crew.auth.bridge.default_token_store", lambda: vault)
    monkeypatch.setattr(kas_bundle, "_chat_needs_sign_in", lambda: False)
    monkeypatch.setattr(kas_bundle, "_status_payload", lambda app: {})
    reads = _reads(monkeypatch)

    owner = kas_bundle._reply_fields({}, owner=True, host_owner=True, notice_owner=True)
    teammate = kas_bundle._reply_fields({}, owner=True, host_owner=False)
    # A pane the relay forwards carries the owner's session, but not the banner.
    relayed = kas_bundle._reply_fields({}, owner=True, host_owner=True, notice_owner=False)

    assert owner["kiro_cli_sign_in_copied"] is True
    assert owner["kiro_cli_sign_in_copied_company"] == _HOST
    for other in (teammate, relayed):
        assert other["kiro_cli_sign_in_copied"] is False
        assert other["kiro_cli_sign_in_copied_company"] == ""
    # The poll never opens kiro-cli's store for it.
    assert adopt.READ_ID not in reads


@pytest.mark.asyncio
async def test_the_machine_owner_closes_the_banner(vault, kiro_cli, monkeypatch) -> None:
    from kiro_crew.dashboard.handlers import kas_bundle

    kiro_cli()
    adopt.copy_at_start(vault)
    monkeypatch.setattr("kiro_crew.auth.bridge.default_token_store", lambda: vault)

    resp = await kas_bundle.api_kiro_cli_copied_notice_dismiss(_Request("local-app"))

    assert resp.status == 200 and json.loads(resp.text) == {"kiro_cli_sign_in_copied": False}
    assert adopt.copied_notice(vault) is None


@pytest.mark.asyncio
async def test_a_teammate_or_a_relayed_pane_cannot_close_it(vault, kiro_cli, monkeypatch) -> None:
    from kiro_crew.dashboard.handlers import kas_bundle
    from kiro_crew.dashboard.instance_pane_marker import PANE_RELAY_MARKER
    from kiro_crew.shared_crew import teammate_access

    kiro_cli()
    adopt.copy_at_start(vault)
    monkeypatch.setattr("kiro_crew.auth.bridge.default_token_store", lambda: vault)
    monkeypatch.setattr(
        teammate_access, "teammate_passes_owner_gate", lambda r: r.get("user") == "teammate"
    )

    teammate = await kas_bundle.api_kiro_cli_copied_notice_dismiss(_Request("teammate"))
    relayed = await kas_bundle.api_kiro_cli_copied_notice_dismiss(
        _Request("local-app", {PANE_RELAY_MARKER: "1"})
    )

    assert teammate.status == relayed.status == 403
    assert adopt.copied_notice(vault) == _HOST


def test_the_dismiss_route_is_labelled_and_never_relayed() -> None:
    from kiro_crew.dashboard.instance_pane_allow_data import PANE_ALLOW_ROUTES
    from kiro_crew.dashboard.route_access import ROUTES

    route = ("POST", "/api/kas-bundle/kiro-cli-copied/dismiss")
    assert ROUTES[route].action == "kas_bundle.kiro_cli_copied.dismiss"
    assert route not in PANE_ALLOW_ROUTES


@pytest.mark.parametrize(
    "path", ["/api/kas-bundle/kiro-cli-copied/dismiss", "/api/kas-bundle/kiro-cli-notice/dismiss"]
)
def test_closing_a_kiro_notice_is_a_row_of_the_owner_table(path) -> None:
    from kiro_crew.dashboard.handlers import kas_bundle
    from kiro_crew.shared_crew.teammate_rules import owner_rule_for

    rule = owner_rule_for("POST", path)
    assert rule is not None and rule.action == "kiro_notices.dismiss"
    assert rule.held_in == kas_bundle.__name__


def test_the_old_press_route_is_gone() -> None:
    from kiro_crew.dashboard.route_access import ROUTES

    assert ("POST", "/api/kas-login/kiro-cli") not in ROUTES


# ── the start conditions themselves ──


def test_chat_needs_sign_in_only_for_kas(monkeypatch) -> None:
    from types import SimpleNamespace

    import kiro_crew.agent_sdk.kas_bundle as bundle
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS

    monkeypatch.setattr(bundle, "bundle_route_lacks_sign_in", lambda pin="": True)
    for backend, expected in ((ACP_BACKEND_KAS, True), ("another-harness", False)):
        monkeypatch.setattr(
            "kiro_crew.config.loader.KiroCrewConfig.load",
            lambda *a, _b=backend, **k: SimpleNamespace(agent=SimpleNamespace(acp_backend=_b)),
        )
        assert _REAL_CHAT_NEEDS_SIGN_IN() is expected


def test_a_vault_that_once_held_a_file_is_written(tmp_path) -> None:
    vault = TokenStore(tmp_path / "vault")
    assert vault.never_written()
    _signed_out_before_the_markers(vault)

    assert not vault.never_written()


def test_a_contributor_that_raises_is_unknown_not_unmanaged(monkeypatch) -> None:
    from types import SimpleNamespace

    from kiro_crew.auth.login import endpoints

    def boom():
        raise RuntimeError("contributor broke")

    ctx = SimpleNamespace(dashboard=SimpleNamespace(idc_sign_in_profiles=boom))
    monkeypatch.setattr("kiro_crew.edition_locks.preview_on", lambda name: True)
    monkeypatch.setattr("kiro_crew.platform.context.installed_context", lambda: ctx)

    assert endpoints.edition_manages(_COMPANY) is None
    assert endpoints.edition_idc_profiles() == {}
