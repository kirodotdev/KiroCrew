"""A KAS session's tool calls from before the 30-day window stay out of the window.

A KAS session is counted from its usage rows of the window. Its record on disk
holds EVERY turn the session ever ran, and it fills in the tool calls of the
window's turns that no row counted (a row written before ``tool_calls``). Only
the record's calls inside the window may fill in, so a session started before
the window does not file its older calls under its first day in it.

One instant is frozen for the test data and for every clock the parse reads.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pytest

import kiro_crew.dashboard.handlers.usage as usage_mod
import kiro_crew.dashboard.handlers.usage_sessions as sessions_mod
import kiro_crew.dashboard.handlers.usage_spend as spend_mod
import kiro_crew.dashboard.handlers.usage_store as store_mod
from kiro_crew.dashboard.handlers.usage import _parse_sessions
from kiro_crew.testing.clock import ManualClock

FROZEN_LOCAL = datetime(2026, 10, 2, 12, 0)


def _noon(days_ago: int) -> datetime:
    return (FROZEN_LOCAL - timedelta(days=days_ago)).astimezone()


def _kas_stamp(when: datetime) -> str:
    """*when* as a KAS record stamps its rows: UTC, to the millisecond, with ``Z``."""
    return when.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


@pytest.fixture
def kas(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Writers for one KAS session's record and usage rows, the clock, and the parse."""
    clock = ManualClock(start=FROZEN_LOCAL.timestamp())
    clock.install(monkeypatch, sessions_mod, time=True, datetime=True)
    clock.install(monkeypatch, store_mod, time=False, datetime=True)
    clock.install(monkeypatch, spend_mod, time=True, datetime=False)
    monkeypatch.setattr(sessions_mod, "_TRANSCRIPT_COUNTS", {})
    shards = tmp_path / "tokens"
    shards.mkdir()
    monkeypatch.setattr(usage_mod, "_TOKEN_USAGE_DIR", shards)
    cli = tmp_path / "sessions" / "cli"
    cli.mkdir(parents=True)
    record = tmp_path / "sessions" / "bucket" / "sess_long" / "messages.jsonl"
    record.parent.mkdir(parents=True)

    def write_record(turns: list[tuple[datetime, int]], undated_calls: int = 0) -> None:
        """One prompt, *n* tool calls and one reply per ``(when, n)`` turn, then
        *undated_calls* tool calls whose rows carry no timestamp."""
        rows: list[dict] = []
        for when, calls in turns:
            stamp = _kas_stamp(when)
            rows.append({"timestamp": stamp, "payload": {"type": "user"}})
            rows += [{"timestamp": stamp, "payload": {"type": "tool_call"}}] * calls
            rows.append(
                {"timestamp": stamp, "payload": {"type": "assistant", "operationType": "Say"}}
            )
        rows += [{"payload": {"type": "tool_call"}}] * undated_calls
        record.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
        last = turns[-1][0].timestamp()
        os.utime(record, (last, last))

    def write_rows(rows: list[tuple[datetime, int | None]]) -> None:
        """One usage row per ``(when, tool_calls)`` turn; ``None`` leaves the field off."""
        by_day: dict[str, list[str]] = {}
        for when, calls in rows:
            row = {
                "_type": "tokens",
                "ts": when.isoformat(),
                "provider": "acp",
                "harness": "kas",
                "slot": "chat-1-1",
                "acp_session_id": "sess_long",
                "credits": 0.1,
            }
            if calls is not None:
                row["tool_calls"] = calls
            by_day.setdefault(f"{when:%Y-%m-%d}", []).append(json.dumps(row) + "\n")
        for day, lines in by_day.items():
            (shards / f"{day}.jsonl").write_text("".join(lines), encoding="utf-8")

    def parse() -> dict:
        with patch.object(usage_mod, "_SESSIONS_DIR", cli):
            return _parse_sessions()

    return write_record, write_rows, clock, parse


def test_tool_calls_from_before_the_window_are_not_added_to_it(kas) -> None:
    write_record, write_rows, _clock, parse = kas
    old, today = _noon(40), _noon(0)
    # A chat started 40 days ago: that day's turn ran 5 tool calls, today's 2.
    write_record([(old, 5), (today, 2)])
    write_rows([(old, 5), (today, 2)])

    r = parse()

    assert (r["total_sessions"], r["total_messages"]) == (1, 2)
    assert r["today"] == {"sessions": 1, "messages": 2, "tool_calls": 2}
    assert r["total_tool_calls"] == 2
    # The counts cache keeps the times of the window's calls alone.
    assert [len(entry[5]) for entry in sessions_mod._TRANSCRIPT_COUNTS.values()] == [2]


def test_the_record_fills_in_only_the_window_turns_no_row_counted(kas) -> None:
    write_record, write_rows, _clock, parse = kas
    old, earlier, today = _noon(40), _noon(3), _noon(0)
    # The turn 3 days ago was written before ``tool_calls``; its 3 calls come
    # from the record. The 5 from 40 days ago stay out.
    write_record([(old, 5), (earlier, 3), (today, 2)])
    write_rows([(old, None), (earlier, None), (today, 2)])

    r = parse()

    assert (r["total_sessions"], r["total_messages"], r["total_tool_calls"]) == (1, 4, 5)
    # The session, the record's fill-in with it, is filed under its first day in the
    # window; today keeps a row for its spend.
    days = {h["date"]: h["tool_calls"] for h in r["daily_history"]}
    assert days == {f"{earlier:%Y-%m-%d}": 5, f"{today:%Y-%m-%d}": 0}


def test_a_window_turn_no_row_recorded_still_counts_from_the_record(kas) -> None:
    write_record, write_rows, _clock, parse = kas
    yesterday, today = _noon(1), _noon(0)
    # Yesterday's turn ran 4 tool calls and wrote no usage row; today's row says 2.
    write_record([(yesterday, 4), (today, 2)])
    write_rows([(today, 2)])

    r = parse()

    assert (r["total_sessions"], r["total_messages"], r["total_tool_calls"]) == (1, 2, 6)


def test_an_unchanged_record_follows_the_window_as_it_moves(
    kas, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_record, write_rows, clock, parse = kas
    edge, today = _noon(29), _noon(0)
    # The turn 29 days ago was written before ``tool_calls``, so the record
    # fills in its 3 calls; two days on, that turn has left the window.
    write_record([(edge, 3), (today, 2)])
    write_rows([(edge, None), (today, 2)])
    reads: list[str] = []
    real_count = sessions_mod._count_transcript

    def counting(path: Path, kas_record: bool):
        reads.append(path.parent.name)
        return real_count(path, kas_record)

    monkeypatch.setattr(sessions_mod, "_count_transcript", counting)

    assert parse()["total_tool_calls"] == 5
    clock.advance(2 * 86400)
    assert parse()["total_tool_calls"] == 2
    # The second parse counted the cached call times; it read nothing.
    assert reads == ["sess_long"]


def test_a_call_without_a_timestamp_counts_inside_the_window(kas) -> None:
    write_record, write_rows, _clock, parse = kas
    old, today = _noon(40), _noon(0)
    # Every row predates ``tool_calls``, so the record fills in: today's 2 calls
    # and the one whose row carries no time, which no window can place outside
    # (main counts every call of the record). The 5 from 40 days ago stay out.
    write_record([(old, 5), (today, 2)], undated_calls=1)
    write_rows([(old, None), (today, None)])

    assert parse()["total_tool_calls"] == 3
