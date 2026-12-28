"""The WeCom server's state table, one row per case, end to end through the host.

Each row runs the real WeCom server against the fake WeCom on loopback, and hands
what the server's ``events/poll`` gives to the host's own delivery gate
(``boot.start_channel_host``'s ``deliver``), as the events shim does once it has
checked the server's MAC. So a row shows what reaches the Bot's chat, and whether
its turn follows the chat's grants, not only what the server queued. The rows are
channel-host.md's "WeCom channel server" table; the Bot lists group wrA.
"""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import anyio
import pytest
from mcp.server.mcpserver.exceptions import ToolError

from kiro_crew import bot_channels
from kiro_crew.channel_host import boot, deliver
from kiro_crew.config.loader_config import KiroCrewConfig
from kiro_crew.testing.wait import async_wait_until, default_timeout
from kirocrew_channel_kit import files as kit_files
from kirocrew_channel_wecom import server as wecom_server
from kirocrew_channel_wecom import store as media_store

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fake_wecom import BOT_ID, SECRET, FakeWeCom, encrypt_media, text_body  # noqa: E402
from wecom_events import poll  # noqa: E402

MODEL = SimpleNamespace(headers={"authorization": "Bearer act"})
HARNESS = SimpleNamespace(headers={"authorization": "Bearer ev"})
SERVER = "wecom-momo"
SESSION = "dashboard:chat-1-momo"


def _entry(senders: list[str]) -> dict[str, Any]:
    """The Bots page's entry for Bot Momo, as the host reads it."""
    return {
        "command": [sys.executable, "-P", "-m", "kirocrew_channel_wecom"],
        "env": {"CHANNEL_REAL": "1", "WECOM_BOT_ID": BOT_ID, "WECOM_BOT_SECRET": "secret://s"},
        "account": "momo",
        "channel_type": "wecom",
        "managed_by": bot_channels.MANAGED_BY,
        "bots": {"momo": {"bot": "Momo", "allow_senders": senders, "allow_conversations": ["wrA"]}},
    }


@asynccontextmanager
async def _host(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    senders: list[str],
    entry: dict[str, Any] | None = None,
) -> AsyncIterator[SimpleNamespace]:
    """The gateway's start for Momo's WeCom entry, with a host that only parks: its
    ``deliver`` gate, and each ``(session, trusted, text)`` it handed a chat."""
    captured: dict[str, Any] = {}
    release = asyncio.Event()

    class FakeHost:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            captured["args"], captured["kwargs"] = args, kwargs

        async def run(self) -> None:
            await release.wait()

        async def stop_shims(self, name: str) -> None:
            pass

        async def apply_server(self, name: str, spec: Any) -> None:
            pass

        def server(self, name: str) -> None:
            return None

    delivered: list[tuple[str, bool, str]] = []
    replies: list[Any] = []

    async def deliver_to_session(get_state: Any, session_key: str, text: str, **kw: Any) -> bool:
        delivered.append((session_key, bool(kw.get("trusted")), text))
        replies.append(kw.get("replies_to"))
        return True

    cfg = KiroCrewConfig()
    cfg.dashboard.feature_previews = {"wecom_v2": True, "mcp_events": True}
    cfg.channel_servers.servers = {SERVER: entry or _entry(senders)}
    monkeypatch.setattr("kiro_crew.channel_host.host.ChannelHost", FakeHost)
    monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: tmp_path)
    monkeypatch.setattr(
        "kiro_crew.mcp_gateway.secret_uri.resolve_secret_uris",
        lambda env, home, subject: ({k: "v" for k in env}, set()),
    )
    monkeypatch.setattr(
        "kiro_crew.channel_host.posture_gate.conversation_permitted", lambda m, c: True
    )
    monkeypatch.setattr(
        "kiro_crew.channel_host.bot_grant._bot_chat_session", lambda cfg, bot: SESSION
    )
    monkeypatch.setattr(deliver, "deliver_to_session", deliver_to_session)
    monkeypatch.setattr(deliver, "event_text", lambda server, event, **kw: event["data"]["text"])
    monkeypatch.setattr("kiro_crew.config.live.snapshot", lambda: None)
    monkeypatch.setattr("kiro_crew.config.loader.KiroCrewConfig.load", lambda *a, **k: cfg)
    orch = SimpleNamespace(_cfg=cfg, _channel_host_task=None, dashboard_state=None)
    await boot.start_channel_host(orch, lambda member: True)
    try:
        yield SimpleNamespace(
            deliver=captured["args"][2],
            started=[s.name for s in captured["args"][0]],
            delivered=delivered,
            replies=replies,
            routing=captured["kwargs"],
            orch=orch,
        )
    finally:
        release.set()
        await asyncio.wait_for(orch._channel_host_task, 30)
        await boot.stop_channel_host(orch)


class Run:
    """One server against one fake, its events handed to the host's gate."""

    def __init__(self, fake: FakeWeCom, mcp: Any, host: Any, tmp: Path, mp: Any, gated: list):
        self.fake, self.mcp, self.host, self.mp, self.gated = fake, mcp, host, mp, gated
        self.state, self.work = tmp / "state", tmp / "work"
        self.cursor = "0"

    async def tool(self, name: str, ctx: Any = MODEL, **args: Any) -> Any:
        return await self.mcp._tool_manager.get_tool(name).fn(ctx, **args)

    async def poll(self, wait_ms: int = 0) -> list[dict[str, Any]]:
        page = await poll(self.mcp, HARNESS, self.cursor, wait_ms / 1000)
        self.cursor = page["cursor"]
        return page["events"]

    async def delivered(self, count: int = 1) -> list[tuple[str, bool, str]]:
        """The next *count* events, through the host's gate, as the shim hands them."""
        start = len(self.host.delivered)
        while len(self.host.delivered) < start + count:
            for event in await self.poll(wait_ms=10_000):
                # The shim's own marks, once it has checked the server's MAC, on a
                # copy: the event itself is still the server's.
                marked = {
                    **event,
                    "data": {**event["data"], "live": "true"},
                    "vouched": lambda: True,
                }
                await self.host.deliver(SERVER, "momo", SESSION, marked)
        return self.host.delivered[start:]

    def status(self) -> str:
        return str(self._status().get("state", ""))

    def refused(self) -> list[str]:
        return [r["id"] for r in self._status().get("refused_senders", [])]

    def _status(self) -> dict[str, Any]:
        try:
            raw = (self.state / wecom_server.STATUS_FILE).read_text(encoding="utf-8")
            return dict(json.loads(raw))
        except (OSError, ValueError, TypeError):
            return {}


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


async def dm(run: Run) -> None:
    await run.fake.callback(text_body("m1", "你好"))
    [(session, trusted, text)] = await run.delivered()
    # The Bot's own chat; a WeCom sender's turn never follows the chat's grants.
    assert (session, trusted, text) == (SESSION, False, "你好")
    out = await run.tool("send_message", conversation="u:alice", text="hi")
    assert out == {"conversation": "u:alice"}
    [push] = run.fake.sent("aibot_send_msg")
    assert (push["body"]["chatid"], push["body"]["chat_type"]) == ("alice", 1)
    assert push["body"]["markdown"]["content"] == "hi"
    # Every message is a confirmed push: no reply on the message's req_id.
    assert not run.fake.sent("aibot_respond_msg")


async def send_refused(run: Run) -> None:
    run.fake.refuse["aibot_send_msg"] = 45009
    await run.fake.callback(text_body("m2", "hi"))
    await run.delivered()
    with pytest.raises(ToolError, match="did not confirm"):
        await run.tool("send_message", conversation="u:alice", text="x")


async def group_refused(run: Run) -> None:
    body = _file(run, "m3", "x.pdf", b"%PDF", chattype="group", chatid="wrGRP")
    await run.fake.callback(body)
    await run.fake.callback(text_body("m4", "after"))
    # The group's message never reached the queue, and its file was never fetched.
    [(_, _, text)] = await run.delivered()
    assert text == "after" and run.fake.media_gets == []
    with pytest.raises(ToolError, match="one-to-one"):
        await run.tool("send_message", conversation="wrGRP", text="x")


async def group_routed(run: Run) -> None:
    from kiro_crew.channel_host import group_sessions
    from kiro_crew.channel_host.host import DROPPED

    routing, opened = run.host.routing, []
    group_key = "dashboard:chat-9-1"

    async def open_group_session(get_state: Any, crew_bot: str, *where: str) -> str:
        opened.append((crew_bot, *where))
        return group_key

    async def open_slot(state: Any, key: str) -> object:
        return SimpleNamespace(project="/the/group/folder")

    run.mp.setattr(group_sessions, "open_group_session", open_group_session)
    run.mp.setattr(group_sessions, "route_of", lambda key: (SERVER, "momo", "wrA", "Momo"))
    run.mp.setattr(group_sessions, "made_group_folder", lambda *a: Path("/the/group/folder"))
    run.mp.setattr("kiro_crew.channel_host.bot_messaging.settle_channel_seat", _settle)
    run.mp.setattr(deliver, "_resolve_slot", open_slot)
    run.host.orch.dashboard_state = SimpleNamespace()
    await run.fake.callback(text_body("g1", "大家好", chattype="group", chatid="wrA"))
    [event] = await run.poll(wait_ms=10_000)
    event = {
        **event,
        "data": {**event["data"], "live": "true"},
        "vouched": lambda: True,
        "page_vouched": lambda: True,
    }
    # A group is routed, past the policy and the Bot's list, to a session of its own.
    assert not routing["direct"](SERVER, event)
    assert await routing["pre_route"](SERVER, "momo", event) is True
    assert await routing["routed"][SERVER].route("momo", event) == group_key
    assert opened == [("Momo", SERVER, "momo", "wrA")]
    assert await run.host.deliver(SERVER, "momo", group_key, event) is True
    # Its turn is untrusted, whatever the Bot's chat holds.
    assert run.host.delivered[-1] == (group_key, False, "大家好")
    # Its text reply into the group goes free (``reply_grant``), in that group alone.
    assert run.host.replies[-1] == frozenset({(SERVER, "momo", "wrA")})
    # A group the Bot does not list opens nothing; a one-to-one chat is not routed.
    other = {**event, "data": {**event["data"], "conversation_id": "wrZ"}}
    assert await routing["pre_route"](SERVER, "momo", other) == DROPPED
    assert routing["direct"](SERVER, {"data": {"conversation_id": "u:alice"}})
    # Asked again as the queue drains: a sender not on the list starts nothing.
    stranger = {**event, "data": {**event["data"], "user_id": "mallory"}}
    assert await run.host.deliver(SERVER, "momo", group_key, stranger) == DROPPED


async def _settle(state: Any, key: str, fresh: bool = False) -> None:
    pass


async def stranger(run: Run) -> None:
    await run.fake.callback(_file(run, "m5", "x.pdf", b"%PDF", user="mallory"))
    await run.fake.callback(text_body("m6", "mine"))
    [(_, _, text)] = await run.delivered()
    assert text == "mine" and run.fake.media_gets == []


async def star_is_no_dm(run: Run) -> None:
    # "*" never admits a one-to-one chat: the sender's own id is needed.
    await run.fake.callback(_file(run, "m7", "x.pdf", b"%PDF", user="mallory"))
    await run.fake.callback(text_body("m8", "mine"))
    [(_, _, text)] = await run.delivered()
    assert text == "mine" and run.fake.media_gets == []


async def policy_refused(run: Run) -> None:
    # The live conversation policy is asked before anything is fetched or kept.
    await run.fake.callback(_file(run, "m9", "x.pdf", b"%PDF", user="bob"))
    await run.fake.callback(text_body("m10", "mine"))
    [(_, _, text)] = await run.delivered()
    assert text == "mine" and run.fake.media_gets == []


async def secret_refused(run: Run) -> None:
    await async_wait_until(lambda: run.status() == wecom_server.CREDENTIALS_REJECTED, off_loop=True)


async def rejected_then_down(run: Run) -> None:
    await async_wait_until(lambda: run.status() == wecom_server.CREDENTIALS_REJECTED, off_loop=True)
    # The next attempts fail on the network: after the wait, that is the reason shown.
    run.mp.setattr(wecom_server, "UNREACHABLE_AFTER_S", 0.2)  # flake-ok: polled below
    run.fake.down = True
    await async_wait_until(lambda: run.status() == wecom_server.UNREACHABLE, off_loop=True)


async def reconnect(run: Run) -> None:
    await run.fake.drop()
    await async_wait_until(lambda: run.fake.subscribes == 2)
    await run.fake.callback(text_body("m11", "back"))
    [(_, _, text)] = await run.delivered()
    # A short drop that healed changed nothing on the Bots page.
    assert text == "back" and run.status() == ""


async def unreachable(run: Run) -> None:
    run.mp.setattr(wecom_server, "UNREACHABLE_AFTER_S", 0.2)  # flake-ok: polled below
    run.fake.down = True
    await run.fake.drop()
    # Retrying past the wait: the Bots page reads "cannot reach", not "Connected".
    await async_wait_until(lambda: run.status() == wecom_server.UNREACHABLE, off_loop=True)
    run.fake.down = False
    await async_wait_until(lambda: run.status() == "", off_loop=True)
    await run.fake.callback(text_body("m17", "back"))
    [(_, _, text)] = await run.delivered()
    assert text == "back"


async def file_in(run: Run) -> None:
    await run.fake.callback(_file(run, "m12", "report.pdf", b"%PDF report"))
    [(_, _, text)] = await run.delivered()
    fid = wecom_server.file_id("m12", 0)
    assert f"{fid} report.pdf application/pdf {len(b'%PDF report')} bytes" in text
    # The link dies about 5 minutes on; the Bot asks later and gets the kept copy.
    run.fake.media.clear()
    got = await run.tool("download_file", file_id=wecom_server.file_id("m12", 0))
    assert Path(got["path"]).read_bytes() == b"%PDF report"
    assert Path(got["path"]).parent == run.work / kit_files.RECEIVED


async def in_order(run: Run) -> None:
    # A, then B with a slow file, then C: the Bot gets them in that order.
    run.fake.media_open.clear()
    await run.fake.callback(text_body("ma", "A"))
    await run.fake.callback(_file(run, "mb", "b.pdf", b"%PDF"))
    await run.fake.callback(text_body("mc", "C"))
    await async_wait_until(lambda: run.fake.media_gets == ["mb"])
    run.fake.media_open.set()
    seen = [text for _, _, text in await run.delivered(3)]
    assert [t.split("\n")[0] for t in seen] == ["A", "", "C"] and "b.pdf" in seen[1]


async def one_fetch_at_a_time(run: Run) -> None:
    # One download at a time for the whole server, each with a time limit: a file
    # that hangs in Alice's chat delays Bob's by that limit, never for good.
    run.mp.setattr(wecom_server, "FETCH_LIMIT_S", 0.5)  # flake-ok: the limit must pass
    run.fake.media_hang.add("ha")
    calls: list[tuple[str, str]] = []
    fetch = wecom_server._media

    async def recorded(url: str, *args: Any) -> bytes:
        name = url.rsplit("/", 1)[-1]
        calls.append(("start", name))
        try:
            return await fetch(url, *args)
        finally:
            calls.append(("end", name))

    run.mp.setattr(wecom_server, "_media", recorded)
    await run.fake.callback(_file(run, "ha", "a.pdf", b"%PDF a"))
    await run.fake.callback(_file(run, "hb", "b.pdf", b"%PDF b", user="bob"))
    texts = sorted(text for _, _, text in await run.delivered(2))
    assert "(file not fetched) a.pdf: the download took too long" in texts[0] + texts[1]
    # Bob's download began only once Alice's had run out of time.
    assert calls == [("start", "ha"), ("end", "ha"), ("start", "hb"), ("end", "hb")]


async def file_too_big(run: Run) -> None:
    await run.fake.callback(_file(run, "m13", "big.bin", b"x" * 100))
    [(_, _, text)] = await run.delivered()
    # The message arrives; the Bot reads which file is missing and why.
    assert "(file not fetched) big.bin:" in text
    with pytest.raises(ToolError, match="no longer here"):
        await run.tool("download_file", file_id=wecom_server.file_id("m13", 0))


async def file_link_dead(run: Run) -> None:
    body = _file(run, "m14", "gone.pdf", b"%PDF")
    run.fake.media.clear()
    await run.fake.callback(body)
    [(_, _, text)] = await run.delivered()
    assert "(file not fetched) gone.pdf: media download returned HTTP 403" in text


async def file_expired(run: Run) -> None:
    await run.fake.callback(_file(run, "m15", "old.pdf", b"%PDF"))
    await run.delivered()
    later = media_store._now() + media_store.KEEP_S + 60
    run.mp.setattr(media_store, "_now", lambda: later)
    with pytest.raises(ToolError, match="no longer here"):
        await run.tool("download_file", file_id=wecom_server.file_id("m15", 0))


async def file_out(run: Run) -> None:
    await run.fake.callback(text_body("m16", "send it"))
    await run.delivered()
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
    # A group is refused before any byte leaves: no further upload frame.
    with pytest.raises(ToolError, match="one-to-one"):
        await run.tool("upload_file", conversation="wrGRP", path="out.txt")
    assert len([f for f in run.fake.frames if f["cmd"].startswith("aibot_upload_media")]) == 6


async def revoked_mid_upload(run: Run) -> None:
    # The host revokes the grant while the file uploads: the file is never posted.
    from kiro_crew.wecom.client import WeComClient

    real = WeComClient.upload_media

    async def upload(self: WeComClient, *args: Any, **kwargs: Any) -> Any:
        out = await real(self, *args, **kwargs)
        await run.tool("set_posting", HARNESS, allowed=False)
        return out

    run.mp.setattr(WeComClient, "upload_media", upload)
    with pytest.raises(ToolError, match="not allowed now"):
        await run.tool("upload_file", conversation="u:alice", path="out.txt")
    assert run.fake.sent("aibot_send_msg") == []
    # And no byte leaves once it is revoked.
    with pytest.raises(ToolError):
        await run.tool("upload_file", conversation="u:alice", path="out.txt")
    assert len(run.fake.sent("aibot_upload_media_init")) == 1


async def revoked_send_and_download(run: Run) -> None:
    # A call already past the Guard asks the grant again before it writes.
    await run.fake.callback(_file(run, "m20", "report.pdf", b"%PDF report"))
    await run.delivered()
    await run.tool("set_posting", HARNESS, allowed=False)
    with pytest.raises(ToolError, match="not allowed now"):
        await run.tool("send_message", conversation="u:alice", text="hi")
    assert run.fake.sent("aibot_send_msg") == []
    with pytest.raises(ToolError, match="policy allows now"):
        await run.tool("download_file", file_id=wecom_server.file_id("m20", 0))
    assert not (run.work / kit_files.RECEIVED).exists() or not any(
        (run.work / kit_files.RECEIVED).iterdir()
    )


async def status_write_retried(run: Run) -> None:
    # Windows refuses to replace a file someone has open: the write is tried again,
    # never lost, so the page does not keep a state the server has left.
    real = wecom_server._write_status
    failures = [PermissionError(32, "in use"), PermissionError(32, "in use")]

    def flaky(*args: Any, **kwargs: Any) -> None:
        if failures:
            raise failures.pop()
        real(*args, **kwargs)

    run.mp.setattr(wecom_server, "STATUS_RETRY_S", 0.05)  # flake-ok: polled below
    run.mp.setattr(wecom_server, "_write_status", flaky)
    await run.fake.kick()
    await async_wait_until(lambda: run.status() == wecom_server.TAKEN_OVER, off_loop=True)
    assert failures == []


async def takeover(run: Run) -> None:
    await run.fake.kick()
    # Written once the client's reconnect loop has ended: it will not fight.
    await async_wait_until(lambda: run.status() == wecom_server.TAKEN_OVER, off_loop=True)
    assert run.fake.subscribes == 1


#: A posture gate that refuses Bob's one-to-one chat and admits everything else.
_GATE = (
    "import json, sys\n"
    "for line in sys.stdin:\n"
    "    ids = json.loads(line)['ids']\n"
    "    print(json.dumps({'ok': ids.get('allowed_channel_ids') != 'u:bob'}), flush=True)\n"
)


async def refused_shown(run: Run) -> None:
    # The last five refused ids, newest last, each once; a repeat moves up; a
    # malformed one never.
    for n, user in enumerate(["mallory", "bad id", "p1", "p2", "p3", "mallory", "p4", "p5"]):
        await run.fake.callback(text_body(f"r{n}", "secret words", user=user))
        if user != "bad id":
            await async_wait_until(lambda u=user: run.refused()[-1:] == [u], off_loop=True)
    assert run.refused() == ["p2", "p3", "mallory", "p4", "p5"]
    # Ids only: no message text reaches the file, and the state is still "connected".
    raw = (run.state / wecom_server.STATUS_FILE).read_text(encoding="utf-8")
    assert "secret words" not in raw and run.status() == ""
    # Each beside when it last wrote, for the row's "5 minutes ago".
    assert all(isinstance(r["at"], float) for r in json.loads(raw)["refused_senders"])
    await run.fake.callback(text_body("m1", "mine"))
    [(_, _, text)] = await run.delivered()
    assert text == "mine"


async def refused_by_policy_not_shown(run: Run) -> None:
    # A chat the policy excludes is never offered for Add.
    await run.fake.callback(text_body("b1", "hi", user="bob"))
    await run.fake.callback(text_body("c1", "hi", user="carol"))
    await async_wait_until(lambda: run.refused() == ["carol"], off_loop=True)


async def hears_nobody(run: Run) -> None:
    # Saved with no id: every message is dropped, and the sender's id is shown.
    await run.fake.callback(text_body("m1", "hello"))
    await async_wait_until(lambda: run.refused() == ["alice"], off_loop=True)
    assert run.host.delivered == []


Scenario = Callable[[Run], Awaitable[None]]
#: (name, Momo's senders, server env over the default, scenario)
ROWS: list[tuple[str, list[str], dict[str, str], Scenario]] = [
    ("dm", ["alice"], {}, dm),
    ("send_refused", ["alice"], {}, send_refused),
    ("group_refused", ["alice"], {}, group_refused),
    (
        "group_routed",
        ["alice"],
        {"CHANNEL_GROUP_LISTS": json.dumps({"momo": ["wrA"]})},
        group_routed,
    ),
    ("stranger", ["alice"], {}, stranger),
    ("star_is_no_dm", ["*", "alice"], {}, star_is_no_dm),
    (
        "policy_refused",
        ["alice", "bob"],
        {"CHANNEL_POSTURE_GATE": json.dumps({"argv": [sys.executable, "-c", _GATE], "env": {}})},
        policy_refused,
    ),
    ("secret_refused", ["alice"], {"WECOM_BOT_SECRET": "wrong"}, secret_refused),
    ("rejected_then_down", ["alice"], {"WECOM_BOT_SECRET": "wrong"}, rejected_then_down),
    ("reconnect", ["alice"], {}, reconnect),
    ("unreachable", ["alice"], {}, unreachable),
    ("file_in", ["alice"], {}, file_in),
    ("in_order", ["alice"], {}, in_order),
    ("one_fetch_at_a_time", ["alice", "bob"], {}, one_fetch_at_a_time),
    ("file_too_big", ["alice"], {"CHANNEL_FILE_MAX_BYTES": "50"}, file_too_big),
    ("file_link_dead", ["alice"], {}, file_link_dead),
    ("file_expired", ["alice"], {}, file_expired),
    ("file_out", ["alice"], {}, file_out),
    ("takeover", ["alice"], {}, takeover),
    ("status_write_retried", ["alice"], {}, status_write_retried),
    ("revoked_mid_upload", ["alice"], {}, revoked_mid_upload),
    ("revoked_send_and_download", ["alice"], {}, revoked_send_and_download),
    ("refused_shown", ["alice"], {}, refused_shown),
    ("hears_nobody", [], {}, hears_nobody),
    (
        "refused_by_policy_not_shown",
        ["alice"],
        {"CHANNEL_POSTURE_GATE": json.dumps({"argv": [sys.executable, "-c", _GATE], "env": {}})},
        refused_by_policy_not_shown,
    ),
]


@pytest.mark.parametrize(("name", "senders", "env", "scenario"), ROWS, ids=[r[0] for r in ROWS])
def test_state_table(
    name: str,
    senders: list[str],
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
            server_env = {
                "WECOM_BOT_ID": BOT_ID,
                "WECOM_BOT_SECRET": SECRET,
                "WECOM_WS_URL": fake.url,
                "CHANNEL_ACTION_KEYS": json.dumps({"act": "momo"}),
                "CHANNEL_EVENT_KEYS": json.dumps({"ev": "momo"}),
                "CHANNEL_ALLOW_SENDERS": json.dumps({"momo": senders}),
                "CHANNEL_STATE_DIR": str(tmp_path / "state"),
                "CHANNEL_WORK_DIRS": json.dumps({"momo": str(tmp_path / "work")}),
                "CHANNEL_FILE_GATE": json.dumps({"argv": [sys.executable], "env": {}}),
                **env,
            }
            mcp = wecom_server.create_server(server_env)
            async with _host(monkeypatch, tmp_path / "home", senders) as host:
                async with mcp.settings.lifespan(mcp):
                    await mcp._tool_manager.get_tool("set_posting").fn(HARNESS, allowed=True)
                    if name not in ("secret_refused", "rejected_then_down"):
                        with anyio.fail_after(default_timeout()):
                            await fake.subscribed.wait()
                    await scenario(Run(fake, mcp, host, tmp_path, monkeypatch, gated))
        finally:
            await fake.stop()

    anyio.run(main)


def test_unreadable_group_routes_hold_that_entry_and_start_no_group_unrouted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.channel_host.group_sessions import routes_file

    async def main() -> None:
        path = routes_file(tmp_path / "home" / boot.STATE_DIRNAME, SERVER)
        path.parent.mkdir(parents=True)
        path.write_text("{not json")
        async with _host(monkeypatch, tmp_path / "home", ["alice"]) as host:
            # Held: neither started (its groups would reach the Bot's own chat) nor
            # routed, and the host itself still starts for every other entry.
            assert host.started == [] and host.routing["routed"] == {}

    anyio.run(main)


def test_an_entry_bound_to_a_session_drops_its_groups(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.channel_host.host import DROPPED

    entry = _entry(["alice"])
    entry["bots"] = {
        "momo": {"session": SESSION, "allow_senders": ["alice"], "allow_conversations": ["wrA"]}
    }
    event = {
        "eventId": "e1",
        "data": {"kind": "message", "conversation_id": "wrA", "user_id": "alice"},
    }

    async def main() -> None:
        async with _host(monkeypatch, tmp_path / "home", ["alice"], entry) as host:
            # No Bot to open a group's session under: dropped, never queued forever.
            assert await host.routing["pre_route"](SERVER, "momo", event) == DROPPED

    anyio.run(main)


def test_an_entry_with_two_bots_does_not_start(tmp_path: Path) -> None:
    # One Bot's named sender would reach the other Bot through its "*".
    env = {
        "WECOM_BOT_ID": BOT_ID,
        "WECOM_BOT_SECRET": SECRET,
        "WECOM_WS_URL": "ws://127.0.0.1:9",
        "CHANNEL_ACTION_KEYS": json.dumps({"a1": "momo", "a2": "nova"}),
        "CHANNEL_ALLOW_SENDERS": json.dumps({"momo": ["alice"], "nova": ["*"]}),
        "CHANNEL_STATE_DIR": str(tmp_path / "state"),
    }
    with pytest.raises(SystemExit, match="one Bot"):
        wecom_server.create_server(env)
