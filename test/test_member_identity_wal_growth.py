"""A member database whose WAL only grew keeps its identity check without ``quick_check``.

Every commit appends to the WAL, so with the full check tied to the WAL's stamp each
save made the next store lookup read every page again. Now, while ``memory.db``
itself stamps the same and the WAL is the same file, no smaller and with the same
header salts, a lookup reads
only the identity row and the table probes. Any other change runs the full check,
and a caller that judges a copy, a backup, a restore or an adoption asks for it.
"""

from __future__ import annotations

import ast
import functools
import os
import struct
import threading
from pathlib import Path

import pytest

from kiro_crew import vector_memory_member as member_db
from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.testing.wait import default_timeout, wait_until
from kiro_crew.vector_memory import create_member_database, read_member_database_identity

_IDENTITY = ("m-1", "member-a")


@pytest.fixture
def checks(monkeypatch):
    """How many full checks (``quick_check`` included) ran since the fixture started."""
    seen = {"checks": 0, "during": None}
    real = member_db._member_identity

    def counting(db):
        seen["checks"] += 1
        if seen["during"] is not None:
            seen["during"]()
        return real(db)

    monkeypatch.setattr(member_db, "_member_identity", counting)
    monkeypatch.setattr(member_db, "_IDENTITY_CACHE", {})
    monkeypatch.setattr(member_db, "_FAILED_CHECKS", 0, raising=False)
    monkeypatch.setattr(member_db, "_CLAIMS", set(), raising=False)
    return seen


@pytest.fixture
def store(tmp_path):
    """A member database in WAL mode, with a writer that keeps its WAL from checkpointing."""
    path = tmp_path / "memory.db"
    create_member_database(path, member_id=_IDENTITY[0], store_id=_IDENTITY[1])
    writer = sqlite3.connect(path)
    writer.execute("PRAGMA journal_mode=WAL")
    writer.execute("PRAGMA wal_autocheckpoint=0")
    try:
        yield path, writer
    finally:
        writer.close()


def _commit(writer, key: str) -> None:
    writer.execute("INSERT INTO memory_meta (key,value,updated_at) VALUES (?, '1', 'now')", (key,))
    writer.commit()


def _wal(path: Path) -> Path:
    return path.with_name(path.name + "-wal")


def _bump(path: Path) -> None:
    """Move *path*'s mtime two seconds, as a write in the same clock tick would not."""
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000_000))


def test_a_commit_that_only_grows_the_wal_runs_no_quick_check(store, checks):
    path, writer = store
    _commit(writer, "a")
    assert read_member_database_identity(path) == _IDENTITY
    assert checks["checks"] == 1

    for n in range(5):
        _commit(writer, f"b{n}")
        assert read_member_database_identity(path) == _IDENTITY

    assert checks["checks"] == 1, "a commit that only grew the WAL re-ran quick_check"


def test_a_caller_that_asks_for_the_full_check_gets_it_after_wal_growth(store, checks):
    path, writer = store
    _commit(writer, "a")
    read_member_database_identity(path)
    _commit(writer, "b")

    assert read_member_database_identity(path, full=True) == _IDENTITY
    assert checks["checks"] == 2


def test_a_full_caller_never_reuses_a_pass_that_skipped_quick_check(store, checks):
    path, writer = store
    _commit(writer, "a")
    read_member_database_identity(path)
    _commit(writer, "b")
    read_member_database_identity(path)  # WAL-only: no quick_check, cached
    assert checks["checks"] == 1

    assert read_member_database_identity(path, full=True) == _IDENTITY
    assert checks["checks"] == 2, "an adoption reused a pass that skipped quick_check"
    assert read_member_database_identity(path, full=True) == _IDENTITY
    assert checks["checks"] == 2


def test_a_wal_that_appears_runs_the_full_check(tmp_path, checks):
    path = tmp_path / "memory.db"
    create_member_database(path, member_id=_IDENTITY[0], store_id=_IDENTITY[1])
    read_member_database_identity(path)
    assert not _wal(path).exists() or _wal(path).stat().st_size == 0

    writer = sqlite3.connect(path)
    try:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("PRAGMA wal_autocheckpoint=0")
        _commit(writer, "a")
        assert _wal(path).stat().st_size > 0
        assert read_member_database_identity(path) == _IDENTITY
    finally:
        writer.close()
    assert checks["checks"] == 2


def test_a_replaced_wal_runs_the_full_check(store, checks, monkeypatch):
    path, writer = store
    _commit(writer, "a")
    read_member_database_identity(path)
    _commit(writer, "b")
    real = member_db._file_stamp
    # A WAL renamed over the open one has another inode. Renaming over an open file
    # fails on Windows, so the stamp seam moves the inode instead.
    monkeypatch.setattr(
        member_db,
        "_file_stamp",
        lambda p: (real(p)[0], real(p)[1][:1] + (real(p)[1][1] + 1,) + real(p)[1][2:]),
    )

    read_member_database_identity(path)

    assert checks["checks"] == 2


def test_saves_after_a_checkpoint_into_a_wal_at_its_high_water_size_take_the_shortcut(
    store, checks, monkeypatch
):
    path, writer = store
    real = member_db._file_stamp
    tick = iter(range(1, 1_000_000))

    def moving(p):
        # Writes in one clock tick may leave the WAL's times alone; give every
        # look at the WAL its own mtime, so no lookup is an exact-stamp hit.
        db, wal = real(p)
        return db, None if wal is None else wal[:3] + (next(tick),) + wal[4:]

    monkeypatch.setattr(member_db, "_file_stamp", moving)
    for n in range(20):
        _commit(writer, f"a{n}")
    read_member_database_identity(path)
    size = _wal(path).stat().st_size

    writer.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchall()
    _bump(path)
    read_member_database_identity(path)  # the checkpoint wrote memory.db: full check
    _commit(writer, "b0")  # the next generation: new salts, written from the start
    read_member_database_identity(path)  # new salts: full check
    assert checks["checks"] == 3

    for n in range(1, 4):
        _commit(writer, f"b{n}")
        assert _wal(path).stat().st_size == size, "the WAL did not keep its high-water size"
        assert read_member_database_identity(path) == _IDENTITY
    assert checks["checks"] == 3, "each save after a checkpoint ran the full check"


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX FIFOs only")
def test_a_wal_that_is_a_fifo_reads_no_salts_and_does_not_hang(tmp_path):
    fifo = tmp_path / "memory.db-wal"
    os.mkfifo(fifo)

    assert member_db._wal_salts(fifo) is None


def test_a_shrunk_wal_runs_the_full_check(store, checks):
    path, writer = store
    for n in range(3):
        _commit(writer, f"a{n}")
    read_member_database_identity(path)
    os.truncate(_wal(path), _wal(path).stat().st_size - 1024)

    # Whatever the full check finds in the cut WAL, it runs.
    try:
        read_member_database_identity(path)
    except (ValueError, sqlite3.DatabaseError):
        pass

    assert checks["checks"] == 2


def test_a_pass_whose_wal_grew_during_the_check_is_kept(store, checks):
    path, writer = store
    _commit(writer, "a")
    checks["during"] = lambda: _commit(writer, "during")
    read_member_database_identity(path)
    checks["during"] = None

    assert read_member_database_identity(path) == _IDENTITY
    assert checks["checks"] == 1, "a WAL that grew during the check voided the pass"


def test_a_checkpoint_and_a_wal_reused_from_its_start_each_check_again(store, checks):
    path, writer = store
    for n in range(3):
        _commit(writer, f"a{n}")
    read_member_database_identity(path)
    size = _wal(path).stat().st_size

    writer.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchall()
    _bump(path)  # a checkpoint in the same clock tick as the last write keeps the mtime
    assert read_member_database_identity(path) == _IDENTITY
    assert checks["checks"] == 2, "a checkpoint wrote memory.db but ran no full check"

    # With every frame copied, the next commit restarts the WAL with new salts.
    _commit(writer, "b")
    _bump(_wal(path))  # a later clock tick, so the reuse moves the WAL's stamp
    assert _wal(path).stat().st_size == size, "the WAL was not reused in place"
    assert read_member_database_identity(path) == _IDENTITY
    assert checks["checks"] == 3, "a WAL started over ran no full check"


def test_a_same_tick_checkpoint_then_a_reused_wal_runs_the_full_check(store, checks, monkeypatch):
    path, writer = store
    for n in range(3):
        _commit(writer, f"a{n}")
    real = member_db._file_stamp
    frozen = real(path)[0]
    # The checkpoint lands in the clock tick of the last write: memory.db stamps the same.
    monkeypatch.setattr(member_db, "_file_stamp", lambda p: (frozen,) + real(p)[1:])
    read_member_database_identity(path)
    size = _wal(path).stat().st_size

    writer.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchall()
    _commit(writer, "b")
    _bump(_wal(path))
    assert _wal(path).stat().st_size == size, "the WAL was not reused in place"

    assert read_member_database_identity(path) == _IDENTITY
    assert checks["checks"] == 2, "a checkpoint missed by the stamp, then a reused WAL"


def _other_salts(path: Path) -> None:
    """Rewrite the WAL header's salts in place: same file, same size."""
    with open(_wal(path), "r+b") as handle:
        handle.seek(16)
        salts = handle.read(8)
        handle.seek(16)
        handle.write(bytes(b ^ 0xFF for b in salts))


def _wal_of_another_generation(path: Path) -> None:
    """Write a larger WAL from another store over this one, like ``cp``: same inode."""
    other = path.with_name("other.db")
    create_member_database(other, member_id=_IDENTITY[0], store_id=_IDENTITY[1])
    peer = sqlite3.connect(other)
    try:
        peer.execute("PRAGMA journal_mode=WAL")
        peer.execute("PRAGMA wal_autocheckpoint=0")
        for n in range(8):
            _commit(peer, f"o{n}")
        data = _wal(other).read_bytes()
    finally:
        peer.close()
    assert len(data) >= _wal(path).stat().st_size
    with open(_wal(path), "wb") as handle:
        handle.write(data)


@pytest.mark.parametrize("overwrite", [_other_salts, _wal_of_another_generation])
def test_a_wal_overwritten_in_place_with_other_salts_runs_the_full_check(store, checks, overwrite):
    path, writer = store
    _commit(writer, "a")
    read_member_database_identity(path)
    ino = _wal(path).stat().st_ino

    overwrite(path)
    _bump(_wal(path))
    assert _wal(path).stat().st_ino == ino

    # Whatever the full check finds in the foreign WAL, it runs.
    try:
        read_member_database_identity(path)
    except (ValueError, sqlite3.DatabaseError):
        pass
    assert checks["checks"] == 2, "a WAL with other salts reused the cheap pass"


def test_a_wal_whose_header_cannot_be_read_runs_the_full_check(store, checks, monkeypatch):
    path, writer = store
    _commit(writer, "a")
    read_member_database_identity(path)
    _commit(writer, "b")
    monkeypatch.setattr(member_db, "_wal_salts", lambda wal: None)  # a Windows sharing error

    assert read_member_database_identity(path) == _IDENTITY
    assert checks["checks"] == 2


def test_a_damaged_database_still_fails_after_wal_growth(store, checks):
    path, writer = store
    _commit(writer, "a")
    read_member_database_identity(path)
    writer.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
    size = path.stat().st_size
    with open(path, "r+b") as handle:
        handle.seek(size - 4096)
        handle.write(b"\xff" * 4096)

    for _ in range(2):
        with pytest.raises((ValueError, sqlite3.DatabaseError)):
            read_member_database_identity(path)


@pytest.fixture
def clock(monkeypatch):
    """A fake ``_now()``: tests move ``clock["t"]`` by hand."""
    now = {"t": 1000.0}
    monkeypatch.setattr(member_db, "_now", lambda: now["t"], raising=False)
    return now


def _garble_wal_frames(path: Path, writer) -> None:
    """Overwrite, in place, the WAL frames of ``memory_meta``'s root page."""
    root = writer.execute("SELECT rootpage FROM sqlite_schema WHERE name='memory_meta'").fetchone()
    data = bytearray(_wal(path).read_bytes())
    page_size = struct.unpack(">I", data[8:12])[0]
    offset, hit = 32, 0
    while offset + 24 + page_size <= len(data):
        if struct.unpack(">I", data[offset : offset + 4])[0] == root[0]:
            data[offset + 24 : offset + 32] = b"\x2a" * 8
            hit += 1
        offset += 24 + page_size
    assert hit
    with open(_wal(path), "r+b") as handle:
        handle.write(bytes(data))
    _bump(_wal(path))


def test_a_kept_pass_takes_the_shortcut_for_59_seconds_and_checks_again_at_61(store, checks, clock):
    path, writer = store
    _commit(writer, "a")
    read_member_database_identity(path)

    clock["t"] += 59
    _commit(writer, "b")
    assert read_member_database_identity(path) == _IDENTITY
    assert read_member_database_identity(path) == _IDENTITY
    assert checks["checks"] == 1, "a shortcut moved the time of the last full check"

    clock["t"] += 2
    assert read_member_database_identity(path) == _IDENTITY
    assert checks["checks"] == 2, "a pass older than 60 s ran no full check"
    assert read_member_database_identity(path) == _IDENTITY
    assert checks["checks"] == 2


def test_wal_frames_rewritten_in_place_are_found_at_the_first_lookup_after_60_s(
    store, checks, clock
):
    path, writer = store
    for n in range(50):
        _commit(writer, f"a{n}")
    read_member_database_identity(path)
    _commit(writer, "b")
    _garble_wal_frames(path, writer)

    clock["t"] += 30
    assert read_member_database_identity(path) == _IDENTITY  # the shortcut, as built

    clock["t"] += 31
    with pytest.raises((ValueError, sqlite3.DatabaseError)):
        read_member_database_identity(path)


def test_twenty_lookups_at_expiry_run_one_full_check(store, checks, clock):
    path, writer = store
    _commit(writer, "a")
    read_member_database_identity(path)
    _commit(writer, "b")
    clock["t"] += 61
    results: list = []
    # The one check holds until the other 19 lookups have returned on the short path.
    checks["during"] = lambda: wait_until(lambda: len(results) >= 19)
    start = threading.Barrier(20, timeout=default_timeout())

    def lookup() -> None:
        start.wait()
        results.append(read_member_database_identity(path))

    threads = [threading.Thread(target=lookup, daemon=True) for _ in range(20)]
    try:
        for thread in threads:
            thread.start()
    finally:
        for thread in threads:
            if thread.ident is not None:
                thread.join(timeout=default_timeout())
    assert not any(thread.is_alive() for thread in threads)

    assert results == [_IDENTITY] * 20
    assert checks["checks"] == 2, "20 lookups at expiry did not run exactly one full check"
    assert not member_db._CLAIMS


def test_a_failing_check_at_expiry_raises_for_the_next_lookup_and_frees_the_claim(
    store, checks, clock
):
    path, writer = store
    _commit(writer, "a")
    read_member_database_identity(path)
    clock["t"] += 61

    def fail() -> None:
        raise ValueError("Member memory database integrity check failed")

    checks["during"] = fail
    for _ in range(2):
        with pytest.raises(ValueError):
            read_member_database_identity(path)
        assert not member_db._CLAIMS, "a check that raised kept the claim"
    assert checks["checks"] == 3
    assert path.resolve() not in member_db._IDENTITY_CACHE


def test_a_pass_that_started_before_a_failed_check_is_not_kept(store, checks):
    path, writer = store
    _commit(writer, "a")
    nested = {"on": False}

    def a_later_check_fails() -> None:
        if nested["on"]:
            raise ValueError("Member memory database integrity check failed")
        nested["on"] = True
        with pytest.raises(ValueError):
            read_member_database_identity(path, full=True)

    checks["during"] = a_later_check_fails
    assert read_member_database_identity(path) == _IDENTITY
    assert path.resolve() not in member_db._IDENTITY_CACHE, "a failed check's drop was undone"


def test_a_shortcut_during_which_a_full_check_failed_runs_the_full_check(
    store, checks, monkeypatch
):
    path, writer = store
    _commit(writer, "a")
    read_member_database_identity(path)
    _commit(writer, "b")
    real = member_db._probed_identity

    def fail() -> None:
        raise ValueError("Member memory database integrity check failed")

    def probe_while_a_full_check_fails(resolved):
        identity = real(resolved)
        checks["during"] = fail
        with pytest.raises(ValueError):
            read_member_database_identity(path, full=True)
        return identity

    monkeypatch.setattr(member_db, "_probed_identity", probe_while_a_full_check_fails)

    with pytest.raises(ValueError):
        read_member_database_identity(path)
    assert checks["checks"] == 3, "a shortcut returned a store another check just failed"


def test_an_expired_pass_that_another_lookup_already_rechecked_is_not_claimed(store, checks, clock):
    path, writer = store
    _commit(writer, "a")
    read_member_database_identity(path)
    stale = member_db._IDENTITY_CACHE[path.resolve()]
    _commit(writer, "b")
    clock["t"] += 61
    read_member_database_identity(path)  # this lookup's full check publishes a fresh pass
    assert checks["checks"] == 2

    assert not member_db._claim(path.resolve(), stale), "a finished check was claimed again"
    assert not member_db._CLAIMS


# Every caller of read_member_database_identity, and whether it judges a copy, a
# backup, a restore or an adoption (so it must ask for the full check).
_CALLERS = {
    # Runtime admission in the gateway. `kirocrew memory export` also passes here
    # (`cli_commands_memory._admitted_store_path`), but in its own CLI process,
    # whose cache starts empty, so its one lookup is always the full check.
    ("memory_stores.py", "require_memory_store"): False,
    ("execution_context.py", "validate_execution"): False,
    ("memory_stores_legacy.py", "_is_stripped_member_declaration"): True,
    ("memory_stores_legacy.py", "complete_legacy_member_directory"): True,
    ("member_memory_adopt.py", "_adopt_member_store"): True,
    ("member_memory_backup.py", "_check_database"): True,
    ("member_memory_backup.py", "cancel_pending_restore"): True,
    ("portability_bot_roster.py", "_database_names"): True,
}


@functools.cache
def _calls() -> dict[tuple[str, str], list[bool]]:
    src = Path(member_db.__file__).parent
    found: dict[tuple[str, str], list[bool]] = {}
    for path in src.rglob("*.py"):
        if path.name in {"vector_memory_member.py", "vector_memory.py"}:
            continue
        text = path.read_text(encoding="utf-8")
        if "read_member_database_identity(" not in text:
            continue
        tree = ast.parse(text)
        for func in ast.walk(tree):
            if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for node in ast.walk(func):
                if not isinstance(node, ast.Call):
                    continue
                name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
                if name != "read_member_database_identity":
                    continue
                full = any(
                    k.arg == "full" and isinstance(k.value, ast.Constant) and k.value.value is True
                    for k in node.keywords
                )
                found.setdefault((path.name, func.name), []).append(full)
    return found


def test_every_caller_is_listed() -> None:
    assert set(_calls()) == set(_CALLERS)


@pytest.mark.parametrize(
    ("caller", "needs_full"),
    sorted(_CALLERS.items()),
    ids=[f"{f}:{n}" for f, n in sorted(_CALLERS)],
)
def test_a_caller_that_judges_a_copy_backup_restore_or_adoption_asks_for_the_full_check(
    caller, needs_full
) -> None:
    assert _calls()[caller] == [needs_full] * len(_calls()[caller])
