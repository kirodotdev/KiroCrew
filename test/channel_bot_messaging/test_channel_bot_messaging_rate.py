"""A Bot's posts are capped per hour; a person's are not (``Writer.post``, #61135).

The clock is frozen: the ``time`` name in ``common`` and ``store`` is replaced by a
clock the test moves, so no test sleeps and no other module's clock changes.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from kirocrew_channel_bot_messaging import common
from kirocrew_channel_bot_messaging import store as store_module
from kirocrew_channel_bot_messaging.guard import Keys
from kirocrew_channel_bot_messaging.store import Store

LIMIT = 20
WINDOW = 3600.0


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    c = Clock()
    fake = SimpleNamespace(time=c)
    monkeypatch.setattr(common, "time", fake, raising=False)
    monkeypatch.setattr(store_module, "time", fake)
    return c


@pytest.fixture
def store(tmp_path: Path, clock: Clock) -> Iterator[Store]:
    s = Store(tmp_path / "bot_messaging.db")
    try:
        s.append("c1", "channel.created", "ui", {"title": "One"})
        for member, kind in (("momo", "bot"), ("rusty", "bot"), ("zezhen", "person")):
            s.append("c1", "member.added", "ui", {"member": member, "kind": kind})
        yield s
    finally:
        s.close()


@pytest.fixture
def writer(store: Store) -> common.Writer:
    return common.Writer(store, Keys({}, {}), lambda: None)


def _fill(w: common.Writer, clock: Clock, bot: str = "momo") -> None:
    for i in range(LIMIT):
        w.post("c1", bot, "bot", f"m{i}")
        clock.now += 1.0


def test_cap_is_the_chosen_default() -> None:
    assert (common.BOT_POST_LIMIT, common.BOT_POST_WINDOW) == (LIMIT, WINDOW)


def test_post_past_the_cap_is_refused_with_the_wait(writer: common.Writer, clock: Clock) -> None:
    _fill(writer, clock)  # posts at t=1000..1019, now t=1020
    last = writer.store.last_seq()
    with pytest.raises(ToolError, match=r"momo posted 20 messages .* try again in 3580 seconds"):
        writer.post("c1", "momo", "bot", "one more")
    assert writer.store.last_seq() == last  # nothing written


def test_person_and_other_bot_are_not_held(writer: common.Writer, clock: Clock) -> None:
    _fill(writer, clock)
    writer.post("c1", "rusty", "bot", "mine is my own count")  # after momo's post
    for i in range(LIMIT + 5):
        writer.post("c1", "zezhen", "person", f"p{i}")


def test_answer_to_a_person_passes_at_the_cap(writer: common.Writer, clock: Clock) -> None:
    """A Bot answers a person only with send_message, so a person is never left unanswered."""
    _fill(writer, clock)
    for i in range(3):
        writer.post("c1", "zezhen", "person", f"question {i}")
        writer.post("c1", "momo", "bot", f"answer {i}")
    with pytest.raises(ToolError, match="try again in"):
        writer.post("c1", "momo", "bot", "a second post with no person in between")


def test_both_bots_answer_one_question_at_the_cap(writer: common.Writer, clock: Clock) -> None:
    """One person post wakes both Bots; the second answer is not held by the first."""
    _fill(writer, clock, "momo")
    _fill(writer, clock, "rusty")
    writer.post("c1", "zezhen", "person", "@rusty and @momo?")
    writer.post("c1", "momo", "bot", "momo answers")
    writer.post("c1", "rusty", "bot", "rusty answers too")
    with pytest.raises(ToolError, match="rusty posted 20"):
        writer.post("c1", "rusty", "bot", "and once more")


def test_answers_do_not_use_the_allowance(writer: common.Writer, clock: Clock) -> None:
    for i in range(LIMIT + 5):
        writer.post("c1", "zezhen", "person", f"question {i}")
        writer.post("c1", "momo", "bot", f"answer {i}")
        clock.now += 1.0
    _fill(writer, clock)  # all 20 of its own posts still pass
    with pytest.raises(ToolError, match="momo posted 20"):
        writer.post("c1", "momo", "bot", "the 21st of its own")


def test_a_person_who_left_still_gets_the_answer(
    writer: common.Writer, store: Store, clock: Clock
) -> None:
    _fill(writer, clock)
    writer.post("c1", "zezhen", "person", "bye, but answer me")
    store.append("c1", "member.removed", "ui", {"member": "zezhen"})
    writer.post("c1", "momo", "bot", "answered")


def test_post_after_the_window_passes(writer: common.Writer, clock: Clock) -> None:
    _fill(writer, clock)
    clock.now = 1000.0 + WINDOW  # the first post leaves the window
    writer.post("c1", "momo", "bot", "back")
    with pytest.raises(ToolError, match="try again in 1 seconds"):
        writer.post("c1", "momo", "bot", "too soon")


def test_refused_post_does_not_count(writer: common.Writer, clock: Clock) -> None:
    for i in range(LIMIT - 1):
        writer.post("c1", "momo", "bot", f"m{i}")
    with pytest.raises(ToolError, match="text is empty"):
        writer.post("c1", "momo", "bot", "   ")
    with pytest.raises(ToolError, match="not a member"):
        writer.post("c2", "momo", "bot", "elsewhere")
    writer.post("c1", "momo", "bot", "the 20th")


def test_a_new_server_keeps_the_count(writer: common.Writer, store: Store, clock: Clock) -> None:
    """Adding a Bot restarts the server, which builds a new Writer on the same store."""
    _fill(writer, clock)
    again = common.Writer(store, Keys({}, {}), lambda: None)
    with pytest.raises(ToolError, match="try again in"):
        again.post("c1", "momo", "bot", "after a restart")


def test_an_old_question_still_gets_its_answer(
    writer: common.Writer, store: Store, clock: Clock
) -> None:
    store.append("c2", "channel.created", "ui", {"title": "Two"})
    store.append("c2", "member.added", "ui", {"member": "momo", "kind": "bot"})
    writer.post("c1", "zezhen", "person", "asked long ago")
    clock.now += 2 * WINDOW
    for i in range(LIMIT):
        writer.post("c2", "momo", "bot", f"elsewhere {i}")
        clock.now += 1.0
    writer.post("c1", "momo", "bot", "the late answer")


def test_rows_from_before_the_cap_are_not_counted(store: Store, writer: common.Writer) -> None:
    for i in range(LIMIT):  # what main's Writer.post wrote: no ``counted``
        store.append("c1", "message.posted", "momo", {"text": f"old {i}", "thread": ""})
    writer.post("c1", "momo", "bot", "first counted post")


def test_a_person_with_a_bot_id_elsewhere_does_not_use_it_up(
    writer: common.Writer, store: Store, clock: Clock
) -> None:
    store.append("c2", "channel.created", "ui", {"title": "Two"})
    store.append("c2", "member.added", "ui", {"member": "zezhen", "kind": "bot"})
    for i in range(LIMIT):
        writer.post("c1", "zezhen", "person", f"p{i}")
    writer.post("c2", "zezhen", "bot", "my own first post")
