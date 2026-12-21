"""An unset ``agent.kas_api_key_sign_in`` on an install that used Kiro CLI.

The ``a-kiro-api-key-signs-in-an-install-that-used-kiro-cli`` entry in
``docs/decisions/``: on such an install a ``KIRO_API_KEY`` the gateway starts with
signs Kiro Crew's engine in while the setting is not saved. A saved value wins,
``false`` included (what Remove key writes), a stored Kiro Crew sign-in still comes
first unless ``agent.kas_api_key_first``, and any other install keeps the opt-in.
Nothing is written to ``config.json`` for this.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from kiro_crew import kiro_cli_install
from kiro_crew.auth import bridge
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard.handlers import agents, kas_api_key, kas_login
from kiro_crew.testing.synthetic_credentials import synth

_KEY = "ksk_" + synth(40)
_ENV = {"KIRO_API_KEY": _KEY}


@pytest.fixture
def crew(monkeypatch, tmp_path):
    """A data home and HOME of the test's own, no machine mode, no stored sign-in."""
    home = tmp_path / "crew"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("KIRO_API_KEY", raising=False)
    monkeypatch.delenv("_KIROCREW_LAUNCH_CRED_KEYS", raising=False)
    monkeypatch.setattr(
        "kiro_crew.kiro_prerequisite.kiro_identity_store_path",
        lambda *_a, **_k: tmp_path / "kiro-cli" / "data.sqlite3",
    )
    monkeypatch.setattr("kiro_crew.agent_sdk.kas_machine.configured_machine_auth", lambda: None)
    monkeypatch.setattr("kiro_crew.workload_identity.active", lambda: False)
    state = {"vault": False}
    monkeypatch.setattr(bridge, "vault_holds_identity", lambda **_kw: state["vault"])
    home_state = SimpleNamespace(path=home, state=state)
    return home_state


def _write(crew, agent: dict, **sections) -> None:
    document = {"agent": agent, **sections}
    (crew.path / "config.json").write_text(json.dumps(document), encoding="utf-8")


def _stored_agent(crew) -> dict:
    return json.loads((crew.path / "config.json").read_text(encoding="utf-8"))["agent"]


def test_unset_on_a_kiro_cli_install_signs_in_with_the_key(crew):
    _write(crew, {"acp_backend": "kiro"})
    assert bridge.api_key_sign_in_setting() is True
    assert bridge.api_key_sign_in_applies(_ENV) is True


def test_unset_on_a_bot_pinned_to_kiro_cli_signs_in_with_the_key(crew):
    _write(crew, {"acp_backend": "kas"}, agents={"helper": {"acp_backend": "kiro"}})
    assert bridge.api_key_sign_in_applies(_ENV) is True


def test_unset_on_a_fresh_install_keeps_the_opt_in(crew):
    _write(crew, {"acp_backend": "kas"})
    assert bridge.api_key_sign_in_setting() is False
    assert bridge.api_key_sign_in_applies(_ENV) is False


def test_the_remembered_install_survives_a_later_harness_save(crew):
    _write(crew, {"acp_backend": "kiro"})
    assert kiro_cli_install.remember() is True
    _write(crew, {"acp_backend": "kas"})
    assert bridge.api_key_sign_in_applies(_ENV) is True


def test_a_saved_false_wins_on_a_kiro_cli_install(crew):
    _write(crew, {"acp_backend": "kiro", "kas_api_key_sign_in": False})
    assert kiro_cli_install.remember() is True
    assert bridge.api_key_sign_in_applies(_ENV) is False


def test_a_false_in_the_local_overlay_wins_too(crew):
    _write(crew, {"acp_backend": "kiro"})
    (crew.path / "config.local.json").write_text(
        json.dumps({"agent": {"kas_api_key_sign_in": False}}), encoding="utf-8"
    )
    assert bridge.api_key_sign_in_applies(_ENV) is False


def test_a_saved_true_works_on_a_fresh_install(crew):
    _write(crew, {"acp_backend": "kas", "kas_api_key_sign_in": True})
    assert bridge.api_key_sign_in_applies(_ENV) is True


def test_no_key_set_no_key_sign_in(crew):
    _write(crew, {"acp_backend": "kiro"})
    assert bridge.api_key_sign_in_applies({}) is False


@pytest.mark.parametrize("first", [False, True])
def test_a_stored_sign_in_comes_first_unless_the_key_is_put_first(crew, first):
    agent = {"acp_backend": "kiro"}
    if first:
        agent["kas_api_key_first"] = True
    _write(crew, agent)
    crew.state["vault"] = True
    assert bridge.api_key_sign_in_applies(_ENV) is first
    assert bridge.api_key_waits_on_sign_out(_ENV) is (not first)


def test_an_unreadable_config_does_not_read_as_unset(crew):
    """A ``config.json`` that cannot be parsed may hold the owner's ``false``."""
    assert kiro_cli_install.create_marker(kiro_cli_install.MARKER_FILENAME) is True
    (crew.path / "config.json").write_text("{not json", encoding="utf-8")
    assert bridge.api_key_sign_in_applies(_ENV) is False


@pytest.mark.parametrize(
    ("agent", "verdict"),
    [
        ({"acp_backend": "kiro"}, "key on none"),
        ({"acp_backend": "kiro", "kas_api_key_sign_in": False}, "key off base"),
        ({"acp_backend": "kas"}, "key off none"),
    ],
    ids=["kiro-cli-install-unset", "saved-false-wins", "fresh-install"],
)
def test_the_container_start_reads_the_setting_as_the_gateway_does(crew, agent, verdict):
    """The entrypoint's verdict answers an unset setting as the spawn does, and
    writes nothing to ``config.json``."""
    _write(crew, agent)
    before = (crew.path / "config.json").read_bytes()
    assert bridge.container_api_key_verdict(_ENV) == verdict
    assert (crew.path / "config.json").read_bytes() == before
    # The gateway's own read (whose load may rewrite the file) agrees.
    assert (bridge.api_key_sign_in_setting() is True) == (" on " in f" {verdict} ")


def test_the_container_start_reads_a_config_with_no_agent_section_as_unset(crew):
    """A ``config.json`` with no ``agent`` section on a former Kiro CLI install
    reads on, as the gateway reads it, and stays unwritten."""
    (crew.path / "config.json").write_text(
        json.dumps({"agents": {"helper": {"acp_backend": "kiro"}}}), encoding="utf-8"
    )
    before = (crew.path / "config.json").read_bytes()
    assert bridge.container_api_key_verdict(_ENV) == "key on none"
    assert (crew.path / "config.json").read_bytes() == before
    assert bridge.api_key_sign_in_setting() is True


def test_the_container_start_reads_an_unreadable_config_as_off(crew):
    assert kiro_cli_install.create_marker(kiro_cli_install.MARKER_FILENAME) is True
    (crew.path / "config.json").write_text("{not json", encoding="utf-8")
    assert bridge.container_api_key_verdict(_ENV).startswith("key off ")


def test_a_whole_config_save_leaves_the_setting_unset(crew):
    """``save()`` publishes every field; an undeclared ``false`` would end the default."""
    _write(crew, {"acp_backend": "kiro"})
    KiroCrewConfig.load().save()
    assert "kas_api_key_sign_in" not in _stored_agent(crew)
    assert bridge.api_key_sign_in_applies(_ENV) is True


def test_a_whole_config_save_keeps_a_saved_false(crew):
    _write(crew, {"acp_backend": "kiro", "kas_api_key_sign_in": False})
    KiroCrewConfig.load().save()
    assert _stored_agent(crew)["kas_api_key_sign_in"] is False
    assert bridge.api_key_sign_in_applies(_ENV) is False


class _Request:
    """The owner's dashboard request, as ``kas_login``'s owner gate reads it."""

    def __init__(self):
        sessions = SimpleNamespace(retire_kiro_identity_sessions=self._retire)
        self.app = {"state": SimpleNamespace(owner_id="", sessions=sessions)}
        self.path = "/api/kas-login/api-key/remove"
        self._items = {"app": "", "user": "local-app"}

    async def _retire(self, **_kwargs):
        return [], True

    def __getitem__(self, key):
        return self._items[key]

    def __contains__(self, key):
        return key in self._items

    def get(self, key, default=""):
        return self._items.get(key, default)


@pytest.mark.asyncio
async def test_stop_using_a_launch_key_saves_false_and_a_later_save_keeps_it(crew, monkeypatch):
    """Stop using key on a launch-provided key writes ``false``, which outlives a
    whole-config save and keeps the key out on a Kiro CLI install."""
    monkeypatch.setenv("KIRO_API_KEY", _KEY)
    monkeypatch.setenv("_KIROCREW_LAUNCH_CRED_KEYS", "KIRO_API_KEY")
    monkeypatch.setattr(agents, "_config_lock", asyncio.Lock())
    monkeypatch.setattr(bridge, "vault_identity_fingerprint", lambda: "")
    monkeypatch.setattr(
        kas_login, "sel", lambda: SimpleNamespace(log_api_access=lambda **_kw: None)
    )
    _write(crew, {"acp_backend": "kiro"})
    assert bridge.api_key_sign_in_applies(_ENV) is True

    response = await kas_api_key.api_kas_api_key_remove(_Request())

    assert response.status == 200
    assert _stored_agent(crew)["kas_api_key_sign_in"] is False
    assert bridge.api_key_sign_in_applies(_ENV) is False
    KiroCrewConfig.load().save()
    assert _stored_agent(crew)["kas_api_key_sign_in"] is False
    assert bridge.api_key_sign_in_applies(_ENV) is False
