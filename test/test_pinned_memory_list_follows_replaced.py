"""``pinned_memory`` op=list names a replaced pinned lesson as the next send sends it.

A lesson a chat pinned and that a later lesson replaced (``superseded_by``) is still
sent after the next compaction: the send follows it to the live lesson that replaced
it. The listing says the same, under the pinned id, rather than marking the pin dead,
or the agent unpins the corrected rule it is still sent. A pinned lesson removed with
no live replacement still lists as not live, as the send drops it.
"""

from __future__ import annotations

import pytest
from test_pinned_memory import _KEY, _pin_now, _route_call, world  # noqa: F401  (fixture)

from kiro_crew import pinned_memory as pm
from kiro_crew.mcp_tools import learn

_NEW = "Run the tests before you push to the main branch of this repository"


def test_a_replaced_pinned_lesson_lists_as_the_lesson_the_next_send_sends(
    world,  # noqa: F811
    monkeypatch,
):
    store = world.store("")
    old = store.write_lesson("Run the tests before you push", "knowledge", None, "user_explicit")
    _pin_now(world, "directive", old.key)
    # A later learn_add whose rule contains the pinned one replaces it in the store.
    new = store.write_lesson(_NEW, "knowledge", None, "user_explicit")
    assert new.superseded == ("Run the tests before you push",)

    listing = _route_call(world, monkeypatch, {"op": "list"})
    (row,) = listing["pins"]
    text = learn._pin_answer("list", listing)
    assert row["live"] is True, text
    assert _NEW in row["text"], text
    assert "(no longer live)" not in text
    # Listed under the stored reference, so op=unpin with it still finds the pin, and
    # the list wrote nothing: the next compaction moves the pin and sends the new rule.
    assert row["id"] == old.key
    assert [p.id for p in pm.load(_KEY).pins] == [old.key]
    assert _NEW in pm.compaction_block(_KEY)
    assert [p.id for p in pm.load(_KEY).pins] == [new.key]


def test_a_replaced_lesson_left_out_for_size_lists_its_successor(
    world,  # noqa: F811
    monkeypatch,
):
    store = world.store("")
    old = store.write_lesson("Run the tests before you push", "knowledge", None, "user_explicit")
    _pin_now(world, "directive", old.key)
    new = store.write_lesson(_NEW, "knowledge", None, "user_explicit")
    # A block too small for the replacement: the send leaves it out and names it.
    monkeypatch.setattr(pm, "HARD_CHARS", len(_NEW) - 1)

    (row,) = _route_call(world, monkeypatch, {"op": "list"})["pins"]
    assert (row["id"], row["live"]) == (old.key, True)
    assert _NEW in row["text"]
    left_out = pm.compaction_block(_KEY).split("Pinned but not sent")[1]
    assert f"[directive {new.key}]" in left_out


def test_a_lesson_replaced_twice_lists_as_the_live_one(world, monkeypatch):  # noqa: F811
    store = world.store("")
    a = store.write_lesson("Always ask before pushing", "knowledge", None, "user_explicit")
    b = store.write_lesson("Never push without review", "knowledge", None, "user_explicit")
    c = store.write_lesson("Push only after two approvals", "knowledge", None, "user_explicit")
    _pin_now(world, "directive", a.key)
    assert store.delete_semantic(a.key, "user_explicit", superseded_by=b.key)
    assert store.delete_semantic(b.key, "user_explicit", superseded_by=c.key)

    (row,) = _route_call(world, monkeypatch, {"op": "list"})["pins"]
    assert (row["id"], row["live"]) == (a.key, True)
    assert "Push only after two approvals" in row["text"]
    # The listed id is the one the pin is kept under, so unpin with it finds the pin.
    unpin = {"op": "unpin", "kind": "directive", "id": row["id"]}
    assert _route_call(world, monkeypatch, unpin)["outcome"] == "unpinned"
    assert pm.load(_KEY).pins == ()


def test_two_pins_replaced_by_one_lesson_both_list_it(world, monkeypatch):  # noqa: F811
    store = world.store("")
    a = store.write_lesson("Always ask before pushing", "knowledge", None, "user_explicit")
    b = store.write_lesson("Never push on a Friday", "knowledge", None, "user_explicit")
    c = store.write_lesson("Push only after two approvals", "knowledge", None, "user_explicit")
    _pin_now(world, "directive", a.key)
    _pin_now(world, "directive", b.key)
    assert store.delete_semantic(a.key, "user_explicit", superseded_by=c.key)
    assert store.delete_semantic(b.key, "user_explicit", superseded_by=c.key)

    rows = _route_call(world, monkeypatch, {"op": "list"})["pins"]
    # The send moves the first pin there and drops the second, whose rule that pin
    # now carries: both rows name the one lesson sent.
    assert [(row["id"], row["live"]) for row in rows] == [(a.key, True), (b.key, True)]
    assert all("Push only after two approvals" in row["text"] for row in rows)
    pm.compaction_block(_KEY)
    assert [p.id for p in pm.load(_KEY).pins] == [c.key]


@pytest.mark.parametrize("successor", ["none", "loop"])
def test_a_pinned_lesson_with_no_live_replacement_lists_as_no_longer_live(
    world,  # noqa: F811
    monkeypatch,
    successor: str,
):
    store = world.store("")
    old = store.write_lesson("Always ask before pushing", "knowledge", None, "user_explicit")
    _pin_now(world, "directive", old.key)
    if successor == "none":
        assert store.delete_semantic(old.key, "user_explicit")
    else:
        b = store.write_lesson("Never push without review", "knowledge", None, "user_explicit")
        assert store.delete_semantic(old.key, "user_explicit", superseded_by=b.key)
        assert store.delete_semantic(b.key, "user_explicit", superseded_by=old.key)

    listing = _route_call(world, monkeypatch, {"op": "list"})
    assert listing["pins"] == [{"kind": "directive", "id": old.key, "live": False, "text": ""}]
    assert f"[directive {old.key}] (no longer live)" in learn._pin_answer("list", listing)
    # The send drops it as deleted, as the listing said.
    assert pm.compaction_block(_KEY) == ""
    assert world.log.notices() == [pm.SAID_DELETED]


def test_a_replaced_lesson_whose_successor_is_pinned_lists_that_lesson(
    world,  # noqa: F811
    monkeypatch,
):
    store = world.store("")
    old = store.write_lesson("Always ask before pushing", "knowledge", None, "user_explicit")
    new = store.write_lesson("Never push without review", "knowledge", None, "user_explicit")
    _pin_now(world, "directive", old.key)
    _pin_now(world, "directive", new.key)
    assert store.delete_semantic(old.key, "user_explicit", superseded_by=new.key)

    listing = _route_call(world, monkeypatch, {"op": "list"})
    by_id = {row["id"]: row for row in listing["pins"]}
    # The next send drops the old pin and keeps the new one, which carries its rule.
    assert by_id[old.key]["live"] is True and by_id[new.key]["live"] is True
    assert by_id[old.key]["text"] == by_id[new.key]["text"]
    pm.compaction_block(_KEY)
    assert [p.id for p in pm.load(_KEY).pins] == [new.key]
