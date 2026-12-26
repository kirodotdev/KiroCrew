"""A message with a time: the state table of the inbox provider, over a file and over HTTP."""

from __future__ import annotations

import contextlib
import math
import sqlite3
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from portable_inbox_helpers import (  # noqa: F401 -- fixtures
    EVENT,
    Clock,
    account_fixture,
    clock_fixture,
    fault,
    held,
    store_fixture,
    unread,
)

from kiro_crew.channel_host import inbox_worker
from kiro_crew.portable_events import http as service
from kiro_crew.portable_events import store as store_mod
from kiro_crew.portable_events.http import Remote
from kiro_crew.portable_events.store import SqliteStore
from kiro_crew.testing.wait import default_timeout


def event(name: str) -> dict:
    return {**EVENT, "id": name}


@pytest.fixture
def alice(account: Callable[[str], Any]) -> Any:
    return account("alice")


@pytest.fixture
def address(alice: Any) -> str:
    return alice.ensure(key="k")["address"]


def waiting(port: Any, address: str) -> list[str]:
    return [row["event"]["id"] for row in port.timers(address=address)["timers"]]


# State, what happens, and then: the ids still waiting for their time, the id a claim
# gets, and the answer to what happened where it has one.
TABLE = [
    ("waiting", "claim before its time", (["t"], None, None)),
    ("waiting", "claim at its time", ([], "t", None)),
    ("waiting", "claim long after", ([], "t", None)),
    ("waiting", "cancel", ([], None, None)),
    ("waiting", "cancel twice", ([], None, "not_waiting")),
    ("waiting", "send again", (["t"], None, "same")),
    ("waiting", "send again with another time", (["t"], None, "conflict")),
    ("waiting", "send again with no time", (["t"], None, "conflict")),
    ("waiting", "another account cancels", (["t"], None, "not_waiting")),
    ("waiting", "another account lists", (["t"], None, "forbidden")),
    ("moved", "cancel", ([], None, "already_delivered")),
    ("moved", "send again", ([], None, "same")),
    ("moved", "send again with another time", ([], None, "conflict")),
    ("read", "cancel", ([], None, "already_delivered")),
    ("read", "send again", ([], None, "same")),
]


@pytest.mark.parametrize("state,happens,then", TABLE, ids=[f"{s}: {h}" for s, h, _ in TABLE])
def test_the_state_table(
    account: Any,
    alice: Any,
    address: str,
    clock: Clock,
    state: str,
    happens: str,
    then: tuple[list[str], str | None, str | None],
) -> None:
    at = clock.now + 60
    sent = alice.send(address=address, event=event("t"), at=at)
    delivery = {"delivery_id": sent["delivery_id"]}
    if state != "waiting":
        clock.now = at
        row = alice.claim(address=address)
        if state == "read":
            alice.ack(**held(row))
    bob = account("bob")

    def again(**changed: Any) -> str:
        same = {"address": address, "event": event("t"), "at": at, **changed}
        if changed:
            return fault(alice.send, **{k: v for k, v in same.items() if v is not None})
        return "same" if alice.send(**same) == sent else "other"

    def cancel_twice() -> str:
        alice.cancel(**delivery)
        return fault(alice.cancel, **delivery)

    does: dict[str, Callable[[], str | None]] = {
        "claim before its time": lambda: setattr(clock, "now", math.nextafter(at, 0)),
        "claim at its time": lambda: setattr(clock, "now", at),
        "claim long after": lambda: setattr(clock, "now", at + 90 * 86400),
        "cancel": lambda: (
            alice.cancel(**delivery) if state == "waiting" else fault(alice.cancel, **delivery)
        ),
        "cancel twice": cancel_twice,
        "send again": again,
        "send again with another time": lambda: again(at=at + 1),
        "send again with no time": lambda: again(at=None),
        "another account cancels": lambda: fault(bob.cancel, **delivery),
        "another account lists": lambda: fault(bob.timers, address=address),
    }
    answer = does[happens]()
    got = alice.claim(address=address)
    assert (waiting(alice, address), got and got["event"]["id"], answer) == then
    if got:
        assert (got["delivery_id"], got["due"]) == (sent["delivery_id"], at)


def test_due_messages_come_in_the_order_of_their_times(
    alice: Any, address: str, clock: Clock
) -> None:
    start = clock.now
    for name, after in (("c", 30), ("a", 10), ("b", 20), ("b2", 20), ("later", 99)):
        alice.send(address=address, event=event(name), at=start + after)
    alice.send(address=address, event=event("plain"))
    clock.now += 30
    seen = []
    while row := alice.claim(address=address):
        seen.append((row["event"]["id"], row["due"]))
        alice.ack(**held(row))
    assert seen == [
        ("plain", None),
        ("a", start + 10),
        ("b", start + 20),
        ("b2", start + 20),
        ("c", start + 30),
    ]
    assert waiting(alice, address) == ["later"]


@pytest.mark.parametrize("at", [math.nan, math.inf, -1, True, "soon", 10**400])
def test_a_time_that_is_none_is_refused(alice: Any, address: str, at: Any) -> None:
    assert fault(alice.send, address=address, event=EVENT, at=at) == "invalid"
    assert waiting(alice, address) == []


def test_a_time_too_far_ahead_is_refused(alice: Any, address: str, clock: Clock) -> None:
    limit = clock.now + store_mod.AHEAD_MAX_SECS
    assert fault(alice.send, address=address, event=EVENT, at=limit + 1) == "invalid"
    alice.send(address=address, event=EVENT, at=limit)


def test_waiting_messages_take_room_until_they_are_read_or_cancelled(
    store: SqliteStore, clock: Clock, monkeypatch: Any
) -> None:
    alice = store.for_account("alice")
    address = alice.ensure(key="k")["address"]
    first = alice.send(address=address, event=event("1"), at=clock.now + 5)
    page = alice.backlog()
    room = page["used_bytes"]
    assert room > 0 and page["inboxes"][0]["scheduled"] == 1
    monkeypatch.setattr(store_mod, "UNREAD_MAX_BYTES", room)
    assert fault(alice.send, address=address, event=event("2"), at=clock.now + 5) == "full"
    alice.cancel(delivery_id=first["delivery_id"])
    assert alice.backlog()["used_bytes"] == 0
    alice.send(address=address, event=event("2"), at=clock.now + 5)
    clock.now += 5
    alice.ack(**held(alice.claim(address=address)))
    assert unread(store, "alice") == (0, 0, 1)


def test_waiting_messages_are_listed_in_pages(
    alice: Any, address: str, clock: Clock, monkeypatch: Any
) -> None:
    monkeypatch.setattr(store_mod, "_PAGE_ROWS", 2)
    names = [str(n) for n in range(5)]
    for n, name in enumerate(names):
        alice.send(address=address, event=event(name), at=clock.now + 9 - n)
    seen: list[str] = []
    after = None
    while True:
        page = alice.timers(address=address, after=after)
        assert len(page["timers"]) <= 2
        seen += [row["event"]["id"] for row in page["timers"]]
        after = page["next"]
        if after is None:
            break
    assert seen == names
    for bad in ("", "x", "-1", 5, "9" * 30):
        assert fault(alice.timers, address=address, after=bad) == "invalid"


def test_a_move_that_fails_leaves_the_message_waiting(store: SqliteStore, clock: Clock) -> None:
    alice = store.for_account("alice")
    address = alice.ensure(key="k")["address"]
    alice.send(address=address, event=event("t"), at=clock.now)
    stop = (
        "CREATE TRIGGER stop BEFORE UPDATE OF lease ON delivery"
        " BEGIN SELECT RAISE(ABORT, 'stop'); END"
    )
    with store.transaction() as db:
        db.execute(stop)
    with pytest.raises(sqlite3.IntegrityError):
        alice.claim(address=address)
    assert waiting(alice, address) == ["t"]
    with store.transaction() as db:
        db.execute("DROP TRIGGER stop")
    row = alice.claim(address=address)
    assert row is not None and row["event"]["id"] == "t"
    assert waiting(alice, address) == []


def test_a_file_of_the_first_release_is_upgraded_once(
    tmp_path: Path, clock: Clock, monkeypatch: Any
) -> None:
    path = tmp_path / "inbox.db"
    with monkeypatch.context() as patch:
        patch.setattr(store_mod, "_VERSION", 100)
        patch.setattr(store_mod, "_UPGRADES", {})
        SqliteStore(path)
    with contextlib.closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (100,)
        assert not db.execute("PRAGMA table_info(timer)").fetchall()
        db.execute("INSERT INTO account(name) VALUES('alice')")
        db.execute("INSERT INTO inbox VALUES('a', 'alice', 'k')")
        db.commit()
    for _ in range(2):
        alice = SqliteStore(path, clock=clock).for_account("alice")
    assert alice.ensure(key="k")["address"] == "a"
    alice.send(address="a", event=event("t"), at=clock.now)
    row = alice.claim(address="a")
    assert row is not None and row["event"]["id"] == "t"
    with contextlib.closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (101,)


@pytest.mark.parametrize("same", [True, False])
def test_an_id_the_first_release_took_meanwhile_loses_nothing(
    store: SqliteStore, clock: Clock, same: bool
) -> None:
    """After a rollback a build that knows no timers can store a waiting one's id."""
    alice = store.for_account("alice")
    address = alice.ensure(key="k")["address"]
    timed = {"address": address, "event": event("t"), "at": clock.now + 5}
    sent = alice.send(**timed)
    size = alice.backlog()["used_bytes"]
    with store.transaction() as db:
        said = db.execute("SELECT payload FROM timer").fetchone()[0]
        db.execute(
            """INSERT INTO delivery(id, address, sender, dedupe, digest, payload, created)
               SELECT 'other', address, sender, dedupe, ?, payload, created FROM timer""",
            (store_mod._digest(said) if same else "x",),
        )
        db.execute("UPDATE account SET unread=unread+?", (size,))
    assert alice.send(**timed) == sent
    clock.now += 5
    seen = []
    while row := alice.claim(address=address):
        seen.append(row["delivery_id"])
        alice.ack(**held(row))
    # Both were accepted. A repeat of either still gets its own id.
    assert seen == ["other", sent["delivery_id"]]
    assert alice.send(**timed) == sent
    if same:
        assert alice.send(address=address, event=event("t")) == {"delivery_id": "other"}
    assert waiting(alice, address) == []
    assert unread(store, "alice") == (0, 0, 2)


def test_a_row_with_such_an_id_can_be_put_off(store: SqliteStore, clock: Clock) -> None:
    """The one the first release took goes back to where the waiting one still is."""
    alice = store.for_account("alice")
    address = alice.ensure(key="k")["address"]
    timed = {"address": address, "event": event("t"), "at": clock.now + 60}
    sent = alice.send(**timed)
    size = alice.backlog()["used_bytes"]
    with store.transaction() as db:
        said = db.execute("SELECT payload FROM timer").fetchone()[0]
        db.execute(
            """INSERT INTO delivery(id, address, sender, dedupe, digest, payload, created)
               SELECT 'other', address, sender, dedupe, ?, payload, created FROM timer""",
            (store_mod._digest(said),),
        )
        db.execute("UPDATE account SET unread=unread+?", (size,))
    alice.release(**held(alice.claim(address=address)), reason="x", later=5)
    # A repeat of either is still known while both wait.
    assert alice.send(**timed) == sent
    assert alice.send(address=address, event=event("t")) == {"delivery_id": "other"}
    clock.now += 60
    seen = []
    while row := alice.claim(address=address):
        seen.append(row["delivery_id"])
        alice.ack(**held(row))
    assert seen == ["other", sent["delivery_id"]] and waiting(alice, address) == []
    assert unread(store, "alice") == (0, 0, 2)


@pytest.mark.parametrize("bad", ["", "a" * 513, 5])
def test_an_address_no_store_would_give_is_refused(monkeypatch: Any, bad: Any) -> None:
    port = Remote("http://127.0.0.1:1", "t" * 32)
    box = {"address": bad, "key": "k"}
    answers = {"ensure": box, "backlog": {"inboxes": [box], "next": None}}
    monkeypatch.setattr(port, "_call", lambda name, **_: answers[name])
    assert fault(port.ensure, key="k") == "unavailable"
    assert fault(port.backlog) == "unavailable"


@pytest.mark.parametrize("bad", [{"delivery_id": ""}, {"event": {}}, {"due": "soon"}])
def test_a_waiting_row_no_store_would_give_is_refused(monkeypatch: Any, bad: dict) -> None:
    port = Remote("http://127.0.0.1:1", "t" * 32)
    row = {"delivery_id": "d", "event": EVENT, "created": 1.0, "due": 1.0, **bad}
    monkeypatch.setattr(port, "_call", lambda name, **_: {"timers": [row], "next": None})
    assert fault(port.timers, address="a") == "unavailable"


def test_only_a_gateways_wakes_get_the_higher_number_of_inboxes(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Whoever opens the account decides. Nothing a caller sends does."""
    for name, limit in (("INBOXES_MAX", 1), ("CHAT_INBOXES_MAX", 2)):
        monkeypatch.setattr(store_mod, name, limit)
    monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: tmp_path)
    (tmp_path / "channel-host").mkdir()
    entry = {"path": "w.db", "account": "crew"}
    chats = inbox_worker._open(entry, for_wakes=True)
    outside = inbox_worker._open(entry)
    chats.ensure(key="a")
    assert fault(outside.ensure, key="wakes:b") == "full"
    chats.ensure(key="b")
    assert fault(chats.ensure, key="c") == "full"
    tokens = {"a" * 32: "crew", "b" * 32: "other"}
    server = service.serve(0, SqliteStore(tmp_path / "http.db"), tokens, ["crew"])
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        url = f"http://127.0.0.1:{server.server_port}"
        for token, allowed in (("a" * 32, 2), ("b" * 32, 1)):
            port = Remote(url, token, timeout=default_timeout())
            for n in range(allowed):
                port.ensure(key=str(n))
            assert fault(port.ensure, key="more") == "full"
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def test_no_call_reads_every_inbox_of_the_account(store: SqliteStore, clock: Clock) -> None:
    """A gateway may have 100,000 of them, so each query must find its rows by an index."""
    seen: list[str] = []
    alice = store.for_account("alice", own_chats=True)
    address = alice.ensure(key="k")["address"]
    connect = store._connect

    def traced(*args: Any) -> sqlite3.Connection:
        db = connect(*args)
        db.set_trace_callback(seen.append)
        return db

    store._connect = traced  # type: ignore[method-assign]
    for name in ("a", "b", "c"):
        alice.send(address=address, event=event(name), at=clock.now)
    alice.cancel(delivery_id=alice.timers(address=address)["timers"][2]["delivery_id"])
    alice.ack(**held(alice.claim(address=address)))
    row = alice.claim(address=address)
    alice.park(**held(row), reason="x")
    alice.requeue(delivery_id=row["delivery_id"])
    alice.backlog()
    alice.backlog(address=address)
    store._connect = connect  # type: ignore[method-assign]
    asked = [line for line in seen if "inbox" in line and "INSERT" not in line]
    assert len(asked) >= 8
    with contextlib.closing(connect()) as db:
        for line in asked:
            plan = [str(step[3]) for step in db.execute("EXPLAIN QUERY PLAN " + line)]
            steps = [step for step in plan if "inbox" in step or "TEMP B-TREE" in step]
            assert steps, line
            for step in steps:
                # Older builds of SQLite say "SEARCH TABLE inbox".
                found = step.replace("SEARCH TABLE ", "SEARCH ")
                assert found.startswith("SEARCH inbox USING") and "address" in step, (line, plan)


def test_a_row_that_is_put_off_lets_the_next_one_pass(
    account: Any, alice: Any, address: str, clock: Clock
) -> None:
    sent = alice.send(address=address, event=event("a"))
    alice.send(address=address, event=event("b"))
    row = alice.claim(address=address)
    assert fault(account("bob").release, **held(row), reason="x", later=5) == "stale_lease"
    for wrong in (-1, "soon", True, 10**400):
        assert fault(alice.release, **held(row), reason="x", later=wrong) == "invalid"
    alice.release(**held(row), reason="x", later=5)
    assert fault(alice.release, **held(row), reason="x", later=5) == "stale_lease"
    # It keeps its id, and a repeat is still known.
    assert waiting(alice, address) == ["a"]
    assert alice.send(address=address, event=event("a")) == sent
    row = alice.claim(address=address)
    assert row["event"]["id"] == "b"
    alice.ack(**held(row))
    assert alice.claim(address=address) is None
    clock.now += 5
    row = alice.claim(address=address)
    assert (row["delivery_id"], row["event"]["id"], row["attempt"]) == (sent["delivery_id"], "a", 1)
    alice.release(**held(row), reason="x", later=5)
    alice.cancel(delivery_id=sent["delivery_id"])
    assert waiting(alice, address) == [] and alice.backlog()["used_bytes"] == 0
