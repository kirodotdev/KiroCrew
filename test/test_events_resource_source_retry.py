"""A resource update the Event store failed to take is kept, retried and sent once."""

from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from test_events_resource_source import Rig, update

from kiro_crew.events import resource_source
from kiro_crew.events.api import HEALTH_RETRYING

KEY = ("chat-1", "files", "file:///a")


def _locked(rig: Rig, monkeypatch: pytest.MonkeyPatch, step: str, fails: int, on_fail=None):
    """Make the store's *step* fail *fails* times with a locked database, then work."""
    real = getattr(rig.source._events, step)
    left = {"n": fails, "calls": 0}

    def flaky(*a: Any, **k: Any) -> Any:
        left["calls"] += 1
        if left["n"]:
            left["n"] -= 1
            if on_fail is not None:
                on_fail()
            raise sqlite3.OperationalError("database is locked")
        return real(*a, **k)

    monkeypatch.setattr(rig.source._events, step, flaky)
    return left


def _waits(rig: Rig) -> list[float]:
    """Record each wait between two tries, and keep the rig's fake time moving."""
    waits: list[float] = []
    tick = rig.source._intake_sleep

    async def recorded(secs: float) -> None:
        waits.append(secs)
        await tick(secs)

    rig.source._intake_sleep = recorded
    return waits


@pytest.mark.asyncio
@pytest.mark.parametrize("step", ["get", "put", "set_state"])
async def test_a_store_failure_at_each_step_keeps_the_update_until_it_is_stored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    rig = Rig(tmp_path)
    rig.holders.hold(*KEY, "rs1")
    # Reading the row, making it or writing its owed window: past the old give-up count.
    left = _locked(rig, monkeypatch, step, resource_source.INTAKE_TRIES + 5)
    waits = _waits(rig)
    rig.source.handle(update(text="hello"))
    await rig.settle()
    assert left["n"] == 0
    # One wake, its text folded once: a retry sends nothing twice.
    assert [e["data"]["text"] for e in rig.drain()] == ["rs1 file:///a did hello"]
    # Backoff: doubled from the first wait, never past the retry ceiling.
    assert waits[:7] == [1.0, 2.0, 4.0, 8.0, 16.0, 32.0, resource_source.RETRY_SECS]
    assert max(waits) == resource_source.RETRY_SECS
    await rig.source.close()


@pytest.mark.asyncio
async def test_a_uri_only_update_retried_stays_uri_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = Rig(tmp_path)
    rig.holders.hold(*KEY, "rs1")
    _locked(rig, monkeypatch, "set_state", 3)
    rig.source.handle(update())
    await rig.settle()
    (wake,) = rig.drain()
    assert wake["data"]["text"] == "rs1 file:///a did "
    state = rig.source._events.get("rs1")["state"]
    assert not state.get("dropped") and not state.get("may_have_changed")
    await rig.source.close()


@pytest.mark.asyncio
async def test_a_row_written_before_the_store_failed_is_not_made_twice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = Rig(tmp_path)
    rig.holders.hold(*KEY, "rs1")
    real = rig.source._events.put
    calls = {"n": 0}

    def wrote_then_failed(*a: Any, **k: Any) -> Any:
        calls["n"] += 1
        row = real(*a, **k)
        if calls["n"] == 1:
            raise sqlite3.OperationalError("disk I/O error")
        return row

    monkeypatch.setattr(rig.source._events, "put", wrote_then_failed)
    rig.source.handle(update(text="once"))
    await rig.settle()
    # The retry reads the row it made and makes no second one.
    assert calls["n"] == 1
    assert [e["data"]["text"] for e in rig.drain()] == ["rs1 file:///a did once"]
    await rig.source.close()


@pytest.mark.asyncio
async def test_an_update_for_the_same_uri_during_a_retry_waits_behind_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = Rig(tmp_path)
    rig.holders.hold(*KEY, "rs1")
    sent = {"done": False}

    def second_comes() -> None:
        if not sent["done"]:
            sent["done"] = True
            rig.source.handle(update(text="second"))

    _locked(rig, monkeypatch, "set_state", 4, on_fail=second_comes)
    rig.source.handle(update(text="first"))
    await rig.settle()
    # Both in order, each once: the first wakes when it is stored, the second after it.
    texts = [e["data"]["text"] for e in rig.drain()]
    assert texts == ["rs1 file:///a did first", "rs1 file:///a did second"]
    await rig.source.close()


@pytest.mark.asyncio
async def test_an_unsubscribe_during_a_retry_ends_the_row_and_sends_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = Rig(tmp_path)
    rig.holders.hold(*KEY, "rs1")

    def unsubscribed() -> None:
        if KEY in rig.holders.held:
            del rig.holders.held[KEY]
            rig.source.handle(update(kind="removed"))

    # The row is made, then writing its window fails while the unsubscribe lands.
    _locked(rig, monkeypatch, "set_state", 2, on_fail=unsubscribed)
    rig.source.handle(update(text="for rs1"))
    await rig.settle()
    assert rig.drain() == []
    assert rig.source._events.get("rs1") is None
    assert not rig.source._intake and not rig.source._drainers
    await rig.source.close()


@pytest.mark.asyncio
async def test_a_stop_with_an_update_still_retried_keeps_it_owed_for_the_next_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = Rig(tmp_path)
    rig.holders.hold(*KEY, "rs1")
    rig.source.handle(update())
    await rig.settle()
    rig.drain()
    # The store refuses the window from now on, past the stop.
    _locked(rig, monkeypatch, "set_state", 10**9)
    monkeypatch.setattr(resource_source, "CLOSE_DRAIN_SECS", 0.5)  # flake-ok: drain never ends
    rig.source.handle(update(text="queued"))
    for _ in range(20):
        await asyncio.sleep(0)
    assert rig.source._intake[KEY]
    await rig.source.close()
    assert not rig.source._drainers
    state = rig.source._events.get("rs1")["state"]
    assert state["owed"] is True and state["may_have_changed"] is True
    again = rig.new_source()
    await again.start()
    await rig.settle(again)
    assert [e["data"]["text"] for e in rig.drain()] == ["rs1 file:///a may "]
    await again.close()


@pytest.mark.asyncio
async def test_the_queue_stays_bounded_while_the_store_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(resource_source, "INTAKE_MAX", 16)
    rig = Rig(tmp_path)
    rig.holders.hold(*KEY, "rs1")
    sizes: list[int] = []

    def flood() -> None:
        for n in range(resource_source.INTAKE_MAX // 2):
            rig.source.handle(update(text=f"t{n}"))
        sizes.append(len(rig.source._intake[KEY]))

    _locked(rig, monkeypatch, "set_state", 8, on_fail=flood)
    rig.source.handle(update(text="first"))
    await rig.settle()
    assert max(sizes) == resource_source.INTAKE_MAX
    # The last wake says some were lost.
    texts = [e["data"]["text"] for e in rig.drain()]
    assert texts[-1].startswith("rs1 file:///a may ")
    await rig.source.close()


@pytest.mark.asyncio
async def test_the_overflow_mark_is_retried_like_any_update(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(resource_source, "INTAKE_MAX", 3)
    rig = Rig(tmp_path)
    rig.holders.hold(*KEY, "rs1")
    rig.source._drainers[KEY] = None  # type: ignore[assignment]
    for n in range(resource_source.INTAKE_MAX + 1):
        rig.source.handle(update(text=f"t{n}"))
    assert KEY in rig.source._overflow
    real, fails = rig.source._events.set_state, {"n": 0}

    def flaky(row_id: str, state: dict, **k: Any) -> Any:
        # The store fails once, on the overflow mark's own write.
        if state.get("dropped") and not fails["n"]:
            fails["n"] = 1
            raise sqlite3.OperationalError("database is locked")
        return real(row_id, state, **k)

    monkeypatch.setattr(rig.source._events, "set_state", flaky)
    rig.source._drainers[KEY] = rig.source._spawn(rig.source._drain(KEY), "events-test")
    await rig.settle()
    assert fails["n"] == 1
    texts = [e["data"]["text"] for e in rig.drain()]
    # The mark is sent, and no text twice.
    assert texts[-1].startswith("rs1 file:///a may ")
    assert sorted("|".join(t.split(" ", 3)[3] for t in texts).split("|")) == ["t0", "t1", "t2"]
    await rig.source.close()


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
    assert rig.source._events.get("rs1") is None
    assert rig.source._events.get("rs2")["health"] == HEALTH_RETRYING
    await rig.source.close()


@pytest.mark.asyncio
async def test_the_pause_notice_comes_once_when_the_uri_has_no_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.events.api import Refused

    rig = Rig(tmp_path)
    rig.holders.hold(*KEY, "rs1")
    noticed: list[str] = []
    rig.source._holder_paused = lambda event: noticed.append(event.uri)

    def refused(*_a: Any, **_k: Any) -> Any:
        raise Refused("bad_arguments", "no row for this one")

    monkeypatch.setattr(rig.source._events, "put", refused)
    rig.source.handle(update(kind="paused", reason="stopped"))
    await rig.settle()
    assert noticed == ["file:///a"]
    await rig.source.close()


@pytest.mark.asyncio
async def test_a_pause_whose_notice_fails_is_stored_once_and_not_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = Rig(tmp_path)
    rig.holders.hold(*KEY, "rs1")
    rig.source.handle(update())
    await rig.settle()
    rig.drain()
    tries = {"n": 0}

    def broken(_event: Any) -> None:
        tries["n"] += 1
        raise RuntimeError("the bell is down")

    rig.source._holder_paused = broken
    writes = _locked(rig, monkeypatch, "set_state", 0)
    rig.source.handle(update(kind="paused", reason="stopped"))
    await rig.settle()
    assert tries["n"] == 1 and writes["calls"] == 1
    assert rig.source._events.get("rs1")["health"] == HEALTH_RETRYING
    await rig.source.close()


@pytest.mark.asyncio
async def test_a_pause_reason_with_a_lone_surrogate_is_stored_once(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    rig.holders.hold(*KEY, "rs1")
    rig.source.handle(update())
    await rig.settle()
    rig.drain()
    noticed: list[str] = []
    rig.source._holder_paused = lambda event: noticed.append(event.uri)
    rig.source.handle(update(kind="paused", reason="refused \ud800 here"))
    await rig.settle()
    row = rig.source._events.get("rs1")
    assert row["health"] == HEALTH_RETRYING and row["reason"] == "refused ? here"
    assert noticed == ["file:///a"]
    await rig.source.close()


@pytest.mark.asyncio
async def test_an_error_a_retry_cannot_fix_is_given_up_and_its_text_is_not_logged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    rig = Rig(tmp_path)
    rig.holders.hold(*KEY, "rs1")
    calls = {"n": 0}

    def broken(*_a: Any, **_k: Any) -> Any:
        calls["n"] += 1
        raise ValueError("server said sk-secret-text")

    monkeypatch.setattr(rig.source._events, "set_state", broken)
    rig.source.handle(update(text="hello"))
    await rig.settle()
    # Given up after the bounded tries, never retried for as long as it is held.
    assert calls["n"] == resource_source.INTAKE_TRIES
    assert not rig.source._intake and not rig.source._drainers
    assert "sk-secret-text" not in caplog.text
    assert "ValueError" in caplog.text
    await rig.source.close()


@pytest.mark.asyncio
async def test_the_overflow_mark_never_wakes_a_replacement_subscription(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(resource_source, "INTAKE_MAX", 3)
    rig = Rig(tmp_path)
    rig.holders.hold(*KEY, "rs1")
    rig.source._drainers[KEY] = None  # type: ignore[assignment]
    for n in range(resource_source.INTAKE_MAX + 1):
        rig.source.handle(update(text=f"t{n}"))
    # Unsubscribed (its removal queued with no id) and subscribed again before the drain.
    del rig.holders.held[KEY]
    rig.source.handle(update(kind="removed"))
    rig.holders.hold(*KEY, "rs2")
    rig.source._drainers[KEY] = rig.source._spawn(rig.source._drain(KEY), "events-test")
    await rig.settle()
    assert rig.drain() == []
    assert rig.source._events.get("rs2") is None
    await rig.source.close()
