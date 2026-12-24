"""``kirocrew doctor``'s Other Channels rows name a missing optional SDK even when
the channel's credentials are missing too.

Settings > Messaging Channels shows the optional-SDK card whether or not the
channel is configured (``_channel_sdk_status`` answers "either way"), and doctor
asks the same probe for every enabled channel, so a Teams or Feishu install
missing both its SDK and its credentials hears about both in one run rather than
about the SDK only once the credentials are set.
"""

from __future__ import annotations

import importlib.util

import pytest

from kiro_crew.config import KiroCrewConfig
from kiro_crew.doctor_checks import channels as doctor_channels


def _sdks(monkeypatch, present: bool) -> None:
    """Make PyJWT (``jwt``) and lark-oapi (``lark_oapi``) look present or absent."""
    real = importlib.util.find_spec

    def _find_spec(name, *args, **kwargs):
        if name in ("jwt", "lark_oapi"):
            return object() if present else None
        return real(name, *args, **kwargs)

    monkeypatch.setattr(importlib.util, "find_spec", _find_spec)
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.messaging._pip_install_channel_available", lambda: True
    )


def _cfg(*channels: str) -> KiroCrewConfig:
    cfg = KiroCrewConfig()
    for name in channels:
        getattr(cfg, name).enabled = True
    return cfg


@pytest.mark.parametrize(
    ("channel", "package", "missing"),
    [
        ("teams", "PyJWT", "MICROSOFT_APP_ID, MICROSOFT_APP_PASSWORD"),
        ("feishu", "lark-oapi", "FEISHU_APP_ID, FEISHU_APP_SECRET"),
    ],
)
def test_missing_sdk_is_named_beside_missing_credentials(
    monkeypatch, capsys, channel, package, missing
):
    _sdks(monkeypatch, present=False)
    issues: list[str] = []

    doctor_channels._doctor_other_channels(_cfg(channel), {}, issues)

    out = capsys.readouterr().out
    # Both faults in one run, each with its own fix.
    assert f"{package} is not installed" in out
    assert "-m pip install" in out
    assert f"enabled but missing {missing}" in out
    assert issues == [f"{channel}: {package} not installed", f"{channel}: missing {missing}"]


def test_following_the_credential_fix_uncovers_no_sdk_fault(monkeypatch, capsys):
    """The SDK fault is named in the same run as the missing credentials."""
    _sdks(monkeypatch, present=False)
    first: list[str] = []
    doctor_channels._doctor_other_channels(_cfg("feishu"), {}, first)
    capsys.readouterr()

    # The person follows the printed credential fix and nothing else.
    creds = {"FEISHU_APP_ID": "cli_x", "FEISHU_APP_SECRET": "s"}
    second: list[str] = []
    doctor_channels._doctor_other_channels(_cfg("feishu"), creds, second)

    assert set(second) <= set(first), f"new fault after following the fix: {second}"


def test_installed_sdk_with_missing_credentials_names_only_the_credentials(monkeypatch, capsys):
    _sdks(monkeypatch, present=True)
    issues: list[str] = []

    doctor_channels._doctor_other_channels(_cfg("teams", "feishu"), {}, issues)

    out = capsys.readouterr().out
    assert "is not installed" not in out
    assert issues == [
        "teams: missing MICROSOFT_APP_ID, MICROSOFT_APP_PASSWORD",
        "feishu: missing FEISHU_APP_ID, FEISHU_APP_SECRET",
    ]


def test_channel_without_an_optional_sdk_is_unchanged(monkeypatch, capsys):
    """Telegram has no optional extra: a missing token gets the credential row only."""
    _sdks(monkeypatch, present=False)
    issues: list[str] = []

    doctor_channels._doctor_other_channels(_cfg("telegram"), {}, issues)

    out = capsys.readouterr().out
    assert "is not installed" not in out
    assert issues == ["telegram: missing TELEGRAM_BOT_TOKEN"]


def test_ready_channel_missing_sdk_is_still_one_row(monkeypatch, capsys):
    """A ready channel without its SDK gets one cross, one issue and no tick."""
    _sdks(monkeypatch, present=False)
    issues: list[str] = []
    creds = {"FEISHU_APP_ID": "cli_x", "FEISHU_APP_SECRET": "s"}

    doctor_channels._doctor_other_channels(_cfg("feishu"), creds, issues)

    out = capsys.readouterr().out
    assert f"{'feishu:':12} ❌ enabled, but lark-oapi is not installed," in out
    assert "credentials present" not in out
    assert "enabled but missing" not in out
    assert issues == ["feishu: lark-oapi not installed"]


def test_disabled_channel_is_not_probed(monkeypatch):
    import kiro_crew.dashboard.handlers.messaging as messaging

    calls: list[str] = []
    orig = messaging._channel_sdk_status

    def _counting(name):
        calls.append(name)
        return orig(name)

    monkeypatch.setattr(messaging, "_channel_sdk_status", _counting)
    issues: list[str] = []

    doctor_channels._doctor_other_channels(KiroCrewConfig(), {}, issues)

    assert calls == []
    assert issues == []
