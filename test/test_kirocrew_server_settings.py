"""Kiro Crew Server settings: the schema migration, the merge over server.json,
sealed ``vault:`` secrets, saving and reverting a section, and the lockout guard."""

from __future__ import annotations

import copy
import sqlite3
from pathlib import Path

import pytest
from kirocrew_server_helpers import IDP_ISSUER, Clock, raw_config

from kiro_crew.kirocrew_server import store as store_module
from kiro_crew.kirocrew_server.config import (
    NEVER_EXPIRES_SECONDS,
    ConfigError,
    VaultRef,
    parse_config,
    resolve_secret,
)
from kiro_crew.kirocrew_server.passwords import hash_password
from kiro_crew.kirocrew_server.secret_box import SecretBox
from kiro_crew.kirocrew_server.settings import (
    SECTIONS_BY_ID,
    Settings,
    SettingsError,
    merged_raw,
    secret_hint,
)
from kiro_crew.kirocrew_server.store import SCHEMA_VERSION, Store, StoreError

CLOUD = {
    "id": "cloud",
    "name": "Cloud SSO",
    "issuer": IDP_ISSUER,
    "client_id": "cloud-client",
    "client_secret": {"set": "live_key_0123456789"},
}
SECRET_NAME = "sign_in.providers.cloud.client_secret"


@pytest.fixture
def home(tmp_path: Path) -> Path:
    return tmp_path


def settings_for(home: Path, raw: dict | None = None) -> tuple[Settings, Store]:
    store = Store.open(home, clock=Clock())
    config = parse_config(raw or raw_config(), home)
    return Settings(config, store, SecretBox.for_home(home)), store


def local_admin(store: Store) -> None:
    store.create_first_admin(
        username="root", email="", name="Root", password_hash=hash_password("correct horse battery")
    )


# -- the schema --------------------------------------------------------------------------


def test_a_database_from_a_newer_server_is_refused(home: Path) -> None:
    Store.open(home).close()
    db = sqlite3.connect(str(home / store_module.DB_FILE))
    db.execute("UPDATE meta SET value = '99' WHERE key = 'schema'")
    db.commit()
    db.close()
    with pytest.raises(StoreError, match="unknown schema"):
        Store.open(home)


def test_a_new_database_has_every_table(home: Path) -> None:
    assert len(store_module.MIGRATIONS) == SCHEMA_VERSION
    store = Store.open(home)
    try:
        tables = {r["name"] for r in store._all("SELECT name FROM sqlite_master")}
        assert {"settings", "vault", "local_accounts", "password_links"} <= tables
        assert {"leader_leases", "runner_work", "runner_leases", "folders"} <= tables
        version = store._one("SELECT value FROM meta WHERE key = 'schema'")
        assert version is not None and version["value"] == str(SCHEMA_VERSION)
    finally:
        store.close()
    Store.open(home).close()


# -- the merge ---------------------------------------------------------------------------


def test_a_saved_section_replaces_only_its_own_keys() -> None:
    source = raw_config()
    saved = {"sign_in": {"providers": [], "session_hours": 2}}
    merged = merged_raw(source, saved)
    assert merged["auth"] == {"providers": [], "session_hours": 2, "dev_login": True}
    assert merged["public_url"] == source["public_url"]
    assert source == raw_config()


def test_the_file_applies_until_a_section_is_saved(home: Path) -> None:
    settings, store = settings_for(home)
    view = settings.view("sign_in")
    assert view["source"] == "file" and view["file_sets"] is True
    assert view["settings"]["providers"][0]["id"] == "corp"
    local_admin(store)
    settings.save("sign_in", {"session_hours": 5}, "m-admin")
    assert settings.view("sign_in")["source"] == "saved"
    assert settings.effective().auth.session_hours == 5
    settings.revert("sign_in")
    assert settings.view("sign_in")["source"] == "file"
    assert settings.effective().auth.session_hours != 5


def test_a_bootstrap_key_cannot_be_saved_through_a_section(home: Path) -> None:
    settings, store = settings_for(home)
    local_admin(store)
    with pytest.raises(SettingsError, match="unknown keys: dev_login"):
        settings.save("sign_in", {"dev_login": False}, "m-admin")


def test_a_save_is_validated_by_the_config_reader(home: Path) -> None:
    settings, store = settings_for(home)
    local_admin(store)
    with pytest.raises(SettingsError, match="auth.session_hours") as caught:
        settings.save("sign_in", {"session_hours": 1000}, "m-admin")
    assert caught.value.code == "invalid_settings"
    with pytest.raises(SettingsError, match="never the secret"):
        settings.save(
            "sign_in",
            {
                "providers": [
                    {"id": "x", "issuer": IDP_ISSUER, "client_id": "c", "client_secret": "plain"}
                ]
            },
            "m-admin",
        )
    assert store.saved_sections() == {}


# -- the vault ---------------------------------------------------------------------------


def test_a_typed_secret_is_sealed_and_opens_only_through_its_reference(home: Path) -> None:
    settings, store = settings_for(home)
    local_admin(store)
    providers = copy.deepcopy(raw_config()["auth"]["providers"]) + [copy.deepcopy(CLOUD)]
    config, changed = settings.save("sign_in", {"providers": providers}, "m-admin")
    assert changed["secrets_set"] == [SECRET_NAME]
    cloud = next(p for p in config.auth.providers if p.id == "cloud")
    key = cloud.client_secret
    assert key == "vault:" + SECRET_NAME and isinstance(key, VaultRef)
    assert resolve_secret(key) == "live_key_0123456789"
    assert copy.deepcopy(key) is key
    dump = "".join(r["sealed"] + r["hint"] for r in store._all("SELECT * FROM vault"))
    dump += "".join(r["doc_json"] for r in store._all("SELECT * FROM settings"))
    assert "live_key" not in dump
    view = settings.view("sign_in")
    assert view["secrets"][SECRET_NAME]["hint"] == "6789"
    assert "live_key" not in repr(view)


def test_a_reference_without_its_vault_never_opens() -> None:
    with pytest.raises(ConfigError, match="only the running server opens it"):
        resolve_secret("vault:sign_in.providers.corp.client_secret")


def test_a_reference_to_no_stored_secret_is_refused(home: Path) -> None:
    settings, store = settings_for(home)
    local_admin(store)
    provider = {**copy.deepcopy(CLOUD), "client_secret": "vault:" + SECRET_NAME}
    with pytest.raises(SettingsError, match="does not exist"):
        settings.save("sign_in", {"providers": [provider]}, "m-admin")


def test_a_secret_no_longer_named_is_dropped(home: Path) -> None:
    settings, store = settings_for(home)
    local_admin(store)
    settings.save("sign_in", {"providers": [copy.deepcopy(CLOUD)]}, "m-admin")
    assert set(store.vault_entries()) == {SECRET_NAME}
    plain = {k: v for k, v in CLOUD.items() if k != "client_secret"}
    settings.save("sign_in", {"providers": [plain]}, "m-admin")
    assert store.vault_entries() == {}


def test_a_revert_drops_the_section_secrets(home: Path) -> None:
    settings, store = settings_for(home)
    local_admin(store)
    settings.save("sign_in", {"providers": [copy.deepcopy(CLOUD)]}, "m-admin")
    settings.revert("sign_in")
    assert store.vault_entries() == {}


@pytest.mark.parametrize(
    "section_id, doc",
    [
        (
            "sign_in",
            {
                "providers": [
                    {
                        "id": "evil",
                        "issuer": IDP_ISSUER,
                        "client_id": "c",
                        "client_secret": "file:/srv/kirocrew-server/keys/signing-key.pem",
                    }
                ],
                "local_login": True,
            },
        ),
        (
            "sign_in",
            {"providers": [{**CLOUD, "client_secret": "env:AWS_SECRET"}], "local_login": True},
        ),
    ],
)
def test_a_portal_save_names_no_file_env_or_foreign_secret(
    home: Path, section_id: str, doc: dict
) -> None:
    """Each resolves to something only the operator's server.json may hand out."""
    settings, store = settings_for(home)
    local_admin(store)
    with pytest.raises(SettingsError) as refused:
        settings.save(section_id, copy.deepcopy(doc), "m-admin")
    assert refused.value.code == "secret_reference"
    assert store.saved_sections() == {} and store.vault_entries() == {}


def test_a_portal_save_keeps_the_reference_server_json_sets(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PC_TEST_FILE_KEY", "operator-set-secret")
    raw = raw_config()
    raw["auth"]["providers"][0]["client_secret"] = "env:PC_TEST_FILE_KEY"
    settings, store = settings_for(home, raw)
    local_admin(store)
    doc = settings.view("sign_in")["settings"]
    doc["providers"][0]["name"] = "Renamed in the portal"
    settings.save("sign_in", doc, "m-admin")
    # The same reference at another field is still the admin's choice, and refused.
    moved = copy.deepcopy(doc)
    moved["providers"].append({**CLOUD, "client_secret": "env:PC_TEST_FILE_KEY"})
    with pytest.raises(SettingsError, match="server.json only"):
        settings.save("sign_in", moved, "m-admin")


def test_a_secret_shows_four_characters_only_when_long() -> None:
    assert secret_hint("abcdefghijkl") == "ijkl"
    assert secret_hint("short") == ""


def test_a_secret_set_outside_a_secret_field_is_refused(home: Path) -> None:
    settings, store = settings_for(home)
    local_admin(store)
    with pytest.raises(SettingsError, match="auth.session_hours"):
        settings.save("sign_in", {"session_hours": {"set": "x"}}, "m-admin")


# -- the lockout guard -------------------------------------------------------------------


def test_local_sign_in_stays_on_while_no_admin_has_another_way_in(home: Path) -> None:
    settings, store = settings_for(home)
    local_admin(store)
    with pytest.raises(SettingsError) as caught:
        settings.save("sign_in", {"providers": [], "local_login": False}, "m-admin")
    assert caught.value.code == "lockout" and caught.value.status == 409
    store.upsert_member(
        provider="corp",
        issuer=IDP_ISSUER,
        subject="s",
        email="boss@corp.example",
        name="Boss",
        groups=(),
        make_admin=True,
    )
    corp = raw_config()["auth"]["providers"]
    config, _ = settings.save("sign_in", {"providers": corp, "local_login": False}, "m-admin")
    assert config.auth.local_login is False


def test_the_registry_tells_config_from_records() -> None:
    assert SECTIONS_BY_ID["sign_in"].is_config is True
    assert SECTIONS_BY_ID["users"].is_config is False
    assert all(s.id.isidentifier() for s in SECTIONS_BY_ID.values())


def test_a_sign_in_lasts_until_sign_out_unless_hours_are_set(home: Path) -> None:
    settings, store = settings_for(home)
    local_admin(store)
    auth = settings.effective().auth
    assert auth.session_hours == 0 and auth.session_seconds == NEVER_EXPIRES_SECONDS
    settings.save("sign_in", {"session_hours": 8}, "m-admin")
    assert settings.effective().auth.session_seconds == 8 * 3600
