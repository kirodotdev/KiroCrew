"""``key_save_txn``: one cross-process authority over a sign-in key save's two files.

What is pinned:

* the terminal saves (``kas_api_key_save.save_key``, ``pod_key_seam.save_pod_key_here``)
  hold the key-save lock from their first read through both writes and the rollback, the
  same lock the Settings routes take, so a terminal save and a dashboard removal never
  interleave; a lock nobody releases is a ``busy`` refusal with nothing written;
* a save that died between its config write and its ``.env`` write is settled by the next
  holder: a save whose key never landed has its settings put back, one whose key landed
  keeps them, and a removal is finished;
* the record holds no key, and a record naming anything else is dropped untouched.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from kiro_crew import platform_lock_compat
from kiro_crew.cloud import pod_key_seam
from kiro_crew.dashboard.handlers import kas_api_key as rules
from kiro_crew.dashboard.handlers import kas_api_key_save as save
from kiro_crew.dashboard.handlers import key_save_txn, messaging
from kiro_crew.dashboard.handlers import pod_sign_in as pod_routes
from kiro_crew.testing.synthetic_credentials import synth

KEY = "ksk_" + synth(40)


class _Died(BaseException):
    """The saver's process ending mid-save: nothing after it runs, no rollback either."""


def held_elsewhere(home: Path) -> bool:
    """Whether someone holds the key-save lock: a fresh descriptor cannot take it."""
    try:
        fd = os.open(home / "run" / key_save_txn.LOCK_LEAF, os.O_RDWR)
    except FileNotFoundError:
        return False
    try:
        took = platform_lock_compat.try_acquire_lock(fd, exclusive=True)
        if took:
            platform_lock_compat.release_lock(fd)
        return not took
    finally:
        os.close(fd)


@pytest.fixture
def home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    crew = tmp_path / "crew"
    crew.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(crew))
    for name in ("KIRO_API_KEY", "POD_KIRO_API_KEY", "_KIROCREW_LAUNCH_CRED_KEYS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(rules, "_launch_owns_key", lambda: False)
    monkeypatch.setattr(rules, "host_unsupported", lambda: False)

    class _Rows:
        def log_api_access(self, **_kw):
            pass

    monkeypatch.setattr("kiro_crew.sel.sel", lambda: _Rows())
    yield crew
    for name in ("KIRO_API_KEY", "POD_KIRO_API_KEY"):
        os.environ.pop(name, None)


def _section(home: Path, name: str) -> dict:
    path = home / "config.json"
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8")).get(name, {})


def _env(home: Path) -> str:
    path = home / ".env"
    return path.read_text(encoding="utf-8") if path.exists() else ""


def _record(home: Path) -> Path:
    return home / "run" / key_save_txn.INTENT_LEAF


def _spy(monkeypatch, owner, name: str, seen: list, home: Path, fail: bool = False) -> None:
    real = getattr(owner, name)

    def wrapped(*args, **kwargs):
        seen.append((name, held_elsewhere(home)))
        if fail:
            raise OSError("read-only")
        return real(*args, **kwargs)

    monkeypatch.setattr(owner, name, wrapped)


@pytest.mark.parametrize("env_fails", [False, True])
def test_the_terminal_save_holds_the_lock_from_its_first_read_to_its_rollback(
    home, monkeypatch, env_fails
) -> None:
    seen: list = []
    _spy(monkeypatch, rules, "settings_refusal_reason", seen, home)
    _spy(monkeypatch, rules, "_write_agent_settings", seen, home)
    _spy(monkeypatch, messaging, "_write_env_updates", seen, home, fail=env_fails)
    _spy(monkeypatch, rules, "_restore_agent_settings", seen, home)
    result = save.save_key(KEY)
    assert result.code == ("env_write_failed" if env_fails else "")
    names = ["settings_refusal_reason", "_write_agent_settings", "_write_env_updates"]
    assert seen == [(n, True) for n in names + (["_restore_agent_settings"] if env_fails else [])]
    assert not held_elsewhere(home), "the lock outlived the save"
    assert not _record(home).exists()


def test_the_pod_key_save_holds_the_same_lock(home, monkeypatch) -> None:
    seen: list = []
    _spy(monkeypatch, pod_key_seam, "_read_saved_mode", seen, home)
    _spy(monkeypatch, pod_routes, "_write_pods", seen, home)
    _spy(monkeypatch, messaging, "_write_env_updates", seen, home, fail=True)
    _spy(monkeypatch, pod_routes, "_restore_pods", seen, home)
    assert pod_key_seam.save_pod_key_here(KEY, "api_key")[0] == "env_write_failed"
    assert [n for n, _ in seen] == [
        "_read_saved_mode",
        "_write_pods",
        "_write_env_updates",
        "_restore_pods",
    ]
    assert all(held for _, held in seen)
    assert _section(home, "pods") == {} and not _record(home).exists()


def test_a_lock_nobody_releases_is_busy_and_writes_nothing(home, monkeypatch) -> None:
    def stuck(fd, *, exclusive=True):
        raise OSError("timed out waiting for the lock")

    monkeypatch.setattr(platform_lock_compat, "acquire_lock", stuck)
    assert save.save_key(KEY).code == "busy"
    assert pod_key_seam.save_pod_key_here(KEY, "api_key")[0] == "busy"
    assert not (home / "config.json").exists() and _env(home) == ""


def _die_writing_env(monkeypatch) -> None:
    def died(_updates):
        raise _Died()

    monkeypatch.setattr(messaging, "_write_env_updates", died)


def test_a_save_that_died_before_its_key_landed_is_put_back_by_the_next_holder(
    home, monkeypatch
) -> None:
    (home / "config.json").write_text(
        json.dumps({"agent": {"kas_bundle": False, "other": 1}}), encoding="utf-8"
    )
    with monkeypatch.context() as m:
        _die_writing_env(m)
        with pytest.raises(_Died):
            save.save_key(KEY)
    assert _section(home, "agent")["kas_api_key_sign_in"] is True
    assert KEY not in _record(home).read_text(encoding="utf-8")
    with key_save_txn.held():
        pass
    assert _section(home, "agent") == {"kas_bundle": False, "other": 1}
    assert not _record(home).exists()


def test_a_pod_save_that_died_before_its_key_landed_is_put_back(home, monkeypatch) -> None:
    with monkeypatch.context() as m:
        _die_writing_env(m)
        with pytest.raises(_Died):
            pod_key_seam.save_pod_key_here(KEY, "api_key")
    assert _section(home, "pods") == {"sign_in": "api_key"}
    # The next save of any kind settles it first: here an engine key save.
    assert save.save_key(KEY).ok
    assert "sign_in" not in _section(home, "pods")
    assert _section(home, "agent")["kas_api_key_sign_in"] is True


def test_a_dashboard_pod_save_that_died_puts_back_the_consent_it_wrote_too(home) -> None:
    (home / "config.json").write_text(
        json.dumps({"pods": {"host_login_allowed": True}}), encoding="utf-8"
    )
    values = {"sign_in": "api_key", "host_login_allowed": False}
    with key_save_txn.held():
        key_save_txn.begin("pods", values, {"POD_KIRO_API_KEY": KEY})
        pod_routes._write_pods(values)
    with key_save_txn.held():
        pass
    assert _section(home, "pods") == {"host_login_allowed": True}


def test_a_save_that_died_after_its_key_landed_keeps_its_settings(home, monkeypatch) -> None:
    def died():
        raise _Died()

    with monkeypatch.context() as m:
        m.setattr(key_save_txn, "end", died)
        with pytest.raises(_Died):
            save.save_key(KEY)
    assert _record(home).exists()
    with key_save_txn.held():
        pass
    assert _section(home, "agent")["kas_api_key_sign_in"] is True
    assert f"KIRO_API_KEY={KEY}" in _env(home)
    assert not _record(home).exists()


def test_a_removal_that_died_between_its_writes_is_finished(home) -> None:
    (home / ".env").write_text(f"OTHER=1\nKIRO_API_KEY={KEY}\n", encoding="utf-8")
    off = {"kas_api_key_sign_in": False, "kas_api_key_first": False}
    with key_save_txn.held():
        key_save_txn.begin("agent", off, {"KIRO_API_KEY": None})
        rules._write_agent_settings(off)
        # ... and the process ends here, before the .env delete.
    assert KEY in _env(home) and _record(home).exists()
    with key_save_txn.held():
        pass
    assert KEY not in _env(home) and "OTHER=1" in _env(home)
    assert _section(home, "agent") == off and not _record(home).exists()


def test_settings_another_writer_changed_since_are_left_alone(home, monkeypatch) -> None:
    with monkeypatch.context() as m:
        _die_writing_env(m)
        with pytest.raises(_Died):
            save.save_key(KEY)
    rules._write_agent_settings({"kas_api_key_sign_in": False})
    with key_save_txn.held():
        pass
    assert _section(home, "agent")["kas_api_key_sign_in"] is False
    assert _section(home, "agent")["acp_backend"] == "kas"
    assert not _record(home).exists()


@pytest.mark.parametrize(
    "record",
    [
        {
            "section": "agent",
            "written": {"something_else": 1},
            "before": {},
            "set": ["KIRO_API_KEY"],
        },
        {"section": "agent", "written": {"kas_bundle": True}, "before": {}, "set": ["PATH"]},
        {"section": "gateway", "written": {"sign_in": 1}, "before": {}, "set": ["KIRO_API_KEY"]},
        "not json",
    ],
)
def test_a_record_naming_anything_else_is_dropped_untouched(home, record) -> None:
    config = {"agent": {"kas_bundle": True, "something_else": 1}, "gateway": {"sign_in": 1}}
    (home / "config.json").write_text(json.dumps(config), encoding="utf-8")
    (home / "run").mkdir()
    text = record if isinstance(record, str) else json.dumps(record)
    _record(home).write_text(text, encoding="utf-8")
    with key_save_txn.held():
        pass
    assert json.loads((home / "config.json").read_text(encoding="utf-8")) == config
    assert not _record(home).exists()
