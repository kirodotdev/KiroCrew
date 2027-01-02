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

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fake_wecom import BOT_ID, SECRET, FakeWeCom, encrypt_media, text_body  # noqa: E402
from wecom_events import poll  # noqa: E402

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
    page = await poll(mcp, HARNESS, "0")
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


def test_a_new_secret_keeps_the_inbox_and_files_live_in_memory_only(tmp_path: Path) -> None:
    # One entry is one WeCom bot id (``bot_channels.entry_name``): another bot id is
    # another entry, with its own state folder, so only the Secret changes here.
    state = tmp_path / "servers" / "wecom-momo-1a2b3c4d"

    async def main() -> None:
        fake = FakeWeCom()
        fake.accept.add((BOT_ID, "rotated"))
        await fake.start()
        try:
            first = wecom_server.create_server(_env(state, fake.url))
            async with first.settings.lifespan(first):
                await _one_dm(fake, first, "m1", file=True)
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
        client = WeComClient(wecom_bot_id=BOT_ID, secret=SECRET, ws_url=fake.url, on_message=None)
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


@pytest.mark.parametrize(
    "damage",
    [
        "{not json",
        json.dumps({"acked": {"momo": 50}, "pending": []}),
        # A queued event without its record or id: a poll would fail on it past the hold.
        json.dumps({"fetched": 50, "pending": [{"cursor": "7"}]}),
        json.dumps({"fetched": 50, "pending": [{"cursor": "7", "data": {}}]}),
        # A cursor above the highest id, cursors out of order, a sender that is no string.
        json.dumps({"fetched": 5, "pending": [{"cursor": "50", "eventId": "e", "data": {}}]}),
        json.dumps(
            {
                "fetched": 50,
                "pending": [
                    {"cursor": "9", "eventId": "a", "data": {}},
                    {"cursor": "8", "eventId": "b", "data": {}},
                ],
            }
        ),
        json.dumps(
            {
                "fetched": 50,
                "pending": [{"cursor": "7", "eventId": "e", "data": {"user_id": ["alice"]}}],
            }
        ),
        json.dumps({"fetched": 50, "pending": [{"data": {"message_id": "m0"}}]}),
    ],
)
def test_an_unreadable_inbox_holds_the_start_and_is_never_written_over(
    damage: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Unreadable, or read but without its highest id (never taken for 0).
    from kiro_crew.bot_channels import wecom_bot_id_tag

    monkeypatch.setattr(wecom_server, "INBOX_RETRY_S", 0.05)  # flake-ok: polled below
    state = tmp_path / "servers" / "wecom-momo"
    inbox = state / f"inbox-{wecom_bot_id_tag(BOT_ID)}.json"
    inbox.parent.mkdir(parents=True)
    inbox.write_text(damage, encoding="utf-8")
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
                # Not signed in, nothing shown or written while it cannot be read.
                assert fake.subscribes == 0 and await _pending(mcp) == []
                assert inbox.read_text(encoding="utf-8") == damage
                inbox.write_text(json.dumps({"fetched": 50}), encoding="utf-8")
                await _one_dm(fake, mcp, "m1")
                # Numbered above what the inbox saved: the host's cursor hides none.
                assert int((await poll(mcp, HARNESS, "0"))["cursor"]) > 50
        finally:
            await fake.stop()

    anyio.run(main)


def test_a_dm_with_no_msgid_is_named_by_its_request_id(tmp_path: Path) -> None:
    state = tmp_path / "servers" / "wecom-momo"

    async def main() -> None:
        fake = FakeWeCom()
        await fake.start()
        try:
            mcp = wecom_server.create_server(_env(state, fake.url))
            async with mcp.settings.lifespan(mcp):
                await _tool(mcp, "set_posting", HARNESS, allowed=True)
                body = text_body("", "hi")
                del body["msgid"]
                rid = await fake.callback(body)
                for _ in range(100):
                    events = await _pending(mcp)
                    if events:
                        break
                    await anyio.sleep(0.05)
                assert [e["data"]["message_id"] for e in events] == [f"req-{rid}"]
        finally:
            await fake.stop()

    anyio.run(main)


def test_a_cursor_past_the_feed_neither_drops_nor_skips_a_dm(tmp_path: Path) -> None:
    from kiro_crew.bot_channels import wecom_bot_id_tag

    state = tmp_path / "servers" / "wecom-momo"
    state.mkdir(parents=True)
    # Saved ahead of the feed: the next DM is numbered 6, well under 99.
    (state / f"inbox-{wecom_bot_id_tag(BOT_ID)}.json").write_text(
        json.dumps({"fetched": 5, "acked": {"momo": 99}, "pending": []}), encoding="utf-8"
    )

    async def main() -> None:
        fake = FakeWeCom()
        await fake.start()
        try:
            mcp = wecom_server.create_server(_env(state, fake.url))
            async with mcp.settings.lifespan(mcp):
                assert (await _one_dm(fake, mcp, "m1"))["data"]["message_id"] == "m1"
                # A host back with a cursor from another inbox: m1, which it never saw,
                # is neither acked away nor skipped.
                page = await poll(mcp, HARNESS, "500")
                assert [e["data"]["message_id"] for e in page["events"]] == ["m1"]
                await poll(mcp, HARNESS, page["cursor"])
                assert (await _one_dm(fake, mcp, "m2"))["data"]["message_id"] == "m2"
        finally:
            await fake.stop()

    anyio.run(main)


def test_the_queue_is_served_as_events_to_the_events_key_only(tmp_path: Path) -> None:
    from mcp.shared.exceptions import MCPError

    state = tmp_path / "servers" / "wecom-momo"

    async def main() -> None:
        fake = FakeWeCom()
        await fake.start()
        try:
            mcp = wecom_server.create_server(_env(state, fake.url))
            async with mcp.settings.lifespan(mcp):
                event = await _one_dm(fake, mcp, "m1")
                # The account each event names is the AI bot, outside its payload.
                assert event["_meta"]["io.kirocrew/workspace"] == BOT_ID
                with pytest.raises(MCPError):
                    await poll(mcp, MODEL, "0")
                assert "events_poll" not in {t.name for t in mcp._tool_manager.list_tools()}
        finally:
            await fake.stop()

    anyio.run(main)


def test_the_refused_ids_outlive_a_restart_less_any_listed_now(tmp_path: Path) -> None:
    # An Add restarts the server: the other refused senders stay on the row.
    state = tmp_path / "servers" / "wecom-momo"
    state.mkdir(parents=True)
    rows = [{"id": "bob", "at": 10.0}, {"id": "alice", "at": 11.0}, {"id": "bad id", "at": 1}]
    (state / wecom_server.STATUS_FILE).write_text(
        json.dumps({"state": "taken_over", "refused_senders": rows}), encoding="utf-8"
    )
    wecom_server.create_server(_env(state, "ws://127.0.0.1:1"))
    raw = json.loads((state / wecom_server.STATUS_FILE).read_text(encoding="utf-8"))
    # A start clears the takeover, and reads "connecting" until WeCom answers; alice
    # is listed now, so she is left out.
    assert raw["state"] == wecom_server.CONNECTING
    assert raw["refused_senders"] == [{"id": "bob", "at": 10.0}]


@pytest.mark.parametrize("wrote", [True, False])
def test_a_bot_id_changed_in_place_is_refused_and_signs_in_to_nothing(
    wrote: bool, tmp_path: Path
) -> None:
    # One entry name, two bot ids: the host's cursor for the name counts the first
    # one's messages, so the second never starts there and the row says why.
    state = tmp_path / "servers" / "wecom-hand"
    status_path = state / wecom_server.STATUS_FILE

    def status() -> str:
        try:
            return str(json.loads(status_path.read_text(encoding="utf-8"))["state"])
        except (OSError, ValueError, KeyError):
            return ""

    async def main() -> None:
        fake = FakeWeCom()
        fake.accept.add(("aib-2", SECRET))
        await fake.start()
        try:
            first = wecom_server.create_server(_env(state, fake.url))
            async with first.settings.lifespan(first):
                if wrote:
                    await _one_dm(fake, first, "m1")
                else:
                    # Nobody it hears wrote, so no inbox was saved: the folder is
                    # bound to its Bot ID all the same.
                    with anyio.fail_after(default_timeout()):
                        await fake.subscribed.wait()
            signed_in = fake.subscribes
            other = wecom_server.create_server(_env(state, fake.url, bot_id="aib-2"))
            async with other.settings.lifespan(other):
                await async_wait_until(
                    lambda: status() == wecom_server.BOT_ID_CHANGED, off_loop=True
                )
                assert await _pending(other) == [] and fake.subscribes == signed_in
        finally:
            await fake.stop()

    anyio.run(main)


@pytest.mark.parametrize("broken", ["{not json", "[1, 2]", "\udcff"])
def test_a_broken_status_file_is_written_again_at_the_start(broken: str, tmp_path: Path) -> None:
    # Not JSON, not a map, not UTF-8: it keeps nothing, so the start writes it whole.
    state = tmp_path / "servers" / "wecom-momo"
    state.mkdir(parents=True)
    path = state / wecom_server.STATUS_FILE
    path.write_bytes(broken.encode("utf-8", "surrogateescape"))
    wecom_server.create_server(_env(state, "ws://127.0.0.1:1"))
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["state"] == wecom_server.CONNECTING and raw["refused_senders"] == []


def test_a_status_file_that_cannot_be_read_is_not_written_over_at_the_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = tmp_path / "servers" / "wecom-momo"
    state.mkdir(parents=True)
    path = state / wecom_server.STATUS_FILE
    body = json.dumps({"state": "", "refused_senders": [{"id": "bob", "at": 10.0}]})
    path.write_text(body, encoding="utf-8")
    real = Path.read_text

    def unreadable(self: Path, *args: Any, **kwargs: Any) -> str:
        if self == path:
            raise PermissionError(13, "denied")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", unreadable)
    wecom_server.create_server(_env(state, "ws://127.0.0.1:1"))
    monkeypatch.setattr(Path, "read_text", real)
    assert path.read_text(encoding="utf-8") == body


def test_an_unreadable_status_keeps_its_refused_ids_until_it_can_be_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Unreadable at the start and at each state shown: never written over, so the ids
    # an earlier run kept come back once it reads again, with the new one.
    monkeypatch.setattr(wecom_server, "STATUS_RETRY_S", 0.05)  # flake-ok: polled below
    state = tmp_path / "servers" / "wecom-momo"
    state.mkdir(parents=True)
    path = state / wecom_server.STATUS_FILE
    path.write_text(
        json.dumps({"state": "", "refused_senders": [{"id": "bob", "at": 10.0}]}),
        encoding="utf-8",
    )
    real = Path.read_text
    blocked = {"on": True}

    def unreadable(self: Path, *args: Any, **kwargs: Any) -> str:
        if self == path and blocked["on"]:
            raise PermissionError(13, "denied")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", unreadable)

    def ids() -> list[str]:
        try:
            raw = json.loads(real(path, encoding="utf-8"))
        except (OSError, ValueError):
            return []
        return [r["id"] for r in raw.get("refused_senders", [])]

    async def main() -> None:
        fake = FakeWeCom()
        await fake.start()
        try:
            mcp = wecom_server.create_server(_env(state, fake.url))
            async with mcp.settings.lifespan(mcp):
                with anyio.fail_after(default_timeout()):
                    await fake.subscribed.wait()
                await fake.callback(text_body("m1", "hi", user="carol"))
                await anyio.sleep(0.2)  # flake-ok: proves nothing is written meanwhile
                assert ids() == ["bob"]
                blocked["on"] = False
                await async_wait_until(lambda: ids() == ["bob", "carol"], off_loop=True)
        finally:
            await fake.stop()

    anyio.run(main)
