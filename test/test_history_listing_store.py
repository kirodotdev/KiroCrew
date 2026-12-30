"""The saved transcript heads: what a start reuses, what it checks, and what never lands in them.

``history_listing_store`` keeps the listing index's rows and the tab ids on disk. A start
must list exactly what the transcripts say while opening only the changed ones, a deleted
or a private chat must not be in the file, a chain must never be joined on the file's
word, and a file that is damaged or built by other code must cost one read of the
transcripts and nothing else. Every budget here is a call count.
"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import history_listing_index, history_listing_memo, history_listing_store
from kiro_crew.history import ConversationLog
from kiro_crew.history_files import ARCHIVE_SEGMENT_DELIMITER, _archive_dir
from kiro_crew.history_listing_index import RECONCILE_SECS, SAVE_SECS, SessionListingIndex
from kiro_crew.history_listing_store import heads_path, load
from kiro_crew.history_search import SessionCatalogProjection
from kiro_crew.shared_crew import owner

_BASE_NS = 1_700_000_000 * 10**9
_TAB = "aaaaaaaaaaaa"
_OTHER_TAB = "bbbbbbbbbbbb"


@pytest.fixture(autouse=True)
def _no_listing_memo(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    # The scan's whole-listing memo would answer the comparison scan from before it.
    _floor_monkeypatch.setattr(history_listing_memo, "TTL_SECS", 0.0)


def _write(path: Path, seconds: int, *rows: dict[str, Any], **meta: Any) -> None:
    line = {"_type": "metadata", "created_at": "2026-01-01T00:00:00+00:00", **meta}
    path.write_text("".join(json.dumps(r) + "\n" for r in (line, *rows)), encoding="utf-8")
    stamp = _BASE_NS + seconds * 10**9
    os.utime(path, ns=(stamp, stamp))


def _said(text: str) -> dict[str, Any]:
    return {"role": "user", "content": text, "ts": "2026-01-01T00:00:01+00:00"}


@pytest.fixture
def home(tmp_path: Path) -> Path:
    d = tmp_path / "sessions"
    d.mkdir()
    _write(d / "dashboard_chat-1-1.jsonl", 1, title="Titled", tab_id="t1", folder_id="f1")
    _write(d / "dashboard_chat-2-2.jsonl", 2, _said("a first question"), tab_id="t2")
    _write(d / "dashboard_chat-3-3.jsonl", 3)
    _write(d / "slack_1700000000.000100.jsonl", 4, _said("from a channel"), title="Channel")
    _write(d / "dashboard_chat-4-4.jsonl", 5, title="Caf\u00e9 \u2603", tab_id="t4", closed=True)
    return d


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _log(home: Path) -> SimpleNamespace:
    """A log as a new process has it: empty caches, its reconciles run by the test."""
    log = ConversationLog(base_dir=home)
    clock, jobs = _Clock(), []
    log._listing_index = SessionListingIndex(log, clock=clock, submit=jobs.append)
    return SimpleNamespace(log=log, index=log._listing_index, clock=clock, jobs=jobs)


def _saved(home: Path) -> SimpleNamespace:
    env = _log(home)
    env.log.list_sessions_indexed()
    assert env.log.save_listing_index() is True
    return env


@pytest.fixture
def row_reads(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The stem of every transcript a listing row was read from."""
    read: list[str] = []
    real = SessionCatalogProjection._listing_row

    def counted(self: Any, path: str, key: str, entry: Any) -> Any:
        read.append(key)
        return real(self, path, key, entry)

    monkeypatch.setattr(SessionCatalogProjection, "_listing_row", counted)
    return read


@pytest.fixture
def line_reads(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The key of every metadata line read outside a listing row."""
    read: list[str] = []

    def count(name: str) -> None:
        real = getattr(ConversationLog, name)

        def counted(self: Any, key: str) -> Any:
            read.append(key)
            return real(self, key)

        monkeypatch.setattr(ConversationLog, name, counted)

    count("_read_metadata_status")
    count("first_line_status")
    return read


def _scan(home: Path) -> list[dict]:
    return ConversationLog(base_dir=home).list_sessions()


# --------------------------------------------------------------- the next start


def test_the_next_start_lists_the_same_rows_and_opens_nothing(home: Path, row_reads) -> None:
    _saved(home)
    del row_reads[:]
    env = _log(home)
    rows = env.log.list_sessions_indexed()
    assert row_reads == []
    assert rows == _scan(home)
    scan = ConversationLog(base_dir=home)
    assert {r["key"]: env.log.listing_has_messages(r["key"]) for r in rows} == {
        r["key"]: scan.has_messages(r["key"]) for r in rows
    }


def test_only_what_changed_since_is_read_again(home: Path, row_reads) -> None:
    _saved(home)
    writer = ConversationLog(base_dir=home)
    # A metadata write restores the file's mtime, so only the rest of its identity moves.
    before = (home / "dashboard_chat-1-1.jsonl").stat().st_mtime
    writer.set_title("dashboard:chat-1-1", "Renamed")
    assert (home / "dashboard_chat-1-1.jsonl").stat().st_mtime == before
    writer.append("dashboard:chat-2-2", "user", "one more")
    _write(home / "dashboard_chat-9-9.jsonl", 9, title="New")
    (home / "dashboard_chat-3-3.jsonl").unlink()
    del row_reads[:]

    rows = _log(home).log.list_sessions_indexed()

    assert sorted(row_reads) == ["dashboard_chat-1-1", "dashboard_chat-2-2", "dashboard_chat-9-9"]
    titles = {r["key"]: r["title"] for r in rows}
    assert titles["dashboard_chat-1-1"] == "Renamed"
    assert "dashboard_chat-3-3" not in titles
    assert rows == _scan(home)


def test_a_write_between_the_load_and_the_build_is_seen(home: Path) -> None:
    _saved(home)
    env = _log(home)
    assert len(env.index.saved.rows()) == 5
    env.log.set_title("dashboard:chat-1-1", "Renamed")
    titles = {r["key"]: r["title"] for r in env.log.list_sessions_indexed()}
    assert titles["dashboard_chat-1-1"] == "Renamed"


def test_a_rebuild_reads_the_transcripts_not_the_file(home: Path, row_reads) -> None:
    """A rebuild is due because the index lost track of this process's own writes."""
    _saved(home)
    env = _log(home)
    env.log.list_sessions_indexed()
    assert row_reads.count("dashboard_chat-1-1") == 1  # the first process's own build
    env.index._rebuild_due = True
    del row_reads[:]
    env.log.list_sessions_indexed()
    assert len(row_reads) == 5


def test_a_stopped_build_keeps_the_saved_rows_for_the_next_one(home: Path, row_reads) -> None:
    _saved(home)
    env = _log(home)
    assert env.log.warm_listing_index(lambda: True) is False
    del row_reads[:]
    assert env.log.list_sessions_indexed() == _scan(home)
    assert row_reads.count("dashboard_chat-1-1") == 1  # the comparison scan


# ------------------------------------------------------------- what is never in it


def test_a_private_chat_is_not_in_the_file_and_is_listed_from_its_transcript(
    home: Path, row_reads
) -> None:
    _write(home / "dashboard_chat-6-6.jsonl", 6, title="Hush", memory_mode="incognito")
    _write(home / "dashboard_chat-7-7.jsonl", 7, _said("Whisper"), memory_mode="temporary")
    # Its mode cannot be known, and its row lists as persistent under its first message.
    broken = home / "dashboard_chat-8-8.jsonl"
    broken.write_text("{not json\n" + json.dumps(_said("Murmur")) + "\n", encoding="utf-8")
    _saved(home)
    text = heads_path(home).read_text(encoding="ascii")
    for word in ("Hush", "Whisper", "Murmur", "chat-6-6", "chat-7-7", "chat-8-8"):
        assert word not in text
    assert "Titled" in text

    del row_reads[:]
    rows = _log(home).log.list_sessions_indexed()
    assert sorted(row_reads) == ["dashboard_chat-6-6", "dashboard_chat-7-7", "dashboard_chat-8-8"]
    assert rows == _scan(home)


def test_a_chat_that_became_private_leaves_the_file_at_the_next_save(home: Path) -> None:
    env = _saved(home)
    env.log.update_metadata("dashboard:chat-1-1", {"memory_mode": "incognito"})
    assert env.log.save_listing_index() is True
    assert "Titled" not in heads_path(home).read_text(encoding="ascii")


def test_the_owners_name_is_filled_in_on_load(home: Path, monkeypatch) -> None:
    monkeypatch.setattr(owner, "owner_name", lambda **_kw: "First Name")
    _saved(home)
    assert "First Name" not in heads_path(home).read_text(encoding="ascii")
    monkeypatch.setattr(owner, "owner_name", lambda **_kw: "Second Name")
    rows = _log(home).log.list_sessions_indexed()
    assert rows == _scan(home)
    names = {
        r["key"]: r["attribution"]["creator"]["display"]["name"]
        for r in rows
        if r["key"].startswith("dashboard_")
    }
    assert set(names.values()) == {"Second Name"}


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits")
def test_the_file_is_owner_only(home: Path) -> None:
    _saved(home)
    assert stat.S_IMODE(heads_path(home).stat().st_mode) == 0o600


# --------------------------------------------------------------------- deletes


def test_a_permanent_delete_takes_the_entry_off_the_disk_at_once(home: Path) -> None:
    env = _saved(home)
    assert env.log.delete_session("dashboard:chat-1-1") is True
    raw = heads_path(home).read_bytes()
    assert b"Titled" not in raw and b"chat-1-1" not in raw
    # The other entries still count.
    assert sorted(load(home)) == [
        "dashboard_chat-2-2",
        "dashboard_chat-3-3",
        "dashboard_chat-4-4",
        "slack_1700000000.000100",
    ]
    assert _log(home).log.list_sessions_indexed() == _scan(home)


def test_a_delete_during_a_save_is_not_written_back(home: Path, monkeypatch) -> None:
    """The save took the row while the transcript was there; the delete waits for it."""
    env = _log(home)
    env.log.list_sessions_indexed()
    waited: list[bool] = []
    real_forget = history_listing_store.forget
    real_write = history_listing_store.atomic_write

    def write(path: Path, payload: bytes, **kwargs: Any) -> None:
        assert b"Titled" in payload
        # The delete's own order: unlink, journal, then the entry.
        (home / "dashboard_chat-1-1.jsonl").unlink()
        waited.append(history_listing_store._write_lock.locked())
        real_write(path, payload, **kwargs)

    monkeypatch.setattr(history_listing_store, "atomic_write", write)
    assert env.log.save_listing_index() is True
    assert waited == [True]
    real_forget(home, ["dashboard_chat-1-1"])
    assert b"Titled" not in heads_path(home).read_bytes()


def test_a_chat_another_process_deleted_is_not_written(home: Path) -> None:
    env = _log(home)
    env.log.list_sessions_indexed()
    (home / "dashboard_chat-1-1.jsonl").unlink()
    assert env.log.save_listing_index() is True
    assert "dashboard_chat-1-1" not in load(home)


def test_a_file_that_cannot_be_cut_is_removed(home: Path, monkeypatch) -> None:
    _saved(home)

    def refuse(*_a: Any, **_kw: Any) -> Any:
        raise PermissionError("read-only")

    monkeypatch.setattr(history_listing_store, "open", refuse, raising=False)
    history_listing_store.forget(home, ["dashboard_chat-1-1"])
    assert not heads_path(home).exists()


def test_a_dropped_file_stays_away_during_the_deletes_and_comes_back_with_the_next_save(
    home: Path,
) -> None:
    env = _saved(home)
    history_listing_store.drop(home)
    assert not heads_path(home).exists()
    history_listing_store.drop(home)  # there is none any more
    assert env.log.delete_session("dashboard:chat-1-1") is True
    assert not heads_path(home).exists()
    assert env.log.save_listing_index() is True
    assert "dashboard_chat-1-1" not in load(home) and len(load(home)) > 1


def test_forgetting_an_unknown_chat_leaves_the_file_alone(home: Path) -> None:
    _saved(home)
    before = heads_path(home).read_bytes()
    history_listing_store.forget(home, ["dashboard_chat-1", "chat-1-1", "nope"])
    assert heads_path(home).read_bytes() == before
    history_listing_store.forget(home / "gone", ["x"])


# -------------------------------------------------------------- damage and forgery


def _lines(home: Path) -> list[bytes]:
    return heads_path(home).read_bytes().split(b"\n")


def _entry(home: Path, stem: str) -> tuple[int, list[Any]]:
    for i, line in enumerate(_lines(home)[1:-1], start=1):
        entry = json.loads(line)
        if entry[0] == stem:
            return i, entry
    raise AssertionError(f"no entry for {stem}")


def _forge(home: Path, stem: str, **changes: Any) -> None:
    """Change fields of *stem*'s entry, keeping the file well formed."""
    names = ("stem", "stamp", "has_messages", "tab_id", "size", "row")
    i, entry = _entry(home, stem)
    for name, value in changes.items():
        entry[names.index(name)] = value
    lines = _lines(home)
    lines[i] = json.dumps(entry).encode()
    heads_path(home).write_bytes(b"\n".join(lines))


def _swap_row(home: Path) -> None:
    _forge(home, "dashboard_chat-1-1", row=_entry(home, "dashboard_chat-2-2")[1][5])


_DAMAGE = {
    "empty": lambda home: heads_path(home).write_bytes(b""),
    "not json": lambda home: heads_path(home).write_bytes(b"\x00garbage\n"),
    "cut short": lambda home: heads_path(home).write_bytes(b"\n".join(_lines(home)[:-2])),
    "a torn line": lambda home: heads_path(home).write_bytes(
        heads_path(home).read_bytes().replace(b'"Titled"', b'"Tit')
    ),
    "a stamp of the wrong type": lambda home: _forge(
        home, "dashboard_chat-1-1", stamp=["1", 2, 3, 4]
    ),
    "a charge below its size": lambda home: _forge(home, "dashboard_chat-1-1", size=0),
    "another chat's row": _swap_row,
    "a private row": lambda home: _forge(
        home,
        "dashboard_chat-1-1",
        row={**_entry(home, "dashboard_chat-1-1")[1][5], "memory_mode": "incognito"},
    ),
    "nested past the parser": lambda home: heads_path(home).write_bytes(b"[" * 200_000),
}


@pytest.mark.parametrize("damage", sorted(_DAMAGE))
def test_a_damaged_file_costs_one_read_of_the_transcripts(
    home: Path, row_reads, damage: str
) -> None:
    _saved(home)
    _DAMAGE[damage](home)
    assert load(home) == {}
    del row_reads[:]
    rows = _log(home).log.list_sessions_indexed()
    assert len(row_reads) == 5
    assert rows == _scan(home)


def test_a_file_from_other_row_code_is_not_used(home: Path, monkeypatch) -> None:
    _saved(home)
    assert len(load(home)) == 5
    monkeypatch.setattr(history_listing_store, "_ROW_RULES", "0.0.0:1")
    assert load(home) == {}


@pytest.mark.parametrize("saved_on", [False, True])
def test_a_file_saved_with_the_runtime_fabric_the_other_way_is_not_used(
    home: Path, monkeypatch, saved_on: bool
) -> None:
    """The two say who opened a chat another chat made in two ways."""
    _write(home / "dashboard_chat-9-9.jsonl", 9, _said("go"), created_by="dashboard:chat-1-1")
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1" if saved_on else "0")
    _saved(home)
    assert len(load(home)) == 6
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0" if saved_on else "1")
    assert load(home) == {}
    assert _log(home).log.list_sessions_indexed() == _scan(home)


def test_the_row_rules_move_with_the_build_and_with_every_row_module(monkeypatch) -> None:
    before = history_listing_store._row_rules()
    assert before == history_listing_store._ROW_RULES
    package = Path(history_listing_store.__file__).parent
    for name in history_listing_store._ROW_MODULES:
        assert (package / name).is_file(), name
    monkeypatch.setattr(history_listing_store, "__version__", "0.0.0")
    assert history_listing_store._row_rules() != before


@pytest.mark.skipif(os.name == "nt", reason="POSIX links and pipes")
def test_a_link_or_a_pipe_in_its_place_is_not_read(home: Path, tmp_path: Path) -> None:
    _saved(home)
    path = heads_path(home)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.write_bytes(path.read_bytes())
    path.unlink()
    path.symlink_to(elsewhere)
    assert load(home) == {}
    history_listing_store.forget(home, ["dashboard_chat-1-1"])
    assert not path.is_symlink() and b"Titled" in elsewhere.read_bytes()
    os.mkfifo(path)
    assert load(home) == {}


def test_a_file_over_its_bound_is_neither_read_nor_kept(home: Path, monkeypatch) -> None:
    env = _saved(home)
    monkeypatch.setattr(history_listing_store, "MAX_FILE_BYTES", 64)
    assert load(home) == {}
    env.log.set_title("dashboard:chat-1-1", "Renamed")
    assert env.log.save_listing_index() is False
    assert not heads_path(home).exists()


# --------------------------------------------------------------------- chains


def _chain_home(home: Path) -> None:
    _write(home / "dashboard_chat-5-5.jsonl", 11, _said("part one"), tab_id=_TAB)
    _write(home / "dashboard_chat-6-6.jsonl", 12, _said("part two"), tab_id=_TAB)
    _write(home / "dashboard_chat-7-7.jsonl", 13, _said("someone else"), tab_id=_OTHER_TAB)


def _texts(log: ConversationLog, key: str) -> list[str]:
    return [m["content"] for m in log.read_messages_chained(key)]


def test_a_chain_is_built_from_the_file_and_checks_only_its_members(home: Path, line_reads) -> None:
    _chain_home(home)
    _saved(home)
    del line_reads[:]
    log = _log(home).log
    # One file, whose own line said which tab it is: nothing else is read.
    assert log.chained_keys("dashboard:chat-1-1") == ["dashboard:chat-1-1"]
    assert set(line_reads) == {"dashboard:chat-1-1"}
    del line_reads[:]
    assert _texts(log, "dashboard:chat-6-6") == ["part one", "part two"]
    assert set(line_reads) == {"dashboard:chat-5-5", "dashboard:chat-6-6"}
    del line_reads[:]
    log.chained_keys("dashboard:chat-6-6")
    assert "dashboard:chat-5-5" not in line_reads


def test_a_forged_tab_id_never_joins_another_chat(home: Path) -> None:
    _chain_home(home)
    _saved(home)
    _forge(home, "dashboard_chat-7-7", tab_id=_TAB)
    log = _log(home).log
    assert _texts(log, "dashboard:chat-5-5") == ["part one", "part two"]
    assert _texts(log, "dashboard:chat-7-7") == ["someone else"]


def test_a_forged_tab_id_never_brings_in_the_archive_of_another_chat(home: Path) -> None:
    """Every read of a chain's archived head names the chain the same way."""
    _chain_home(home)
    _saved(home)
    _forge(home, "dashboard_chat-7-7", tab_id=_TAB)
    archive = _archive_dir(home)
    archive.mkdir(parents=True, exist_ok=True)
    stem = f"dashboard_chat-7-7{ARCHIVE_SEGMENT_DELIMITER}20260101-000000"
    rows = ({"reason": "rotate"}, _said("someone else, before"))
    (archive / f"{stem}.jsonl").write_text(
        "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8"
    )
    key = "dashboard:chat-5-5"
    # A log of its own for each: the first read of one settles the chain for the others.
    whole = _log(home).log.read_messages_chained_full(key)
    assert [m["content"] for m in whole] == ["part one", "part two"]
    assert _log(home).log.read_rotated_messages_chained(key) == []
    assert _log(home).log.chain_mid_rotation(key) is False
    assert len(_log(home).log.read_rotated_messages_chained("dashboard:chat-7-7")) == 1


def test_a_forged_tab_id_never_replaces_a_chat_with_another(home: Path) -> None:
    """One saved member that is not the chat asked for is no chain either."""
    _chain_home(home)
    _saved(home)
    _forge(home, "dashboard_chat-1-1", tab_id="")
    _forge(home, "dashboard_chat-7-7", tab_id="t1")
    log = _log(home).log
    assert log.chained_keys("dashboard:chat-1-1") == ["dashboard:chat-1-1"]


def test_a_derivation_reads_every_tab_id_from_the_files(home: Path) -> None:
    """A saved id that hides a member leaves nothing for a chained read to check."""
    _chain_home(home)
    _saved(home)
    _forge(home, "dashboard_chat-5-5", tab_id="")
    rows, keys = _log(home).log.derive_messages_chained_with_keys("dashboard:chat-6-6")
    assert keys == ("dashboard:chat-5-5", "dashboard:chat-6-6")
    assert [m["content"] for m in rows] == ["part one", "part two"]
    with _log(home).log.publication_hold("dashboard:chat-6-6", expected_keys=keys):
        pass


def test_a_tab_id_changed_since_the_save_is_read_from_its_file(home: Path) -> None:
    _chain_home(home)
    _saved(home)
    ConversationLog(base_dir=home).update_metadata("dashboard:chat-7-7", {"tab_id": _TAB})
    log = _log(home).log
    assert len(log.chained_keys("dashboard:chat-5-5")) == 3


# ------------------------------------------------------------------- when it saves


def test_nothing_is_written_before_the_index_is_built_or_when_nothing_changed(
    home: Path, monkeypatch
) -> None:
    env = _log(home)
    assert env.log.save_listing_index() is False
    assert not heads_path(home).exists()
    env.log.list_sessions_indexed()
    assert env.log.save_listing_index() is True
    assert env.log.save_listing_index() is False
    # A start whose transcripts are as the file has them writes nothing either.
    again = _log(home)
    again.log.list_sessions_indexed()
    assert again.log.save_listing_index() is False
    again.log.set_title("dashboard:chat-1-1", "Renamed")
    assert again.log.save_listing_index() is True
    assert load(home)["dashboard_chat-1-1"].row["title"] == "Renamed"


def test_a_reconcile_saves_at_most_every_save_secs_once_asked_to_keep_the_file(
    home: Path, monkeypatch
) -> None:
    writes: list[Path] = []
    real = history_listing_store.atomic_write

    def counted(path: Path, payload: bytes, **kwargs: Any) -> None:
        writes.append(path)
        real(path, payload, **kwargs)

    monkeypatch.setattr(history_listing_store, "atomic_write", counted)

    def reconcile(env: SimpleNamespace, secs: float) -> None:
        env.clock.now += secs
        env.log.list_sessions_indexed()
        while env.jobs:
            env.jobs.pop()()

    reader = _log(home)
    reader.log.list_sessions_indexed()
    reconcile(reader, SAVE_SECS + RECONCILE_SECS)
    assert writes == []  # a process nobody asked to keep the file

    env = _saved(home)
    assert len(writes) == 1
    env.log.set_title("dashboard:chat-1-1", "Renamed")
    reconcile(env, RECONCILE_SECS)
    assert len(writes) == 1
    reconcile(env, SAVE_SECS)
    assert len(writes) == 2
    assert load(home)["dashboard_chat-1-1"].row["title"] == "Renamed"


def test_a_save_does_not_wait_for_a_build(home: Path, monkeypatch) -> None:
    monkeypatch.setattr(history_listing_index, "_SAVE_LOCK_WAIT_SECS", 0.0)
    env = _log(home)
    env.log.list_sessions_indexed()
    with env.index._lock:
        assert env.log.save_listing_index() is False
    assert not heads_path(home).exists()
    assert env.log.save_listing_index() is True


def test_a_failed_write_keeps_the_old_file_and_is_owed(home: Path, monkeypatch) -> None:
    env = _saved(home)
    env.log.set_title("dashboard:chat-1-1", "Renamed")

    def full(*_a: Any, **_kw: Any) -> None:
        raise OSError("disk full")

    with monkeypatch.context() as patched:
        patched.setattr(history_listing_store, "atomic_write", full)
        assert env.log.save_listing_index() is False
    assert load(home)["dashboard_chat-1-1"].row["title"] == "Titled"
    assert env.log.save_listing_index() is True
    assert load(home)["dashboard_chat-1-1"].row["title"] == "Renamed"


def test_the_shutdown_save_keeps_the_rows(home: Path) -> None:
    from kiro_crew.dashboard.chat import save_all_slots_to_history

    env = _log(home)
    env.log.list_sessions_indexed()
    state = SimpleNamespace(
        _slots={},
        conversation_log=env.log,
        _persist_open_slots=lambda: None,
        _persist_context_snapshots=lambda: None,
    )
    save_all_slots_to_history(state)  # type: ignore[arg-type]
    assert len(load(home)) == 5
