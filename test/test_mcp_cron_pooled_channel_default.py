"""``cron_add``'s channel default comes from the caller, never from a shared process's env.

A call that carries a gateway caller block reached a backend that may serve several
chats, or the gateway itself (``dashboard/handlers/cron_jobs.py``). Either process's
``KIROCREW_CHANNEL_ID`` names no caller, so a block with no channel means no default
channel. A per-chat launch has no block, and its env still supplies the default.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

from kiro_crew import mcp_cron
from kiro_crew.mcp_caller import CallerContext, set_current_caller

OTHER_CHAT_CHANNEL = "C0OTHERCHAT"
CALLER_CHANNEL = "C0CALLER0OWN"


@pytest.fixture(autouse=True)
def _cron_caller_is_named(named_cron_caller):
    """These tests cover the channel default, not authorization."""


@pytest.fixture
def caller():
    """Install a gateway caller block for the test; cleared after it."""

    def _set(key: str, channel: str = "") -> None:
        set_current_caller(
            CallerContext(
                session_key=key,
                session_type=key.partition(":")[0],
                channel_id=channel,
                from_gateway=True,
            )
        )

    yield _set
    set_current_caller(None)


def test_a_caller_with_no_channel_gets_no_default(monkeypatch, caller):
    monkeypatch.setenv("KIROCREW_CHANNEL_ID", OTHER_CHAT_CHANNEL)
    caller("dashboard:chat-b")
    assert mcp_cron._default_cron_channel() is None


def test_a_caller_with_a_channel_gets_its_own(monkeypatch, caller):
    monkeypatch.setenv("KIROCREW_CHANNEL_ID", OTHER_CHAT_CHANNEL)
    caller("slack:1765000000.000100", CALLER_CHANNEL)
    assert mcp_cron._default_cron_channel() == CALLER_CHANNEL


def test_a_per_chat_launch_keeps_its_env_default(monkeypatch):
    monkeypatch.setenv("KIROCREW_CHANNEL_ID", CALLER_CHANNEL)
    set_current_caller(None)
    assert mcp_cron._default_cron_channel() == CALLER_CHANNEL


def _forwarded(monkeypatch, call_args: dict) -> dict:
    """The arguments ``_call_tool`` forwards to the gateway."""
    captured: dict = {}

    def fake_post(path, payload, session_key=None):
        captured["payload"] = payload
        return {"result": "Added job abc"}

    monkeypatch.setattr("kiro_crew.mcp_core._post", fake_post)
    mcp_cron._call_tool("cron_add", call_args)
    return captured["payload"]["arguments"]


def test_a_shared_backend_forwards_no_channel_from_its_env(monkeypatch, caller):
    monkeypatch.setenv("KIROCREW_SESSION_KEY", "dashboard:chat-b")
    monkeypatch.setenv("KIROCREW_CHANNEL_ID", OTHER_CHAT_CHANNEL)
    caller("dashboard:chat-b")
    args = _forwarded(monkeypatch, {"name": "ops", "message": "check", "every": 300})
    assert "channel" not in args


def test_a_shared_backend_inherits_no_thread_for_its_env_channel(monkeypatch, caller):
    # The caller names the other chat's channel explicitly; the thread inherit
    # must not treat it as the caller's own because the process env says so.
    monkeypatch.setenv("KIROCREW_SESSION_KEY", "slack:1765000000.000100")
    monkeypatch.setenv("KIROCREW_CHANNEL_ID", OTHER_CHAT_CHANNEL)
    caller("slack:1765000000.000100")
    args = _forwarded(
        monkeypatch,
        {"name": "ops", "message": "check", "every": 300, "channel": OTHER_CHAT_CHANNEL},
    )
    assert "thread_ts" not in args


def test_a_per_chat_slack_thread_forwards_its_channel_and_thread(monkeypatch):
    # No caller block: a per-chat server, whose env is its own chat's.
    monkeypatch.setenv("KIROCREW_SESSION_KEY", "slack:1765000000.000100")
    monkeypatch.setenv("KIROCREW_CHANNEL_ID", CALLER_CHANNEL)
    set_current_caller(None)
    args = _forwarded(monkeypatch, {"name": "ops", "message": "check", "every": 300})
    assert args.get("channel") == CALLER_CHANNEL
    assert args.get("thread_ts") == "1765000000.000100"


def _added_channel(call_args: dict):
    with patch("kiro_crew.mcp_cron.CronService") as svc_cls:
        svc = svc_cls.return_value
        svc.add_job.side_effect = RuntimeError("stop after the call is built")
        try:
            mcp_cron._call_tool_locally("cron_add", call_args)
        except RuntimeError:
            pass
        return svc.add_job.call_args.kwargs.get("channel")


def test_the_gateway_side_call_takes_no_channel_from_its_env(monkeypatch, caller):
    # The gateway runs the tool body under a caller block with no channel.
    monkeypatch.setenv("KIROCREW_CHANNEL_ID", OTHER_CHAT_CHANNEL)
    caller("dashboard:chat-b")
    assert _added_channel({"name": "ops", "message": "check", "every": 300}) is None


def test_a_local_per_chat_call_keeps_its_env_default(monkeypatch):
    monkeypatch.setenv("KIROCREW_CHANNEL_ID", CALLER_CHANNEL)
    set_current_caller(None)
    assert _added_channel({"name": "ops", "message": "check", "every": 300}) == CALLER_CHANNEL
