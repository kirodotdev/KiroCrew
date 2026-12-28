"""A Slack channel's own ``show_thinking`` wins over ``slack.show_thinking``.

``slack.channels.<id>.show_thinking`` set to ``true`` or ``false`` decides whether
that channel's turns post the model's thinking; unset, or not a boolean, follows
the global ``slack.show_thinking``. Each Slack path that starts a turn reads it: the
transport dispatch (``_route_message``), its queued drain (``_dispatch_queued``)
and the native ``handle_message``. The value comes from a real ``config.json`` in
a fresh data home, read through ``KiroCrewConfig.load()`` as the gateway does.
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from slack_handler_helpers import FakeProvider, FakeSessionManager

from conftest import MockSlackClient
from kiro_crew.config.loader import KiroCrewConfig, MessagingConfig
from kiro_crew.providers.base import LLMEvent
from kiro_crew.slack import handler as slack_handler
from kiro_crew.slack.events import SeenCache, _dispatch_queued, _route_message
from kiro_crew.slack.handler import _THINKING_PLACEHOLDER, handle_message

# (global slack.show_thinking, slack.channels, channel the message is in, shown?)
CASES = [
    pytest.param(False, {"C1": {"show_thinking": True}}, "C1", True, id="channel-on-global-off"),
    pytest.param(False, {"C1": {"show_thinking": True}}, "C2", False, id="other-channel-global"),
    pytest.param(True, {"C1": {"show_thinking": False}}, "C1", False, id="channel-off-global-on"),
    pytest.param(True, {"C1": {"show_thinking": False}}, "C2", True, id="other-channel-on"),
    pytest.param(True, {"C1": {"activation": "mention"}}, "C1", True, id="unset-follows-global"),
    pytest.param(False, {"C1": {"show_thinking": "yes"}}, "C1", False, id="non-bool-is-unset"),
]


@pytest.fixture
def configure(tmp_path, monkeypatch):
    def write(global_on: bool, channels: dict) -> None:
        home = tmp_path / "crew"
        home.mkdir()
        monkeypatch.setattr(slack_handler, "_orch_cfg", None)
        monkeypatch.setenv("KIROCREW_HOME", str(home))
        document = {"slack": {"show_thinking": global_on, "channels": channels}}
        (home / "config.json").write_text(json.dumps(document), encoding="utf-8")

    return write


def _orch() -> MagicMock:
    orch = MagicMock()
    orch._cfg = KiroCrewConfig(messaging=MessagingConfig(use_transport=True))
    orch.channel_history = MagicMock()
    orch.slack = MagicMock()
    orch.sessions = AsyncMock()
    orch.sessions.enqueue = MagicMock(return_value=False)
    orch.sessions.is_busy = MagicMock(return_value=False)
    orch.sessions.is_cancelled = MagicMock(return_value=False)
    orch.sessions.dequeue = MagicMock(return_value=None)
    orch.sessions.clear_queue = MagicMock()
    orch.ctx_builder = orch.cron_svc = orch.conv_log = orch.consolidator = None
    orch.subagent_mgr = orch.task_runner = None
    orch._handler_tasks = set()
    orch._session_tasks = {}
    orch._pending_queue = {}
    return orch


@pytest.mark.asyncio
@pytest.mark.parametrize(("global_on", "channels", "channel", "shown"), CASES)
async def test_a_message_dispatched_to_the_transport_uses_its_channels_value(
    configure, global_on, channels, channel, shown
):
    configure(global_on, channels)
    orch = _orch()
    event = {"user": "U1", "channel": channel, "text": "hi", "ts": "9.0", "team": "TTEST"}
    with (
        patch("kiro_crew.slack.events.handle_message_transport", new_callable=AsyncMock) as tr,
        patch("kiro_crew.slack.events.is_allowed_user", return_value=True),
    ):
        await _route_message(orch, event, SeenCache(), is_mention=True)
        await asyncio.gather(*list(orch._handler_tasks), return_exceptions=True)
    tr.assert_awaited_once()
    assert tr.await_args.kwargs.get("show_thinking") is shown


@pytest.mark.asyncio
@pytest.mark.parametrize(("global_on", "channels", "channel", "shown"), CASES)
async def test_a_queued_message_drained_to_the_transport_uses_its_channels_value(
    configure, global_on, channels, channel, shown
):
    configure(global_on, channels)
    queued = {"channel": channel, "thread_ts": "9.0", "sender_id": "U1"}
    with patch("kiro_crew.slack.events.handle_message_transport", new_callable=AsyncMock) as tr:
        await _dispatch_queued(_orch(), "9.0", "9.0", "follow up", queued)
    tr.assert_awaited_once()
    assert tr.await_args.kwargs.get("show_thinking") is shown


@pytest.mark.asyncio
@pytest.mark.parametrize(("global_on", "channels", "channel", "shown"), CASES)
async def test_a_native_turn_posts_thinking_only_where_its_channel_shows_it(
    configure, global_on, channels, channel, shown
):
    configure(global_on, channels)
    slack = MockSlackClient()
    provider = FakeProvider(
        [
            LLMEvent(kind="thinking_chunk", text="Let me reason about this first."),
            LLMEvent(kind="text_chunk", text="The answer is 42"),
        ]
    )
    await handle_message(slack, FakeSessionManager(provider), channel, "q?", None, "msg1", "U1")
    placeholders = [
        a for a in slack.actions if a[0] == "post" and a[1]["text"] == _THINKING_PLACEHOLDER
    ]
    assert len(placeholders) == (1 if shown else 0)
