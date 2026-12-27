"""The Slack server's queue never acks or starts past what it fetched."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import anyio

from kirocrew_channel_kit.events import ChannelEvents, _SubParams
from kirocrew_channel_kit.inbox import Inbox
from kirocrew_channel_slack.events import InboxSource


def _update(n: int) -> dict[str, Any]:
    message = {
        "message_id": f"m{n}",
        "conversation": "C1",
        "user": "alice",
        "text": f"t{n}",
        "ts": 0,
    }
    return {"update_id": n, "message": message}


def _inbox(tmp_path: Path) -> Inbox:
    async def fetch(offset: int) -> list[dict[str, Any]]:
        return []

    return Inbox("slack", "main", fetch, {"momo": ["alice"]}, tmp_path / "inbox.json")


def test_a_cursor_past_the_feed_drops_and_skips_no_message(tmp_path: Path) -> None:
    """A host cursor ahead of what the inbox fetched (one kept from an inbox that is
    gone) is not taken as an ack: the queued messages it never saw still arrive, and so
    does the next one."""
    box = _inbox(tmp_path)
    box.events = [box._event(_update(n)) for n in (1, 2)]
    box.fetched = 2
    events = ChannelEvents(InboxSource(box, "T1"), lambda ctx: "momo")

    async def poll(cursor: str) -> dict[str, Any]:
        return await events._poll(None, _SubParams(name="message.received", cursor=cursor))

    async def run() -> list[list[str]]:
        page = await poll("50")
        assert "momo" not in box.acked
        box.events.append(box._event(_update(3)))
        box.fetched = 3
        later = await poll(page["cursor"])
        return [[e["data"]["message_id"] for e in p["events"]] for p in (page, later)]

    assert anyio.run(run) == [["m1", "m2"], ["m3"]]


def test_a_saved_ack_past_the_feed_is_dropped(tmp_path: Path) -> None:
    (tmp_path / "inbox.json").write_text(
        json.dumps({"fetched": 2, "acked": {"momo": 99, "rusty": 1}}), encoding="utf-8"
    )
    assert _inbox(tmp_path).acked == {"rusty": 1}
