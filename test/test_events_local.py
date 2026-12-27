"""The Event service's rows and sends, on a real inbox file."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest

from kiro_crew.events.api import HEALTH_OK, HEALTH_RETRYING, TYPE_MATCH, Refused
from kiro_crew.events.local import LocalEvents, match_event
from kiro_crew.portable_events.api import Fault
from kiro_crew.portable_events.store import SqliteStore


class Clock:
    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now


class Flaky:
    """A sender that fails while *down* names the address, and otherwise stores in the real
    inbox."""

    def __init__(self, inbox: Any) -> None:
        self.inbox = inbox
        self.down: set[str] = set()

    def send(self, *, address: str, event: dict) -> dict:
        if address in self.down:
            raise Fault("unavailable")
        return self.inbox.send(address=address, event=event)


@pytest.fixture
def inbox(tmp_path: Path) -> Any:
    return SqliteStore(tmp_path / "inbox.db").for_account("crew")


def _row(row_id: str, to: str, *, server: str = "files", uri: str = "file:///a") -> dict:
    return {
        "id": row_id,
        "made_by": "chat-1",
        "to": to,
        "source": {"kind": "resource", "server": server, "uri": uri},
    }


def _events(tmp_path: Path, sender: Any, clock: Clock) -> LocalEvents:
    return LocalEvents(tmp_path / "events" / "events.db", sender, clock=clock)


def _build(clock: Clock, text: str = "changed") -> Any:
    return lambda row, n: match_event(row, str(n), text=text, payload={}, due=clock())


def _drain(inbox: Any, address: str) -> list[dict]:
    got = []
    while (row := inbox.claim(address=address)) is not None:
        got.append(row["event"])
        inbox.ack(delivery_id=row["delivery_id"], lease=row["lease"])
    return got


def test_a_send_lands_once_in_the_rows_inbox_with_the_fixed_shape(
    tmp_path: Path, inbox: Any
) -> None:
    clock = Clock()
    address = inbox.ensure(key="chat-1")["address"]
    events = _events(tmp_path, Flaky(inbox), clock)
    events.put(subscription=_row("sub1", address))
    events.send("sub1", _build(clock))
    got = _drain(inbox, address)
    assert [e["id"] for e in got] == ["evt_sub1_1"]
    assert got[0]["type"] == TYPE_MATCH
    data = got[0]["data"]
    assert (data["source"], data["subject"], data["coalesce"]) == (
        "resource:files",
        "sub:sub1",
        "sub:sub1",
    )
    assert data["text"] == "changed"
    assert events.get("sub1")["cursor"] == "evt_sub1_1"


def test_a_crash_after_the_write_ahead_sends_the_same_bytes_once(
    tmp_path: Path, inbox: Any
) -> None:
    clock = Clock()
    address = inbox.ensure(key="chat-1")["address"]
    sender = Flaky(inbox)
    events = _events(tmp_path, sender, clock)
    events.put(subscription=_row("sub1", address))
    sender.down.add(address)
    with pytest.raises(Fault):
        events.send("sub1", _build(clock))
    assert events.get("sub1")["health"] == HEALTH_RETRYING
    assert events.get("sub1")["pending"] is True
    # A restart: a new service on the same file, and the inbox is back.
    sender.down.clear()
    clock.now += 3600
    again = _events(tmp_path, sender, clock)
    assert again.flush() == ["sub1"]
    assert again.flush() == []
    got = _drain(inbox, address)
    assert [e["id"] for e in got] == ["evt_sub1_1"]
    assert got[0]["data"]["due"] == 1_800_000_000
    assert again.get("sub1")["health"] == HEALTH_OK


def test_a_resend_the_inbox_already_holds_is_one_delivery(tmp_path: Path, inbox: Any) -> None:
    clock = Clock()
    address = inbox.ensure(key="chat-1")["address"]
    events = _events(tmp_path, Flaky(inbox), clock)
    row = events.put(subscription=_row("sub1", address))
    inbox.send(address=address, event=match_event(row, "1", text="t", payload={}, due=clock()))
    events.send("sub1", lambda r, n: match_event(r, "1", text="t", payload={}, due=clock()))
    assert len(_drain(inbox, address)) == 1


def test_one_broken_address_marks_only_its_own_row(tmp_path: Path, inbox: Any) -> None:
    clock = Clock()
    good = inbox.ensure(key="chat-1")["address"]
    bad = inbox.ensure(key="chat-2")["address"]
    sender = Flaky(inbox)
    sender.down.add(bad)
    events = _events(tmp_path, sender, clock)
    events.put(subscription=_row("sub1", good))
    events.put(subscription={**_row("sub2", bad), "made_by": "chat-2"})
    events.send("sub1", _build(clock))
    with pytest.raises(Fault):
        events.send("sub2", _build(clock))
    assert events.get("sub1")["health"] == HEALTH_OK
    assert events.get("sub2")["health"] == HEALTH_RETRYING
    assert len(_drain(inbox, good)) == 1


def test_many_rows_on_several_servers_each_send_to_the_one_address(
    tmp_path: Path, inbox: Any
) -> None:
    clock = Clock()
    address = inbox.ensure(key="chat-1")["address"]
    events = _events(tmp_path, Flaky(inbox), clock)
    for n, server in enumerate(("files", "docs", "tickets")):
        events.put(subscription=_row(f"sub{n}", address, server=server))
        events.send(f"sub{n}", _build(clock))
    got = _drain(inbox, address)
    assert [e["data"]["source"] for e in got] == [
        "resource:files",
        "resource:docs",
        "resource:tickets",
    ]


def test_a_maker_holds_at_most_twenty_resource_rows(tmp_path: Path, inbox: Any) -> None:
    address = inbox.ensure(key="chat-1")["address"]
    events = _events(tmp_path, Flaky(inbox), Clock())
    for n in range(20):
        events.put(subscription=_row(f"sub{n:02}", address, uri=f"file:///{n}"))
    # Putting one again replaces it and counts once.
    events.put(subscription=_row("sub00", address, uri="file:///0"))
    with pytest.raises(Refused) as refused:
        events.put(subscription=_row("sub20", address, uri="file:///20"))
    assert refused.value.code == "limit"


def test_a_deleted_row_sends_nothing(tmp_path: Path, inbox: Any) -> None:
    clock = Clock()
    address = inbox.ensure(key="chat-1")["address"]
    events = _events(tmp_path, Flaky(inbox), clock)
    events.put(subscription=_row("sub1", address))
    events.delete(id="sub1")
    assert events.get("sub1") is None
    assert events.send("sub1", _build(clock)) is None
    assert _drain(inbox, address) == []


@pytest.mark.parametrize(
    "bad",
    [
        {"id": "", "made_by": "a", "to": "x", "source": {"kind": "resource", "server": "s"}},
        {"id": "i", "made_by": "a", "to": "x", "source": {"kind": "webhook", "server": "s"}},
        {"id": "i", "made_by": "a", "to": "", "source": {"kind": "resource", "server": "s"}},
        {
            "id": "i",
            "made_by": "a",
            "to": "x",
            "source": {"kind": "resource", "server": "s"},
            "grant": 1,
        },
    ],
)
def test_a_row_this_build_cannot_keep_is_refused(tmp_path: Path, inbox: Any, bad: dict) -> None:
    events = _events(tmp_path, Flaky(inbox), Clock())
    with pytest.raises(Refused) as refused:
        events.put(subscription=bad)
    assert refused.value.code == "bad_arguments"


def test_a_newer_store_is_never_opened(tmp_path: Path, inbox: Any) -> None:
    path = tmp_path / "events" / "events.db"
    _events(tmp_path, Flaky(inbox), Clock())
    with sqlite3.connect(path) as db:
        db.execute("PRAGMA user_version=99")
    with pytest.raises(Refused):
        _events(tmp_path, Flaky(inbox), Clock())


def test_a_pending_send_keeps_its_address_when_the_row_is_put_again(
    tmp_path: Path, inbox: Any
) -> None:
    clock = Clock()
    first = inbox.ensure(key="chat-1")["address"]
    other = inbox.ensure(key="chat-2")["address"]
    sender = Flaky(inbox)
    events = _events(tmp_path, sender, clock)
    events.put(subscription=_row("sub1", first))
    sender.down.add(first)
    with pytest.raises(Fault):
        events.send("sub1", _build(clock))
    events.put(subscription=_row("sub1", other))
    sender.down.clear()
    assert events.flush() == ["sub1"]
    assert [e["id"] for e in _drain(inbox, first)] == ["evt_sub1_1"]
    assert _drain(inbox, other) == []


def test_a_late_answer_settles_only_the_send_it_answers(tmp_path: Path, inbox: Any) -> None:
    clock = Clock()
    address = inbox.ensure(key="chat-1")["address"]
    events = _events(tmp_path, Flaky(inbox), clock)
    events.put(subscription=_row("sub1", address))
    events.send("sub1", _build(clock, "one"))
    first = events._db
    with first() as db:
        old = db.execute("SELECT pending FROM subscription WHERE id='sub1'").fetchone()[0]
    assert old is None
    # A second send is written ahead; an answer for an older body must not clear it.
    with events._db() as db:
        db.execute(
            "UPDATE subscription SET pending=? WHERE id='sub1'",
            ('{"event":{"id":"evt_sub1_2","type":"t","data":{}},"to":"%s"}' % address,),
        )
    stale = '{"event":{"id":"evt_sub1_1","type":"t","data":{}},"to":"%s"}' % address
    events._deliver("sub1", stale)
    assert events.get("sub1")["pending"] is True


def test_a_row_made_only_when_absent_leaves_the_one_there(tmp_path: Path, inbox: Any) -> None:
    address = inbox.ensure(key="chat-1")["address"]
    events = _events(tmp_path, Flaky(inbox), Clock())
    events.put(subscription={**_row("sub1", address), "grant": "signed"})
    kept = events.put(subscription=_row("sub1", "elsewhere"), replace=False)
    assert (kept["to"], kept["grant"]) == (address, "signed")


class LostAnswer(Flaky):
    """Stores the event, then loses the answer once, as a remote inbox may."""

    def __init__(self, inbox: Any) -> None:
        super().__init__(inbox)
        self.lose = 1
        self.sends = 0

    def send(self, *, address: str, event: dict) -> dict:
        self.sends += 1
        answer = self.inbox.send(address=address, event=event)
        if self.lose:
            self.lose -= 1
            raise Fault("unavailable")
        return answer


def test_an_event_stored_whose_answer_was_lost_is_sent_again_and_stored_once(
    tmp_path: Path, inbox: Any
) -> None:
    clock = Clock()
    address = inbox.ensure(key="chat-1")["address"]
    sender = LostAnswer(inbox)
    events = _events(tmp_path, sender, clock)
    events.put(subscription=_row("sub1", address))
    with pytest.raises(Fault):
        events.send("sub1", _build(clock))
    # Still owed: the next try sends it again, which is what tells a reader to look.
    assert events.get("sub1")["pending"] is True
    assert events.flush() == ["sub1"]
    assert sender.sends == 2
    assert [e["id"] for e in _drain(inbox, address)] == ["evt_sub1_1"]


def test_an_event_the_inbox_can_never_take_is_dropped_and_the_next_one_goes(
    tmp_path: Path, inbox: Any
) -> None:
    clock = Clock()
    address = inbox.ensure(key="chat-1")["address"]
    events = _events(tmp_path, Flaky(inbox), clock)
    events.put(subscription=_row("sub1", address))
    events.send("sub1", _build(clock, "x" * (40 * 1024)))
    row = events.get("sub1")
    assert row["pending"] is False
    assert "too_large" in row["reason"]
    events.send("sub1", _build(clock, "small"))
    assert [e["data"]["text"] for e in _drain(inbox, address)] == ["small"]
    assert events.get("sub1")["health"] == HEALTH_OK


def test_a_second_dropped_send_leaves_the_row_saying_so(tmp_path: Path, inbox: Any) -> None:
    clock = Clock()
    address = inbox.ensure(key="chat-1")["address"]
    events = _events(tmp_path, Flaky(inbox), clock)
    events.put(subscription=_row("sub1", address))
    for _ in range(2):
        events.send("sub1", _build(clock, "x" * (40 * 1024)))
        assert events.get("sub1")["health"] == HEALTH_RETRYING


def test_ended_rows_hold_no_place_toward_the_limit(tmp_path: Path, inbox: Any) -> None:
    from kiro_crew.events.api import HEALTH_DENIED, HEALTH_GONE

    address = inbox.ensure(key="chat-1")["address"]
    events = _events(tmp_path, Flaky(inbox), Clock())
    for n in range(20):
        events.put(subscription=_row(f"sub{n:02}", address, uri=f"file:///{n}"))
    events.set_health("sub00", HEALTH_GONE)
    events.set_health("sub01", HEALTH_DENIED)
    events.put(subscription=_row("sub20", address, uri="file:///20"))
    events.put(subscription=_row("sub21", address, uri="file:///21"))
    with pytest.raises(Refused) as refused:
        events.put(subscription=_row("sub22", address, uri="file:///22"))
    assert refused.value.code == "limit"


def test_owed_sends_are_listed_per_source_kind(tmp_path: Path, inbox: Any) -> None:
    clock = Clock()
    address = inbox.ensure(key="chat-1")["address"]
    sender = Flaky(inbox)
    sender.down.add(address)
    events = _events(tmp_path, sender, clock)
    events.put(subscription=_row("sub1", address))
    with pytest.raises(Fault):
        events.send("sub1", _build(clock))
    # A row of another kind owes a send too, as only an MCP event row can.
    with events._db() as db:
        db.execute("UPDATE subscription SET source_key='mcp:files' WHERE id='sub1'")
    events.put(subscription=_row("sub2", address, uri="file:///b"))
    with pytest.raises(Fault):
        events.send("sub2", _build(clock))
    assert events.pending_ids("resource") == ["sub2"]
    assert events.pending_ids("mcp") == ["sub1"]


def test_a_page_and_its_outbox_are_taken_in_one_step(tmp_path: Path, inbox: Any) -> None:
    address = inbox.ensure(key="chat-1")["address"]
    events = _events(tmp_path, Flaky(inbox), Clock())
    events.put(subscription=_row("sub1", address))
    entries = [("e:a", {"n": 1}), ("e:b", {"n": 2}), ("e:a", {"n": 9})]
    assert events.take("sub1", state={"cursor": "c1"}, entries=entries) is True
    assert events.get("sub1")["state"] == {"cursor": "c1"}
    seq, body = events.outbox_head("sub1")  # type: ignore[misc]
    assert body == {"n": 1} and events.outbox_size("sub1") == 2  # A key goes in once.
    events.outbox_done("sub1", seq, wake=("k", "2026-12-26"))
    assert events.outbox_head("sub1")[1] == {"n": 2}  # type: ignore[index]
    assert events.outbox_rows() == ["sub1"]
    assert events.take("nobody", state={}, entries=[("e:x", {})]) is False
    assert events.outbox_size("nobody") == 0
    events.delete(id="sub1")
    assert events.outbox_size("sub1") == 0


def test_a_wake_count_outlives_its_row_until_the_day_ends(tmp_path: Path, inbox: Any) -> None:
    address = inbox.ensure(key="chat-1")["address"]
    events = _events(tmp_path, Flaky(inbox), Clock())
    events.put(subscription=_row("sub1", address))
    events.take("sub1", state={}, entries=[("e:a", {}), ("e:b", {})])
    for _ in range(2):
        seq, _body = events.outbox_head("sub1")  # type: ignore[misc]
        events.outbox_done("sub1", seq, wake=("k", "2026-12-26"))
    events.delete(id="sub1")
    assert events.wakes(["k", "other"], "2026-12-26") == {"k": 2}
    assert events.wakes(["k"], "2026-12-27") == {}
    events.drop_old_wakes("2026-12-27")
    assert events.wakes(["k"], "2026-12-26") == {}


def test_a_page_filters_by_inbox_and_kind_before_its_limit(
    tmp_path: Path, inbox: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import kiro_crew.events.local as local

    monkeypatch.setattr(local, "PAGE_ROWS", 2)
    events = _events(tmp_path, Flaky(inbox), Clock())
    for n in range(3):
        events.put(subscription=_row(f"a{n}", "inbox:other"))
    events.put(subscription=_row("b0", "inbox:mine"))
    mcp = {**_row("b1", "inbox:mine"), "source": {"kind": "mcp", "server": "files"}}
    events.put(subscription=mcp)
    page = events.page(owner="chat-1", to="inbox:mine", kind="resource")
    assert [r["id"] for r in page["rows"]] == ["b0"] and page["next"] is None
