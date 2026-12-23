"""A codex chat that keeps ``read-only`` says what happens to its shell commands.

The condition is the value ``permission_value_for`` writes, so the notice shows
exactly when the session keeps ``read-only`` (whose own OS sandbox Crew's sandbox
refuses) -- an adapter without the mode, or ``agent.codex_external_sandbox`` off --
and stays silent once the session writes ``external-sandbox``.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew.acp.harness.codex import CODEX_ACP_EXTERNAL_SANDBOX_MIN_VERSION
from kiro_crew.agent_sdk import backends as sdk_backends
from kiro_crew.agent_sdk import backends_routing
from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_PREFERRED_PERMISSION_CONFIG,
    KNOWN_LIMITATIONS,
    known_limitation_issue,
    permission_value_for,
)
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


def test_an_adapter_without_external_sandbox_gets_the_notice():
    issue = known_limitation_issue(CODEX, _mode("read-only", "agent"))
    assert "outside its own sandbox" in issue
    assert "inside Kiro Crew's sandbox" in issue
    # Which copy runs comes first: the global update does nothing for another one.
    assert issue.index("kirocrew doctor") < issue.index("npm i -g @agentclientprotocol/codex-acp@2")
    assert "If the line shows no version" in issue and "CODEX_ACP_BIN" in issue
    assert "~/.codex/auth.json" in issue
    assert "avoid Trust mode" in issue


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
    assert sdk_backends.CODEX_ACP_TESTED_INSTALL in entry.message


def test_the_provider_reads_the_session_options():
    inner = SimpleNamespace(backend=CODEX, acp_config_options=_mode("read-only"))
    assert AcpProvider.known_limitation_notice.fget(SimpleNamespace(_client=inner))


def test_a_new_chat_gets_one_notice_row(monkeypatch):
    rows = []
    monkeypatch.setattr(chat_runner, "append_and_surface", lambda *args, **kw: rows.append(args))
    notice = known_limitation_issue(CODEX, _mode("read-only"))
    chat_runner._notice_steer_upgrade(
        object(), object(), SimpleNamespace(known_limitation_notice=notice)
    )
    assert len(rows) == 1
    assert rows[0][2] == "notice"
    assert "git included" in rows[0][3]
