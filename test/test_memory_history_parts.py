"""A recent-history read asks the hardened reader only about the days that moved."""

from __future__ import annotations

import os
from datetime import date, datetime, timedelta, timezone

import pytest

from kiro_crew import atomic_write, history_settled, memory
from kiro_crew import memory_history_parts as parts
from kiro_crew import platform_compat_dirs
from kiro_crew.memory import MemoryStore
from kiro_crew.memory_files import LocalMemoryFiles
from kiro_crew.security import gate_state

pytestmark = pytest.mark.skipif(os.name == "nt", reason="nothing is kept on Windows")

_TODAY = date(2026, 6, 30)
_AGES = (0, 3, 13, 40, 60, 65)
_LOOK_BACK = 70


def _name(age: int) -> str:
    return f"{_TODAY - timedelta(days=age)}.md"


@pytest.fixture
def store(tmp_path, monkeypatch) -> MemoryStore:
    """A store of a few day files, read as if they had been written long ago."""
    store = MemoryStore(workspace=tmp_path / "home" / "ws")
    store.init()
    for age in _AGES:
        text = f"# {age}\n" + "\n#### 10:00 UTC\nentry café\n" * 3
        (store._history_dir / _name(age)).write_text(text, encoding="utf-8")
    written = max(os.lstat(path).st_ctime_ns for path in store._history_dir.iterdir())
    monkeypatch.setattr(history_settled, "now_ns", lambda: written + 10**13)
    return store


def _window(store: MemoryStore, today: date = _TODAY, days: int = 14) -> str:
    return store._read_recent_history_uncached(days, today, lookback_days=_LOOK_BACK)


def _read(store: MemoryStore, *window) -> list[str]:
    """The files one read asks for; its text must be what asking for every file gives."""
    asked: list[str] = []
    guarded = store._guarded_entry
    store._guarded_entry = lambda path: asked.append(path.name) or guarded(path)
    try:
        text = _window(store, *window)
    finally:
        del store._guarded_entry
    with pytest.MonkeyPatch.context() as every:
        every.setattr(parts.WindowRead, "given", lambda *_: None)
        same = text == _window(MemoryStore(workspace=store._workspace), *window) != ""
    assert same  # a report on long texts takes minutes
    return asked


def test_a_second_read_asks_for_no_file(store, monkeypatch) -> None:
    assert _read(store) == [_name(age) for age in _AGES]
    assert _read(store) == []
    rows: list[str] = []
    monkeypatch.setattr(
        parts, "file_row", lambda path, row=parts.file_row: rows.append(path) or row(path)
    )
    _window(store)
    assert len(rows) == _LOOK_BACK  # one for each day it covers, whatever else the folder holds
    assert _read(store, _TODAY, 50) == [_name(40)]
    assert _read(store) == _read(store, _TODAY, 50) == []


def _rewrite(path, _tmp) -> None:
    """Another text of the same size, with the old modification time."""
    before = path.stat()
    path.write_text(path.read_text(encoding="utf-8").replace("entry", "ENTRY"), encoding="utf-8")
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert path.stat()[6:9:2] == before[6:9:2]


def _link(path, tmp) -> None:
    path.rename(tmp / "moved")  # rename-ok: the test swap
    path.symlink_to(tmp / "moved")


@pytest.mark.parametrize("age", [0, 40])
@pytest.mark.parametrize(
    ("change", "refused"),
    [(_rewrite, 0), (_link, 1), (lambda path, tmp: os.link(path, tmp / "second"), 1)],
)
def test_a_changed_day_is_asked_for_alone(store, tmp_path, change, refused, age) -> None:
    _read(store)
    change(store._history_dir / _name(age), tmp_path)
    assert _read(store) == [_name(age)]
    assert _read(store) == [_name(age)] * refused


def test_a_new_day_moves_two_files_to_another_tier(store) -> None:
    _read(store)
    (store._history_dir / _name(3)).unlink()
    (store._history_dir / _name(-1)).write_text("# new", encoding="utf-8")
    assert _read(store, _TODAY + timedelta(days=1)) == [_name(-1), _name(13), _name(60)]


def test_an_append_has_its_own_day_read_again(store, monkeypatch) -> None:
    monkeypatch.setattr(memory, "memory_now", lambda: datetime(2026, 6, 30, tzinfo=timezone.utc))
    _read(store)
    store.append_history("ONE_MORE")
    assert _read(store) == [_name(0)]
    assert "ONE_MORE" in _window(store)


@pytest.mark.parametrize(
    ("owner", "name", "value"),
    [
        (gate_state, "canonical_gate_state", lambda: ("another policy",)),
        (gate_state, "canonical_gate_state", lambda: 1 / 0),
        (gate_state, "gate_state_decides", lambda path: False),
        (parts, "file_row", lambda path: os.lstat(f"{path}/")),
        (atomic_write, "on_event_loop", lambda: True),
    ],
)
def test_without_the_proof_every_file_is_asked_for(store, monkeypatch, owner, name, value) -> None:
    _read(store)
    monkeypatch.setattr(owner, name, value)
    assert set(_read(store)) >= {_name(age) for age in _AGES}


def test_a_file_written_just_before_the_read_is_not_kept(store, monkeypatch) -> None:
    (store._history_dir / _name(3)).write_text("# again", encoding="utf-8")
    changed = os.lstat(store._history_dir / _name(3)).st_ctime_ns
    for more, asked in ((0, True), (1, True), (1, False)):
        began = changed + history_settled.SETTLED_NS + more
        monkeypatch.setattr(history_settled, "now_ns", lambda: began)
        assert (_name(3) in _read(store)) is asked


def test_a_file_replaced_while_it_is_read_is_asked_for_again(store, tmp_path, monkeypatch) -> None:
    real = LocalMemoryFiles._read_entry_bytes

    def replaced_after(self, path):
        data = real(self, path)
        if path.name == _name(3):
            _rewrite(path, tmp_path)
        return data

    with monkeypatch.context() as racing:
        racing.setattr(LocalMemoryFiles, "_read_entry_bytes", replaced_after)
        _window(store)
    assert _read(store) == [_name(3)]


def test_a_link_above_the_store_has_every_file_asked_for_again(store, tmp_path) -> None:
    """The reader allows such a link, and the policy judges the path it leads to."""
    _read(store)
    _link(tmp_path / "home", tmp_path)
    assert _read(store) == [_name(age) for age in _AGES]
    assert _read(store) == []


def test_a_signature_takes_one_name_past_its_limit(store, monkeypatch) -> None:
    monkeypatch.setattr(memory, "_HISTORY_SIGNATURE_MAX_ENTRIES", 3)
    read, taken = platform_compat_dirs.read_directory, []
    monkeypatch.setattr(
        platform_compat_dirs, "read_directory", lambda *asked: taken.extend(read(*asked)) or taken
    )
    assert store._history_signature() is None
    assert len(taken) == 4


def _grow(store: MemoryStore, *ages: int, text: str = "x" * 1_500_000) -> None:
    """Long days with a short first entry. Two of them fit."""
    for age in ages:
        entries = f"# d\n\n#### 10:00 UTC\na\n\n#### 11:00 UTC\n{text}"
        (store._history_dir / _name(age)).write_text(entries, encoding="utf-8")


def test_past_the_limit_the_newest_texts_stay(store) -> None:
    _grow(store, 0, 3, 13)
    _read(store)
    assert _read(store) == _read(store) == [_name(13)]
    _grow(store, 3, text="\U0001f680" * 1_100_000)  # four bytes each: too long alone
    _read(store)
    assert _read(store) == [_name(3)]


def test_a_text_no_window_asks_for_any_more_makes_room(store) -> None:
    _grow(store, 3)
    (store._history_dir / _name(40)).write_text("x" * 1_500_000, encoding="utf-8")
    _read(store)
    later = _TODAY + timedelta(days=12)
    _grow(store, -12)
    assert _read(store, later) == [_name(-12), _name(3), _name(13)]
    assert _read(store, later) == []


def test_keys_and_rows_count(store, monkeypatch) -> None:
    monkeypatch.setattr(parts, "_MAX_KEPT_BYTES", 1_700)  # of some 700 for each day
    _read(store)
    assert len(_read(store)) == 4


def test_a_read_begun_under_another_policy_adds_nothing(store, monkeypatch) -> None:
    late = parts.WindowRead(store, _name(0))
    monkeypatch.setattr(gate_state, "canonical_gate_state", lambda: ("another policy",))
    _read(store)
    assert late.given(_name(0), "text") is None
    late.keep(_name(0), "text", "of the first policy")
    assert _read(store) == []


def test_a_refused_root_gives_nothing_with_parts_kept(store, monkeypatch) -> None:
    _read(store)
    monkeypatch.setattr(LocalMemoryFiles, "_read_root_guard", lambda self: False)
    assert _window(store) == ""
