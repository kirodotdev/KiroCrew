"""`kirocrew app enable` never gives session-approval consent; the dashboard does.

An app whose manifest declares ``permissions.sessionApproval`` is installed with
``sessionApprovalConsentPending``, and ``enable_app`` refuses it without consent
(``session_approval_consent_required``). The CLI has no
consent flag and no prompt, because an agent with a shell could use either. It
prints what the app asks for and the dashboard link, exits 1, and leaves the app
off, on both the file-only path and the running-gateway path. It never sends
``sessionApprovalConsent``.
"""

from __future__ import annotations

import argparse
import io
import itertools
import json
import re
import sys
import urllib.error
from pathlib import Path

import pytest

from kiro_crew import app_lifecycle_client
from kiro_crew.apps.manager import APP_MANIFEST_FILENAME, _read_installed, install_app
from kiro_crew.channel import ChannelManager
from kiro_crew.cli_commands import _handle_app
from kiro_crew.cli_commands_app import (
    _CHANNELS_DESC,
    _CHANNELS_LASTING_DESC,
    _calls_channel_approve,
)
from kiro_crew.cli_parser_agent import register_app_parser
from kiro_crew.dashboard.token_auth_app_scope import _api_pattern_matches

APP = "chat-keypad"
LINK_TAIL = f":4321/apps/detail/{APP}"
_REAL_TOGGLE = app_lifecycle_client.toggle_app


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    register_app_parser(parser.add_subparsers(dest="command"))
    return parser


class _Tty(io.StringIO):
    def isatty(self) -> bool:
        return True


@pytest.fixture()
def app_env(tmp_path, monkeypatch):
    home = tmp_path / "kirocrew-home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setenv("KIROCREW_PORT", "4321")
    kiro_agents = tmp_path / "kiro-agents"
    kiro_agents.mkdir()
    import kiro_crew.apps.bridges as bridges_mod

    monkeypatch.setattr(bridges_mod, "KIRO_AGENTS_DIR", kiro_agents)
    monkeypatch.setattr("kiro_crew.apps.execution.third_party_execution_allowed", lambda: True)
    # File-only path unless a test fakes a gateway.
    monkeypatch.setattr(app_lifecycle_client, "toggle_app", lambda *a, **k: None)
    return home


def _install(
    tmp_path, *, session_approval: bool, member_threads: bool = False, api: list[str] | None = None
) -> None:
    src = tmp_path / "source" / APP
    src.mkdir(parents=True)
    manifest = {
        "name": APP,
        "version": "1.0.0",
        "displayName": "Chat Keypad",
        "description": "test",
        "author": "tester",
        "permissions": {
            "sessionApproval": session_approval,
            "memberThreads": member_threads,
            "storage": True,
            **({"api": api} if api is not None else {}),
        },
    }
    (src / APP_MANIFEST_FILENAME).write_text(json.dumps(manifest))
    assert install_app(src).ok
    meta = _read_installed(APP)
    assert meta is not None and meta.sessionApprovalConsentPending is session_approval


def _fake_terminal_answering_yes(monkeypatch) -> list[str]:
    """A terminal on both ends whose every prompt is answered ``y``."""
    prompts: list[str] = []
    monkeypatch.setattr(sys, "stdin", _Tty("y\n" * 5))
    monkeypatch.setattr(sys, "stdout", _Tty())

    def answer_yes(prompt: str = "") -> str:
        prompts.append(prompt)
        return "y"

    monkeypatch.setattr("builtins.input", answer_yes)
    return prompts


def _enable(*extra: str) -> None:
    _handle_app(build_parser().parse_args(["app", "enable", APP, *extra]))


def _state() -> tuple[bool, bool]:
    meta = _read_installed(APP)
    assert meta is not None
    return meta.enabled, meta.sessionApprovalConsentPending


def _assert_refusal(err: str) -> None:
    assert f"{APP} asks to control your chats. Nothing was enabled." in err
    assert "approve or deny tool prompts" in err
    assert "Storage:" in err
    assert LINK_TAIL in err
    assert "--allow-chat-control" not in err


def test_file_only_enable_of_pending_app_stays_off_and_prints_link(
    tmp_path, app_env, monkeypatch, capsys
):
    _install(tmp_path, session_approval=True)
    with pytest.raises(SystemExit) as exc:
        _enable()
    assert exc.value.code == 1
    _assert_refusal(capsys.readouterr().err)
    assert _state() == (False, True)


def test_refusal_names_the_member_threads_only_when_the_manifest_widens_to_them(
    tmp_path, app_env, monkeypatch, capsys
):
    _install(tmp_path, session_approval=True, member_threads=True)
    with pytest.raises(SystemExit) as exc:
        _enable()
    assert exc.value.code == 1
    err = capsys.readouterr().err
    _assert_refusal(err)
    # The sentence the detail page shows for the scope, as the second line of the
    # Chats entry, aligned under its text and with no label of its own.
    lines = err.splitlines()
    chats = next(i for i, line in enumerate(lines) if line.startswith("   Chats:"))
    assert lines[chats + 1] == (
        "              This includes your own chats with your Bots. "
        "The app can send your Bots messages in your name."
    )
    assert _state() == (False, True)


def test_refusal_says_nothing_about_bots_without_the_scope(tmp_path, app_env, monkeypatch, capsys):
    _install(tmp_path, session_approval=True)
    with pytest.raises(SystemExit):
        _enable()
    assert "Bots" not in capsys.readouterr().err


def test_terminal_answering_yes_still_enables_nothing(tmp_path, app_env, monkeypatch, capsys):
    _install(tmp_path, session_approval=True)
    prompts = _fake_terminal_answering_yes(monkeypatch)
    with pytest.raises(SystemExit) as exc:
        _enable()
    assert exc.value.code == 1
    assert prompts == []
    _assert_refusal(capsys.readouterr().err)
    assert _state() == (False, True)


def test_cli_has_no_consent_flag(app_env, capsys):
    with pytest.raises(SystemExit):
        build_parser().parse_args(["app", "enable", APP, "--allow-chat-control"])
    assert "unrecognized arguments" in capsys.readouterr().err


def test_not_pending_app_enables_unchanged(tmp_path, app_env, monkeypatch, capsys):
    _install(tmp_path, session_approval=False)
    _enable()
    assert "Recorded chat-keypad as enabled" in capsys.readouterr().out
    assert _state() == (True, False)


def _gateway_refusing_consent(sent: list[object]):
    """A gateway that answers ``enable`` like routes_enable does for a pending app."""

    def fake_post(route, action, subject, *, payload):
        sent.append(payload)
        body = json.dumps(
            {
                "ok": False,
                "name": APP,
                "error": "session approval consent must be confirmed from a disclosure surface",
                "code": "session_approval_consent_required",
            }
        ).encode()
        raise app_lifecycle_client._gateway_error(
            urllib.error.HTTPError(route, 400, "Bad Request", {}, io.BytesIO(body))  # type: ignore[arg-type]
        )

    return fake_post


def test_gateway_enable_of_pending_app_prints_link_and_sends_no_consent(
    tmp_path, app_env, monkeypatch, capsys
):
    _install(tmp_path, session_approval=True)
    sent: list[object] = []
    monkeypatch.setattr(app_lifecycle_client, "toggle_app", _REAL_TOGGLE)
    monkeypatch.setattr(
        app_lifecycle_client, "_post_lifecycle_action", _gateway_refusing_consent(sent)
    )
    prompts = _fake_terminal_answering_yes(monkeypatch)
    with pytest.raises(SystemExit) as exc:
        _enable()
    assert exc.value.code == 1
    # One request, with no body at all: the CLI never sends sessionApprovalConsent.
    assert sent == [None]
    assert prompts == []
    err = capsys.readouterr().err
    _assert_refusal(err)
    assert "gateway refused" not in err
    assert _state() == (False, True)


def test_gateway_error_keeps_the_refusal_code():
    body = json.dumps({"error": "nope", "code": "session_approval_consent_required"}).encode()
    exc = app_lifecycle_client._gateway_error(
        urllib.error.HTTPError("/x", 400, "Bad Request", {}, io.BytesIO(body))  # type: ignore[arg-type]
    )
    assert exc.code == "session_approval_consent_required"
    assert str(exc) == "nope"


# The same rows as ``website/src/components/appstore/callsChannelApprove.test.ts``.
_ADMITS = [
    "/api", "/api/*", "*", "/api/channels", "/api/channels/*", "/api/channels/*/agents/*/approve",
    "/api/channels/ab12cd34/agents/ef56ab78/approve", "=/api/channels/ab12cd34/agents/ef56ab78/approve",
    "/api/channels/ab12cd34", "/api/chan*", "/api/channels/ab*", "/api/channels/ab12cd34*",
    "/api/channels/*/agents", "/api/channels/*/agents/*", "/api/channels/*/agents/ef*",
    "/api/*/ab12cd34/agents/ef56ab78/approve", "/*/channels", "/api/channels/*/agents/*/approv*",
    "/api/channels/ab12cd34/agents", "/api/channels/ab12cd34/agents/ef56ab78", " /api/channels ",
    "/api/channels/*/*/ef56ab78/approve", "/api/channels/*/agents/*/*", "\x1c/api/channels",
    "/api/channels\x85",
]  # fmt: skip
_REFUSES = [
    "/", "/api/channels/", "/api/channels/*/agents/*/approve/x", "/api/chat", "/api/channels/*/messages",
    "=/api/channels", "/api/channelsx", "/api/channels/*/agents/*/wake",
    "/api/channels/ab12cd34/agents/ef56ab78/wake", "", "/api/chat/slots/*/approve", "/api/approvals",
    "/api/**", "\ufeff/api/channels", "/api/channels\ufeff", "/api/channels/presets",
    "/api/channels/whatsapp", "/api/channels/whatsapp/*", "/api/channels/abc",
    "/api/channels/abc/agents/dev/approve", "=/api/channels/abc/agents/dev/approve",
    "/api/channels/AB12CD34", "/api/channels/ab12cd345*", "/api/channels/zz*", "/api/channels/**",
    "/api/channels/*/agents/**", "=/api/channels/*/agents/*/approve", "/api/channels/*/agents/dev",
    "/api/channels/ab12cd34\ufeff", "/api/channels/\ufeff",
]  # fmt: skip
_PLAIN_ADMITS = [entry for entry in _ADMITS if re.fullmatch("[!-~]+", entry)]
# What ``str.strip()``, the gateway's reading of an entry, takes off its ends, as code point
# ranges, and what only JS ``trim()`` takes off. The website's rows are the same.
_STRIPPED = [
    (0x09, 0x0D), (0x1C, 0x20), (0x85, 0x85), (0xA0, 0xA0), (0x1680, 0x1680), (0x2000, 0x200A),
    (0x2028, 0x2029), (0x202F, 0x202F), (0x205F, 0x205F), (0x3000, 0x3000),
]  # fmt: skip
_ONLY_JS_TRIMS = [0xFEFF]


def _gateway_admits_the_route(entry: str) -> bool:
    """Whether the gateway's matcher admits the route for some ids of the form it issues."""
    ids = {"00000000", "ffffffff", "5a5a5a5a"}
    for part in entry.strip().lstrip("=").split("/"):
        stem = part[:-1] if part.endswith("*") else part
        if len(stem) <= 8 and re.fullmatch("[0-9a-f]*", stem):
            ids |= {stem.ljust(8, fill) for fill in "0f5"}
    return any(
        _api_pattern_matches(entry, f"/api/channels/{a}/agents/{b}/approve")
        for a, b in itertools.product(ids, repeat=2)
    )


@pytest.mark.parametrize("entry", _ADMITS + _REFUSES)
def test_the_path_rule_agrees_with_the_gateway_matcher(entry):
    """An entry is seen exactly when the gateway's matcher admits the route for some ids."""
    admitted = _gateway_admits_the_route(entry)
    assert _calls_channel_approve([entry]) is admitted
    assert admitted is (entry in _ADMITS)


def test_the_listed_code_points_are_the_ones_strip_takes_off():
    listed = {code for first, last in _STRIPPED for code in range(first, last + 1)}
    assert {code for code in range(sys.maxunicode + 1) if not chr(code).strip()} == listed


@pytest.mark.parametrize("base", _PLAIN_ADMITS)
def test_an_end_either_language_takes_off_is_read_as_the_gateway_reads_it(base):
    for first, last in _STRIPPED:
        for char in map(chr, range(first, last + 1)):
            for entry in (char + base, base + char):
                assert _gateway_admits_the_route(entry), ascii(entry)
                assert _calls_channel_approve([entry]), ascii(entry)
    for char in map(chr, _ONLY_JS_TRIMS):
        for entry in (char + base, base + char):
            assert not _gateway_admits_the_route(entry), ascii(entry)
            assert not _calls_channel_approve([entry]), ascii(entry)


def test_the_helpers_admit_the_ids_the_gateway_issues(tmp_path):
    """A change of the id form turns this red, not the consent lines silent."""
    manager = ChannelManager(channels_dir=str(tmp_path / "channels"))
    channel = manager.create("topic")
    agent = channel.add_agent(role="Agent")
    route = f"/api/channels/{channel.id}/agents/{agent.id}/approve"
    entries = [
        route,
        "=" + route,
        f"/api/channels/{channel.id}",
        f"/api/channels/{channel.id[:3]}*",
    ]
    for entry in [
        *entries,
        f"/api/channels/*/agents/{agent.id}",
        f"/api/channels/*/agents/{agent.id[:5]}*",
    ]:
        assert _api_pattern_matches(entry, route), entry
        assert _calls_channel_approve([entry]), entry
    modal = (
        Path(__file__).resolve().parents[1] / "website/src/components/appstore/TrustAppModal.tsx"
    )
    issued = re.search(r"^const ISSUED_ID = /(.+)/$", modal.read_text(encoding="utf-8"), re.M)
    assert issued and re.fullmatch(issued[1], channel.id) and re.fullmatch(issued[1], agent.id)


@pytest.mark.parametrize(
    ("api", "shown"),
    [
        (["/api/channels"], True),
        (["/api/chat"], False),
        (["/api/channels/presets"], False),
        (None, False),
    ],
)
def test_refusal_names_channels_only_when_a_declared_path_admits_the_route(
    tmp_path, app_env, capsys, api, shown
):
    _install(tmp_path, session_approval=True, api=api)
    with pytest.raises(SystemExit):
        _enable()
    err = capsys.readouterr().err
    _assert_refusal(err)
    assert (
        f"   Channels:  {_CHANNELS_DESC}\n              {_CHANNELS_LASTING_DESC}\n" in err
    ) is shown
    assert ("Channels" in err) is shown


def test_the_cli_channel_sentences_are_the_dashboard_sentences():
    catalog = Path(__file__).resolve().parents[1] / "website/src/i18n/locales/en.manual.json"
    modal = json.loads(catalog.read_text(encoding="utf-8"))["components"]["appstore"][
        "trustAppModal"
    ]
    assert _CHANNELS_DESC == modal["session_approval_channels"]
    lasting = modal["session_approval_channels_lasting"].replace("{{productName}}", "Kiro Crew")
    assert _CHANNELS_LASTING_DESC == lasting
