"""The inbox provider under test: a store on the test's own clock, over a file and over HTTP."""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from kiro_crew.portable_events import store as store_mod
from kiro_crew.portable_events.api import Fault, Port
from kiro_crew.portable_events.http import Remote, serve
from kiro_crew.portable_events.store import SqliteStore

EVENT = {"id": "one", "type": "deploy.done", "data": {"text": "hello 雪"}}
TOKENS = {"a" * 40: "alice", "b" * 40: "bob"}


class Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


@contextlib.contextmanager
def serving(store: SqliteStore) -> Iterator[Any]:
    server = serve(0, store, TOKENS)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


@contextlib.contextmanager
def running(store: SqliteStore) -> Iterator[str]:
    with serving(store) as server:
        yield f"http://127.0.0.1:{server.server_port}"


@pytest.fixture(name="clock")
def clock_fixture() -> Clock:
    return Clock()


@pytest.fixture(name="store")
def store_fixture(tmp_path: Path, clock: Clock) -> SqliteStore:
    return SqliteStore(tmp_path / "inbox.db", clock=clock)


@pytest.fixture(name="account", params=["file", "http"])
def account_fixture(request: Any, store: SqliteStore) -> Iterator[Callable[[str], Port]]:
    """``account(name)`` is that account's provider, over each transport."""
    if request.param == "file":
        yield store.for_account
        return
    with running(store) as url:
        by_name = {name: token for token, name in TOKENS.items()}
        yield lambda name: Remote(url, by_name[name])


def fault(call: Callable[..., Any], **args: Any) -> str:
    with pytest.raises(Fault) as caught:
        call(**args)
    return caught.value.code


def held(row: dict) -> dict:
    return {"delivery_id": row["delivery_id"], "lease": row["lease"]}


def unread(store: SqliteStore, name: str) -> tuple[int, int, int]:
    """The account's counter, what its rows come to, and how many finished rows it has."""
    with store.transaction() as db:
        kept = db.execute("SELECT unread, finished FROM account WHERE name=?", (name,)).fetchone()
        rows = db.execute("SELECT payload, done FROM delivery WHERE sender=?", (name,)).fetchall()
    bodies = [row["payload"] for row in rows if row["done"] is None]
    size = sum(len(body.encode()) + store_mod._ROW_BYTES for body in bodies)
    assert kept["finished"] == len(rows) - len(bodies)
    return kept["unread"], size, kept["finished"]
