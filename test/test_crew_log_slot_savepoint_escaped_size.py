"""A slot fold state written in a non-Latin script keeps its savepoint.

A state kept plain while its UTF-8 bytes stay under half the 2 MiB cap is not safe: the
kernel writes the payload with ``json.dumps(..., ensure_ascii=True)``, so every
two-byte UTF-8 character (Cyrillic, Greek, Hebrew, Arabic, accented Latin) becomes a
six-byte ``\\uXXXX`` escape: three times its UTF-8 size. A Russian-language board whose
state is 0.7 to 1 MiB of UTF-8 would be stored plain, escape past the cap, and the kernel
would refuse the file. Nothing would be written, so every restart would fold the slot from
its first record, and every eager pass after the write is owed would serialize the whole
state again only to be refused.

Real store, real read path. Counted: entries one read after a restart takes from the log,
and the savepoint writes the kernel store is asked for. No clocks.
"""

from __future__ import annotations

import itertools
import json
from typing import Any

import pytest

from kiro_crew import crew_log as lg
from kiro_crew import session_ledger
from kiro_crew.crew_log import CrewLog
from kiro_crew.crew_log import checkpoint as savepoints
from kiro_crew.crew_log import eager as crew_log_eager
from kiro_crew.crew_log import emit as crew_log_emit
from kiro_crew.crew_log import projection as crew_log
from kiro_crew.crew_log.projection_readers import _slot_units_for_fold
from kiro_crew.projection import MAX_PAYLOAD_BYTES
from kiro_crew.projection import checkpoint as kernel_checkpoint

SLOT = "member-russian-board"
UNIT = "acp-russian-board"
#: 45 items with a 9,000-character Russian acceptance note each: about 810 KB of state
#: as UTF-8 (under the 1 MiB plain threshold), about 2.4 MB once the kernel escapes it.
#: Each entry stays under the 64 KB entry ceiling (the log escapes it the same way).
ITEMS = 45
NOTE_CHARS = 9_000
_RUSSIAN = (
    "Проверить, что сборка проходит на чистой машине, тесты зелёные, "
    "документация обновлена и запрос на слияние описывает изменение. "
)


@pytest.fixture(autouse=True)
def _home(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    _floor_monkeypatch.setenv("KIROCREW_CREW_LOG", "1")
    _floor_monkeypatch.setattr(crew_log_eager, "note_commit", lambda *a, **k: None)
    from kiro_crew.crew_log import store as crew_log_store

    ticks = itertools.count(1_700_000_000_000, 1_000)
    _floor_monkeypatch.setattr(
        crew_log_store, "now_ms", lambda: next(ticks)  # flake-ok: a fixed clock pin
    )
    crew_log_emit.reset_caches()
    crew_log_eager.stop_for_tests()
    crew_log.forget_slot_folds()
    yield
    for handle in _handles.values():
        handle.release_ownership()
    _handles.clear()
    crew_log.forget_slot_folds()
    crew_log_emit.reset_caches()


_handles: "dict[str, CrewLog]" = {}


def _note(n: int) -> str:
    text = f"Пункт {n}. " + _RUSSIAN * (NOTE_CHARS // len(_RUSSIAN) + 1)
    return text[:NOTE_CHARS]


def _work(item_id: str, **fields: Any) -> None:
    data = {"slot": SLOT, "actor": "conductor", "by": SLOT, "action": "create"}
    data.update(item_id=item_id, title=f"задача {item_id}", **fields)
    _handles[UNIT].append("work/recorded", data, src="gateway")
    session_ledger.note_work_unit_recorded(SLOT, UNIT)


def _russian_board() -> None:
    _handles[UNIT] = CrewLog.create(lg.KIND_SESSION, UNIT, owner="owner", agent="lead", slot=SLOT)
    for n in range(ITEMS):
        _work(f"item-{n}", acceptance={"spec": _note(n)})


def _read() -> Any:
    units = _slot_units_for_fold(SLOT, "work")
    return crew_log.fold_slot_warm("work", units, slot=SLOT).state


def _payload() -> "dict[str, Any] | None":
    path = savepoints.slot_checkpoint_path(lg.KIND_SESSION, UNIT, "work")
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def _entries_read_by(monkeypatch, read) -> int:
    count = [0]
    real = CrewLog.iter_from

    def counted(self, *args, **kwargs):
        for entry in real(self, *args, **kwargs):
            count[0] += 1
            yield entry

    with monkeypatch.context() as patched:
        patched.setattr(CrewLog, "iter_from", counted)
        read()
    return count[0]


def _state_sizes() -> "tuple[int, int]":
    """The board state's UTF-8 size and its size once escaped as the kernel writes it."""
    state = crew_log.fold_slot_checkpoint("work", (UNIT,), slot=SLOT).state
    plain = json.dumps(state, ensure_ascii=False)
    return len(plain.encode("utf-8")), len(json.dumps(plain))


def test_a_russian_board_keeps_its_savepoint_across_a_restart(_floor_monkeypatch):
    """Red on the pin: no savepoint file, and the restart reads every entry again."""
    _floor_monkeypatch.setattr(savepoints, "MIN_ADVANCE_ENTRIES", 2)
    _russian_board()
    utf8, escaped = _state_sizes()
    assert utf8 < MAX_PAYLOAD_BYTES // 2 < MAX_PAYLOAD_BYTES < escaped, (utf8, escaped)

    _read()
    written = _payload() is not None

    crew_log.forget_slot_folds()  # a gateway restart
    read_after_restart = _entries_read_by(_floor_monkeypatch, _read)

    assert (
        read_after_restart <= savepoints.MIN_ADVANCE_ENTRIES
    ), f"the restart re-read {read_after_restart} entries; savepoint written: {written}"
    path = savepoints.slot_checkpoint_path(lg.KIND_SESSION, UNIT, "work")
    assert path.stat().st_size <= MAX_PAYLOAD_BYTES
    assert _read() == crew_log.fold_slot_checkpoint("work", (UNIT,), slot=SLOT).state


def test_a_russian_board_savepoint_is_written_once_within_the_cadence(_floor_monkeypatch):
    """Red on the pin: each warm pass after the write is owed asks the store again.

    The default 256-entry cadence: once a write is owed, a refused one would leave the cell
    claiming nothing on disk, so the next pass would owe it again and re-encode the whole
    state. Counted as the writes the kernel store is asked to make over ten passes, fewer
    than the cadence, so a written savepoint is not owed again inside them.
    """
    _russian_board()
    filler = [
        {"type": "turn/started", "data": {"turn": n + 1, "actor": "user", "depth": 0}}
        for n in range(savepoints.MIN_ADVANCE_ENTRIES)
    ]
    _handles[UNIT].append_many(filler, src="gateway")
    _read()  # the cold fold, past the cadence: the write is owed here
    assert _payload() is not None, "the cold fold wrote no savepoint"

    asked: list[str] = []
    real_save = kernel_checkpoint.DirectoryCheckpointStore.save

    def counted_save(self, store, savepoint):
        asked.append(savepoint.key)
        return real_save(self, store, savepoint)

    _floor_monkeypatch.setattr(kernel_checkpoint.DirectoryCheckpointStore, "save", counted_save)
    passes = 10
    assert passes < savepoints.MIN_ADVANCE_ENTRIES
    for n in range(passes):
        _work(f"later-{n}", acceptance={"spec": "ок"})
        _read()

    assert (
        asked.count("work") == 0
    ), f"{asked.count('work')} more savepoint writes in {passes} passes"
