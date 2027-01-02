"""The slot carry reads the store once, and a read that fails stands it down.

A carry replaces what the slot's older units gave its folds with the state it read, and
its older units are then closed ``superseded`` for retention. So every fact it rests on --
which units the slot holds, their order, each fold's unit list, each unit's log and tail
-- must be one store's, read once (``store.held_listing``): a unit one read could not
prove, a list computed a second time from a listing that changed in between, a log that
reads as empty, a tail that will not stat or an order file that will not read would each
leave entries out of a carry that then replaces them. Each case below is such a read; the
carry stands down or folds what it read, and the slot keeps every entry.
"""

from __future__ import annotations

import errno
import itertools
import json
import os
import threading
from pathlib import Path
from typing import Any

import pytest
from crew_log_drain import assert_drained, settle

from kiro_crew import crew_log as lg
from kiro_crew import session_ledger
from kiro_crew.crew_log import eager, emit, projection
from kiro_crew.crew_log import session_tree_projection as stp
from kiro_crew.crew_log import store
from kiro_crew.crew_log.entry_types import CUSTOM_FOLD_NAME, DASHBOARD_FOLD_NAME
from kiro_crew.session_ledger import _store_name
from kiro_crew.session_ledger_layout import _UNIT_ORDER_FILE
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

SLOT = "chat-reads-once"
#: The session key SLOT's own dashboard turns run under.
SLOT_SESSION_KEY = f"dashboard:{SLOT}"


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    yield


@pytest.fixture
def carrying(monkeypatch):
    """The live emitter, the carry folded inline, no unit mapped, and one clock per stamp.

    Every header's ``createdAt`` is a later stamp than the one before, so the units' order
    is the order they were opened in. The store's listing clock is frozen, so a listing is
    never confirmed by time alone and every listing of the root reads it again.
    """
    monkeypatch.setenv(emit.CREW_LOG_ENV, "1")
    emit.reset_caches()
    stp.reset_for_tests()
    stamps = itertools.count(1_700_000_000_000, 1000)
    monkeypatch.setattr(store, "now_ms", lambda: next(stamps))  # flake-ok: stepped header stamps
    monkeypatch.setattr(store, "_monotonic_ns", lambda: 0)
    monkeypatch.setattr(emit, "_retry_delay", lambda _attempts: 0.0)
    monkeypatch.setattr(emit, "_submit_carry_fold", lambda job: job())
    emit.set_session_key_probe(lambda session_id: None)
    try:
        yield
    finally:
        emit.set_session_key_probe(None)
        settle()
        stp.reset_for_tests()


def _cold_store(patch: pytest.MonkeyPatch) -> None:
    """The store's slot index, its proved headers and the slots' orders, as in a new process."""
    # The setup's commits woke the eager folder and the primes it schedules, and each reads
    # the slot's listing and order: one that read them after the reset would cache the
    # proved order the carry must read again, so they finish before it.
    assert eager.drain(timeout=FALLBACK_TIMEOUT_SECS), "the eager folder never settled"
    patch.setattr(store, "_slot_index", None)
    # Fresh cells, written through the facade, which reaches the owner that reads them.
    patch.setattr(store, "_PROVED_ROWS", [None])
    patch.setattr(store, "_SLOT_INDEX_TRUST", [None])
    patch.setattr(projection, "_NEWEST_UNITS", {})


def _open(unit: str, previous: str = "", *, carry: bool = True) -> "list[Any]":
    """Open *unit* for SLOT; its carry's fold is run inline, or returned when not *carry*."""
    folds: "list[Any]" = []
    with pytest.MonkeyPatch.context() as patch:
        if not carry:
            patch.setattr(emit, "_submit_carry_fold", folds.append)
        chain = {"previous_sid": previous} if previous else {}
        emit.on_session_opened(
            unit, agent="kirocrew", slot=SLOT, session_key=SLOT_SESSION_KEY, **chain
        )
        assert_drained()
    return folds


def _entries(unit_id: str) -> "list[dict]":
    path = lg.crew_log_root(lg.KIND_SESSION) / _store_name(unit_id) / "log.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _carried(unit_id: str) -> "list[dict]":
    return [e["data"] for e in _entries(unit_id) if e["type"] == "session/carried"]


def _closed(unit_id: str) -> bool:
    lifecycle = [e for e in _entries(unit_id) if e["type"] in ("session/opened", "session/closed")]
    return lifecycle[-1]["type"] == "session/closed"


def _record(unit: str, kind: str) -> None:
    """One custom record of type *kind* in *unit*."""
    data = {
        "type": kind,
        "data": {"value": kind},
        "writer": "cron:reads-once",
        "member": SLOT,
        "crew_key": "a" * 40,
    }
    assert emit.on_dashboard_custom(unit, data, timeout=FALLBACK_TIMEOUT_SECS)
    assert_drained()


def _records() -> "set[str]":
    projection.forget_slot_folds()
    return set(projection.read_slot_projection(SLOT, CUSTOM_FOLD_NAME).value["latest"])


def _value(unit: str, value: int) -> None:
    """One agentic dashboard value of ``open_prs`` in *unit*."""
    data = {
        "field": "open_prs",
        "type": "number",
        "value": {"v": value},
        "instance_version": 1,
        "crew_key": "a" * 40,
    }
    assert emit.on_dashboard_agentic(unit, data, timeout=FALLBACK_TIMEOUT_SECS)
    assert_drained()


def _open_prs() -> Any:
    projection.forget_slot_folds()
    return projection.read_slot_projection(SLOT, DASHBOARD_FOLD_NAME).value["fields"]["open_prs"][
        "value"
    ]


def _fail_headers(patch: pytest.MonkeyPatch, unit: str) -> None:
    """Every read of *unit*'s header line raises, while armed."""
    real = store._read_header_line
    name = _store_name(unit)

    def _read(path: Path) -> "bytes | None":
        if Path(path).parent.name == name:
            raise OSError(errno.EMFILE, "too many open files")
        return real(path)

    patch.setattr(store, "_read_header_line", _read)


def _unprovable(patch: pytest.MonkeyPatch, unit: str, *, start: int) -> None:
    """*unit*'s header proves for its first *start* - 1 proofs, and not after.

    The proof alone (``store._proved_header``): the log itself still opens, so only the
    reads that say which unit a directory is and when it was made are refused.
    """
    real = store._proved_header
    name = _store_name(unit)
    calls = {"n": 0}

    def _proved(directory: Path) -> Any:
        if Path(directory).name == name:
            calls["n"] += 1
            if calls["n"] >= start:
                return None
        return real(directory)

    patch.setattr(store, "_proved_header", _proved)


def test_a_carry_stands_down_while_the_store_cannot_prove_an_older_unit(carrying):
    """``u0`` will not prove after a restart: a carry without it would replace its record."""
    _open("u0")
    _record("u0", "a")
    _open("u1", "u0", carry=False)
    _record("u1", "b")
    with pytest.MonkeyPatch.context() as patch:
        emit.reset_caches()
        _cold_store(patch)
        _fail_headers(patch, "u0")
        _open("u2", "u1")

    assert _carried("u2") == []
    assert not _closed("u1")
    assert _records() == {"a", "b"}


@pytest.mark.parametrize("case", ["stale-listing", "second-list", "no-log"])
def test_a_carry_folds_every_fold_over_the_listing_it_tailed(carrying, case):
    """Each fold is read over the units whose tails the carry took, all of them, once.

    ``stale-listing``: the root's listing leaves ``u1`` out from the fold's first unit
    list on (a rebuild that missed it). ``second-list``: a fold's list computed again
    leaves it out. ``no-log``: ``u1``'s log reads as absent while the fold runs. A carry
    folded over any of those would hold ``b`` and not ``a``, and close ``u1``.
    """
    _open("u1")
    _record("u1", "a")
    folds = _open("u2", "u1", carry=False)
    _record("u2", "b")
    assert len(folds) == 1
    projection.forget_slot_folds()
    root = lg.crew_log_root(lg.KIND_SESSION)
    armed = {"on": False}
    calls: "dict[str, int]" = {}
    real_units = projection._carried_units
    real_states = projection.carried_fold_states
    real_listdir = os.listdir
    real_exists = store.CrewLog.exists

    def _units(slot: str, name: str, newest: str) -> "tuple[str, ...]":
        armed["on"] = True
        calls[name] = calls.get(name, 0) + 1
        units = real_units(slot, name, newest)
        if case == "second-list" and calls[name] > 1:
            return tuple(unit for unit in units if unit != "u1")
        return units

    def _states(*args: Any, **kwargs: Any) -> Any:
        try:
            return real_states(*args, **kwargs)
        finally:
            armed["on"] = False

    def _listdir(path: Any = ".") -> "list[str]":
        names = real_listdir(path)
        if case == "stale-listing" and armed["on"] and Path(path) == root:
            return [name for name in names if name != _store_name("u1")]
        return names

    def _exists(cls: Any, kind: str, unit_id: str) -> bool:
        if case == "no-log" and armed["on"] and unit_id == "u1":
            return False
        return real_exists(kind, unit_id)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(projection, "_carried_units", _units)
        patch.setattr(projection, "carried_fold_states", _states)
        patch.setattr(os, "listdir", _listdir)
        patch.setattr(store.CrewLog, "exists", classmethod(_exists))
        folds[0]()
        assert_drained()

    assert _records() == {"a", "b"}
    if case == "no-log":
        assert _carried("u2") == [] and not _closed("u1")
    else:
        assert _carried("u2")


def test_a_carry_stands_down_while_its_order_rests_on_a_failed_read(carrying):
    """Three unrelated chain starts are ordered by their headers' ``createdAt``.

    ``c0`` < ``a0`` < ``b0``. ``a0``'s header proves for the listing and then will not
    read again: an order built on it dates ``a0`` 0, so ``c0``'s value would be folded
    last and the carry into ``b0`` would hold it over ``a0``'s newer one.
    """
    _open("c0", carry=False)
    _value("c0", 1)
    _open("a0", carry=False)
    _value("a0", 2)
    folds = _open("b0", carry=False)
    assert len(folds) == 1
    assert _open_prs() == 2
    with pytest.MonkeyPatch.context() as patch:
        _cold_store(patch)
        _unprovable(patch, "a0", start=2)
        folds[0]()
        assert_drained()

    assert _carried("b0") == []
    assert _open_prs() == 2


def test_a_carry_never_reads_an_unstatable_tail_as_unchanged(carrying, monkeypatch):
    """A tail that will not stat says nothing about what ``u1`` gained after the fold read.

    ``u1`` records ``late`` once the fold has read it. Its tail will not stat before the
    fold or after it, and two such answers are equal: read as "unchanged", the carry
    would be written without ``late`` and ``u1`` closed. It folds again instead, and past
    its refolds stands down.
    """
    _open("u1")
    _record("u1", "first")
    folds = _open("u2", "u1", carry=False)
    assert len(folds) == 1
    real_tail = emit._unit_tail
    real_states = projection.carried_fold_states
    recorded = threading.Event()

    def _tail(unit_id: str) -> "tuple[Any, ...]":
        return (None, None, None) if unit_id == "u1" else real_tail(unit_id)

    def _states(*args: Any, **kwargs: Any) -> Any:
        # After the read, whether it returned or handed its missing folds to the prime.
        try:
            return real_states(*args, **kwargs)
        finally:
            if not recorded.is_set():
                recorded.set()
                _record("u1", "late")

    monkeypatch.setattr(emit, "_unit_tail", _tail)
    monkeypatch.setattr(projection, "carried_fold_states", _states)
    folds[0]()
    assert_drained()

    assert recorded.is_set()
    assert _carried("u2") == []
    assert not _closed("u1")
    assert _records() == {"first", "late"}


@pytest.mark.parametrize("call", ["open", "stat"])
def test_a_carry_stands_down_while_a_folds_recorded_order_cannot_be_read(carrying, call):
    """The ledger's recorded order puts ``u0`` last; read as empty it would put ``u1`` last.

    ``u1`` recorded goal ``old`` and ``u0`` then recorded ``new``, so the slot's order file
    names ``u1, u0`` and its readers show ``new``. While that file will not read, a carry
    folded by the units' succession alone would hold ``old``. For ``stat`` its metadata
    lookup fails as well as its open, as a disk that will not stat a file will not open it.
    """
    _open("u0")
    _open("u1", "u0", carry=False)
    session_ledger.record_update(SLOT, session_id="u1", goal="old", event="old")
    session_ledger.record_update(SLOT, session_id="u0", goal="new", event="new")
    assert_drained()
    projection.forget_slot_folds()
    assert session_ledger.read_state(SLOT)["goal"] == "new"
    folds = _open("u2", "u1", carry=False)
    assert len(folds) == 1
    real_open = Path.open
    real_stat = os.stat
    fold_thread = threading.get_ident()

    def _order_file(path: Any) -> bool:
        return (
            isinstance(path, (str, os.PathLike))
            and os.path.basename(os.fspath(path)) == _UNIT_ORDER_FILE
            and threading.get_ident() == fold_thread
        )

    def _open_file(self: Path, *args: Any, **kwargs: Any) -> Any:
        if _order_file(self):
            if call == "stat":
                raise OSError(errno.EIO, "input/output error", str(self))
            raise PermissionError(errno.EACCES, "permission denied", str(self))
        return real_open(self, *args, **kwargs)

    def _stat(path: Any, *args: Any, **kwargs: Any) -> Any:
        if _order_file(path):
            raise OSError(errno.EIO, "input/output error", os.fspath(path))
        return real_stat(path, *args, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(Path, "open", _open_file)
        if call == "stat":
            patch.setattr(os, "stat", _stat)
        folds[0]()
    assert os.stat is real_stat
    assert_drained()

    assert _carried("u2") == []
    projection.forget_slot_folds()
    assert session_ledger.read_state(SLOT)["goal"] == "new"
