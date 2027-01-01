"""``build_reuse_standing.Standing``: what a loop keeps from one pass to the next.

A pass keeps a file's answer under the file's identity, so the next pass reads the file
again only when its identity moved. A pass drops every answer it did not ask. A file too
young to prove a later rewrite by its times is never kept, so a rewrite of the same size
within one timestamp tick cannot be answered from an earlier pass. Only a block that
names it keeps the approved set, so every other block reads it on every ask.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew import build_reuse, build_reuse_standing
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.build_reuse_standing import Standing

#: A time far enough past every file these tests write that none is young.
DAY_NS = 86_400 * 1_000_000_000
#: The Standing's clock for a test that builds a file's identity by hand.
NOW_NS = 1_800_000_000 * 1_000_000_000
QUESTION = build_reuse.APP_RECORD


def _reader(path: Path):
    reads: list[Path] = []

    def read() -> object:
        reads.append(path)
        return json.loads(path.read_text(encoding="utf-8"))

    return reads, read


def _ask(standing: Standing, path: Path, read) -> object:
    with standing.asking():
        return build_reuse.reuse_file(QUESTION, path, read, weight=lambda _: 1)


@pytest.fixture(autouse=True)
def posix_standing(_floor_monkeypatch):
    """Every host checks the branch that keeps answers unless a test selects Windows."""
    _floor_monkeypatch.setattr(build_reuse_standing, "_CTIME_IS_CREATION", False, raising=False)


@pytest.fixture
def a_day_later(monkeypatch):
    """The Standing's clock a day past the files the test writes."""
    real = build_reuse_standing.time.time_ns
    monkeypatch.setattr(
        build_reuse_standing, "time", SimpleNamespace(time_ns=lambda: real() + DAY_NS)
    )


def test_an_unchanged_file_is_read_once_over_many_passes(tmp_path, a_day_later):
    path = tmp_path / "record.json"
    path.write_text('{"enabled": true}', encoding="utf-8")
    reads, read = _reader(path)
    standing = Standing(frozenset({QUESTION}))

    for _ in range(3):
        assert _ask(standing, path, read) == {"enabled": True}
        standing.end_pass()

    assert len(reads) == 1


def test_windows_reads_an_unchanged_file_on_every_pass(tmp_path, a_day_later, monkeypatch):
    path = tmp_path / "record.json"
    path.write_text('{"enabled": true}', encoding="utf-8")
    reads, read = _reader(path)
    standing = Standing(frozenset({QUESTION}))
    monkeypatch.setattr(build_reuse_standing, "_CTIME_IS_CREATION", True, raising=False)

    for _ in range(3):
        assert _ask(standing, path, read) == {"enabled": True}
        standing.end_pass()

    assert len(reads) == 3
    assert not standing._answers
    assert not standing._asked
    assert standing._weight == 0


def test_a_file_larger_than_the_weight_bound_is_not_kept(tmp_path, a_day_later, monkeypatch):
    path = tmp_path / "record.json"
    path.write_text('{"value": 1}', encoding="utf-8")
    reads, read = _reader(path)
    standing = Standing(frozenset({QUESTION}))
    monkeypatch.setattr(build_reuse_standing, "MAX_KEPT_WEIGHT", path.stat().st_size - 1)

    for _ in range(2):
        _ask(standing, path, read)
        standing.end_pass()

    assert len(reads) == 2


def test_a_refused_answer_leaves_no_asked_row(tmp_path, a_day_later, monkeypatch):
    path = tmp_path / "record.json"
    path.write_text('{"value": 1}', encoding="utf-8")
    _, read = _reader(path)
    standing = Standing(frozenset({QUESTION}))
    monkeypatch.setattr(build_reuse_standing, "MAX_KEPT_WEIGHT", path.stat().st_size - 1)

    _ask(standing, path, read)

    assert not standing._answers
    assert not standing._asked


def test_a_file_replaced_while_it_is_read_is_not_kept(tmp_path, a_day_later):
    path = tmp_path / "record.json"
    path.write_text('{"value": 1}', encoding="utf-8")
    replacement = tmp_path / "replacement.json"
    replacement_value = {"value": "x" * 4096}
    replacement.write_text(json.dumps(replacement_value), encoding="utf-8")
    reads = 0

    def read() -> object:
        nonlocal reads
        reads += 1
        if replacement.exists():
            replace_with_retry(replacement, path)
        return json.loads(path.read_text(encoding="utf-8"))

    standing = Standing(frozenset({QUESTION}))

    assert _ask(standing, path, read) == replacement_value
    assert not standing._answers
    assert not standing._asked
    assert standing._weight == 0
    assert standing._refused == 0

    standing.end_pass()
    assert _ask(standing, path, read) == replacement_value
    assert reads == 2


def test_a_standing_overflow_is_logged_once(tmp_path, a_day_later, monkeypatch, caplog):
    path = tmp_path / "record.json"
    path.write_text('{"value": 1}', encoding="utf-8")
    _, read = _reader(path)
    standing = Standing(frozenset({QUESTION}))
    monkeypatch.setattr(build_reuse_standing, "MAX_KEPT_WEIGHT", path.stat().st_size - 1)

    with caplog.at_level(logging.INFO, logger=build_reuse_standing.__name__):
        for _ in range(3):
            _ask(standing, path, read)
            standing.end_pass()

    # Only this test's Standing, which ends its passes on this thread.
    messages = [
        record.getMessage()
        for record in caplog.records
        if record.name == build_reuse_standing.logger.name
        and record.thread == threading.get_ident()
        and record.getMessage().startswith("1 read(s) of a pass were not kept")
    ]
    assert len(messages) == 1
    assert "keeping them would pass the bound" in messages[0]
    assert "total size" in messages[0]
    assert str(build_reuse_standing.MAX_KEPT) in messages[0]
    assert str(build_reuse_standing.MAX_KEPT_WEIGHT) in messages[0]


def test_a_rewritten_file_is_read_on_the_next_pass(tmp_path, a_day_later):
    path = tmp_path / "record.json"
    path.write_text('{"enabled": true}', encoding="utf-8")
    reads, read = _reader(path)
    standing = Standing(frozenset({QUESTION}))
    _ask(standing, path, read)
    standing.end_pass()

    path.write_text('{"enabled": false}', encoding="utf-8")

    assert _ask(standing, path, read) == {"enabled": False}
    assert len(reads) == 2


@pytest.mark.parametrize(
    "mtime_age_ns, ctime_age_ns, computes, identity_looks",
    [
        pytest.param(0, 0, 2, 0, id="written-now"),
        pytest.param(DAY_NS, 0, 2, 0, id="changed-now-with-an-old-mtime"),
        pytest.param(0, DAY_NS, 2, 0, id="an-mtime-of-now"),
        pytest.param(DAY_NS, DAY_NS, 1, 1, id="a-day-old"),
    ],
)
def test_an_answer_for_a_young_file_is_never_kept(
    monkeypatch, mtime_age_ns, ctime_age_ns, computes, identity_looks
):
    """A rewrite of the same size within one timestamp tick keeps the file's identity,
    so an identity whose times are that young proves nothing about the next ask."""
    monkeypatch.setattr(build_reuse_standing, "time", SimpleNamespace(time_ns=lambda: NOW_NS))
    identity = build_reuse.FileIdentity(
        1, 2, 17, NOW_NS - mtime_age_ns, NOW_NS - ctime_age_ns, 1, 0
    )
    key = (QUESTION, "/an/app/installed.json", identity)
    identity_reads: list[str] = []

    def current_identity(path: str):
        identity_reads.append(path)
        return identity

    monkeypatch.setattr(build_reuse, "file_identity", current_identity)
    calls: list[int] = []
    standing = Standing(frozenset({QUESTION}))

    for _ in range(2):
        standing.answer(key, lambda: calls.append(1), weight=lambda _: 1)

    assert len(calls) == computes
    assert len(identity_reads) == identity_looks
    if computes == 2:
        assert not standing._asked


def test_a_pass_drops_what_it_did_not_ask(tmp_path, a_day_later):
    first, second = tmp_path / "first.json", tmp_path / "second.json"
    for path in (first, second):
        path.write_text("{}", encoding="utf-8")
    first_reads, read_first = _reader(first)
    second_reads, read_second = _reader(second)
    standing = Standing(frozenset({QUESTION}))
    _ask(standing, first, read_first)
    _ask(standing, second, read_second)
    standing.end_pass()

    _ask(standing, first, read_first)  # the second file is not asked this pass
    standing.end_pass()
    _ask(standing, first, read_first)
    _ask(standing, second, read_second)

    assert (len(first_reads), len(second_reads)) == (1, 2)


def test_an_answer_past_the_count_bound_is_not_kept(tmp_path, a_day_later, monkeypatch):
    first, second = tmp_path / "first.json", tmp_path / "second.json"
    for path in (first, second):
        path.write_text("{}", encoding="utf-8")
    first_reads, read_first = _reader(first)
    second_reads, read_second = _reader(second)
    standing = Standing(frozenset({QUESTION}))
    monkeypatch.setattr(build_reuse_standing, "MAX_KEPT", 1)
    _ask(standing, first, read_first)
    _ask(standing, second, read_second)
    assert standing._refused == 1
    standing.end_pass()

    _ask(standing, first, read_first)
    _ask(standing, second, read_second)

    assert (len(first_reads), len(second_reads)) == (1, 2)


def test_a_question_it_does_not_name_is_read_on_every_ask(tmp_path, a_day_later):
    path = tmp_path / "app.json"
    path.write_text("{}", encoding="utf-8")
    reads, read = _reader(path)
    standing = Standing(frozenset({build_reuse.APP_MANIFEST}))

    for _ in range(2):
        _ask(standing, path, read)
        standing.end_pass()

    assert len(reads) == 2


def test_only_a_block_that_names_it_keeps_the_approved_set(tmp_path):
    path = tmp_path / "grants.json"
    path.write_text("{}", encoding="utf-8")
    reads, read = _reader(path)

    with build_reuse.one_build(opt_in=True):
        for _ in range(2):
            build_reuse.reuse_file(build_reuse.APP_GRANTS, path, read, weight=lambda _: 1)

    assert len(reads) == 2


def test_the_threads_of_one_pass_ask_at_once(tmp_path, a_day_later):
    paths = [tmp_path / f"app-{i}.json" for i in range(8)]
    for path in paths:
        path.write_text("{}", encoding="utf-8")
    standing = Standing(frozenset({QUESTION}))
    reads: list[Path] = []
    lock = threading.Lock()
    start = threading.Barrier(len(paths))

    def read_one(path: Path) -> None:
        def read() -> object:
            with lock:
                reads.append(path)
            return {}

        start.wait(timeout=30)
        for _ in range(20):
            _ask(standing, path, read)

    threads = [threading.Thread(target=read_one, args=(path,), daemon=True) for path in paths]
    for thread in threads:
        thread.start()
    # One deadline for them all, well inside the test's own timeout. A stuck thread is a
    # daemon, so it cannot keep the worker alive after the failure.
    deadline = time.monotonic() + 30
    for thread in threads:
        thread.join(timeout=max(0.0, deadline - time.monotonic()))
    if any(thread.is_alive() for thread in threads):
        pytest.fail("harness: a reading thread did not finish")

    assert sorted(reads) == sorted(paths)
