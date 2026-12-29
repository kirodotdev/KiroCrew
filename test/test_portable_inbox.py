"""The inbox provider on its own: one contract over a local file and over HTTP."""

from __future__ import annotations

import contextlib
import http.client
import io
import json
import logging
import os
import socket
import sqlite3
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.portable_events import http as service
from kiro_crew.portable_events import store as store_mod
from kiro_crew.portable_events.api import Fault, Port
from kiro_crew.portable_events.http import Remote, read_tokens, serve
from kiro_crew.portable_events.store import SqliteStore
from kiro_crew.portable_events.worker import MAX_TRIES, Message, NotNow, dispatch_one
from kiro_crew.testing.wait import default_timeout, wait_until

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


@pytest.mark.parametrize("data", [EVENT["data"], {"text": "other"}])
def test_an_id_is_new_again_after_the_keep_time(
    store: SqliteStore, clock: Clock, data: dict
) -> None:
    """Also when nothing else was finished in between, which is what clears old rows."""
    alice = store.for_account("alice")
    address = alice.ensure(key="k")["address"]
    old = alice.send(address=address, event=EVENT)
    alice.ack(**held(alice.claim(address=address)))
    clock.now += store_mod._KEEP_DONE_SECS
    assert alice.send(address=address, event=EVENT) == old
    clock.now += 1
    assert alice.send(address=address, event={**EVENT, "data": data}) != old
    row = alice.claim(address=address)
    assert row is not None and row["event"]["data"] == data
    used, size, finished = unread(store, "alice")
    assert (used, finished) == (size, 0)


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


def test_a_start_waits_for_a_file_another_start_is_still_writing(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """The file is all zeros while a writer holds SQLite's lock, as it can be mid-commit."""
    path = tmp_path / "inbox.db"
    SqliteStore(path)
    whole = path.read_bytes()
    writer = sqlite3.connect(path, isolation_level=None)
    writer.execute("BEGIN EXCLUSIVE")
    path.write_bytes(bytes(len(whole)))
    real = sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: real(*a, **{**k, "timeout": 0.1}))
    try:
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            SqliteStore(path)
    finally:
        path.write_bytes(whole)
        writer.rollback()
        writer.close()
    assert SqliteStore(path).for_account("alice").ensure(key="k")["address"]


def test_the_service_says_the_database_is_locked_when_a_start_waits_too_long(
    tmp_path: Path, monkeypatch: Any, capsys: Any
) -> None:
    path = tmp_path / "inbox.db"
    SqliteStore(path)
    writer = sqlite3.connect(path, isolation_level=None)
    writer.execute("BEGIN EXCLUSIVE")
    real = sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: real(*a, **{**k, "timeout": 0.1}))
    argv = ["service", "--db", str(path), "--tokens", str(tmp_path / "tokens.json")]
    monkeypatch.setattr(sys, "argv", argv)
    try:
        with pytest.raises(SystemExit) as stopped:
            service.main()
    finally:
        writer.rollback()
        writer.close()
    assert stopped.value.code == 2
    assert "the database is locked or unreadable (OperationalError)" in capsys.readouterr().err


@pytest.mark.xdist_group("portable_inbox_child")
def test_a_start_after_a_writer_died_mid_write_rolls_its_journal_back(tmp_path: Path) -> None:
    path = tmp_path / "inbox.db"
    SqliteStore(path).for_account("alice").ensure(key="kept")
    # A child writes past its page cache, so the file changes before the commit, then dies.
    die = (
        "import os, sqlite3, sys\n"
        "db = sqlite3.connect(sys.argv[1], isolation_level=None)\n"
        "db.execute('PRAGMA cache_size=1')\n"
        "db.execute('BEGIN IMMEDIATE')\n"
        "for n in range(300):\n"
        "    db.execute('INSERT INTO account(name) VALUES(?)', (str(n) * 400,))\n"
        "os._exit(0)\n"
    )
    argv = [sys.executable, "-c", die, str(path)]
    subprocess.run(argv, check=True, cwd=tmp_path, timeout=default_timeout())  # noqa: S603
    assert (tmp_path / "inbox.db-journal").stat().st_size
    alice = SqliteStore(path).for_account("alice")
    assert alice.ensure(key="kept") == alice.ensure(key="kept")
    with contextlib.closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT count(*) FROM account").fetchone() == (1,)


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


@pytest.mark.xdist_group("portable_inbox_child")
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


@pytest.fixture
def shell(tmp_path: Path, monkeypatch: Any) -> Callable[..., Any]:
    """``shell(*args, stdin=)`` runs the command here, on a console that is cp1252."""
    from kiro_crew.portable_events.__main__ import main

    def run(*args: str, stdin: bytes = b"") -> Any:
        local = ["--db", str(tmp_path / "inbox.db"), "--account", "alice"]
        out = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
        with monkeypatch.context() as patch:
            patch.setattr(sys, "argv", ["portable_events", *local, *args])
            patch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(stdin), encoding="cp1252"))
            patch.setattr(sys, "stdout", out)
            main()
        out.flush()
        return json.loads(out.buffer.getvalue())

    return run


def test_the_shell_command_sends_and_inspects(shell: Any, capsys: Any) -> None:
    address = shell("create", "build")["address"]
    sent = shell("send", address, stdin=json.dumps(EVENT).encode())
    box = shell("backlog")["inboxes"][0]
    assert box["waiting"] == 1 and box["first"]["id"] == sent["delivery_id"]
    with pytest.raises(SystemExit) as refused:
        shell("send", "elsewhere", stdin=json.dumps(EVENT).encode())
    assert (refused.value.code, capsys.readouterr().err) == (1, "forbidden\n")


def test_the_shell_command_works_on_any_code_page(shell: Any, tmp_path: Path) -> None:
    alice = SqliteStore(tmp_path / "inbox.db").for_account("alice")
    made = shell("create", "雪")
    assert made == alice.ensure(key="雪")
    shell("send", made["address"], stdin=json.dumps(EVENT, ensure_ascii=False).encode())
    row = alice.claim(address=made["address"])
    assert row is not None and row["event"] == EVENT


def unread(store: SqliteStore, name: str) -> tuple[int, int, int]:
    """The account's counter, what its rows come to, and how many finished rows it has."""
    with store.transaction() as db:
        kept = db.execute("SELECT unread, finished FROM account WHERE name=?", (name,)).fetchone()
        rows = db.execute("SELECT payload, done FROM delivery WHERE sender=?", (name,)).fetchall()
    bodies = [row["payload"] for row in rows if row["done"] is None]
    size = sum(len(body.encode()) + store_mod._ROW_BYTES for body in bodies)
    assert kept["finished"] == len(rows) - len(bodies)
    return kept["unread"], size, kept["finished"]


def test_a_full_account_refuses_only_new_messages(
    account: Any, store: SqliteStore, monkeypatch: Any
) -> None:
    alice, bob = account("alice"), account("bob")
    stuck, other = (alice.ensure(key=key)["address"] for key in ("stuck", "other"))

    def event(name: str) -> dict:
        return {**EVENT, "id": name}

    first = alice.send(address=stuck, event=event("1"))
    room = unread(store, "alice")[0]
    monkeypatch.setattr(store_mod, "UNREAD_MAX_BYTES", 2 * room)
    alice.send(address=stuck, event=event("2"))
    for address in (stuck, other):
        assert fault(alice.send, address=address, event=event("3")) == "full"
    assert alice.send(address=stuck, event=event("1")) == first
    bob.send(address=bob.ensure(key="k")["address"], event=event("3"))
    page = alice.backlog()
    assert (page["used_bytes"], page["limit_bytes"]) == (2 * room, 2 * room)
    # A parked row keeps its body, so it still counts. A finished one does not.
    alice.park(**held(alice.claim(address=stuck)), reason="bad")
    assert fault(alice.send, address=other, event=event("3")) == "full"
    alice.requeue(delivery_id=first["delivery_id"])
    row = alice.claim(address=stuck)
    alice.ack(**held(row))
    assert fault(alice.ack, **held(row)) == "stale_lease"
    alice.send(address=other, event=event("3"))
    assert fault(alice.send, address=other, event=event("4")) == "full"
    assert unread(store, "alice") == (2 * room, 2 * room, 1)


def test_an_account_has_a_limit_of_inboxes(account: Any, monkeypatch: Any) -> None:
    monkeypatch.setattr(store_mod, "INBOXES_MAX", 1)
    alice = account("alice")
    made = alice.ensure(key="one")
    assert fault(alice.ensure, key="two") == "full"
    assert alice.ensure(key="one") == made
    account("bob").ensure(key="two")


def test_only_the_last_finished_rows_are_kept(
    store: SqliteStore, clock: Clock, monkeypatch: Any
) -> None:
    monkeypatch.setattr(store_mod, "FINISHED_MAX", 2)
    alice, bob = store.for_account("alice"), store.for_account("bob")
    for port in (alice, bob):
        address = port.ensure(key="k")["address"]
        for n in range(4 if port is alice else 1):
            clock.now += 1
            port.send(address=address, event={**EVENT, "id": str(n)})
            port.ack(**held(port.claim(address=address)))
    with store.transaction() as db:
        left = db.execute("SELECT sender, dedupe FROM delivery ORDER BY seq").fetchall()
    assert [tuple(row) for row in left] == [("alice", "2"), ("alice", "3"), ("bob", "0")]
    assert unread(store, "alice") == (0, 0, 2)


def test_a_clock_set_back_does_not_forget_the_newest_row(
    store: SqliteStore, clock: Clock, monkeypatch: Any
) -> None:
    monkeypatch.setattr(store_mod, "FINISHED_MAX", 2)
    alice = store.for_account("alice")
    address = alice.ensure(key="k")["address"]
    for n, step in enumerate((0, 1, -5000, 0)):
        clock.now += step
        event = {**EVENT, "id": str(n)}
        sent = alice.send(address=address, event=event)
        alice.ack(**held(alice.claim(address=address)))
        assert alice.send(address=address, event=event) == sent
    assert unread(store, "alice") == (0, 0, 2)


def everything(port: Port, **args: Any) -> tuple[list[dict], dict[str, list[str]]]:
    """All pages of a backlog, and the parked ids of each inbox in the order shown."""
    pages, parked, after = [], {}, None
    while True:
        page = port.backlog(**args, after=after)
        pages.append(page)
        for box in page["inboxes"]:
            parked.setdefault(box["key"], []).extend(row["id"] for row in box["parked_rows"])
        after = page["next"]
        if after is None:
            return pages, parked


@pytest.mark.parametrize("size", [2, 3, 4, 5, 100])
def test_every_page_size_shows_each_inbox_and_parked_row_once(
    store: SqliteStore, monkeypatch: Any, size: int
) -> None:
    monkeypatch.setattr(store_mod, "_PAGE_ROWS", size)
    alice = store.for_account("alice")
    want: dict[str, list[str]] = {}
    for key, count in {"a": 0, "b": 5, "c": 1, "d": 0, "e": 3}.items():
        address = alice.ensure(key=key)["address"]
        want[key] = []
        for n in range(count):
            alice.send(address=address, event={**EVENT, "id": f"{key}{n}"})
            row = alice.claim(address=address)
            alice.park(**held(row), reason="bad")
            want[key].append(row["delivery_id"])
    pages, parked = everything(alice)
    assert parked == want
    assert all(len(page["inboxes"]) <= size for page in pages)
    only_b = alice.ensure(key="b")["address"]
    assert everything(alice, address=only_b)[1] == {"b": want["b"]}


def test_a_backlog_takes_only_its_own_address_and_a_real_cursor(account: Any) -> None:
    alice, bob = account("alice"), account("bob")
    theirs = bob.ensure(key="k")["address"]
    assert fault(alice.backlog, address=theirs) == "forbidden"
    for bad in ("", "x", theirs, f"{theirs}:-1", f"{theirs}:" + "9" * 30, 5):
        assert fault(alice.backlog, after=bad) == "invalid"
    # Another account's cursor shows nothing of that account.
    assert alice.backlog(after=f"{theirs}:0")["inboxes"] == []


def test_the_largest_backlog_is_read_in_small_answers(tmp_path: Path) -> None:
    # A control character is the longest in JSON: six bytes for one.
    name = "x" + "\x01" * 511
    store = SqliteStore(tmp_path / "inbox.db")
    alice = store.for_account(name)
    alice.ensure(key="first")
    boxes, rows = 1000, 2000
    with store.transaction() as db:
        for n in range(1, boxes):
            db.execute(
                "INSERT INTO inbox VALUES(?,?,?)", (f"{n:048x}", name, f"{n:04}" + "\x01" * 508)
            )
        db.executemany(
            """INSERT INTO delivery(id, address, sender, dedupe, digest, created, reason, parked)
               VALUES(?,?,?,?,'',1e9/3,?,1)""",
            [(f"{n:048x}", f"{7:048x}", name, str(n), "\x01" * 200) for n in range(rows)],
        )
    pages, parked = everything(alice)
    assert len(parked) == boxes
    assert sorted(len(ids) for ids in parked.values())[-2:] == [0, rows]
    largest = max(len(service._encode({"result": page})) for page in pages)
    assert largest < service._MAX_OUT // 4


def test_the_shell_command_reads_every_page(shell: Any, tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.setattr(store_mod, "_PAGE_ROWS", 2)
    alice = SqliteStore(tmp_path / "inbox.db").for_account("alice")
    ids = []
    for key in ("b", "a"):
        address = alice.ensure(key=key)["address"]
        for n in range(5):
            alice.send(address=address, event={**EVENT, "id": str(n)})
            row = alice.claim(address=address)
            alice.park(**held(row), reason="bad")
            ids.append(row["delivery_id"])

    boxes = shell("backlog")["inboxes"]
    assert [box["key"] for box in boxes] == ["a", "b"]
    assert [[row["id"] for row in box["parked_rows"]] for box in boxes] == [ids[5:], ids[:5]]
    assert [box["key"] for box in shell("backlog", address)["inboxes"]] == ["a"]


def test_a_row_from_a_service_has_the_limits_of_a_local_one(monkeypatch: Any) -> None:
    good = {"delivery_id": "d", "lease": "l", "sender": "s", "event": EVENT, "attempt": 1}
    port = Remote("http://127.0.0.1:1", "a" * 40)
    answer: Any = good
    monkeypatch.setattr(port, "_call", lambda name, **args: answer)
    assert port.claim(address="x") == good
    for change in (
        {"delivery_id": "d" * 600},
        {"sender": "s" * 600},
        {"lease": None},
        {"attempt": "1"},
        {"event": {**EVENT, "type": "t" * 600}},
        {"event": {**EVENT, "data": {"text": "x" * 40_000}}},
    ):
        answer = {**good, **change}
        assert fault(port.claim, address="x") == "unavailable"
    answer = []
    assert fault(port.claim, address="x") == "unavailable"


@pytest.mark.parametrize("cursor", ["b" * 48 + ":5", "b" * 48 + ":4", "a" * 48 + ":9", "x", 5])
def test_a_service_whose_pages_go_nowhere_is_refused(monkeypatch: Any, cursor: Any) -> None:
    port = Remote("http://127.0.0.1:1", "a" * 40)
    monkeypatch.setattr(port, "_call", lambda name, **args: {"inboxes": [], "next": cursor})
    assert fault(port.backlog, after="b" * 48 + ":5") == "unavailable"


@pytest.mark.parametrize("error", ["x" * 5000, "two\nlines", "Bearer secret", ""])
def test_only_a_short_code_is_taken_from_a_service(
    store: SqliteStore, monkeypatch: Any, error: str
) -> None:
    def refuse(self: Any, **args: Any) -> None:
        raise Fault(error)

    monkeypatch.setattr(store_mod.Account, "ensure", refuse)
    with running(store) as url:
        assert fault(Remote(url, "a" * 40, timeout=default_timeout()).ensure, key="k") == (
            "unavailable"
        )


def test_a_call_with_a_short_body_is_not_done(store: SqliteStore) -> None:
    """What came is whole JSON, but less than was promised."""
    alice = store.for_account("alice")
    alice.ensure(key="k")
    with serving(store) as server:
        at = ("127.0.0.1", server.server_port)
        with socket.create_connection(at, timeout=default_timeout()) as conn:
            body = b'{"key": "other"}'
            head = f"POST /v1/ensure HTTP/1.0\r\nAuthorization: Bearer {'a' * 40}\r\n"
            head += f"Content-Type: application/json\r\nContent-Length: {len(body) + 1}\r\n\r\n"
            conn.sendall(head.encode() + body)
            conn.shutdown(socket.SHUT_WR)
            assert conn.recv(4096).startswith(b"HTTP/1.0 400")
    assert [box["key"] for box in alice.backlog()["inboxes"]] == ["k"]


def timed_by(clock: Clock, monkeypatch: Any) -> set[int]:
    """Put the service on *clock*. The answer holds each thread that has read it: a call
    in it is being timed."""
    readers: set[int] = set()

    def monotonic() -> float:
        now = clock()
        readers.add(threading.get_ident())
        return now

    monkeypatch.setattr(service, "time", SimpleNamespace(monotonic=monotonic))
    return readers


def full(server: Any) -> bool:
    """Whether every place of the service is taken."""
    if server._free.acquire(blocking=False):
        server._free.release()
        return False
    return True


def test_a_caller_that_sends_slowly_is_ended(
    store: SqliteStore, clock: Clock, monkeypatch: Any
) -> None:
    """It never stops for long, so only a limit on the whole call ends it."""
    monkeypatch.setattr(service, "_CONNECTIONS_MAX", 1)
    readers = timed_by(clock, monkeypatch)
    with serving(store) as server:
        at = ("127.0.0.1", server.server_port)
        with socket.create_connection(at, timeout=default_timeout()) as slow:
            slow.sendall(b"POST /v1/ensure HTTP/1.0\r\nX-Slow: ")
            wait_until(lambda: len(readers) == 1)

            def freed() -> bool:
                with contextlib.suppress(OSError):
                    slow.sendall(b"x")
                clock.now += 1
                return not full(server)

            start = clock.now
            wait_until(freed)
            assert clock.now - start >= service._CALL_SECS


@contextlib.contextmanager
def all_places_stuck(store: SqliteStore, monkeypatch: Any, clock: Clock) -> Iterator[Any]:
    """The service with each place taken by half a call, on the test's own clock."""
    readers = timed_by(clock, monkeypatch)
    body = json.dumps({"address": "a" * 48, "event": EVENT}).encode()
    head = f"POST /v1/send HTTP/1.0\r\nAuthorization: Bearer {'a' * 40}\r\n".encode()
    head += b"Content-Type: application/json\r\nContent-Length: %d\r\n\r\n" % len(body)
    with serving(store) as server, contextlib.ExitStack() as opened:
        at = ("127.0.0.1", server.server_port)
        for _ in range(service._CONNECTIONS_MAX):
            conn = opened.enter_context(socket.create_connection(at, timeout=default_timeout()))
            conn.sendall(head + body[: len(body) // 2])
        wait_until(lambda: len(readers) == service._CONNECTIONS_MAX)
        yield server


def test_stuck_callers_hold_a_worker_no_longer_than_their_limit(
    store: SqliteStore, clock: Clock, monkeypatch: Any
) -> None:
    alice = store.for_account("alice")
    address = alice.ensure(key="k")["address"]
    alice.send(address=address, event=EVENT)
    with (
        all_places_stuck(store, monkeypatch, clock) as server,
        ThreadPoolExecutor(1) as pool,
    ):
        url = f"http://127.0.0.1:{server.server_port}"
        remote = Remote(url, "a" * 40, timeout=default_timeout())

        def work() -> None:
            remote.ack(**held(remote.claim(address=address)))

        worked = pool.submit(work)
        clock.now += service._CALL_SECS
        assert full(server) and not worked.done()
        clock.now += 0.001
        worked.result(timeout=default_timeout())
        box = alice.backlog()["inboxes"][0]
        # The half calls stored nothing, and the inbox is empty: its one row was acked.
        assert (box["waiting"], alice.backlog()["used_bytes"]) == (0, 0)


@pytest.mark.parametrize("call", ["send", "ack"])
def test_a_caller_that_is_cut_off_loses_nothing(
    store: SqliteStore, clock: Clock, monkeypatch: Any, call: str
) -> None:
    """Its call is cut half sent. It makes the same call again."""
    monkeypatch.setattr(service, "_CONNECTIONS_MAX", 1)
    readers = timed_by(clock, monkeypatch)
    alice = store.for_account("alice")
    address = alice.ensure(key="k")["address"]
    args: dict[str, Any] = {"address": address, "event": EVENT}
    if call == "ack":
        alice.send(**args)
        args = held(alice.claim(address=address))
    body = json.dumps(args).encode()
    with serving(store) as server:
        with socket.create_connection(("127.0.0.1", server.server_port)) as conn:
            conn.settimeout(default_timeout())
            head = f"POST /v1/{call} HTTP/1.0\r\nAuthorization: Bearer {'a' * 40}\r\n"
            head += f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n"
            conn.sendall(head.encode() + body[:-5])
            wait_until(lambda: len(readers) == 1)
            clock.now += service._CALL_SECS + 1
            with contextlib.suppress(ConnectionResetError):
                while conn.recv(4096):
                    pass
        wait_until(lambda: not full(server))
        assert alice.backlog()["inboxes"][0]["waiting"] == (1 if call == "ack" else 0)
        remote = Remote(
            f"http://127.0.0.1:{server.server_port}", "a" * 40, timeout=default_timeout()
        )
        getattr(remote, call)(**args)
    row = alice.claim(address=address)
    assert (row is None) if call == "ack" else (row["event"] == EVENT)


def test_a_claim_whose_caller_left_holds_the_row_for_one_lease(
    store: SqliteStore, clock: Clock, monkeypatch: Any
) -> None:
    """A worker gives up while it waits for a place. The row comes again, and is not lost."""
    alice = store.for_account("alice")
    address = alice.ensure(key="k")["address"]
    alice.send(address=address, event=EVENT)
    body = json.dumps({"address": address}).encode()
    with all_places_stuck(store, monkeypatch, clock) as server:
        with socket.create_connection(("127.0.0.1", server.server_port)) as conn:
            head = f"POST /v1/claim HTTP/1.0\r\nAuthorization: Bearer {'a' * 40}\r\n"
            head += f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n"
            conn.sendall(head.encode() + body)
        clock.now += service._CALL_SECS + 1
        url = f"http://127.0.0.1:{server.server_port}"
        remote = Remote(url, "a" * 40, timeout=default_timeout())
        # Behind the one that left, so that one was looked at first.
        assert remote.backlog()["inboxes"][0]["waiting"] == 1
        wait_until(lambda: not full(server))
        assert remote.claim(address=address) is None
        clock.now += 61
        assert remote.claim(address=address)["event"] == EVENT


def test_the_service_works_on_a_few_calls_at_once(store: SqliteStore, monkeypatch: Any) -> None:
    monkeypatch.setattr(service, "_CONNECTIONS_MAX", 2)
    lock, end, now, most = threading.Lock(), threading.Event(), 0, 0

    def held_backlog(self: Any, **args: Any) -> dict:
        nonlocal now, most
        with lock:
            now += 1
            most = max(most, now)
        assert end.wait(timeout=default_timeout())
        with lock:
            now -= 1
        return {"next": None}

    monkeypatch.setattr(store_mod.Account, "backlog", held_backlog)
    with serving(store) as server, ThreadPoolExecutor(8) as pool:
        port = Remote(f"http://127.0.0.1:{server.server_port}", "a" * 40, timeout=default_timeout())
        calls = [pool.submit(port.backlog) for _ in range(8)]
        try:
            wait_until(lambda: now == 2)
            assert full(server)
        finally:
            end.set()
        assert [call.result(timeout=default_timeout()) for call in calls] == [{"next": None}] * 8
    assert most == 2


@pytest.mark.xdist_group("portable_inbox_child")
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
