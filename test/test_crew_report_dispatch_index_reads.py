"""A crew report decodes what was appended since its last one, not the crew's whole log.

Each answer is pinned to a full pass's, the one ``emit_crew._crew_thread`` must give."""

from __future__ import annotations

import json
import threading
from typing import Any

import pytest

from kiro_crew import crew_log as lg
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.crew_log import CrewLog, emit, emit_crew
from kiro_crew.crew_log.schema import Entry
from kiro_crew.testing.wait import default_timeout

CREW = "qa"
WORKER_UNIT = "unit:chat-9-worker"
#: Dispatches seeded, each followed by one report (main decodes all 600+ per report).
ITEMS = 300
#: Records one steady report may decode: what was appended since, plus the point's own.
PER_REPORT_BOUND = 16


@pytest.fixture(autouse=True)
def _isolated(_floor_monkeypatch):
    _floor_monkeypatch.setenv(emit.CREW_LOG_ENV, "1")
    emit.reset_caches()
    yield
    emit.reset_caches()


@pytest.fixture
def decoded(monkeypatch) -> "list[int]":
    """Records ``iter_from`` walks decode (not the append's bounded anchor check)."""
    count = [0]
    walking = threading.local()
    real_decode = Entry.__dict__["from_dict"].__func__
    real_iter_from = CrewLog.iter_from

    def counted(cls, raw):
        if getattr(walking, "depth", 0):
            count[0] += 1
        return real_decode(cls, raw)

    def iter_from(self, *args, **kwargs):
        mine = int(self.path == lg.crew_log_path(lg.KIND_CREW, CREW))  # this crew's walks
        walking.depth = getattr(walking, "depth", 0) + mine
        try:
            yield from real_iter_from(self, *args, **kwargs)
        finally:
            walking.depth -= mine

    monkeypatch.setattr(Entry, "from_dict", classmethod(counted))
    monkeypatch.setattr(CrewLog, "iter_from", iter_from)
    return count


def _item(i: int) -> str:
    return f"wi_{i:05d}"


def _seed() -> None:
    worker = CrewLog.create(lg.KIND_SESSION, WORKER_UNIT, owner=CREW, agent="kirocrew")
    for turn in range(1, 4):
        worker.append("turn/started", {"turn": turn, "actor": "user", "depth": 0}, src="gateway")
    crew = CrewLog.create(lg.KIND_CREW, CREW)
    ref = lg.Ref(lg.KIND_SESSION, WORKER_UNIT, 1, 3)
    for i in range(ITEMS):
        sent = {"item": _item(i), "target": {"kind": "session", "slot": "chat-9-worker"}}
        seq = crew.append(emit.CREW_DISPATCH, sent, src=emit.crew_src(CREW)).seq
        crew.append(
            emit.CREW_REPORT,
            {"item": _item(i), "status": "progress"},
            src="gateway",
            thread=seq,
            ref=ref,
        )


def _report(item: str) -> int:
    return emit.on_crew_report(CREW, {"item": item, "status": "progress"}, cite_unit=WORKER_UNIT)


def _lines() -> "list[dict[str, Any]]":
    path = lg.crew_log_path(lg.KIND_CREW, CREW)
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()[1:] if line]


def _full_pass_thread(seq: int, item: str) -> "int | None":
    """The newest dispatch for *item* below *seq*, from a plain json read of the file."""
    sent = (e for e in _lines() if e["type"] == emit.CREW_DISPATCH and e["seq"] < seq)
    return max((e["seq"] for e in sent if e["data"].get("item") == item), default=None)


def _thread_of(seq: int) -> "int | None":
    return next(entry for entry in _lines() if entry["seq"] == seq).get("thread")


def test_a_steady_report_decodes_a_bounded_number_of_records(decoded):
    _seed()
    _report(_item(ITEMS - 1))  # a process's first report for this crew may read it whole
    per_report: list[int] = []
    for item in (_item(ITEMS - 2), _item(0), "wi_never_dispatched") * 5:
        decoded[0] = 0
        seq = _report(item)
        per_report.append(decoded[0])
        assert seq > 0
        assert _thread_of(seq) == _full_pass_thread(seq, item), item
    assert max(per_report) <= PER_REPORT_BOUND, (
        f"records decoded per report {per_report}; the crew log holds {2 * ITEMS}+ entries "
        f"and a report should decode only what was appended since the last one"
    )


def test_a_redispatch_written_through_another_handle_is_found(decoded):
    """Another process's dispatch is an entry after the point, read like any other."""
    _seed()
    _report(_item(3))
    other = CrewLog.open(lg.KIND_CREW, CREW)
    sent = {"item": _item(7), "target": {"kind": "crew", "name": "b"}}
    anchor = other.append(emit.CREW_DISPATCH, sent, src=emit.crew_src(CREW)).seq
    del other
    decoded[0] = 0
    seq = _report(_item(7))
    assert _thread_of(seq) == anchor, "the newest dispatch, not the seeded one"
    assert decoded[0] <= PER_REPORT_BOUND


def test_reports_at_once_each_thread_onto_the_full_pass_dispatch(decoded):
    """Ten reports to one crew at once: each lands on its own dispatch, none reads it whole."""
    _seed()
    _report(_item(ITEMS - 1))
    items = [_item(ITEMS - 2 - k) for k in range(5)] + [_item(k) for k in range(5)]
    barrier = threading.Barrier(len(items), timeout=default_timeout())
    seqs: "dict[str, int]" = {}

    def worker(item: str) -> None:
        barrier.wait()
        seqs[item] = _report(item)

    decoded[0] = 0
    threads = [threading.Thread(target=worker, args=(item,)) for item in items]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=default_timeout())
        assert not thread.is_alive(), "a report did not finish"
    assert sorted(seqs) == sorted(items)
    for item, seq in seqs.items():
        assert _thread_of(seq) == _full_pass_thread(seq, item), item
    assert decoded[0] <= len(items) * PER_REPORT_BOUND


def test_a_cut_or_a_restart_makes_the_next_report_read_the_whole_file_once(decoded):
    """A raised cut count says committed bytes changed; a fresh process holds no index."""
    from kiro_crew.crew_log.store_cuts import _write_cuts, read_cuts

    _seed()
    _report(_item(1))
    directory = lg.crew_log_path(lg.KIND_CREW, CREW).parent
    _write_cuts(directory, int(read_cuts(directory) or 0) + 2)
    decoded[0] = 0
    seq = _report(_item(0))
    assert _thread_of(seq) == 1
    assert 2 * ITEMS <= decoded[0] < 4 * ITEMS, "one whole pass, not a remembered index"
    emit_crew._dispatch_indexes.clear()  # what a restart does to this process
    assert _thread_of(_report(_item(0))) == 1


@pytest.mark.parametrize("renamed", ["wi_renamed_longer", _item(6)])
def test_a_rewritten_prefix_is_read_whole_again(renamed):
    """Bytes moved under the point, or a kept dispatch rewritten at the same length."""
    _seed()
    _report(_item(2))
    path = lg.crew_log_path(lg.KIND_CREW, CREW)
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace(f'"{_item(5)}"', f'"{renamed}"', 1), encoding="utf-8")
    seq = _report(_item(5))
    assert seq > 0, "the report must land, unthreaded, as a whole pass leaves it"
    assert _thread_of(seq) is None


def test_a_log_replaced_during_a_resumed_walk_is_read_whole(monkeypatch):
    _seed()
    _report(_item(2))
    path, real = lg.crew_log_path(lg.KIND_CREW, CREW), emit._walk_dispatches

    def replaced_first(log, start, resume, *rest):  # a newer dispatch now names wi_00005
        if resume is not None:
            new = path.read_text(encoding="utf-8").replace(f'"{_item(6)}"', f'"{_item(5)}"', 1)
            path.with_suffix(".new").write_text(new, encoding="utf-8")
            replace_with_retry(path.with_suffix(".new"), path)
        return real(log, start, resume, *rest)

    monkeypatch.setattr(emit, "_walk_dispatches", replaced_first)
    seq = _report(_item(5))
    assert _thread_of(seq) == _full_pass_thread(seq, _item(5)) != _full_pass_thread(13, _item(5))


def test_an_index_past_its_item_cap_answers_a_miss_from_disk(monkeypatch, decoded):
    monkeypatch.setattr(emit, "_MAX_INDEXED_ITEMS", 8)
    _seed()
    _report(_item(ITEMS - 1))
    decoded[0] = 0
    seq = _report(_item(ITEMS - 2))
    assert _thread_of(seq) == _full_pass_thread(seq, _item(ITEMS - 2))
    assert decoded[0] <= PER_REPORT_BOUND
    assert len(next(iter(emit_crew._dispatch_indexes.values())).newest) == 8
    decoded[0] = 0
    seq = _report(_item(0))
    assert _thread_of(seq) == _full_pass_thread(seq, _item(0)) == 1
    assert decoded[0] >= 2 * ITEMS, "a dropped item is answered by a whole pass"
