"""``kirocrew doctor``'s Other Channels row for an enabled, credentialed channel
whose sender allow-list is empty.

Telegram, Teams, Webex, Feishu and iMessage all start with an empty allow-list
and then reject every message (fail closed), and each channel's
``GET /api/<channel>/config`` answers
``configured: false`` for it, so Settings > Messaging Channels shows "Needs setup"
with the empty-allow-list hint. Doctor reports the same state as a failing row
and an issue, as its Discord section does for Discord, rather than a tick.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
from pathlib import Path
from typing import Any

import pytest

import kiro_crew.config.loader as loader
from kiro_crew.config import KiroCrewConfig
from kiro_crew.doctor_checks import channels as doctor_channels

_CRED_KEYS = (
    "TELEGRAM_BOT_TOKEN",
    "MICROSOFT_APP_ID",
    "MICROSOFT_APP_PASSWORD",
    "MICROSOFT_APP_TENANT_ID",
    "WEBEX_BOT_TOKEN",
    "FEISHU_APP_ID",
    "FEISHU_APP_SECRET",
    "WECOM_BOT_ID",
    "WECOM_SECRET",
)

# channel -> (its .env credentials, its allow-list field, one allow-listed sender)
_CHANNELS: dict[str, tuple[dict[str, str], str, object]] = {
    "telegram": ({"TELEGRAM_BOT_TOKEN": "telegram-fixture-token"}, "allowed_user_ids", 42),
    "teams": (
        {
            "MICROSOFT_APP_ID": "00000000-0000-0000-0000-000000000001",
            "MICROSOFT_APP_PASSWORD": "pw",
        },
        "allowed_emails",
        "me@example.com",
    ),
    "webex": ({"WEBEX_BOT_TOKEN": "webex-token"}, "allowed_emails", "me@example.com"),
    "feishu": ({"FEISHU_APP_ID": "cli_a1", "FEISHU_APP_SECRET": "s"}, "allowed_open_ids", "ou_a"),
    # iMessage stores no credential: Messages.app on this Mac is the transport.
    "imessage": ({}, "allowed_handles", "+15551234567"),
}


class _StubRequest:
    """Request double for the config GET handlers: ``app`` and ``get()`` only."""

    def __init__(self, state: Any) -> None:
        self.app: dict[str, Any] = {"state": state}

    def get(self, key: str, default: Any = None) -> Any:
        return default


class _State:
    """A gateway that has not connected the channel: every flag reads off."""

    def __getattr__(self, name: str) -> Any:
        if name.endswith("_connected"):
            return False
        if name.endswith("_connect_error"):
            return ""
        raise AttributeError(name)


@pytest.fixture
def _isolated(monkeypatch, tmp_path):
    for key in _CRED_KEYS:
        # setenv first so monkeypatch records the key's real state and its undo
        # also drops a value the config load under test sets.
        monkeypatch.setenv(key, "")
        monkeypatch.delenv(key)
    monkeypatch.setattr(loader, "env_path", lambda: tmp_path / ".env")
    monkeypatch.setattr(loader, "config_path", lambda: tmp_path / "config.json")
    import kiro_crew.dashboard.handlers.messaging as messaging

    monkeypatch.setattr(messaging, "is_direct_local_request", lambda req: True)
    # A host that can serve every channel, iMessage included (macOS).
    monkeypatch.setattr(doctor_channels.cli_doctor.platform_compat, "IS_MACOS", True)
    # Every SDK importable, so the SDK row cannot stand in for the allow-list row.
    real = importlib.util.find_spec
    monkeypatch.setattr(
        importlib.util,
        "find_spec",
        lambda name, *a, **k: object() if name in ("jwt", "lark_oapi") else real(name, *a, **k),
    )
    return tmp_path


def _write(home: Path, channel: str, section: dict, creds: dict[str, str]) -> None:
    (home / "config.json").write_text(json.dumps({channel: section}), encoding="utf-8")
    (home / ".env").write_text("".join(f"{k}={v}\n" for k, v in creds.items()), encoding="utf-8")


def _doctor_issues() -> list[str]:
    """Run doctor's Other Channels section on the files on disk; return its issues."""
    cfg = KiroCrewConfig.load()
    creds = cfg.load_credentials(propagate=False)
    issues: list[str] = []
    doctor_channels._doctor_other_channels(cfg, creds, issues)
    return issues


def _dashboard_configured(channel: str) -> bool:
    import kiro_crew.dashboard.handlers.messaging as messaging

    handler = getattr(messaging, f"api_{channel}_config_get")
    resp = asyncio.run(handler(_StubRequest(_State())))
    assert resp.status == 200
    return bool(json.loads(resp.body)["configured"])


@pytest.mark.parametrize("channel", sorted(_CHANNELS))
def test_empty_allow_list_is_a_failure_as_settings_shows_it(_isolated, capsys, channel):
    creds, attr, _sender = _CHANNELS[channel]
    _write(_isolated, channel, {"enabled": True, attr: []}, creds)

    issues = _doctor_issues()
    out = capsys.readouterr().out

    # Settings > Messaging Channels, read at the same moment from the same files.
    assert _dashboard_configured(channel) is False
    assert f"{channel + ':':12} ✅" not in out
    assert f"{channel}.{attr}" in out
    # The saved list applies live, so the remedy names no restart.
    assert "               Fix: add yourself under Settings > Messaging Channels\n" in out
    assert "restart" not in out
    assert issues == [f"{channel}: empty {attr} denies every message"]


@pytest.mark.parametrize("channel", sorted(_CHANNELS))
def test_allow_listed_channel_stays_healthy(_isolated, capsys, channel):
    creds, attr, sender = _CHANNELS[channel]
    _write(_isolated, channel, {"enabled": True, attr: [sender]}, creds)

    issues = _doctor_issues()
    out = capsys.readouterr().out

    assert _dashboard_configured(channel) is True
    assert f"{channel + ':':12} ✅ enabled, credentials present" in out
    assert issues == []


@pytest.mark.parametrize("handles", [[], ["+15551234567"]])
def test_imessage_off_macos_names_the_macos_requirement(_isolated, monkeypatch, capsys, handles):
    monkeypatch.setattr(doctor_channels.cli_doctor.platform_compat, "IS_MACOS", False)
    _write(_isolated, "imessage", {"enabled": True, "allowed_handles": handles}, {})

    issues = _doctor_issues()
    out = capsys.readouterr().out

    assert "  imessage:    ❌ iMessage requires macOS with Messages signed in\n" in out
    assert "✅" not in out
    assert issues == ["imessage: requires macOS with Messages signed in"]


def test_missing_credentials_row_is_unchanged(_isolated, capsys):
    """A channel with no token gets the credential row only."""
    _write(_isolated, "telegram", {"enabled": True, "allowed_user_ids": []}, {})

    issues = _doctor_issues()

    assert issues == ["telegram: missing TELEGRAM_BOT_TOKEN"]


def test_wecom_with_an_empty_allow_list_keeps_its_tick(_isolated, capsys):
    """WeCom has an allow-all switch and an owner fallback: not changed here."""
    _write(
        _isolated,
        "wecom",
        {"enabled": True, "allowed_users": []},
        {"WECOM_BOT_ID": "bot", "WECOM_SECRET": "s"},
    )

    issues = _doctor_issues()
    out = capsys.readouterr().out

    assert f"{'wecom:':12} ✅ enabled, credentials present" in out
    assert issues == []


def test_ready_channel_missing_its_sdk_names_the_sdk_before_the_allow_list(
    _isolated, monkeypatch, capsys
):
    """The SDK row stands alone: the allow-list is named once the SDK is there."""
    real = importlib.util.find_spec
    monkeypatch.setattr(
        importlib.util,
        "find_spec",
        lambda name, *a, **k: None if name == "lark_oapi" else real(name, *a, **k),
    )
    creds, attr, _sender = _CHANNELS["feishu"]
    _write(_isolated, "feishu", {"enabled": True, attr: []}, creds)

    issues = _doctor_issues()
    out = capsys.readouterr().out

    assert "credentials present" not in out
    assert issues == ["feishu: lark-oapi not installed"]
