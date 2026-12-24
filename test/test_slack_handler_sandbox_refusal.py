"""Slack handler tests: a turn the host's sandbox refuses names the host's fix."""

from __future__ import annotations

import pytest
from slack_handler_helpers import _clean_approval_state  # noqa: F401
from slack_handler_helpers import FakeSessionManager, _visible_texts

from conftest import MockSlackClient
from kiro_crew.acp.transport_errors import AcpSandboxInitFailed
from kiro_crew.dashboard.host_sandbox_refusal import CHANNEL_APPARMOR_TEXT, CHANNEL_INIT_FAILED_TEXT
from kiro_crew.sandbox import REMEDY_APPARMOR_USERNS, SandboxUnavailableError
from kiro_crew.slack.handler import handle_message


class _RefusedSessions(FakeSessionManager):
    async def get_or_create(self, key, agent=None, channel_id=None, start_priority=None):
        raise SandboxUnavailableError(
            "Sandbox backend unavailable. Probe detail: errno 1 (EPERM).",
            kind="no_backend",
            detail="unshare failed",
            remedy=REMEDY_APPARMOR_USERNS,
        )


class _InitFailedSessions(FakeSessionManager):
    async def get_or_create(self, key, agent=None, channel_id=None, start_priority=None):
        raise AcpSandboxInitFailed(layer="kirocrew", detail="setgroups: EPERM", corroborated=True)


@pytest.mark.asyncio
async def test_a_refused_turn_replies_with_the_hosts_fix_not_a_retry(monkeypatch) -> None:
    monkeypatch.setattr("kiro_crew.sandbox.is_docker_container", lambda: False)
    slack = MockSlackClient()

    await handle_message(slack, _RefusedSessions(), "C1", "hello", None, "msg1", "U1")

    texts = " ".join(_visible_texts(slack))
    assert f"❌ {CHANNEL_APPARMOR_TEXT}" in texts, slack.actions
    assert "Please try again" not in texts, slack.actions
    assert "EPERM" not in texts, slack.actions


@pytest.mark.asyncio
async def test_a_sandbox_init_failure_replies_with_fixed_text_and_logs_its_detail(caplog) -> None:
    slack = MockSlackClient()

    await handle_message(slack, _InitFailedSessions(), "C1", "hello", None, "msg1", "U1")

    texts = " ".join(_visible_texts(slack))
    assert f"❌ {CHANNEL_INIT_FAILED_TEXT}" in texts, slack.actions
    assert "setgroups" not in texts, slack.actions
    assert "setgroups: EPERM" in caplog.text
