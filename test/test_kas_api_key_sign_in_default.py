"""``agent.kas_api_key_sign_in`` is on by default, on every install.

The ``docs/decisions/`` entry
``a-kiro-api-key-signs-kiro-crew-in-on-every-install-unless-the-owner-turned-it-off``: a ``KIRO_API_KEY`` the
gateway starts with signs Kiro Crew's engine in unless the owner turned the setting
off. The ``false`` that v0.14.0 to v0.17.0-rc.3 wrote into ``config.json`` on every
whole-config save is removed once on load, as a superseded default, from a file such
a build last stamped. A ``false`` set after that wins, as does one in a file a
0.17.0-rc.4 or later build stamped or one with no stamp, or in ``config.local.json`` (what Stop using key
and Remove key write), and a stored Kiro Crew sign-in still comes first unless
``agent.kas_api_key_first``.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from kiro_crew.auth import bridge
from kiro_crew.config import superseded_defaults
from kiro_crew.config.loader import KiroCrewConfig, _invalidate_config_cache
from kiro_crew.dashboard.handlers import agents, kas_api_key, kas_login
from kiro_crew.testing.synthetic_credentials import synth

_KEY = "ksk_" + synth(40)
_ENV = {"KIRO_API_KEY": _KEY}
_SIGN_IN = "agent.kas_api_key_sign_in"

#: The ``agent`` section a v0.16.1 first start saves: every field, the key
#: sign-in switch written as its then default, ``false``.
_V0161_AGENT = {
    "acp_backend": "kas",
    "kas_api_key_first": False,
    "kas_api_key_sign_in": False,
    "kas_persist_mcp_sign_in": True,
}
#: The stamp that save writes beside it.
_V0161 = {"meta": {"lastTouchedVersion": "0.16.1"}}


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
    _invalidate_config_cache()
    yield SimpleNamespace(path=home, state=state)
    _invalidate_config_cache()


def _write(crew, agent: dict, **sections) -> None:
    document = {"agent": agent, **sections}
    (crew.path / "config.json").write_text(json.dumps(document), encoding="utf-8")
    _invalidate_config_cache()


def _write_local(crew, document: dict) -> None:
    (crew.path / "config.local.json").write_text(json.dumps(document), encoding="utf-8")
    _invalidate_config_cache()


def _stored_agent(crew) -> dict:
    return json.loads((crew.path / "config.json").read_text(encoding="utf-8"))["agent"]


def _adopt_the_stale_false(crew) -> None:
    """Spend the one-shot adoption, as the first load after the upgrade does."""
    _write(crew, dict(_V0161_AGENT), **_V0161)
    assert KiroCrewConfig.load().agent.kas_api_key_sign_in is True
    assert superseded_defaults.adopted_superseded() == {_SIGN_IN: False}


@pytest.mark.parametrize("backend", ["kas", "kiro"])
def test_unset_signs_in_with_the_key_on_any_install(crew, backend):
    _write(crew, {"acp_backend": backend})
    assert bridge.api_key_sign_in_setting() is True
    assert bridge.api_key_sign_in_applies(_ENV) is True


def test_no_config_file_signs_in_with_the_key(crew):
    assert bridge.api_key_sign_in_setting() is True
    assert bridge.api_key_sign_in_applies(_ENV) is True


def test_the_false_an_earlier_release_wrote_is_removed_once(crew):
    """A v0.16.1 first start saved ``false``; the first load after the upgrade
    removes it, so the key signs in, and the file holds no value for it."""
    _write(crew, dict(_V0161_AGENT), **_V0161)
    assert bridge.api_key_sign_in_applies(_ENV) is True
    assert "kas_api_key_sign_in" not in _stored_agent(crew)
    assert superseded_defaults.adopted_superseded() == {_SIGN_IN: False}


@pytest.mark.parametrize(
    "stamp",
    [
        "0.17.0-rc.3",
        "0.17.0rc3",
        "0.17.0-insider.3",
        "0.17.0-rc.3.dev20261210120000",
        "0.17.0.dev20261210120000",
        "0.17.0-nightly.20261210t120000",
        "0.16.1",
        "0.14.0",
    ],
)
def test_the_false_any_build_before_0_17_0_rc_4_wrote_is_removed(crew, stamp):
    _write(crew, dict(_V0161_AGENT), meta={"lastTouchedVersion": stamp})
    assert bridge.api_key_sign_in_applies(_ENV) is True


@pytest.mark.parametrize(
    "meta",
    [
        {"lastTouchedVersion": "0.17.0-rc.4"},
        {"lastTouchedVersion": "0.17.0rc4"},
        {"lastTouchedVersion": "0.17.0-insider.4"},
        {"lastTouchedVersion": "0.17.0-rc.4.dev20261221120000"},
        {"lastTouchedVersion": "0.17.0-rc.4-nightly.20261221t120000"},
        {"lastTouchedVersion": "0.17.0"},
        {"lastTouchedVersion": "0.17.0.7"},
        {"lastTouchedVersion": "0.17.1"},
        {"lastTouchedVersion": "0.18.0"},
        {"lastTouchedVersion": "0.18.0.dev20261219120000"},
        {"lastTouchedVersion": "0.18.0-nightly.20261219t120000"},
        {"lastTouchedVersion": "0.18.0rc1"},
        None,
    ],
    ids=[
        "0.17-rc4",
        "0.17-rc4-wheel",
        "0.17-insider4",
        "0.17-rc4-nightly-wheel",
        "0.17-rc4-nightly-desktop",
        "0.17-release",
        "0.17-build",
        "0.17-patch",
        "release",
        "nightly-wheel",
        "nightly-desktop",
        "insider",
        "no-stamp",
    ],
)
def test_a_false_in_a_file_a_key_controls_build_last_wrote_is_kept(crew, meta):
    """0.17.0-rc.4 and later carry Stop using key, which wrote its ``false`` with no
    ack, and a file with no stamp was written by hand or mounted: both hold the
    owner's choice."""
    sections = {} if meta is None else {"meta": meta}
    _write(crew, dict(_V0161_AGENT), **sections)
    assert bridge.container_api_key_verdict(_ENV) == "key off base"
    _invalidate_config_cache()
    assert bridge.api_key_sign_in_applies(_ENV) is False
    assert _stored_agent(crew)["kas_api_key_sign_in"] is False
    assert superseded_defaults.adopted_superseded() == {}


def test_a_false_set_after_the_adoption_keeps_the_key_off(crew):
    _adopt_the_stale_false(crew)
    _write(crew, dict(_V0161_AGENT), **_V0161)
    assert bridge.api_key_sign_in_applies(_ENV) is False
    assert bridge.api_key_sign_in_applies(_ENV) is False
    assert _stored_agent(crew)["kas_api_key_sign_in"] is False


def test_a_false_this_build_writes_is_kept_with_no_ack(crew):
    """A ``false`` written through ``config set`` or Settings stamps this build, so
    even a file an earlier release last wrote keeps it, and the ledger is untouched."""
    from kiro_crew.config.loader import update_config_locked

    _write(crew, {"acp_backend": "kas"}, **_V0161)

    def _set_off(doc: dict) -> dict:
        assert superseded_defaults.ack_explicit_write(_SIGN_IN, False) is False
        doc["agent"]["kas_api_key_sign_in"] = False
        return doc

    update_config_locked(mutate=_set_off)
    _invalidate_config_cache()
    assert not (crew.path / superseded_defaults.ACK_FILE_NAME).exists()
    assert bridge.api_key_sign_in_applies(_ENV) is False
    assert _stored_agent(crew)["kas_api_key_sign_in"] is False


def test_an_earlier_build_still_acks_the_false_it_writes(crew, monkeypatch):
    """On a build the removal reads as earlier (before 0.17.0-rc.4), the write's own
    stamp does not keep the ``false``, so the ack does."""
    import kiro_crew

    monkeypatch.setattr(kiro_crew, "__version__", "0.17.0-rc.3")
    assert superseded_defaults.ack_explicit_write(_SIGN_IN, False) is True
    _write(crew, dict(_V0161_AGENT), **_V0161)
    assert bridge.api_key_sign_in_applies(_ENV) is False
    assert _stored_agent(crew)["kas_api_key_sign_in"] is False


def test_a_repaired_config_reads_its_own_switch_without_a_restart(crew):
    """A whole-config error this process saw earlier does not keep a repaired
    file's ``true`` off."""
    (crew.path / "config.json").write_text("{not json", encoding="utf-8")
    _invalidate_config_cache()
    assert bridge.api_key_sign_in_setting() is False
    _write(crew, {"acp_backend": "kas", "kas_api_key_sign_in": True})
    assert bridge.api_key_sign_in_setting() is True


def test_a_false_in_the_local_overlay_wins(crew):
    _write(crew, {"acp_backend": "kas"})
    _write_local(crew, {"agent": {"kas_api_key_sign_in": False}})
    assert bridge.api_key_sign_in_applies(_ENV) is False


def test_a_saved_true_signs_in(crew):
    _write(crew, {"acp_backend": "kas", "kas_api_key_sign_in": True})
    assert bridge.api_key_sign_in_applies(_ENV) is True


def test_a_malformed_value_keeps_the_key_off(crew):
    """A present non-bool is not the owner's ``true``: it reads off, not default."""
    _write(crew, {"acp_backend": "kas", "kas_api_key_sign_in": "yes"})
    assert bridge.api_key_sign_in_setting() is False


def test_no_key_set_no_key_sign_in(crew):
    _write(crew, {"acp_backend": "kas"})
    assert bridge.api_key_sign_in_applies({}) is False


@pytest.mark.parametrize("first", [False, True])
def test_a_stored_sign_in_comes_first_unless_the_key_is_put_first(crew, first):
    agent = {"acp_backend": "kas"}
    if first:
        agent["kas_api_key_first"] = True
    _write(crew, agent)
    crew.state["vault"] = True
    assert bridge.api_key_sign_in_applies(_ENV) is first
    assert bridge.api_key_waits_on_sign_out(_ENV) is (not first)


def test_an_unreadable_config_keeps_the_key_off(crew):
    """A ``config.json`` that cannot be parsed may hold the owner's ``false``."""
    (crew.path / "config.json").write_text("{not json", encoding="utf-8")
    _invalidate_config_cache()
    assert bridge.api_key_sign_in_applies(_ENV) is False


@pytest.mark.parametrize(
    ("agent", "local", "verdict"),
    [
        ({"acp_backend": "kas"}, None, "key on none"),
        (dict(_V0161_AGENT), None, "key pending base"),
        ({"acp_backend": "kas", "kas_api_key_sign_in": True}, None, "key on base"),
        ({"acp_backend": "kas"}, {"agent": {"kas_api_key_sign_in": False}}, "key off local"),
        # A load that degrades a section writes nothing, so the stale false stays.
        (dict(_V0161_AGENT), {"workspaces": None}, "key off base"),
        # An overlay that cannot be read may hold the owner's false: off, even
        # under a saved true.
        ({"acp_backend": "kas", "kas_api_key_sign_in": True}, "{not json", "key off unreadable"),
    ],
    ids=[
        "unset",
        "earlier-release-false",
        "saved-true",
        "overlay-false",
        "degraded-overlay",
        "unreadable-overlay",
    ],
)
def test_the_container_start_reads_the_setting_as_the_gateway_does(crew, agent, local, verdict):
    """The entrypoint's verdict answers as the spawn does, and writes nothing."""
    _write(crew, agent, **_V0161)
    if isinstance(local, str):
        (crew.path / "config.local.json").write_text(local, encoding="utf-8")
        _invalidate_config_cache()
    elif local is not None:
        _write_local(crew, local)
    before = (crew.path / "config.json").read_bytes()
    assert bridge.container_api_key_verdict(_ENV) == verdict
    assert (crew.path / "config.json").read_bytes() == before
    assert superseded_defaults.adopted_superseded() == {}
    # The gateway's own read (whose load may rewrite the file) agrees. The verdict
    # runs in the entrypoint's own process, so the gateway starts with no cache.
    _invalidate_config_cache()
    # Pending reads on once the gateway's own load has written the removal.
    reads_on = verdict.split()[1] in ("on", "pending")
    assert (bridge.api_key_sign_in_setting() is True) == reads_on


def test_the_container_start_reads_a_false_set_after_the_adoption_as_off(crew):
    _adopt_the_stale_false(crew)
    _write(crew, dict(_V0161_AGENT), **_V0161)
    assert bridge.container_api_key_verdict(_ENV) == "key off base"
    assert bridge.api_key_sign_in_setting() is False


def test_the_container_start_reads_a_kept_false_under_an_unreadable_overlay_as_unreadable(crew):
    """The overlay may hold the owner's value, so its repair comes before a write
    to the switch in config.json."""
    _adopt_the_stale_false(crew)
    _write(crew, dict(_V0161_AGENT), **_V0161)
    (crew.path / "config.local.json").write_text("{not json", encoding="utf-8")
    _invalidate_config_cache()
    assert bridge.container_api_key_verdict(_ENV) == "key off unreadable"
    assert bridge.api_key_sign_in_setting() is False


def test_the_container_start_reads_a_config_with_no_agent_section_as_on(crew):
    (crew.path / "config.json").write_text(json.dumps({"agents": {}}), encoding="utf-8")
    _invalidate_config_cache()
    before = (crew.path / "config.json").read_bytes()
    assert bridge.container_api_key_verdict(_ENV) == "key on none"
    assert (crew.path / "config.json").read_bytes() == before
    assert bridge.api_key_sign_in_setting() is True


def test_the_container_start_reads_an_unreadable_config_as_off(crew):
    (crew.path / "config.json").write_text("{not json", encoding="utf-8")
    _invalidate_config_cache()
    assert bridge.container_api_key_verdict(_ENV) == "key off unreadable"


@pytest.mark.parametrize("name", ["config.local.json", "config.json"])
def test_a_config_link_whose_target_is_gone_keeps_the_key_off(crew, tmp_path, name):
    """The file the link names may hold the owner's false, so the key stays off
    until it can be read, in the gateway and at the container start."""
    if name == "config.local.json":
        _write(crew, {"acp_backend": "kas"})
    (crew.path / name).symlink_to(tmp_path / "unmounted" / name)
    _invalidate_config_cache()
    assert bridge.api_key_sign_in_setting() is False
    assert bridge.api_key_sign_in_applies(_ENV) is False
    assert bridge.container_api_key_verdict(_ENV) == "key off unreadable"


def test_a_whole_config_save_leaves_the_setting_unset(crew):
    """``save()`` publishes every field; an undeclared value would pin the default."""
    _write(crew, {"acp_backend": "kas"})
    KiroCrewConfig.load().save()
    assert "kas_api_key_sign_in" not in _stored_agent(crew)
    assert bridge.api_key_sign_in_applies(_ENV) is True


def test_a_first_start_save_leaves_the_setting_unset(crew):
    """``kirocrew server`` saves ``KiroCrewConfig()`` when there is no config.json."""
    KiroCrewConfig().save()
    assert "kas_api_key_sign_in" not in _stored_agent(crew)
    assert bridge.api_key_sign_in_applies(_ENV) is True


def test_a_whole_config_save_keeps_a_saved_false(crew):
    _adopt_the_stale_false(crew)
    _write(crew, {"acp_backend": "kas", "kas_api_key_sign_in": False})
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
async def test_stop_using_key_saves_its_false_past_a_ledger_that_cannot_be_read(crew, monkeypatch):
    """The write keeps the ``false`` itself, so a broken ledger neither stops the
    owner turning the key off nor gets rewritten."""
    monkeypatch.setenv("KIRO_API_KEY", _KEY)
    monkeypatch.setenv("_KIROCREW_LAUNCH_CRED_KEYS", "KIRO_API_KEY")
    monkeypatch.setattr(agents, "_config_lock", asyncio.Lock())
    monkeypatch.setattr(bridge, "vault_identity_fingerprint", lambda: "")
    monkeypatch.setattr(
        kas_login, "sel", lambda: SimpleNamespace(log_api_access=lambda **_kw: None)
    )
    _write(crew, {"acp_backend": "kas"}, **_V0161)
    ledger = crew.path / superseded_defaults.ACK_FILE_NAME
    ledger.write_text("{not json", encoding="utf-8")

    response = await kas_api_key.api_kas_api_key_remove(_Request())

    assert response.status == 200
    assert _stored_agent(crew)["kas_api_key_sign_in"] is False
    assert ledger.read_text(encoding="utf-8") == "{not json"
    _invalidate_config_cache()
    assert bridge.api_key_sign_in_applies(_ENV) is False


@pytest.mark.asyncio
async def test_stop_using_a_launch_key_saves_a_false_no_load_removes(crew, monkeypatch):
    """Stop using key on a launch-provided key writes a ``false`` this build stamps:
    it outlives a whole-config save and every later load, the first one after the
    upgrade included, and keeps the key out."""
    monkeypatch.setenv("KIRO_API_KEY", _KEY)
    monkeypatch.setenv("_KIROCREW_LAUNCH_CRED_KEYS", "KIRO_API_KEY")
    monkeypatch.setattr(agents, "_config_lock", asyncio.Lock())
    monkeypatch.setattr(bridge, "vault_identity_fingerprint", lambda: "")
    monkeypatch.setattr(
        kas_login, "sel", lambda: SimpleNamespace(log_api_access=lambda **_kw: None)
    )
    _write(crew, {"acp_backend": "kas"})
    assert bridge.api_key_sign_in_applies(_ENV) is True

    response = await kas_api_key.api_kas_api_key_remove(_Request())

    assert response.status == 200
    assert _stored_agent(crew)["kas_api_key_sign_in"] is False
    assert superseded_defaults.adopted_superseded() == {}
    _invalidate_config_cache()
    assert bridge.api_key_sign_in_applies(_ENV) is False
    KiroCrewConfig.load().save()
    assert _stored_agent(crew)["kas_api_key_sign_in"] is False
    assert bridge.api_key_sign_in_applies(_ENV) is False
    assert superseded_defaults.adopted_superseded() == {}
