"""Tests for SEL.prune() streaming rewrite + concurrency safety.

Covers:
  - Streaming correctness: garbage lines go, and old records only with their whole segment
  - Atomic replacement: no partial state observable
  - Concurrency: appends from another thread during prune are not lost
"""
from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from kiro_crew.sel import SecurityEvent, SecurityEventLog


@pytest.fixture(autouse=True)
def reset_singleton():
    """Reset the SEL singleton between tests."""
    SecurityEventLog._instance = None
    SecurityEventLog._initialized = False
    yield
    SecurityEventLog._instance = None
    SecurityEventLog._initialized = False


def _make_entry(ts: datetime, tool: str = "test_tool") -> str:
    """Create a valid SEL JSONL entry with given timestamp."""
    return json.dumps({
        "timestamp": ts.isoformat(),
        "event": "tool_call",
        "tool": tool,
        "session_key": "test:1",
        "outcome": "ok",
        "hmac": "deadbeef",
    })


def _stored_lines(log: SecurityEventLog) -> list[str]:
    """Every line on disk, oldest first: the closed segments, then the live log."""
    return [
        line
        for path in [*log._segments_oldest_first(), log._path]
        for line in path.read_text(encoding="utf-8").splitlines()
    ]


def _stored_tools(log: SecurityEventLog) -> list[str]:
    """The ``tool`` of every seeded record on disk; a rotation record has none."""
    return [data["tool"] for data in map(json.loads, _stored_lines(log)) if "tool" in data]


class TestPruneStreamingCorrectness:
    """What one streamed prune keeps, drops and counts."""

    def test_prune_old_new_garbage(self, tmp_path: Path) -> None:
        """Only the garbage goes; an old record stays with the records chained after it."""
        now = datetime.now(tz=timezone.utc)
        old_ts = now - timedelta(days=100)
        new_ts = now - timedelta(hours=1)

        lines = [
            _make_entry(old_ts, "old1"),
            _make_entry(old_ts, "old2"),
            _make_entry(new_ts, "new1"),
            "not valid json at all",
            _make_entry(new_ts, "new2"),
            "",  # blank line
            "{malformed",
            _make_entry(new_ts, "new3"),
        ]
        sel_file = tmp_path / "security_events.jsonl"
        sel_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

        log = SecurityEventLog(base_dir=tmp_path, sync=True)
        removed = log.prune(keep_days=30)

        assert removed == 2
        assert len(log._segments_oldest_first()) == 1
        assert _stored_tools(log) == ["old1", "old2", "new1", "new2", "new3"]

    def test_prune_nothing_old(self, tmp_path: Path) -> None:
        """All entries are recent — file unchanged, 0 removed."""
        now = datetime.now(tz=timezone.utc)
        new_ts = now - timedelta(hours=1)

        lines = [_make_entry(new_ts, f"t{i}") for i in range(5)]
        sel_file = tmp_path / "security_events.jsonl"
        original_content = "\n".join(lines) + "\n"
        sel_file.write_text(original_content, encoding="utf-8")

        log = SecurityEventLog(base_dir=tmp_path, sync=True)
        removed = log.prune(keep_days=30)

        assert removed == 0
        # File content unchanged (no temp file replace happened)
        assert sel_file.read_text(encoding="utf-8") == original_content

    def test_prune_all_old(self, tmp_path: Path) -> None:
        """All entries expired — every one goes, and only the rotation record is left."""
        old_ts = datetime.now(tz=timezone.utc) - timedelta(days=100)

        lines = [_make_entry(old_ts, f"t{i}") for i in range(3)]
        sel_file = tmp_path / "security_events.jsonl"
        sel_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

        log = SecurityEventLog(base_dir=tmp_path, sync=True)
        removed = log.prune(keep_days=30)

        assert removed == 3
        assert log._segments_oldest_first() == []
        assert [json.loads(line)["event_type"] for line in _stored_lines(log)] == ["sel_rotation"]

    def test_prune_nonexistent_file(self, tmp_path: Path) -> None:
        """Prune on missing file returns 0."""
        log = SecurityEventLog(base_dir=tmp_path, sync=True)
        assert log.prune(keep_days=30) == 0


class TestPruneAtomicity:
    """Verify prune uses atomic temp-file replacement."""

    def test_no_partial_state(self, tmp_path: Path) -> None:
        """After prune, the files contain only full valid lines — no partial writes."""
        now = datetime.now(tz=timezone.utc)
        old_ts = now - timedelta(days=100)
        new_ts = now - timedelta(hours=1)

        lines = [_make_entry(old_ts)] * 50 + [_make_entry(new_ts, f"s{i}") for i in range(50)]
        sel_file = tmp_path / "security_events.jsonl"
        sel_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

        log = SecurityEventLog(base_dir=tmp_path, sync=True)
        removed = log.prune(keep_days=30)

        assert removed == 0
        stored = [json.loads(line) for line in _stored_lines(log)]
        assert len(stored) == 101  # every seeded record plus the rotation record
        assert all("timestamp" in data for data in stored)

    def test_temp_file_cleaned_on_no_removal(self, tmp_path: Path) -> None:
        """When nothing to prune, no temp file left behind."""
        new_ts = datetime.now(tz=timezone.utc) - timedelta(hours=1)
        sel_file = tmp_path / "security_events.jsonl"
        sel_file.write_text(_make_entry(new_ts) + "\n", encoding="utf-8")

        log = SecurityEventLog(base_dir=tmp_path, sync=True)
        log.prune(keep_days=30)

        # No .sel_prune_*.tmp files left
        temps = list(tmp_path.glob(".sel_prune_*"))
        assert temps == []

    @pytest.mark.parametrize("with_old", [True, False])
    def test_next_prune_removes_temp_left_by_a_killed_prune(
        self, tmp_path: Path, with_old: bool
    ) -> None:
        """A prune killed mid-rewrite leaves its temp; the next prune removes it."""
        now = datetime.now(tz=timezone.utc)
        lines = [_make_entry(now - timedelta(hours=1), "keep")]
        if with_old:
            lines.insert(0, _make_entry(now - timedelta(days=100), "old"))
        sel_file = tmp_path / "security_events.jsonl"
        sel_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
        orphan = tmp_path / ".sel_prune_k1lled00.tmp"
        orphan.write_text(_make_entry(now) + "\n", encoding="utf-8")
        neighbour = tmp_path / ".sel_prune_notes.txt"
        neighbour.write_text("not a prune temp", encoding="utf-8")

        log = SecurityEventLog(base_dir=tmp_path, sync=True)
        assert log.prune(keep_days=30) == 0

        assert not orphan.exists()
        assert neighbour.read_text(encoding="utf-8") == "not a prune temp"
        assert _stored_tools(log) == (["old", "keep"] if with_old else ["keep"])

    def test_prune_without_the_rotation_lock_leaves_temps_alone(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Without the rotation lock a sibling's prune may own the temp, so keep it."""
        now = datetime.now(tz=timezone.utc)
        sel_file = tmp_path / "security_events.jsonl"
        sel_file.write_text(_make_entry(now - timedelta(days=100)) + "\n", encoding="utf-8")
        in_flight = tmp_path / ".sel_prune_running.tmp"
        in_flight.write_text("", encoding="utf-8")

        log = SecurityEventLog(base_dir=tmp_path, sync=True)
        monkeypatch.setattr(log, "_open_rotation_lock", lambda: None)
        log.prune(keep_days=30)

        assert in_flight.exists()


class TestPruneConcurrency:
    """Verify appends from another thread during prune are not lost."""

    def test_concurrent_appends_not_lost(self, tmp_path: Path) -> None:
        """Appends racing with prune are preserved and keepers survive.

        Runs prune and appends in PARALLEL threads (production sync=False
        writer). Prune calls flush() first to drain the queue, then takes the
        writer lock while it closes the live log; appends landing mid-prune are
        queued and written after that. Asserts both structural validity
        and data completeness: the 5 keepers survive and every append lands.
        """
        now = datetime.now(tz=timezone.utc)
        old_ts = now - timedelta(days=100)
        new_ts = now - timedelta(hours=1)

        # Seed with old entries that make the prune close the log + some keepers
        lines = [_make_entry(old_ts, f"old{i}") for i in range(20)]
        lines += [_make_entry(new_ts, f"existing{i}") for i in range(5)]
        sel_file = tmp_path / "security_events.jsonl"
        sel_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

        log = SecurityEventLog(base_dir=tmp_path, sync=False)

        append_count = 10
        prune_result: list[int] = []

        def do_prune() -> None:
            prune_result.append(log.prune(keep_days=30))

        def do_appends() -> None:
            for i in range(append_count):
                log.log(SecurityEvent(
                    event_id=f"concurrent_{i}",
                    timestamp=datetime.now(tz=timezone.utc).isoformat(),
                    event_type="tool_invocation",
                    caller_identity="test:concurrent",
                    agent="test",
                    source="test",
                    operation=f"concurrent_{i}",
                    outcome="ok",
                ))
                time.sleep(0.001)  # flake-ok: paces the appends so the prune interleaves with them; not a wait

        t_prune = threading.Thread(target=do_prune)
        t_append = threading.Thread(target=do_appends)
        t_prune.start()
        t_append.start()
        t_prune.join(timeout=10)
        t_append.join(timeout=10)
        assert not t_prune.is_alive() and not t_append.is_alive(), "threads hung"
        assert prune_result == [0], f"prune removed {prune_result}, expected [0]"

        # Flush to ensure all queued events are written
        log.flush()

        # Read back the files — every line valid JSON, keepers + appends all present
        tools = []
        for line in _stored_lines(log):
            data = json.loads(line)  # structural validity: raises on corruption
            tools.append(data.get("operation", "") or data.get("tool", ""))

        existing_count = sum(1 for t in tools if t.startswith("existing"))
        concurrent_count = sum(1 for t in tools if t.startswith("concurrent_"))

        assert existing_count == 5, f"Expected 5 existing entries, got {existing_count}"
        assert concurrent_count == append_count, (
            f"Expected {append_count} concurrent appends, got {concurrent_count}"
        )

    def test_appends_during_prune_not_corrupted(self, tmp_path: Path) -> None:
        """Appends interleaved with prune produce valid JSONL — no corruption."""
        now = datetime.now(tz=timezone.utc)
        old_ts = now - timedelta(days=100)
        new_ts = now - timedelta(hours=1)

        lines = [_make_entry(old_ts, f"old{i}") for i in range(10)]
        lines += [_make_entry(new_ts, f"keep{i}") for i in range(5)]
        sel_file = tmp_path / "security_events.jsonl"
        sel_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

        log = SecurityEventLog(base_dir=tmp_path, sync=False)

        # Run prune + append in separate threads to stress interleaving
        errors: list[str] = []

        def do_prune():
            try:
                log.prune(keep_days=30)
            except Exception as e:
                errors.append(f"prune: {e}")

        def do_appends():
            for i in range(20):
                try:
                    log.log(SecurityEvent(
                        event_id=f"stress_{i}",
                        timestamp=datetime.now(tz=timezone.utc).isoformat(),
                        event_type="tool_invocation",
                        caller_identity="test:stress",
                        agent="test",
                        source="test",
                        operation=f"stress_{i}",
                        outcome="ok",
                    ))
                except Exception as e:
                    errors.append(f"append {i}: {e}")
                time.sleep(0.001)  # flake-ok: paces the appends so the prune interleaves with them; not a wait

        t_prune = threading.Thread(target=do_prune)
        t_append = threading.Thread(target=do_appends)
        t_prune.start()
        t_append.start()
        t_prune.join(timeout=10)
        t_append.join(timeout=10)
        log.flush()

        assert errors == [], f"Errors during concurrent ops: {errors}"

        # Verify the files are valid JSONL — every non-empty line parses
        for line in _stored_lines(log):
            if line.strip():
                json.loads(line)  # will raise on corruption
