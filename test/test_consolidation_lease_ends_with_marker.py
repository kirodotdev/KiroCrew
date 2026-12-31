"""The last write of a memory pass also drops its lease, so a long chat is copied once less.

A pass claims a lease on the transcript's first line, and ends by writing there how far it
read. Each write of that line copies the whole transcript, so the lease goes in the same one.
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
from unittest.mock import AsyncMock, patch

import pytest
from test_history_consolidation_lease import KEY, _live_lease, _make_consolidator, _seed_log

from kiro_crew.consolidation_marker_keys import AttemptedSpan
from kiro_crew.history import ConversationLog
from kiro_crew.history_consolidation import (
    _CONSOLIDATION_BUSY,
    _LEASE_TOKEN,
    _lease_holder_is_live,
    _LeaseLostMidRun,
    _no_pass_ran,
)

_ANSWER = {"history_entry": "e"}


def _line(log: ConversationLog) -> dict:
    return json.loads(log._path(KEY).read_text(encoding="utf-8").splitlines()[0])


@pytest.fixture
def lines(tmp_path, monkeypatch) -> list[dict]:
    """The first line of each file put in the place of this test's transcript."""
    seen: list[dict] = []
    real = os.replace
    transcript = str(ConversationLog(base_dir=tmp_path / "sessions")._path(KEY))

    def replace(src, dst, *args, **kwargs):
        if str(dst) == transcript:
            with open(src, encoding="utf-8") as handle:
                seen.append(json.loads(handle.readline()))
        real(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "replace", replace)
    return seen


@pytest.mark.asyncio
async def test_a_pass_copies_the_transcript_twice_and_not_three_times(tmp_path, lines) -> None:
    log = _seed_log(tmp_path)
    c = _make_consolidator(log)
    rows = log._path(KEY).read_bytes().split(b"\n", 1)[1]
    lines.clear()
    with patch.object(c, "_call_llm", AsyncMock(return_value=_ANSWER)):
        assert await c._consolidate(KEY, include_history=True) is None
    claimed, marked = lines
    assert claimed[_LEASE_TOKEN] and not claimed.get("last_consolidated")
    assert marked["last_consolidated"] == 3
    assert not [key for key in marked if key.startswith("consolidation_lease_")]
    assert log._path(KEY).read_bytes().split(b"\n", 1)[1] == rows
    c._memory.append_history.assert_called_once()
    assert await asyncio.to_thread(c._acquire_consolidation_lease, KEY)


@pytest.mark.asyncio
async def test_a_lease_taken_before_the_last_write_writes_nothing(tmp_path) -> None:
    log = _seed_log(tmp_path)
    c = _make_consolidator(log)
    peer = ConversationLog(base_dir=tmp_path / "sessions")
    claim = _live_lease("the-peer")
    real = c._advance_history_marker_now

    def taken_first(key, span):
        # On a thread of its own, as another process has none of this write's context.
        other = threading.Thread(target=peer.update_metadata, args=(KEY, claim))
        other.start()
        other.join(timeout=30)
        real(key, span)

    with (
        patch.object(c, "_call_llm", AsyncMock(return_value=_ANSWER)),
        patch.object(c, "_advance_history_marker_now", taken_first),
    ):
        assert _no_pass_ran(await c._consolidate(KEY, include_history=True))
    assert not _line(log).get("last_consolidated")
    assert {key: _line(log)[key] for key in claim} == claim


@pytest.mark.asyncio
async def test_a_last_write_that_fails_keeps_the_lease_until_the_pass_ends(tmp_path) -> None:
    log = _seed_log(tmp_path)
    c = _make_consolidator(log)
    held: list = []
    charge = c._note_failed_attempt

    async def charged(*args):
        held.append(_line(log)[_LEASE_TOKEN])
        return await charge(*args)

    with (
        patch.object(c, "_call_llm", AsyncMock(return_value=_ANSWER)),
        patch.object(log, "mark_consolidated", side_effect=OSError(28, "No space left")),
        patch.object(c, "_note_failed_attempt", charged),
        pytest.raises(OSError),
    ):
        await c._consolidate(KEY, include_history=True)
    assert held and held[0]
    assert not _line(log).get("last_consolidated") and not _line(log)[_LEASE_TOKEN]
    # The failure was charged while the lease was still this pass's.
    assert log.consolidation_retry_state(KEY)[0] == 1


@pytest.mark.asyncio
async def test_the_heartbeat_does_not_take_the_dropped_lease_for_a_lost_one(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr("kiro_crew.history_consolidation._CONSOLIDATION_LEASE_RENEW_SECS", 0)
    log = _seed_log(tmp_path)
    c = _make_consolidator(log)
    beat = c._heartbeat_consolidation_lease
    real = c._advance_history_marker_fenced
    ended = threading.Event()

    async def heartbeat(*args):
        try:
            await beat(*args)
        finally:
            ended.set()

    def last_write(*args):
        # A heartbeat still running could read the dropped lease and end the pass.
        assert ended.is_set()
        real(*args)

    with (
        patch.object(c, "_call_llm", AsyncMock(return_value=_ANSWER)),
        patch.object(c, "_heartbeat_consolidation_lease", heartbeat),
        patch.object(c, "_advance_history_marker_fenced", last_write),
    ):
        assert await c._consolidate(KEY, include_history=True) is None
    assert _line(log)["last_consolidated"] == 3


@pytest.mark.asyncio
async def test_of_two_gateways_only_one_writes_memory(tmp_path) -> None:
    log = _seed_log(tmp_path)
    one = _make_consolidator(log)
    two = _make_consolidator(ConversationLog(base_dir=tmp_path / "sessions"))
    results: list = []

    async def turn(*_args, **_kwargs):
        results.append(await two._consolidate(KEY, include_history=True))
        return _ANSWER

    # One process has one gate for all its passes; two gateways have one each.
    with (
        patch(
            "kiro_crew.consolidation_gate.consolidation_pass_gate",
            lambda: asyncio.Semaphore(1),
        ),
        patch.object(one, "_call_llm", turn),
        patch.object(two, "_call_llm", AsyncMock(return_value=_ANSWER)) as second,
    ):
        assert await one._consolidate(KEY, include_history=True) is None
        assert results == [_CONSOLIDATION_BUSY]
        assert not _lease_holder_is_live(_line(log), now=0.0)
        await two._consolidate(KEY, include_history=True)  # nothing new to read
    second.assert_not_awaited()
    one._memory.append_history.assert_called_once()
    two._memory.append_history.assert_not_called()


def test_only_the_last_write_drops_the_lease(tmp_path) -> None:
    log = _seed_log(tmp_path)
    c = _make_consolidator(log)
    lease = c._acquire_consolidation_lease(KEY)
    generation = log.rotation_generation(KEY)
    span = AttemptedSpan(offset=0, prompted=1, total=3, generation=generation)
    c._advance_history_marker_fenced(KEY, span, lease)
    assert _line(log)["last_consolidated"] == 1 and _line(log)[_LEASE_TOKEN] == lease
    c._mark_consolidated_fenced(KEY, 2, generation, lease)
    assert _line(log)["last_consolidated"] == 2 and _line(log)[_LEASE_TOKEN] == lease
    with pytest.raises(_LeaseLostMidRun):
        c._mark_consolidated_fenced(KEY, 3, generation, "another")
    assert _line(log)["last_consolidated"] == 2
    c._advance_history_marker_fenced(KEY, span._replace(offset=2, prompted=3), lease, True)
    assert _line(log)["last_consolidated"] == 3 and _LEASE_TOKEN not in _line(log)
