"""A script cron's MCP bridge matches a spec env name to the cron deny set as the platform does.

Windows reads an environment variable name without regard to case, so there a name
whose upper-case form is a denied name is left out of the server's environment in any
spelling. Elsewhere the spelling is the name, and only the exact name is left out.
Every other entry of the server's ``env`` block reaches it as written, on both, and
a name in the reserved ``KIROCREW_`` namespace is reported as it is without this filter.
"""

from __future__ import annotations

import logging
from unittest.mock import MagicMock, patch

import pytest
from cron_script_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _cron_caller_is_named,
    _crons_dir_tracks_patched_home,
)

from kiro_crew import platform_compat


def _handshake_proc() -> MagicMock:
    proc = MagicMock()
    proc.stdout.readline.return_value = '{"jsonrpc":"2.0","id":1,"result":{}}\n'
    return proc


def _server_env(monkeypatch, spec_env: dict[str, str], *, windows: bool) -> dict[str, str]:
    """The environment the bridge starts a server with when its spec declares *spec_env*."""
    from kiro_crew.cron_script import McpToolClient, _resolve_mcp_server

    _resolve_mcp_server.cache_clear()
    with (
        patch("kiro_crew.cron_script._resolve_mcp_server", return_value=(("srv",), spec_env)),
        patch("kiro_crew.cron_script.wrap_argv", return_value=(["srv"], None)),
        patch("kiro_crew.cron_script.cgroup_scope_argv", side_effect=lambda argv: list(argv)),
        patch("kiro_crew.cron_script.popen_limited", return_value=_handshake_proc()) as popen,
    ):
        # Only the start reads the flag here; the stop runs as the host's own platform.
        with monkeypatch.context() as platform:
            platform.setattr(platform_compat, "IS_WINDOWS", windows)
            client = McpToolClient("srv")
        client.close()
    return popen.call_args.kwargs["env"]


def _assert_overlay(monkeypatch, spec_env: dict[str, str], kept: dict[str, str], *, windows: bool):
    """The server gets the environment an empty ``env`` block gives, plus exactly *kept*."""
    expected = {**_server_env(monkeypatch, {}, windows=windows), **kept}
    got = _server_env(monkeypatch, spec_env, windows=windows)
    assert got == expected
    assert list(got) == list(expected)


def test_windows_leaves_out_a_denied_name_in_any_case(monkeypatch):
    monkeypatch.delenv("PROBE_EXTRA", raising=False)
    monkeypatch.delenv("Probe_Extra", raising=False)
    spec_env = {
        "Probe_Extra": "first",
        "Slack_Bot_Token": "dummy-a",
        "slack_app_token": "dummy-b",
        "SLACK_USER_TOKEN": "dummy-c",
        "PROBE_EXTRA": "second",
    }
    kept = {"Probe_Extra": "first", "PROBE_EXTRA": "second"}
    _assert_overlay(monkeypatch, spec_env, kept, windows=True)


def test_windows_still_reports_a_reserved_name_in_another_case(monkeypatch, caplog):
    spec_env = {"Kirocrew_Owner_Id": "dummy-a", "Slack_Bot_Token": "dummy-b"}
    with caplog.at_level(logging.WARNING, logger="kiro_crew.env"):
        _assert_overlay(monkeypatch, spec_env, {}, windows=True)
    messages = [r.getMessage() for r in caplog.records]
    reports = [m for m in messages if "is reserved" in m]
    assert len(reports) == 1 and "'Kirocrew_Owner_Id'" in reports[0]
    assert not [m for m in messages if "Slack_Bot_Token" in m]


def test_posix_leaves_out_only_the_exact_denied_name(monkeypatch):
    for name in ("Slack_Bot_Token", "slack_app_token"):
        monkeypatch.delenv(name, raising=False)
    spec_env = {
        "Slack_Bot_Token": "dummy-a",
        "slack_app_token": "dummy-b",
        "SLACK_USER_TOKEN": "dummy-c",
    }
    kept = {"Slack_Bot_Token": "dummy-a", "slack_app_token": "dummy-b"}
    _assert_overlay(monkeypatch, spec_env, kept, windows=False)


@pytest.mark.parametrize("windows", [True, False])
def test_a_per_host_jira_token_name_is_not_judged_by_this_filter(monkeypatch, windows):
    spec_env = {"JIRA_TOKEN_0A1B2C": "dummy-a", "Jira_Token_0a1b2c": "dummy-b"}
    for name in spec_env:
        monkeypatch.delenv(name, raising=False)
    _assert_overlay(monkeypatch, spec_env, dict(spec_env), windows=windows)


@pytest.mark.parametrize("windows", [True, False])
def test_a_name_outside_ascii_reaches_the_server_as_written(monkeypatch, windows):
    spec_env = {"Stra\u00dfe": "dummy-a", "\u0131d": "dummy-b"}
    for name in spec_env:
        monkeypatch.delenv(name, raising=False)
    _assert_overlay(monkeypatch, spec_env, dict(spec_env), windows=windows)
