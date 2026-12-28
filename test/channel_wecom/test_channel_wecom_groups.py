"""The WeCom server in groups: only listed groups and listed senders, under the caps,
each group's session posting and reading in its own group and folder alone.

The real server against the fake WeCom on loopback. A group's session is the facade
that names its group in ``ONLY_HEADER``; the Bot's own chat names none.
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

from kiro_crew.channel_host.group_keys import group_key
from kiro_crew.channel_host.group_sessions import group_folder
from kiro_crew.testing.wait import default_timeout
from kirocrew_channel_wecom import limits as group_limits
from kirocrew_channel_wecom import server as wecom_server

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fake_wecom import BOT_ID, SECRET, FakeWeCom, encrypt_media, text_body  # noqa: E402
from wecom_events import poll  # noqa: E402

#: Each group's own key, as the host derives it for the entry's owning Bot, Momo.
KEY_A = group_key("act", "wecom-momo", "momo", "wrA", "Momo")
KEY_B = group_key("act", "wecom-momo", "momo", "wrB", "Momo")
BOT_CHAT = SimpleNamespace(headers={"authorization": "Bearer act"})
GROUP_A = SimpleNamespace(headers={"authorization": f"Bearer {KEY_A}"})
HARNESS = SimpleNamespace(headers={"authorization": "Bearer ev"})


def _env(tmp: Path, url: str, senders: tuple[str, ...] = ("alice", "bob")) -> dict[str, str]:
    return {
        "WECOM_BOT_ID": BOT_ID,
        "WECOM_BOT_SECRET": SECRET,
        "WECOM_WS_URL": url,
        "CHANNEL_ACTION_KEYS": json.dumps({"act": "momo"}),
        "CHANNEL_EVENT_KEYS": json.dumps({"ev": "momo"}),
        "CHANNEL_ALLOW_SENDERS": json.dumps({"momo": list(senders)}),
        "CHANNEL_GROUP_LISTS": json.dumps({"momo": ["wrA", "wrB"]}),
        "CHANNEL_GROUP_KEYS": json.dumps({KEY_A: ["momo", "wrA"], KEY_B: ["momo", "wrB"]}),
        "CHANNEL_GROUP_ROOT": str(tmp / "groups"),
        "CHANNEL_STATE_DIR": str(tmp / "state"),
        "CHANNEL_WORK_DIRS": json.dumps({"momo": str(tmp / "work")}),
    }


def _group(msgid: str, group: str, user: str = "alice", **over: Any) -> dict[str, Any]:
    return text_body(msgid, "hi", user=user, chattype="group", chatid=group, **over)


async def _tool(mcp: Any, name: str, ctx: Any, **args: Any) -> Any:
    return await mcp._tool_manager.get_tool(name).fn(ctx, **args)


def _run(tmp: Path, body: Any, senders: tuple[str, ...] = ("alice", "bob")) -> None:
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


async def _queued(mcp: Any, last: str) -> list[str]:
    """Message ids queued, read once *last* is there (each callback is handled in order)."""
    for _ in range(200):
        ids = [e["data"]["message_id"] for e in (await poll(mcp, HARNESS, "0"))["events"]]
        if last in ids:
            return ids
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
        assert await _queued(mcp, "m4") == ["m4"]
        [event] = (await poll(mcp, HARNESS, "0"))["events"]
        assert event["data"]["conversation_id"] == "wrA"
        # An unlisted group's id is logged once, so an owner can list it; no text.
        assert [f for e, f in logged if e == "dropped_unlisted_group"] == [{"group": "wrZ"}]

    _run(tmp_path, body)


def test_star_hears_anyone_in_a_listed_group_and_nobody_else(tmp_path: Path) -> None:
    async def body(fake: FakeWeCom, mcp: Any) -> None:
        await fake.callback(_group("z1", "wrZ", user="mallory"))
        await fake.callback(text_body("d1", "hi", user="mallory"))
        await fake.callback(_group("a1", "wrA", user="mallory"))
        await fake.callback(text_body("d2", "hi"))
        # Anyone in listed group wrA; not in unlisted wrZ, not in a one-to-one chat.
        assert sorted(await _queued(mcp, "d2")) == ["a1", "d2"]

    _run(tmp_path, body, senders=("*", "alice"))


def test_a_sender_past_a_cap_is_dropped_with_one_log_line(
    tmp_path: Path, logged: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(group_limits, "PER_MINUTE", 2)

    async def body(fake: FakeWeCom, mcp: Any) -> None:
        for n in range(4):
            await fake.callback(_group(f"a{n}", "wrA"))
        await fake.callback(_group("b0", "wrB", user="bob"))
        # Each chat in its own order: the two groups may interleave.
        assert sorted(await _queued(mcp, "b0")) == ["a0", "a1", "b0"]
        hits = [f for e, f in logged if e == "dropped_group_limit"]
        assert hits == [{"user": "alice", "limit": group_limits.SENDER_MINUTE}]
        assert not fake.sent("aibot_send_msg")  # the Bot stays silent

    _run(tmp_path, body)


def test_a_group_s_session_posts_in_its_own_group_alone(tmp_path: Path) -> None:
    async def body(fake: FakeWeCom, mcp: Any) -> None:
        await _tool(mcp, "send_message", GROUP_A, conversation="wrA", text="hello")
        [push] = fake.sent("aibot_send_msg")
        assert (push["body"]["chatid"], push["body"]["chat_type"]) == ("wrA", 2)
        for ctx, conversation in ((GROUP_A, "wrB"), (GROUP_A, "u:alice"), (BOT_CHAT, "wrA")):
            with pytest.raises(ToolError):
                await _tool(mcp, "send_message", ctx, conversation=conversation, text="x")
        assert len(fake.sent("aibot_send_msg")) == 1

    _run(tmp_path, body)


def test_the_scope_is_the_key_s_never_a_header(tmp_path: Path) -> None:
    async def body(fake: FakeWeCom, mcp: Any) -> None:
        # The Bot's own key naming a group in the old scope header stays one-to-one only.
        forged = SimpleNamespace(
            headers={"authorization": "Bearer act", "x-bot-messaging-only": "wrA"}
        )
        with pytest.raises(ToolError, match="one-to-one"):
            await _tool(mcp, "send_message", forged, conversation="wrA", text="x")
        # Group A's key naming group B, in the argument or the header, reaches A alone.
        a_says_b = SimpleNamespace(
            headers={"authorization": f"Bearer {KEY_A}", "x-bot-messaging-only": "wrB"}
        )
        with pytest.raises(ToolError, match="wrA"):
            await _tool(mcp, "send_message", a_says_b, conversation="wrB", text="x")
        assert not fake.sent("aibot_send_msg")
        # A key the host derived for the entry's former Bot is no key here.
        old = group_key("act", "wecom-momo", "momo", "wrA", "Nova")
        with pytest.raises(ToolError, match="not allowed"):
            await _tool(
                mcp,
                "send_message",
                SimpleNamespace(headers={"authorization": f"Bearer {old}"}),
                conversation="wrA",
                text="x",
            )
        # A group key is no harness key: it cannot turn posting on or off.
        with pytest.raises(ToolError, match="Kiro Crew"):
            await _tool(mcp, "set_posting", GROUP_A, allowed=False)
        # Nor an events key: it reads no message.
        with pytest.raises(Exception):  # noqa: B017, PT011 -- the events refusal
            await poll(mcp, GROUP_A, "0")

    _run(tmp_path, body)


def test_a_group_s_files_stay_in_its_own_folder(tmp_path: Path) -> None:
    async def body(fake: FakeWeCom, mcp: Any) -> None:
        blob, key = encrypt_media(b"%PDF a")
        fake.media["f1"] = blob
        file = {"url": fake.media_url("f1"), "aeskey": key, "filename": "a.pdf"}
        await fake.callback(_group("f1", "wrA", msgtype="file", file=file))
        await fake.callback(text_body("d1", "hi"))
        await _queued(mcp, "d1")
        fid = wecom_server.file_id("f1", 0)
        # The Bot's own chat cannot read a group's file; the group's session can,
        # into the group's own folder.
        with pytest.raises(ToolError, match="no longer here"):
            await _tool(mcp, "download_file", BOT_CHAT, file_id=fid)
        with pytest.raises(ToolError, match="no longer here"):
            await _tool(mcp, "download_file", GROUP_A, file_id=fid, conversation="wrB")
        # Named as the scoped facade passes it: the group's own conversation.
        got = await _tool(mcp, "download_file", GROUP_A, file_id=fid, conversation="wrA")
        folder = group_folder(tmp_path / "groups", "momo", "wrA")
        assert Path(got["path"]).resolve().is_relative_to(folder.resolve())
        (tmp_path / "work").mkdir(exist_ok=True)
        (tmp_path / "work" / "bot.txt").write_text("the Bot's own")
        with pytest.raises(ToolError, match="own folder"):
            await _tool(
                mcp, "upload_file", GROUP_A, conversation="wrA", path=str(tmp_path / "work/bot.txt")
            )

    _run(tmp_path, body)
