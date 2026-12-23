"""What keeps one Kiro Crew Server fast at thousands of members and runners.

Each test pins one property load testing measured as a bottleneck: store calls run inline, hot lookups use an index and
never a scan, repeated writes are coalesced, upkeep works in bounded batches,
checkpoints leave the event loop, the collector is tuned while serving, and the
leader lease admits one process at a time. No test here measures
time.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import pytest

from kiro_crew.kirocrew_server import server as server_module
from kiro_crew.kirocrew_server import store as store_module
from kiro_crew.kirocrew_server.store import Member, Store


class Clock:
    def __init__(self, now: float = 1_800_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


@pytest.fixture()
def clock() -> Clock:
    return Clock()


@pytest.fixture()
def store(tmp_path: Path, clock: Clock):
    store = Store(tmp_path / "state.db", clock=clock)
    yield store
    store.close()


def _member(store: Store, name: str, groups: tuple[str, ...] = ()) -> Member:
    return store.upsert_member(
        provider="okta",
        issuer="https://example.okta.com",
        subject=name,
        email=f"{name}@example.com",
        name=name.title(),
        groups=groups,
        make_admin=False,
    )


def _plan(store: Store, sql: str, args: tuple[Any, ...]) -> str:
    rows = store._all("EXPLAIN QUERY PLAN " + sql, args)
    return " | ".join(str(r["detail"]) for r in rows)


# -- the store runs inline ---------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_store_call_runs_on_the_event_loops_own_thread(store: Store) -> None:
    here = threading.get_ident()
    assert await store.call(threading.get_ident) == here


# -- hot lookups ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("sql", "args"),
    [
        ("SELECT * FROM runner_work WHERE lease_id = ? ORDER BY id DESC LIMIT 20", ("c",)),
        ("DELETE FROM web_sessions WHERE member_id = ?", ("m",)),
        ("SELECT * FROM audit WHERE target = ? ORDER BY id DESC LIMIT 100", ("c",)),
    ],
)
def test_a_lookup_by_lease_member_or_target_uses_an_index(
    store: Store, sql: str, args: tuple[str, ...]
) -> None:
    plan = _plan(store, sql, args)
    assert "USING" in plan and "SCAN" not in plan, plan


def test_an_api_token_records_its_use_at_most_once_a_minute(store: Store, clock: Clock) -> None:
    ada = _member(store, "ada")
    token, secret = store.create_api_token(ada.id, "script")
    changes = store._db.total_changes
    assert store.member_for_api_token(secret) is not None
    assert store._db.total_changes == changes + 1
    first = store.api_tokens(ada.id)[0].last_used_at
    clock.now += store_module.TOKEN_USE_RECORD_SECONDS - 1
    assert store.member_for_api_token(secret) is not None
    assert store._db.total_changes == changes + 1
    assert store.api_tokens(ada.id)[0].last_used_at == first
    clock.now += 1
    assert store.member_for_api_token(secret) is not None
    assert store.api_tokens(ada.id)[0].last_used_at == clock.now


# -- upkeep -------------------------------------------------------------------------------


def test_prune_deletes_in_bounded_batches_until_done(store: Store, clock: Clock) -> None:
    ada = _member(store, "ada")
    for _ in range(5):
        store.create_web_session(ada.id, 10)
    keep, _ = store.create_web_session(ada.id, 3600)
    clock.now += 60
    assert store.prune(batch=2) is True
    assert store.prune(batch=2) is True
    assert store.prune(batch=2) is False
    assert store.web_session(keep) is not None
    assert store._one("SELECT COUNT(*) AS n FROM web_sessions")["n"] == 1  # type: ignore[index]


def test_the_checkpointer_takes_checkpoints_off_the_stores_connection(store: Store) -> None:
    store.start_checkpointer(interval=3600)
    checkpointer = store._checkpointer
    assert checkpointer is not None
    assert store._one("PRAGMA wal_autocheckpoint")[0] == 0  # type: ignore[index]
    _member(store, "ada")
    store.stop_checkpointer()
    # Stopping takes a last checkpoint, which folds every frame of the WAL in.
    busy, frames, done = checkpointer.last
    assert checkpointer.passes == 1 and busy == 0 and frames > 0 and done == frames
    autocheckpoint = store._one("PRAGMA wal_autocheckpoint")[0]  # type: ignore[index]
    assert autocheckpoint == store_module.WAL_AUTOCHECKPOINT_PAGES


# -- the leader lease --------------------------------------------------------------------


def test_one_holder_has_the_leader_lease_until_it_lapses_or_is_released(
    store: Store, clock: Clock
) -> None:
    assert store.hold_leader("loop", "a", 90)
    assert store.hold_leader("loop", "a", 90)
    assert not store.hold_leader("loop", "b", 90)
    clock.now += 91
    assert store.hold_leader("loop", "b", 90)
    assert not store.hold_leader("loop", "a", 90)
    store.release_leader("loop", "b")
    assert store.hold_leader("loop", "a", 90)


def test_a_leader_lease_taken_late_tells_how_long_nobody_held_it(
    store: Store, clock: Clock
) -> None:
    lapses: list[float] = []

    def hold(holder: str) -> bool:
        return store.hold_leader("loop", holder, 90, on_lapse=lambda _db, s: lapses.append(s))

    assert hold("a") and lapses == []  # never held before
    clock.now += 60
    assert hold("a") and lapses == []
    clock.now += 100
    assert hold("a") and lapses == [10]  # its own lapse counts: the computer slept
    clock.now += 5
    store.release_leader("loop", "a")
    clock.now += 40
    assert hold("b") and lapses == [10, 40]
    # Letting go of a lease another holds changes nothing.
    store.release_leader("loop", "a")
    assert not hold("a") and lapses == [10, 40]


def test_serving_freezes_the_start_heap_and_raises_the_young_threshold(monkeypatch) -> None:
    calls: list[Any] = []
    monkeypatch.setattr(server_module.gc, "collect", lambda: calls.append("collect"))
    monkeypatch.setattr(server_module.gc, "freeze", lambda: calls.append("freeze"))
    monkeypatch.setattr(server_module.gc, "set_threshold", lambda *t: calls.append(t))
    server_module.tune_gc()
    assert calls == ["collect", "freeze", server_module.GC_THRESHOLDS]
    assert server_module.GC_THRESHOLDS[0] > 700  # the interpreter's default


def test_serve_tunes_the_collector_before_it_listens(monkeypatch, tmp_path) -> None:
    order: list[str] = []
    monkeypatch.setattr(server_module, "build_context", lambda config: _FakeCtx())
    monkeypatch.setattr(server_module, "build_app", lambda ctx: object())
    monkeypatch.setattr(server_module.setup, "announce", lambda ctx: None)
    monkeypatch.setattr(server_module, "tls_context", lambda config: None)
    monkeypatch.setattr(server_module, "tune_gc", lambda: order.append("tune"))
    monkeypatch.setattr(server_module.web, "run_app", lambda *a, **k: order.append("listen"))
    server_module.serve(_FakeConfig())  # type: ignore[arg-type]
    assert order == ["tune", "listen"]


class _FakeStore:
    def close(self) -> None:
        pass


class _FakeCtx:
    store = _FakeStore()


class _FakeConfig:
    listen_host = "127.0.0.1"
    listen_port = 0
    public_url = "http://localhost"
