"""What a WeCom connection keeps belongs to its WeCom bot id, not to its entry name.

Each bot id has its own folder under the server's state (inbox and files): a new id
starts empty, a new Secret for the same id keeps everything, and ids keep rising
across folders so the host's cursor never hides a new one's events. A start also
sweeps expired files from the folders it does not use, a deleted connection's
included. And the client is healthy only once WeCom accepts the subscribe.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import anyio
import pytest
from mcp.server.mcpserver.exceptions import ToolError

from kiro_crew.testing.wait import async_wait_until, default_timeout
from kirocrew_channel_wecom import server as wecom_server

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fake_wecom import BOT_ID, SECRET, FakeWeCom, encrypt_media, text_body  # noqa: E402

MODEL = SimpleNamespace(headers={"authorization": "Bearer act"})
HARNESS = SimpleNamespace(headers={"authorization": "Bearer ev"})


def _env(state: Path, url: str, bot_id: str = BOT_ID, secret: str = SECRET) -> dict[str, str]:
    return {
        "WECOM_BOT_ID": bot_id,
        "WECOM_BOT_SECRET": secret,
        "WECOM_WS_URL": url,
        "CHANNEL_ACTION_KEYS": json.dumps({"act": "momo"}),
        "CHANNEL_EVENT_KEYS": json.dumps({"ev": "momo"}),
        "CHANNEL_ALLOW_SENDERS": json.dumps({"momo": ["alice"]}),
        "CHANNEL_STATE_DIR": str(state),
        "CHANNEL_WORK_DIRS": json.dumps({"momo": str(state.parent / "work")}),
    }


async def _tool(mcp: Any, name: str, ctx: Any, **args: Any) -> Any:
    return await mcp._tool_manager.get_tool(name).fn(ctx, **args)


async def _pending(mcp: Any) -> list[dict[str, Any]]:
    """What the host would read from cursor 0, without acking anything past it."""
    page = await _tool(mcp, "events_poll", HARNESS, cursor="0", timeoutMs=0)
    return page["events"]


async def _one_dm(fake: FakeWeCom, mcp: Any, msgid: str, file: bool = False) -> dict[str, Any]:
    await _tool(mcp, "set_posting", HARNESS, allowed=True)
    with anyio.fail_after(default_timeout()):
        await fake.subscribed.wait()
    if file:
        blob, key = encrypt_media(b"%PDF old")
        fake.media[msgid] = blob
        body = text_body(
            msgid,
            "",
            msgtype="file",
            file={"url": fake.media_url(msgid), "aeskey": key, "filename": "old.pdf"},
        )
    else:
        body = text_body(msgid, "hi")
    await fake.callback(body)
    for _ in range(100):
        events = await _pending(mcp)
        if any(e["data"]["message_id"] == msgid for e in events):
            return next(e for e in events if e["data"]["message_id"] == msgid)
        await anyio.sleep(0.05)
    raise AssertionError(f"{msgid} never reached the inbox")


def test_a_new_bot_id_starts_empty_and_a_new_secret_keeps_the_inbox(tmp_path: Path) -> None:
    state = tmp_path / "servers" / "wecom-momo"

    async def main() -> None:
        fake = FakeWeCom()
        fake.accept.add(("aib-2", SECRET))
        await fake.start()
        try:
            first = wecom_server.create_server(_env(state, fake.url))
            async with first.settings.lifespan(first):
                old = await _one_dm(fake, first, "m1", file=True)
            # Another WeCom bot on the same entry: none of the first one's messages or files.
            other = wecom_server.create_server(_env(state, fake.url, bot_id="aib-2"))
            async with other.settings.lifespan(other):
                assert await _pending(other) == []
                with pytest.raises(ToolError):
                    await _tool(
                        other, "download_file", MODEL, file_id=wecom_server.file_id("m1", 0)
                    )
                new = await _one_dm(fake, other, "m2")
                # Its ids go on above the first bot's, so the host's cursor hides none.
                assert int(new["cursor"]) > int(old["cursor"])
            # The first bot again, with a new Secret: everything it had is still there.
            again = wecom_server.create_server(_env(state, fake.url, secret="rotated"))
            async with again.settings.lifespan(again):
                assert [e["data"]["message_id"] for e in await _pending(again)] == ["m1"]
                # Files live in the server's memory only: after a restart, gone.
                with pytest.raises(ToolError, match="no longer here. Ask the sender"):
                    await _tool(
                        again, "download_file", MODEL, file_id=wecom_server.file_id("m1", 0)
                    )
        finally:
            await fake.stop()

    anyio.run(main)


def test_the_server_hears_wecom_s_answer_and_the_built_in_health_is_main_s() -> None:
    # The built-in channel's "healthy" is unchanged (at subscribe-send); only the
    # WeCom server passes the hook, so its "Connected" waits for WeCom's answer.
    from kiro_crew.wecom.client import WeComClient

    async def main() -> None:
        fake = FakeWeCom()
        fake.ack_subscribe = False
        await fake.start()
        healthy: list[bool] = []
        answers: list[bool] = []
        client = WeComClient(bot_id=BOT_ID, secret=SECRET, ws_url=fake.url, on_message=None)
        client.on_status = lambda ok, reason: healthy.append(ok)
        client.on_subscribe_answer = answers.append
        try:
            await client.start()
            await async_wait_until(lambda: len(fake.sent("aibot_subscribe")) >= 2)
            assert True in healthy and answers == []
            fake.ack_subscribe = True
            await async_wait_until(lambda: answers == [True])
        finally:
            await client.close()
            await fake.stop()

    anyio.run(main)


def test_switching_back_to_a_bot_shows_what_it_still_had(tmp_path: Path) -> None:
    # The host's cursor is the entry's: after another bot's ids moved it on, the
    # first bot's undelivered message gets an id above it instead of being acked unseen.
    state = tmp_path / "servers" / "wecom-momo"

    async def main() -> None:
        fake = FakeWeCom()
        fake.accept.add(("aib-2", SECRET))
        await fake.start()
        try:
            first = wecom_server.create_server(_env(state, fake.url))
            async with first.settings.lifespan(first):
                await _one_dm(fake, first, "m1")
            other = wecom_server.create_server(_env(state, fake.url, bot_id="aib-2"))
            async with other.settings.lifespan(other):
                b = await _one_dm(fake, other, "m2")
                # The host took B's message: its cursor is now past it.
                await _tool(other, "events_poll", HARNESS, cursor=b["cursor"], timeoutMs=0)
            back = wecom_server.create_server(_env(state, fake.url))
            async with back.settings.lifespan(back):
                page = await _tool(back, "events_poll", HARNESS, cursor=b["cursor"], timeoutMs=0)
                assert [e["data"]["message_id"] for e in page["events"]] == ["m1"]
        finally:
            await fake.stop()

    anyio.run(main)


def test_a_first_connection_that_never_signs_in_reads_unreachable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The minute's wait runs from the start too, not only from a drop.
    monkeypatch.setattr(wecom_server, "UNREACHABLE_AFTER_S", 0.2)  # flake-ok: polled below
    state = tmp_path / "servers" / "wecom-momo"

    async def main() -> None:
        fake = FakeWeCom()
        # The first connection neither answers nor closes: no drop is ever reported.
        fake.hang = True
        await fake.start()
        try:
            mcp = wecom_server.create_server(_env(state, fake.url))
            async with mcp.settings.lifespan(mcp):
                path = state / wecom_server.STATUS_FILE

                def status() -> str:
                    try:
                        return str(json.loads(path.read_text(encoding="utf-8"))["state"])
                    except (OSError, ValueError, KeyError):
                        return ""

                await async_wait_until(lambda: status() == wecom_server.UNREACHABLE, off_loop=True)
        finally:
            await fake.stop()

    anyio.run(main)


def test_nothing_decrypted_touches_the_disk(tmp_path: Path) -> None:
    state = tmp_path / "servers" / "wecom-momo"

    async def main() -> None:
        fake = FakeWeCom()
        await fake.start()
        try:
            mcp = wecom_server.create_server(_env(state, fake.url))
            async with mcp.settings.lifespan(mcp):
                await _one_dm(fake, mcp, "m1", file=True)
                got = await _tool(
                    mcp, "download_file", MODEL, file_id=wecom_server.file_id("m1", 0)
                )
                assert Path(got["path"]).read_bytes() == b"%PDF old"
            # Only the Bot's own copy, written after the check; none in the state.
            assert not [
                p for p in state.rglob("*") if p.is_file() and b"%PDF old" in p.read_bytes()
            ]
        finally:
            await fake.stop()

    anyio.run(main)


def test_a_removed_sender_s_queued_dm_starts_no_turn_under_star(tmp_path: Path) -> None:
    # "*" never admits a one-to-one chat, a DM restored from before a restart included.
    state = tmp_path / "servers" / "wecom-momo"

    async def main() -> None:
        fake = FakeWeCom()
        await fake.start()
        try:
            first = wecom_server.create_server(_env(state, fake.url))
            async with first.settings.lifespan(first):
                await _one_dm(fake, first, "m1")
            env = {**_env(state, fake.url), "CHANNEL_ALLOW_SENDERS": json.dumps({"momo": ["*"]})}
            again = wecom_server.create_server(env)
            async with again.settings.lifespan(again):
                assert await _pending(again) == []
        finally:
            await fake.stop()

    anyio.run(main)


def test_a_long_message_id_gives_a_file_handle_that_downloads(tmp_path: Path) -> None:
    # One short id of fixed length, the same for the store, the line shown and the lookup.
    state = tmp_path / "servers" / "wecom-momo"
    msgid = "m" * 60

    async def main() -> None:
        fake = FakeWeCom()
        await fake.start()
        try:
            mcp = wecom_server.create_server(_env(state, fake.url))
            async with mcp.settings.lifespan(mcp):
                event = await _one_dm(fake, mcp, msgid, file=True)
                [row] = json.loads(event["data"]["files"])
                assert row["id"] in event["data"]["text"]
                got = await _tool(mcp, "download_file", MODEL, file_id=row["id"])
                assert Path(got["path"]).read_bytes() == b"%PDF old"
        finally:
            await fake.stop()

    anyio.run(main)


def test_an_unreadable_inbox_holds_the_queue_until_it_can_be_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The host's cursor is the entry's: ids must start above every inbox this entry
    # kept. One that exists but cannot be read is not taken for zero; the server waits.
    monkeypatch.setattr(wecom_server, "INBOX_RETRY_S", 0.05)  # flake-ok: polled below
    state = tmp_path / "servers" / "wecom-momo"
    other = wecom_server.account_dir(state, "aib-old") / "inbox.json"
    other.parent.mkdir(parents=True)
    other.write_text("{not json", encoding="utf-8")
    status_path = state / wecom_server.STATUS_FILE

    def status() -> str:
        try:
            return str(json.loads(status_path.read_text(encoding="utf-8"))["state"])
        except (OSError, ValueError, KeyError):
            return ""

    async def main() -> None:
        fake = FakeWeCom()
        await fake.start()
        try:
            mcp = wecom_server.create_server(_env(state, fake.url))
            async with mcp.settings.lifespan(mcp):
                await async_wait_until(
                    lambda: status() == wecom_server.INBOX_UNREADABLE, off_loop=True
                )
                # Not signed in while the floor is unknown: nothing is taken in.
                assert fake.subscribes == 0
                other.write_text(json.dumps({"fetched": 50}), encoding="utf-8")
                event = await _one_dm(fake, mcp, "m1")
                assert int(event["cursor"]) > 50
                assert status() != wecom_server.INBOX_UNREADABLE
        finally:
            await fake.stop()

    anyio.run(main)


@pytest.mark.parametrize("damage", ["current", "no_fetched", "unlistable"])
def test_every_way_an_inbox_cannot_be_read_holds_the_start(
    damage: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(wecom_server, "INBOX_RETRY_S", 0.05)  # flake-ok: polled below
    state = tmp_path / "servers" / "wecom-momo"
    mine = wecom_server.account_dir(state, BOT_ID) / "inbox.json"
    old = wecom_server.account_dir(state, "aib-old") / "inbox.json"
    for path in (mine, old):
        path.parent.mkdir(parents=True)
    if damage == "current":
        mine.write_text("{not json", encoding="utf-8")
    elif damage == "no_fetched":
        old.write_text(json.dumps({"acked": {"momo": 50}, "pending": []}), encoding="utf-8")
    else:
        real = os.scandir

        def scandir(path: Any) -> Any:
            if isinstance(path, (str, os.PathLike)) and Path(path).name == "bots":
                raise PermissionError(13, "denied")
            return real(path)

        monkeypatch.setattr(wecom_server.os, "scandir", scandir)

    async def main() -> None:
        fake = FakeWeCom()
        await fake.start()
        try:
            mcp = wecom_server.create_server(_env(state, fake.url))
            async with mcp.settings.lifespan(mcp):
                path = state / wecom_server.STATUS_FILE

                def status() -> str:
                    try:
                        return str(json.loads(path.read_text(encoding="utf-8"))["state"])
                    except (OSError, ValueError, KeyError):
                        return ""

                await async_wait_until(
                    lambda: status() == wecom_server.INBOX_UNREADABLE, off_loop=True
                )
                assert fake.subscribes == 0
            # The unread file is left as it was: nothing was written over it.
            if damage == "current":
                assert mine.read_text(encoding="utf-8") == "{not json"
        finally:
            await fake.stop()

    anyio.run(main)
