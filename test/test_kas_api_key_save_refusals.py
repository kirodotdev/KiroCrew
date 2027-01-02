"""``kas_api_key_save.save_key``: each refusal writes nothing, and a failed write says which.

What is pinned: a locked setting, a key set where Kiro Crew starts and a host that cannot
run the engine each refuse before any write; a config write that fails is
``config_write_failed`` with no ``.env`` write; and a ``.env`` write that fails puts the
settings back and is ``env_write_failed``, even when putting them back fails too. No
answer or log line quotes the key.
"""

from __future__ import annotations

import logging

import pytest

from kiro_crew.dashboard.handlers import kas_api_key as rules
from kiro_crew.dashboard.handlers import kas_api_key_save as save
from kiro_crew.dashboard.handlers import messaging
from kiro_crew.testing.synthetic_credentials import synth

KEY = "ksk_" + synth(40)


@pytest.fixture
def writes(monkeypatch: pytest.MonkeyPatch) -> list:
    """Every write ``save_key`` makes, in order; each refusal check passes by default."""
    done: list = []
    monkeypatch.setattr(rules, "settings_refusal_reason", lambda names: None)
    monkeypatch.setattr(rules, "_launch_owns_key", lambda: False)
    monkeypatch.setattr(rules, "host_unsupported", lambda: False)
    monkeypatch.setattr(rules, "sign_in_values", lambda: {"sign_in": True})

    def write(values: dict) -> dict:
        done.append(("config", values))
        return {"b": 1}

    monkeypatch.setattr(rules, "_write_agent_settings", write)
    monkeypatch.setattr(
        rules, "_restore_agent_settings", lambda before, _written: done.append(("restore", before))
    )
    monkeypatch.setattr(messaging, "_write_env_updates", lambda updates: done.append(("env",)))
    return done


def test_a_saved_key_writes_the_config_then_the_env(writes) -> None:
    assert save.save_key("  " + KEY + "\n") == save.SaveResult()
    assert [w[0] for w in writes] == ["config", "env"]


@pytest.mark.parametrize(
    ("patch", "code"),
    [
        ("settings_refusal_reason", "locked"),
        ("_launch_owns_key", "key_from_environment"),
        ("host_unsupported", "host_unsupported"),
    ],
)
def test_each_refusal_writes_nothing(writes, monkeypatch, patch: str, code: str) -> None:
    answer = ("locked", "Locked by policy.") if patch == "settings_refusal_reason" else True
    monkeypatch.setattr(rules, patch, lambda *_a: answer)
    result = save.save_key(KEY)
    assert result.code == code and not result.ok
    assert writes == []


def test_a_short_key_is_invalid_and_writes_nothing(writes) -> None:
    assert save.save_key("short").code == "invalid_key"
    assert writes == []


def test_a_failed_config_write_writes_no_env(writes, monkeypatch, caplog) -> None:
    def fail(values):
        raise OSError("disk full")

    monkeypatch.setattr(rules, "_write_agent_settings", fail)
    with caplog.at_level(logging.WARNING, logger=save.__name__):
        assert save.save_key(KEY).code == "config_write_failed"
    assert writes == []
    assert KEY not in caplog.text


def test_a_failed_env_write_puts_the_settings_back(writes, monkeypatch, caplog) -> None:
    def fail(updates):
        raise OSError("read-only")

    monkeypatch.setattr(messaging, "_write_env_updates", fail)
    with caplog.at_level(logging.WARNING, logger=save.__name__):
        assert save.save_key(KEY).code == "env_write_failed"
    assert writes == [("config", {"sign_in": True}), ("restore", {"b": 1})]
    assert KEY not in caplog.text


def test_a_failed_undo_still_reports_the_env_write(writes, monkeypatch, caplog) -> None:
    def fail(*_a):
        raise OSError("gone")

    monkeypatch.setattr(messaging, "_write_env_updates", fail)
    monkeypatch.setattr(rules, "_restore_agent_settings", fail)
    with caplog.at_level(logging.WARNING, logger=save.__name__):
        assert save.save_key(KEY).code == "env_write_failed"
    assert "could not put the settings back" in caplog.text
    assert KEY not in caplog.text
