"""MCP resource updates through the Event service: today's timing, a durable inbox."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Optional

import pytest

from kiro_crew.events.api import HEALTH_RETRYING
from kiro_crew.events.local import LocalEvents
from kiro_crew.events.resource_source import ResourceSource, default_wake_text, utc_day
from kiro_crew.portable_events.store import SqliteStore
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

#: Ten minutes before a UTC day ends.
T0 = 1_800_143_400.0


class Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> float:
        return self.now

    #: Set by the rig: whether updates taken are still being stored. A window lasts far
    #: longer than storing one, so the fake time moves only once they are stored.
    busy: Any = staticmethod(lambda: False)

    async def tick(self, secs: float) -> None:
        """A wait inside the intake itself, which must not wait for the intake."""
        self.now += secs
        await asyncio.sleep(0)

    async def sleep(self, secs: float) -> None:
        while self.busy():
            await asyncio.sleep(0)
        self.now += secs
        await asyncio.sleep(0)


class Holders:
    """The holder service as the source sees it: ids, pauses and the day's wake count."""

    def __init__(self) -> None:
        self.held: dict[tuple[str, str, str], SimpleNamespace] = {}
        self.paused_servers: set[str] = set()

    def hold(self, session: str, server: str, uri: str, sub_id: str) -> None:
        self.held[(session, server, uri)] = SimpleNamespace(
            id=sub_id, instruction="look again", wake_day="", wakes=0
        )

    def subscription(self, session_key: str, server: str, uri: str) -> Any:
        return self.held.get((session_key, server, uri))

    def paused(self, session_key: str, server: str, uri: str) -> bool:
        return server in self.paused_servers

    async def charge_wake(
        self, session_key: str, server: str, uri: str, subscription_id: str, *, day: str, limit: int
    ) -> Optional[int]:
        meta = self.held.get((session_key, server, uri))
        if meta is None or meta.id != subscription_id:
            return None
        if meta.wake_day != day:
            meta.wake_day, meta.wakes = day, 0
        if meta.wakes >= limit:
            return 0
        meta.wakes += 1
        return meta.wakes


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
        self.paused: list[tuple] = []
        self.path = tmp_path / "events.db"
        self.limit = limit
        self.source = self.new_source()
        self.clock.busy = lambda: bool(self.source._drainers)

    def new_source(self, sleep: Any = None) -> ResourceSource:
        async def address_of(session_key: str) -> str | None:
            return self.address if session_key == "chat-1" else None

        async def budget_paused(*args: str) -> None:
            self.paused.append(args)

        source = ResourceSource(
            LocalEvents(self.path, self.inbox, clock=self.clock),
            self.holders,
            address_of,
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
    assert rig.paused == [("chat-1", "files", "file:///a", "rs1", utc_day(T0))]
    got = rig.drain()
    assert [e["data"]["text"] for e in got] == ["rs1 file:///a may "]
    assert utc_day(got[0]["data"]["due"]) != utc_day(T0)
    await rig.source.close()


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
async def test_a_flood_of_updates_is_bounded_and_says_some_were_lost(tmp_path: Path) -> None:
    from kiro_crew.events import resource_source

    rig = Rig(tmp_path)
    rig.holders.hold("chat-1", "files", "file:///a", "rs1")
    for n in range(resource_source.INTAKE_MAX + 10):
        rig.source.handle(update(text=f"t{n}"))
    assert len(rig.source._intake[("chat-1", "files", "file:///a")]) == resource_source.INTAKE_MAX
    await rig.settle()
    texts = [e["data"]["text"] for e in rig.drain()]
    assert texts and texts[-1].startswith("rs1 file:///a may ")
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
async def test_an_update_before_the_chat_has_an_inbox_waits_for_it(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    rig.holders.hold("chat-1", "files", "file:///a", "rs1")
    asks = {"n": 0}
    real = rig.source._address_of

    async def not_yet(session_key: str) -> str | None:
        asks["n"] += 1
        return None if asks["n"] < 3 else await real(session_key)

    rig.source._address_of = not_yet
    rig.source.handle(update())
    await rig.settle()
    assert [e["data"]["subject"] for e in rig.drain()] == ["sub:rs1"]
    assert asks["n"] == 4  # once more as the window opens, for the own chat then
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


@pytest.mark.asyncio
async def test_an_open_window_goes_to_the_chat_it_was_opened_for(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    other = rig.inbox.ensure(key="chat-2")["address"]
    rig.holders.hold("chat-1", "files", "file:///a", "rs1")
    rig.source.handle(update())
    await rig.settle()
    rig.drain()
    stuck = asyncio.Event()

    async def never(_secs: float) -> None:
        await stuck.wait()

    rig.source._sleep = never
    rig.clock.now += 5
    rig.source.handle(update(text="for the first chat"))
    await asyncio.wait(list(rig.source._drainers.values()), timeout=5)
    # Another tab of the session subscribes again: the row now points at its chat.
    rig.source._events.put(
        subscription={
            "id": "rs1",
            "made_by": "chat-1",
            "to": other,
            "source": {"kind": "resource", "server": "files", "uri": "file:///a"},
        }
    )
    assert await rig.source._fire("rs1") is None
    assert [e["data"]["text"] for e in rig.drain()] == ["rs1 file:///a did for the first chat"]
    await rig.source.close()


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
async def test_an_open_window_keeps_the_instruction_it_was_opened_with(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    rig.holders.hold("chat-1", "files", "file:///a", "rs1")
    told: list[str] = []

    def spy(server: str, sub: str, uri: str, instruction: str, *rest: Any) -> str:
        told.append(instruction)
        return _text(server, sub, uri, instruction, *rest)

    rig.source._wake_text = spy
    stuck = asyncio.Event()

    async def never(_secs: float) -> None:
        await stuck.wait()

    rig.source.handle(update())
    await rig.settle()
    rig.source._sleep = never
    rig.clock.now += 5
    rig.source.handle(update())
    await asyncio.wait(list(rig.source._drainers.values()), timeout=5)
    rig.holders.held[("chat-1", "files", "file:///a")].instruction = "another tab's words"
    await rig.source._fire("rs1")
    assert told == ["look again", "look again"]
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

    async def slow_charge(*args: Any, **kw: Any) -> Optional[int]:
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

    def looked() -> list[str]:
        loop.call_soon_threadsafe(armed.set)
        return pending_ids()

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
@pytest.mark.parametrize("step", ["get", "put", "set_state"])
async def test_a_store_failure_keeps_the_update_queued_until_it_is_stored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    import sqlite3

    from kiro_crew.events import resource_source

    rig = Rig(tmp_path)
    rig.holders.hold("chat-1", "files", "file:///a", "rs1")
    real = getattr(rig.source._events, step)
    fails = {"n": resource_source.INTAKE_TRIES + 5}  # past the old give-up count

    def locked(*a: Any, **k: Any) -> Any:
        if fails["n"]:
            fails["n"] -= 1
            raise sqlite3.OperationalError("database is locked")
        return real(*a, **k)

    # Reading the row, making it or writing its owed window meets a locked store.
    monkeypatch.setattr(rig.source._events, step, locked)
    rig.source.handle(update())
    await rig.settle()
    # The URI-only update stays URI-only: no lost text is counted.
    assert [e["data"]["text"] for e in rig.drain()] == ["rs1 file:///a did "]
    await rig.source.close()


@pytest.mark.asyncio
async def test_the_overflow_mark_is_retried_like_any_update(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sqlite3

    from kiro_crew.events import resource_source

    monkeypatch.setattr(resource_source, "INTAKE_MAX", 3)
    rig = Rig(tmp_path)
    rig.holders.hold("chat-1", "files", "file:///a", "rs1")
    rig.source._drainers[("chat-1", "files", "file:///a")] = None  # type: ignore[assignment]
    for n in range(resource_source.INTAKE_MAX + 1):
        rig.source.handle(update(text=f"t{n}"))
    real, fails = rig.source._events.set_state, {"n": 0}

    def flaky(row_id: str, state: dict, **k: Any) -> Any:
        # The store fails once, on the overflow mark's own write.
        if state.get("may_have_changed") and not fails["n"]:
            fails["n"] = 1
            raise sqlite3.OperationalError("database is locked")
        return real(row_id, state, **k)

    monkeypatch.setattr(rig.source._events, "set_state", flaky)
    key = ("chat-1", "files", "file:///a")
    rig.source._drainers[key] = rig.source._spawn(rig.source._drain(key), "events-test")
    await rig.settle()
    assert fails["n"] == 1
    assert any(e["data"]["text"].startswith("rs1 file:///a may ") for e in rig.drain())
    await rig.source.close()


@pytest.mark.asyncio
async def test_a_close_with_a_queued_update_keeps_it_owed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.events import resource_source

    rig = Rig(tmp_path)
    rig.holders.hold("chat-1", "files", "file:///a", "rs1")
    rig.source.handle(update())
    await rig.settle()
    rig.drain()
    stuck = asyncio.Event()

    async def blocked(*_a: Any, **_k: Any) -> None:
        await stuck.wait()

    monkeypatch.setattr(rig.source, "_take", blocked)
    monkeypatch.setattr(resource_source, "CLOSE_DRAIN_SECS", 0.5)  # flake-ok: drain never ends
    rig.source.handle(update(text="queued"))
    await asyncio.sleep(0)
    await rig.source.close()
    state = rig.source._events.get("rs1")["state"]
    assert state["owed"] is True and state["may_have_changed"] is True


@pytest.mark.asyncio
async def test_the_pause_notice_comes_once_when_the_first_uri_has_no_inbox(
    tmp_path: Path,
) -> None:
    rig = Rig(tmp_path)
    rig.holders.hold("chat-2", "files", "file:///a", "rs1")  # chat-2 has no inbox
    rig.holders.hold("chat-1", "files", "file:///b", "rs2")
    noticed: list[str] = []
    rig.source._holder_paused = lambda event: noticed.append(event.uri)
    rig.holders.paused_servers.add("files")
    first = update(uri="file:///a", kind="paused", reason="stopped", session_key="chat-2")
    rig.source.handle(first)
    rig.source.handle(update(uri="file:///b", kind="paused", reason="stopped", notify=False))
    await rig.settle()
    assert noticed == ["file:///a"]
    assert rig.source._events.get("rs2")["health"] == HEALTH_RETRYING
    await rig.source.close()


@pytest.mark.asyncio
async def test_a_late_grant_for_a_newer_or_removed_subscription_is_dropped(
    tmp_path: Path,
) -> None:
    rig = Rig(tmp_path)
    rig.holders.hold("chat-1", "files", "file:///a", "rs1")
    rig.holders.held[("chat-1", "files", "file:///a")].revision = 2
    key = ("chat-1", "files", "file:///a")
    await rig.source.adopt(*key, "rs1", "old", rig.address, 1)
    assert rig.source._events.get("rs1") is None
    await rig.source.adopt(*key, "rs1", "new", rig.address, 2)
    assert rig.source._events.get("rs1")["grant"] == "new"
    del rig.holders.held[key]
    await rig.source.adopt(*key, "rs1", "late", rig.address, 2)
    assert rig.source._events.get("rs1")["grant"] == "new"
    await rig.source.close()


@pytest.mark.asyncio
async def test_a_window_opens_to_the_own_chat_whatever_the_row_names(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    rig.holders.hold("chat-1", "files", "file:///a", "rs1")
    # A row from before, naming another inbox, with that inbox's grant.
    await rig.source.put("chat-1", "files", "file:///a", "rs1", grant="g", to="elsewhere")
    rig.source.handle(update())
    await rig.settle()
    got = rig.drain()
    assert [e["data"]["subject"] for e in got] == ["sub:rs1"]
    await rig.source.close()
