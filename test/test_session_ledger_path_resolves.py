"""How many paths one ledger call resolves, and that a pass never serves a stale check.

Each ``Path.resolve`` is a ``realpath``: one ``lstat`` per path component, each giving
up the GIL. With 20 sessions reading their ledgers at once that cost queues, so one
ledger call is one pass (``kiro_crew.resolved_pass``) that resolves each of its paths
once. The counts are pinned exactly, so a new caller that resolves again shows up here.

The checks the pass shares still run at the start of every pass: a unit directory
or kind root swapped for a link, or a data home changed, between two passes is seen.
The crew log writer is made synchronous, so nothing here waits on a clock.
"""

from __future__ import annotations

import contextvars
import threading
from pathlib import Path

import pytest

from kiro_crew import crew_log as lg
from kiro_crew import session_ledger as sl
from kiro_crew.config.paths import data_home
from kiro_crew.crew_log import CrewLog
from kiro_crew.crew_log import emit as crew_log_emit
from kiro_crew.crew_log import late_writes
from kiro_crew.crew_log import projection as crew_log
from kiro_crew.crew_log.errors import CrewLogError
from kiro_crew.resolved_pass import resolved_pass
from kiro_crew.testing.links import make_dir_link

SLOT = "chat-resolves"
UNIT = "acp-resolves"


class _SyncWriter:
    def on_ledger_recorded(
        self, session_id: str, data: dict, *, slot: str = "", publish=None
    ) -> late_writes.Receipt:
        entry = CrewLog.open(lg.KIND_SESSION, session_id).append(
            sl.LEDGER_ENTRY_TYPE, data, src="gateway"
        )
        if publish is not None:
            publish(session_id)
        receipt = late_writes.Receipt(session_id)
        receipt.settle(session_id, entry.seq, landed=True)
        return receipt

    def flush(self, timeout: float = 0.0) -> bool:
        return True

    def dropped_writes(self) -> int:
        return 0


@pytest.fixture(autouse=True)
def home(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    _floor_monkeypatch.setenv("KIROCREW_CREW_LOG", "1")
    crew_log_emit.reset_caches()
    crew_log.forget_slot_folds()
    writer = _SyncWriter()
    _floor_monkeypatch.setattr(crew_log_emit, "on_ledger_recorded", writer.on_ledger_recorded)
    _floor_monkeypatch.setattr(crew_log_emit, "flush", writer.flush)
    _floor_monkeypatch.setattr(crew_log_emit, "dropped_writes", writer.dropped_writes)
    CrewLog.create(lg.KIND_SESSION, UNIT, owner="owner", agent="kirocrew", slot=SLOT)
    yield
    crew_log_emit.reset_caches()
    crew_log.forget_slot_folds()


def _record(goal: str) -> None:
    sl.record_update(SLOT, session_id=UNIT, goal=goal)


def _resolves(monkeypatch, call) -> int:
    """Every ``Path.resolve`` this thread makes while *call* runs."""
    count = [0]
    real_resolve = Path.resolve
    measured = threading.get_ident()

    def counted(self, *args, **kwargs):
        if threading.get_ident() == measured:
            count[0] += 1
        return real_resolve(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", counted)
    try:
        call()
    finally:
        monkeypatch.setattr(Path, "resolve", real_resolve)
    return count[0]


def _warm() -> None:
    _record("first")
    _record("second")
    sl.read_state(SLOT, UNIT)
    sl.read_state(SLOT, UNIT)


def test_a_warm_ledger_read_resolves_each_path_once(monkeypatch):
    _warm()
    assert _resolves(monkeypatch, lambda: sl.read_state(SLOT, UNIT)) == 8


def test_a_warm_ledger_record_resolves_each_path_once(monkeypatch):
    _warm()
    assert _resolves(monkeypatch, lambda: _record("third")) == 8


def test_the_shared_checks_still_answer_the_record():
    _warm()
    _record("third")
    assert sl.read_state(SLOT, UNIT)["goal"] == "third"


def _unit_dir() -> Path:
    """The unit's checked directory, looked up in a pass of its own."""
    with resolved_pass():
        return lg.crew_log_dir(lg.KIND_SESSION, UNIT)


def test_a_unit_directory_swapped_for_a_link_between_two_passes_is_refused(tmp_path):
    _warm()
    directory = _unit_dir()
    outside = tmp_path / "outside"
    directory.rename(outside)
    make_dir_link(directory, outside)
    with pytest.raises(CrewLogError):
        _unit_dir()


def test_a_kind_root_swapped_for_a_link_between_two_passes_is_refused(tmp_path):
    _warm()
    root = data_home() / "crew-log" / "sessions"
    outside = tmp_path / "outside-root"
    root.rename(outside)
    make_dir_link(root, outside)
    with pytest.raises(CrewLogError):
        _unit_dir()


def test_a_changed_data_home_is_checked_afresh_by_the_next_pass(tmp_path, monkeypatch):
    _warm()
    first = _unit_dir()
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "other-home"))
    second = _unit_dir()
    assert second != first
    assert str(second).startswith(str((tmp_path / "other-home").resolve()))


def test_a_context_copied_during_a_pass_checks_afresh_after_it_ends(tmp_path):
    _warm()
    with resolved_pass():
        lg.crew_log_dir(lg.KIND_SESSION, UNIT)
        copied = contextvars.copy_context()
    directory = data_home() / "crew-log" / "sessions"
    outside = tmp_path / "outside-copied"
    directory.rename(outside)
    make_dir_link(directory, outside)
    with pytest.raises(CrewLogError):
        copied.run(_unit_dir)
