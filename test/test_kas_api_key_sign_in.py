"""``agent.kas_api_key_sign_in``: Kiro Crew's own engine bundle signs in with ``KIRO_API_KEY``.

Off by default. On, only an empty vault plus a set key move the bundle plan to
cli-owned, so the launch hands the engine the key, Crew answers no credential
callback for that process, and the identity sweep counts the key.
"""

from __future__ import annotations

import json
import logging
from types import SimpleNamespace

import pytest

from kiro_crew.acp import kas_bundle, kas_route
from kiro_crew.acp.harness import kas as kas_harness
from kiro_crew.acp.harness.base import SpawnContext
from kiro_crew.agent_sdk import host_auth
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
from kiro_crew.auth import bridge
from kiro_crew.config import loader as loader_mod
from kiro_crew.config.sections_agent import AgentConfig
from kiro_crew.kiro_prerequisite_identity import _combine_identity_fingerprints
from kiro_crew.kiro_prerequisite_spawn_identity import spawned_under

_KEY = "kas-api-key-under-test"


@pytest.fixture
def inputs(monkeypatch, tmp_path):
    """The predicate's three inputs: the opt-in, the vault, and the data home's ``.env``."""
    home = tmp_path / "crew"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    state = {"on": True, "vault": False}

    def load(*_args, **_kwargs):
        return SimpleNamespace(agent=SimpleNamespace(kas_api_key_sign_in=state["on"]))

    monkeypatch.setattr(loader_mod.KiroCrewConfig, "load", load)
    monkeypatch.setattr(bridge, "vault_holds_identity", lambda **_kw: state["vault"])
    state["env_file"] = home / ".env"
    return state


@pytest.mark.parametrize("stored", [True, False])
def test_on_by_default_and_a_stored_value_is_loaded(monkeypatch, tmp_path, stored):
    assert AgentConfig().kas_api_key_sign_in is True
    home = tmp_path / "crew"
    home.mkdir()
    (home / "config.json").write_text(
        json.dumps({"agent": {"kas_api_key_sign_in": stored}}), encoding="utf-8"
    )
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    loader_mod._invalidate_config_cache()
    assert loader_mod.KiroCrewConfig.load().agent.kas_api_key_sign_in is stored


def test_on_with_an_empty_vault_and_an_inherited_key(inputs):
    assert bridge.api_key_sign_in_applies({"KIRO_API_KEY": _KEY}) is True


def test_on_with_the_key_only_in_the_data_home_env_file(inputs):
    inputs["env_file"].write_text(f"KIRO_API_KEY={_KEY}\n", encoding="utf-8")
    assert bridge.api_key_sign_in_applies({}) is True


def test_off_an_ambient_key_has_no_effect(inputs):
    inputs["on"] = False
    assert bridge.api_key_sign_in_applies({"KIRO_API_KEY": _KEY}) is False


def test_a_stored_sign_in_wins_over_the_key(inputs):
    inputs["vault"] = True
    assert bridge.api_key_sign_in_applies({"KIRO_API_KEY": _KEY}) is False


def test_machine_mode_wins_over_the_key(inputs, monkeypatch):
    monkeypatch.setattr(
        "kiro_crew.agent_sdk.kas_machine.configured_machine_auth", lambda: SimpleNamespace()
    )
    assert bridge.api_key_sign_in_applies({"KIRO_API_KEY": _KEY}) is False


def test_on_with_no_key_anywhere_keeps_the_vault(inputs):
    assert bridge.api_key_sign_in_applies({}) is False


def test_the_key_waits_only_while_a_stored_sign_in_keeps_it_out(inputs, monkeypatch):
    """The other half of the predicate: same opt-in, machine mode and key, with a
    sign-in stored. A workload identity is not a sign-in a sign-out removes."""
    environ = {"KIRO_API_KEY": _KEY}
    assert bridge.api_key_waits_on_sign_out(environ) is False  # empty vault: the key signs in
    inputs["vault"] = True
    assert bridge.api_key_waits_on_sign_out(environ) is True
    assert bridge.api_key_waits_on_sign_out({}) is False  # no key to wait
    inputs["on"] = False
    assert bridge.api_key_waits_on_sign_out(environ) is False
    inputs["on"] = True
    monkeypatch.setattr("kiro_crew.workload_identity.active", lambda: True)
    assert bridge.api_key_waits_on_sign_out(environ) is False
    monkeypatch.setattr("kiro_crew.workload_identity.active", lambda: False)
    monkeypatch.setattr(
        "kiro_crew.agent_sdk.kas_machine.configured_machine_auth", lambda: SimpleNamespace()
    )
    assert bridge.api_key_waits_on_sign_out(environ) is False


def test_an_unread_config_is_named_as_what_keeps_the_key_off(inputs, monkeypatch):
    """The key is set and nothing is stored: a sign-in is not what fixes the chat."""
    from kiro_crew.config.loader import KiroCrewConfig

    environ = {"KIRO_API_KEY": _KEY}
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls: SimpleNamespace()))
    monkeypatch.setattr(bridge, "_read_whole", lambda _cfg: False)
    assert bridge.api_key_off_for_unread_config(environ) is True
    assert bridge.api_key_off_for_unread_config({}) is False
    inputs["vault"] = True  # a stored sign-in is used: the key does not matter
    assert bridge.api_key_off_for_unread_config(environ) is False
    inputs["vault"] = False
    monkeypatch.setattr(bridge, "_read_whole", lambda _cfg: True)
    assert bridge.api_key_off_for_unread_config(environ) is False


def _bundle(tmp_path):
    return SimpleNamespace(
        version="0.66.104", node_version="22", node_bin=tmp_path / "node", acp_server=tmp_path / "s"
    )


def _spawn_context(tmp_path):
    return SpawnContext(
        agent="a",
        work_dir=str(tmp_path),
        model=None,
        environ={"KIRO_API_KEY": _KEY},
        home=tmp_path,
    )


async def _bundle_plan(monkeypatch, tmp_path, applies):
    async def answer(environ):
        assert environ == {"KIRO_API_KEY": _KEY}
        return applies

    monkeypatch.setattr(kas_bundle, "installed_bundle", lambda: _bundle(tmp_path))
    monkeypatch.setattr(kas_harness, "api_key_sign_in_applies_off_loop", answer)
    return await kas_harness.KasHarness().resolve_spawn(_spawn_context(tmp_path))


@pytest.mark.asyncio
async def test_the_bundle_plan_is_cli_owned_when_the_key_signs_in(monkeypatch, tmp_path, caplog):
    with caplog.at_level(logging.DEBUG):
        plan = await _bundle_plan(monkeypatch, tmp_path, applies=True)
    assert plan.engine_bundle is True
    assert plan.host_auth is False
    assert "KAS auth owner=KIRO_API_KEY" in caplog.text
    assert _KEY not in caplog.text


@pytest.mark.asyncio
async def test_the_bundle_plan_stays_crew_owned_otherwise(monkeypatch, tmp_path):
    plan = await _bundle_plan(monkeypatch, tmp_path, applies=False)
    assert plan.engine_bundle is True
    assert plan.host_auth is True


@pytest.mark.asyncio
@pytest.mark.parametrize("stored", [True, False])
async def test_a_sign_in_message_names_the_sign_out_only_where_the_key_waits(
    inputs, monkeypatch, tmp_path, stored
):
    """The opt-in is on and the key is set. With a sign-in stored, the engine is
    started on it and its sign-in message ends with the sign-out that lets the key
    in; with none, the key signs in and the message names no sign-out."""
    inputs["vault"] = stored
    monkeypatch.delenv("KIROCREW_POD", raising=False)
    monkeypatch.setattr(kas_route, "_LAST_SPAWN_ROUTE", None)
    monkeypatch.setattr(kas_bundle, "installed_bundle", lambda: _bundle(tmp_path))
    harness = kas_harness.KasHarness()
    plan = await harness.resolve_spawn(_spawn_context(tmp_path))
    assert plan.engine_bundle is True
    assert plan.host_auth is stored  # Crew-owned on the stored sign-in, else the key's
    assert kas_route.last_spawn_route() == harness.spawn_route
    message = host_auth.signed_out_message(ACP_BACKEND_KAS, route=harness.spawn_route)
    assert ("run `kirocrew kas logout`, then `kirocrew restart`." in message) is stored
    assert _KEY not in message


@pytest.mark.parametrize("host_auth, spared", [(True, True), (False, False)])
def test_a_key_rotation_retires_only_a_key_signed_in_bundle_process(host_auth, spared):
    """Pins the seam the plan relies on: a ``host_auth=False`` runtime's key component counts."""
    stamp = _combine_identity_fingerprints("store-digest", "", api_key="old-key-digest")
    live = _combine_identity_fingerprints("store-digest", "", api_key="new-key-digest")
    runtime = SimpleNamespace(
        acp_backend=ACP_BACKEND_KAS, _kas_host_auth=host_auth, spawn_identity=stamp
    )
    assert spawned_under(SimpleNamespace(_runtime=runtime), live) is spared


def test_a_keyed_engine_launch_remembers_which_key_it_was_handed(monkeypatch):
    """The model list a session records is the key's seat's, so the launch keeps the
    account key of the key it handed over; a relay or a Crew-owned launch keeps none."""
    from kiro_crew.agent_sdk.engine_sign_in import api_key_identity

    monkeypatch.setattr(kas_harness, "_runs_crew_engine_bundle", lambda binary: binary == "node")
    harness = kas_harness.KasHarness()
    assert harness.spawn_api_key_identity == ""

    harness.apply_spawn_env({"KIRO_API_KEY": _KEY}, spawned_binary="node", cli_owned_auth=True)
    assert harness.spawn_api_key_identity == api_key_identity(_KEY)
    assert _KEY not in harness.spawn_api_key_identity

    harness.apply_spawn_env({"KIRO_API_KEY": _KEY}, spawned_binary="kiro-cli", cli_owned_auth=True)
    assert harness.spawn_api_key_identity == ""

    harness.apply_spawn_env({"KIRO_API_KEY": _KEY}, spawned_binary="node", cli_owned_auth=True)
    harness.apply_spawn_env({"KIRO_API_KEY": _KEY}, spawned_binary="node", cli_owned_auth=False)
    assert harness.spawn_api_key_identity == ""
