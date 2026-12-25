"""Unit tests for the bot messaging server's store and feed (``kirocrew_channel_bot_messaging``).

The server runs as its own process and core never imports it; these tests import
the server package directly, as ``test/channel_slack/`` does the Slack server's.
"""

from __future__ import annotations

import sqlite3
import sys
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from kirocrew_channel_bot_messaging.feed import (
    LEGACY_NAME,
    MEMBER_CHANGED,
    MESSAGE_POSTED,
    PAGE,
    REACTION_ADDED,
    TYPED_NAMES,
    Feed,
)
from kirocrew_channel_bot_messaging.posture import PostureGate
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


def test_a_channel_and_its_roster_are_written_together_or_not_at_all(store: Store) -> None:
    s = store
    before = s.last_seq()

    def refuse() -> None:
        raise StoreError("no")

    with pytest.raises(StoreError):
        s.append_all("c2", [("channel.created", "ui", {"title": ""})], refuse)
    assert s.last_seq() == before and s.channel("c2") is None
    events = [
        ("channel.created", "ui", {"title": "Two"}),
        ("member.added", "ui", {"member": "zezhen", "kind": "person"}),
        ("member.added", "ui", {"member": "momo", "kind": "bot"}),
    ]
    assert len(s.append_all("c2", events)) == 3
    assert [m["id"] for m in s.members("c2")] == ["momo", "zezhen"]


def test_a_repeated_reaction_writes_one_event(store: Store) -> None:
    # A retried PUT, or a Bot reacting twice, would start a second Bot turn.
    s = store
    mid = _post(s, "zezhen", "first")
    before = s.last_seq()
    assert s.react("c1", "zezhen", mid, "eyes", True) is True
    assert s.react("c1", "zezhen", mid, "eyes", True) is False
    assert s.last_seq() == before + 1
    assert s.react("c1", "zezhen", mid, "eyes", False) is True
    assert s.react("c1", "zezhen", mid, "eyes", False) is False
    assert s.react("momo", "zezhen", mid, "tada", False) is False
    assert s.last_seq() == before + 2
    [msg] = s.history("c1", 10)
    assert msg["reactions"] == []

    def refuse() -> None:
        raise StoreError("no")

    with pytest.raises(StoreError):
        s.react("c1", "zezhen", mid, "eyes", True, refuse)
    assert s.last_seq() == before + 2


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
    assert s.channels_of("momo", "bot") == [
        {"id": "c1", "title": "One", "member_count": 2, "home_of": ""}
    ]


def test_a_home_channel_names_its_bot_and_its_peoples_names(tmp_path: Path) -> None:
    s = Store(tmp_path / "home.db")
    try:
        s.append("home-momo", "channel.created", "ui", {"title": "", "home_of": "momo"})
        s.append("home-momo", "member.added", "ui", {"member": "momo", "kind": "bot"})
        s.append(
            "home-momo", "member.added", "ui", {"member": "p-1", "kind": "person", "name": "Joe"}
        )
        assert s.home_of("home-momo") == "momo"
        assert s.home_of("nowhere") == ""
        assert s.member_names("home-momo") == {"p-1": "Joe"}
        assert s.channels_of("momo", "bot")[0]["home_of"] == "momo"
        feed = Feed(s, "default")
        mid = s.append("home-momo", "message.posted", "p-1", {"text": "hi", "thread": ""})
        [row] = s.events_after(mid - 1, 1)
        ev = feed.occurrence(row, "momo", False)
        assert ev is not None and ev["data"]["home_of"] == "momo"
    finally:
        s.close()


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
    long_text = "word " * 2_000
    theirs = _post(s, "zezhen", long_text)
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
    # Whole: the host scrubs it all before it cuts what the Bot reads.
    assert d["text"] == long_text and "truncated" not in d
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


#: A posture gate that answers a scrub line with Kiro Crew's own scrub
#: (``channel_host/scrub_gate.py``), as ``posture --serve`` does.
SCRUB_GATE = (
    "import json, sys\n"
    "sys.path.insert(0, sys.argv[1])\n"
    "from kiro_crew.channel_host import scrub_gate\n"
    "for line in sys.stdin:\n"
    "    print(json.dumps(scrub_gate.answer(json.loads(line), len(line))), flush=True)\n"
)


def test_the_posture_gate_scrubs_history_and_fails_closed(tmp_path: Path) -> None:
    # read_history hands a Bot what people wrote; a pasted credential must not
    # reach it unscrubbed, as it does not in the delivered turn.
    from kiro_crew.testing.synthetic_credentials import github_classic

    src = str(Path(__file__).resolve().parents[2] / "src")
    script = tmp_path / "gate.py"
    script.write_text(SCRUB_GATE, encoding="utf-8")
    gate = PostureGate({"argv": [sys.executable, str(script), src], "env": {}})
    token = github_classic()
    try:
        got = gate.scrub({"messages": [{"user": "zezhen", "text": f"key {token}"}]})
        assert got is not None
        [msg] = got["messages"]
        assert msg["user"] == "zezhen" and token not in msg["text"]
    finally:
        if gate._proc is not None:
            gate._proc.kill()
            gate._proc.wait()
    silent = tmp_path / "silent.py"
    silent.write_text("import sys\nfor line in sys.stdin:\n    print('{}', flush=True)\n")
    refusing = PostureGate({"argv": [sys.executable, str(silent)], "env": {}})
    try:
        assert refusing.scrub({"messages": []}) is None
    finally:
        if refusing._proc is not None:
            refusing._proc.kill()
            refusing._proc.wait()


def test_a_mention_right_after_cjk_text_names_the_bot() -> None:
    # The page completes "確認して@mo" to "確認して@momo"; the Bot must hear it.
    from kirocrew_channel_bot_messaging.feed import mentions

    assert mentions("確認して@momo", "momo")
    assert mentions("@momo確認して", "momo")
    assert mentions("hi @Momo, look", "momo")
    assert not mentions("mail a@momo", "momo")
    assert not mentions("@momox", "momo")
    assert not mentions("@@momo", "momo")
    # A non-ASCII letter that case-folds to an ASCII one is no part of the id.
    assert mentions("İ@momo", "momo")
    assert mentions("@momoİ", "momo")


def test_a_stop_poll_gets_no_events_and_no_error(store: Store) -> None:
    # The host's shim asks for Stop presses while a message is held; an unknown
    # name would be a tool error that ends its connection.
    from kirocrew_channel_bot_messaging.feed import names_for

    assert names_for("message.stop") == (frozenset(), False)
    _post(store, "zezhen", "hi")
    evs, _ = Feed(store, "a").visible("momo", 0, names_for("message.stop")[0], False)
    assert evs == []


def test_a_timeline_page_above_a_row_holds_only_older_rows(store: Store) -> None:
    s = store
    ids = [_post(s, "zezhen", f"m{n}") for n in range(5)]
    latest = s.timeline("c1", 3)
    assert [r["text"] for r in latest] == ["m2", "m3", "m4"]
    older = s.timeline("c1", 3, before=int(latest[0]["message_id"]))
    assert [r["message_id"] for r in older][-2:] == [str(ids[0]), str(ids[1])]
    assert all(int(r["message_id"]) < ids[2] for r in older)
    # Each message keeps its text and reactions on an older page too.
    assert [r["text"] for r in older if not r["system"]] == ["m0", "m1"]


def test_a_mentions_only_bot_hears_reactions_on_its_own_messages_only(store: Store) -> None:
    s = store
    s.append("c1", "listen.set", "ui", {"bot": "rusty", "mode": "mentions"})
    theirs = _post(s, "zezhen", "hi all")
    mine = _post(s, "rusty", "done")
    s.react("c1", "zezhen", theirs, "eyes", True)
    s.react("c1", "zezhen", mine, "tada", True)
    evs, _ = Feed(s, "a").visible("rusty", 0, TYPED_NAMES, False)
    reacted = [e["data"]["message_id"] for e in evs if e["name"] == REACTION_ADDED]
    assert reacted == [str(mine)]
    # A Bot that hears everything still gets both.
    evs, _ = Feed(s, "a").visible("momo", 0, TYPED_NAMES, False)
    assert len([e for e in evs if e["name"] == REACTION_ADDED]) == 2


def test_a_stored_sender_kind_names_only_an_app_never_a_person(store: Store) -> None:
    s = store
    s.append(
        "c1", "message.posted", "app:bridge", {"text": "a", "thread": "", "sender_kind": "app"}
    )
    # A row a Bot wrote into the file itself cannot pass for a person's.
    s.append("c1", "message.posted", "rusty", {"text": "b", "thread": "", "sender_kind": "person"})
    evs, _ = Feed(s, "a").visible("momo", 4, frozenset({MESSAGE_POSTED}), False)
    assert [e["data"]["sender_kind"] for e in evs] == ["app", "bot"]


def test_one_message_per_origin_is_found_in_its_own_channel(store: Store) -> None:
    s = store
    data = {"text": "x", "thread": "", "sender_kind": "external", "origin": "o-1"}
    seq = s.append("c1", "message.posted", "app:bridge", {**data, "sender_name": "Ana"})
    assert s.by_origin("c1", "o-1") == seq
    assert s.by_origin("c1", "o-2") is None and s.by_origin("c2", "o-1") is None
    msg = s.message("c1", seq)
    assert msg is not None and (msg["origin"], msg["sender_name"]) == ("o-1", "Ana")
