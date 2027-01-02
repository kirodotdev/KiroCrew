"""Cross-process exclusion for history consolidation.

``HistoryConsolidator._running`` is per process, and ``kirocrew consolidate`` runs
beside the gateway's idle sweep, doubling spend and memory. Pins who may take the
durable lease, when a dead holder's claim lapses, and that a refused pass leaves the
"processed" bookkeeping untouched.
"""

import asyncio
import contextlib
import json
import logging
import os
import threading
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew import history as history_mod
from kiro_crew import history_consolidation
from kiro_crew.history import ConversationLog, HistoryConsolidator
from kiro_crew.history_consolidation import (
    _CONSOLIDATION_BUSY,
    _CONSOLIDATION_LEASE_CEILING_SECS,
    _CONSOLIDATION_LEASE_RENEW_SECS,
    _LEASE_INCARNATION,
    _LEASE_MONOTONIC,
    _LEASE_PID,
    _LEASE_START,
    _LEASE_TOKEN,
    _lease_holder_is_live,
    _LeaseLostMidRun,
    _no_pass_ran,
    _RunCommitState,
)

KEY = "dashboard:chat-lease"


def _seed_log(tmp_path, count: int = 3) -> ConversationLog:
    log = ConversationLog(base_dir=tmp_path / "sessions")
    log.init()
    with history_mod.allow_on_loop_persist():
        for i in range(count):
            log.append(KEY, "user", f"m{i}")
    return log


def _make_consolidator(log: ConversationLog, **kw: Any) -> HistoryConsolidator:
    memory = MagicMock()
    memory.read_preferences.return_value = ""
    memory.read_projects.return_value = ""
    kw.setdefault("history_idle_secs", 0)
    kw.setdefault("sessions", None)
    return HistoryConsolidator(log=log, memory=memory, migrated=True, **kw)


def _live_lease(token: str = "someone-else", at: float | None = None) -> dict:
    """A lease record held by a process that demonstrably exists — this one."""
    pid = os.getpid()
    from kiro_crew import platform_compat

    record = {
        _LEASE_TOKEN: token,
        _LEASE_PID: pid,
        _LEASE_MONOTONIC: time.monotonic() if at is None else at,
        _LEASE_INCARNATION: platform_compat.process_incarnation_id(pid),
    }
    start = platform_compat.get_process_start_id(pid)
    if start:
        record[_LEASE_START] = start
    return record


def test_a_held_transcript_still_grants_the_lease(tmp_path, monkeypatch):
    """A Windows reader holding the transcript must not defeat the lease claim.

    The claim's rename (``_update_metadata_locked`` -> ``atomic_write``) fails with
    WinError 5 while a reader holds the file; an elapsed-time budget outlasts a reader
    that a count-based retry would not.

    ``os.replace`` faults 11 times (past the 10-attempt count) then succeeds, inside the
    3 s budget, on a fake clock under the Windows simulator.
    """
    from windows_sim import replace_sharing_violation

    from kiro_crew import atomic_write as aw
    from kiro_crew import platform_compat
    from kiro_crew.testing.clock import ManualClock

    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)

    # A manual clock on atomic_write's OWN time binding, so the backoff advances
    # the virtual instant with no wall-clock wait and the rest of the worker
    # keeps real time.
    ManualClock(monotonic_start=0.0).install(monkeypatch, aw)

    log = _seed_log(tmp_path)
    c = _make_consolidator(log)

    # 11 faults beats the count arm's 10 attempts; the metadata rewrite the lease
    # claim makes carries the 3 s budget, so the rename lands and the lease holds.
    with replace_sharing_violation(match=".jsonl", times=11) as sim:
        token = c._acquire_consolidation_lease(KEY)

    assert token, "the lease was refused despite a reader that closes within the budget"
    assert sim["n"] >= 11  # the count arm would have stopped at 10
    assert log.get_metadata(KEY)[_LEASE_TOKEN] == token


def test_a_held_transcript_refuses_the_lease_without_the_budget(tmp_path, monkeypatch):
    """The non-vacuity twin: the SAME faults with the count arm refuse the lease.

    Proves the test above exercises the budget and not some unrelated recovery:
    forcing the metadata rewrite through the count-based retry (no budget) against
    the same 11 faults leaves the rename failing and ``_acquire_consolidation_lease``
    returning ``None``.
    """
    from windows_sim import replace_sharing_violation

    from kiro_crew import atomic_write as aw
    from kiro_crew import history_projection, platform_compat

    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(aw, "_REPLACE_BACKOFF_SECONDS", 0)
    # Drop the budget at the call site the lease claim takes (the durable=False
    # metadata rewrite), forcing the count-based arm. The name is read from this
    # module's namespace, so patch it here rather than on atomic_write.
    monkeypatch.setattr(history_projection, "TRANSCRIPT_REPLACE_BUDGET_SECONDS", None)

    log = _seed_log(tmp_path)
    c = _make_consolidator(log)

    with replace_sharing_violation(match=".jsonl", times=11):
        token = c._acquire_consolidation_lease(KEY)

    assert token is None, "the count arm should still give up under a held reader"


class TestWhoStillHoldsALease:
    def test_a_record_without_a_pid_is_not_a_lease(self) -> None:
        """An unreadable or half-written record must not wedge a session."""
        now = time.monotonic()
        assert not _lease_holder_is_live({}, now=now)
        assert not _lease_holder_is_live({_LEASE_PID: 0, _LEASE_MONOTONIC: now}, now=now)
        assert not _lease_holder_is_live({_LEASE_PID: "junk", _LEASE_MONOTONIC: now}, now=now)

    def test_a_running_holder_still_holds_it(self) -> None:
        assert _lease_holder_is_live(_live_lease(), now=time.monotonic())

    def test_a_dead_holder_does_not(self) -> None:
        with patch("kiro_crew.platform_compat.pid_exists", return_value=False):
            assert not _lease_holder_is_live(_live_lease(), now=time.monotonic())

    def test_a_recycled_pid_does_not(self) -> None:
        """The PID is alive, but it is not the process that took the lease."""
        record = _live_lease()
        record[_LEASE_START] = "a-different-process"
        with patch("kiro_crew.platform_compat.get_process_start_id", return_value="live-token"):
            assert not _lease_holder_is_live(record, now=time.monotonic())

    def test_an_unknowable_identity_is_not_read_as_a_mismatch(self) -> None:
        """An unreadable start identity must not steal a live lease."""
        record = _live_lease()
        record.pop(_LEASE_START, None)
        with patch("kiro_crew.platform_compat.get_process_start_id", return_value=None):
            assert _lease_holder_is_live(record, now=time.monotonic())

    def test_the_ceiling_releases_a_holder_that_never_finishes(self) -> None:
        """The backstop for a wedged holder, and for a platform without identity."""
        stale = _live_lease(at=time.monotonic() - _CONSOLIDATION_LEASE_CEILING_SECS - 1)
        assert not _lease_holder_is_live(stale, now=time.monotonic())


class TestTheHeartbeatKeepsALiveHolder:
    """Renewal keeps a working pass excluded without a maximum pass duration."""

    def test_the_renew_interval_leaves_room_for_missed_beats(self) -> None:
        assert _CONSOLIDATION_LEASE_RENEW_SECS * 4 <= _CONSOLIDATION_LEASE_CEILING_SECS

    def test_a_renewal_carries_the_holder_past_the_ceiling(self, tmp_path) -> None:
        log = _seed_log(tmp_path)
        c = _make_consolidator(log)
        token = c._acquire_consolidation_lease(KEY)
        assert token
        # Backdate the acquisition past the ceiling, as a pass longer than an
        # hour would leave it.
        with history_mod.allow_on_loop_persist():
            log.update_metadata(
                KEY, {_LEASE_MONOTONIC: time.monotonic() - _CONSOLIDATION_LEASE_CEILING_SECS - 1}
            )
        assert not _lease_holder_is_live(log.get_metadata(KEY), now=time.monotonic())

        assert c._renew_consolidation_lease(KEY, token) is True

        assert _lease_holder_is_live(log.get_metadata(KEY), now=time.monotonic())
        assert c._acquire_consolidation_lease(KEY) is None, "a peer took a live holder's lease"

    def test_a_stale_token_cannot_renew_someone_elses_lease(self, tmp_path) -> None:
        log = _seed_log(tmp_path)
        c = _make_consolidator(log)
        token = c._acquire_consolidation_lease(KEY)
        assert token

        assert c._renew_consolidation_lease(KEY, "not-our-token") is False
        assert log.get_metadata(KEY)[_LEASE_TOKEN] == token

    @pytest.mark.asyncio
    async def test_the_heartbeat_renews_until_cancelled(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setattr(
            "kiro_crew.history_consolidation._CONSOLIDATION_LEASE_RENEW_SECS", 0.001
        )
        log = _seed_log(tmp_path)
        c = _make_consolidator(log)
        token = await asyncio.to_thread(c._acquire_consolidation_lease, KEY)
        assert token
        beats: list[str] = []
        loop = asyncio.get_running_loop()
        in_flight = asyncio.Event()
        completed = asyncio.Event()
        release = threading.Event()

        def renew(k, t):
            beats.append(t)
            if len(beats) == 4:
                loop.call_soon_threadsafe(in_flight.set)
                assert release.wait(5), "test did not release in-flight renewal"
                loop.call_soon_threadsafe(completed.set)
            return True

        with patch.object(c, "_renew_consolidation_lease", side_effect=renew):
            task = asyncio.ensure_future(c._heartbeat_consolidation_lease(KEY, token))
            try:
                await asyncio.wait_for(in_flight.wait(), timeout=30)
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            finally:
                release.set()
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            await asyncio.wait_for(completed.wait(), timeout=30)

        assert beats == [token] * 4, "the heartbeat outlived its own cancellation"

    @pytest.mark.asyncio
    async def test_the_heartbeat_stops_once_the_lease_is_someone_elses(
        self, tmp_path, monkeypatch, caplog
    ) -> None:
        """A lost lease stops renewal rather than spinning."""
        monkeypatch.setattr(
            "kiro_crew.history_consolidation._CONSOLIDATION_LEASE_RENEW_SECS", 0.001
        )
        log = _seed_log(tmp_path)
        c = _make_consolidator(log)

        with (
            patch.object(c, "_renew_consolidation_lease", return_value=False),
            caplog.at_level(logging.WARNING, logger="kiro_crew.history"),
        ):
            await asyncio.wait_for(c._heartbeat_consolidation_lease(KEY, "gone"), timeout=30)

        messages = [r.getMessage() for r in caplog.records if r.name == "kiro_crew.history"]
        assert f"Consolidation lease lost for {KEY}; aborting pass" in messages

    @pytest.mark.asyncio
    async def test_a_pass_renews_while_the_provider_turn_is_in_flight(
        self, tmp_path, monkeypatch
    ) -> None:
        """The renewal has to land during the one await the pass spends."""
        monkeypatch.setattr(
            "kiro_crew.history_consolidation._CONSOLIDATION_LEASE_RENEW_SECS", 0.001
        )
        log = _seed_log(tmp_path)
        c = _make_consolidator(log)
        renewed: list[str] = []
        loop = asyncio.get_running_loop()
        beat = asyncio.Event()

        def _renew(_key, token):
            # Runs on a worker thread (the heartbeat offloads it).
            renewed.append(token)
            loop.call_soon_threadsafe(beat.set)
            return True

        async def _turn(_prompt, session_key=None):
            # Stand where the provider turn stands until a beat lands.
            await asyncio.wait_for(beat.wait(), timeout=30)
            return {"history_entry": "e"}

        with (
            patch.object(c, "_call_llm", _turn),
            patch.object(c, "_renew_consolidation_lease", side_effect=_renew),
        ):
            await c._consolidate(KEY, include_history=True)

        assert renewed, "the pass never proved its holder was still working"


class TestTakingAndDroppingTheLease:
    def test_a_free_session_can_be_claimed(self, tmp_path) -> None:
        log = _seed_log(tmp_path)
        c = _make_consolidator(log)
        token = c._acquire_consolidation_lease(KEY)
        assert token
        assert log.get_metadata(KEY)[_LEASE_TOKEN] == token

    def test_a_deleted_session_cannot_be_recreated_by_a_lease(self, tmp_path) -> None:
        log = _seed_log(tmp_path)
        c = _make_consolidator(log)
        assert log.delete_session(KEY)

        assert c._acquire_consolidation_lease(KEY) is None
        assert not log._path(KEY).exists()

    @pytest.mark.asyncio
    async def test_persistence_failure_refuses_the_lease_and_the_pass(self, tmp_path) -> None:
        log = _seed_log(tmp_path)
        c = _make_consolidator(log)
        call = AsyncMock()

        with (
            patch.object(log, "_update_metadata_locked", side_effect=OSError("write failed")),
            patch.object(c, "_call_llm", call),
        ):
            assert await asyncio.to_thread(c._acquire_consolidation_lease, KEY) is None
            outcome = await c._consolidate(KEY, include_history=True)

        assert outcome is _CONSOLIDATION_BUSY
        call.assert_not_awaited()
        assert KEY not in c._running
        assert log.unconsolidated_count(KEY) == 3
        assert log.consolidation_retry_state(KEY) == (0, 0.0)

    def test_a_held_session_cannot(self, tmp_path) -> None:
        """Same process, second acquisition: the token is what distinguishes them."""
        log = _seed_log(tmp_path)
        c = _make_consolidator(log)
        assert c._acquire_consolidation_lease(KEY)
        assert c._acquire_consolidation_lease(KEY) is None

    def test_releasing_frees_it_for_the_next_pass(self, tmp_path) -> None:
        log = _seed_log(tmp_path)
        c = _make_consolidator(log)
        token = c._acquire_consolidation_lease(KEY)
        assert token
        c._release_consolidation_lease(KEY, token)
        assert c._acquire_consolidation_lease(KEY)

    def test_a_stale_token_cannot_release_someone_elses_lease(self, tmp_path) -> None:
        """A pass that overran the ceiling must not clear the claim that replaced it."""
        log = _seed_log(tmp_path)
        c = _make_consolidator(log)
        c._release_consolidation_lease(KEY, "a-token-that-was-never-held")
        with history_mod.allow_on_loop_persist():
            log.update_metadata(KEY, _live_lease(token="the-current-holder"))
        c._release_consolidation_lease(KEY, "a-token-that-was-never-held")

        assert log.get_metadata(KEY)[_LEASE_TOKEN] == "the-current-holder"
        assert c._acquire_consolidation_lease(KEY) is None

    def test_a_dead_holders_lease_is_taken_over(self, tmp_path) -> None:
        log = _seed_log(tmp_path)
        c = _make_consolidator(log)
        with history_mod.allow_on_loop_persist():
            log.update_metadata(KEY, _live_lease(token="crashed-mid-pass"))

        with patch("kiro_crew.platform_compat.pid_exists", return_value=False):
            token = c._acquire_consolidation_lease(KEY)

        assert token and token != "crashed-mid-pass"


class TestAPassRefusedByTheLeaseCostsNothing:
    @pytest.mark.asyncio
    async def test_a_held_session_never_reaches_the_provider(self, tmp_path) -> None:
        log = _seed_log(tmp_path)
        c = _make_consolidator(log)
        await asyncio.to_thread(log.update_metadata, KEY, _live_lease(token="the-other-process"))
        call = AsyncMock(return_value={"history_entry": "e"})

        with patch.object(c, "_call_llm", call):
            outcome = await c._consolidate(KEY, include_history=True)

        assert outcome is _CONSOLIDATION_BUSY
        assert _no_pass_ran(outcome)
        call.assert_not_awaited()
        assert log.unconsolidated_count(KEY) == 3, "the span must stay unconsolidated"
        assert log.consolidation_retry_state(KEY) == (0, 0.0), "a refusal is not an attempt"

    @pytest.mark.asyncio
    async def test_the_holders_lease_survives_the_refusal(self, tmp_path) -> None:
        """The loser's finally block must not release a lease it never took."""
        log = _seed_log(tmp_path)
        c = _make_consolidator(log)
        await asyncio.to_thread(log.update_metadata, KEY, _live_lease(token="the-other-process"))

        with patch.object(c, "_call_llm", AsyncMock(return_value=None)):
            await c._consolidate(KEY, include_history=True)

        assert log.get_metadata(KEY)[_LEASE_TOKEN] == "the-other-process"

    @pytest.mark.asyncio
    async def test_a_prefs_window_is_not_marked_covered(self, tmp_path) -> None:
        """The offset that says "these messages were extracted" must not move.

        ``maybe_consolidate``'s window is an in-memory offset with no channel
        back from the pass. Advancing it for a pass that never ran would skip
        that window until a whole new threshold accumulated, dropping its
        preference and project extraction outright.
        """
        log = _seed_log(tmp_path, count=40)
        c = _make_consolidator(log)
        await asyncio.to_thread(log.update_metadata, KEY, _live_lease(token="the-other-process"))

        with patch.object(c, "_call_llm", AsyncMock(return_value={})):
            c.maybe_consolidate(KEY)
            for task in list(c._tasks):
                await task

        assert c._prefs_offset.get(KEY, 0) == 0


class TestTheLeaseDoesNotOutliveItsPass:
    @pytest.mark.asyncio
    async def test_a_completed_pass_frees_the_session(self, tmp_path) -> None:
        log = _seed_log(tmp_path)
        c = _make_consolidator(log)

        with patch.object(c, "_call_llm", AsyncMock(return_value={"history_entry": "e"})):
            await c._consolidate(KEY, include_history=True)

        assert not _lease_holder_is_live(log.get_metadata(KEY), now=time.monotonic())
        assert await asyncio.to_thread(c._acquire_consolidation_lease, KEY)

    @pytest.mark.asyncio
    async def test_a_raising_pass_frees_the_session(self, tmp_path) -> None:
        """The release is in a finally, so a crash mid-pass is not a wedge."""
        log = _seed_log(tmp_path)
        c = _make_consolidator(log)

        with patch.object(c, "_call_llm", AsyncMock(side_effect=RuntimeError("boom"))):
            with pytest.raises(RuntimeError):
                await c._consolidate(KEY, include_history=True)

        assert not _lease_holder_is_live(log.get_metadata(KEY), now=time.monotonic())


@pytest.mark.parametrize("failure", ["unreadable", "write_error", "unicode_error"])
@pytest.mark.asyncio
async def test_transient_renewal_failure_keeps_heartbeat_running(tmp_path, monkeypatch, failure):
    monkeypatch.setattr("kiro_crew.history_consolidation._CONSOLIDATION_LEASE_RENEW_SECS", 0)
    # Seed and acquire off the loop: a Windows rename on the loop thread is not retried.
    log = await asyncio.to_thread(_seed_log, tmp_path)
    c = _make_consolidator(log)
    token = await asyncio.to_thread(c._acquire_consolidation_lease, KEY)
    assert token
    original_read = log._read_metadata_status
    original_write = log._update_metadata_locked
    calls = 0
    renewed = asyncio.Event()
    loop = asyncio.get_running_loop()

    def read(key):
        nonlocal calls
        calls += 1
        if calls == 1 and failure == "unreadable":
            return {}, False
        return original_read(key)

    def write(key, fields):
        if calls == 1:
            if failure == "write_error":
                raise OSError("temporary write failure")
            if failure == "unicode_error":
                raise UnicodeError("temporary encoding failure")
        original_write(key, fields)
        loop.call_soon_threadsafe(renewed.set)

    with (
        patch.object(log, "_read_metadata_status", read),
        patch.object(log, "_update_metadata_locked", write),
    ):
        task = asyncio.create_task(c._heartbeat_consolidation_lease(KEY, token))
        try:
            await asyncio.wait_for(renewed.wait(), timeout=30)
            assert calls >= 2
            assert not task.done()
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task


def test_acquisition_clears_previous_start_identity(tmp_path):
    log = _seed_log(tmp_path)
    c = _make_consolidator(log)
    log.update_metadata(KEY, {_LEASE_START: "previous-holder"})
    with patch("kiro_crew.platform_compat.get_process_start_id", return_value=None):
        token = c._acquire_consolidation_lease(KEY)
    assert token
    assert log.get_metadata(KEY)[_LEASE_START] is None
    with patch("kiro_crew.platform_compat.get_process_start_id", return_value="recovered"):
        assert c._acquire_consolidation_lease(KEY) is None


@pytest.mark.parametrize("operation", ["acquire", "renew", "release", "cas"])
def test_lease_cas_ignores_cached_metadata_after_peer_write(tmp_path, operation):
    log = _seed_log(tmp_path)
    peer = ConversationLog(base_dir=tmp_path / "sessions")
    c = _make_consolidator(log)
    token = c._acquire_consolidation_lease(KEY)
    assert token
    if operation == "acquire":
        c._release_consolidation_lease(KEY, token)
    stale = log.get_metadata(KEY).copy()
    peer_claim = _live_lease("peer-token")
    before_mtime = log._path(KEY).stat().st_mtime_ns
    peer.update_metadata(KEY, peer_claim)
    assert log._path(KEY).stat().st_mtime_ns == before_mtime
    # Model a stat identity collision while retaining this process's stale view.
    identity = log._cache_identity(log._path(KEY).stat())
    log._meta_cache[KEY] = (identity, log._cache_gen(KEY), stale)
    assert log.get_metadata(KEY) == stale

    if operation == "acquire":
        assert c._acquire_consolidation_lease(KEY) is None
    elif operation == "renew":
        assert c._renew_consolidation_lease(KEY, token) is False
    elif operation == "release":
        c._release_consolidation_lease(KEY, token)
    else:
        assert not log.update_metadata_if(
            KEY, {_LEASE_TOKEN: "incorrect"}, lambda meta: meta[_LEASE_TOKEN] == token
        )

    peer._meta_cache.pop(KEY, None)
    observed = peer.get_metadata(KEY)
    for field, value in peer_claim.items():
        assert observed[field] == value


@pytest.mark.parametrize("loss", ["peer", "heartbeat_error"])
@pytest.mark.asyncio
async def test_lease_loss_cancels_provider_before_durable_writes(tmp_path, monkeypatch, loss):
    monkeypatch.setattr("kiro_crew.history_consolidation._CONSOLIDATION_LEASE_RENEW_SECS", 0)
    log = _seed_log(tmp_path)
    c = _make_consolidator(log)
    peer = ConversationLog(base_dir=tmp_path / "sessions")
    peer_claim = _live_lease("replacement-token")
    started = asyncio.Event()
    cancelled = asyncio.Event()
    original_renew = c._renew_consolidation_lease

    async def turn(*args, **kwargs):
        await asyncio.to_thread(peer.update_metadata, KEY, peer_claim)
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    def renew(key, token):
        if not started.is_set():
            return True
        if loss == "heartbeat_error":
            raise RuntimeError("unexpected heartbeat failure")
        return original_renew(key, token)

    with (
        patch.object(c, "_call_llm", turn),
        patch.object(c, "_renew_consolidation_lease", renew),
        patch.object(log, "mark_consolidated") as mark,
        patch.object(c, "_note_failed_attempt", new_callable=AsyncMock) as failed,
        patch.object(c, "_note_environment_failure", new_callable=AsyncMock) as environment,
    ):
        outcome = await asyncio.wait_for(c._consolidate(KEY), timeout=30)
    assert _no_pass_ran(outcome)
    assert cancelled.is_set()
    c._memory.append_history.assert_not_called()
    c._memory.write_preferences.assert_not_called()
    mark.assert_not_called()
    failed.assert_not_awaited()
    environment.assert_not_awaited()
    peer._meta_cache.pop(KEY, None)
    assert peer.get_metadata(KEY)[_LEASE_TOKEN] == peer_claim[_LEASE_TOKEN]
    assert KEY not in c._running


@pytest.mark.parametrize("jump", [-86400, 86400])
def test_wall_clock_correction_does_not_expire_live_lease(tmp_path, monkeypatch, jump):
    log = _seed_log(tmp_path)
    c = _make_consolidator(log)
    token = c._acquire_consolidation_lease(KEY)
    assert token
    wall = time.time()
    monkeypatch.setattr(
        history_consolidation,
        "_time",
        SimpleNamespace(time=lambda: wall + jump, monotonic=time.monotonic, sleep=time.sleep),
    )
    assert c._acquire_consolidation_lease(KEY) is None
    assert c._renew_consolidation_lease(KEY, token) is True
    assert c._acquire_consolidation_lease(KEY) is None


@pytest.mark.parametrize("heartbeat", [None, "bad", float("nan"), float("inf")])
def test_a_missing_or_invalid_heartbeat_is_not_a_lease(heartbeat):
    """Every writer stamps a monotonic heartbeat, so a record without a readable
    finite one is half-written and must not wedge the session, even while the
    recorded PID is alive."""
    record = _live_lease()
    if heartbeat is None:
        record.pop(_LEASE_MONOTONIC)
    else:
        record[_LEASE_MONOTONIC] = heartbeat
    assert not _lease_holder_is_live(record, now=time.monotonic())


def test_row_first_file_never_grants_an_unpersisted_lease(tmp_path):
    # A session whose first line is JSON but not a metadata record (a legacy
    # row-first file) reads as an EMPTY metadata record. The locked write then
    # skips the line, so the CAS must report failure: two processes answering
    # "success" would both hold a lease that exists nowhere on disk and
    # consolidate the same span twice.
    log = _seed_log(tmp_path)
    path = log._path(KEY)
    lines = path.read_text(encoding="utf-8").splitlines()
    lines[0] = json.dumps(["legacy-row"])
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    log._meta_cache.pop(KEY, None)

    assert not log.update_metadata_if(
        KEY,
        {_LEASE_TOKEN: "ghost"},
        lambda meta: not _lease_holder_is_live(meta, now=time.monotonic()),
        require_write=True,
    )
    c = _make_consolidator(log)
    assert c._acquire_consolidation_lease(KEY) is None
    # The row-first line is still there, untouched.
    assert json.loads(path.read_text(encoding="utf-8").splitlines()[0]) == ["legacy-row"]


@pytest.mark.parametrize("now", [10, 10000])
def test_reboot_releases_reused_pid_and_start_ticks(now):
    record = _live_lease(at=100)
    record[_LEASE_START] = "123"
    record[_LEASE_INCARNATION] = "123:previous-boot"
    with (
        patch("kiro_crew.platform_compat.get_process_start_id", return_value="123"),
        patch("kiro_crew.platform_compat.process_incarnation_id", return_value="123:new-boot"),
    ):
        assert not _lease_holder_is_live(record, now=now)


def test_unknown_reboot_identity_and_a_small_future_lead_retain_holder():
    """A lead under one ceiling may be another interpreter's clock: keep it."""
    record = _live_lease(at=10 + _CONSOLIDATION_LEASE_CEILING_SECS - 1)
    with patch("kiro_crew.platform_compat.process_incarnation_id", return_value=None):
        assert _lease_holder_is_live(record, now=10)


@pytest.mark.parametrize("now", [600.0, 1_728_000.0])
def test_a_stamp_from_an_earlier_boot_reads_free_with_unknown_identity(now):
    """After a restart the clock restarts near zero, so a lease stamped
    late in the old boot is far ahead of it. The PID now names an unreadable
    process, so neither identity check runs; the lead alone must free it."""
    record = _live_lease(at=2_592_000.0)
    record[_LEASE_START] = "old-start"
    record[_LEASE_INCARNATION] = "old-inc"
    with (
        patch("kiro_crew.platform_compat.pid_exists", return_value=True),
        patch("kiro_crew.platform_compat.get_process_start_id", return_value=None),
        patch("kiro_crew.platform_compat.process_incarnation_id", return_value=None),
    ):
        assert not _lease_holder_is_live(record, now=now)


def test_a_far_future_stamp_from_a_confirmed_holder_still_holds():
    """A holder whose incarnation matches is the same live process, even when
    its clock runs more than a ceiling ahead (a time-namespace offset)."""
    record = _live_lease(at=10 + 2 * _CONSOLIDATION_LEASE_CEILING_SECS)
    record[_LEASE_INCARNATION] = "123:this-boot"
    with (
        patch("kiro_crew.platform_compat.pid_exists", return_value=True),
        patch("kiro_crew.platform_compat.get_process_start_id", return_value=None),
        patch("kiro_crew.platform_compat.process_incarnation_id", return_value="123:this-boot"),
    ):
        assert _lease_holder_is_live(record, now=10)


@pytest.mark.asyncio
async def test_busy_pass_does_not_snapshot_or_copy(tmp_path):
    log = _seed_log(tmp_path)
    c = _make_consolidator(log)
    token = await asyncio.to_thread(c._acquire_consolidation_lease, KEY)
    assert token
    with (
        patch.object(log, "snapshot_for_consolidation") as snapshot,
        patch("kiro_crew.history_consolidation.copy.deepcopy") as copy_span,
    ):
        assert await c._consolidate(KEY) is _CONSOLIDATION_BUSY
    snapshot.assert_not_called()
    copy_span.assert_not_called()
    await asyncio.to_thread(c._release_consolidation_lease, KEY, token)


@pytest.mark.asyncio
async def test_snapshot_follows_peer_completion_before_acquisition(tmp_path):
    log = _seed_log(tmp_path)
    peer = ConversationLog(base_dir=tmp_path / "sessions")
    c = _make_consolidator(log)
    acquire = c._acquire_consolidation_lease

    def handoff(key):
        peer.mark_consolidated(key, 3)
        return acquire(key)

    with (
        patch.object(c, "_acquire_consolidation_lease", handoff),
        patch.object(c, "_call_llm", new_callable=AsyncMock) as turn,
    ):
        assert await c._consolidate(KEY) is None
    turn.assert_not_awaited()
    assert log.get_metadata(KEY)[_LEASE_TOKEN] is None


@pytest.mark.parametrize("exit_path", ["backoff", "snapshot_error", "cancel"])
@pytest.mark.asyncio
async def test_lease_released_on_early_exit(tmp_path, exit_path):
    log = _seed_log(tmp_path)
    c = _make_consolidator(log)
    if exit_path == "backoff":
        await asyncio.to_thread(
            log.update_metadata, KEY, {"consolidation_retry_at": time.time() + 100}
        )
        assert _no_pass_ran(await c._consolidate(KEY))
    elif exit_path == "snapshot_error":
        with patch.object(log, "snapshot_for_consolidation", side_effect=OSError("snapshot")):
            with pytest.raises(OSError, match="snapshot"):
                await c._consolidate(KEY)
    else:
        started = asyncio.Event()

        async def turn(*args, **kwargs):
            started.set()
            await asyncio.Event().wait()

        with patch.object(c, "_call_llm", turn):
            task = asyncio.create_task(c._consolidate(KEY))
            try:
                await asyncio.wait_for(started.wait(), timeout=30)
            finally:
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await asyncio.wait_for(task, timeout=30)
    assert log.get_metadata(KEY)[_LEASE_TOKEN] is None
    assert KEY not in c._running


@pytest.mark.asyncio
async def test_cancellation_during_acquisition_releases_worker_claim(tmp_path):
    log = _seed_log(tmp_path)
    c = _make_consolidator(log)
    acquire = c._acquire_consolidation_lease
    entered = asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()

    def blocked_acquire(key):
        token = acquire(key)
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(timeout=30)
        return token

    with patch.object(c, "_acquire_consolidation_lease", blocked_acquire):
        task = asyncio.create_task(c._consolidate(KEY))
        try:
            await asyncio.wait_for(entered.wait(), timeout=30)
            task.cancel()
        finally:
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, timeout=30)
    assert log.get_metadata(KEY)[_LEASE_TOKEN] is None


@pytest.mark.asyncio
async def test_billed_source_recheck_refusal_leaves_completion_unrecorded(tmp_path):
    log = _seed_log(tmp_path)
    c = _make_consolidator(log)

    async def turn(*args, **kwargs):
        await asyncio.to_thread(log.append, KEY, "user", "new user turn")
        return {"history_entry": "obsolete"}

    with patch.object(c, "_call_llm", side_effect=turn) as billed:
        assert _no_pass_ran(await c._consolidate(KEY))
    billed.assert_awaited_once()
    c._memory.append_history.assert_not_called()
    assert log.unconsolidated_count(KEY) == 4
    assert log.get_metadata(KEY)[_LEASE_TOKEN] is None


class TestATakenOverLeaseCannotPublish:
    """A holder that overran the ceiling must not publish the span it lost.

    Renewal failures lasting past the ceiling let a peer claim the same
    unconsolidated span and begin its own pass. The old holder's heartbeat only
    notices at its next renewal, so both passes reach publication. The token
    fence re-read under the transcript lock refuses the stale holder's writes.
    """

    @pytest.mark.asyncio
    async def test_a_stale_holder_publishes_nothing(self, tmp_path) -> None:
        log = _seed_log(tmp_path)
        c = _make_consolidator(log)
        peer = ConversationLog(base_dir=tmp_path / "sessions")
        peer_claim = _live_lease("replacement-token")

        async def turn(*args: Any, **kwargs: Any) -> dict:
            # The takeover lands during the provider turn, exactly where the
            # holder is least able to notice it: the next renewal is minutes away.
            await asyncio.to_thread(peer.update_metadata, KEY, peer_claim)
            return {"history_entry": "duplicate", "preferences_update": "prefs"}

        with (
            patch.object(c, "_call_llm", turn),
            patch.object(log, "mark_consolidated") as mark,
        ):
            outcome = await c._consolidate(KEY, include_history=True)

        assert _no_pass_ran(outcome), "a pass that published nothing is not a completed pass"
        c._memory.append_history.assert_not_called()
        mark.assert_not_called()
        assert log.unconsolidated_count(KEY) == 3, "the span belongs to its new holder"
        peer._meta_cache.pop(KEY, None)
        assert peer.get_metadata(KEY)[_LEASE_TOKEN] == "replacement-token"
        assert KEY not in c._running
        assert log.consolidation_retry_state(KEY) == (0, 0.0), "a takeover is not a failure"

    @pytest.mark.asyncio
    async def test_the_new_holder_can_still_publish(self, tmp_path) -> None:
        """The fence refuses the stale holder, not the session."""
        log = _seed_log(tmp_path)
        c = _make_consolidator(log)

        with patch.object(c, "_call_llm", AsyncMock(return_value={"history_entry": "e"})):
            assert not _no_pass_ran(await c._consolidate(KEY, include_history=True))

        c._memory.append_history.assert_called_once()
        assert log.unconsolidated_count(KEY) == 0


@pytest.mark.parametrize("write", ["publication", "marker"])
def test_the_lease_fence_reads_the_line_not_the_cache(tmp_path, write):
    """A peer takeover must not be hidden by this process's cached metadata.

    The cache is keyed on a stat identity, and an mtime-preserving rewrite is
    exactly what a peer's metadata write looks like. The fence therefore drops the
    entry before reading, the same precaution ``update_metadata_if`` takes for its
    guard.
    """
    log = _seed_log(tmp_path)
    c = _make_consolidator(log)
    token = c._acquire_consolidation_lease(KEY)
    assert token
    stale = log.get_metadata(KEY)
    peer = ConversationLog(base_dir=tmp_path / "sessions")
    peer.update_metadata(KEY, _live_lease("replacement-token"))
    # Model a stat identity collision while retaining this process's stale view.
    identity = log._cache_identity(log._path(KEY).stat())
    log._meta_cache[KEY] = (identity, log._cache_gen(KEY), stale)
    assert log.get_metadata(KEY) == stale

    if write == "publication":
        with pytest.raises(_LeaseLostMidRun):
            with c._publication_hold_checked(KEY, _RunCommitState(token)):
                pass
    else:
        with pytest.raises(_LeaseLostMidRun):
            c._mark_consolidated_fenced(KEY, 1, None, token)

    assert log.unconsolidated_count(KEY) == 3
    peer._meta_cache.pop(KEY, None)
    assert peer.get_metadata(KEY)[_LEASE_TOKEN] == "replacement-token"


@pytest.mark.asyncio
@pytest.mark.parametrize("prior_failures", [0, 4])
async def test_empty_result_after_takeover_charges_nothing(tmp_path, prior_failures):
    """A stale holder's failed turn is not charged against the new holder's span.

    A fifth charge before the ownership check would cap the span while the abandon
    marker is refused, so ``retry_eligible`` would reject the new holder. The charge
    is fenced with the marker under one lock hold.
    """
    from kiro_crew.history_consolidation import (
        _CONSOLIDATION_BACKOFF_BASE_SECS,
        _CONSOLIDATION_BACKOFF_MAX_SECS,
        _CONSOLIDATION_REFUSED,
        AttemptedSpan,
    )

    # Seed and charge off the loop: a Windows rename on the loop thread is not retried.
    log = await asyncio.to_thread(_seed_log, tmp_path)
    _, total, generation, _ = log.snapshot_for_consolidation(KEY)
    span = AttemptedSpan(total=total, generation=generation, offset=0, prompted=total)
    for _ in range(prior_failures):
        await asyncio.to_thread(
            log.record_consolidation_failure,
            KEY,
            _CONSOLIDATION_BACKOFF_BASE_SECS,
            _CONSOLIDATION_BACKOFF_MAX_SECS,
            span,
            now=0.0,
        )
    before = log.consolidation_retry_state(KEY, total)
    assert before[0] == prior_failures

    holder = _make_consolidator(log)
    holder.on_abandoned = MagicMock()
    peer = ConversationLog(base_dir=tmp_path / "sessions")

    async def turn(*args, **kwargs):
        await asyncio.to_thread(peer.update_metadata, KEY, _live_lease("replacement-token"))
        return {}

    holder._call_llm = turn
    assert await holder._consolidate(KEY) is _CONSOLIDATION_REFUSED

    peer._meta_cache.pop(KEY, None)
    assert peer.consolidation_retry_state(KEY, total) == before, "the peer's span was charged"
    assert peer.unconsolidated_count(KEY) == 3
    assert peer.get_metadata(KEY)[_LEASE_TOKEN] == "replacement-token"
    holder.on_abandoned.assert_not_called()
    holder._memory.append_history.assert_not_called()
    # The new holder's span stays eligible once its own backoff has passed.
    assert _make_consolidator(peer).retry_eligible(KEY, now=1e12, message_count=total)


@pytest.mark.asyncio
async def test_a_lost_lease_refuses_the_charge_and_the_abandon_marker(tmp_path):
    from kiro_crew.history_consolidation import (
        _CONSOLIDATION_MAX_ATTEMPTS,
        AttemptedSpan,
    )

    log = _seed_log(tmp_path)
    c = _make_consolidator(log)
    c.on_abandoned = MagicMock()
    token = await asyncio.to_thread(c._acquire_consolidation_lease, KEY)
    assert token
    await asyncio.to_thread(
        ConversationLog(base_dir=tmp_path / "sessions").update_metadata,
        KEY,
        _live_lease("replacement-token"),
    )
    _, total, generation, _ = log.snapshot_for_consolidation(KEY)
    span = AttemptedSpan(total=total, generation=generation, offset=0, prompted=total)
    with patch.object(
        log, "record_consolidation_failure", return_value=(_CONSOLIDATION_MAX_ATTEMPTS, 0.0)
    ) as charge:
        assert await c._note_failed_attempt(KEY, span, "boom", token) is False
    charge.assert_not_called()
    c.on_abandoned.assert_not_called()
    assert log.unconsolidated_count(KEY) == 3


@pytest.mark.asyncio
async def test_a_held_lease_charges_and_abandons_in_one_hold(tmp_path):
    """The fence passes for the current holder: charge, cap and marker as before."""
    from kiro_crew.history_consolidation import (
        _CONSOLIDATION_MAX_ATTEMPTS,
        AttemptedSpan,
    )

    log = _seed_log(tmp_path)
    c = _make_consolidator(log)
    c.on_abandoned = MagicMock()
    token = await asyncio.to_thread(c._acquire_consolidation_lease, KEY)
    assert token
    _, total, generation, _ = log.snapshot_for_consolidation(KEY)
    span = AttemptedSpan(total=total, generation=generation, offset=0, prompted=total)
    with patch.object(
        log, "record_consolidation_failure", return_value=(_CONSOLIDATION_MAX_ATTEMPTS, 0.0)
    ):
        assert await c._note_failed_attempt(KEY, span, "boom", token) is True
    c.on_abandoned.assert_called_once()
    assert log.unconsolidated_count(KEY) == 0
