"""Tests for the skill-usage ledger (lazy-load hotness ranking)."""

from __future__ import annotations

import contextlib
import gc
import json
import os
import threading
import time
import weakref
from unittest.mock import Mock

import pytest
from platform_compat_coverage_helpers import _FakeMsvcrt

from kiro_crew import platform_compat, skill_usage
from kiro_crew.skill_usage import (
    _MAX_AGE_SECS,
    SkillUsageLedger,
)
from kiro_crew.testing.clock import ManualClock


def _ledger(tmp_path):
    return SkillUsageLedger(tmp_path / "skill-usage.json")


def _join_flush_threads(timeout: float = 2.0) -> None:
    """Wait out the background flush thread(s) ``record`` spawned, bounded.

    ``flush()`` snapshots under the ledger lock before any IO, so an overlapping
    write can only carry an older tally — a test that asserts persisted state
    must first let the spawn write finish.
    """
    for thread in threading.enumerate():
        if thread.name == "skill-usage-flush":
            thread.join(timeout)


class TestSkillUsageLedger:
    def test_record_bumps_hits(self, tmp_path):
        led = _ledger(tmp_path)
        led.record("a")
        led.record("a")
        led.record("b")
        assert led.score("a")[0] == 2.0
        assert led.score("b")[0] == 1.0
        assert led.score("never")[0] == 0.0

    def test_score_orders_by_hits(self, tmp_path):
        led = _ledger(tmp_path)
        led.record("hot")
        led.record("hot")
        led.record("cold")
        assert led.score("hot") > led.score("cold")

    def test_recency_boost_lifts_unused(self, tmp_path):
        led = _ledger(tmp_path)
        # An unused skill with a recency boost still outranks an unused skill
        # with none (cold-start protection), but never beats a used one on hits.
        boosted = led.score("new", recency_boost=time.time())
        plain = led.score("stale", recency_boost=0.0)
        assert boosted[0] == plain[0] == 0.0
        assert boosted[1] > plain[1]

    def test_persist_roundtrip(self, tmp_path):
        led = _ledger(tmp_path)
        # Suppress the debounced background-thread flush so this test exercises
        # the explicit flush deterministically (no race between the two writers).
        led._last_flush = time.time()
        led.record("x")
        led.record("x")
        assert led.flush() is True
        # A fresh ledger over the same path restores the tally.
        led2 = _ledger(tmp_path)
        assert led2.score("x")[0] == 2.0

    def test_missing_file_is_empty(self, tmp_path):
        led = _ledger(tmp_path)  # no file yet
        assert led.score("anything")[0] == 0.0

    def test_corrupt_file_is_ignored(self, tmp_path):
        (tmp_path / "skill-usage.json").write_text("{ not json ]")
        led = _ledger(tmp_path)  # must not raise
        assert led.score("anything")[0] == 0.0

    def test_ttl_drops_stale_entries_on_load(self, tmp_path):
        stale_ts = time.time() - _MAX_AGE_SECS - 100
        fresh_ts = time.time()
        (tmp_path / "skill-usage.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "keys": {
                        "old": {"hits": 99, "last_seen": stale_ts},
                        "new": {"hits": 1, "last_seen": fresh_ts},
                    },
                }
            )
        )
        led = _ledger(tmp_path)
        assert led.score("old")[0] == 0.0  # dropped by TTL
        assert led.score("new")[0] == 1.0

    def test_last_use_outlives_the_ranking_ttl(self, tmp_path):
        # An old-format file: the 45-day entry leaves ranking but last_use keeps it.
        old_ts = time.time() - 45 * 24 * 60 * 60
        (tmp_path / "skill-usage.json").write_text(
            json.dumps({"version": 1, "keys": {"old": {"hits": 3, "last_seen": old_ts}}})
        )
        led = _ledger(tmp_path)
        assert led.score("old")[0] == 0.0
        assert led.last_use("old") == old_ts
        led._last_flush = time.time()
        led.record("other")
        assert led.flush() is True
        data = json.loads((tmp_path / "skill-usage.json").read_text())
        assert "old" not in data["keys"]
        assert data["last_used"]["old"] == old_ts
        assert _ledger(tmp_path).last_use("old") == old_ts

    def test_last_use_past_retention_is_dropped(self, tmp_path):
        gone_ts = time.time() - skill_usage._LAST_USE_RETAIN_SECS - 100
        (tmp_path / "skill-usage.json").write_text(
            json.dumps({"version": 1, "keys": {}, "last_used": {"gone": gone_ts, "bad": "x"}})
        )
        led = _ledger(tmp_path)
        assert led.last_use("gone") == 0.0
        assert led.last_use("bad") == 0.0

    @pytest.mark.parametrize("literal", ["NaN", "Infinity", "-Infinity"])
    def test_a_non_finite_time_is_dropped_on_load(self, tmp_path, literal):
        # No TTL can expire a NaN or Infinity time, so the load drops the entry.
        # json.dumps writes these literals, and json.loads reads them back.
        (tmp_path / "skill-usage.json").write_text(
            '{"version": 1, "keys": {"bad": {"hits": 5, "last_seen": %s}, '
            '"good": {"hits": 1, "last_seen": %r}}}' % (literal, time.time())
        )
        led = _quiet(tmp_path)
        assert led.score("bad") == (0.0, 0.0)
        assert led.score("good")[0] == 1.0

        led.record("good")
        assert led.flush() is True
        saved = json.loads((tmp_path / "skill-usage.json").read_text())
        assert set(saved["keys"]) == {"good"}
        json.dumps(saved, allow_nan=False)

    def test_flush_noop_when_clean(self, tmp_path):
        led = _ledger(tmp_path)
        assert led.flush() is False  # nothing recorded → nothing to write


def _quiet(tmp_path) -> SkillUsageLedger:
    """A ledger whose debounce is armed, so the explicit flush is the only writer.

    ``_last_flush`` starts at 0.0, so the first ``record`` would spawn the
    background flush thread and race the assertions below — it snapshots under
    the lock, so it can win the rename carrying a different tally.
    """
    led = _ledger(tmp_path)
    led._last_flush = time.time()
    return led


class TestPersistenceWithoutPosixFchmod:
    """The ledger has to persist where ``os.fchmod`` does not exist.

    The attribute is hidden rather than these tests being confined to Windows, so
    the guard runs on the POSIX matrix that carries most of CI. ``IS_POSIX`` is
    flipped with it because ``fchmod_safe`` only reaches ``os.fchmod`` on POSIX:
    deleting the name alone would exercise a combination no platform is ever in.
    """

    @staticmethod
    def _as_windows(monkeypatch) -> None:
        monkeypatch.delattr(os, "fchmod", raising=False)
        assert not hasattr(os, "fchmod"), "precondition: os.fchmod must be hidden"
        monkeypatch.setattr(platform_compat, "IS_POSIX", False)
        monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
        # The flush's file lock then takes the msvcrt branch, which this host lacks.
        monkeypatch.setattr(platform_compat, "msvcrt", _FakeMsvcrt([]), raising=False)

    def test_flush_persists_when_os_fchmod_is_absent(self, tmp_path, monkeypatch):
        self._as_windows(monkeypatch)
        led = _quiet(tmp_path)
        led.record("x")
        led.record("x")

        assert led.flush() is True, "the tally must reach disk, not be dropped"
        # Assert the RELOAD, not the in-memory tally: a fresh ledger is what the
        # ranking consults on the next run, and only that proves persistence.
        assert _ledger(tmp_path).score("x")[0] == 2.0
        # Cleared before the write and left cleared on success — a re-armed flag
        # here would mean a successful write was recorded as failed.
        assert led._dirty is False

    def test_failed_write_rearms_dirty_so_the_next_flush_retries(self, tmp_path, monkeypatch):
        self._as_windows(monkeypatch)
        real = skill_usage.atomic_write
        attempts: list[object] = []

        def flaky(path, content, **kwargs):
            attempts.append(path)
            if len(attempts) == 1:
                raise OSError("transient write failure")
            return real(path, content, **kwargs)

        monkeypatch.setattr(skill_usage, "atomic_write", flaky)
        led = _quiet(tmp_path)
        led.record("x")

        assert led.flush() is False
        assert led._dirty is True, "a failed write must re-arm, or the tally is lost"
        assert not (tmp_path / "skill-usage.json").exists()

        assert led.flush() is True
        assert len(attempts) == 2
        assert _ledger(tmp_path).score("x")[0] == 1.0


def _inside_window(led: SkillUsageLedger) -> SkillUsageLedger:
    """Park the debounce far in the future, so ``record`` never spawns a write.

    Unlike ``_quiet`` this does not depend on how much wall time passes between
    two lines: every ``record`` lands inside the window however slow the runner.
    """
    led._last_flush = float("inf")
    return led


class _ObservedLock:
    """A lock that signals when a second caller starts waiting on it."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._entries = 0
        self.second_waiting = threading.Event()

    def __enter__(self) -> None:
        self._entries += 1
        if self._entries == 2:
            self.second_waiting.set()
        self._lock.acquire()

    def __exit__(self, *_exc) -> None:
        self._lock.release()


class TestShutdownFlush:
    """A hit ``record()`` accepted inside the debounce window must reach disk.

    ``record`` only spawns the flush thread when ``_FLUSH_DEBOUNCE_SECS`` have
    passed since the last write, and that thread is a daemon. The gateway exits
    through ``os._exit``, so a restart or upgrade inside the window dropped every
    hit it had just accepted. ``flush_all_for_shutdown`` is the shutdown write;
    the debounce itself is unchanged.
    """

    def test_records_inside_window_still_do_not_write(self, tmp_path):
        # The debounce is a deliberate write-rate limit; the shutdown flush must
        # not turn record() into a write-per-hit path.
        led = _inside_window(_ledger(tmp_path))
        for i in range(50):
            led.record(f"k{i}")
        assert not (tmp_path / "skill-usage.json").exists()
        assert led.dirty
        led.flush()  # leave nothing dirty behind this test
        assert not led.dirty

    def test_flush_all_for_shutdown_writes_every_live_ledger(self, tmp_path, monkeypatch):
        monkeypatch.setattr(skill_usage, "_live_ledgers", weakref.WeakSet())
        one = _inside_window(SkillUsageLedger(tmp_path / "one.json"))
        two = _inside_window(SkillUsageLedger(tmp_path / "two.json"))
        one.record("x")
        two.record("y")
        assert skill_usage.flush_all_for_shutdown() is True
        assert SkillUsageLedger(tmp_path / "one.json").score("x")[0] == 1.0
        assert SkillUsageLedger(tmp_path / "two.json").score("y")[0] == 1.0

    def test_flush_all_for_shutdown_reports_a_failed_write(self, tmp_path, monkeypatch):
        monkeypatch.setattr(skill_usage, "_live_ledgers", weakref.WeakSet())
        led = _inside_window(_ledger(tmp_path))
        led.record("x")

        def _disk_full(*_a, **_k):
            raise OSError("no space left on device")

        monkeypatch.setattr(skill_usage, "atomic_write", _disk_full)
        assert skill_usage.flush_all_for_shutdown() is False
        assert led.dirty, "a failed write stays dirty so a later flush retries"

    def test_flush_all_for_shutdown_with_no_ledger(self, monkeypatch):
        monkeypatch.setattr(skill_usage, "_live_ledgers", weakref.WeakSet())
        assert skill_usage.flush_all_for_shutdown() is True

    def test_the_registry_does_not_pin_a_ledger(self, tmp_path, monkeypatch):
        monkeypatch.setattr(skill_usage, "_live_ledgers", weakref.WeakSet())
        led = _ledger(tmp_path)
        ref = weakref.ref(led)
        del led
        gc.collect()
        assert ref() is None
        assert len(skill_usage._live_ledgers) == 0

    def test_an_older_inflight_write_cannot_land_after_the_shutdown_flush(
        self, tmp_path, monkeypatch
    ):
        # A daemon flush took its snapshot ({a}) and is mid-write when the
        # shutdown flush runs with {a, b}. Writes are serialized, so the shutdown
        # flush waits and the newer tally is what stays on disk.
        real_write = skill_usage.atomic_write
        first_started = threading.Event()
        release_first = threading.Event()
        calls = []

        def _slow_first(path, data, **kw):
            calls.append(set(json.loads(data)["keys"]))
            if len(calls) == 1:
                first_started.set()
                release_first.wait(5)
            return real_write(path, data, **kw)

        monkeypatch.setattr(skill_usage, "atomic_write", _slow_first)
        led = _inside_window(_ledger(tmp_path))
        lock = _ObservedLock()
        led._write_lock = lock
        led.record("a")
        daemon = threading.Thread(target=led.flush)
        daemon.start()
        assert first_started.wait(5)
        led.record("b")
        shutdown = threading.Thread(target=led.flush)
        shutdown.start()
        assert lock.second_waiting.wait(5)
        assert calls == [{"a"}], "the shutdown flush must not write past the in-flight one"
        release_first.set()
        daemon.join(5)
        shutdown.join(5)
        assert calls == [{"a"}, {"a", "b"}]
        saved = json.loads((tmp_path / "skill-usage.json").read_text())
        assert set(saved["keys"]) == {"a", "b"}


@pytest.fixture
def clock(monkeypatch) -> ManualClock:
    """The ledger's own clock, frozen, so each use has a known time."""
    frozen = ManualClock()
    frozen.install(monkeypatch, skill_usage)
    return frozen


def _writers(tmp_path, n: int = 2) -> list[SkillUsageLedger]:
    """Ledgers over one file, as the gateway and ``kirocrew run`` hold; only flushes write."""
    return [_inside_window(_ledger(tmp_path)) for _ in range(n)]


def _saved(tmp_path) -> dict:
    return json.loads((tmp_path / "skill-usage.json").read_text(encoding="utf-8"))


class TestTwoWritersOnOneFile:
    """A flush merges with the file: no writer erases another's uses."""

    @pytest.mark.parametrize("last", [0, 1])
    def test_neither_writer_erases_the_other(self, tmp_path, clock, last):
        writers = _writers(tmp_path)
        writers[0].record("gateway-used")
        writers[1].record("cli-used")
        assert writers[1 - last].flush() is True
        assert writers[last].flush() is True

        saved = _saved(tmp_path)
        assert set(saved["keys"]) == set(saved["last_used"]) == {"gateway-used", "cli-used"}
        assert [_ledger(tmp_path).score(k)[0] for k in ("cli-used", "gateway-used")] == [1, 1]

    def test_a_shared_skill_counts_each_hit_once_and_later_use(self, tmp_path, clock, monkeypatch):
        gateway, cli = _writers(tmp_path)
        gateway.record("shared")
        gateway.record("shared")
        clock.advance(60)
        cli.record("shared")
        assert cli.flush() is True
        assert gateway.flush() is True  # the older use is the one written last

        assert _saved(tmp_path)["keys"]["shared"] == {"hits": 3, "last_seen": clock.time()}
        assert _saved(tmp_path)["last_used"]["shared"] == clock.time()
        # Each side's next hit is added once, a retried write's too: none is counted twice.
        gateway.record("shared")
        cli.record("shared")
        with monkeypatch.context() as m:  # the gateway's write fails; the other one lands first
            m.setattr(skill_usage, "atomic_write", Mock(side_effect=OSError("disk full")))
            assert gateway.flush() is False
        assert cli.flush() is True
        assert gateway.flush() is True
        assert _saved(tmp_path)["keys"]["shared"]["hits"] == 5

    def test_a_flush_that_cannot_read_the_file_writes_nothing(self, tmp_path, clock, monkeypatch):
        gateway, cli = _writers(tmp_path)
        cli.record("cli-used")
        assert cli.flush() is True
        gateway.record("gateway-used")
        with monkeypatch.context() as m:  # EIO: a new ledger starts empty; a flush writes nothing
            m.setattr(skill_usage.Path, "read_text", Mock(side_effect=OSError("EIO")))
            assert gateway.flush() is False and gateway.dirty and not _ledger(tmp_path).snapshot()
        assert gateway.flush() is True
        assert set(_saved(tmp_path)["keys"]) == {"cli-used", "gateway-used"}

    @pytest.mark.parametrize(
        "damage",
        [None, b"", b"{ not json ]", b"[1, 2]", b"\xff\xfe\x00"],
        ids=["missing", "empty", "not-json", "not-an-object", "not-utf8"],
    )
    def test_a_missing_or_damaged_file_at_flush_is_rewritten(self, tmp_path, clock, damage):
        (led,) = _writers(tmp_path, 1)
        led.record("kept")
        assert led.flush() is True
        led.record("kept")
        if damage is None:
            (tmp_path / "skill-usage.json").unlink()
        else:
            (tmp_path / "skill-usage.json").write_bytes(damage)

        assert led.flush() is True
        assert _saved(tmp_path)["keys"] == {"kept": {"hits": 2, "last_seen": clock.time()}}

    def test_a_row_the_merge_cannot_read_is_dropped_and_the_rest_kept(self, tmp_path, clock):
        (led,) = _writers(tmp_path, 1)
        now = clock.time()
        other = {"bad": {"hits": "x"}, "theirs": {"hits": 2, "last_seen": now}}
        doc = {"keys": other, "last_used": {"theirs": now, "junk": "x"}}
        (tmp_path / "skill-usage.json").write_text(json.dumps(doc))
        led.record("mine")

        assert led.flush() is True
        saved = _saved(tmp_path)
        assert saved["keys"] == {"mine": {"hits": 1, "last_seen": now}, "theirs": other["theirs"]}
        assert saved["last_used"] == {"mine": now, "theirs": now}

    def test_a_skill_one_side_dropped_as_stale_keeps_its_last_use_only(self, tmp_path, clock):
        (gateway,) = _writers(tmp_path, 1)
        gateway.record("idle")
        used_at = clock.time()
        assert gateway.flush() is True
        clock.advance(_MAX_AGE_SECS + 60)
        (cli,) = _writers(tmp_path, 1)  # loaded past the ranking TTL: "idle" is not ranked
        assert cli.score("idle")[0] == 0.0
        cli.record("fresh")
        assert cli.flush() is True
        gateway.record("other")  # the gateway still holds "idle" in memory

        assert gateway.flush() is True
        saved = _saved(tmp_path)
        assert set(saved["keys"]) == {"fresh", "other"}  # the stale "idle" is not ranked again
        assert saved["last_used"] == {"idle": used_at, "fresh": clock.time(), "other": clock.time()}

    def test_the_merge_runs_inside_the_file_lock_or_not_at_all(self, tmp_path, monkeypatch):
        (led,) = _writers(tmp_path, 1)
        led.record("a")
        events: list[str] = []
        lock, load = skill_usage.file_lock, SkillUsageLedger._load

        @contextlib.contextmanager
        def _seen(fd, **kw):
            with lock(fd, **kw):
                events.append(f"lock {kw['timeout']}s")  # each waits SHUTDOWN_FLUSH_SECS at most
                yield
                events.append("unlock")

        monkeypatch.setattr(skill_usage, "file_lock", Mock(side_effect=OSError("not taken")))
        assert led.flush() is False
        led.refresh()  # a lock not taken: nothing is read, and nothing raises
        assert led.dirty and not (tmp_path / "skill-usage.json").exists()
        monkeypatch.setattr(skill_usage, "file_lock", _seen)
        monkeypatch.setattr(SkillUsageLedger, "_load", lambda s: events.append("read") or load(s))
        monkeypatch.setattr(skill_usage, "atomic_write", lambda *a, **k: events.append("write"))

        assert led.flush() is True
        led.refresh()
        assert events == ["lock 2.0s", "read", "write", "unlock", "lock 2.0s", "read", "unlock"]
