"""The inbox provider on its own: one contract over a local file and over HTTP."""

from __future__ import annotations

import contextlib
import http.client
import json
import logging
import os
import sqlite3
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from kiro_crew.portable_events import http as service
from kiro_crew.portable_events import store as store_mod
from kiro_crew.portable_events.api import Fault, Port
from kiro_crew.portable_events.http import Remote, read_tokens, serve
from kiro_crew.portable_events.store import SqliteStore
from kiro_crew.portable_events.worker import MAX_TRIES, Message, NotNow, dispatch_one
from kiro_crew.testing.wait import default_timeout

EVENT = {"id": "one", "type": "deploy.done", "data": {"text": "hello 雪"}}
TOKENS = {"a" * 40: "alice", "b" * 40: "bob"}


class Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


@contextlib.contextmanager
def running(store: SqliteStore) -> Iterator[str]:
    server = serve(0, store, TOKENS)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def store(tmp_path: Path, clock: Clock) -> SqliteStore:
    return SqliteStore(tmp_path / "inbox.db", clock=clock)


@pytest.fixture(params=["file", "http"])
def account(request: Any, store: SqliteStore) -> Iterator[Callable[[str], Port]]:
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


def test_a_repeated_send_is_one_delivery(account: Any, clock: Clock) -> None:
    alice = account("alice")
    address = alice.ensure(key="build")["address"]
    assert alice.ensure(key="build")["address"] == address
    first = alice.send(address=address, event=EVENT)
    assert alice.send(address=address, event=EVENT) == first
    assert fault(alice.send, address=address, event={**EVENT, "type": "other"}) == "conflict"
    row = alice.claim(address=address)
    assert row["delivery_id"] == first["delivery_id"]
    assert (row["event"], row["sender"], row["attempt"]) == (EVENT, "alice", 1)
    alice.ack(**held(row))
    # A repeat after the row was done is still the same delivery, and starts nothing.
    assert alice.send(address=address, event=EVENT) == first
    assert alice.claim(address=address) is None


def test_accounts_cannot_reach_each_other(account: Any) -> None:
    alice, bob = account("alice"), account("bob")
    address = alice.ensure(key="same")["address"]
    assert bob.ensure(key="same")["address"] != address
    sent = alice.send(address=address, event=EVENT)
    assert fault(bob.send, address=address, event=EVENT) == "forbidden"
    assert fault(bob.claim, address=address) == "forbidden"
    # Another account's inbox and no inbox at all give one answer.
    assert fault(bob.claim, address="0" * 48) == "forbidden"
    row = alice.claim(address=address)
    assert fault(bob.ack, **held(row)) == "stale_lease"
    assert fault(bob.release, **held(row), reason="x") == "stale_lease"
    assert fault(bob.park, **held(row), reason="x") == "stale_lease"
    alice.park(**held(row), reason="bad")
    assert fault(bob.requeue, delivery_id=sent["delivery_id"]) == "not_parked"
    assert sent["delivery_id"] not in json.dumps(bob.backlog())


def test_order_holds_behind_a_leased_row_and_a_new_claim_ends_the_old_lease(
    account: Any, clock: Clock
) -> None:
    alice = account("alice")
    address = alice.ensure(key="k")["address"]
    for name in ("one", "two"):
        alice.send(address=address, event={**EVENT, "id": name})
    lost = alice.claim(address=address, lease_seconds=60)
    assert alice.claim(address=address) is None
    clock.now += 60
    again = alice.claim(address=address, lease_seconds=60)
    assert again["delivery_id"] == lost["delivery_id"] and again["attempt"] == 1
    assert fault(alice.ack, **held(lost)) == "stale_lease"
    # Past its time, but nobody else claimed the row: the work was done, so it counts.
    clock.now += 600
    alice.ack(**held(again))
    assert alice.claim(address=address)["event"]["id"] == "two"


def test_a_clock_set_back_does_not_hold_a_row(account: Any, clock: Clock) -> None:
    alice = account("alice")
    address = alice.ensure(key="k")["address"]
    alice.send(address=address, event=EVENT)
    assert alice.claim(address=address)
    clock.now -= 86_400
    assert alice.claim(address=address) is not None


def test_only_a_failed_try_counts_and_backlog_says_why(account: Any) -> None:
    alice = account("alice")
    address = alice.ensure(key="k")["address"]
    sent = alice.send(address=address, event=EVENT)
    for _ in range(20):
        alice.release(**held(alice.claim(address=address)), reason="the session is not open")
    (box,) = alice.backlog()["inboxes"]
    assert (box["key"], box["waiting"], box["parked"]) == ("k", 1, 0)
    assert box["first"]["attempt"] == 0 and box["first"]["reason"] == "the session is not open"
    alice.release(**held(alice.claim(address=address)), reason="failed: X", failed=True)
    row = alice.claim(address=address)
    assert row["attempt"] == 2
    alice.park(**held(row), reason="failed: X")
    assert alice.claim(address=address) is None
    (box,) = alice.backlog()["inboxes"]
    assert (box["waiting"], box["parked"], box["first"]) == (0, 1, None)
    assert box["parked_rows"][0]["id"] == sent["delivery_id"]
    alice.requeue(delivery_id=sent["delivery_id"])
    row = alice.claim(address=address)
    assert (row["event"], row["attempt"]) == (EVENT, 1)


@pytest.mark.parametrize(
    "event, code",
    [
        ({**EVENT, "id": " "}, "invalid"),
        ({**EVENT, "id": "a\0b"}, "invalid"),
        ({**EVENT, "extra": 1}, "invalid"),
        ({**EVENT, "data": []}, "invalid"),
        ({**EVENT, "data": {"n": float("nan")}}, "invalid"),
        ({**EVENT, "data": {1: "a"}}, "invalid"),
        ({**EVENT, "data": {"text": "\ud83d"}}, "invalid"),
        ({**EVENT, "data": {"text": "x" * 40_000}}, "too_large"),
    ],
)
def test_an_event_no_receiver_could_take_is_refused_at_send(
    account: Any, event: Any, code: str
) -> None:
    alice = account("alice")
    address = alice.ensure(key="k")["address"]
    assert fault(alice.send, address=address, event=event) == code
    assert alice.claim(address=address) is None


def test_finished_rows_go_after_the_keep_time(store: SqliteStore, clock: Clock) -> None:
    alice = store.for_account("alice")
    address = alice.ensure(key="k")["address"]
    alice.send(address=address, event=EVENT)
    alice.ack(**held(alice.claim(address=address)))
    alice.send(address=address, event={**EVENT, "id": "waits"})
    with store.transaction() as db:
        assert (
            db.execute("SELECT payload FROM delivery WHERE done IS NOT NULL").fetchone()[0] is None
        )
    clock.now += store_mod._KEEP_DONE_SECS + 1
    alice.send(address=address, event={**EVENT, "id": "new"})
    with store.transaction() as db:
        left = [row[0] for row in db.execute("SELECT dedupe FROM delivery ORDER BY seq")]
    assert left == ["waits", "new"]


def test_this_build_works_on_a_later_minor_and_back(tmp_path: Path) -> None:
    """A PR 1 build after an upgrade and a rollback: the 101 file has more in it."""
    path = tmp_path / "inbox.db"
    alice = SqliteStore(path).for_account("alice")
    address = alice.ensure(key="k")["address"]
    old = alice.send(address=address, event=EVENT)
    with contextlib.closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE timer(id TEXT PRIMARY KEY, due INTEGER)")
        db.execute("INSERT INTO timer VALUES('t', 5)")
        db.execute("ALTER TABLE inbox ADD COLUMN metadata TEXT")
        db.execute("ALTER TABLE delivery ADD COLUMN source TEXT")
        db.execute("PRAGMA user_version=101")
    # A store opened before the upgrade, and one opened after it.
    for port in (alice, SqliteStore(path).for_account("alice")):
        address_2 = port.ensure(key="k")["address"]
        assert address_2 == address and port.send(address=address, event=EVENT) == old
    alice.send(address=address, event={**EVENT, "id": "two"})
    for name in ("one", "two"):
        row = alice.claim(address=address)
        assert row["event"]["id"] == name
        alice.ack(**held(row))
    alice.ensure(key="another")
    with contextlib.closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT * FROM timer").fetchall() == [("t", 5)]
        assert db.execute("PRAGMA user_version").fetchone() == (101,)


@pytest.mark.parametrize(
    "change", ["PRAGMA user_version=200", "PRAGMA user_version=1", "PRAGMA application_id=7"]
)
def test_another_major_or_another_program_is_left_alone(tmp_path: Path, change: str) -> None:
    path = tmp_path / "inbox.db"
    alice = SqliteStore(path).for_account("alice")
    with contextlib.closing(sqlite3.connect(path)) as db, db:
        db.execute(change)
    before = path.read_bytes()
    assert fault(alice.ensure, key="k") == "incompatible_database"
    assert fault(SqliteStore, path=path) == "incompatible_database"
    assert path.read_bytes() == before


def test_a_file_that_is_no_database_is_left_alone(tmp_path: Path) -> None:
    path = tmp_path / "notes.txt"
    path.write_bytes(b"my notes " * 200)
    assert fault(SqliteStore, path=path) == "incompatible_database"
    assert path.read_bytes() == b"my notes " * 200


def test_the_store_makes_its_own_folder_only_and_owner_only(tmp_path: Path) -> None:
    SqliteStore(tmp_path / "new" / "inbox.db")
    if os.name == "posix":
        assert (tmp_path / "new").stat().st_mode & 0o777 == 0o700
        assert (tmp_path / "new" / "inbox.db").stat().st_mode & 0o777 == 0o600
    with pytest.raises(FileNotFoundError):
        SqliteStore(tmp_path / "missing" / "deeper" / "inbox.db")


def test_a_file_that_went_away_does_not_come_back_empty(store: SqliteStore) -> None:
    alice = store.for_account("alice")
    store.path.unlink()
    with pytest.raises(sqlite3.OperationalError):
        alice.ensure(key="k")
    assert not store.path.exists()


def test_first_start_from_many_threads_makes_one_store(tmp_path: Path) -> None:
    ready = threading.Barrier(8)

    def start(_: int) -> str:
        ready.wait(timeout=default_timeout())
        return SqliteStore(tmp_path / "inbox.db").for_account("alice").ensure(key="k")["address"]

    with ThreadPoolExecutor(8) as pool:
        assert len(set(pool.map(start, range(8)))) == 1


def test_a_store_takes_turns_between_threads(store: SqliteStore, monkeypatch: Any) -> None:
    """Two threads never poll SQLite's own lock, which starved one until its timeout."""
    inside = 0
    most = 0
    real = store._connect

    def connect(*args: Any) -> sqlite3.Connection:
        nonlocal inside, most
        inside += 1
        most = max(most, inside)
        return real(*args)

    alice = store.for_account("alice")
    monkeypatch.setattr(store, "_connect", connect)
    real_check = store_mod._check_version

    def check(db: sqlite3.Connection) -> None:
        nonlocal inside
        real_check(db)
        inside -= 1

    monkeypatch.setattr(store_mod, "_check_version", check)
    with ThreadPoolExecutor(16) as pool:
        list(pool.map(lambda n: alice.ensure(key=str(n)), range(64)))
    assert most == 1 and len(alice.backlog()["inboxes"]) == 64


def test_a_process_killed_inside_an_ack_keeps_the_row(tmp_path: Path) -> None:
    path = tmp_path / "inbox.db"
    code = """
import os, sys
from pathlib import Path
from kiro_crew.portable_events.store import SqliteStore
store = SqliteStore(Path(sys.argv[1]), clock=lambda: 10)
port = store.for_account("alice")
address = port.ensure(key="k")["address"]
port.send(address=address, event={"id": "one", "type": "t", "data": {}})
row = port.claim(address=address)
with store.transaction() as db:
    db.execute("UPDATE delivery SET done=1, payload=NULL")
    os._exit(17)
"""
    run = subprocess.run(
        [sys.executable, "-c", code, str(path)], timeout=default_timeout(), cwd=tmp_path
    )
    assert run.returncode == 17
    alice = SqliteStore(path, clock=lambda: 100).for_account("alice")
    row = alice.claim(address=alice.ensure(key="k")["address"])
    assert row is not None and row["event"]["id"] == "one"


# -- the HTTP service --------------------------------------------------------


def _post(url: str, path: str, body: bytes, headers: dict[str, str]) -> tuple[int, Any]:
    conn = http.client.HTTPConnection(url.removeprefix("http://"), timeout=default_timeout())
    try:
        conn.request("POST", path, body, headers)
        answer = conn.getresponse()
        return answer.status, json.loads(answer.read())
    finally:
        conn.close()


def test_the_service_takes_only_contract_calls_from_known_tokens(store: SqliteStore) -> None:
    ok = {"Authorization": "Bearer " + "a" * 40, "Content-Type": "application/json"}
    with running(store) as url:
        assert _post(url, "/v1/ensure", b'{"key":"k"}', ok)[0] == 200
        for path, body, headers, status in (
            ("/v1/ensure", b'{"key":"k"}', {**ok, "Authorization": "Bearer nope"}, 401),
            ("/v1/ensure", b'{"key":"k"}', {"Content-Type": "application/json"}, 401),
            ("/v1/for_account", b'{"account":"bob"}', ok, 404),
            ("/v1/_settle", b"{}", ok, 404),
            ("/v1/ensure", b'{"key":"k","account":"bob"}', ok, 400),
            ("/v1/ensure", b'{"key":"k","key":"j"}', ok, 400),
            ("/v1/ensure", b'["k"]', ok, 400),
            ("/v1/ensure", b"{", ok, 400),
            ("/v1/ensure", b'{"key":"k"}', {**ok, "Content-Type": "text/plain"}, 400),
        ):
            assert _post(url, path, body, headers)[0] == status, (path, body)
        assert [b["key"] for b in store.for_account("alice").backlog()["inboxes"]] == ["k"]


def test_a_server_fault_is_logged_without_the_body(
    store: SqliteStore, caplog: pytest.LogCaptureFixture
) -> None:
    with running(store) as url, caplog.at_level(logging.ERROR):
        alice = Remote(url, "a" * 40)
        address = alice.ensure(key="k")["address"]
        store.path.unlink()
        secret = {**EVENT, "data": {"text": "private words"}}
        assert fault(alice.send, address=address, event=secret) == "unavailable"
    assert "send failed: OperationalError" in caplog.text
    assert "private words" not in caplog.text and "a" * 40 not in caplog.text


def test_a_lost_answer_reads_as_unavailable_and_the_repeat_is_the_same(
    store: SqliteStore, monkeypatch: Any
) -> None:
    with running(store) as url:
        alice = Remote(url, "a" * 40)
        address = alice.ensure(key="k")["address"]
        with monkeypatch.context() as patch:

            def cut(self: Any) -> Any:
                raise ConnectionResetError

            patch.setattr(http.client.HTTPConnection, "getresponse", cut)
            assert fault(alice.send, address=address, event=EVENT) == "unavailable"
        alice.send(address=address, event=EVENT)
        assert alice.backlog()["inboxes"][0]["waiting"] == 1


@pytest.mark.parametrize(
    "url", ["http://example.com", "https://u@example.com", "ftp://127.0.0.1", "https://e.com?q=1"]
)
def test_the_client_sends_a_token_only_over_https_or_loopback(url: str) -> None:
    with pytest.raises(ValueError):
        Remote(url, "a" * 40)


@pytest.mark.parametrize(
    "text",
    [
        "{}",
        "[]",
        '{"short":"alice"}',
        '{"%s":1}' % ("a" * 40),
        '{"%s":"a","%s":"b"}' % (("a" * 40,) * 2),
    ],
)
def test_a_bad_tokens_file_is_refused(tmp_path: Path, text: str) -> None:
    path = tmp_path / "tokens.json"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError):
        read_tokens(path)


def test_the_shell_command_sends_and_inspects(tmp_path: Path) -> None:
    def run(*args: str, stdin: str = "") -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "kiro_crew.portable_events", *args],
            input=stdin,
            capture_output=True,
            encoding="utf-8",
            timeout=default_timeout(),
            cwd=tmp_path,
        )

    local = ("--db", str(tmp_path / "inbox.db"), "--account", "alice")
    address = json.loads(run(*local, "create", "build").stdout)["address"]
    sent = json.loads(run(*local, "send", address, stdin=json.dumps(EVENT)).stdout)
    box = json.loads(run(*local, "backlog").stdout)["inboxes"][0]
    assert box["waiting"] == 1 and box["first"]["id"] == sent["delivery_id"]
    refused = run(*local, "send", "elsewhere", stdin=json.dumps(EVENT))
    assert (refused.returncode, refused.stderr) == (1, "forbidden\n")


def test_the_service_starts_without_the_gateway(tmp_path: Path) -> None:
    code = (
        "import sys, kiro_crew.portable_events.http, kiro_crew.portable_events.worker;"
        "print([m for m in sys.modules if m.startswith('kiro_crew.')"
        " and not m.startswith('kiro_crew.portable_events')])"
    )
    run = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        encoding="utf-8",
        timeout=default_timeout(),
        cwd=tmp_path,
    )
    assert run.stdout.strip() == "[]", run.stderr
    assert service._Server.request_queue_size >= 64


# -- the dispatcher ----------------------------------------------------------


@pytest.mark.asyncio
async def test_a_lost_claim_does_not_count_towards_parking(account: Any, clock: Clock) -> None:
    alice = account("alice")
    address = alice.ensure(key="k")["address"]
    alice.send(address=address, event=EVENT)
    for _ in range(MAX_TRIES * 2):
        assert alice.claim(address=address)
        clock.now += 61

    async def receive(message: Message) -> NotNow | None:
        raise ValueError

    assert await dispatch_one(alice, address, receive) is False
    assert alice.backlog()["inboxes"][0]["parked"] == 0


@pytest.mark.asyncio
async def test_a_row_that_keeps_failing_is_parked_and_the_next_one_moves(
    account: Any, caplog: pytest.LogCaptureFixture
) -> None:
    alice = account("alice")
    address = alice.ensure(key="k")["address"]
    for name in ("bad", "good"):
        alice.send(address=address, event={**EVENT, "id": name})
    seen = []

    async def receive(message: Message) -> NotNow | None:
        seen.append(message.event["id"])
        if len(seen) <= 10:
            return NotNow("busy")
        if message.event["id"] == "bad":
            raise ValueError("cannot be framed")
        return None

    with caplog.at_level(logging.ERROR):
        while await dispatch_one(alice, address, receive) is not None:
            pass
    assert seen == ["bad"] * (10 + MAX_TRIES) + ["good"]
    (box,) = alice.backlog()["inboxes"]
    assert (box["waiting"], box["parked"]) == (0, 1)
    assert box["parked_rows"][0]["reason"] == "failed: ValueError"
    assert box["parked_rows"][0]["attempt"] == MAX_TRIES
    assert "parked delivery" in caplog.text
