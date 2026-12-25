"""The WeCom server's state table, one row per case, each against the fake WeCom.

The rows are the plan's table (docs/system-specs/modules/channel-host.md, "WeCom
channel server"): what happens to a DM, a group, a stranger, an unlisted group, a
dropped connection, an expired bubble, a file in, a file out and a takeover. The
host's rows (owner, approvals, the built-in sharing a bot) are its own tests.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import anyio
import pytest
from mcp.server.mcpserver.exceptions import ToolError

from kiro_crew.testing.wait import async_wait_until, default_timeout
from kirocrew_channel_kit import files as kit_files
from kirocrew_channel_wecom import server as wecom_server
from kirocrew_channel_wecom import store as media_store

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fake_wecom import BOT_ID, SECRET, FakeWeCom, encrypt_media, text_body  # noqa: E402

MODEL = SimpleNamespace(headers={"authorization": "Bearer act"})
HARNESS = SimpleNamespace(headers={"authorization": "Bearer ev"})


class Run:
    """One server against one fake, with its tools called as the host and model do."""

    def __init__(
        self,
        fake: FakeWeCom,
        mcp: Any,
        state: Path,
        work: Path,
        mp: pytest.MonkeyPatch,
        gated: list[Path],
    ):
        self.fake, self.mcp, self.state, self.work, self.mp = fake, mcp, state, work, mp
        #: Each path the file gate was asked about.
        self.gated = gated
        self.cursor = "0"

    async def tool(self, name: str, ctx: Any = MODEL, **args: Any) -> Any:
        return await self.mcp._tool_manager.get_tool(name).fn(ctx, **args)

    async def poll(self, wait_ms: int = 0) -> list[dict[str, Any]]:
        page = await self.tool("events_poll", HARNESS, cursor=self.cursor, timeoutMs=wait_ms)
        self.cursor = page["cursor"]
        return page["events"]

    async def next_event(self) -> dict[str, Any]:
        [event] = await self.poll(wait_ms=10_000)
        return event["data"]


def _env(fake: FakeWeCom, tmp_path: Path, **over: str) -> dict[str, str]:
    env = {
        "WECOM_BOT_ID": BOT_ID,
        "WECOM_BOT_SECRET": SECRET,
        "WECOM_WS_URL": fake.url,
        "CHANNEL_ACTION_KEYS": json.dumps({"act": "momo"}),
        "CHANNEL_EVENT_KEYS": json.dumps({"ev": "momo"}),
        "CHANNEL_ALLOW_SENDERS": json.dumps({"momo": ["alice"]}),
        "CHANNEL_STATE_DIR": str(tmp_path / "state"),
        "CHANNEL_WORK_DIRS": json.dumps({"momo": str(tmp_path / "work")}),
        "CHANNEL_FILE_GATE": json.dumps({"argv": [sys.executable], "env": {}}),
    }
    env.update(over)
    return env


async def dm(run: Run) -> None:
    rid = await run.fake.callback(text_body("m1", "你好"))
    data = await run.next_event()
    assert (data["user_id"], data["conversation_id"], data["text"]) == ("alice", "u:alice", "你好")
    out = await run.tool("reply_to_message", conversation="u:alice", message_id="m1", text="hi")
    assert out["as"] == "reply"
    await async_wait_until(lambda: run.fake.sent("aibot_respond_msg"))
    [reply] = run.fake.sent("aibot_respond_msg")
    assert reply["headers"]["req_id"] == rid
    assert reply["body"]["stream"]["finish"] is True
    assert reply["body"]["stream"]["content"] == "hi"
    # A second answer to the same message is a push: one reply per req_id.
    again = await run.tool("reply_to_message", conversation="u:alice", message_id="m1", text="2")
    assert again["as"] == "push" and len(run.fake.sent("aibot_respond_msg")) == 1


async def reply_refused(run: Run) -> None:
    run.fake.refuse["aibot_respond_msg"] = 846608  # WeCom: the bubble is closed
    await run.fake.callback(text_body("m16", "hi"))
    await run.next_event()
    out = await run.tool("reply_to_message", conversation="u:alice", message_id="m16", text="ok")
    # Refused, so it went out as a push the platform confirmed.
    assert out["as"] == "push"
    [push] = run.fake.sent("aibot_send_msg")
    assert push["body"]["markdown"]["content"] == "ok"


def _status(run: Run) -> str:
    try:
        raw = (run.state / wecom_server.STATUS_FILE).read_text(encoding="utf-8")
        return str(json.loads(raw)["state"])
    except (OSError, ValueError, KeyError):
        return ""


async def secret_refused(run: Run) -> None:
    # WeCom refuses the Secret: the Bots page reads why, not "Connected".
    await async_wait_until(lambda: _status(run) == wecom_server.CREDENTIALS_REJECTED, off_loop=True)


async def group(run: Run) -> None:
    await run.fake.callback(text_body("m2", "@bot status", chattype="group", chatid="wrGRP"))
    data = await run.next_event()
    # WeCom hands an AI bot a group message only when it is @mentioned.
    assert (data["conversation_id"], data["is_mention"]) == ("wrGRP", "true")
    await run.tool("send_message", conversation="wrGRP", text="all green")
    [push] = run.fake.sent("aibot_send_msg")
    assert (push["body"]["chatid"], push["body"]["chat_type"]) == ("wrGRP", 2)


async def stranger(run: Run) -> None:
    await run.fake.callback(text_body("m3", "spam", user="mallory"))
    await run.fake.callback(text_body("m4", "mine"))
    assert (await run.next_event())["message_id"] == "m4"


async def unlisted_group(run: Run) -> None:
    await run.fake.callback(text_body("m5", "@bot hi", chattype="group", chatid="wrOTHER"))
    await run.fake.callback(text_body("m6", "@bot hi", chattype="group", chatid="wrMINE"))
    assert (await run.next_event())["conversation_id"] == "wrMINE"


async def reconnect(run: Run) -> None:
    await run.fake.drop()
    # The client backs off and subscribes again; a message after that arrives.
    await async_wait_until(lambda: run.fake.subscribes == 2)
    await run.fake.callback(text_body("m7", "back"))
    assert (await run.next_event())["message_id"] == "m7"


async def bubble_expired(run: Run) -> None:
    await run.fake.callback(text_body("m8", "slow one"))
    await run.next_event()
    # A day on: past the window WeCom takes a reply on the message's own req_id.
    later = wecom_server._now() + wecom_server.REPLY_WINDOW_S + 60
    run.mp.setattr(wecom_server, "_now", lambda: later)
    out = await run.tool("reply_to_message", conversation="u:alice", message_id="m8", text="late")
    assert out["as"] == "push"
    [push] = run.fake.sent("aibot_send_msg")
    assert (push["body"]["chatid"], push["body"]["chat_type"]) == ("alice", 1)
    assert not run.fake.sent("aibot_respond_msg")


def _file(
    run: Run, msgid: str, name: str, plain: bytes, user: str = "alice", **over: Any
) -> dict[str, Any]:
    blob, key = encrypt_media(plain)
    run.fake.media[msgid] = blob
    return text_body(
        msgid,
        "",
        user=user,
        msgtype="file",
        file={"url": run.fake.media_url(msgid), "aeskey": key, "filename": name},
        **over,
    )


async def file_in(run: Run) -> None:
    await run.fake.callback(_file(run, "m9", "report.pdf", b"%PDF report"))
    data = await run.next_event()
    [row] = json.loads(data["files"])
    # The size is the one kept: WeCom's callback names none.
    assert (row["id"], row["name"], row["size"]) == ("m9-0", "report.pdf", len(b"%PDF report"))
    # The link dies about 5 minutes on; the Bot asks later and gets the kept copy.
    run.fake.media.clear()
    got = await run.tool("download_file", file_id="m9-0")
    assert Path(got["path"]).read_bytes() == b"%PDF report"
    assert Path(got["path"]).parent == run.work / kit_files.RECEIVED
    assert run.fake.media_gets == ["m9"]


async def file_then_text(run: Run) -> None:
    # A slow download must not let the next message of the chat overtake its file.
    run.fake.media_open.clear()
    await run.fake.callback(_file(run, "m17", "doc.pdf", b"%PDF"))
    await run.fake.callback(text_body("m18", "summarize that document"))
    await async_wait_until(lambda: run.fake.media_gets == ["m17"])
    run.fake.media_open.set()
    seen: list[str] = []
    while len(seen) < 2:
        seen += [e["data"]["message_id"] for e in await run.poll(wait_ms=10_000)]
    assert seen == ["m17", "m18"]


async def file_too_big(run: Run) -> None:
    await run.fake.callback(_file(run, "m11", "big.bin", b"x" * 100))
    data = await run.next_event()
    # The message arrives; the Bot reads which file is missing and why.
    assert json.loads(data["files"]) == []
    assert "(file not fetched) big.bin:" in data["text"]
    with pytest.raises(ToolError, match="no file"):
        await run.tool("download_file", file_id="m11-0")


async def file_link_dead(run: Run) -> None:
    body = _file(run, "m12", "gone.pdf", b"%PDF")
    run.fake.media.clear()
    await run.fake.callback(body)
    data = await run.next_event()
    assert "(file not fetched) gone.pdf: media download returned HTTP 403" in data["text"]


async def file_from_stranger(run: Run) -> None:
    await run.fake.callback(_file(run, "m13", "x.pdf", b"%PDF", user="mallory"))
    await run.fake.callback(text_body("m14", "mine"))
    assert (await run.next_event())["message_id"] == "m14"
    # A stranger's file is never fetched.
    assert run.fake.media_gets == []


async def file_in_unlisted_group(run: Run) -> None:
    body = _file(run, "m19", "x.pdf", b"%PDF", chattype="group", chatid="wrOTHER")
    await run.fake.callback(body)
    await run.fake.callback(_file(run, "m20", "y.pdf", b"%PDF", chattype="group", chatid="wrMINE"))
    seen: list[dict[str, Any]] = []
    while len(seen) < 2:
        seen += [e["data"] for e in await run.poll(wait_ms=10_000)]
    # The host drops wrOTHER, which no Bot lists; its file is never fetched.
    assert run.fake.media_gets == ["m20"]
    assert [json.loads(d["files"]) != [] for d in seen] == [False, True]


async def file_expired(run: Run) -> None:
    await run.fake.callback(_file(run, "m15", "old.pdf", b"%PDF"))
    await run.next_event()
    later = media_store._now() + media_store.KEEP_S + 60
    run.mp.setattr(media_store, "_now", lambda: later)
    with pytest.raises(ToolError, match="deleted"):
        await run.tool("download_file", file_id="m15-0")


async def file_out(run: Run) -> None:
    await run.fake.callback(text_body("m10", "send it"))
    await run.next_event()
    out = await run.tool("upload_file", conversation="u:alice", path="out.txt")
    assert out["size"] == len(b"checked bytes")
    # An absolute path (the outbox) reaches the host's file gate as it is.
    outbox = run.state.parent / "outbox" / "report.txt"
    out = await run.tool("upload_file", conversation="u:alice", path=str(outbox))
    assert out["name"] == "report.txt" and run.gated[-1] == outbox
    cmds = [f["cmd"] for f in run.fake.frames if f["cmd"].startswith("aibot_upload_media")]
    assert (
        cmds
        == [
            "aibot_upload_media_init",
            "aibot_upload_media_chunk",
            "aibot_upload_media_finish",
        ]
        * 2
    )
    first, _second = run.fake.sent("aibot_send_msg")
    assert first["body"]["msgtype"] == "file" and first["body"]["file"] == {"media_id": "media-1"}


async def takeover(run: Run) -> None:
    await run.fake.kick()
    status = run.state / wecom_server.STATUS_FILE

    def state() -> str:
        try:
            return str(json.loads(status.read_text(encoding="utf-8"))["state"])
        except (OSError, ValueError, KeyError):
            return ""

    # Written once the client's reconnect loop has ended: it will not fight.
    await async_wait_until(lambda: state() == wecom_server.TAKEN_OVER, off_loop=True)
    assert run.fake.subscribes == 1


Scenario = Callable[[Run], Awaitable[None]]
ROWS: list[tuple[str, dict[str, str], Scenario]] = [
    ("dm", {}, dm),
    ("reply_refused", {}, reply_refused),
    ("secret_refused", {"WECOM_BOT_SECRET": "wrong"}, secret_refused),
    ("group", {}, group),
    ("stranger", {}, stranger),
    ("unlisted_group", {"CHANNEL_CONVERSATIONS": json.dumps({"momo": ["wrMINE"]})}, unlisted_group),
    ("reconnect", {}, reconnect),
    ("bubble_expired", {}, bubble_expired),
    ("file_in", {}, file_in),
    ("file_then_text", {}, file_then_text),
    ("file_too_big", {"CHANNEL_FILE_MAX_BYTES": "50"}, file_too_big),
    ("file_link_dead", {}, file_link_dead),
    ("file_from_stranger", {}, file_from_stranger),
    ("file_expired", {}, file_expired),
    (
        "file_in_unlisted_group",
        {"CHANNEL_GROUP_LISTS": json.dumps({"momo": ["wrMINE"]})},
        file_in_unlisted_group,
    ),
    ("file_out", {}, file_out),
    ("takeover", {}, takeover),
]


@pytest.mark.parametrize(("name", "env", "scenario"), ROWS, ids=[r[0] for r in ROWS])
def test_state_table(
    name: str,
    env: dict[str, str],
    scenario: Scenario,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gated: list[Path] = []

    def gated_read(gate: Any, bot: str, target: Path, cap: int) -> tuple[Path, bytes]:
        gated.append(target)
        return target, b"checked bytes"

    monkeypatch.setattr(kit_files, "gated_read", gated_read)

    async def main() -> None:
        fake = FakeWeCom()
        await fake.start()
        try:
            mcp = wecom_server.create_server(_env(fake, tmp_path, **env))
            async with mcp.settings.lifespan(mcp):
                await mcp._tool_manager.get_tool("set_posting").fn(HARNESS, allowed=True)
                if name != "secret_refused":
                    with anyio.fail_after(default_timeout()):
                        await fake.subscribed.wait()
                run = Run(fake, mcp, tmp_path / "state", tmp_path / "work", monkeypatch, gated)
                await scenario(run)
        finally:
            await fake.stop()

    anyio.run(main)
