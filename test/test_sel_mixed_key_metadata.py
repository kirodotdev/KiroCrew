"""Metadata keys that are not text: what the hash step signs, and what a refused event costs.

The integrity check hashes the PARSED line, where every key is text, so the hash step
signs an event in the form its stored line reads back as. Sorting the event's own keys
raises when int and text keys are mixed (in a batch: every event lost, and the chain
tip left on a hash that never reached the file) and puts int keys in number order
(2, 10) where the check reads text order ("10", "2"). The fixtures and helpers live in
``sel_helpers.py``.
"""

from __future__ import annotations

import atexit
import hashlib
import hmac
import json
import os
from dataclasses import asdict
from pathlib import Path

import pytest
from sel_helpers import (  # noqa: F401 -- fixtures are requested by name
    _fill,
    _make_event,
    reset_singleton,
    small_segments_fixture,
)

from kiro_crew.sel import SecurityEvent, SecurityEventLog
from kiro_crew.sel_filter import render_jsonl

NAN, OTHER_NAN = float("nan"), float("-nan")

#: Keys that are not text, no two of which json writes as one name.
NOT_TEXT = {
    "int-and-text": {"a": 1, 2: "x"},
    "int-2-10": {2: 1, 10: 2},
    "nested-int-2-10": {"m": [{2: 1, 10: 2}]},
    "bool-and-text": {True: 1, "a": 2},
    "none-and-int": {None: 1, 2: 2},
    "float-and-text": {1.5: "x", "1": "y"},
}
#: A key that is not text beside the text json writes for it.
ONE_NAME_TWICE = {
    "int-twin": {2: "first", "2": "second"},
    "bool-twin": {True: "first", "true": "second"},
    "none-twin": {None: "first", "null": "second"},
    "float-twin": {1.5: "first", "1.5": "second"},
    "nested-twin": {"m": [{2: "first", "2": "second"}]},
}
#: What the hash step refuses: one name twice, and a value json cannot write.
REFUSED = {**ONE_NAME_TWICE, "set-value": {"s": {1}}, "int-key-set-value": {2: {1}}}


def _plain_payload(event: SecurityEvent) -> bytes:
    """The sorted dump the hash step has always signed for a text-keyed event."""
    fields = {k: v for k, v in asdict(event).items() if k != "entry_hash"}
    return json.dumps(fields, sort_keys=True).encode()


def _reopened(base: Path) -> SecurityEventLog:
    """The log as a process started later finds it."""
    SecurityEventLog._instance = None
    SecurityEventLog._initialized = False
    return SecurityEventLog(base_dir=base, sync=True)


def _assert_intact(log: SecurityEventLog, total: int | None = None) -> None:
    result = log.verify_integrity(detailed=True)
    assert result.status == "intact", result
    assert result.total == result.valid, result
    assert total is None or result.total == total, result


def _rotate(log: SecurityEventLog, base: Path) -> None:
    """Write past the ``small_segments`` cap, short of what retention would delete."""
    _fill(log, 20)
    closed = [p.name for p in (base / "security_events.d").iterdir() if p.suffix == ".jsonl"]
    assert 1 <= len(closed) <= 3, f"premise: the log rotated and kept every segment: {closed}"


def _row(log: SecurityEventLog, event_id: str) -> list[dict]:
    return [r for r in log.recent(limit=10_000) if r["event_id"] == event_id]


@pytest.mark.parametrize(
    "metadata",
    [
        {},
        {"b": 1, "a": {"z": [1, 2.5, None, True], "y": ("t", 2**70)}},
        {"名前": "值 ü 🙂", "10": 1, "2": 2, "true": 3, "null": 4, "": 5},
        {"f": [0.1, -0.0, 1e308, float("inf"), NAN], "s": "\ud800"},
    ],
)
def test_a_text_keyed_event_hashes_to_the_bytes_it_always_did(
    tmp_path: Path, metadata: dict
) -> None:
    """Every record written so far has text keys only: its hash is the plain sorted
    dump, byte for byte, so the logs on disk verify as they did."""
    log = SecurityEventLog(base_dir=tmp_path, sync=True)
    event = _make_event(metadata=metadata, prev_hash="p" * 64)
    expected = hmac.new(log._hmac_key, _plain_payload(event), hashlib.sha256).hexdigest()
    assert log._compute_hash(event) == expected


@pytest.mark.parametrize("metadata", list(NOT_TEXT.values()), ids=list(NOT_TEXT))
def test_keys_that_are_not_text_verify_through_rotation_and_a_reopen(
    tmp_path: Path, small_segments: None, metadata: dict
) -> None:
    log = SecurityEventLog(base_dir=tmp_path, sync=True)
    log.log(_make_event(event_id="e0"))
    log.log(_make_event(event_id="e1", metadata=metadata))
    log.log(_make_event(event_id="e2"))
    _assert_intact(log, 3)
    stored = (tmp_path / "security_events.jsonl").read_text(encoding="utf-8").splitlines()[1]
    assert json.dumps(json.loads(stored)) == stored, "the line does not read back to itself"
    before = _row(log, "e1")
    _rotate(log, tmp_path)
    _assert_intact(log)
    assert _row(log, "e1") == before
    later = _reopened(tmp_path)
    _assert_intact(later)
    assert _row(later, "e1") == before
    # The export writes each row as the log holds it: the stored line, no more, no fewer.
    for row, stored in later._iter_window_rows():
        assert stored - len(os.linesep) == len(render_jsonl([row]).rstrip("\n"))


def test_a_torn_live_log_holding_such_a_record_is_rewritten_whole(tmp_path: Path) -> None:
    """The prune rewrite copies each parseable line as it is stored."""
    log = SecurityEventLog(base_dir=tmp_path, sync=True)
    log.log(_make_event(event_id="e0"))
    log.log(_make_event(event_id="e1", metadata={"a": 1, 2: "x", 10: "y"}))
    with open(tmp_path / "security_events.jsonl", "ab") as live:
        live.write(b'{"torn": ')
    log.log(_make_event(event_id="e2"))
    assert log.verify_integrity() == (4, 3), "premise: the torn fragment is counted"
    log.prune(keep_days=100_000)
    _assert_intact(log, 3)
    assert _row(_reopened(tmp_path), "e1")[0]["metadata"] == {"a": 1, "2": "x", "10": "y"}


@pytest.mark.parametrize("critical", [False, True])
@pytest.mark.parametrize("metadata", list(REFUSED.values()), ids=list(REFUSED))
def test_a_refused_event_raises_as_before_and_nothing_of_it_is_written(
    tmp_path: Path, small_segments: None, metadata: dict, critical: bool
) -> None:
    """Two keys json writes as one name would read back as one member, a line shorter
    than the one stored; that event still raises what the plain sorted dump raises, as
    does a value json cannot write, and the log is left as it was."""
    log = SecurityEventLog(base_dir=tmp_path, sync=True)
    log.log(_make_event(event_id="e0"))
    live = tmp_path / "security_events.jsonl"
    on_disk, tip = live.read_bytes(), log._last_hash
    event = _make_event(event_id="e1", metadata=metadata)
    with pytest.raises(TypeError) as plain:
        _plain_payload(event)
    with pytest.raises(TypeError) as told:
        log.log(event, critical=critical)
    assert str(told.value) == str(plain.value)
    assert live.read_bytes() == on_disk
    assert log._last_hash == tip
    _rotate(log, tmp_path)
    _assert_intact(log)
    later = _reopened(tmp_path)
    _assert_intact(later)
    assert _row(later, "e1") == []


@pytest.mark.parametrize("metadata", list(REFUSED.values()), ids=list(REFUSED))
def test_a_batch_holding_a_refused_event_leaves_the_tip_on_disk(
    tmp_path: Path, small_segments: None, metadata: dict
) -> None:
    """The batch is lost as before, but the tip stays on the last record written, so
    the next event links to it and the log verifies, also once rotated and reopened."""
    log = SecurityEventLog(base_dir=tmp_path, sync=True)
    log.log(_make_event(event_id="e0"))
    tip = log._last_hash
    batch = [
        _make_event(event_id="e1"),
        _make_event(event_id="e2", metadata=metadata),
        _make_event(event_id="e3"),
    ]
    with pytest.raises(TypeError):
        log._flush_batch(batch)
    assert log._last_hash == tip, "the tip moved onto a record that was never written"
    log.log(_make_event(event_id="e4"))
    _assert_intact(log, 2)
    _rotate(log, tmp_path)
    _assert_intact(log)
    _assert_intact(_reopened(tmp_path))


@pytest.mark.parametrize(
    "metadata", [NOT_TEXT["int-and-text"], ONE_NAME_TWICE["int-twin"]], ids=["mixed", "twin"]
)
def test_the_writer_thread_keeps_the_chain_whole(tmp_path: Path, metadata: dict) -> None:
    """Three events the background writer drains as ONE batch, the odd one in the
    middle: queued before the writer starts, so the batch does not depend on timing."""
    log = SecurityEventLog(base_dir=tmp_path)
    with log._pending_cond:
        log._pending += 3
    for event_id, extra in (("e0", {}), ("e1", metadata), ("e2", {})):
        log._queue.put(_make_event(event_id=event_id, metadata=extra))
    try:
        log._ensure_writer()
        log.flush()
        log.log(_make_event(event_id="e3"))
        written = metadata is NOT_TEXT["int-and-text"]
        _assert_intact(log, 4 if written else 1)
        assert _row(log, "e3"), "the event after the batch was not written"
        assert bool(_row(log, "e1")) == written
    finally:
        # Stop the daemon and drop its exit hook, so neither outlives this test's folder.
        writer = log._writer
        if writer is not None:
            log._queue.put(None)
            writer.join(timeout=10)
        atexit.unregister(log.flush)
    assert writer is not None and not writer.is_alive()


def test_two_nan_keys_are_signed_as_before(tmp_path: Path) -> None:
    """Two NaN keys are two dict keys and one name (``"NaN"``) on disk. No sort raises
    for them, so the event is left to the plain sorted dump it always got."""
    log = SecurityEventLog(base_dir=tmp_path, sync=True)
    event = _make_event(metadata={NAN: "first", OTHER_NAN: "second"}, prev_hash="p" * 64)
    expected = hmac.new(log._hmac_key, _plain_payload(event), hashlib.sha256).hexdigest()
    assert log._compute_hash(event) == expected
