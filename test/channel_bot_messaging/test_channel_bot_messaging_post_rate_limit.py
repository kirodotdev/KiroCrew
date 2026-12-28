"""Bot post rate limit in ``Writer.post`` (issue #61135)."""

from __future__ import annotations

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from kirocrew_channel_bot_messaging.common import (
    BOT_POST_WINDOW_SECONDS,
    MAX_BOT_POSTS_PER_WINDOW,
    Writer,
)


class _FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now


class _FakeStore:
    def __init__(self) -> None:
        self.members: dict[tuple[str, str], str] = {}
        self.homes: dict[str, str] = {}
        self.seq = 0
        self.posted: list[tuple[str, str, str]] = []

    def member_kind(self, conversation: str, member: str) -> str | None:
        return self.members.get((conversation, member))

    def home_of(self, conversation: str) -> str | None:
        return self.homes.get(conversation)

    def append(self, channel, type_, by, data, check=None) -> int:
        if check is not None:
            check()
        self.seq += 1
        self.posted.append((channel, by, data["text"]))
        return self.seq


def _make_writer(clock: _FakeClock) -> tuple[Writer, _FakeStore, list[int]]:
    store = _FakeStore()
    wakes: list[int] = []
    writer = Writer(store, None, lambda: wakes.append(1), clock=clock)  # type: ignore[arg-type]
    return writer, store, wakes


def test_bot_is_capped_at_default_window_and_wait_seconds_are_reported() -> None:
    clock = _FakeClock(1000.0)
    writer, store, _ = _make_writer(clock)
    store.members[("team", "bot-a")] = "bot"

    for i in range(MAX_BOT_POSTS_PER_WINDOW):
        writer.post("team", "bot-a", "bot", f"msg {i}")
        clock.now += 10.0

    # Window is 3600s; oldest post was at t=1000.0, current time is t=1200.0 -> wait 3400s.
    with pytest.raises(ToolError, match="3400 seconds"):
        writer.post("team", "bot-a", "bot", "one too many")

    assert len(store.posted) == MAX_BOT_POSTS_PER_WINDOW

    # Advancing past the oldest post's window frees one slot.
    clock.now = 1000.0 + BOT_POST_WINDOW_SECONDS
    writer.post("team", "bot-a", "bot", "allowed again")
    assert len(store.posted) == MAX_BOT_POSTS_PER_WINDOW + 1

    # Second-oldest post was at t=1010.0 -> wait 10s.
    with pytest.raises(ToolError, match="10 seconds"):
        writer.post("team", "bot-a", "bot", "blocked again")


def test_limit_is_per_bot_and_people_are_unlimited() -> None:
    clock = _FakeClock(500.0)
    writer, store, _ = _make_writer(clock)
    store.members[("team", "bot-a")] = "bot"
    store.members[("team", "bot-b")] = "bot"
    store.members[("team", "alice")] = "person"

    for i in range(MAX_BOT_POSTS_PER_WINDOW):
        writer.post("team", "bot-a", "bot", f"a-{i}")

    with pytest.raises(ToolError, match="seconds"):
        writer.post("team", "bot-a", "bot", "a-over")

    # Another Bot has its own independent window.
    writer.post("team", "bot-b", "bot", "b-0")

    # People are never counted or rate-limited.
    for i in range(MAX_BOT_POSTS_PER_WINDOW + 5):
        writer.post("team", "alice", "person", f"p-{i}")


def test_rejected_posts_do_not_consume_bot_quota() -> None:
    clock = _FakeClock(100.0)
    writer, store, _ = _make_writer(clock)
    store.members[("team", "bot-a")] = "bot"
    store.homes[("home-gone")] = "gone"

    for _ in range(5):
        with pytest.raises(ToolError):
            writer.post("other", "bot-a", "bot", "not a member")
        with pytest.raises(ToolError):
            writer.post("home-gone", "bot-a", "bot", "nobody home")

    for i in range(MAX_BOT_POSTS_PER_WINDOW):
        writer.post("team", "bot-a", "bot", f"ok-{i}")

    with pytest.raises(ToolError, match="seconds"):
        writer.post("team", "bot-a", "bot", "over")
