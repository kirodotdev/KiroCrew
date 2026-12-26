"""A reply posted as new Slack messages shows its table as a table.

mrkdwn ``text`` has no table, so ``render_for_slack`` writes one as a bold header line
and bullets. ``post_reply_text`` (``slack/no_stream_reply.py``) posts a reply that holds
a table as ``markdown`` blocks, which Slack draws, and the senders that post a whole
reply with no stream use it. The mirrored reply's cases (no table, a secret-named
column, a refused block) are in ``test_slack_mirror_full_reply.py`` and the backfill's
in ``test_chat_backfill.py``; these drive the gateway's senders. A captioned cron post
keeps the bullets on purpose.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from cron_gateway_integration_helpers import _make_gw_for_llm, _make_llm_job
from slack_gateway_coverage_helpers import _loop, _slack_nudge_orchestrator
from slack_handler_helpers import hide_slack_timing_footer
from test_subagent_options_slack import _inject, _slack_gateway

import kiro_crew.slack.gateway as gw

_TABLE = "| Region | Zone |\n|---|---|\n| eu-west-1 | a |"
_TABLE_REPLY = f"Here is the list.\n\n{_TABLE}\n\nThat is all."
_TABLE_AS_BULLETS = "*Region | Zone*\n• *eu-west-1:* a"


def _slack() -> MagicMock:
    slack = MagicMock()
    slack.post_message = AsyncMock(return_value="m-ts")
    slack.post_blocks = AsyncMock(return_value="b-ts")
    slack.open_dm = AsyncMock(return_value="D1")
    return slack


def _markdown_posts(slack: MagicMock) -> list[tuple[Any, ...]]:
    """``(channel, text, thread_ts)`` of each post that carried one ``markdown`` block."""
    return [
        (c.args[0], c.args[1][0]["text"], c.args[3])
        for c in slack.post_blocks.await_args_list
        if [b.get("type") for b in c.args[1]] == ["markdown"]
    ]


def _texts(slack: MagicMock) -> list[str]:
    return [c.args[1] for c in slack.post_message.await_args_list]


@pytest.mark.asyncio
async def test_a_cron_follow_up_response_with_a_table_is_a_markdown_block() -> None:
    orch = gw.GatewayOrchestrator.__new__(gw.GatewayOrchestrator)
    orch.sessions = MagicMock()
    orch.sessions.get_channel = MagicMock(return_value="C1")
    orch.sessions.get_thread = MagicMock(return_value="111.222")
    orch.slack = _slack()
    orch._owner_id = "U1"
    orch._deliver_cron_to_channel = AsyncMock(return_value=False)
    orch._cron_origin_key = MagicMock(return_value="cron:job1")

    assert await orch._deliver_cron_response("cron:job1", _TABLE_REPLY) is True

    assert _markdown_posts(orch.slack) == [("C1", _TABLE_REPLY, "111.222")]
    assert _texts(orch.slack) == []


@pytest.mark.asyncio
async def test_an_auto_nudge_reply_with_a_table_is_a_markdown_block(monkeypatch) -> None:
    monkeypatch.setattr(gw, "run_in_embed_pool", AsyncMock(return_value=("MSG", None)))
    monkeypatch.setattr(gw, "stream_and_collect", AsyncMock(return_value=_TABLE_REPLY))
    orch = _slack_nudge_orchestrator()
    orch.slack = _slack()

    await orch._fire_slack_nudge(_loop(), None)

    assert _markdown_posts(orch.slack) == [("C123", _TABLE_REPLY, "111.222")]
    assert not any("•" in text for text in _texts(orch.slack))


@pytest.mark.asyncio
async def test_a_sub_agent_parent_reply_with_a_table_is_a_markdown_block(
    monkeypatch, tmp_path
) -> None:
    hide_slack_timing_footer(monkeypatch, tmp_path)
    gateway = _slack_gateway(_TABLE_REPLY)

    await _inject(gateway)

    posts = [kw for name, kw in gateway.slack.actions if name in ("post", "blocks")]
    assert [(p["channel"], p["blocks"], p["thread_ts"]) for p in posts if "blocks" in p] == [
        ("C1", [{"type": "markdown", "text": _TABLE_REPLY}], "thread1")
    ]
    assert [p["text"] for p in posts if "blocks" not in p] == []


@pytest.fixture
def _isolated_cron(_floor_monkeypatch, tmp_path):
    _floor_monkeypatch.setattr("kiro_crew.cron._DEFAULT_DIR", tmp_path)
    _floor_monkeypatch.setattr("kiro_crew.mcp_cron.config_dir", lambda: tmp_path)
    _floor_monkeypatch.delenv("KIROCREW_CHANNEL_ID", raising=False)


@pytest.mark.asyncio
@pytest.mark.usefixtures("_isolated_cron")
async def test_a_captioned_cron_reminder_keeps_the_table_as_bullets() -> None:
    # The caption is mrkdwn and leads the post, so the reminder stays text.
    orch = _make_gw_for_llm()
    orch.slack = _slack()
    orch._deliver_cron_to_channel = AsyncMock(return_value=False)
    job = _make_llm_job(name="regions", message=_TABLE, notify_only=True, channel="C1")

    await gw.GatewayOrchestrator._deliver_cron_reminder(orch, job)

    assert _texts(orch.slack) == [f"⏰ *Reminder: regions*\n\n{_TABLE_AS_BULLETS}"]
    orch.slack.post_blocks.assert_not_awaited()
