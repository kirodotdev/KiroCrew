"""Unit tests for the bot messaging server's store and feed (``kirocrew_channel_bot_messaging``).

The server runs as its own process and core never imports it; these tests import
the server package directly, as ``test/channel_slack/`` does the Slack server's.
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from kirocrew_channel_bot_messaging.feed import (
    LEGACY_NAME,
    MEMBER_CHANGED,
    MESSAGE_POSTED,
    PAGE,
    PREVIEW_MAX,
    REACTION_ADDED,
    TYPED_NAMES,
    Feed,
)
from kirocrew_channel_bot_messaging.store import Store, StoreError

#: Kiro Crew's events shim (``channel_host/shim.py`` ``_FIELDS``) drops an event
#: without these string fields. Copied, since this package imports no kiro_crew.
SHIM_FIELDS = {
    LEGACY_NAME: ("channel_type", "conversation_id", "message_id", "user_id", "text"),
}


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    """A store with one channel of two bots and a person, closed after the test."""
    s = Store(tmp_path / "bot_messaging.db")
    try:
        s.append("c1", "channel.created", "ui", {"title": "One"})
        for member, kind in (("momo", "bot"), ("rusty", "bot"), ("zezhen", "person")):
            s.append("c1", "member.added", "ui", {"member": member, "kind": kind})
        yield s
    finally:
        s.close()


def _post(s: Store, by: str, text: str = "hi") -> int:
    return s.append("c1", "message.posted", by, {"text": text, "thread": ""})


def test_events_take_insert_only(store: Store) -> None:
    s = store
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        s.db.execute("UPDATE events SET data = '{}'")
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        s.db.execute("DELETE FROM events")
    assert s.last_seq() == 4


def test_views_fold_members_edits_and_reactions(store: Store) -> None:
    s = store
    mid = _post(s, "zezhen", "first")
    s.append("c1", "message.updated", "zezhen", {"message_id": mid, "text": "second"})
    s.append("c1", "reaction.added", "momo", {"message_id": mid, "emoji": "eyes"})
    s.append("c1", "reaction.added", "rusty", {"message_id": mid, "emoji": "eyes"})
    s.append("c1", "reaction.removed", "rusty", {"message_id": mid, "emoji": "eyes"})
    s.append("c1", "member.removed", "ui", {"member": "rusty"})
    [msg] = s.history("c1", 10)
    assert (msg["text"], msg["edited"], msg["user"]) == ("second", True, "zezhen")
    assert msg["reactions"] == [{"name": "eyes", "users": ["momo"], "count": 1}]
    assert [m["id"] for m in s.members("c1")] == ["momo", "zezhen"]
    assert s.member_kind("c1", "rusty") is None
    assert s.channels_of("momo", "bot") == [{"id": "c1", "title": "One", "member_count": 2}]


def test_a_failed_check_writes_nothing(store: Store) -> None:
    s = store

    def refuse() -> None:
        raise StoreError("no")

    with pytest.raises(StoreError):
        s.append("c1", "message.posted", "x", {"text": "t"}, refuse)
    assert s.last_seq() == 4


def test_two_processes_can_open_and_write_the_same_file(store: Store, tmp_path: Path) -> None:
    a = store
    assert a.db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    errors: list[BaseException] = []

    def write(by: str) -> None:
        # Its own connection, as a second process would have.
        s = Store(tmp_path / "bot_messaging.db")
        try:
            for _ in range(50):
                _post(s, by)
        except BaseException as exc:  # noqa: BLE001 - reported below
            errors.append(exc)
        finally:
            s.close()

    threads = [threading.Thread(target=write, args=(n,)) for n in ("momo", "rusty")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert len(a.history("c1", 200)) == 100
    assert a.last_seq() == 104


def test_feed_events_follow_sep_3415_and_skip_the_bot_itself(store: Store) -> None:
    s = store
    mine = _post(s, "momo")
    theirs = _post(s, "zezhen", "x" * (PREVIEW_MAX + 10))
    s.append("c1", "reaction.added", "zezhen", {"message_id": mine, "emoji": "tada"})
    feed = Feed(s, "acct")
    evs, last = feed.visible("momo", 0, TYPED_NAMES, False)
    assert last == s.last_seq()
    by_name = {e["name"]: e for e in evs}
    assert set(by_name) == {MEMBER_CHANGED, MESSAGE_POSTED, REACTION_ADDED}
    posted = by_name[MESSAGE_POSTED]
    assert set(posted) == {"eventId", "name", "timestamp", "data", "cursor"}
    assert posted["eventId"] == f"bot-messaging:acct:{theirs}"
    d = posted["data"]
    assert (d["user_id"], d["sender_kind"], d["message_id"]) == ("zezhen", "person", str(theirs))
    assert len(d["text"]) == PREVIEW_MAX and d["truncated"] == "true"
    assert all(isinstance(v, str) for e in evs for v in e["data"].values())
    assert by_name[REACTION_ADDED]["data"]["message_id"] == str(mine)


def test_membership_is_read_at_the_event_itself(store: Store) -> None:
    s = store
    s.append("c1", "member.removed", "ui", {"member": "rusty"})
    after_leaving = _post(s, "zezhen", "you are gone")
    s.append("c1", "member.added", "ui", {"member": "rusty", "kind": "bot"})
    back = _post(s, "zezhen", "welcome back")
    evs, _ = Feed(s, "a").visible("rusty", 4, TYPED_NAMES, False)
    seen = [(e["name"], e["data"].get("change", ""), e["data"]["message_id"]) for e in evs]
    assert seen == [
        (MEMBER_CHANGED, "removed", ""),
        (MEMBER_CHANGED, "added", ""),
        (MESSAGE_POSTED, "", str(back)),
    ]
    assert str(after_leaving) not in [e["data"]["message_id"] for e in evs]


def test_legacy_name_passes_the_shims_shape_check(store: Store) -> None:
    s = store
    mid = _post(s, "zezhen")
    s.append("c1", "reaction.added", "zezhen", {"message_id": mid, "emoji": "eyes"})
    evs, _ = Feed(s, "a").visible("momo", 0, TYPED_NAMES, True)
    assert {e["name"] for e in evs} == {LEGACY_NAME}
    for e in evs:
        assert e["cursor"].isdigit()
        assert all(isinstance(e["data"].get(k), str) for k in SHIM_FIELDS[e["name"]])


def test_a_page_stops_the_cursor_at_its_last_event(store: Store) -> None:
    s = store
    for _ in range(PAGE + 5):
        _post(s, "zezhen")
    evs, last = Feed(s, "a").visible("momo", 4, frozenset({MESSAGE_POSTED}), False)
    assert len(evs) == PAGE
    assert last == int(evs[-1]["cursor"])
