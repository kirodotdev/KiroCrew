"""A write destination is never chosen from the slot index's unconfirmed map.

A non-strict read of the slot index may take a map that is not yet confirmed while
another caller lists (``test_crew_log_slot_index_no_wait``). A unit a report, steer or
relay is written into must not come from that map: one rule covers them all. The two
lookups that name a write destination, ``session_ledger.newest_work_unit`` and
``session_ledger.work_crew_log_units``, read inside ``store_units.destination_reads``,
and every module that files a work record gets its unit through them (or the handlers'
``_conductor_unit``, which calls the first) and never reads the slot index itself.

The first tests pin the behaviour with the same lock stand-in the no-wait tests use; the
last two read the source, so a new writer that reads the index directly, or a resolver
that drops the rule, fails here.
"""

from __future__ import annotations

import ast
import os
from collections.abc import Iterator
from pathlib import Path

import pytest
import source_corpus

from kiro_crew import session_ledger
from kiro_crew.crew_log import store, store_units
from kiro_crew.crew_log.schema import KIND_SESSION
from kiro_crew.crew_log.store import CrewLog

SLOT = "chat-destination"
SRC = source_corpus.src_root()
#: The xdist group whole-tree reads share (``conftest_tree_scan``).
TREE_SCAN = pytest.mark.xdist_group(name="tree_scan_crew_log_destination_reads")

#: The slot-index reads a write destination must not be picked from directly.
SLOT_INDEX_READS = frozenset(
    {
        "session_units_for_slot",
        "session_units_by_slot",
        "units_in_succession",
        "newest_unit_in_succession",
    }
)
#: The calls that file a work record into a unit.
WORK_RECORD_WRITES = frozenset({"on_work_recorded", "on_work_charged"})
#: Modules that choose a destination for a write another module files.
DESTINATION_MODULES = (
    "crew_log/work_relay.py",
    "dashboard/handlers/work_ledger_recording.py",
    "dashboard/handlers/remote_ingest.py",
)


def _create(unit_id: str) -> None:
    CrewLog.create(KIND_SESSION, unit_id, owner="owner", agent="kirocrew", slot=SLOT)


@pytest.fixture
def listings(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """Every ``os.listdir`` of the session unit root while the test runs.

    The confirming clock stands still, so no listing in a test confirms the map however
    slowly the test runs: confirmation needs a listing at least the racy window after
    the first one completed.
    """
    monkeypatch.setattr(store, "_monotonic_ns", lambda: 0)
    root = store.crew_log_root(KIND_SESSION)
    root.mkdir(parents=True, exist_ok=True)
    seen: list[str] = []
    real_listdir = os.listdir

    def counting_listdir(path: "os.PathLike[str] | str" = ".") -> list[str]:
        if Path(path) == root:
            seen.append("listdir")
        return real_listdir(path)

    monkeypatch.setattr(os, "listdir", counting_listdir)
    monkeypatch.setattr(store, "_slot_index", None)
    yield seen


class _BusyLock:
    """A listing lock another caller holds: a try fails, and each wait is recorded."""

    def __init__(self) -> None:
        self.tries = 0
        self.waits = 0

    def acquire(self, blocking: bool = True) -> bool:
        if blocking:
            self.waits += 1
            return True
        self.tries += 1
        return False

    def release(self) -> None:
        pass

    def __enter__(self) -> None:
        self.waits += 1

    def __exit__(self, *exc: object) -> None:
        pass


@pytest.fixture
def unconfirmed(listings: list[str], monkeypatch: pytest.MonkeyPatch) -> _BusyLock:
    """Three units listed once, not yet confirmed, and another caller listing."""
    for index in range(3):
        _create(f"acp-destination-{index}")
    store.session_units_by_slot()
    trust = store_units._SLOT_INDEX_TRUST[0]
    assert trust is not None and not trust[3], "the first listing is not yet confirmed"
    assert len(listings) == 1
    busy = _BusyLock()
    monkeypatch.setattr(store, "_SLOT_INDEX_BUILD", busy)
    return busy


def test_a_read_choosing_no_destination_still_takes_the_unconfirmed_map(
    unconfirmed: _BusyLock, listings: list[str]
) -> None:
    assert len(store.session_units_for_slot(SLOT)) == 3
    assert unconfirmed.waits == 0
    assert len(listings) == 1


def test_the_newest_work_unit_waits_for_a_confirmed_listing(
    unconfirmed: _BusyLock, listings: list[str]
) -> None:
    assert session_ledger.newest_work_unit(SLOT).startswith("acp-destination-")
    assert unconfirmed.tries == 0, "a destination lookup never takes the unconfirmed map"
    assert unconfirmed.waits == 1
    assert len(listings) == 2, "it lists the root itself"


def test_the_work_units_a_steer_writes_into_wait_for_a_confirmed_listing(
    unconfirmed: _BusyLock, listings: list[str]
) -> None:
    assert len(session_ledger.work_crew_log_units(SLOT)) == 3
    assert unconfirmed.tries == 0, "a destination lookup never takes the unconfirmed map"
    # Two reads (the slot's units, then their succession), each waiting and listing:
    # the map the first lists is still inside the racy window, so not yet confirmed.
    assert unconfirmed.waits == 2
    assert len(listings) == 3, "each read lists the root itself"


def _names(tree: ast.AST) -> "set[str]":
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            found.add(node.attr)
        elif isinstance(node, ast.Name):
            found.add(node.id)
        elif isinstance(node, ast.ImportFrom):
            found.update(alias.name for alias in node.names)
    return found


def _work_record_writers() -> "dict[Path, ast.Module]":
    """Every module that files a work record, and the ones that pick where it goes."""
    writers: dict[Path, ast.Module] = {}
    with source_corpus.untraced():
        for path, _text, tree in source_corpus.parsed_candidates(
            require_any=tuple(WORK_RECORD_WRITES)
        ):
            if "tests" in path.relative_to(SRC).parts:
                continue
            defined = {
                node.name
                for node in ast.walk(tree)
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            }
            if _names(tree) & WORK_RECORD_WRITES and not defined & WORK_RECORD_WRITES:
                writers[path] = tree
    for relative in DESTINATION_MODULES:
        path = SRC / relative
        writers.setdefault(path, ast.parse(path.read_text(encoding="utf-8")))
    return writers


@TREE_SCAN
def test_no_module_that_files_a_work_record_reads_the_slot_index_itself() -> None:
    writers = _work_record_writers()
    assert len(writers) > len(DESTINATION_MODULES), "the writer scan found no writer"
    offenders = {
        str(path.relative_to(SRC)): sorted(_names(tree) & SLOT_INDEX_READS)
        for path, tree in writers.items()
    }
    assert {path: reads for path, reads in offenders.items() if reads} == {}, (
        "pick a write destination with session_ledger.newest_work_unit or "
        "work_crew_log_units, which read inside store_units.destination_reads"
    )


@pytest.mark.parametrize("resolver", ["newest_work_unit", "work_crew_log_units"])
def test_each_destination_lookup_reads_inside_destination_reads(resolver: str) -> None:
    tree = ast.parse((SRC / "session_ledger_control.py").read_text(encoding="utf-8"))
    (function,) = (
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == resolver
    )
    entered = [
        item.context_expr.func.id
        for node in ast.walk(function)
        if isinstance(node, ast.With)
        for item in node.items
        if isinstance(item.context_expr, ast.Call) and isinstance(item.context_expr.func, ast.Name)
    ]
    assert "destination_reads" in entered
