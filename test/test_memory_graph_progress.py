"""The status file a memory graph layout build keeps while it runs."""

from __future__ import annotations

import itertools
import json
import os
import sqlite3
from pathlib import Path

import numpy as np
import pytest

from kiro_crew import memory_graph_layout as gl
from kiro_crew import memory_graph_names as graph_names
from kiro_crew import memory_graph_progress as gp

DIM = 16
ROWS = 120
#: An attempt tag as the service writes it: ``<pid>.<16 hex>``.
TAG = "4242.00112233445566ff"


def _store(path: Path, vectors: bool = True) -> list[str]:
    """A store of :data:`ROWS` experiences with text, and vectors unless
    *vectors* is false; returns the texts."""
    rng = np.random.default_rng(5)
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE episodic_memories (
            id TEXT PRIMARY KEY, text TEXT, embedding BLOB, tags TEXT DEFAULT '[]',
            is_deleted INTEGER DEFAULT 0
        );
        CREATE TABLE semantic_memory (
            key TEXT PRIMARY KEY, value_json TEXT, embedding BLOB, is_deleted INTEGER DEFAULT 0
        );
        """)
    texts = [f"walrus migration note {i}" for i in range(ROWS)]
    for i, text in enumerate(texts):
        axis = i % 2
        v = np.zeros(DIM, np.float32)
        v[axis] = 1.0
        v += 0.05 * rng.standard_normal(DIM).astype(np.float32)
        db.execute(
            "INSERT INTO episodic_memories (id, text, embedding) VALUES (?, ?, ?)",
            (f"walrus-{i}", text, v.tobytes() if vectors else None),
        )
    db.commit()
    db.close()
    return texts


class _Recorded(gp.BuildProgress):
    """A status writer on a clock that moves a second per look, so every
    change is due; it keeps a copy of the file after each write, and the
    count of titles committed to *built* at that moment."""

    def __init__(self, path: Path, built: Path | None = None) -> None:
        ticks = itertools.count()
        super().__init__(path, clock=lambda: float(next(ticks)))
        self.seen: list[str] = []
        self.committed: list[int] = []
        self._built = built

    def _write(self) -> None:
        super()._write()
        assert self.path is not None
        self.seen.append(self.path.read_text())
        if self._built is not None:
            self.committed.append(_titles_committed(self._built))


def _titles_committed(built: Path) -> int:
    """Rows another connection sees in the built file's ``redacted`` table."""
    try:
        db = sqlite3.connect(f"file:{built}?mode=ro", uri=True)
    except sqlite3.Error:
        return 0
    try:
        return int(db.execute("SELECT COUNT(*) FROM redacted").fetchone()[0])
    except sqlite3.Error:
        return 0
    finally:
        db.close()


def test_a_build_reports_each_phase_in_order_and_its_share_inside_the_long_ones(
    tmp_path, monkeypatch
):
    store = tmp_path / "memory.db"
    texts = _store(store)
    out = tmp_path / "built.sqlite"
    # Small chunks, so the counted phases report several shares on a small store.
    monkeypatch.setattr(gl, "READ_CHUNK", 16)
    monkeypatch.setattr(gl, "REDACT_CHUNK", 25)
    monkeypatch.setattr(graph_names, "ROWS_TOLD", 16)
    progress = _Recorded(gp.progress_path(out), out)

    gl.build_sidecar(store, out, progress)

    states = [json.loads(raw) for raw in progress.seen]
    phases = [s["phase"] for s in states]
    # The load phase is the build child's, before the build itself.
    build_phases = gp.PHASES[1:]
    assert list(dict.fromkeys(phases)) == list(build_phases)
    assert all(s["rows"] == ROWS for s in states)
    # The read counts row reads over its three passes; the others count memories
    # (every row here has a vector, so the link phase counts them all too).
    totals = {
        gp.PHASE_READ: ROWS * gl.READ_PASSES,
        # Two passes: the rows' terms, then the topics.
        gp.PHASE_NAME: 2 * ROWS,
        gp.PHASE_LINK: ROWS,
        gp.PHASE_SAVE: ROWS,
        # Two passes: the texts read, then redacted.
        gp.PHASE_TITLES: 2 * ROWS,
    }
    assert set(totals) == gp.COUNTED - {gp.PHASE_LOAD}
    for phase in build_phases:
        mine = [s for s in states if s["phase"] == phase]
        if phase in gp.COUNTED:
            done = [s["done"] for s in mine]
            # The link phase moves once per topic, and this store has few.
            assert len(set(done)) >= (2 if phase == gp.PHASE_LINK else 3), (phase, done)
            assert done == sorted(done) and done[0] == 0
            assert all(s["total"] == totals[phase] for s in mine)
            # Each counted phase ends at its whole, the last partial chunk included.
            assert done[-1] == totals[phase], (phase, done)
        else:
            assert mine == [{"phase": phase, "rows": ROWS}]
    # Naming moves while the rows' terms are read, before any topic is named.
    naming = [s["done"] for s in states if s["phase"] == gp.PHASE_NAME]
    assert any(0 < d < ROWS for d in naming), naming
    # The texts read count before any title is redacted.
    titles = [s["done"] for s in states if s["phase"] == gp.PHASE_TITLES]
    assert ROWS in titles and titles.index(ROWS) > 0
    # The redaction pass ends at its total, and only once its titles are committed.
    assert states[-1] == {
        "phase": gp.PHASE_TITLES,
        "rows": ROWS,
        "done": 2 * ROWS,
        "total": 2 * ROWS,
    }
    whole = [i for i, st in enumerate(states) if st == states[-1]]
    # Every node's id and label, committed. The redaction cache starts empty in
    # each test (conftest_resets_memory_graph._forget_memory_graph_redactions).
    assert all(progress.committed[i] == 2 * ROWS for i in whole)
    assert all(
        progress.committed[i] == 0
        for i, st in enumerate(states)
        if st["phase"] == gp.PHASE_TITLES and st["done"] < 2 * ROWS
    )
    # Numbers and a phase id only: no memory text, id or path.
    for raw in progress.seen:
        assert set(json.loads(raw)) <= {"phase", "rows", "done", "total"}
        assert "walrus" not in raw and str(tmp_path) not in raw
        assert not any(t in raw for t in texts)


def test_the_read_is_not_whole_until_its_names_scan_is_over_at_an_exact_chunk_multiple(
    tmp_path, monkeypatch
):
    store = tmp_path / "memory.db"
    _store(store)
    # 120 rows read three times is 360 row reads: exactly nine chunks of 40.
    monkeypatch.setattr(gl, "READ_CHUNK", 40)
    status = gp.progress_path(tmp_path / "built.sqlite")
    progress = _Recorded(status)
    inside: list[dict] = []
    real = gl.mentions

    def mentions(texts):
        # The read's last work: what a poll sees while it runs.
        inside.append(gp.read_progress(status))
        return real(texts)

    monkeypatch.setattr(gl, "mentions", mentions)
    gl.read_store(store, progress)

    assert inside[0]["phase"] == gp.PHASE_READ
    assert inside[0]["total"] == ROWS * gl.READ_PASSES
    assert inside[0]["done"] < inside[0]["total"]
    assert gp.read_progress(status)["done"] == ROWS * gl.READ_PASSES


def test_a_store_with_no_vectors_reads_once_and_its_read_ends_at_its_whole(tmp_path, monkeypatch):
    store = tmp_path / "memory.db"
    _store(store, vectors=False)
    monkeypatch.setattr(gl, "READ_CHUNK", 16)
    progress = _Recorded(gp.progress_path(tmp_path / "built.sqlite"))

    gl.read_store(store, progress)

    reads = [json.loads(raw) for raw in progress.seen]
    assert {r["total"] for r in reads} == {ROWS}
    assert reads[-1]["done"] == ROWS


def test_writes_inside_a_phase_wait_and_only_the_end_call_writes_the_whole(tmp_path):
    now = [0.0]
    path = tmp_path / "status"
    progress = gp.BuildProgress(path, clock=lambda: now[0])
    progress.phase(gp.PHASE_TITLES, total=100, rows=100)

    def done_on_disk() -> int:
        return json.loads(path.read_text())["done"]

    assert done_on_disk() == 0
    now[0] = 0.1
    progress.advance(10)
    assert done_on_disk() == 0
    now[0] = 0.1 + gp.WRITE_EVERY_SECS
    progress.advance(20)
    assert done_on_disk() == 20
    # Reaching the total, even when due, stops one short: the work may still run.
    now[0] += gp.WRITE_EVERY_SECS
    progress.advance(100)
    assert done_on_disk() == 99
    progress.end()
    assert done_on_disk() == 100
    # A phase change is written at once.
    progress.phase(gp.PHASE_SAVE)
    assert json.loads(path.read_text()) == {"phase": gp.PHASE_SAVE, "rows": 100}


def test_a_failed_write_clears_the_old_status_and_a_later_one_lands(tmp_path, monkeypatch):
    import kiro_crew.atomic_write as aw

    path = tmp_path / "status"
    real = aw.replace_with_retry
    fails = iter([False, True])

    def flaky(src, dst, **kw):
        if next(fails, False):
            raise PermissionError("held by another handle")
        real(src, dst, **kw)

    monkeypatch.setattr(aw, "replace_with_retry", flaky)
    progress = gp.BuildProgress(path)
    progress.phase(gp.PHASE_READ, total=10, rows=10)
    progress.phase(gp.PHASE_GROUP)  # this write fails; the build goes on
    # The read is over: its status goes rather than stand for a phase that ended.
    assert not path.exists()
    assert gp.read_progress(path) == {}
    progress.phase(gp.PHASE_LINK, total=10)
    assert gp.read_progress(path) == {"phase": gp.PHASE_LINK, "rows": 10, "done": 0, "total": 10}


def test_a_write_is_staged_under_the_attempts_own_name(tmp_path, monkeypatch):
    import kiro_crew.atomic_write as aw
    from kiro_crew.memory_graph_files import building_name, is_graph_layout_file

    status = gp.progress_path(tmp_path / building_name(TAG))
    staged: list[Path] = []
    real = aw.replace_with_retry

    def record(src, dst, **kw):
        staged.append(Path(src))
        real(src, dst, **kw)

    monkeypatch.setattr(aw, "replace_with_retry", record)
    progress = gp.BuildProgress(status)
    progress.phase(gp.PHASE_GROUP, rows=3)
    assert staged == [gp.staging_path(status)]
    assert is_graph_layout_file((staged[0].name,))
    progress.remove()
    assert sorted(tmp_path.iterdir()) == []


@pytest.mark.skipif(not hasattr(os, "symlink") or os.name == "nt", reason="needs POSIX symlinks")
def test_a_stage_that_is_a_link_or_stale_never_writes_another_file(tmp_path):
    victim = tmp_path / "victim"
    victim.write_text("keep me")
    status = tmp_path / "status"
    stage = gp.staging_path(status)
    os.symlink(victim, stage)
    progress = gp.BuildProgress(status)
    progress.phase(gp.PHASE_GROUP, rows=3)
    assert victim.read_text() == "keep me"
    assert gp.read_progress(status) == {"phase": gp.PHASE_GROUP, "rows": 3}
    assert not stage.exists() and not stage.is_symlink()


def test_a_failed_publish_leaves_no_stage(tmp_path, monkeypatch):
    import kiro_crew.atomic_write as aw

    def refuse(_src, _dst, **_kw):
        raise PermissionError("held by another handle")

    monkeypatch.setattr(aw, "replace_with_retry", refuse)
    status = tmp_path / "status"
    gp.BuildProgress(status).phase(gp.PHASE_GROUP, rows=3)
    assert sorted(tmp_path.iterdir()) == []


def test_the_status_file_is_written_by_rename_never_in_place(tmp_path):
    path = tmp_path / "status"
    progress = gp.BuildProgress(path, clock=itertools.count().__next__)
    progress.phase(gp.PHASE_READ, total=10, rows=10)
    first = path.stat().st_ino
    progress.advance(5)
    assert path.stat().st_ino != first
    assert gp.read_progress(path) == {"phase": "read", "rows": 10, "done": 5, "total": 10}


@pytest.mark.parametrize(
    "content",
    [
        b'{"phase": "read", "rows": 12',  # cut off mid-write
        b"",
        b"not json",
        b"[1, 2]",
        b'{"phase": "sleeping", "rows": 3}',
        b'{"phase": "read"}',
        b'{"phase": "read", "rows": -1}',
        b'{"phase": "read", "rows": true}',
        b'{"phase": "read", "rows": "12"}',
        b'{"phase": "read", "rows": 1, "pad": "' + b"x" * 2000 + b'"}',
    ],
)
def test_a_cut_off_or_foreign_status_file_reads_as_no_progress(tmp_path, content):
    path = tmp_path / "status"
    path.write_bytes(content)
    assert gp.read_progress(path) == {}
    assert gp.share(gp.read_progress(path)) is None


def test_a_missing_status_file_reads_as_no_progress(tmp_path):
    assert gp.read_progress(tmp_path / "absent") == {}
    assert gp.share(gp.read_progress(tmp_path / "absent")) is None


def test_the_share_of_a_whole_build_only_grows_and_stays_below_one(tmp_path, monkeypatch):
    store = tmp_path / "memory.db"
    _store(store)
    out = tmp_path / "built.sqlite"
    monkeypatch.setattr(gl, "READ_CHUNK", 16)
    monkeypatch.setattr(gl, "REDACT_CHUNK", 25)
    progress = _Recorded(gp.progress_path(out))

    # The build child's load phase first, as the child writes it.
    progress.phase(gp.PHASE_LOAD, total=4)
    for done in range(1, 5):
        progress.advance(done)
    progress.end()
    gl.build_sidecar(store, out, progress)

    seen = [gp.share(json.loads(raw)) for raw in progress.seen]
    shares = [s for s in seen if s is not None]
    assert len(shares) == len(seen)
    assert shares[0] == 0.0
    assert all(a <= b for a, b in zip(shares, shares[1:])), shares
    assert len(set(shares)) > len(gp.PHASES)
    # The top only once the titles are committed: the last write, and no other.
    assert shares[-1] == gp.TOP < 1
    assert gp.TOP not in shares[:-1]


def test_the_last_titles_short_of_their_whole_stay_below_the_top():
    # A 23,015-node store's last update before the titles' end call.
    nodes = 23_015
    last = gp.share({"phase": "titles", "rows": nodes, "done": 2 * nodes - 1, "total": 2 * nodes})
    assert last is not None and last < gp.TOP
    whole = gp.share({"phase": "titles", "rows": nodes, "done": 2 * nodes, "total": 2 * nodes})
    assert whole == gp.TOP


def test_a_phase_with_no_count_adds_nothing_until_the_next_begins():
    read_whole = gp.share({"phase": "read", "rows": 9, "done": 27, "total": 27})
    assert gp.share({"phase": "group", "rows": 9}) == read_whole
    # The name phase begins where grouping's whole span ends.
    name_start = gp.share({"phase": "name", "rows": 9, "done": 0, "total": 18})
    assert name_start is not None and read_whole is not None
    assert name_start - read_whole == pytest.approx(gp.TOP * gp.SPANS["group"], abs=2e-4)
    # A count in a phase that has none is not read as one.
    assert gp.share({"phase": "group", "rows": 9, "done": 5, "total": 9}) == read_whole


def test_each_pass_of_the_read_moves_the_bar_by_its_own_share():
    rows = 100

    def at(done: int, total: int = 3 * rows) -> float:
        value = gp.share({"phase": "read", "rows": rows, "done": done, "total": total})
        assert value is not None
        return value

    span = gp.TOP * gp.SPANS["read"]
    first, second, third = gp.PASS_SHARES["read"]
    assert at(rows) - at(0) == pytest.approx(span * first, abs=2e-4)
    assert at(2 * rows) - at(rows) == pytest.approx(span * second, abs=2e-4)
    assert at(3 * rows) - at(2 * rows) == pytest.approx(span * third, abs=2e-4)
    # A store with no vectors is read once: its one pass fills the read evenly.
    assert at(rows // 2, rows) - at(0, rows) == pytest.approx(span / 2, abs=2e-4)


def test_the_chain_load_counts_each_file_its_identity_reads(monkeypatch):
    from kiro_crew import memory_graph_redact as graph_redact

    # As in a fresh build child: the identity not read yet in this process.
    monkeypatch.setattr(graph_redact, "_identity", None)
    told: list[int] = []
    graph_redact.warm(told.append)
    assert told == list(range(1, len(graph_redact.chain_files()) + 1))
    first = graph_redact.chain_identity()
    # Read once: a later look tells nothing and answers the same.
    assert graph_redact.chain_identity(told.append) == first
    assert len(told) == len(graph_redact.chain_files())


def test_the_load_starts_the_bar_at_zero_and_its_import_is_one_step_at_its_end():
    files = 88

    def at(done: int) -> float:
        value = gp.share({"phase": "load", "rows": 0, "done": done, "total": files})
        assert value is not None
        return value

    span = gp.TOP * gp.SPANS["load"]
    assert at(0) == 0.0
    # The files read take their measured share of the span, evenly.
    assert at(files // 2) == pytest.approx(span * gp.LOAD_FILES_SHARE / 2, abs=2e-4)
    assert at(files - 1) < span * gp.LOAD_FILES_SHARE + 1e-4
    # The end call (after the import) gives the whole span: the read's start.
    assert at(files) == gp.share({"phase": "read", "rows": 9, "done": 0, "total": 27})


@pytest.mark.parametrize(
    "state, read",
    [
        # Counts are kept only in a counted phase; a counted phase whose counts
        # do not check says nothing.
        ({"phase": "group", "rows": 9, "done": 1, "total": 9}, {"phase": "group", "rows": 9}),
        ({"phase": "read", "rows": 9, "done": 10, "total": 9}, {}),
        ({"phase": "read", "rows": 9, "done": 3}, {}),
        ({"phase": "name", "rows": 9}, {}),
        (
            {"phase": "titles", "rows": 9, "done": 3, "total": 9, "text": "secret"},
            {"phase": "titles", "rows": 9, "done": 3, "total": 9},
        ),
    ],
)
def test_the_reader_passes_on_only_what_the_phase_has(tmp_path, state, read):
    path = tmp_path / "status"
    path.write_text(json.dumps(state))
    assert gp.read_progress(path) == read


def test_the_status_file_is_named_after_its_build_and_kept_out_of_backups():
    from kiro_crew.memory_graph_files import building_name, is_graph_layout_file

    status = gp.progress_path(Path("/store") / building_name(TAG))
    assert status.name == building_name(TAG) + "-progress"
    assert is_graph_layout_file((status.name,))


@pytest.mark.parametrize(
    "name",
    [
        "graph_layout.sqlite-progress",
        "graph_layout.sqlite-progress.tmp",
        "notes-progress",
        # The two status suffixes take only the tag the service writes.
        ".graph_layout.sqlite.mine.building-progress",
        ".graph_layout.sqlite.42.building-progress.tmp",
        ".graph_layout.sqlite.42.00112233445566FF.building-progress",
        ".graph_layout.sqlite.x42.00112233445566ff.building-progress",
    ],
)
def test_a_progress_name_that_is_no_build_attempts_stays_in_backups(name):
    from kiro_crew.memory_graph_files import is_graph_layout_file

    assert not is_graph_layout_file((name,))
    assert not is_graph_layout_file(("memory_stores", "alice", name))
