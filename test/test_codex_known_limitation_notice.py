"""A codex chat that keeps ``read-only`` says what happens to its shell commands.

The condition is the value ``permission_value_for`` writes, so the notice shows
exactly when the session keeps ``read-only`` (whose own OS sandbox Crew's sandbox
refuses) -- an adapter without the mode, or ``agent.codex_external_sandbox`` off --
and stays silent once the session writes ``external-sandbox``.
"""

from __future__ import annotations

import json
from dataclasses import fields
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew import platform_compat
from kiro_crew.acp.harness.codex import CODEX_ACP_EXTERNAL_SANDBOX_MIN_VERSION
from kiro_crew.agent_sdk import backends as sdk_backends
from kiro_crew.agent_sdk import backends_routing
from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_PREFERRED_PERMISSION_CONFIG,
    KNOWN_LIMITATIONS,
    known_limitation_issue,
    permission_value_for,
)
from kiro_crew.config import sections_agent
from kiro_crew.config.sections_agent import AgentConfig
from kiro_crew.dashboard import chat_runner
from kiro_crew.providers.acp import AcpProvider

CODEX = sdk_backends.ACP_BACKEND_CODEX
LIVE_CAPTURE = (
    Path(__file__).resolve().parent / "fixtures" / "acp_frames" / "codex" / "session-live.jsonl"
)


def _mode(*values: str) -> list[dict]:
    return [{"id": "mode", "type": "select", "options": [{"value": v} for v in values]}]


def _live_config_options() -> list[dict]:
    for line in LIVE_CAPTURE.read_text(encoding="utf-8").splitlines():
        result = (json.loads(line).get("result") or {}) if line.strip() else {}
        if result.get("configOptions"):
            return result["configOptions"]
    raise AssertionError("no configOptions in the codex live capture")


_FAILS = (
    "Shell commands fail in this Codex chat until Codex asks to run them outside its own sandbox. "
    "Avoid Trust mode in Codex chats: a command that runs can read every file Codex reads, "
    "including ~/.codex/auth.json."
)
_TURN_ON = (
    'turn on "Codex: use codex-acp\'s external-sandbox mode" with: '
    "kirocrew config set agent.codex_external_sandbox true"
)
_UPDATE = "update the codex-acp that kirocrew doctor shows to 2.17.0 or later"
_GUIDE = '"Codex replies in chat, but shell commands fail" in the troubleshooting guide'


@pytest.mark.parametrize(
    ("enabled", "version", "step"),
    [
        (False, "2.17.0", f"For new chats, {_TURN_ON}"),
        (False, "3.0.0", f"For new chats, {_TURN_ON}"),
        (False, "", f"For new chats, {_TURN_ON}"),
        (False, "2.16.1", f"For new chats, {_UPDATE}, then {_TURN_ON}"),
        (True, "2.16.1", f"For new chats, {_UPDATE}."),
        (True, "2.17.0", f"See {_GUIDE}."),
        (True, "", f"See {_GUIDE}."),
    ],
)
def test_the_notice_names_only_what_is_missing(monkeypatch, enabled, version, step):
    monkeypatch.setattr(backends_routing.sys, "platform", "darwin")
    _set_enabled(monkeypatch, enabled)
    assert known_limitation_issue(CODEX, _mode("read-only"), version) == f"{_FAILS} {step}"


def test_windows_gets_no_step_that_does_nothing_there(monkeypatch):
    monkeypatch.setattr(backends_routing.sys, "platform", "win32")
    assert known_limitation_issue(CODEX, _mode("read-only"), "2.16.1") == _FAILS


def test_the_notice_uses_the_settings_label_and_a_real_heading():
    (entry,) = [e for e in KNOWN_LIMITATIONS if e.harness == CODEX]
    key, label = entry.setting
    (field,) = [f for f in fields(AgentConfig) if f"agent.{f.name}" == key]
    assert field.metadata["label"] == label
    guide = Path(sections_agent.__file__).parents[1] / "docs" / "troubleshooting.md"
    text = guide.read_text(encoding="utf-8")
    assert "### Codex replies in chat, but shell commands fail\n" in text
    assert f"> {entry.message}\n" in text


def test_the_released_adapter_crew_pins_gets_the_notice():
    # codex-acp 2.15.0, the Real Adapter lane's pin, as recorded.
    assert known_limitation_issue(CODEX, _live_config_options())


def _set_enabled(monkeypatch, enabled: bool) -> None:
    monkeypatch.setattr(backends_routing, "codex_external_sandbox_enabled", lambda: enabled)


def test_an_adapter_offering_external_sandbox_is_silent_once_turned_on(monkeypatch):
    _set_enabled(monkeypatch, True)
    assert known_limitation_issue(CODEX, _mode("read-only", "external-sandbox")) == ""


def test_an_offering_adapter_with_the_setting_off_gets_the_notice(monkeypatch):
    _set_enabled(monkeypatch, False)
    assert known_limitation_issue(CODEX, _mode("read-only", "external-sandbox"))


def test_no_options_and_other_harnesses_are_silent():
    assert known_limitation_issue(CODEX, []) == ""
    assert known_limitation_issue(CODEX, None) == ""
    assert known_limitation_issue(sdk_backends.ACP_BACKEND_CLAUDE, _mode("read-only")) == ""


@pytest.mark.parametrize("enabled", [True, False])
def test_the_notice_agrees_with_the_permission_write(monkeypatch, enabled):
    _set_enabled(monkeypatch, enabled)
    for options in (_mode("read-only"), _mode("read-only", "external-sandbox")):
        keeps_read_only = permission_value_for(CODEX, options) != "external-sandbox"
        assert bool(known_limitation_issue(CODEX, options)) is keeps_read_only


def test_the_codex_entry_names_the_release_the_harness_waits_for():
    (entry,) = [e for e in KNOWN_LIMITATIONS if e.harness == CODEX]
    assert entry.missing_config_value == ACP_BACKEND_PREFERRED_PERMISSION_CONFIG[CODEX]
    assert entry.needs_adapter == sdk_backends.ACP_BACKEND_NODE_ADAPTER_PACKAGES[CODEX]
    assert entry.fixed_in == ".".join(map(str, CODEX_ACP_EXTERNAL_SANDBOX_MIN_VERSION))


def test_the_provider_reads_the_session_options():
    inner = SimpleNamespace(
        backend=CODEX, acp_config_options=_mode("read-only"), agent_version="2.16.1"
    )
    notice = AcpProvider.known_limitation_notice.fget(SimpleNamespace(_client=inner))
    if not platform_compat.IS_WINDOWS:
        assert _UPDATE in notice


def test_a_new_chat_gets_one_notice_row(monkeypatch):
    rows = []
    monkeypatch.setattr(chat_runner, "append_and_surface", lambda *args, **kw: rows.append(args))
    notice = known_limitation_issue(CODEX, _mode("read-only"))
    chat_runner._notice_steer_upgrade(
        object(), object(), SimpleNamespace(known_limitation_notice=notice)
    )
    assert len(rows) == 1
    assert rows[0][2] == "notice"
    assert rows[0][3].startswith(_FAILS)
