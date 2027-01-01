"""The WeCom server in groups: the groups the Bot lists, the senders it hears there.

The real server against the fake WeCom on loopback. Group messages reach the Bot's own
chat as events, as a Slack channel's do; the Bot answers with its own tools.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import anyio
import pytest
from mcp.server.mcpserver.exceptions import ToolError

from kiro_crew.testing.wait import default_timeout
from kirocrew_channel_kit.inbox_events import LIVE_META
from kirocrew_channel_wecom import server as wecom_server

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fake_wecom import BOT_ID, SECRET, FakeWeCom, text_body  # noqa: E402
from wecom_events import poll  # noqa: E402

MODEL = SimpleNamespace(headers={"authorization": "Bearer act"})
HARNESS = SimpleNamespace(headers={"authorization": "Bearer ev"})


def _env(tmp: Path, url: str, senders: tuple[str, ...]) -> dict[str, str]:
    return {
        "WECOM_BOT_ID": BOT_ID,
        "WECOM_BOT_SECRET": SECRET,
        "WECOM_WS_URL": url,
        "CHANNEL_ACTION_KEYS": json.dumps({"act": "momo"}),
        "CHANNEL_EVENT_KEYS": json.dumps({"ev": "momo"}),
        "CHANNEL_ALLOW_SENDERS": json.dumps({"momo": list(senders)}),
        "CHANNEL_GROUP_LISTS": json.dumps({"momo": ["wrA"]}),
        "CHANNEL_STATE_DIR": str(tmp / "state"),
        "CHANNEL_WORK_DIRS": json.dumps({"momo": str(tmp / "work")}),
    }


def _group(msgid: str, group: str, user: str = "alice") -> dict[str, Any]:
    return text_body(msgid, "hi", user=user, chattype="group", chatid=group)


async def _tool(mcp: Any, name: str, ctx: Any, **args: Any) -> Any:
    return await mcp._tool_manager.get_tool(name).fn(ctx, **args)


def _run(tmp: Path, body: Any, senders: tuple[str, ...] = ("alice",)) -> None:
    async def main() -> None:
        fake = FakeWeCom()
        await fake.start()
        try:
            mcp = wecom_server.create_server(_env(tmp, fake.url, senders))
            async with mcp.settings.lifespan(mcp):
                await _tool(mcp, "set_posting", HARNESS, allowed=True)
                with anyio.fail_after(default_timeout()):
                    await fake.subscribed.wait()
                await body(fake, mcp)
        finally:
            await fake.stop()

    anyio.run(main)


async def _queued(mcp: Any, last: str) -> list[dict[str, Any]]:
    """The events queued, read once *last* is there."""
    for _ in range(200):
        events = (await poll(mcp, HARNESS, "0"))["events"]
        if any(e["data"]["message_id"] == last for e in events):
            return events
        await anyio.sleep(0.05)
    raise AssertionError(f"{last} never reached the inbox")


@pytest.fixture
def logged(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    lines: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(wecom_server, "log", lambda event, **f: lines.append((event, f)))
    return lines


def test_only_a_listed_group_and_a_listed_sender_get_through(tmp_path: Path, logged: list) -> None:
    async def body(fake: FakeWeCom, mcp: Any) -> None:
        await fake.callback(_group("m1", "wrZ"))
        await fake.callback(_group("m2", "wrZ"))
        await fake.callback(_group("m3", "wrA", user="mallory"))
        await fake.callback(_group("m4", "wrA"))
        [event] = await _queued(mcp, "m4")
        # The event names the sender and the group, so the Bot can answer there.
        assert (event["data"]["conversation_id"], event["data"]["user_id"]) == ("wrA", "alice")
        # Marked live as a one-to-one message is: the mark the host's Trust reads.
        [page] = (await poll(mcp, HARNESS, "0"))["events"]
        assert page.get("_meta", {}).get(LIVE_META) is True, page
        # An unlisted group's id is logged once, never its text, so an owner can list it.
        assert [f for e, f in logged if e == "dropped_unlisted_group"] == [{"group": "wrZ"}]

    _run(tmp_path, body)


def test_star_hears_anyone_in_a_listed_group_and_nobody_else(tmp_path: Path) -> None:
    async def body(fake: FakeWeCom, mcp: Any) -> None:
        await fake.callback(_group("z1", "wrZ", user="mallory"))
        await fake.callback(text_body("d1", "hi", user="mallory"))
        await fake.callback(_group("a1", "wrA", user="mallory"))
        await fake.callback(text_body("d2", "hi"))
        events = await _queued(mcp, "d2")
        # Anyone in listed group wrA; not in unlisted wrZ, not in a one-to-one chat.
        assert sorted(e["data"]["message_id"] for e in events) == ["a1", "d2"]

    _run(tmp_path, body, senders=("*", "alice"))


def test_the_bot_posts_in_a_listed_group_and_one_to_one_chats_only(tmp_path: Path) -> None:
    async def body(fake: FakeWeCom, mcp: Any) -> None:
        await fake.callback(_group("m1", "wrA"))
        await _queued(mcp, "m1")
        await _tool(mcp, "send_message", MODEL, conversation="wrA", text="hello")
        await _tool(mcp, "send_message", MODEL, conversation="u:alice", text="hi")
        sent = [(p["body"]["chatid"], p["body"]["chat_type"]) for p in fake.sent("aibot_send_msg")]
        assert sent == [("wrA", 2), ("alice", 1)]
        with pytest.raises(ToolError, match="groups the Bot lists"):
            await _tool(mcp, "send_message", MODEL, conversation="wrZ", text="x")
        assert len(fake.sent("aibot_send_msg")) == 2

    _run(tmp_path, body)


def test_a_wecom_bot_takes_only_the_groups_it_lists() -> None:
    from kiro_crew.channel_host.settings import BotSpec

    empty = BotSpec("momo", "s", ("alice",))
    listed = BotSpec("momo", "s", ("alice",), allow_conversations=("wrA",))
    assert empty.listens_in("u:alice", "wecom") and not empty.listens_in("wrA", "wecom")
    assert listed.listens_in("wrA", "wecom") and not listed.listens_in("wrB", "wecom")
    assert listed.listens_in("u:bob", "wecom")
    # Slack is unchanged: an empty list is every conversation.
    assert empty.listens_in("C1", "slack")


def test_the_host_hands_a_wecom_server_its_bot_s_group_list(tmp_path: Path) -> None:
    from dataclasses import replace

    from kiro_crew.channel_host import host, settings

    raw = {
        "command": [sys.executable, "-m", "kirocrew_channel_wecom"],
        "env": {},
        "account": "momo",
        "channel_type": "wecom",
        "bots": {"momo": {"session": "s", "allow_senders": ["alice"]}},
    }
    spec = settings.parse_server("wecom-momo", raw)
    assert spec is not None
    bot = replace(spec.bots[0], allow_conversations=("wrA", "u:bob"))
    env = host.ServerProcess(replace(spec, bots=(bot,)), tmp_path, dict)._child_env()
    # The groups alone: a one-to-one id in the list is no group.
    assert json.loads(env["CHANNEL_GROUP_LISTS"]) == {"momo": ["wrA"]}


def test_an_ai_assistant_s_or_a_wecom_channel_s_group_message_is_dropped(
    tmp_path: Path, logged: list
) -> None:
    async def body(fake: FakeWeCom, mcp: Any) -> None:
        # Both carry compat_info and a listed id in a listed group: neither is kept.
        for msgid, source in (("ai1", "ai_assistant"), ("ch1", "channel")):
            message = _group(msgid, "wrA")
            message["compat_info"] = {"source": source}
            await fake.callback(message)
        await fake.callback(_group("m1", "wrA"))
        events = await _queued(mcp, "m1")
        assert [e["data"]["message_id"] for e in events] == ["m1"]
        dropped = [f["source"] for e, f in logged if e == "dropped_compat"]
        assert sorted(dropped) == ["ai_assistant", "channel"]

    _run(tmp_path, body)


def test_the_bots_page_adds_no_star_for_wecom_and_keeps_one_written_by_hand() -> None:
    from kiro_crew import bot_channels

    def save(body: dict[str, Any], current: object = None) -> dict[str, Any]:
        request = bot_channels.parse_request("wecom", body, creating=current is None)
        return bot_channels.build_entry(
            "wecom", "momo", "momo", request, now=0.0, rev="r1", current=current
        )

    def senders(entry: dict[str, Any]) -> list[str]:
        return entry["bots"]["momo"]["allow_senders"]

    made = save({"tokens": {"bot_id": "aib-1", "secret": "s"}, "allow_senders": ["alice"]})
    # A group listed by hand in config.json: "*" there would reach everyone in it.
    listed = {**made, "bots": {"momo": {**made["bots"]["momo"], "allow_conversations": ["wrA"]}}}
    for body, current in (
        ({"tokens": {"bot_id": "aib-1", "secret": "s"}, "allow_senders": ["*"]}, None),
        ({"add_senders": ["*"]}, listed),
        ({"allow_senders": ["*", "alice"]}, listed),
    ):
        with pytest.raises(bot_channels.ChannelRequestError) as caught:
            save(body, current)
        assert caught.value.code == "invalid_allow_senders"
    # One written by hand is kept on other edits, a resent full list included, and
    # may be removed.
    starred = {**listed, "bots": {"momo": {**listed["bots"]["momo"], "allow_senders": ["*"]}}}
    assert senders(save({"add_senders": ["bob"]}, starred)) == ["*", "bob"]
    assert senders(save({"allow_senders": ["*", "bob"]}, starred)) == ["*", "bob"]
    assert senders(save({"remove_senders": ["*"], "add_senders": ["bob"]}, starred)) == ["bob"]


def test_a_kept_event_from_a_group_no_longer_listed_is_heard_by_no_one(tmp_path: Path) -> None:
    async def body(fake: FakeWeCom, mcp: Any) -> None:
        await fake.callback(_group("m1", "wrA"))
        await _queued(mcp, "m1")

    _run(tmp_path, body)
    # The group is delisted, then the server starts again on the same inbox file.
    env = {**_env(tmp_path, "ws://127.0.0.1:9", ("alice",))}
    env["CHANNEL_GROUP_LISTS"] = json.dumps({"momo": []})
    mcp = wecom_server.create_server(env)

    async def main() -> None:
        async with mcp.settings.lifespan(mcp):
            page = await poll(mcp, HARNESS, "0")
            assert page["events"] == []

    anyio.run(main)
