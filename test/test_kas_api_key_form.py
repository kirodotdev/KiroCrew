"""Settings > Kiro account's "Use a Kiro API key" form and ``agent.kas_api_key_first``.

The form saves ``KIRO_API_KEY`` in the data home's ``.env`` and turns on what makes
the built-in engine sign in with it; Remove key takes it out again. With
``agent.kas_api_key_first`` on, the key comes before a stored Kiro Crew sign-in.
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock, Mock

import pytest
from aiohttp import web

from kiro_crew.agent_sdk import engine_sign_in
from kiro_crew.auth import bridge
from kiro_crew.config import loader as loader_mod
from kiro_crew.config import loader_credentials
from kiro_crew.config.sections_agent import AgentConfig
from kiro_crew.dashboard.handlers import agents, kas_api_key, kas_login
from kiro_crew.testing.synthetic_credentials import synth
from kiro_crew.testing.wait import await_until

_KEY = "ksk_" + synth(40)


class _Sessions:
    def __init__(self):
        self.calls = 0
        self.options = []

    async def retire_kiro_identity_sessions(
        self, *, fingerprint="", spare_children=False, defer_sessions=False
    ):
        self.calls += 1
        self.options.append((fingerprint, spare_children))
        return [], True


class _Request:
    """The owner's dashboard request, as ``kas_login``'s owner gate reads it."""

    def __init__(self, body=None, *, user="local-app"):
        self.app = {"state": SimpleNamespace(owner_id="", sessions=_Sessions())}
        self._body = body
        self.path = "/api/kas-login/api-key"
        self._items = {"app": "", "user": user}

    def __getitem__(self, key):
        return self._items[key]

    def __contains__(self, key):
        return key in self._items

    def get(self, key, default=""):
        return self._items.get(key, default)

    async def json(self):
        if self._body is None:
            raise ValueError("no body")
        return self._body


@pytest.fixture
def home(monkeypatch, tmp_path):
    """A data home of its own, no key inherited, and a silent audit log."""
    from kiro_crew.agent_sdk import kas_bundle

    monkeypatch.setattr(kas_bundle, "installed_bundle", lambda **_kw: None)
    monkeypatch.setattr(kas_bundle, "host_platform_key", lambda *_a: "linux-x64")
    monkeypatch.setattr(kas_bundle, "host_node_key", lambda *_a: "linux-x64")
    monkeypatch.setattr("kiro_crew.constants._host_glibc_version", lambda: (2, 28))
    monkeypatch.delenv("KIROCREW_KAS_VERSION", raising=False)
    crew = tmp_path / "crew"
    crew.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(crew))
    monkeypatch.delenv("KIRO_API_KEY", raising=False)
    monkeypatch.delenv("_KIROCREW_LAUNCH_CRED_KEYS", raising=False)
    monkeypatch.setattr(agents, "_config_lock", asyncio.Lock())
    monkeypatch.setattr("kiro_crew.agent_sdk.kas_machine.configured_machine_auth", lambda: None)
    monkeypatch.setattr("kiro_crew.workload_identity.active", lambda: False)
    monkeypatch.setattr(
        "kiro_crew.agent_sdk.kas_bundle.kas_route", lambda: SimpleNamespace(bundle=True)
    )
    monkeypatch.setattr(bridge, "vault_holds_identity", lambda **_kw: False)
    monkeypatch.setattr(bridge, "vault_identity_fingerprint", lambda: "")

    class _NullSel:
        def log_api_access(self, **_kwargs):
            pass

    monkeypatch.setattr(kas_login, "sel", lambda: _NullSel())
    return crew


def _agent(crew) -> dict:
    return json.loads((crew / "config.json").read_text(encoding="utf-8")).get("agent", {})


def _env(crew) -> str:
    path = crew / ".env"
    return path.read_text(encoding="utf-8") if path.exists() else ""


def test_the_key_first_setting_is_off_by_default():
    assert AgentConfig().kas_api_key_first is False


@pytest.mark.parametrize(
    "key",
    ["", "short", "has space in it", "with#hash-in-the-key", 'quote"in-the-key', "x" * 5000],
)
def test_a_key_that_is_not_one_env_token_is_refused_without_quoting_it(key):
    problem = kas_api_key.key_problem(key)
    assert problem
    if key:
        assert key not in problem


@pytest.mark.asyncio
async def test_saving_writes_the_key_and_the_settings_and_recycles_agents(home):
    req = _Request({"key": f"  {_KEY}  ", "first": True})
    resp = await kas_api_key.api_kas_api_key_save(req)
    assert resp.status == 200, resp.text
    assert f"KIRO_API_KEY={_KEY}\n" in _env(home)
    agent = _agent(home)
    assert "kas_bundle" not in agent  # ignored, so a save does not write it
    assert agent["kas_api_key_sign_in"] is True
    assert agent["kas_api_key_first"] is True
    assert req.app["state"].sessions.calls == 1
    assert _KEY not in resp.text
    status = kas_api_key.key_status()
    assert status == {
        "api_key_source": "env_file",
        "api_key_first": True,
        "api_key_can_take_priority": True,
    }
    assert req.app["state"].sessions.options == [("", True)]


@pytest.mark.asyncio
@pytest.mark.parametrize("new_key", [False, True], ids=["settings-only", "new-key"])
async def test_save_keeps_a_remapped_kiro_cli_pick_on_kas(home, monkeypatch, new_key):
    (home / "config.json").write_text(
        json.dumps({"agent": {"kas_bundle": False, "acp_backend": "kiro"}}), encoding="utf-8"
    )
    monkeypatch.setattr("kiro_crew.acp_backends.kiro_cli_pick_backend", lambda: "kas")
    assert loader_mod.KiroCrewConfig.load().agent.acp_backend == "kas"
    if not new_key:
        (home / ".env").write_text(f"KIRO_API_KEY={_KEY}\n", encoding="utf-8")
    write = Mock(wraps=kas_api_key._write_agent_settings)
    monkeypatch.setattr(kas_api_key, "_write_agent_settings", write)

    resp = await kas_api_key.api_kas_api_key_save(
        _Request({"first": True, **({"key": _KEY} if new_key else {})})
    )

    assert resp.status == 200, resp.text
    write.assert_called_once()
    assert write.call_args.args[0]["acp_backend"] == "kas"
    assert _agent(home)["kas_bundle"] is False  # ignored, so left as it was
    assert _agent(home)["acp_backend"] == "kas"
    assert loader_mod.KiroCrewConfig.load().agent.acp_backend == "kas"


@pytest.mark.asyncio
@pytest.mark.parametrize("key_write", ["new", "replace", "settings-only"])
async def test_unsupported_bundle_host_refuses_save_before_any_write(home, monkeypatch, key_write):
    from kiro_crew.agent_sdk import backend_install, kas_bundle

    monkeypatch.setattr(kas_bundle, "installed_bundle", lambda: None)
    monkeypatch.setattr(kas_bundle, "host_platform_key", lambda: "win32-arm64")
    monkeypatch.setattr(kas_bundle, "host_node_key", lambda *_a: "win32-arm64")
    assert backend_install._engine_installable_here() is False
    config = json.dumps({"agent": {"kas_bundle": False, "acp_backend": "kas"}})
    (home / "config.json").write_text(config, encoding="utf-8")
    env = "OTHER=1\n" + (f"KIRO_API_KEY={_KEY}\n" if key_write != "new" else "")
    (home / ".env").write_text(env, encoding="utf-8")
    write = Mock(wraps=kas_api_key._write_agent_settings)
    monkeypatch.setattr(kas_api_key, "_write_agent_settings", write)
    req = _Request({"first": True, **({"key": _KEY + "2"} if key_write != "settings-only" else {})})

    response = await kas_api_key.api_kas_api_key_save(cast(web.Request, req))

    assert response.status == 409
    assert response.text is not None
    assert json.loads(response.text)["code"] == "host_unsupported"
    assert _KEY not in response.text
    assert (home / "config.json").read_text(encoding="utf-8") == config
    assert (home / ".env").read_text(encoding="utf-8") == env
    write.assert_not_called()
    assert req.app["state"].sessions.calls == 0


@pytest.mark.parametrize("mode", ["none", "login", "api_key", "workload", "machine"])
def test_key_priority_availability_follows_engine_sign_in(home, monkeypatch, mode):
    (home / ".env").write_text(f"KIRO_API_KEY={_KEY}\n", encoding="utf-8")
    (home / "config.json").write_text(
        json.dumps({"agent": {"kas_api_key_sign_in": mode != "none", "kas_api_key_first": True}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        bridge, "vault_identity_fingerprint", lambda: "stored" if mode == "login" else ""
    )
    if mode == "login":
        monkeypatch.setattr(bridge, "api_key_sign_in_applies", lambda *_a, **_k: False)
    monkeypatch.setattr("kiro_crew.workload_identity.active", lambda: mode == "workload")
    monkeypatch.setattr("kiro_crew.workload_identity.catalog_identity", lambda: "workload")
    monkeypatch.setattr(
        "kiro_crew.agent_sdk.kas_machine.configured_machine_auth",
        lambda: SimpleNamespace(catalog_identity="machine") if mode == "machine" else None,
    )
    assert engine_sign_in.engine_sign_in(warn=False).kind == mode

    status = kas_api_key.key_status()

    assert status["api_key_can_take_priority"] is (mode not in {"workload", "machine"})
    assert status["api_key_source"] == "env_file"


@pytest.mark.asyncio
async def test_saving_with_no_key_needs_one_already_set(home):
    resp = await kas_api_key.api_kas_api_key_save(_Request({"first": False}))
    assert resp.status == 400
    assert json.loads(resp.text)["code"] == "no_key"
    assert not (home / "config.json").exists()
    (home / ".env").write_text(f"KIRO_API_KEY={_KEY}\n", encoding="utf-8")
    resp = await kas_api_key.api_kas_api_key_save(_Request({"first": False}))
    assert resp.status == 200
    assert _agent(home)["kas_api_key_first"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("first", [False, True, None], ids=["off", "on", "unset"])
@pytest.mark.parametrize("new_key", [False, True], ids=["settings-only", "new-key"])
async def test_omitted_priority_keeps_the_stored_setting(home, first, new_key):
    initial = {} if first is None else {"kas_api_key_first": first}
    (home / "config.json").write_text(json.dumps({"agent": initial}), encoding="utf-8")
    if not new_key:
        (home / ".env").write_text(f"KIRO_API_KEY={_KEY}\n", encoding="utf-8")

    resp = await kas_api_key.api_kas_api_key_save(_Request({"key": _KEY} if new_key else {}))

    assert resp.status == 200, resp.text
    agent = _agent(home)
    assert agent["kas_api_key_sign_in"] is True
    assert agent.get("kas_api_key_first") is first
    assert ("kas_api_key_first" in agent) is (first is not None)
    assert loader_mod.KiroCrewConfig.load().agent.kas_api_key_first is (first is True)
    assert _env(home) == f"KIRO_API_KEY={_KEY}\n"


@pytest.mark.asyncio
async def test_a_first_save_without_priority_signs_in_with_the_key_when_no_sign_in_is_stored(home):
    # Signed out, the form hides the priority checkbox and sends no *first*.
    resp = await kas_api_key.api_kas_api_key_save(_Request({"key": _KEY}))

    assert resp.status == 200, resp.text
    assert "kas_api_key_first" not in _agent(home)
    assert bridge.api_key_sign_in_applies({}, warn=False) is True
    assert bridge.api_key_waits_on_sign_out({}, warn=False) is False


@pytest.mark.asyncio
@pytest.mark.parametrize("first", [None, "true", 0, 1])
async def test_an_invalid_priority_changes_nothing(home, first):
    resp = await kas_api_key.api_kas_api_key_save(_Request({"key": _KEY, "first": first}))

    assert resp.status == 400
    assert json.loads(resp.text)["code"] == "invalid_first"
    assert _env(home) == ""
    assert not (home / "config.json").exists()


@pytest.mark.asyncio
async def test_an_invalid_key_changes_nothing(home):
    resp = await kas_api_key.api_kas_api_key_save(_Request({"key": "has space", "first": True}))
    assert resp.status == 400
    assert json.loads(resp.text)["code"] == "invalid_key"
    assert _env(home) == ""
    assert not (home / "config.json").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("harness", [{}, {"acp_backend": "kiro"}])
async def test_a_failed_env_write_puts_the_settings_back(home, monkeypatch, harness):
    initial = {"kas_bundle": False, **harness}
    (home / "config.json").write_text(json.dumps({"agent": initial}), encoding="utf-8")
    from kiro_crew.dashboard.handlers import messaging

    async def _boom(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(messaging, "_write_env_off_loop", _boom)
    resp = await kas_api_key.api_kas_api_key_save(_Request({"key": _KEY, "first": True}))
    assert resp.status == 500
    assert _agent(home) == initial
    assert _env(home) == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("via", ["settings", "terminal"])
async def test_a_failed_save_leaves_a_setting_changed_meanwhile_alone(home, monkeypatch, via):
    """The undo puts back only what the save itself wrote."""
    from kiro_crew.dashboard.handlers import kas_api_key_save, messaging

    (home / "config.json").write_text(json.dumps({"agent": {"acp_backend": "kiro"}}))

    def _changed_then_full(*_args, **_kwargs):
        doc = json.loads((home / "config.json").read_text(encoding="utf-8"))
        assert doc["agent"]["kas_api_key_sign_in"] is True
        doc["agent"]["acp_backend"] = "codex"  # another writer's, between the two files
        (home / "config.json").write_text(json.dumps(doc), encoding="utf-8")
        raise OSError("disk full")

    monkeypatch.setattr(messaging, "_write_env_updates", _changed_then_full)
    if via == "settings":
        resp = await kas_api_key.api_kas_api_key_save(_Request({"key": _KEY}))
        assert resp.status == 500
    else:
        result = await asyncio.to_thread(kas_api_key_save.save_key, _KEY)
        assert result.code == "env_write_failed"
    assert _agent(home) == {"acp_backend": "codex"}


@pytest.mark.asyncio
async def test_a_refused_env_write_answers_the_writers_409_and_puts_the_settings_back(
    home, monkeypatch
):
    (home / "config.json").write_text(
        json.dumps({"agent": {"kas_bundle": False}}), encoding="utf-8"
    )
    from kiro_crew.dashboard.handlers import messaging
    from kiro_crew.hidden_leaf_staging import EnvStagingRefused

    fix = "The staging directory is owned by another account. Remove it and save again."

    def _refuse(*_args, **_kwargs):
        raise EnvStagingRefused(13, fix)

    # The real off-loop writer turns the refusal into its 409; only the disk step is faked.
    monkeypatch.setattr(messaging, "_write_env_updates", _refuse)
    req = _Request({"key": _KEY, "first": True})
    resp = await kas_api_key.api_kas_api_key_save(req)
    assert resp.status == 409
    assert resp.content_type == "application/json"
    assert json.loads(resp.text) == {"error": fix}
    assert _KEY not in resp.text
    assert _agent(home) == {"kas_bundle": False}
    assert _env(home) == ""
    assert req.app["state"].sessions.calls == 0


@pytest.mark.asyncio
async def test_remove_takes_the_key_out_and_turns_both_settings_off(home):
    (home / ".env").write_text(f"OTHER=1\nKIRO_API_KEY={_KEY}\n", encoding="utf-8")
    (home / "config.json").write_text(
        json.dumps({"agent": {"kas_api_key_sign_in": True, "kas_api_key_first": True}}),
        encoding="utf-8",
    )
    req = _Request()
    resp = await kas_api_key.api_kas_api_key_remove(req)
    assert resp.status == 200
    assert _env(home) == "OTHER=1\n"
    agent = _agent(home)
    assert agent["kas_api_key_sign_in"] is False
    assert agent["kas_api_key_first"] is False
    assert req.app["state"].sessions.calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("key_source", ["launcher-same", "launcher-different", "env-file"])
@pytest.mark.parametrize("pinned", [False, True], ids=["success", "local-override"])
async def test_remove_respects_live_key_ownership(home, monkeypatch, key_source, pinned):
    initial = {"kas_api_key_sign_in": True, "kas_api_key_first": True}
    (home / "config.json").write_text(json.dumps({"agent": initial}), encoding="utf-8")
    if pinned:
        (home / "config.local.json").write_text(json.dumps({"agent": initial}), encoding="utf-8")
    before_env = f"OTHER=1\nKIRO_API_KEY={_KEY}\n"
    (home / ".env").write_text(before_env, encoding="utf-8")
    live_key = _KEY + "2" if key_source == "launcher-different" else _KEY
    monkeypatch.setenv("KIRO_API_KEY", live_key)
    owned = key_source == "env-file"
    if owned:
        loader_credentials.note_env_owned_key("KIRO_API_KEY")
    else:
        assert not loader_credentials.env_owns_key("KIRO_API_KEY")

    req = _Request()
    resp = await kas_api_key.api_kas_api_key_remove(req)

    assert resp.status == (409 if pinned else 200), resp.text
    if pinned:
        assert json.loads(resp.text)["code"] == "local_override"
    assert _env(home) == ("OTHER=1\n" if owned and not pinned else before_env)
    assert _agent(home) == (initial if pinned else dict.fromkeys(initial, False))
    assert os.environ.get("KIRO_API_KEY") == (None if owned and not pinned else live_key)
    assert loader_credentials.env_owns_key("KIRO_API_KEY") is (owned and pinned)
    assert req.app["state"].sessions.calls == int(not pinned)


@pytest.mark.asyncio
@pytest.mark.parametrize("second_operation", ["save", "remove"])
@pytest.mark.parametrize("first_fails", [False, True], ids=["success", "rollback"])
async def test_mutations_serialize_preconditions_writes_and_rollback(
    home, monkeypatch, second_operation, first_fails
):
    from kiro_crew.dashboard.handlers import messaging

    second_waiting = asyncio.Event()
    writing_env = asyncio.Event()
    release = asyncio.Event()

    class ObservedLock(asyncio.Lock):
        async def acquire(self):
            if self.locked():
                second_waiting.set()
            return await super().acquire()

    monkeypatch.setattr(agents, "_config_lock", ObservedLock())
    check = Mock(wraps=kas_api_key._locked)
    monkeypatch.setattr(kas_api_key, "_locked", check)
    write_env = messaging._write_env_off_loop
    writes = 0

    async def pause_first_write(*args, **kwargs):
        nonlocal writes
        writes += 1
        if writes == 1:
            writing_env.set()
            await await_until(release, what="the first write is released")
            if first_fails:
                raise OSError("disk full")
        await write_env(*args, **kwargs)

    monkeypatch.setattr(messaging, "_write_env_off_loop", pause_first_write)
    initial = {"kas_bundle": False, "kas_api_key_sign_in": False, "kas_api_key_first": False}
    (home / "config.json").write_text(json.dumps({"agent": initial}), encoding="utf-8")
    second_key = _KEY + "2"
    tasks = [
        asyncio.create_task(
            kas_api_key.api_kas_api_key_save(_Request({"key": _KEY, "first": True}))
        )
    ]
    try:
        await await_until(writing_env, what="the first mutation reaches the env write")
        second_handler = getattr(kas_api_key, f"api_kas_api_key_{second_operation}")
        tasks.append(
            asyncio.create_task(second_handler(_Request({"key": second_key, "first": False})))
        )
        await await_until(second_waiting, what="the second mutation waits on the config lock")
        assert check.call_count == 1
        assert _agent(home)["kas_api_key_first"] is True
        assert _env(home) == ""
        release.set()
        responses = await await_until(asyncio.gather(*tasks), what="both mutations finish")
    finally:
        release.set()
        await await_until(
            asyncio.gather(*tasks, return_exceptions=True), what="mutation tasks settle"
        )
    assert [response.status for response in responses] == [500 if first_fails else 200, 200]
    assert check.call_count == 2
    assert _agent(home)["kas_api_key_first"] is False
    assert _agent(home)["kas_api_key_sign_in"] is (second_operation == "save")
    assert _env(home) == (f"KIRO_API_KEY={second_key}\n" if second_operation == "save" else "")


@pytest.mark.asyncio
@pytest.mark.parametrize("encoding", ["utf-16", "utf-32"])
async def test_remove_refuses_an_undecodable_env_without_changing_settings(home, encoding):
    env_bytes = f"OTHER=1\nKIRO_API_KEY={_KEY}\n".encode(encoding)
    (home / ".env").write_bytes(env_bytes)
    config = json.dumps({"agent": {"kas_api_key_sign_in": True, "kas_api_key_first": True}})
    (home / "config.json").write_text(config, encoding="utf-8")
    req = _Request()
    resp = await kas_api_key.api_kas_api_key_remove(req)
    assert resp.status == 500
    assert json.loads(resp.text)["code"] == "env_unreadable"
    assert (home / "config.json").read_text(encoding="utf-8") == config
    assert (home / ".env").read_bytes() == env_bytes
    assert req.app["state"].sessions.calls == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("handler", ["api_kas_api_key_save", "api_kas_api_key_remove"])
async def test_a_teammate_is_refused_and_nothing_changes(home, monkeypatch, handler):
    from kiro_crew.shared_crew import teammate_access

    monkeypatch.setattr(
        teammate_access,
        "teammate_passes_owner_gate",
        lambda request: request.get("user") == "teammate",
    )
    (home / ".env").write_text(f"KIRO_API_KEY={_KEY}\n", encoding="utf-8")
    req = _Request({"key": _KEY, "first": True}, user="teammate")
    resp = await getattr(kas_api_key, handler)(req)
    assert resp.status == 403
    assert json.loads(resp.text)["code"] == "owner_only"
    assert _env(home) == f"KIRO_API_KEY={_KEY}\n"
    assert not (home / "config.json").exists()
    assert req.app["state"].sessions.calls == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("saved", [False, True])
async def test_new_key_refuses_launch_environment_even_when_env_file_matches(
    home, monkeypatch, saved
):
    monkeypatch.setenv("KIRO_API_KEY", _KEY)
    if saved:
        (home / ".env").write_text(f"KIRO_API_KEY={_KEY}\n", encoding="utf-8")
    before = _env(home)
    req = _Request({"key": _KEY + "2", "first": True})
    resp = await kas_api_key.api_kas_api_key_save(req)
    assert resp.status == 409
    assert json.loads(resp.text)["code"] == "key_from_environment"
    assert "where Kiro Crew is started" in json.loads(resp.text)["error"]
    assert _KEY not in resp.text
    assert _env(home) == before
    assert os.environ["KIRO_API_KEY"] == _KEY
    assert not (home / "config.json").exists()
    assert req.app["state"].sessions.calls == 0


@pytest.mark.parametrize(
    "marker,source",
    [
        ("KIRO_API_KEY", "launch"),
        ("SLACK_BOT_TOKEN KIRO_API_KEY WECOM_SECRET", "launch"),
        ("OTHER_KIRO_API_KEY KIRO_API_KEY_SUFFIX", "env_file"),
        ("SLACK_BOT_TOKEN", "env_file"),
    ],
)
def test_docker_launch_marker_owns_only_the_named_key(home, monkeypatch, marker, source):
    (home / ".env").write_text(f"KIRO_API_KEY={_KEY}\n", encoding="utf-8")
    monkeypatch.setenv("_KIROCREW_CREDS_SCRUBBED", "1")
    monkeypatch.setenv("_KIROCREW_LAUNCH_CRED_KEYS", marker)
    loader_mod.KiroCrewConfig.load()
    assert "KIRO_API_KEY" not in os.environ
    assert kas_api_key.key_status()["api_key_source"] == source


@pytest.mark.asyncio
async def test_docker_launch_key_cannot_be_replaced(home, monkeypatch):
    before = f"OTHER=1\nKIRO_API_KEY={_KEY}\n"
    (home / ".env").write_text(before, encoding="utf-8")
    monkeypatch.setenv("_KIROCREW_LAUNCH_CRED_KEYS", "SLACK_BOT_TOKEN KIRO_API_KEY")
    req = _Request({"key": _KEY + "2"})
    resp = await kas_api_key.api_kas_api_key_save(req)
    assert resp.status == 409
    assert json.loads(resp.text)["code"] == "key_from_environment"
    assert _KEY not in resp.text
    assert _env(home) == before
    assert not (home / "config.json").exists()
    assert req.app["state"].sessions.calls == 0


@pytest.mark.asyncio
async def test_stopping_a_docker_launch_key_leaves_the_env_file_untouched(home, monkeypatch):
    before = f"OTHER=1\nKIRO_API_KEY={_KEY}\n"
    (home / ".env").write_text(before, encoding="utf-8")
    monkeypatch.setenv("_KIROCREW_CREDS_SCRUBBED", "1")
    monkeypatch.setenv("_KIROCREW_LAUNCH_CRED_KEYS", "KIRO_API_KEY")
    resp = await kas_api_key.api_kas_api_key_remove(_Request())
    assert resp.status == 200, resp.text
    assert _env(home) == before
    assert "KIRO_API_KEY" not in os.environ
    assert _agent(home) == {"kas_api_key_sign_in": False, "kas_api_key_first": False}


@pytest.mark.asyncio
async def test_a_key_owned_by_env_can_be_replaced(home, monkeypatch):
    (home / ".env").write_text(f"KIRO_API_KEY={_KEY}\n", encoding="utf-8")
    monkeypatch.setenv("KIRO_API_KEY", _KEY)
    loader_credentials.note_env_owned_key("KIRO_API_KEY")
    resp = await kas_api_key.api_kas_api_key_save(_Request({"key": _KEY + "2"}))
    assert resp.status == 200
    assert _env(home) == f"KIRO_API_KEY={_KEY}2\n"
    assert os.environ["KIRO_API_KEY"] == _KEY + "2"


@pytest.mark.asyncio
async def test_launch_key_still_allows_priority_only_changes(home, monkeypatch):
    monkeypatch.setenv("KIRO_API_KEY", _KEY)
    resp = await kas_api_key.api_kas_api_key_save(_Request({"first": False}))
    assert resp.status == 200
    assert _env(home) == ""
    assert os.environ["KIRO_API_KEY"] == _KEY
    assert _agent(home)["kas_api_key_first"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "operation,old_first,body,retire",
    [
        ("save", False, {"key": _KEY + "2", "first": False}, False),
        ("remove", False, None, True),
        ("save", True, {"key": _KEY, "first": True}, False),
        ("save", True, {"first": True}, False),
        ("save", True, {"key": _KEY + "2", "first": True}, True),
        ("save", False, {"first": True}, True),
        ("save", True, {"first": False}, True),
        ("remove", True, None, True),
    ],
)
async def test_sign_in_changes_and_key_deletion_retire_agents(
    home, monkeypatch, operation, old_first, body, retire
):
    (home / ".env").write_text(f"KIRO_API_KEY={_KEY}\n", encoding="utf-8")
    (home / "config.json").write_text(
        json.dumps({"agent": {"kas_api_key_sign_in": True, "kas_api_key_first": old_first}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(bridge, "vault_holds_identity", lambda **_kw: True)
    monkeypatch.setattr(bridge, "vault_identity_fingerprint", lambda: "stored-identity")
    read_sign_in = engine_sign_in.engine_sign_in
    loop_thread = threading.get_ident()
    observed = []

    def read_off_loop(*, warn):
        assert warn is False
        assert threading.get_ident() != loop_thread
        assert agents._get_config_lock().locked()
        result = read_sign_in(warn=warn)
        observed.append(result)
        return result

    monkeypatch.setattr(engine_sign_in, "engine_sign_in", read_off_loop)
    req = _Request(body)
    resp = await getattr(kas_api_key, f"api_kas_api_key_{operation}")(req)
    assert resp.status == 200, resp.text
    assert len(observed) == 2
    assert req.app["state"].sessions.calls == int(retire)
    assert req.app["state"].sessions.options == ([("", operation == "save")] if retire else [])


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["save", "remove"])
@pytest.mark.parametrize("kind,identity", [("login", "old"), ("login", "new"), ("api_key", "old")])
async def test_failed_key_change_retires_only_if_sign_in_moved(
    home, monkeypatch, operation, kind, identity
):
    before = engine_sign_in.EngineSignIn("login", "old")
    after = engine_sign_in.EngineSignIn(kind, identity)
    monkeypatch.setattr(engine_sign_in, "engine_sign_in", Mock(side_effect=[before, after]))
    failure = web.json_response({"code": "env_write_failed"}, status=500)
    monkeypatch.setattr(kas_api_key, "_commit", AsyncMock(return_value=failure))
    audit = AsyncMock()
    monkeypatch.setattr(kas_login, "_audit", audit)
    req = _Request({"key": _KEY})
    state = req.app["state"]
    fingerprint = AsyncMock(return_value="live")
    state.kiro_prerequisite_service = SimpleNamespace(current_identity_fingerprint=fingerprint)
    retire = AsyncMock(wraps=state.sessions.retire_kiro_identity_sessions)
    state.sessions.retire_kiro_identity_sessions = retire

    assert await getattr(kas_api_key, f"api_kas_api_key_{operation}")(req) is failure
    audit.assert_awaited_once_with(req, f"kas_api_key_{operation}", "failed")
    if before == after:
        fingerprint.assert_not_awaited()
        retire.assert_not_awaited()
    else:
        fingerprint.assert_awaited_once_with(allow_cached=False)
        options = {"defer_sessions": True} if before.kind != after.kind else {}
        retire.assert_awaited_once_with(fingerprint="live", spare_children=True, **options)


@pytest.mark.asyncio
async def test_a_kind_change_retires_even_when_identity_is_empty(home, monkeypatch):
    readings = iter(
        [
            engine_sign_in.EngineSignIn(engine_sign_in.NONE),
            engine_sign_in.EngineSignIn(engine_sign_in.LOGIN),
        ]
    )
    monkeypatch.setattr(engine_sign_in, "engine_sign_in", lambda **_kw: next(readings))
    req = _Request({"key": _KEY})
    resp = await kas_api_key.api_kas_api_key_save(req)
    assert resp.status == 200
    assert req.app["state"].sessions.calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "override",
    [
        {"kas_api_key_sign_in": False},
        {"kas_api_key_first": False},
        {"acp_backend": "kiro"},
    ],
)
@pytest.mark.parametrize("key_write", ["new", "replace", "settings-only"])
async def test_local_override_refuses_before_any_write(home, monkeypatch, override, key_write):
    initial = {"kas_bundle": False, "kas_api_key_first": False}
    (home / "config.json").write_text(json.dumps({"agent": initial}), encoding="utf-8")
    local = json.dumps({"agent": override})
    (home / "config.local.json").write_text(local, encoding="utf-8")
    before_env = "OTHER=1\n" + (f"KIRO_API_KEY={_KEY}\n" if key_write != "new" else "")
    (home / ".env").write_text(before_env, encoding="utf-8")
    write = Mock(side_effect=AssertionError("a pinned setting was written"))
    monkeypatch.setattr(kas_api_key, "_write_agent_settings", write)
    req = _Request({"first": True, **({"key": _KEY + "2"} if key_write != "settings-only" else {})})
    resp = await kas_api_key.api_kas_api_key_save(req)
    assert resp.status == 409
    assert json.loads(resp.text)["code"] == "local_override"
    assert "config.local.json" in json.loads(resp.text)["error"]
    assert _KEY not in resp.text
    assert _agent(home) == initial
    assert _env(home) == before_env
    assert "KIRO_API_KEY" not in os.environ
    write.assert_not_called()
    assert (home / "config.local.json").read_text(encoding="utf-8") == local
    assert req.app["state"].sessions.calls == 0


@pytest.mark.asyncio
async def test_remove_refuses_before_writing_when_local_override_pins_settings(home):
    initial = {"kas_api_key_sign_in": True, "kas_api_key_first": True}
    (home / "config.json").write_text(json.dumps({"agent": initial}), encoding="utf-8")
    (home / "config.local.json").write_text(json.dumps({"agent": initial}), encoding="utf-8")
    (home / ".env").write_text(f"KIRO_API_KEY={_KEY}\n", encoding="utf-8")
    req = _Request()
    resp = await kas_api_key.api_kas_api_key_remove(req)
    assert resp.status == 409
    assert json.loads(resp.text)["code"] == "local_override"
    assert _agent(home) == initial
    assert _env(home) == f"KIRO_API_KEY={_KEY}\n"
    assert "KIRO_API_KEY" not in os.environ
    assert req.app["state"].sessions.calls == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("stored", [False, True])
async def test_stopping_a_launch_key_never_reads_or_writes_env(home, monkeypatch, stored):
    # Even an unreadable saved file is unrelated to the launch key being stopped.
    env_bytes = f"KIRO_API_KEY={_KEY}\n".encode("utf-16") if stored else b""
    if stored:
        (home / ".env").write_bytes(env_bytes)
    monkeypatch.setenv("KIRO_API_KEY", _KEY)
    monkeypatch.setattr(
        loader_mod, "read_env_file_credential", Mock(side_effect=AssertionError("read .env"))
    )
    req = _Request()
    resp = await kas_api_key.api_kas_api_key_remove(req)
    assert resp.status == 200, resp.text
    assert (home / ".env").exists() is stored
    if stored:
        assert (home / ".env").read_bytes() == env_bytes
    assert os.environ["KIRO_API_KEY"] == _KEY
    assert not loader_credentials.env_owns_key("KIRO_API_KEY")
    assert _agent(home) == {"kas_api_key_sign_in": False, "kas_api_key_first": False}


@pytest.mark.asyncio
async def test_save_does_not_pre_read_env_and_uses_the_shared_writer(home, monkeypatch):
    from kiro_crew.dashboard.handlers import messaging

    read = Mock(side_effect=AssertionError("read .env for rollback"))
    monkeypatch.setattr(loader_mod, "read_env_file_credential", read)
    monkeypatch.setattr(
        engine_sign_in,
        "engine_sign_in",
        lambda **_kw: engine_sign_in.EngineSignIn(engine_sign_in.NONE),
    )
    writer = AsyncMock(wraps=messaging._write_env_or_roll_back)
    monkeypatch.setattr(messaging, "_write_env_or_roll_back", writer)
    resp = await kas_api_key.api_kas_api_key_save(_Request({"key": _KEY}))
    assert resp.status == 200, resp.text
    read.assert_not_called()
    writer.assert_awaited_once()
    assert writer.call_args.args == ({"KIRO_API_KEY": _KEY},)
    assert callable(writer.call_args.kwargs["rollback"])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("operation", "setting"),
    # A save without `first` leaves that setting alone (the next test).
    [
        (op, name)
        for op in ("save", "remove")
        for name in ("kas_api_key_sign_in", "kas_api_key_first")
        if (op, name) != ("save", "kas_api_key_first")
    ],
)
@pytest.mark.parametrize("value", [False, True, None])
async def test_any_local_pin_refuses_even_when_it_matches(home, operation, setting, value):
    (home / "config.local.json").write_text(
        json.dumps({"agent": {setting: value}}), encoding="utf-8"
    )
    resp = await getattr(kas_api_key, f"api_kas_api_key_{operation}")(_Request({"key": _KEY}))
    assert resp.status == 409
    assert json.loads(resp.text)["code"] == "local_override"
    assert not (home / "config.json").exists()
    assert not (home / ".env").exists()
    assert "KIRO_API_KEY" not in os.environ


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [False, True])
@pytest.mark.parametrize("via", ["route", "terminal"])
async def test_a_pinned_priority_blocks_only_a_save_that_changes_it(home, monkeypatch, via, value):
    from kiro_crew.dashboard.handlers import kas_api_key_save

    monkeypatch.setattr(kas_api_key, "host_unsupported", lambda: False)
    local = json.dumps({"agent": {"kas_api_key_first": value}})
    (home / "config.local.json").write_text(local, encoding="utf-8")
    if via == "route":
        resp = await kas_api_key.api_kas_api_key_save(_Request({"key": _KEY}))
        assert resp.status == 200, resp.text
        resp = await kas_api_key.api_kas_api_key_save(_Request({"key": _KEY, "first": True}))
        assert resp.status == 409 and json.loads(resp.text)["code"] == "local_override"
    else:
        assert kas_api_key_save.save_key(_KEY).ok
    assert f"KIRO_API_KEY={_KEY}\n" in _env(home)
    assert _agent(home)["kas_api_key_sign_in"] is True
    assert "kas_api_key_first" not in _agent(home)
    assert (home / "config.local.json").read_text(encoding="utf-8") == local


@pytest.mark.parametrize("source", ["", "env_file", "launch", "launch-with-saved"])
def test_key_source_does_not_depend_on_the_engine_route(home, monkeypatch, source):
    monkeypatch.setattr(
        "kiro_crew.agent_sdk.kas_bundle.kas_route", lambda: SimpleNamespace(bundle=False)
    )
    if source in {"env_file", "launch-with-saved"}:
        (home / ".env").write_text(f"KIRO_API_KEY={_KEY}\n", encoding="utf-8")
    if source.startswith("launch"):
        monkeypatch.setenv("KIRO_API_KEY", _KEY + "2")
    status = kas_api_key.key_status()
    assert status == {
        "api_key_source": "launch" if source.startswith("launch") else source,
        "api_key_first": False,
        "api_key_can_take_priority": True,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["save", "remove"])
async def test_save_spares_an_idle_parents_child_but_remove_retires_it(
    home, monkeypatch, operation
):
    from session_helpers import _mock_provider_factory, _TestParentEndCancelsItsChildrenHarness

    from kiro_crew.session import SessionManager

    (home / ".env").write_text(f"KIRO_API_KEY={_KEY}\n", encoding="utf-8")
    (home / "config.json").write_text(
        json.dumps({"agent": {"kas_api_key_sign_in": True, "kas_api_key_first": True}}),
        encoding="utf-8",
    )
    manager = SessionManager(
        loader_mod.KiroCrewConfig.load(), provider_factory=_mock_provider_factory()
    )
    snapshotted, cancelled, children = _TestParentEndCancelsItsChildrenHarness._recorder()
    manager.set_child_teardown_handler(children)
    monkeypatch.setattr(
        "kiro_crew.session._provider_uses_kiro_identity_store", lambda _provider: True
    )
    read = AsyncMock(return_value="live-identity")
    req = _Request({"key": _KEY + "2"})
    req.app["state"].sessions = manager
    req.app["state"].kiro_prerequisite_service = SimpleNamespace(current_identity_fingerprint=read)
    parent = "dashboard:api-key-parent"
    try:
        await manager.get_or_create(parent)
        manager.release(parent)
        response = await getattr(kas_api_key, f"api_kas_api_key_{operation}")(req)
        assert response.status == 200, response.text
        if operation == "save":
            read.assert_awaited_once_with(allow_cached=False)
            assert manager.pending_identity_sweep_fingerprint == "live-identity"
            assert parent in children.probed
            assert cancelled == []
            assert snapshotted == []
            assert manager.has_session(parent)
            assert manager._sessions[parent].retire_on_identity_change is True
        else:
            read.assert_not_awaited()
            assert cancelled == [("run-1",)]
            assert not manager.has_session(parent)
    finally:
        await manager.close_all()


@pytest.mark.asyncio
async def test_remove_cancels_key_backed_children_spared_by_switching_to_sign_in(home, monkeypatch):
    from session_helpers import _mock_provider_factory, _TestParentEndCancelsItsChildrenHarness

    from kiro_crew.session import SessionManager

    (home / ".env").write_text(f"KIRO_API_KEY={_KEY}\n", encoding="utf-8")
    (home / "config.json").write_text(
        json.dumps({"agent": {"kas_api_key_sign_in": True, "kas_api_key_first": True}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(bridge, "vault_holds_identity", lambda **_kw: True)
    monkeypatch.setattr(bridge, "vault_identity_fingerprint", lambda: "stored-identity")
    base = _mock_provider_factory()

    def stamped(*args, **kwargs):
        provider = base(*args, **kwargs)
        provider.spawn_identity = "identity-with-saved-key"
        provider.client = provider._client = None
        provider._extra_env = {}
        return provider

    manager = SessionManager(loader_mod.KiroCrewConfig.load(), provider_factory=stamped)
    _, cancelled, children = _TestParentEndCancelsItsChildrenHarness._recorder()
    manager.set_child_teardown_handler(children)
    monkeypatch.setattr(
        "kiro_crew.session._provider_uses_kiro_identity_store", lambda _provider: True
    )
    req = _Request({"first": False})
    req.app["state"].sessions = manager
    req.app["state"].kiro_prerequisite_service = SimpleNamespace(
        current_identity_fingerprint=AsyncMock(return_value="identity-with-saved-key")
    )
    parent = "dashboard:key-before-sign-in"
    try:
        await manager.get_or_create(parent)
        manager.release(parent)
        assert engine_sign_in.engine_sign_in(warn=False).kind == engine_sign_in.API_KEY
        response = await kas_api_key.api_kas_api_key_save(req)
        assert response.status == 200, response.text
        before = engine_sign_in.engine_sign_in(warn=False)
        assert before.kind == engine_sign_in.LOGIN
        assert cancelled == []
        assert manager.has_session(parent)

        response = await kas_api_key.api_kas_api_key_remove(req)

        assert response.status == 200, response.text
        after = engine_sign_in.engine_sign_in(warn=False)
        assert (before.kind, before.identity) == (after.kind, after.identity)
        assert _env(home) == ""
        assert cancelled == [("run-1",)]
        assert not manager.has_session(parent)
    finally:
        await manager.close_all()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "first,body,retired",
    [
        (False, {"first": True}, True),
        (True, {"first": False}, True),
        (False, {"key": _KEY + "2", "first": False}, False),
    ],
    ids=["login-to-key", "key-to-login", "same-kind"],
)
@pytest.mark.parametrize("children_active", [False, True])
async def test_a_kind_switch_retires_a_holder_stamped_with_the_live_identity(
    home, monkeypatch, first, body, retired, children_active
):
    from session_helpers import _mock_provider_factory, _TestParentEndCancelsItsChildrenHarness

    from kiro_crew.session import SessionManager

    (home / ".env").write_text(f"KIRO_API_KEY={_KEY}\n", encoding="utf-8")
    (home / "config.json").write_text(
        json.dumps({"agent": {"kas_api_key_sign_in": True, "kas_api_key_first": first}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(bridge, "vault_holds_identity", lambda **_kw: not body.get("key"))
    monkeypatch.setattr(bridge, "vault_identity_fingerprint", lambda: "stored-identity")
    base = _mock_provider_factory()

    def stamped(*args, **kwargs):
        provider = base(*args, **kwargs)
        provider.spawn_identity = "live-identity"
        provider.client = provider._client = None
        provider._extra_env = {}
        return provider

    manager = SessionManager(loader_mod.KiroCrewConfig.load(), provider_factory=stamped)
    monkeypatch.setattr(
        "kiro_crew.session._provider_uses_kiro_identity_store", lambda _provider: True
    )
    req = _Request(body)
    req.app["state"].sessions = manager
    req.app["state"].kiro_prerequisite_service = SimpleNamespace(
        current_identity_fingerprint=AsyncMock(return_value="live-identity")
    )
    snapshotted, cancelled, children = _TestParentEndCancelsItsChildrenHarness._recorder()
    if children_active:
        manager.set_child_teardown_handler(children)
    key = "dashboard:api-key-holder"
    try:
        await manager.get_or_create(key)
        session = manager._sessions[key]
        manager.release(key)
        response = await kas_api_key.api_kas_api_key_save(req)
        assert response.status == 200, response.text
        assert cancelled == []
        assert snapshotted == []
        assert manager.has_session(key)
        assert session.retire_on_identity_change is retired
        await manager.get_or_create(key)
        successor = manager._sessions[key]
        manager.release(key)
        assert (successor is not session) is retired
        assert cancelled == []
        assert snapshotted == []
    finally:
        await manager.close_all()


@pytest.fixture
def inputs(monkeypatch):
    """The opt-in, the key-first setting and the vault, for the sign-in order."""
    state = {"first": False, "vault": True, "fingerprint": "vault-fp"}

    def load(*_args, **_kwargs):
        return SimpleNamespace(
            agent=SimpleNamespace(kas_api_key_sign_in=True, kas_api_key_first=state["first"])
        )

    monkeypatch.setattr(loader_mod.KiroCrewConfig, "load", load)
    monkeypatch.setattr(bridge, "vault_holds_identity", lambda **_kw: state["vault"])
    monkeypatch.setattr(bridge, "vault_identity_fingerprint", lambda: state["fingerprint"])
    monkeypatch.setattr("kiro_crew.agent_sdk.kas_machine.configured_machine_auth", lambda: None)
    monkeypatch.setattr(engine_sign_in, "engine_route_api_key", lambda: _KEY)
    monkeypatch.setenv("KIRO_API_KEY", _KEY)
    return state


def test_a_stored_sign_in_wins_until_the_key_is_put_first(inputs):
    environ = {"KIRO_API_KEY": _KEY}
    assert bridge.api_key_sign_in_applies(environ) is False
    assert bridge.api_key_waits_on_sign_out(environ) is True
    assert engine_sign_in.engine_sign_in().kind == engine_sign_in.LOGIN
    inputs["first"] = True
    assert bridge.api_key_sign_in_applies(environ) is True
    assert bridge.api_key_waits_on_sign_out(environ) is False
    signin = engine_sign_in.engine_sign_in()
    assert signin.kind == engine_sign_in.API_KEY
    assert signin.key_ignored is False


def test_a_workload_identity_still_wins_over_a_key_put_first(inputs, monkeypatch):
    inputs["first"] = True
    monkeypatch.setattr("kiro_crew.workload_identity.active", lambda: True)
    assert bridge.api_key_sign_in_applies({"KIRO_API_KEY": _KEY}) is False


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["save", "remove"])
async def test_both_routes_hold_the_lock_a_terminal_save_takes(home, monkeypatch, operation):
    from test_key_save_txn import held_elsewhere

    (home / ".env").write_text(f"KIRO_API_KEY={_KEY}\n", encoding="utf-8")
    seen = []
    for name in ("_settings_refusal", "_write_agent_settings"):

        def spy(*args, _real=getattr(kas_api_key, name), _name=name, **kwargs):
            seen.append((_name, held_elsewhere(home)))
            return _real(*args, **kwargs)

        monkeypatch.setattr(kas_api_key, name, spy)
    route = getattr(kas_api_key, f"api_kas_api_key_{operation}")
    resp = await route(_Request({"key": _KEY + "2"}))
    assert resp.status == 200, resp.text
    assert seen == [("_settings_refusal", True), ("_write_agent_settings", True)]
    assert not held_elsewhere(home)


@pytest.mark.asyncio
async def test_a_sign_in_save_retires_the_engines_once(home, monkeypatch):
    """The route and the ``kas_engines`` restarter retire the engines once per save."""
    from kiro_crew import part_restarters
    from kiro_crew.config import live
    from kiro_crew.config.live import ConfigChange
    from kiro_crew.config.loader import KiroCrewConfig

    (home / ".env").write_text(f"KIRO_API_KEY={_KEY}\n", encoding="utf-8")
    (home / "config.json").write_text(
        json.dumps({"agent": {"kas_api_key_sign_in": True, "kas_api_key_first": False}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(bridge, "vault_holds_identity", lambda **_kw: True)
    monkeypatch.setattr(bridge, "vault_identity_fingerprint", lambda: "stored-identity")

    class _Sweeps:
        calls = 0

        async def retire_kiro_identity_sessions(self, **_kwargs):
            self.calls += 1
            return [], True

    req = _Request({"first": True})
    sweeps = req.app["state"].sessions = _Sweeps()
    orch = SimpleNamespace(sessions=sweeps, _boot_kiro_service=None)
    change = ConfigChange(
        old=KiroCrewConfig(),
        new=KiroCrewConfig(),
        changed=frozenset({"agent.kas_api_key_first"}),
    )
    dispatched: list[bool] = []

    async def _dispatch() -> None:
        # What the watcher's ``kas_engines`` subscription runs for the save's write.
        work = part_restarters._restart_kas_engines(orch, change)
        dispatched.append(work is not None)
        if work is not None:
            await work

    class _Watch:
        started = True

        async def refresh_now(self):
            await _dispatch()

    monkeypatch.setattr(live, "watch", lambda: _Watch())
    resp = await kas_api_key.api_kas_api_key_save(req)
    assert resp.status == 200, resp.text
    if not dispatched:
        # No cycle ran for the write: the watcher's next poll delivers it.
        await _dispatch()
    assert sweeps.calls == 1
    assert dispatched == [False]
