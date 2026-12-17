"""The Slack channel server posts a bot's text as a Block Kit ``markdown`` block.

Each test runs the real server's tools against the fake Slack on loopback
(``scripts/channel_slack/fake_slack.py``) and reads back what the fake stored.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import anyio
import pytest

from kirocrew_channel_slack import markdown as slack_md
from kirocrew_channel_slack.server import create_server

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "channel_slack"))
from fake_slack import FakeSlack, serve  # noqa: E402

TABLE = "## Moves\n\n| Team | Day |\n| ---- | --- |\n| Design | Monday |"


@pytest.fixture
def slack() -> Iterator[tuple[FakeSlack, Any]]:
    fake = FakeSlack("xoxb-fake")
    srv = serve(fake)
    mcp = create_server(
        {
            "SLACK_API_BASE": fake.base + "/api/",
            "SLACK_BOT_TOKEN": "xoxb-fake",
            "CHANNEL_ACTION_KEYS": json.dumps({"act": "momo"}),
        }
    )
    try:
        yield fake, mcp
    finally:
        srv.shutdown()
        srv.server_close()


def _call(mcp: Any, tool: str, **args: Any) -> dict[str, Any]:
    ctx = SimpleNamespace(headers={"authorization": "Bearer act"})
    fn = mcp._tool_manager.get_tool(tool).fn
    return anyio.run(lambda: fn(ctx, **args))


def _posted(fake: FakeSlack) -> list[dict[str, Any]]:
    return [m for m in fake.messages if m["user"] == "UBOT"]


def test_a_table_is_posted_as_a_markdown_block_with_the_text_as_fallback(slack) -> None:
    fake, mcp = slack
    _call(mcp, "send_message", conversation="C1", text=TABLE)
    _call(mcp, "reply_in_thread", conversation="C1", thread_id="1.0", text=TABLE)
    top, reply = _posted(fake)
    for m in (top, reply):
        assert m["blocks"] == [{"type": "markdown", "text": TABLE}]
        assert m["text"] == TABLE
    assert reply["thread_ts"] == "1.0"


def test_format_mrkdwn_posts_classic_text_with_no_blocks(slack) -> None:
    fake, mcp = slack
    _call(mcp, "send_message", conversation="C1", text="*bold*", format="mrkdwn")
    assert _posted(fake)[0]["blocks"] is None
    assert _posted(fake)[0]["text"] == "*bold*"


def test_an_unknown_format_is_refused(slack) -> None:
    fake, mcp = slack
    with pytest.raises(Exception, match="format must be one of"):
        _call(mcp, "send_message", conversation="C1", text="x", format="html")
    assert _posted(fake) == []


def test_a_text_past_the_block_cap_is_posted_as_several_messages(slack) -> None:
    fake, mcp = slack
    line = "x" * 99 + "\n"
    text = line * 250  # 25,000 characters
    out = _call(mcp, "reply_in_thread", conversation="C1", thread_id="1.0", text=text)
    posted = _posted(fake)
    assert len(posted) == 3 and out["message_ids"] == [m["ts"] for m in posted]
    assert out["message_id"] == posted[0]["ts"]
    assert "".join(m["blocks"][0]["text"] for m in posted) == text
    for m in posted:
        assert len(m["blocks"][0]["text"]) <= slack_md.MARKDOWN_MAX
        assert m["text"] == m["blocks"][0]["text"] and m["thread_ts"] == "1.0"


def test_mentions_and_channels_stay_and_mrkdwn_links_become_markdown(slack) -> None:
    fake, mcp = slack
    text = "<@W0177LYHHB9> see <#C123> and <https://x.example/a|the [plan]>, `<https://k|v>`"
    _call(mcp, "send_message", conversation="C1", text=text)
    assert _posted(fake)[0]["blocks"][0]["text"] == (
        "<@W0177LYHHB9> see <#C123> and [the \\[plan\\]](https://x.example/a), `<https://k|v>`"
    )


def test_an_edit_keeps_the_markdown_block_and_mrkdwn_drops_it(slack) -> None:
    fake, mcp = slack
    mid = _call(mcp, "send_message", conversation="C1", text="draft")["message_id"]
    _call(mcp, "update_message", conversation="C1", message_id=mid, text=TABLE)
    assert _posted(fake)[0]["blocks"] == [{"type": "markdown", "text": TABLE}]
    assert _posted(fake)[0]["text"] == TABLE
    _call(mcp, "update_message", conversation="C1", message_id=mid, text="*x*", format="mrkdwn")
    assert _posted(fake)[0]["blocks"] is None and _posted(fake)[0]["text"] == "*x*"


def test_an_edit_past_the_block_cap_goes_out_as_text() -> None:
    body = slack_md.update_body("y" * (slack_md.MARKDOWN_MAX + 1), "markdown")
    assert "blocks" not in body and len(body["text"]) == slack_md.MARKDOWN_MAX + 1


def test_a_block_slack_refuses_is_posted_as_its_text(
    slack, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake, mcp = slack
    real_api = fake.api

    def refuse_blocks(method: str, a: dict[str, Any]) -> dict[str, Any]:
        if a.get("blocks"):
            return {"ok": False, "error": "invalid_blocks"}
        return real_api(method, a)

    monkeypatch.setattr(fake, "api", refuse_blocks)
    _call(mcp, "send_message", conversation="C1", text=TABLE)
    assert _posted(fake)[0]["text"] == TABLE and _posted(fake)[0]["blocks"] is None
