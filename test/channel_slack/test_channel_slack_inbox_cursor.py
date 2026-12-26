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


def test_a_cursor_past_the_feed_skips_no_later_message(tmp_path: Path) -> None:
    """A host cursor ahead of what the inbox fetched (one kept from an inbox that is
    gone) neither sticks as the ack nor hides the next message."""
    box = _inbox(tmp_path)
    box.events = [box._event(_update(n)) for n in (1, 2)]
    box.fetched = 2
    events = ChannelEvents(InboxSource(box, "T1"), lambda ctx: "momo")

    async def poll(cursor: str) -> dict[str, Any]:
        return await events._poll(None, _SubParams(name="message.received", cursor=cursor))

    async def run() -> list[str]:
        page = await poll("50")
        assert box.acked["momo"] <= box.fetched
        box.events.append(box._event(_update(3)))
        box.fetched = 3
        return [e["data"]["message_id"] for e in (await poll(page["cursor"]))["events"]]

    assert anyio.run(run) == ["m3"]


def test_a_saved_ack_past_the_feed_starts_at_the_feed(tmp_path: Path) -> None:
    (tmp_path / "inbox.json").write_text(
        json.dumps({"fetched": 2, "acked": {"momo": 99}}), encoding="utf-8"
    )
    assert _inbox(tmp_path).acked == {"momo": 2}
