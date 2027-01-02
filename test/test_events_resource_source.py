"""MCP resource updates through the Event service: today's timing, a durable inbox."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Optional

import pytest

from kiro_crew.events.api import HEALTH_RETRYING
from kiro_crew.events.local import LocalEvents
from kiro_crew.events.resource_source import (
    OTHER,
    THIS,
    UNKNOWN,
    ResourceSource,
    _next_day_starts,
    default_wake_text,
    unsigned_event,
    utc_day,
)
from kiro_crew.portable_events.store import SqliteStore
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

#: Ten minutes before a UTC day ends.
T0 = 1_800_143_400.0


class Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> float:
        return self.now

    #: Set by the rig: the tasks still storing updates taken. A window lasts far
    #: longer than storing one, so the fake time moves only once they are stored.
    busy: Any = staticmethod(lambda: [])

    async def tick(self, secs: float) -> None:
        """A wait inside the intake itself, which must not wait for the intake."""
        self.now += secs
        await asyncio.sleep(0)

    async def sleep(self, secs: float) -> None:
        # Awaited, not polled: a sleep(0) loop starves the store's worker thread of the
        # GIL, and under coverage a flood then outlives the test timeout.
        while tasks := self.busy():
            await asyncio.wait(tasks)
        self.now += secs
        await asyncio.sleep(0)


class _Held(dict):
    """The held subscriptions by (session, server, URI); called, the service's ``held()``."""

    def __call__(self) -> list[tuple[str, str, str, Any]]:
        return [(*key, meta) for key, meta in self.items()]


class Holders:
    """The holder service as the source sees it: ids, pauses and the day's wake count."""

    def __init__(self) -> None:
        self.held = _Held()
        self.paused_servers: set[str] = set()
        #: Each address a record from before was filled with.
        self.bound: list[str] = []
        #: The address a subscribe stores (the rig's chat inbox).
        self.to = ""

    def hold(
        self, session: str, server: str, uri: str, sub_id: str, *, to: str | None = None
    ) -> None:
        self.held[(session, server, uri)] = SimpleNamespace(
            id=sub_id,
            instruction="look again",
            wake_day="",
            wakes=0,
            grant="",
            # A subscribe stores the own chat's address; only chat-1 has an inbox here.
            to=(self.to if session == "chat-1" else "") if to is None else to,
        )

    def subscription(self, session_key: str, server: str, uri: str) -> Any:
        return self.held.get((session_key, server, uri))

    def paused(self, session_key: str, server: str, uri: str) -> bool:
        return server in self.paused_servers

    def records(self, session_key: str = "") -> list[Any]:
        """A paused server's record carries its reason, as the service's does."""
        return [
            SimpleNamespace(server=s, paused_reason="the server stopped", paused_uris={})
            for s in sorted(self.paused_servers)
        ]

    async def charge_wake(
        self,
        session_key: str,
        server: str,
        uri: str,
        subscription_id: str,
        *,
        day: str,
        limit: int,
        window: str = "",
    ) -> Optional[tuple[int, Any]]:
        meta = self.held.get((session_key, server, uri))
        if meta is None or meta.id != subscription_id:
            return None
        # As the service: a window charged already that day is granted and counts nothing.
        if window and getattr(meta, "charged_window", "") == f"{day}:{window}":
            return max(meta.wakes, 1), SimpleNamespace(**vars(meta))
        if meta.wake_day != day:
            meta.wake_day, meta.wakes = day, 0
        if meta.wakes >= limit:
            return 0, SimpleNamespace(**vars(meta))
        meta.wakes += 1
        if window:
            meta.charged_window = f"{day}:{window}"
        # A copy, as the service hands back: a later re-subscribe does not change it.
        return meta.wakes, SimpleNamespace(**vars(meta))

    async def bind_address(
        self, session_key: str, server: str, uri: str, subscription_id: str, to: str
    ) -> Optional[str]:
        meta = self.held.get((session_key, server, uri))
        if meta is None or meta.id != subscription_id:
            return None
        self.bound.append(to)
        if not getattr(meta, "to", ""):
            meta.to = to
        return meta.to


def update(server: str = "files", uri: str = "file:///a", **kw: Any) -> SimpleNamespace:
    fields = {"kind": "updated", "session_key": "chat-1", "server": server, "uri": uri}
    fields.update({"text": "", "reason": "", "notify": True})
    fields.update(kw)
    return SimpleNamespace(**fields)


def _text(
    server: str, sub_id: str, uri: str, instruction: str, texts: list, dropped: int, mhc: bool
) -> str:
    return f"{sub_id} {uri} {'may' if mhc else 'did'} {'|'.join(texts)}"


class Rig:
    def __init__(self, tmp_path: Path, *, limit: int = 48) -> None:
        self.clock = Clock()
        self.inbox = SqliteStore(tmp_path / "inbox.db", clock=self.clock).for_account("crew")
        self.address = self.inbox.ensure(key="chat-1")["address"]
        self.holders = Holders()
        self.holders.to = self.address
        #: What the own chat holds now (``resource_source.THIS``/``OTHER``/``UNKNOWN``).
        self.answer = THIS
        #: What a record with no address is filled with.
        self.filled: str | None = self.address
        self.paused: list[tuple] = []
        self.path = tmp_path / "events.db"
        self.limit = limit
        self.source = self.new_source()
        self.clock.busy = lambda: list(self.source._drainers.values())

    def new_source(self, sleep: Any = None) -> ResourceSource:
        async def where(_session_key: str, _to: str) -> str:
            return self.answer

        async def fill(_session_key: str, _row_to: str) -> str | None:
            return self.filled

        async def budget_paused(*args: str | int) -> None:
            self.paused.append(args)

        source = ResourceSource(
            LocalEvents(self.path, self.inbox, clock=self.clock),
            self.holders,
            where,
            fill=fill,
            budget_paused=budget_paused,
            wake_text=_text,
            wakes_per_day=self.limit,
            now=self.clock,
            sleep=sleep or self.clock.sleep,
            intake_sleep=self.clock.tick,
        )
        # Not started: no recovery runs, so the limit counts the rows as they are.
        source._reconciled.set()
        return source

    async def settle(self, source: ResourceSource | None = None) -> None:
        source = source or self.source
        for _ in range(200):
            tasks = [t for t in source._tasks if not t.done()]
            if not tasks:
                return
            await asyncio.wait(tasks, timeout=5)
        raise AssertionError("the source never settled")

    def drain(self) -> list[dict]:
        got = []
        while (row := self.inbox.claim(address=self.address)) is not None:
            got.append(row["event"])
            self.inbox.ack(delivery_id=row["delivery_id"], lease=row["lease"])
        return got


@pytest.mark.asyncio
async def test_the_first_update_wakes_at_once_and_later_ones_fold_for_a_window(
    tmp_path: Path,
) -> None:
    rig = Rig(tmp_path)
    rig.holders.hold("chat-1", "files", "file:///a", "rs1")
    rig.source.handle(update())
    await rig.settle()
    first = rig.drain()
    assert [e["data"]["text"] for e in first] == ["rs1 file:///a did "]
    assert first[0]["data"]["due"] == int(T0)
    rig.clock.now += 10
    rig.source.handle(update(text="one"))
    rig.source.handle(update(text="two"))
    await rig.settle()
    second = rig.drain()
    assert [e["data"]["text"] for e in second] == ["rs1 file:///a did one|two"]
    assert second[0]["data"]["due"] == int(T0 + 60)
    assert second[0]["data"]["payload"]["server_text"] is True
    await rig.source.close()


@pytest.mark.asyncio
async def test_the_daily_cap_pauses_the_row_and_the_next_day_says_it_may_have_changed(
    tmp_path: Path,
) -> None:
    rig = Rig(tmp_path, limit=2)
    rig.holders.hold("chat-1", "files", "file:///a", "rs1")
    for _ in range(2):
        rig.source.handle(update())
        await rig.settle()
        rig.clock.now += 61
    assert len(rig.drain()) == 2
    rig.source.handle(update())
    # The cap holds the wake until the next UTC day, which then wakes once.
    await rig.settle()
    assert rig.paused == [("chat-1", "files", "file:///a", "rs1", utc_day(T0), 2)]
    got = rig.drain()
    assert [e["data"]["text"] for e in got] == ["rs1 file:///a may "]
    assert utc_day(got[0]["data"]["due"]) != utc_day(T0)
    await rig.source.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("new_limit", [0, 2])
async def test_a_paused_row_is_charged_again_after_a_restart_under_the_new_limit(
    tmp_path: Path, new_limit: int
) -> None:
    rig = Rig(tmp_path, limit=2)
    rig.holders.hold("chat-1", "files", "file:///a", "rs1")
    for _ in range(2):
        rig.source.handle(update())
        await rig.settle()
        rig.clock.now += 61
    rig.drain()
    stuck = asyncio.Event()

    async def stops_once_paused(secs: float) -> None:
        if rig.paused:
            await stuck.wait()
        await rig.clock.sleep(secs)

    # The cap pauses the row until the next UTC day; the gateway stops before it ends.
    before = rig.new_source(sleep=stops_once_paused)
    before.handle(update(text="late"))
    await async_wait_until(lambda: rig.paused, describe=lambda: "the cap never paused the row")
    await before.close()
    assert rig.paused and rig.drain() == []
    # The owner restarts on the same UTC day, with the limit lifted (0) or unchanged (2).
    rig.limit = new_limit
    after = rig.new_source()
    await after.start()
    await rig.settle(after)
    got = rig.drain()
    if new_limit:
        # Still reached: the charge pauses the row again and the wake comes the next day.
        assert len(rig.paused) == 2
        assert [e["data"]["due"] for e in got] == [_next_day_starts(utc_day(T0))]
    else:
        assert len(got) == 1
        # Not held to the stored next-day deadline, which is 600 s after T0.
        assert got[0]["data"]["due"] < T0 + 600
    await after.close()


@pytest.mark.asyncio
async def test_a_wake_owed_across_a_restart_still_comes_once(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    rig.holders.hold("chat-1", "files", "file:///a", "rs1")
    rig.source.handle(update())
    await rig.settle()
    assert len(rig.drain()) == 1
    stuck = asyncio.Event()

    async def never(_secs: float) -> None:
        await stuck.wait()

    # The gateway stops inside the window: the owed wake is on disk, not in memory.
    before = rig.new_source(sleep=never)
    rig.clock.now += 5
    before.handle(update(text="late"))
    for _ in range(100):
        row = before._events.get("rs1")
        if row and row["state"].get("owed") and "rs1" in before._timers:
            break
        await asyncio.sleep(0)
    await before.close()
    assert rig.drain() == []
    after = rig.new_source()
    await after.start()
    await rig.settle(after)
    got = rig.drain()
    assert [e["data"]["text"] for e in got] == ["rs1 file:///a did late"]
    await after.close()


@pytest.mark.asyncio
async def test_one_paused_server_stops_only_its_own_rows(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    rig.holders.hold("chat-1", "files", "file:///a", "rs1")
    rig.holders.hold("chat-1", "tickets", "ticket://1", "rs2")
    rig.holders.paused_servers.add("files")
    rig.source.handle(update(kind="paused", reason="the server stopped answering"))
    rig.source.handle(update(server="files"))
    rig.source.handle(update(server="tickets", uri="ticket://1"))
    await rig.settle()
    got = rig.drain()
    assert [e["data"]["source"] for e in got] == ["resource:tickets"]
    assert rig.source._events.get("rs1")["health"] == HEALTH_RETRYING
    # Back again: the first wake says what was missed.
    rig.holders.paused_servers.clear()
    rig.clock.now += 61
    rig.source.handle(update(kind="may_have_changed"))
    await rig.settle()
    assert [e["data"]["text"] for e in rig.drain()] == ["rs1 file:///a may "]
    await rig.source.close()


@pytest.mark.asyncio
async def test_a_removed_subscription_ends_its_row_and_wakes_no_more(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    rig.holders.hold("chat-1", "files", "file:///a", "rs1")
    rig.source.handle(update())
    await rig.settle()
    rig.drain()
    del rig.holders.held[("chat-1", "files", "file:///a")]
    rig.source.handle(update(kind="removed"))
    await rig.settle()
    assert rig.source._events.get("rs1") is None
    rig.source.handle(update())
    await rig.settle()
    assert rig.drain() == []
    await rig.source.close()


@pytest.mark.asyncio
async def test_an_unheld_uri_makes_no_row(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    rig.source.handle(update())
    await rig.settle()
    assert rig.drain() == []
    assert rig.source._events.rows("resource:files") == []
    await rig.source.close()


def test_the_wake_text_is_todays() -> None:
    from kiro_crew.dashboard.resource_wakes import build_delta_text, build_wake_text

    assert default_wake_text("s", "rs1", "file:///a", "go", [], 0, True) == build_wake_text(
        "s", "rs1", "file:///a", "go", may_have_changed=True
    )
    assert default_wake_text("s", "rs1", "file:///a", "go", ["new"], 0, False) == build_delta_text(
        "s", "rs1", ["new"], "go", may_have_changed=False, dropped=0, uri="file:///a"
    )


@pytest.mark.asyncio
async def test_server_text_is_redacted_before_it_is_stored(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    rig.holders.hold("chat-1", "files", "file:///a", "rs1")
    rig.source._redact = lambda text: text.replace("hunter2", "[REDACTED]")
    rig.source._window = 60.0
    rig.source.handle(update())
    await rig.settle()
    rig.drain()
    stuck = asyncio.Event()

    async def never(_secs: float) -> None:
        await stuck.wait()

    rig.source._sleep = never
    rig.source.handle(update(text="the password is hunter2"))
    await asyncio.wait([t for t in rig.source._drainers.values()], timeout=5)
    assert "hunter2" not in str(rig.source._events.get("rs1")["state"])
    await rig.source.close()


@pytest.mark.asyncio
async def test_a_wake_too_big_for_the_reader_drops_the_newest_texts_and_says_so(
    tmp_path: Path,
) -> None:
    rig = Rig(tmp_path)
    rig.holders.hold("chat-1", "files", "file:///a", "rs1")
    rig.source._wake_chars_max = 40
    rig.source.handle(update(text="a" * 10))
    await rig.settle()
    rig.source.handle(update())
    rig.clock.now += 61
    rig.source.handle(update(text="b" * 30))
    await rig.settle()
    texts = [e["data"]["text"] for e in rig.drain()]
    assert texts[0] == "rs1 file:///a did " + "a" * 10
    assert texts[-1] == "rs1 file:///a may "
    await rig.source.close()


@pytest.mark.asyncio
async def test_a_wake_waits_while_the_holders_are_still_loading(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    rig.holders.hold("chat-1", "files", "file:///a", "rs1")
    rig.source.handle(update())
    await rig.settle()
    rig.drain()
    # A restart: the owed window is found before the holders say what they hold.
    rig.source._events.set_state("rs1", {"owed": True, "due": T0})
    rig.holders.started = False
    del rig.holders.held[("chat-1", "files", "file:///a")]
    fired = await rig.source._fire("rs1")
    assert fired is not None
    assert rig.source._events.get("rs1") is not None
    await rig.source.close()


@pytest.mark.asyncio
async def test_a_flood_of_updates_is_bounded_and_says_some_were_lost(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.events import resource_source

    # A small bound proves the same rule. At 256, each update is stored while the fake
    # clock's sleep spins the loop, so the test ran 37 s to past 120 s on a busy host.
    monkeypatch.setattr(resource_source, "INTAKE_MAX", 8)
    rig = Rig(tmp_path)
    rig.holders.hold("chat-1", "files", "file:///a", "rs1")
    for n in range(resource_source.INTAKE_MAX + 10):
        rig.source.handle(update(text=f"t{n}"))
    assert len(rig.source._intake[("chat-1", "files", "file:///a")]) == resource_source.INTAKE_MAX
    await rig.settle()
    texts = [e["data"]["text"] for e in rig.drain()]
    assert texts and texts[-1].startswith("rs1 file:///a may ")
    # Only the updates within the bound are sent; the 10 past it are not.
    sent = "|".join(t.split(" ", 3)[3] for t in texts).split("|")
    assert sent == [f"t{n}" for n in range(resource_source.INTAKE_MAX)]
    await rig.source.close()


@pytest.mark.asyncio
async def test_an_unreadable_holder_store_never_ends_a_row(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    rig.holders.hold("chat-1", "files", "file:///a", "rs1")
    rig.source.handle(update())
    await rig.settle()
    rig.drain()
    rig.source._events.set_state("rs1", {"owed": True, "due": T0})
    rig.holders.started = True
    rig.holders.store_unreadable = True
    del rig.holders.held[("chat-1", "files", "file:///a")]
    assert await rig.source._fire("rs1") is not None
    assert rig.source._events.get("rs1") is not None
    await rig.source.close()


@pytest.mark.asyncio
async def test_an_update_for_a_record_not_filled_yet_waits_for_its_address(
    tmp_path: Path,
) -> None:
    """No code path binds at the first update: it waits until the start's fill has
    written the record's address, then wakes there."""
    rig = Rig(tmp_path)
    rig.holders.hold("chat-1", "files", "file:///a", "rs1", to="")
    tries = {"n": 0}
    tick = rig.clock.tick

    async def fill_on_the_third_try(secs: float) -> None:
        tries["n"] += 1
        if tries["n"] == 3:
            rig.holders.held[("chat-1", "files", "file:///a")].to = rig.address
        await tick(secs)

    rig.source._intake_sleep = fill_on_the_third_try
    rig.source.handle(update())
    await rig.settle()
    assert [e["data"]["subject"] for e in rig.drain()] == ["sub:rs1"]
    assert rig.holders.bound == []  # nothing bound outside the fill
    await rig.source.close()


@pytest.mark.asyncio
async def test_an_update_the_store_refused_once_is_kept_and_stored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sqlite3

    rig = Rig(tmp_path)
    rig.holders.hold("chat-1", "files", "file:///a", "rs1")
    real = rig.source._events.set_state
    fails = {"n": 1}

    def flaky(*a: Any, **k: Any) -> bool:
        if fails["n"]:
            fails["n"] -= 1
            raise sqlite3.OperationalError("database is locked")
        return real(*a, **k)

    monkeypatch.setattr(rig.source._events, "set_state", flaky)
    rig.source.handle(update())
    await rig.settle()
    assert len(rig.drain()) == 1
    await rig.source.close()


@pytest.mark.asyncio
async def test_a_removal_past_the_intake_bound_is_still_taken(tmp_path: Path) -> None:
    from kiro_crew.events import resource_source

    rig = Rig(tmp_path)
    rig.holders.hold("chat-1", "files", "file:///a", "rs1")
    rig.source.handle(update())
    await rig.settle()
    rig.drain()
    for _ in range(resource_source.INTAKE_MAX):
        rig.source.handle(update())
    del rig.holders.held[("chat-1", "files", "file:///a")]
    rig.source.handle(update(kind="removed"))
    await rig.settle()
    assert rig.source._events.get("rs1") is None
    await rig.source.close()


@pytest.mark.asyncio
async def test_a_row_the_loaded_holders_no_longer_hold_is_ended_at_start(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    rig.holders.hold("chat-1", "files", "file:///a", "rs1")
    rig.holders.hold("chat-1", "files", "file:///b", "rs2")
    for uri in ("file:///a", "file:///b"):
        rig.source.handle(update(uri=uri))
    await rig.settle()
    rig.drain()
    await rig.source.close()
    # Removed while the Event service was off: the holders hold rs1 only now.
    del rig.holders.held[("chat-1", "files", "file:///b")]
    again = rig.new_source()
    await again.start()
    await rig.settle(again)
    assert again._events.get("rs1") is not None
    assert again._events.get("rs2") is None
    await again.close()


@pytest.mark.asyncio
async def test_an_update_kept_for_a_retry_never_reaches_a_replacement_subscription(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sqlite3

    rig = Rig(tmp_path)
    rig.holders.hold("chat-1", "files", "file:///a", "rs1")
    real = rig.source._events.set_state
    fails = {"n": 1}

    def flaky(*a: Any, **k: Any) -> bool:
        if fails["n"]:
            fails["n"] -= 1
            # While it waits, the subscription is removed and another takes the URI.
            rig.holders.hold("chat-1", "files", "file:///a", "rs2")
            raise sqlite3.OperationalError("database is locked")
        return real(*a, **k)

    monkeypatch.setattr(rig.source._events, "set_state", flaky)
    rig.source.handle(update(text="for rs1 only"))
    await rig.settle()
    assert rig.drain() == []
    await rig.source.close()


def test_a_wide_text_is_measured_as_the_inbox_stores_it(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    text = "雪" * 5000
    got = rig.source._fitted_text("s", "rs1", "file:///a", "go", [text], 0, False, {})
    # 5,000 CJK characters are 15 KiB of UTF-8: inside both bounds, so nothing is dropped.
    assert text in got


@pytest.mark.asyncio
async def test_an_owed_window_of_a_subscription_gone_while_off_never_fires(
    tmp_path: Path,
) -> None:
    rig = Rig(tmp_path)
    rig.holders.hold("chat-1", "files", "file:///a", "rs1")
    rig.source.handle(update())
    await rig.settle()
    rig.drain()
    rig.source._events.set_state("rs1", {"owed": True, "due": T0})
    await rig.source.close()
    del rig.holders.held[("chat-1", "files", "file:///a")]
    again = rig.new_source()
    again._reconciled.clear()
    await again.start()
    await rig.settle(again)
    assert rig.drain() == []
    assert again._events.get("rs1") is None
    await again.close()


@pytest.mark.asyncio
async def test_a_lone_surrogate_a_server_sent_never_blocks_the_row(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    rig.holders.hold("chat-1", "files", "file:///a", "rs1")
    rig.source.handle(update(text="bad \ud800 text"))
    await rig.settle()
    rig.clock.now += 61
    rig.source.handle(update(text="next"))
    await rig.settle()
    texts = [e["data"]["text"] for e in rig.drain()]
    assert texts == ["rs1 file:///a did bad ? text", "rs1 file:///a did next"]
    await rig.source.close()


def _spy_build(rig: Rig) -> list[tuple[str, str, str]]:
    """Record the address, grant and instruction each wake is built with."""
    built: list[tuple[str, str, str]] = []
    build = rig.source._build_event

    def spy(row: dict, n: str, text: str, payload: dict, due: float, told: str) -> dict:
        built.append((row["to"], row["grant"], told))
        return build(row, n, text, payload, due, told)

    rig.source._build_event = spy
    return built


def _old_row(rig: Rig, to: str) -> None:
    """An Event row written before this build, naming *to*, with a grant of its own."""
    rig.source._events.put(
        subscription={
            "id": "rs1",
            "made_by": "chat-1",
            "to": to,
            "grant": "w1:1:an-old-grant",
            "source": {"kind": "resource", "server": "files", "uri": "file:///a"},
        }
    )


@pytest.mark.asyncio
async def test_a_record_with_no_address_is_filled_once_at_start_before_a_window_fires(
    tmp_path: Path,
) -> None:
    """Filled from what the start's fill answers (its Event row's address when that names
    the own chat, else the live own chat), once; its row then moves there and the row's
    own grant is never read."""
    rig = Rig(tmp_path)
    built = _spy_build(rig)
    other = rig.inbox.ensure(key="chat-2")["address"]
    rig.holders.hold("chat-1", "files", "file:///a", "rs1", to="")
    _old_row(rig, other)
    await asyncio.to_thread(rig.source._events.set_state, "rs1", {"owed": True, "due": 0.0})
    rig.source._reconciled.clear()
    await rig.source.start()
    await rig.settle()
    assert rig.holders.bound == [rig.address]
    assert [e["data"]["subject"] for e in rig.drain()] == ["sub:rs1"]
    assert rig.inbox.claim(address=other) is None
    assert built == [(rig.address, "", "look again")]
    assert await rig.source.addresses() == {rig.address}
    await rig.source.close()


@pytest.mark.asyncio
async def test_a_record_that_cannot_be_filled_stays_owed_and_is_tried_again(
    tmp_path: Path,
) -> None:
    rig = Rig(tmp_path)
    other = rig.inbox.ensure(key="chat-2")["address"]
    rig.holders.hold("chat-1", "files", "file:///a", "rs1", to="")
    _old_row(rig, other)
    await asyncio.to_thread(rig.source._events.set_state, "rs1", {"owed": True, "due": 0.0})
    rig.filled = None
    assert await rig.source._fire("rs1") is not None  # no address: tried again later
    assert rig.inbox.claim(address=other) is None
    assert rig.holders.held[("chat-1", "files", "file:///a")].wakes == 0  # nothing charged
    assert rig.holders.bound == []  # no bind at fire time
    await rig.source.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(("answer", "sent"), [(OTHER, False), (UNKNOWN, True), (THIS, True)])
async def test_only_another_conversation_clears_an_owed_wake(
    tmp_path: Path, answer: str, sent: bool
) -> None:
    """The own chat holds another conversation: nothing is charged or sent for the old
    address. It cannot tell (closed, closing, not loaded): the wake goes to the stored
    inbox, which holds it until the chat opens, as on main."""
    rig = Rig(tmp_path)
    rig.holders.hold("chat-1", "files", "file:///a", "rs1")
    held = rig.holders.held[("chat-1", "files", "file:///a")]
    rig.source.handle(update())
    await rig.settle()
    assert len(rig.drain()) == 1
    rig.answer = answer
    rig.clock.now += 120
    rig.source.handle(update())
    await rig.settle()
    assert len(rig.drain()) == int(sent) and held.wakes == 1 + int(sent)
    row = await asyncio.to_thread(rig.source._events.get, "rs1")
    if not sent:
        assert row["health"] == HEALTH_RETRYING and not row["state"].get("owed")
    await rig.source.close()


@pytest.mark.asyncio
async def test_a_subscribe_from_a_new_conversation_moves_the_wakes_there(
    tmp_path: Path,
) -> None:
    rig = Rig(tmp_path)
    rig.holders.hold("chat-1", "files", "file:///a", "rs1")
    held = rig.holders.held[("chat-1", "files", "file:///a")]
    rig.source.handle(update())
    await rig.settle()
    rig.drain()
    fresh = rig.inbox.ensure(key="chat-1-new")["address"]
    held.to = fresh  # the subscribe from the new conversation stored its address
    rig.clock.now += 120
    rig.source.handle(update())
    await rig.settle()
    assert rig.drain() == [] and rig.inbox.claim(address=fresh) is not None
    assert (await asyncio.to_thread(rig.source._events.get, "rs1"))["to"] == fresh
    assert await rig.source.addresses() == {fresh}
    await rig.source.close()


@pytest.mark.asyncio
async def test_addresses_are_the_held_records_and_pending_sends_only(tmp_path: Path) -> None:
    """A held subscription with no row yet keeps its inbox; a row's own address counts
    only while a send of it is pending."""
    rig = Rig(tmp_path)
    other = rig.inbox.ensure(key="chat-2")["address"]
    rig.holders.hold("chat-1", "files", "file:///a", "rs1")
    assert await rig.source.addresses() == {rig.address}
    _old_row(rig, other)
    assert await rig.source.addresses() == {rig.address}
    await asyncio.to_thread(
        rig.source._events.prepare, "rs1", lambda r, n: {"id": f"e{n}"}, to=other
    )
    assert await rig.source.addresses() == {rig.address, other}
    await rig.source.close()


@pytest.mark.asyncio
async def test_addresses_cannot_tell_while_the_holder_store_is_not_loaded(
    tmp_path: Path,
) -> None:
    rig = Rig(tmp_path)
    rig.holders.hold("chat-1", "files", "file:///a", "rs1")
    rig.holders.started = False  # type: ignore[attr-defined]
    assert await rig.source.addresses() is None
    rig.holders.started, rig.holders.store_unreadable = True, True  # type: ignore[attr-defined]
    assert await rig.source.addresses() is None
    await rig.source.close()


@pytest.mark.asyncio
async def test_addresses_cannot_tell_while_one_held_record_has_no_address(
    tmp_path: Path,
) -> None:
    rig = Rig(tmp_path)
    rig.holders.hold("chat-1", "files", "file:///a", "rs1")
    rig.holders.hold("chat-1", "files", "file:///b", "rs2", to="")
    assert await rig.source.addresses() is None
    rig.holders.held[("chat-1", "files", "file:///b")].to = rig.address  # filled at start
    assert await rig.source.addresses() == {rig.address}
    await rig.source.close()


@pytest.mark.asyncio
async def test_addresses_keep_another_sources_rows(tmp_path: Path) -> None:
    """An MCP event row is not a resource subscription: its own address stays kept."""
    rig = Rig(tmp_path)
    mcp_inbox = rig.inbox.ensure(key="chat-3")["address"]
    rig.source._events.put(
        subscription={
            "id": "evs1",
            "made_by": "chat-3",
            "to": mcp_inbox,
            "source": {"kind": "mcp", "server": "s", "event": "e", "arguments": {}},
        }
    )
    assert await rig.source.addresses() == {mcp_inbox}
    rig.holders.hold("chat-1", "files", "file:///a", "rs1")
    assert await rig.source.addresses() == {mcp_inbox, rig.address}
    await rig.source.close()


@pytest.mark.asyncio
async def test_an_update_before_the_first_row_survives_a_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The store refuses the first row while the gateway runs; the stop makes the row
    from the address the subscription record holds and keeps the update owed."""
    import sqlite3

    from kiro_crew.events import resource_source

    monkeypatch.setattr(resource_source, "CLOSE_DRAIN_SECS", 0)  # the stop does not wait
    rig = Rig(tmp_path)
    rig.holders.hold("chat-1", "files", "file:///a", "rs1")
    events = rig.source._events
    put = events.put

    def busy_but_for_the_stop(**kw: Any) -> Any:
        # The intake makes a row with replace; the stop's checkpoint never replaces one.
        if kw.get("replace", True):
            raise sqlite3.OperationalError("database is locked")
        return put(**kw)

    events.put = busy_but_for_the_stop  # type: ignore[method-assign]
    rig.source.handle(update(text="first"))
    await asyncio.wait_for(rig.source.close(), FALLBACK_TIMEOUT_SECS)
    row = await asyncio.to_thread(events.get, "rs1")
    assert row is not None and row["to"] == rig.address
    assert row["state"]["owed"] is True and row["state"]["may_have_changed"] is True
    assert rig.drain() == []


def test_many_short_texts_fit_the_reader_with_their_separators(tmp_path: Path) -> None:
    from kiro_crew.dashboard.resource_wakes import build_delta_text

    rig = Rig(tmp_path)

    def real(
        server: str, sub: str, uri: str, told: str, texts: list, dropped: int, mhc: bool
    ) -> str:
        return build_delta_text(
            server, sub, texts, told, may_have_changed=mhc, dropped=dropped, uri=uri
        )

    rig.source._wake_text = real
    texts = ["x"] * 4000
    got = rig.source._fitted_text("s", "rs1", "file:///a", "go", texts, 0, False, {})
    assert len(got) <= rig.source._wake_chars_max


@pytest.mark.asyncio
async def test_a_wake_carries_the_instruction_and_right_it_was_charged_with(
    tmp_path: Path,
) -> None:
    """Pair re-subscribe / wake: whatever commits before the charge is what the wake
    carries, both its words and its right, never one from each subscribe."""
    rig = Rig(tmp_path)
    built = _spy_build(rig)
    rig.holders.hold("chat-1", "files", "file:///a", "rs1")
    held = rig.holders.held[("chat-1", "files", "file:///a")]
    held.grant = "first"
    stuck = asyncio.Event()

    async def never(_secs: float) -> None:
        await stuck.wait()

    rig.source.handle(update())
    await rig.settle()
    rig.source._sleep = never
    rig.clock.now += 5
    rig.source.handle(update())
    await asyncio.wait(list(rig.source._drainers.values()), timeout=5)
    # A re-subscribe commits while the window is open: same id, new words and right.
    held.instruction, held.grant = "new words", "second"
    await rig.source._fire("rs1")
    assert built == [(rig.address, "first", "look again"), (rig.address, "second", "new words")]
    await rig.source.close()


@pytest.mark.asyncio
async def test_an_unsubscribe_before_the_charge_sends_nothing_and_ends_the_row(
    tmp_path: Path,
) -> None:
    """Pair unsubscribe / wake: the charge finds no subscription."""
    rig = Rig(tmp_path)
    rig.holders.hold("chat-1", "files", "file:///a", "rs1")
    calls = {"n": 0}
    charge = rig.holders.charge_wake

    async def unsubscribed_first(*args: Any, **kw: Any) -> Any:
        calls["n"] += 1
        rig.holders.held.clear()  # the unsubscribe committed just before
        return await charge(*args, **kw)

    rig.holders.charge_wake = unsubscribed_first  # type: ignore[method-assign]
    rig.source.handle(update())
    await rig.settle()
    assert calls["n"] == 1
    assert rig.drain() == []
    assert await asyncio.to_thread(rig.source._events.get, "rs1") is None
    await rig.source.close()


@pytest.mark.asyncio
async def test_two_fires_of_one_row_charge_and_send_once(tmp_path: Path) -> None:
    """Pair wake / wake: the row lock lets one fire send what is owed."""
    rig = Rig(tmp_path)
    rig.holders.hold("chat-1", "files", "file:///a", "rs1")
    stuck = asyncio.Event()

    async def never(_secs: float) -> None:
        await stuck.wait()

    rig.source.handle(update())
    await rig.settle()
    assert len(rig.drain()) == 1
    # The next update waits out the window; two fires of it race.
    rig.source._sleep = never
    rig.clock.now += 5
    rig.source.handle(update())
    await asyncio.wait(list(rig.source._drainers.values()), timeout=5)
    await asyncio.gather(rig.source._fire("rs1"), rig.source._fire("rs1"))
    assert len(rig.drain()) == 1
    assert rig.holders.held[("chat-1", "files", "file:///a")].wakes == 2
    await rig.source.close()


def test_an_old_window_with_a_lone_surrogate_still_sends(tmp_path: Path) -> None:
    import asyncio as aio

    rig = Rig(tmp_path)
    rig.holders.hold("chat-1", "files", "file:///a", "rs1")

    async def go() -> None:
        rig.source.handle(update())
        await rig.settle()
        rig.drain()
        rig.source._events.set_state(
            "rs1", {"owed": True, "due": T0, "texts": ["old \ud800 text"], "last_fired": T0 - 120}
        )
        await rig.source._fire("rs1")
        await rig.source.close()

    aio.run(go())
    assert [e["data"]["text"] for e in rig.drain()] == ["rs1 file:///a did old ? text"]


@pytest.mark.asyncio
async def test_updates_a_stopped_drainer_still_held_are_kept_for_the_next_start(
    tmp_path: Path,
) -> None:
    rig = Rig(tmp_path)
    rig.holders.hold("chat-1", "files", "file:///a", "rs1")
    rig.source.handle(update())
    await rig.settle()
    rig.drain()
    # Taken, and not stored yet when the stop comes.
    rig.source._intake[("chat-1", "files", "file:///a")] = [(update(text="late"), "rs1")]
    await rig.source.close()
    state = rig.source._events.get("rs1")["state"]
    assert state["owed"] is True and state["may_have_changed"] is True
    again = rig.new_source()
    await again.start()
    await rig.settle(again)
    assert [e["data"]["text"] for e in rig.drain()] == ["rs1 file:///a may "]
    await again.close()


@pytest.mark.asyncio
async def test_a_wake_armed_before_recovery_reads_the_store_is_charged_once(
    tmp_path: Path,
) -> None:
    """An update that arms a timer while the start's recovery runs keeps that timer."""
    rig = Rig(tmp_path)
    rig.holders.hold("chat-1", "files", "file:///a", "rs1")
    charging = asyncio.Event()
    go_on = asyncio.Event()
    calls: list[str] = []
    charge = rig.holders.charge_wake

    async def slow_charge(*args: Any, **kw: Any) -> Optional[tuple[int, Any]]:
        calls.append(args[3])
        charging.set()
        await go_on.wait()
        return await charge(*args, **kw)

    rig.holders.charge_wake = slow_charge  # type: ignore[method-assign]
    rig.source.handle(update())
    await asyncio.wait_for(charging.wait(), FALLBACK_TIMEOUT_SECS)
    # The timer is charging; now the start's recovery finds the row owed. It has armed
    # what it arms once it looks for owed sends.
    armed = asyncio.Event()
    loop = asyncio.get_running_loop()
    pending_ids = rig.source._events.pending_ids

    def looked(source: str) -> list[str]:
        loop.call_soon_threadsafe(armed.set)
        return pending_ids(source)

    rig.source._events.pending_ids = looked  # type: ignore[method-assign]
    await rig.source.start()
    await asyncio.wait_for(armed.wait(), FALLBACK_TIMEOUT_SECS)
    go_on.set()
    await rig.settle()
    assert calls == ["rs1"]
    assert len(rig.drain()) == 1
    await rig.source.close()


@pytest.mark.asyncio
async def test_a_quick_restart_waits_for_the_window_of_the_last_wake(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    rig.holders.hold("chat-1", "files", "file:///a", "rs1")
    rig.source.handle(update())
    await rig.settle()
    rig.drain()
    fired_at = rig.clock.now
    # Taken and not stored when the stop comes, right after that wake.
    rig.source._intake[("chat-1", "files", "file:///a")] = [(update(text="late"), "rs1")]
    await rig.source.close()
    again = rig.new_source()
    await again.start()
    await rig.settle(again)
    box = rig.inbox.backlog(address=rig.address)["inboxes"][0]
    assert box["waiting"] == 1
    assert box["first"]["created"] >= fired_at + 60
    await again.close()


@pytest.mark.asyncio
async def test_a_window_whose_send_could_not_be_written_is_charged_once(
    tmp_path: Path,
) -> None:
    """The store refuses the write ahead after the charge: the retry of that window is
    not charged again, and the next window is."""
    import sqlite3

    rig = Rig(tmp_path)
    rig.holders.hold("chat-1", "files", "file:///a", "rs1")
    held = rig.holders.held[("chat-1", "files", "file:///a")]
    rig.source.handle(update())
    await rig.settle()
    assert len(rig.drain()) == 1 and held.wakes == 1
    stuck = asyncio.Event()

    async def never(_secs: float) -> None:
        await stuck.wait()

    # The next windows wait out the fold, so only the calls below fire them.
    rig.source._sleep = never
    events = rig.source._events
    prepare = events.prepare
    refusals = {"left": 1}

    def busy_once(*a: Any, **k: Any) -> Any:
        if refusals["left"]:
            refusals["left"] -= 1
            raise sqlite3.OperationalError("database is locked")
        return prepare(*a, **k)

    events.prepare = busy_once  # type: ignore[method-assign]
    rig.clock.now += 5
    rig.source.handle(update())
    await asyncio.wait(list(rig.source._drainers.values()), timeout=5)
    assert await rig.source._fire("rs1") is not None  # the write failed: tried again
    assert held.wakes == 2
    assert await rig.source._fire("rs1") is None
    assert len(rig.drain()) == 1 and held.wakes == 2  # one window, one charge
    rig.source.handle(update())
    await asyncio.wait(list(rig.source._drainers.values()), timeout=5)
    await rig.source._fire("rs1")
    assert len(rig.drain()) == 1 and held.wakes == 3  # a sent window is never free
    await rig.source.close()


def _older_send(rig: Rig) -> Any:
    """The build of a send written ahead as a wake is: a whole event the inbox stores."""

    def build(row: dict, n: int) -> dict:
        return unsigned_event(row, str(n), "the older send", {}, rig.clock.now, "")

    return build


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", ["stored", "failed", "refused"])
async def test_an_older_send_answered_during_a_holder_pause_keeps_its_reason(
    tmp_path: Path, answer: str
) -> None:
    rig = Rig(tmp_path)
    rig.holders.hold("chat-1", "files", "file:///a", "rs1")
    rig.source.handle(update())
    await rig.settle()
    rig.drain()
    events = rig.source._events
    # A send written ahead and not answered yet, as when the inbox is away.
    written = await asyncio.to_thread(events.prepare, "rs1", _older_send(rig), to=rig.address)
    assert written is not None
    rig.source.handle(update(kind="paused", reason="the server stopped"))
    await asyncio.wait(list(rig.source._drainers.values()), timeout=5)
    if answer == "stored":
        await asyncio.to_thread(events.settle, "rs1", written, answer={"delivery_id": "d1"})
    elif answer == "failed":
        with pytest.raises(OSError):
            await asyncio.to_thread(events.settle, "rs1", written, error=OSError("away"))
    else:
        from kiro_crew.portable_events.api import Fault

        await asyncio.to_thread(events.settle, "rs1", written, error=Fault("forbidden"))
        assert (await asyncio.to_thread(events.get, "rs1"))["pending"] is False  # dropped
    row = await asyncio.to_thread(events.get, "rs1")
    assert (row["health"], row["reason"]) == (HEALTH_RETRYING, "the server stopped")
    await rig.source.close()


@pytest.mark.asyncio
async def test_a_window_due_while_the_holder_is_paused_is_held_with_its_reason(
    tmp_path: Path,
) -> None:
    rig = Rig(tmp_path)
    rig.holders.hold("chat-1", "files", "file:///a", "rs1")
    rig.holders.paused_servers.add("files")
    rig.source.handle(update())
    await rig.settle()
    row = await asyncio.to_thread(rig.source._events.get, "rs1")
    assert (row["health"], row["reason"]) == (HEALTH_RETRYING, "the server stopped")
    assert row["state"]["held"] is True and rig.drain() == []
    await rig.source.close()


@pytest.mark.asyncio
async def test_a_send_replayed_at_start_while_the_holder_is_paused_keeps_its_reason(
    tmp_path: Path,
) -> None:
    """A row from before (paused, a send written ahead, no ``held`` yet): the start holds
    it before the replay, so the inbox's answer keeps the holder's reason."""
    rig = Rig(tmp_path)
    rig.holders.hold("chat-1", "files", "file:///a", "rs1")
    rig.source.handle(update())
    await rig.settle()
    rig.drain()
    events = rig.source._events
    await asyncio.to_thread(events.prepare, "rs1", _older_send(rig), to=rig.address)
    rig.holders.paused_servers.add("files")
    rig.source._reconciled.clear()
    await rig.source.start()
    await rig.settle()
    row = await asyncio.to_thread(events.get, "rs1")
    assert row["pending"] is False and len(rig.drain()) == 1  # the replay went out
    assert (row["health"], row["reason"]) == (HEALTH_RETRYING, "the server stopped")
    await rig.source.close()


@pytest.mark.asyncio
async def test_a_hold_the_store_refuses_at_start_still_arms_and_replays_what_is_owed(
    tmp_path: Path,
) -> None:
    """The first hold write at start meets a busy store: recovery tries again, and the
    owed window of another server and the paused row's older send still go out."""
    import sqlite3

    rig = Rig(tmp_path)
    rig.holders.hold("chat-1", "files", "file:///a", "rs1")
    rig.holders.hold("chat-1", "docs", "doc://1", "rs2")
    rig.source.handle(update())
    rig.source.handle(update(server="docs", uri="doc://1"))
    await rig.settle()
    rig.drain()
    events = rig.source._events
    await asyncio.to_thread(events.prepare, "rs1", _older_send(rig), to=rig.address)
    await asyncio.to_thread(
        events.set_state, "rs2", {"owed": True, "due": 0.0, "last_fired": rig.clock.now - 120}
    )
    rig.holders.paused_servers.add("files")
    set_state = events.set_state
    refusals = {"left": 1}

    def busy_once(*a: Any, **k: Any) -> Any:
        if k.get("health") is not None and refusals["left"]:
            refusals["left"] -= 1
            raise sqlite3.OperationalError("database is locked")
        return set_state(*a, **k)

    events.set_state = busy_once  # type: ignore[method-assign]
    rig.source._reconciled.clear()
    await rig.source.start()
    await rig.settle()
    assert refusals["left"] == 0
    assert sorted(e["data"]["subject"] for e in rig.drain()) == ["sub:rs1", "sub:rs2"]
    row = await asyncio.to_thread(events.get, "rs1")
    assert (row["health"], row["reason"]) == (HEALTH_RETRYING, "the server stopped")
    await rig.source.close()


@pytest.mark.asyncio
async def test_a_held_row_gets_its_holder_s_current_reason_after_a_restart(
    tmp_path: Path,
) -> None:
    rig = Rig(tmp_path)
    rig.holders.hold("chat-1", "files", "file:///a", "rs1")
    rig.source.handle(update())
    await rig.settle()
    rig.drain()
    events = rig.source._events
    await asyncio.to_thread(
        events.set_state,
        "rs1",
        {"missed": True, "held": True},
        health=HEALTH_RETRYING,
        reason="remote subscriptions are off",
    )
    rig.holders.paused_servers.add("files")
    rig.source._reconciled.clear()
    await rig.source.start()
    await rig.settle()
    row = await asyncio.to_thread(events.get, "rs1")
    assert (row["health"], row["reason"]) == (HEALTH_RETRYING, "the server stopped")
    await rig.source.close()
