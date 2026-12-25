"""Copying kiro-cli's Kiro sign-in into Kiro Crew's own sign-in.

kiro-cli's store is a real SQLite file and the vault a real ``TokenStore``, both
in the test's temporary directory.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from kiro_crew.auth import kiro_cli_adopt as adopt
from kiro_crew.auth.store import KasToken, TokenStore

_ARN = "arn:aws:codewhisperer:us-east-1:123456789012:profile/ABCDEFGHIJKL"
_COMPANY = "https://company.awsapps.com/start"
_HOST = "company.awsapps.com"


@pytest.fixture(autouse=True)
def _own_sel_root(sel_private_root):
    """Each read is audited before it is used; a private SEL root has no other writer."""
    yield


@pytest.fixture(autouse=True)
def _host_takes_the_vault(_floor_monkeypatch: pytest.MonkeyPatch):
    _floor_monkeypatch.setattr("kiro_crew.edition.is_lts", lambda: False)
    _floor_monkeypatch.setattr("kiro_crew.workload_identity.active", lambda *a, **k: False)
    _floor_monkeypatch.setattr("kiro_crew.pod_host_sign_in.active", lambda: False)
    _floor_monkeypatch.setattr(
        "kiro_crew.agent_sdk.kas_machine.configured_machine_auth", lambda: None
    )
    _floor_monkeypatch.setattr(adopt, "_api_key_signs_in", lambda: False)
    _floor_monkeypatch.setattr(adopt, "edition_manages", lambda start_url: False)
    _floor_monkeypatch.setattr(
        "kiro_crew.agent_sdk.kas_bundle.kiro_cli_identity_store_is_relocated", lambda: False
    )


def _key() -> str:
    """The key the strip would carry for what kiro-cli keeps now."""
    token = adopt.read_kiro_cli_sign_in()
    return "" if token is None else adopt.offer_key(token)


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
                "expires_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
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


def test_a_company_sign_in_is_copied_into_the_empty_vault(vault, kiro_cli) -> None:
    store_file = kiro_cli()
    before = store_file.read_bytes()
    assert adopt.offer(vault) == ("company.awsapps.com", _key())

    assert adopt.adopt(vault, _key()) == adopt.ADOPTED

    saved = vault.load("identity_center")
    assert saved is not None
    assert (saved.access_token, saved.refresh_token) == ("cli-access", "cli-refresh")
    assert (saved.client_id, saved.client_secret) == ("cli-client", "cli-secret")
    assert saved.profile_arn == _ARN and saved.provider == "Enterprise"
    assert saved.region == "us-east-1" and saved.refresh_blocker() == ""
    assert saved.extra["start_url"] == _COMPANY
    # kiro-cli's store is only read.
    assert store_file.read_bytes() == before
    # Now Kiro Crew holds a sign-in: nothing more is offered.
    assert adopt.offer(vault) is None


def test_a_builder_id_sign_in_needs_no_profile(vault, kiro_cli) -> None:
    kiro_cli(start_url="https://view.awsapps.com/start", profile_arn=None)

    assert adopt.offer(vault) == ("", _key())
    assert adopt.adopt(vault, _key()) == adopt.ADOPTED
    saved = vault.load("builder_id")
    assert saved is not None and saved.provider == "BuilderId" and saved.profile_arn is None


def test_amazon_q_cli_key_names_are_read(vault, kiro_cli) -> None:
    kiro_cli(prefix="codewhisperer")

    assert adopt.adopt(vault, _key()) == adopt.ADOPTED


def test_a_lapsed_kiro_crew_sign_in_is_never_replaced(vault, kiro_cli) -> None:
    kiro_cli()
    _lapsed_vault_entry(vault)

    assert adopt.offer(vault) is None
    assert adopt.adopt(vault, _key()) == adopt.ALREADY_SIGNED_IN
    assert vault.load("identity_center").access_token == "old"


def test_an_entry_that_will_not_read_still_counts_as_a_sign_in(
    vault, kiro_cli, monkeypatch
) -> None:
    kiro_cli()
    _lapsed_vault_entry(vault)
    # ``load`` answers None for an entry it cannot decrypt or parse.
    monkeypatch.setattr(vault, "load", lambda identity: None)

    assert adopt.offer(vault) is None
    assert adopt.adopt(vault, _key()) == adopt.ALREADY_SIGNED_IN


def test_a_vault_that_cannot_be_read_is_never_written(vault, kiro_cli, monkeypatch) -> None:
    kiro_cli()
    _lapsed_vault_entry(vault)
    saved = []
    monkeypatch.setattr(vault, "save", lambda token: saved.append(token))

    def unreadable() -> list[str]:
        raise ValueError("vault key does not open any stored entry")

    monkeypatch.setattr(vault._vault, "list_names", unreadable)

    assert adopt.offer(vault) is None
    assert adopt.adopt(vault, _key()) == adopt.STORE_FAILED
    assert saved == []


@pytest.mark.parametrize(
    "shape",
    [
        {"refresh_token": None},
        {"registration": False},
        {"registration_flow": "Pkce"},
        {"secret_expires": "2001-01-01T00:00:00Z"},
        {"profile_arn": None},
    ],
    ids=["no-refresh-token", "no-registration", "other-flow", "secret-lapsed", "no-profile"],
)
def test_a_sign_in_that_cannot_renew_is_not_offered(vault, kiro_cli, shape) -> None:
    kiro_cli(**shape)

    assert adopt.offer(vault) is None
    assert adopt.adopt(vault, _key()) == adopt.NOT_OFFERED
    assert vault.load("identity_center") is None


def test_no_kiro_cli_store_offers_nothing(vault, kiro_cli) -> None:
    assert adopt.offer(vault) is None
    assert adopt.adopt(vault, _key()) == adopt.NOT_OFFERED


def test_an_lts_build_offers_nothing(vault, kiro_cli, monkeypatch) -> None:
    kiro_cli()
    monkeypatch.setattr("kiro_crew.edition.is_lts", lambda: True)

    assert adopt.offer(vault) is None
    assert adopt.adopt(vault, _key()) == adopt.NOT_OFFERED


def test_a_read_that_cannot_be_audited_is_dropped(vault, kiro_cli, monkeypatch) -> None:
    kiro_cli()
    monkeypatch.setattr("kiro_crew.hooks.emit_internal_read_audit", lambda *a: False)

    assert adopt.adopt(vault, _key()) == adopt.NOT_OFFERED


def test_no_secret_reaches_the_log(vault, kiro_cli, caplog) -> None:
    kiro_cli()
    caplog.set_level("DEBUG")

    adopt.adopt(vault, _key())

    for secret in ("cli-access", "cli-refresh", "cli-secret", "cli-client", _ARN):
        assert secret not in caplog.text


def test_the_read_id_is_registered_for_audit() -> None:
    from kiro_crew.hooks import _AUDIT_ONLY_READ_IDS

    assert adopt.READ_ID in _AUDIT_ONLY_READ_IDS


class _State:
    owner_id = ""


class _Request:
    """The two claims the owner gates read: the app scope and the caller."""

    def __init__(
        self, user: str, headers: dict[str, str] | None = None, body: object = None
    ) -> None:
        self.app = {"state": _State()}
        self.path = "/api/kas-login/kiro-cli"
        self.headers = headers or {}
        self._items = {"app": "", "user": user}
        self._body = body

    async def json(self):
        return {"offer": _key()} if self._body is None else self._body

    def __getitem__(self, key):
        return self._items[key]

    def __contains__(self, key):
        return key in self._items

    def get(self, key, default=""):
        return self._items.get(key, default)


@pytest.fixture(name="route")
def route_fixture(vault, monkeypatch):
    from kiro_crew.dashboard.handlers import kas_login, kas_login_kiro_cli

    rows: list[dict] = []

    class _Sel:
        def log_api_access(self, **kwargs):
            rows.append(kwargs)

    monkeypatch.setattr(kas_login, "sel", lambda: _Sel())
    monkeypatch.setattr(kas_login_kiro_cli, "_store", lambda: vault)
    return kas_login_kiro_cli, rows


@pytest.mark.asyncio
async def test_the_machine_owner_copies_the_sign_in(route, vault, kiro_cli) -> None:
    module, rows = route
    kiro_cli()

    resp = await module.api_kas_login_kiro_cli(_Request("local-app"))

    assert resp.status == 200 and json.loads(resp.text) == {"status": "authorized"}
    assert vault.load("identity_center") is not None
    assert [(r["operation"], r["outcome"]) for r in rows] == [("kas_login_kiro_cli", "success")]
    assert "cli-" not in resp.text


@pytest.mark.asyncio
async def test_a_teammate_cannot_copy_it(route, vault, kiro_cli, monkeypatch) -> None:
    from kiro_crew.shared_crew import teammate_access

    module, rows = route
    kiro_cli()
    monkeypatch.setattr(
        teammate_access, "teammate_passes_owner_gate", lambda r: r.get("user") == "teammate"
    )

    resp = await module.api_kas_login_kiro_cli(_Request("teammate"))

    assert resp.status == 403 and json.loads(resp.text)["code"] == "owner_only"
    assert vault.load("identity_center") is None
    assert [r["outcome"] for r in rows] == ["denied"]


@pytest.mark.asyncio
async def test_a_refusal_is_coded_and_carries_no_value(route, vault, kiro_cli) -> None:
    module, _rows = route
    kiro_cli()
    _lapsed_vault_entry(vault)

    resp = await module.api_kas_login_kiro_cli(_Request("local-app"))

    assert resp.status == 409 and json.loads(resp.text)["code"] == "already_signed_in"
    assert vault.load("identity_center").access_token == "old"


def test_the_bundle_status_offers_the_copy_only_to_the_machine_owner(
    vault, kiro_cli, monkeypatch
) -> None:
    from kiro_crew.dashboard.handlers import kas_bundle, kas_login_kiro_cli

    kiro_cli()
    monkeypatch.setattr(kas_login_kiro_cli, "_store", lambda: vault)
    monkeypatch.setattr(kas_bundle, "_chat_needs_sign_in", lambda: True)
    monkeypatch.setattr(kas_bundle, "_status_payload", lambda app: {})

    owner = kas_bundle._reply_fields({}, owner=True, host_owner=True, notice_owner=True)
    teammate = kas_bundle._reply_fields({}, owner=True, host_owner=False)
    # A pane the relay forwards carries the owner's session, but not the offer.
    relayed = kas_bundle._reply_fields({}, owner=True, host_owner=True, notice_owner=False)

    assert owner["kiro_cli_sign_in_offered"] is True
    assert owner["kiro_cli_sign_in_company"] == "company.awsapps.com"
    assert owner["kiro_cli_sign_in_offer"] == _key() != ""
    assert relayed["kiro_cli_sign_in_company"] == ""
    assert relayed["kiro_cli_sign_in_offer"] == teammate["kiro_cli_sign_in_offer"] == ""
    assert teammate["kiro_cli_sign_in_offered"] is False
    assert relayed["kiro_cli_sign_in_offered"] is False


@pytest.mark.asyncio
async def test_a_relayed_pane_cannot_copy_it(route, vault, kiro_cli) -> None:
    from kiro_crew.dashboard.instance_pane_marker import PANE_RELAY_MARKER

    module, _rows = route
    kiro_cli()

    resp = await module.api_kas_login_kiro_cli(_Request("local-app", {PANE_RELAY_MARKER: "1"}))

    assert resp.status == 403
    assert vault.load("identity_center") is None


def test_the_pane_relay_denies_the_copy_route() -> None:
    from kiro_crew.dashboard.instance_pane_route_class import _DENY_CREDENTIAL

    assert ("POST", "/api/kas-login/kiro-cli") in _DENY_CREDENTIAL


def test_a_sign_out_during_the_copy_is_never_undone(vault, kiro_cli, monkeypatch) -> None:
    kiro_cli()
    real_read = adopt.read_kiro_cli_sign_in

    def read_then_sign_out():
        token = real_read()
        # ``kirocrew kas logout`` lands while kiro-cli's store is being read.
        vault.bump_signout_generation()
        return token

    monkeypatch.setattr(adopt, "read_kiro_cli_sign_in", read_then_sign_out)

    assert adopt.adopt(vault, _key()) == adopt.SIGNED_OUT
    assert vault.holds_no_identity()


def test_a_sign_in_other_than_the_offered_one_is_never_copied(vault, kiro_cli) -> None:
    kiro_cli()
    offered = _key()
    # The strip offered the company sign-in; kiro-cli switched to a Builder ID since.
    kiro_cli(start_url="https://view.awsapps.com/start", profile_arn=None)

    assert adopt.adopt(vault, offered) == adopt.OFFER_CHANGED
    assert adopt.adopt(vault, _HOST) == adopt.OFFER_CHANGED
    assert adopt.adopt(vault, None) == adopt.OFFER_CHANGED
    assert vault.holds_no_identity()


@pytest.mark.asyncio
async def test_a_press_that_names_no_offer_copies_nothing(route, vault, kiro_cli) -> None:
    module, _rows = route
    kiro_cli()

    resp = await module.api_kas_login_kiro_cli(_Request("local-app", body={}))

    assert resp.status == 409 and json.loads(resp.text)["code"] == "offer_changed"
    assert vault.holds_no_identity()


@pytest.mark.parametrize(
    "change",
    [
        {"profile_arn": "arn:aws:codewhisperer:us-east-1:111122223333:profile/OTHER"},
        {"refresh_token": "another-account-refresh"},
    ],
    ids=["another-profile", "another-account"],
)
def test_another_sign_in_on_the_same_portal_is_never_copied(vault, kiro_cli, change) -> None:
    kiro_cli()
    offered = adopt.offer(vault)
    kiro_cli(**change)

    assert adopt.offer(vault).label == offered.label
    assert adopt.adopt(vault, offered.key) == adopt.OFFER_CHANGED
    assert vault.holds_no_identity()


@pytest.mark.parametrize("region", ["evil.example.com/x", "us-east-1.evil.example", "us-east-1#"])
def test_a_region_that_is_not_an_aws_region_is_not_offered(vault, kiro_cli, region) -> None:
    kiro_cli(region=region)

    assert adopt.offer(vault) is None
    assert adopt.adopt(vault, "x") == adopt.NOT_OFFERED
    assert vault.holds_no_identity()


def test_a_portal_an_edition_manages_is_not_offered(vault, kiro_cli, monkeypatch) -> None:
    kiro_cli()
    monkeypatch.setattr(adopt, "edition_manages", lambda url: url.startswith(_COMPANY))

    assert adopt.offer(vault) is None
    assert adopt.adopt(vault, "x") == adopt.NOT_OFFERED
    kiro_cli(start_url="https://view.awsapps.com/start", profile_arn=None)
    assert adopt.offer(vault) is not None


def test_an_api_key_sign_in_is_never_displaced(vault, kiro_cli, monkeypatch) -> None:
    kiro_cli()
    offered = _key()
    # The owner turned the API key on in another tab after the strip appeared.
    monkeypatch.setattr(adopt, "_api_key_signs_in", lambda: True)

    assert adopt.offer(vault) is None
    assert adopt.adopt(vault, offered) == adopt.ALREADY_SIGNED_IN
    assert vault.holds_no_identity()


@pytest.mark.parametrize("offered", ["é" * 32, "\ud800", "A" * 32, "0" * 33])
def test_an_offer_of_another_shape_is_refused_not_raised(vault, kiro_cli, offered) -> None:
    kiro_cli()

    assert adopt.adopt(vault, offered) == adopt.OFFER_CHANGED
    assert vault.holds_no_identity()


@pytest.mark.asyncio
async def test_a_non_ascii_offer_is_a_coded_refusal(route, vault, kiro_cli) -> None:
    module, rows = route
    kiro_cli()

    resp = await module.api_kas_login_kiro_cli(_Request("local-app", body={"offer": "é" * 32}))

    assert resp.status == 409 and json.loads(resp.text)["code"] == "offer_changed"
    assert [(r["outcome"], r["error"]) for r in rows] == [("failed", "offer_changed")]


def test_a_relocated_kiro_cli_store_offers_nothing(vault, kiro_cli, monkeypatch) -> None:
    # A leftover at the fixed path while kiro-cli keeps its live store elsewhere.
    kiro_cli()
    monkeypatch.setattr(
        "kiro_crew.agent_sdk.kas_bundle.kiro_cli_identity_store_is_relocated", lambda: True
    )

    assert adopt.offer(vault) is None
    assert adopt.adopt(vault, "0" * 32) == adopt.NOT_OFFERED
    assert vault.holds_no_identity()


def test_the_managed_portal_check_uses_the_canonical_start_url(
    vault, kiro_cli, monkeypatch
) -> None:
    asked: list[str] = []
    monkeypatch.setattr(adopt, "edition_manages", lambda url: asked.append(url) or True)
    kiro_cli(start_url="https://Company.AWSAPPS.com/start/#/")

    assert adopt.offer(vault) is None
    assert asked == [_COMPANY]


def test_a_start_url_that_is_not_one_is_not_offered(vault, kiro_cli) -> None:
    kiro_cli(start_url="https://company.awsapps.com/start x")

    assert adopt.offer(vault) is None


def test_a_signed_out_owner_poll_reads_the_kiro_cli_store_once(
    vault, kiro_cli, monkeypatch
) -> None:
    from types import SimpleNamespace

    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
    from kiro_crew.dashboard.handlers import kas_bundle, kas_login_kiro_cli

    path = kiro_cli()
    monkeypatch.setattr("kiro_crew.lts_sign_in._kiro_cli_store", lambda: path)
    monkeypatch.setattr(kas_login_kiro_cli, "_store", lambda: vault)
    monkeypatch.setattr(kas_bundle, "_status_payload", lambda app: {})
    monkeypatch.setattr(
        "kiro_crew.config.loader.KiroCrewConfig.load",
        lambda *a, **k: SimpleNamespace(agent=SimpleNamespace(acp_backend=ACP_BACKEND_KAS)),
    )
    monkeypatch.setattr("kiro_crew.auth.bridge.api_key_sign_in_applies", lambda *a, **k: False)
    monkeypatch.setattr("kiro_crew.acp.kas_route.sign_in.vault_selection", lambda warn: None)
    reads: list[str] = []

    def audit(read_id, outcome):
        reads.append(read_id)
        return True

    monkeypatch.setattr("kiro_crew.hooks.emit_internal_read_audit", audit)

    reply = kas_bundle._reply_fields({}, owner=True, host_owner=True, notice_owner=True)

    assert reply["chat_needs_sign_in"] is True
    assert reply["kiro_cli_sign_in_offered"] is True
    assert reads == [adopt.READ_ID]


def test_an_edition_that_cannot_answer_offers_no_company_sign_in(
    vault, kiro_cli, monkeypatch
) -> None:
    kiro_cli()
    monkeypatch.setattr(adopt, "edition_manages", lambda url: None)

    assert adopt.offer(vault) is None
    assert adopt.adopt(vault, "0" * 32) == adopt.NOT_OFFERED
    assert vault.holds_no_identity()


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
