"""The Slack server's private line (``kirocrew_channel_slack.private_line``) over HTTP.

The server is the real one (``create_server``) on loopback, with the fake Slack
(``scripts/channel_slack/fake_slack.py``) as its Slack; the caller is the host's own
client (``McpHttpClient``) with each of the three keys.
"""

from __future__ import annotations

import json
import sys
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from kiro_crew.channel_host import message_gate
from kiro_crew.channel_host.mcp_http import ChannelServerError, McpHttpClient
from kiro_crew.channel_host.private_line import without_lines
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until
from kirocrew_channel_slack import private_line
from kirocrew_channel_slack.server import create_server
from kirocrew_channel_slack.socket_feed import SocketFeed

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "channel_slack"))
from fake_slack import BOT_USER, FakeSlack, serve  # noqa: E402

pytestmark = pytest.mark.xdist_group("slack_private_line_server")

#: One-time links come in any form, so nothing may tell the line by what it looks like.
TOKEN = "0b9f2f0e-5a0e-4d0b-9a55-3f1f0f6c7f11"
LINE = f"open this first: https://crew.example/start/{TOKEN}"


@dataclass
class Running:
    fake: FakeSlack
    url: str


def _serve(mcp: Any) -> tuple[Any, threading.Thread, str]:
    import uvicorn

    app = mcp.streamable_http_app(host="127.0.0.1")
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    wait_until(lambda: server.started, describe=lambda: "server did not start")
    port = server.servers[0].sockets[0].getsockname()[1]
    return server, thread, f"http://127.0.0.1:{port}/mcp"


def _stop(server: Any, thread: threading.Thread, monkeypatch: pytest.MonkeyPatch) -> None:
    from sse_starlette.sse import AppStatus

    monkeypatch.setattr(AppStatus, "should_exit", True)
    server.should_exit = True
    thread.join(FALLBACK_TIMEOUT_SECS)


def _env(tmp_path: Path, fake: FakeSlack) -> dict[str, str]:
    return {
        "SLACK_API_BASE": fake.base + "/api/",
        "SLACK_BOT_TOKEN": "xoxb-fake",
        "SLACK_BOT_USER_ID": BOT_USER,
        "CHANNEL_STATE_DIR": str(tmp_path / "state"),
        "CHANNEL_ACTION_KEYS": json.dumps({"act": "momo"}),
        "CHANNEL_EVENT_KEYS": json.dumps({"ev": "momo"}),
        "CHANNEL_UI_KEYS": json.dumps({"ui": "crew-api"}),
        "CHANNEL_ALLOW_SENDERS": json.dumps({"momo": ["alice"]}),
    }


@pytest.fixture
def slack(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Running]:
    fake = FakeSlack("xoxb-fake")
    # A short hold on the fake's stand-in for Socket Mode, so the server stops at once.
    monkeypatch.setattr(fake, "poll", lambda offset, timeout: FakeSlack.poll(fake, offset, 0.2))
    srv = serve(fake)
    server, thread, url = _serve(create_server(_env(tmp_path, fake)))
    try:
        yield Running(fake, url)
    finally:
        _stop(server, thread, monkeypatch)
        srv.shutdown()
        srv.server_close()


async def _tools(url: str, key: str) -> set[str]:
    async with McpHttpClient(url, key) as client:
        listed = await client.request("tools/list", {}, FALLBACK_TIMEOUT_SECS)
    return {t["name"] for t in listed.get("tools", [])}


async def _call(url: str, key: str, **args: str) -> dict[str, Any]:
    async with McpHttpClient(url, key) as client:
        return await client.call_tool(private_line.TOOL, args, timeout=FALLBACK_TIMEOUT_SECS)


def _line(message: dict[str, Any]) -> str:
    """What the person reads in *message*: its one block."""
    (block,) = message["blocks"]
    assert block["block_id"] == private_line.MARK
    return str(block["text"]["text"])


def test_the_host_calls_this_tool() -> None:
    assert message_gate.LINE_TOOL == private_line.TOOL


def test_the_rust_server_writes_the_same_message() -> None:
    server = Path(__file__).parents[2] / "channel-servers/slack-rs/src/server.rs"
    code = server.read_text("utf-8")
    assert f'const PRIVATE_LINE: &str = "{private_line.MARK}";' in code
    assert f'const STAND_IN: &str = "{private_line.STAND_IN}";' in code


@pytest.mark.asyncio
async def test_in_a_channel_only_the_named_person_sees_the_whole_line(slack: Running) -> None:
    await _call(slack.url, "ui", conversation="C1", user="alice", text=LINE)
    assert slack.fake.ephemeral == [{"channel": "C1", "user": "alice", "text": LINE}]
    assert slack.fake.messages == []


@pytest.mark.asyncio
async def test_in_a_direct_message_it_is_a_plain_message(slack: Running) -> None:
    await _call(slack.url, "ui", conversation="D1", text=LINE)
    (posted,) = slack.fake.messages
    assert (posted["channel"], _line(posted)) == ("D1", LINE)
    # What a notification, a search and an event row show.
    assert posted["text"] == private_line.STAND_IN
    assert slack.fake.ephemeral == []


@pytest.mark.asyncio
async def test_the_line_goes_into_the_thread_it_is_given(slack: Running) -> None:
    await _call(slack.url, "ui", conversation="C1", user="alice", text=LINE, thread_id="1.5")
    await _call(slack.url, "ui", conversation="D1", text=LINE, thread_id="2.5")
    assert [line["thread_ts"] for line in slack.fake.ephemeral] == ["1.5"]
    assert [m["thread_ts"] for m in slack.fake.messages] == ["2.5"]


@pytest.mark.asyncio
async def test_the_bot_cannot_read_the_line_back_out_of_a_direct_message(slack: Running) -> None:
    """The line stays in the history there. A person's own message reads as they wrote it."""
    root = slack.fake.post("D1", "alice", LINE)["ts"]
    await _call(slack.url, "ui", conversation="D1", text=LINE)
    await _call(slack.url, "ui", conversation="D1", text=LINE, thread_id=root)
    async with McpHttpClient(slack.url, "ev") as client:
        await client.call_tool("set_posting", {"allowed": True}, timeout=FALLBACK_TIMEOUT_SECS)
    async with McpHttpClient(slack.url, "act") as client:
        for tool, args in (
            ("read_history", {"conversation": "D1"}),
            ("read_thread", {"conversation": "D1", "thread_id": root}),
            ("search", {"query": "private message"}),
        ):
            got = await client.call_tool(tool, args, timeout=FALLBACK_TIMEOUT_SECS)
            own = [m for m in got["messages"] if m["user"] == BOT_USER]
            assert own
            # ``posted_blocks`` is the fake's own record; Slack answers no such key.
            assert [(m["text"], m["blocks"]) for m in own] == [(private_line.STAND_IN, [])] * len(
                own
            )
            theirs = [m["text"] for m in got["messages"] if m["user"] == "alice"]
            assert theirs == ([] if tool == "search" else [LINE])


@pytest.mark.asyncio
async def test_the_bot_cannot_edit_the_line(slack: Running) -> None:  # noqa: F811
    """Slack lets the app edit it, since the app posted it. The Bot's own posts stay editable."""
    root = slack.fake.post("D1", "alice", "hi")["ts"]
    await _call(slack.url, "ui", conversation="D1", text=LINE)
    await _call(slack.url, "ui", conversation="D1", text=LINE, thread_id=root)
    lines = slack.fake.messages[1:]
    async with McpHttpClient(slack.url, "ev") as client:
        await client.call_tool("set_posting", {"allowed": True}, timeout=FALLBACK_TIMEOUT_SECS)
    async with McpHttpClient(slack.url, "act") as client:

        async def use(tool: str, **args: str) -> dict[str, Any]:
            return await client.call_tool(
                tool, {"conversation": "D1", **args}, timeout=FALLBACK_TIMEOUT_SECS
            )

        for message in lines:
            with pytest.raises(ChannelServerError, match="Kiro Crew wrote that message"):
                await use("update_message", message_id=message["ts"], text="press this instead")
        # A reply of its own under the line, and a post that names the mark.
        for own in (
            await use("reply_in_thread", thread_id=lines[0]["ts"], text="one"),
            await use("send_message", text=f"two {private_line.MARK}"),
        ):
            await use("update_message", message_id=own["message_id"], text="edited")
    assert [_line(m) for m in lines] == [LINE, LINE]
    assert [m["text"] for m in slack.fake.messages[3:]] == ["edited", "edited"]


@pytest.mark.asyncio
@pytest.mark.parametrize("shown", [[], ["1.0"]], ids=["nothing", "the thread's first message"])
async def test_an_edit_of_a_message_slack_does_not_show_is_refused(shown: list[str]) -> None:
    """The id is free text: one that Slack reads another way must not pass the check."""
    web_call = AsyncMock(return_value={"messages": [{"ts": ts, "text": "hi"} for ts in shown]})
    with pytest.raises(ToolError, match="shows no message with that message_id"):
        await private_line.check_edit(web_call, "D1", "1.00")
    await private_line.check_edit(web_call, "C1", "1.00")  # no history there holds a line
    web_call.assert_awaited_once()


#: The line's block, as Slack gives it back.
MARKED = {"type": "section", "block_id": private_line.MARK, "text": {"text": LINE}}


def test_the_servers_journal_has_no_line_in_it(tmp_path: Path) -> None:
    """Slack sends the app's own post back as an event, and a Bot's shell can read the file."""
    journal = tmp_path / "journal.jsonl"
    feed = SocketFeed("xapp-stand-in", MagicMock(), BOT_USER, journal, 0)
    event = {"type": "message", "channel": "D1", "channel_type": "im", "user": BOT_USER}
    event |= {"ts": "1.0", "text": private_line.STAND_IN, "blocks": [MARKED]}
    feed.take_envelope("events_api", {"event": event}, "socket")
    (row,) = journal.read_text("utf-8").splitlines()
    assert private_line.STAND_IN in row and TOKEN not in row


def test_a_message_that_carries_the_line_loses_only_the_line() -> None:
    line = {"user": BOT_USER, "text": private_line.STAND_IN, "blocks": [MARKED]}
    quote = {"text": private_line.STAND_IN, "message_blocks": [{"message": line}]}
    other = {"type": "section", "block_id": "b1", "text": {"text": private_line.MARK}}
    about = {"title": "A review", "text": f"renames {private_line.MARK}", "blocks": [other]}
    said = {
        # A person who writes the mark hides nothing of what they said.
        "message": {"text": private_line.MARK, "blocks": [other], "attachments": [quote, about]},
        # A reply a person also sent to the channel carries its thread's first message.
        "root": line,
    }
    assert without_lines([said]) == [
        {
            "message": {"text": private_line.MARK, "blocks": [other], "attachments": [about]},
            "root": {**line, "blocks": []},
        }
    ]


@pytest.mark.asyncio
async def test_a_line_in_a_channel_that_names_nobody_is_refused(slack: Running) -> None:
    with pytest.raises(ChannelServerError, match="must name the person"):
        await _call(slack.url, "ui", conversation="C1", text=LINE)
    assert slack.fake.messages == [] and slack.fake.ephemeral == []


@pytest.mark.asyncio
async def test_no_bot_sees_the_tool_or_can_call_it(slack: Running) -> None:
    # The UI key sees it alone: no model tool, no harness tool.
    assert await _tools(slack.url, "ui") == {private_line.TOOL}
    for key in ("act", "ev"):
        assert private_line.TOOL not in await _tools(slack.url, key)
        with pytest.raises(ChannelServerError):
            await _call(slack.url, key, conversation="C1", user="alice", text=LINE)
    assert slack.fake.messages == [] and slack.fake.ephemeral == []
