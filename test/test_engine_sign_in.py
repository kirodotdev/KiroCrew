"""``agent_sdk.engine_sign_in``: the one answer to "what signs Crew's own engine in".

The order is the spawn's (machine mode, workload identity, a stored Kiro Crew
sign-in, ``KIRO_API_KEY`` under ``agent.kas_api_key_sign_in``, nothing), and the
account key it returns is what the model catalog and the credit reading are kept
under. A key's account key is never the key and changes with it.
"""

from __future__ import annotations

import json
import logging
from types import SimpleNamespace

import pytest

from kiro_crew.agent_sdk import engine_sign_in as es
from kiro_crew.agent_sdk import kas_bundle, kas_machine, kas_model_catalog
from kiro_crew.auth import bridge
from kiro_crew.config.paths import data_home

_KEY = "FAKE-kiro-api-key-under-test"
_FP = "vault-fingerprint-a"


@pytest.fixture
def host(monkeypatch):
    """A Crew on its own engine with the opt-in on, a key in the data home's ``.env``,
    an empty vault, no machine mode and no workload identity. Each test moves one input."""
    home = data_home()
    home.mkdir(parents=True, exist_ok=True)
    state = SimpleNamespace(
        home=home, fingerprint="", vault=False, machine=None, bundle=True, workload=False
    )

    def write_config(**agent):
        settings = {"acp_backend": "kas", "kas_bundle": True, "kas_api_key_sign_in": True}
        settings.update(agent)
        (home / "config.json").write_text(json.dumps({"agent": settings}), encoding="utf-8")

    def write_key(value):
        (home / ".env").write_text(f"KIRO_API_KEY={value}\n" if value else "", encoding="utf-8")

    state.write_config, state.write_key = write_config, write_key
    write_config()
    write_key(_KEY)
    monkeypatch.delenv("KIRO_API_KEY", raising=False)
    monkeypatch.setattr(bridge, "vault_identity_claims", lambda: (state.fingerprint, {}))
    monkeypatch.setattr(bridge, "vault_holds_identity", lambda **_kw: state.vault)
    monkeypatch.setattr(kas_machine, "configured_machine_auth", lambda: state.machine)
    monkeypatch.setattr(kas_bundle, "kas_route", lambda: SimpleNamespace(bundle=state.bundle))
    monkeypatch.setattr("kiro_crew.workload_identity.active", lambda: state.workload)
    monkeypatch.setattr("kiro_crew.workload_identity.catalog_identity", lambda: "workload-key")
    return state


def test_key_only_is_the_key_with_its_own_account_key(host):
    signin = es.engine_sign_in()
    assert signin.kind == es.API_KEY
    assert signin.identity == es.api_key_identity(_KEY)
    assert signin.key_ignored is False


def test_the_key_from_the_environment_and_from_the_env_file_are_one_account(host, monkeypatch):
    from_file = es.engine_sign_in().identity
    host.write_key("")
    monkeypatch.setenv("KIRO_API_KEY", _KEY)
    assert es.engine_sign_in() == es.EngineSignIn(es.API_KEY, from_file)


def test_a_keys_account_key_is_not_the_key_and_changes_with_it(host, caplog):
    with caplog.at_level(logging.DEBUG):
        first = es.engine_sign_in().identity
        host.write_key(_KEY + "-rotated")
        second = es.engine_sign_in().identity
    assert first.startswith(es.API_KEY_IDENTITY_PREFIX) and second != first
    assert _KEY not in first and _KEY not in second
    assert _KEY not in caplog.text
    # Keyed by a salt this process made: the bare digest of the key is not it.
    import hashlib

    assert hashlib.sha256(_KEY.encode()).hexdigest() not in first


def test_a_stored_sign_in_wins_and_the_key_is_ignored(host):
    host.fingerprint, host.vault = _FP, True
    assert es.engine_sign_in() == es.EngineSignIn(es.LOGIN, _FP, key_ignored=True)


def test_a_lapsed_stored_sign_in_still_owns_the_engine(host):
    """The vault holds an entry that names no account: the spawn is still Crew's."""
    host.vault = True
    assert es.engine_sign_in() == es.EngineSignIn(es.LOGIN, "", key_ignored=True)


def test_setting_off_a_set_key_signs_nothing_in(host):
    host.write_config(kas_api_key_sign_in=False)
    assert es.engine_sign_in() == es.EngineSignIn(es.NONE, "", key_ignored=True)


def test_no_key_and_no_sign_in_is_none(host):
    host.write_key("")
    assert es.engine_sign_in() == es.EngineSignIn(es.NONE)


def test_the_key_removed_while_running_turns_the_answer_to_none(host):
    assert es.engine_sign_in().kind == es.API_KEY
    host.write_key("")
    assert es.engine_sign_in().kind == es.NONE


@pytest.mark.parametrize(
    "off_engine",
    [{"acp_backend": "kiro"}, {"bundle": False}],
    ids=["kiro-cli-harness", "relay-route"],
)
def test_off_crews_own_engine_the_key_is_kiro_clis_and_not_this_answer(host, off_engine):
    if "bundle" in off_engine:
        host.bundle = False
    else:
        host.write_config(**off_engine)
    assert es.engine_sign_in() == es.EngineSignIn(es.NONE)
    assert kas_model_catalog.vault_identity() == ""


def test_machine_mode_wins_over_everything(host):
    host.machine = SimpleNamespace(catalog_identity="machine:cell")
    host.fingerprint, host.vault = _FP, True
    assert es.engine_sign_in() == es.EngineSignIn(es.MACHINE, "machine:cell")


def test_a_workload_identity_is_its_own_account(host):
    host.workload = True
    assert es.engine_sign_in() == es.EngineSignIn(es.WORKLOAD, "workload-key", key_ignored=True)


def test_a_running_engines_stamp_never_takes_the_configured_key(host):
    """A process started on Crew's own sign-in keeps that answer when the vault empties
    and the key now applies to NEW chats: its harness passes its own launch's settings."""
    assert es.engine_sign_in(None) == es.EngineSignIn(es.NONE)
    host.fingerprint = _FP
    assert es.engine_sign_in(None) == es.EngineSignIn(es.LOGIN, _FP)


class TestTheCatalogKey:
    """``kas_model_catalog.vault_identity`` and ``spawn_identity`` are this answer's identity."""

    def test_the_readers_key_follows_the_sign_in(self, host):
        assert kas_model_catalog.vault_identity() == es.api_key_identity(_KEY)
        host.fingerprint, host.vault = _FP, True
        assert kas_model_catalog.vault_identity() == _FP
        host.machine = SimpleNamespace(catalog_identity="machine:cell")
        assert kas_model_catalog.vault_identity() == "machine:cell"

    def test_a_keyed_process_is_stamped_with_the_key_it_was_handed(self, host):
        """The key is swapped and a sign-in is stored after the launch: the retained
        engine still holds the old key, so its list stays the old key's."""
        started_on = es.api_key_identity(_KEY)
        harness = SimpleNamespace(spawn_api_key_identity=started_on, spawn_machine_auth=None)
        host.write_key(_KEY + "-rotated")
        host.fingerprint, host.vault = _FP, True
        assert kas_model_catalog.spawn_identity(harness) == started_on
        assert kas_model_catalog.vault_identity() == _FP

    def test_any_other_process_is_stamped_as_before(self, host):
        host.fingerprint, host.vault = _FP, True
        harness = SimpleNamespace(spawn_api_key_identity="", spawn_machine_auth=None)
        assert kas_model_catalog.spawn_identity(harness) == _FP
        machine = SimpleNamespace(catalog_identity="machine:cell")
        harness = SimpleNamespace(spawn_api_key_identity="", spawn_machine_auth=machine)
        assert kas_model_catalog.spawn_identity(harness) == "machine:cell"
