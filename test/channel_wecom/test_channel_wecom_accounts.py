"""What a WeCom connection keeps belongs to its WeCom bot id, not to its entry name.

Each bot id has its own folder under the server's state (inbox and files): a new id
starts empty, a new Secret for the same id keeps everything, and ids keep rising
across folders so the host's cursor never hides a new one's events. A start also
sweeps expired files from the folders it does not use, a deleted connection's
included. And the client is healthy only once WeCom accepts the subscribe.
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

from kiro_crew.testing.wait import async_wait_until, default_timeout
from kirocrew_channel_wecom import server as wecom_server
from kirocrew_channel_wecom import store as media_store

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


def test_a_new_bot_id_starts_empty_and_a_new_secret_keeps_everything(tmp_path: Path) -> None:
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
                    await _tool(other, "download_file", MODEL, file_id="m1-0")
                new = await _one_dm(fake, other, "m2")
                # Its ids go on above the first bot's, so the host's cursor hides none.
                assert int(new["cursor"]) > int(old["cursor"])
            # The first bot again, with a new Secret: everything it had is still there.
            again = wecom_server.create_server(_env(state, fake.url, secret="rotated"))
            async with again.settings.lifespan(again):
                assert [e["data"]["message_id"] for e in await _pending(again)] == ["m1"]
                got = await _tool(again, "download_file", MODEL, file_id="m1-0")
                assert Path(got["path"]).read_bytes() == b"%PDF old"
        finally:
            await fake.stop()

    anyio.run(main)


def test_a_start_sweeps_expired_files_of_other_bot_ids(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A deleted connection's folder, with one expired file and one still fresh.
    gone = wecom_server.account_dir(tmp_path / "servers" / "wecom-gone", "aib-9") / "media"
    kept = media_store.MediaStore(gone, 1_000, 10_000)
    now = media_store._now()
    monkeypatch.setattr(media_store, "_now", lambda: now - media_store.KEEP_S - 60)
    kept.put("old-0", b"old", {"conversation": "u:alice", "name": "a"})
    monkeypatch.setattr(media_store, "_now", lambda: now)
    kept.put("new-0", b"new", {"conversation": "u:alice", "name": "b"})

    async def main() -> None:
        fake = FakeWeCom()
        await fake.start()
        try:
            mcp = wecom_server.create_server(_env(tmp_path / "servers" / "wecom-momo", fake.url))
            async with mcp.settings.lifespan(mcp):
                await async_wait_until(lambda: kept.get("old-0") is None, off_loop=True)
                assert kept.get("new-0") is not None
        finally:
            await fake.stop()

    anyio.run(main)


def test_the_client_is_healthy_only_once_wecom_accepts_the_subscribe() -> None:
    from kiro_crew.wecom.client import WeComClient

    async def main() -> None:
        fake = FakeWeCom()
        fake.ack_subscribe = False
        await fake.start()
        seen: list[bool] = []
        client = WeComClient(bot_id=BOT_ID, secret=SECRET, ws_url=fake.url, on_message=None)
        client.on_status = lambda healthy, reason: seen.append(healthy)
        try:
            await client.start()
            # Three subscribes: the second one's whole round, sent and closed, is over.
            await async_wait_until(lambda: len(fake.sent("aibot_subscribe")) >= 3)
            assert True not in seen
            fake.ack_subscribe = True
            await async_wait_until(lambda: True in seen)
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


def test_other_bot_ids_files_expire_on_the_hourly_sweep_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gone = wecom_server.account_dir(tmp_path / "servers" / "wecom-gone", "aib-9") / "media"
    kept = media_store.MediaStore(gone, 1_000, 10_000)
    kept.put("fresh-0", b"x", {"conversation": "u:alice", "name": "a"})
    sweeps: list[int] = []
    real_sleep = anyio.sleep

    async def sleep(seconds: float) -> None:
        if seconds == media_store.SWEEP_S:
            sweeps.append(1)
            # An hour on: the file that was fresh at start is now past its time.
            later = media_store._now() + media_store.KEEP_S + 60
            monkeypatch.setattr(media_store, "_now", lambda: later)
            if len(sweeps) > 1:
                await real_sleep(3600)
            return
        await real_sleep(seconds)

    monkeypatch.setattr(wecom_server.anyio, "sleep", sleep)

    async def main() -> None:
        fake = FakeWeCom()
        await fake.start()
        try:
            mcp = wecom_server.create_server(_env(tmp_path / "servers" / "wecom-momo", fake.url))
            async with mcp.settings.lifespan(mcp):
                # Gone from disk, not only refused on read.
                await async_wait_until(lambda: not list(gone.iterdir()), off_loop=True)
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
