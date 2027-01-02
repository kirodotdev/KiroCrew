"""Agents start without a Coder workspace's ``CODER_AGENT_*`` variables.

``CODER_AGENT_TOKEN`` signs in as the workspace and can fetch the owner's Coder Git SSH
key. One owner grant, ``coder_agent_env`` in the keystone ``ssh_auth_sock_consent.json``,
keeps the variables. Every value here is made up.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew import sandbox_spawn, ssh_auth_sock_consent
from kiro_crew.cron_script_child_env import _clean_cron_env
from kiro_crew.dashboard.handlers import ssh_auth_sock_consent as handler
from kiro_crew.mcp_gateway import manager
from kiro_crew.sandbox_env_scrub import _sandbox_env_scrub_keys

_CODER = {
    "CODER_AGENT_TOKEN": "made-up-token",
    "CODER_AGENT_URL": "https://coder.example.invalid",
}
_KEPT = {"GIT_SSH_COMMAND": "/tmp/coder/coder gitssh --", "CODER": "true", "PATH": "/usr/bin"}


@pytest.fixture
def store(tmp_path, monkeypatch):
    path = tmp_path / "ssh_auth_sock_consent.json"
    monkeypatch.setattr(ssh_auth_sock_consent, "ssh_auth_sock_consent_path", lambda: path)
    return path


@pytest.fixture
def in_coder(monkeypatch):
    for name in [n for n in os.environ if n.upper().startswith("CODER_AGENT_")]:
        monkeypatch.delenv(name)
    for name, value in {**_CODER, **_KEPT}.items():
        monkeypatch.setenv(name, value)


def _allow(store, value: object = True) -> None:
    store.write_text(json.dumps({"coder_agent_env": value}), encoding="utf-8")


def test_an_agent_child_gets_no_coder_agent_variable(store):
    assert sandbox_spawn.scrub_agent_subprocess_env({**_CODER, **_KEPT}) == _KEPT


def test_the_grant_keeps_them_and_keeps_nothing_else(store):
    _allow(store)
    env = {**_CODER, **_KEPT, "AWS_SECRET_ACCESS_KEY": "made-up", "SSH_AUTH_SOCK": "/made/up"}

    assert sandbox_spawn.scrub_agent_subprocess_env(env) == {**_CODER, **_KEPT}


@pytest.mark.parametrize("value", ["true", 1, None, False])
def test_only_a_boolean_true_keeps_them(store, value):
    _allow(store, value)

    assert sandbox_spawn.scrub_env({**_CODER, **_KEPT}) == _KEPT


def test_the_ssh_agent_grant_does_not_keep_them(store):
    store.write_text('{"enabled": true}', encoding="utf-8")

    assert sandbox_spawn.scrub_env({**_CODER, **_KEPT}) == _KEPT


@pytest.mark.parametrize("level", ["standard", "cc", "strict"])
def test_the_launcher_and_cron_follow_the_same_choice(store, in_coder, level):
    dropped = set(_sandbox_env_scrub_keys(level, strip_python_env=True))
    assert set(_CODER) <= dropped
    assert not dropped & set(_KEPT)
    assert not set(_CODER) & set(_clean_cron_env())

    _allow(store)
    assert not set(_CODER) & set(_sandbox_env_scrub_keys(level, strip_python_env=True))
    assert set(_CODER) <= set(_clean_cron_env())


def test_a_shared_mcp_backend_never_gets_them(store):
    _allow(store)

    assert manager._scrub_sensitive_env({**_CODER, **_KEPT}) == _KEPT


def test_outside_coder_nothing_changes_and_the_store_is_not_read(store, monkeypatch, caplog):
    def _unexpected() -> bool:
        raise AssertionError("the consent was read outside Coder")

    monkeypatch.setattr(ssh_auth_sock_consent, "coder_agent_env_granted", _unexpected)
    with caplog.at_level(logging.WARNING, logger="kiro_crew.sandbox"):
        assert sandbox_spawn.scrub_agent_subprocess_env(dict(_KEPT)) == _KEPT
    assert not ssh_auth_sock_consent._coder_env_drop_logged.is_set()


def test_one_log_line_names_the_setting_and_no_value(store, monkeypatch):
    lines: list[str] = []
    monkeypatch.setattr(
        ssh_auth_sock_consent.logger, "warning", lambda msg, *args: lines.append(msg % args)
    )
    for _ in range(2):
        sandbox_spawn.scrub_agent_subprocess_env({**_CODER, **_KEPT})

    (line,) = lines
    assert "Settings > Security > SSH agent" in line
    assert '"coder_agent_env": true' in line and str(store) in line
    assert not any(value in line for value in _CODER.values())


def test_no_log_line_once_allowed(store, monkeypatch):
    _allow(store)
    sandbox_spawn.scrub_agent_subprocess_env({**_CODER, **_KEPT})

    assert not ssh_auth_sock_consent._coder_env_drop_logged.is_set()


def test_doctor_names_the_setting_only_while_they_are_withheld(store, in_coder, capsys):
    from kiro_crew.doctor_checks.confinement import _doctor_coder_agent_env

    _doctor_coder_agent_env()
    assert "Settings > Security > SSH agent" in " ".join(capsys.readouterr().out.split())

    _allow(store)
    _doctor_coder_agent_env()
    assert capsys.readouterr().out == ""


@pytest.mark.asyncio
async def test_cancelled_env_scrub_creates_no_knowledge_worker_launcher(monkeypatch):
    from kiro_crew.knowledge import llm_pool

    worker = llm_pool.CCWorker(sandbox_mode="auto")
    worker._claude_bin = "claude"
    wrap = AsyncMock(return_value=(["claude"], None))
    monkeypatch.setattr(llm_pool, "wrap_argv_async", wrap)
    monkeypatch.setattr(
        llm_pool, "scrub_agent_subprocess_env", MagicMock(side_effect=asyncio.CancelledError)
    )
    with pytest.raises(asyncio.CancelledError):
        await worker._spawn_process()
    wrap.assert_not_awaited()


def test_a_new_chat_never_joins_a_process_from_before_the_change(store, in_coder, monkeypatch):
    from kiro_crew.providers import chat_share

    before = chat_share._coder_env_mark()
    _allow(store)
    allowed = chat_share._coder_env_mark()
    _allow(store, False)
    assert before == chat_share._coder_env_mark() == ""
    assert allowed != before

    # Outside Coder the mark stays empty, so no key changes there.
    _allow(store)
    for name in _CODER:
        monkeypatch.delenv(name)
    assert chat_share._coder_env_mark() == ""


def test_a_process_is_outdated_when_it_differs_from_a_fresh_start(store, in_coder, monkeypatch):
    outdated = ssh_auth_sock_consent.coder_env_outdated
    with_token = SimpleNamespace(_child_env_names=frozenset({*_CODER, "PATH"}))
    without = SimpleNamespace(_child_env_names=frozenset(_KEPT))

    assert outdated(with_token) and not outdated(without)
    _allow(store)
    assert outdated(without) and not outdated(with_token)
    assert not outdated(object())

    # Outside Coder a grant left on changes nothing.
    for name in _CODER:
        monkeypatch.delenv(name)
    assert not outdated(without)


@pytest.mark.skipif(os.name == "nt", reason="Windows env names are case-insensitive")
def test_another_spelling_is_another_variable_on_posix(store, in_coder):
    """The scrub keeps it, so it must not read as a Coder variable a process holds."""
    env = {"coder_agent_url": "made-up", "PATH": "/usr/bin"}

    assert sandbox_spawn.scrub_env(env) == env
    assert not ssh_auth_sock_consent.coder_env_outdated(
        SimpleNamespace(_child_env_names=frozenset(env))
    )


@pytest.mark.parametrize("kind", ["client", "claude", "shared"])
def test_a_fresh_conversation_never_reuses_an_outdated_process(store, in_coder, kind):
    """Refused before anything is opened; each caller then starts a new process."""
    from kiro_crew.acp import (
        client_new_conversation,
        client_new_conversation_base,
        session_provider_new_conversation,
    )
    from kiro_crew.acp_backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_KIRO

    names = frozenset({*_CODER, "PATH"})
    if kind == "shared":
        reset = session_provider_new_conversation.new_conversation
        process = SimpleNamespace(
            backend=ACP_BACKEND_KIRO, _runtime=SimpleNamespace(_child_env_names=names)
        )
    else:
        module = client_new_conversation if kind == "claude" else client_new_conversation_base
        reset = module.new_conversation
        backend = ACP_BACKEND_CLAUDE if kind == "claude" else ACP_BACKEND_KIRO
        process = SimpleNamespace(backend=backend, _child_env_names=names)

    with pytest.raises(NotImplementedError, match="Coder variables grant"):
        asyncio.run(reset(process))


# ---------------------------------------------------------------- the owner's switch


def _request(*, user: str = "owner-1", app: str = "", grant: str = "coder_agent_env"):
    values = {"app": app, "user": user}
    req = MagicMock()
    req.path = "/api/ssh-agent/consent"
    req.get = lambda key, default=None: values.get(key, default)
    req.__contains__ = lambda _self, key: key in values
    req.__getitem__ = lambda _self, key: values[key]
    state = MagicMock()
    state.owner_id = "owner-1"
    req.app = {"state": state}
    req.query = {"grant": grant}
    return req


def test_the_owner_turns_it_on_and_off_and_the_other_grants_stay(store):
    others = {"enabled": True, "granted_at": "then", "mcp_gateway_backends": ["srv"]}
    store.write_text(json.dumps(others), encoding="utf-8")
    inode = os.stat(store).st_ino

    assert asyncio.run(handler.api_ssh_agent_consent_post(_request())).status == 200
    assert json.loads(store.read_text("utf-8")) == {**others, "coder_agent_env": True}

    assert asyncio.run(handler.api_ssh_agent_consent_delete(_request())).status == 200
    assert json.loads(store.read_text("utf-8")) == {**others, "coder_agent_env": False}
    # Rewritten in place: a rename would detach a running sandbox's read-only bind.
    assert os.stat(store).st_ino == inode


def test_changing_the_ssh_agent_grant_keeps_this_one(store):
    _allow(store)
    ssh_auth_sock_consent.record_grant(granted_at="now", caller="owner-1")
    ssh_auth_sock_consent.revoke(caller="owner-1")

    assert ssh_auth_sock_consent.coder_agent_env_granted() is True


@pytest.mark.parametrize("who", [{"app": "some-app"}, {"user": "someone-else"}])
def test_nobody_else_can_turn_it_on(store, who):
    response = asyncio.run(handler.api_ssh_agent_consent_post(_request(**who)))

    assert response.status == 403
    assert not store.exists()


def test_an_unknown_grant_changes_nothing(store):
    response = asyncio.run(handler.api_ssh_agent_consent_post(_request(grant="coder")))

    assert response.status == 400
    assert not store.exists()


def test_a_failed_save_is_a_500(store, monkeypatch):
    def _fail(*_args, **_kwargs):
        raise OSError("disk")

    monkeypatch.setattr(ssh_auth_sock_consent, "_write_all", _fail)
    response = asyncio.run(handler.api_ssh_agent_consent_delete(_request()))
    assert response.status == 500
    assert (
        "setting may have changed; check the setting and try again"
        in json.loads(response.text)["error"]
    )
