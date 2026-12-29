"""Session Activity counts the sessions of a harness that writes no kiro transcript.

``_parse_sessions`` counts kiro-cli and KAS sessions from their transcripts. A
Claude Code session writes neither, so it is counted from its per-turn usage rows
(``provider: claude_code``): one session per ``transcript`` key (else ``slot``),
filed under the day of its earliest row, two messages per turn (one when no
reply was delivered), no tool calls. Rows of a provider whose sessions write
transcripts are never counted twice, and a subagent is not a session.

One instant is frozen for the test data and for the parser's own "today", so a
run that crosses local midnight cannot file the two on different days.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest

import kiro_crew.dashboard.handlers.usage as usage_mod
import kiro_crew.dashboard.handlers.usage_sessions as sessions_mod
import kiro_crew.dashboard.handlers.usage_store as store_mod
from kiro_crew.dashboard.handlers.usage import _parse_sessions
from kiro_crew.testing.clock import ManualClock

#: The one instant every test reads, as a LOCAL wall time (naive): the product
#: keys days by the local calendar, so pinning the wall time makes "today" the
#: same day in every zone a runner can be in.
FROZEN_LOCAL = datetime(2026, 10, 2, 12, 0)


def _noon(days_ago: int) -> datetime:
    return (FROZEN_LOCAL - timedelta(days=days_ago)).astimezone()


def _day(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d")


def _row(ts: datetime, provider: str, **keys: object) -> dict[str, object]:
    return {"_type": "tokens", "ts": ts.isoformat(), "provider": provider, "credits": 0.0, **keys}


def _write_shard(shard_dir: Path, day: str, rows: list[object]) -> None:
    (shard_dir / f"{day}.jsonl").write_text(
        "\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8"
    )


@pytest.fixture
def parse(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """``_parse_sessions`` over one kiro-cli transcript today and the shard dir it returns."""
    shards = tmp_path / "tokens"
    shards.mkdir()
    monkeypatch.setattr(usage_mod, "_TOKEN_USAGE_DIR", shards)
    # One frozen clock on both modules: the shard window and the parser's own
    # "today" and cutoff must agree on what day it is.
    clock = ManualClock(start=FROZEN_LOCAL.timestamp())
    clock.install(monkeypatch, sessions_mod, time=True, datetime=True)
    clock.install(monkeypatch, store_mod, time=False, datetime=True)
    cli = tmp_path / "cli"
    cli.mkdir()
    transcript = cli / "s1.jsonl"
    transcript.write_text(
        json.dumps({"kind": "Prompt", "timestamp": _noon(0).isoformat()})
        + "\n"
        + json.dumps({"kind": "ToolResults"})
        + "\n",
        encoding="utf-8",
    )

    def run() -> dict:
        with (
            patch.object(usage_mod, "_SESSIONS_DIR", cli),
            patch.object(
                usage_mod,
                "validate_file_path",
                side_effect=lambda p: (
                    p
                    if os.path.isdir(p) or os.path.basename(p) == "messages.jsonl"
                    else str(transcript)
                ),
            ),
        ):
            return _parse_sessions()

    return shards, run


def test_claude_code_sessions_join_every_total(parse) -> None:
    shards, run = parse
    today, yesterday = _noon(0), _noon(1)
    _write_shard(
        shards,
        _day(yesterday),
        [_row(yesterday, "claude_code", transcript="dashboard:chat-1-1", slot="chat-1-1")],
    )
    _write_shard(
        shards,
        _day(today),
        [
            _row(today, "claude_code", transcript="dashboard:chat-1-1", slot="chat-1-1"),
            _row(today, "claude_code", transcript="dashboard:chat-2-2", slot="chat-2-2"),
            _row(today, "claude_code", slot="cron:nightly"),
        ],
    )
    r = run()
    # chat-1 is filed under yesterday, its first day; chat-2 and the cron slot today.
    history = {
        h["date"]: (h["sessions"], h["messages"], h["tool_calls"]) for h in r["daily_history"]
    }
    assert history == {_day(yesterday): (1, 4, 0), _day(today): (3, 5, 1)}
    assert (r["total_sessions"], r["total_messages"], r["total_tool_calls"]) == (4, 9, 1)
    assert r["today"] == {"sessions": 3, "messages": 5, "tool_calls": 1}
    assert r["all_time_sessions"] == 4


def test_a_turn_with_no_reply_is_one_message_and_a_subagent_is_no_session(parse) -> None:
    shards, run = parse
    today = _noon(0)
    _write_shard(
        shards,
        _day(today),
        [
            _row(today, "claude_code", transcript="dashboard:chat-6-6", delivered=False),
            _row(today, "claude_code", transcript="dashboard:chat-6-6", delivered=True),
            _row(today, "claude_code", slot="subagent:abc123"),
        ],
    )
    r = run()
    # The kiro-cli transcript (1 session, 1 message) plus chat-6 (1 + 2 messages).
    assert (r["total_sessions"], r["total_messages"]) == (2, 4)


def test_rows_of_a_transcript_writing_provider_are_not_counted_again(parse) -> None:
    shards, run = parse
    today = _noon(0)
    _write_shard(
        shards,
        _day(today),
        [
            _row(today, "acp", slot="chat-3-3"),
            _row(today, "kas", transcript="dashboard:chat-4-4"),
            # Passes the text pre-check (it names claude_code) but not the field test.
            _row(today, "acp", slot="chat-7-7", model="claude_code-model"),
        ],
    )
    r = run()
    assert (r["total_sessions"], r["total_messages"]) == (1, 1)


def test_rows_outside_the_window_or_without_a_key_are_skipped(parse) -> None:
    shards, run = parse
    today, old = _noon(0), _noon(40)
    _write_shard(shards, _day(old), [_row(old, "claude_code", slot="chat-5-5")])
    _write_shard(shards, _day(today), [_row(today, "claude_code"), "not a row", {"_type": "x"}])
    r = run()
    assert r["total_sessions"] == 1


@pytest.mark.parametrize(
    ("names", "sessions"),
    [
        ({"provider": ["claude_code"]}, 2),
        ({"provider": {"claude_code": 1}}, 2),
        # A counted provider still counts the row; only its harness reads as missing.
        ({"harness": ["kas"]}, 3),
        # Not counted by its provider; its model holds the text the reader looks for.
        ({"provider": "acp", "model": "claude_code", "harness": {"codex": 1}}, 2),
    ],
    ids=["provider-list", "provider-object", "harness-list", "harness-object"],
)
def test_a_provider_or_harness_that_is_not_text_reads_as_missing(parse, names, sessions) -> None:
    """Such a row (a hand edit, an older or a foreign writer) counts as the same row
    without that field does, and the parse, which the Usage page waits on, does not fail."""
    shards, run = parse
    today = _noon(0)
    row = {**_row(today, "claude_code", transcript="dashboard:chat-20-20"), **names}
    other = _row(today, "claude_code", transcript="dashboard:chat-21-21")
    _write_shard(shards, _day(today), [row, other])
    got = run()
    # The kiro-cli transcript, chat-21 and, when it still counts, chat-20.
    assert got["total_sessions"] == sessions
    kept = {k: v for k, v in row.items() if k not in ("provider", "harness") or isinstance(v, str)}
    _write_shard(shards, _day(today), [kept, other])
    assert got == run()


def test_a_slot_only_row_joins_the_transcript_session_of_its_chat(parse) -> None:
    shards, run = parse
    today, yesterday = _noon(0), _noon(1)
    # An older row names only the bare slot; a newer one the session key.
    _write_shard(shards, _day(yesterday), [_row(yesterday, "claude_code", slot="chat-8-8")])
    _write_shard(
        shards,
        _day(today),
        [_row(today, "claude_code", transcript="dashboard:chat-8-8", slot="chat-8-8")],
    )
    r = run()
    # The kiro-cli transcript plus ONE chat-8 session, filed under its first day.
    assert (r["total_sessions"], r["total_messages"]) == (2, 5)
    history = {h["date"]: h["sessions"] for h in r["daily_history"]}
    assert history == {_day(yesterday): 1, _day(today): 1}


def test_a_background_one_liner_is_no_turn_of_any_session(parse) -> None:
    shards, run = parse
    today = _noon(0)
    _write_shard(
        shards,
        _day(today),
        [
            # A folder suggestion borrows its chat's slot; a title uses the default.
            _row(today, "claude_code", slot="chat-9-9", surface="bg:folder_suggest"),
            _row(today, "claude_code", slot="_bg", surface="bg:title"),
            _row(today, "claude_code", slot="_poison_canary", surface="bg:canary"),
            _row(today, "claude_code", transcript="dashboard:chat-9-9", surface="dashboard"),
        ],
    )
    r = run()
    # The kiro-cli transcript plus chat-9's one real turn.
    assert (r["total_sessions"], r["total_messages"]) == (2, 3)


def test_sessions_of_a_harness_that_records_provider_acp_are_counted_by_harness(parse) -> None:
    shards, run = parse
    today = _noon(0)
    _write_shard(
        shards,
        _day(today),
        [
            # Codex records provider acp, as kiro-cli does; its harness tells them apart.
            _row(today, "acp", transcript="dashboard:chat-10-10", harness="codex"),
            _row(today, "acp", transcript="dashboard:chat-10-10", harness="codex"),
            _row(today, "acp", transcript="dashboard:chat-11-11", harness="pi"),
            # kiro-cli is counted from its transcripts, never from rows; a KAS row
            # counts only with the ACP session its record is named by.
            _row(today, "acp", transcript="dashboard:chat-12-12", harness="kiro"),
            _row(today, "acp", transcript="dashboard:chat-13-13", harness="kas"),
            # A row from before the field: provider acp alone counts as before.
            _row(today, "acp", transcript="dashboard:chat-14-14"),
        ],
    )
    r = run()
    # The kiro-cli transcript (1 session, 1 message), chat-10 (2 turns), chat-11 (1 turn).
    assert (r["total_sessions"], r["total_messages"]) == (3, 7)


def _kas_record(root: Path, sid: str, when: datetime) -> None:
    """A KAS record under *root* holding one prompt, one reply and two tool calls."""
    record = root / "bucket" / sid / "messages.jsonl"
    record.parent.mkdir(parents=True)
    payloads = [
        {"type": "user"},
        {"type": "tool_call"},
        {"type": "tool_call"},
        {"type": "assistant", "operationType": "Say"},
    ]
    record.write_text(
        "".join(json.dumps({"timestamp": when.isoformat(), "payload": p}) + "\n" for p in payloads),
        encoding="utf-8",
    )
    os.utime(record, (when.timestamp(), when.timestamp()))


def test_a_kas_session_keeps_its_activity_once_its_record_is_deleted(parse) -> None:
    shards, run = parse
    today, yesterday = _noon(0), _noon(1)
    _kas_record(shards.parent, "sess_kept", today)
    _write_shard(
        shards,
        _day(yesterday),
        [_row(yesterday, "acp", slot="cron:a", harness="kas", acp_session_id="sess_gone")],
    )
    _write_shard(
        shards,
        _day(today),
        [
            _row(today, "acp", slot="chat-1-1", harness="kas", acp_session_id="sess_kept"),
            _row(today, "acp", slot="chat-1-1", harness="kas", acp_session_id="sess_kept"),
        ],
    )
    r = run()
    history = {
        h["date"]: (h["sessions"], h["messages"], h["tool_calls"]) for h in r["daily_history"]
    }
    # sess_gone is counted from its row alone. sess_kept is counted once, from
    # its rows, and its record adds only its two tool calls; the kiro-cli
    # transcript adds one session, one message and one tool call today.
    assert history == {_day(yesterday): (1, 2, 0), _day(today): (2, 5, 3)}
    assert r["all_time_sessions"] == 3


def test_a_kas_session_keeps_its_tool_calls_from_its_rows(parse) -> None:
    shards, run = parse
    today = _noon(0)
    # The record says two tool calls; the rows, which win, say four.
    _kas_record(shards.parent, "sess_kept", today)
    kas = {"harness": "kas", "slot": "chat-1-1"}
    _write_shard(
        shards,
        _day(today),
        [
            _row(today, "acp", acp_session_id="sess_kept", tool_calls=3, **kas),
            _row(today, "acp", acp_session_id="sess_kept", tool_calls=1, **kas),
            # The record of sess_gone was deleted; its tool calls stay.
            _row(today, "acp", acp_session_id="sess_gone", tool_calls=5, **kas),
        ],
    )
    r = run()
    # The kiro-cli transcript adds one session, one message and one tool call.
    assert (r["total_sessions"], r["total_messages"], r["total_tool_calls"]) == (3, 7, 10)


def test_a_session_spanning_the_tool_calls_field_keeps_its_older_tool_calls(parse) -> None:
    shards, run = parse
    today = _noon(0)
    # The record holds both turns' two tool calls; only the newer row counts its one.
    _kas_record(shards.parent, "sess_kept", today)
    kas = {"harness": "kas", "slot": "chat-1-1", "acp_session_id": "sess_kept"}
    _write_shard(
        shards,
        _day(today),
        [_row(today, "acp", **kas), _row(today, "acp", tool_calls=1, **kas)],
    )
    r = run()
    # The kiro-cli transcript adds one session, one message and one tool call.
    assert (r["total_sessions"], r["total_messages"], r["total_tool_calls"]) == (2, 5, 3)


def test_the_usage_row_records_the_tool_calls_of_its_turn() -> None:
    class _Stats:
        tool_calls = [("read", "a"), ("edit", "b")]

    class _Provider:
        last_prompt_stats = _Stats()

    assert usage_mod.read_tool_calls(_Provider()) == 2
    assert usage_mod.read_tool_calls(object()) is None
    now = _noon(0)
    record = usage_mod._build_token_record("chat-1-1", "m", object(), "acp", now, tool_calls=2)
    assert record["tool_calls"] == 2
    assert "tool_calls" not in usage_mod._build_token_record("chat-1-1", "m", object(), "acp", now)


def test_a_kas_sub_agent_record_is_no_session_and_an_unnamed_record_still_counts(parse) -> None:
    shards, run = parse
    today = _noon(0)
    _kas_record(shards.parent, "sess_sub", today)
    _kas_record(shards.parent, "sess_old", today)
    _write_shard(
        shards,
        _day(today),
        [
            # A sub-agent is no session, whether or not its record is kept.
            _row(today, "acp", slot="subagent:abc", harness="kas", acp_session_id="sess_sub"),
            # A KAS row without its session id cannot be matched to a record.
            _row(today, "acp", slot="chat-2-2", harness="kas"),
        ],
    )
    r = run()
    # The kiro-cli transcript, and sess_old, whose turns no row names, from its record.
    assert (r["total_sessions"], r["total_messages"], r["total_tool_calls"]) == (2, 3, 3)


def test_every_known_harness_is_counted_from_rows_or_from_its_transcripts() -> None:
    # A harness added later must be placed: counted from its rows, or read from
    # a transcript the parse knows. Leaving it in neither drops its sessions.
    from kiro_crew.agent_sdk.backends import ACP_BACKENDS_KNOWN, backend_to_stored

    transcript_counted = {"kiro"}
    for backend in ACP_BACKENDS_KNOWN:
        harness = backend_to_stored(backend)
        assert (harness in store_mod._SHARD_COUNTED_HARNESSES) != (
            harness in transcript_counted
        ), harness


@pytest.mark.asyncio
async def test_the_usage_row_records_the_harness_of_the_session_it_ran_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(usage_mod, "_TOKEN_USAGE_DIR", tmp_path)
    seen: list[object] = []
    source = object()

    def _harness_of(provider: object) -> str:
        seen.append(provider)
        return "codex"

    monkeypatch.setattr(usage_mod, "harness_of", _harness_of)
    await usage_mod.persist_token_record_async(
        "chat-1-1", "m", {"input_tokens": 1}, provider="acp", model_source=source, emit_metric=False
    )
    (row,) = [json.loads(ln) for p in tmp_path.glob("*.jsonl") for ln in p.read_text().splitlines()]
    assert seen == [source]
    assert row["harness"] == "codex"


def test_an_unresolved_harness_leaves_the_field_off_the_row() -> None:
    now = _noon(0)
    for harness in ("", "unknown"):
        record = usage_mod._build_token_record(
            "chat-1-1", "m", object(), "acp", now, harness=harness
        )
        assert "harness" not in record


def test_each_run_of_a_cron_job_on_one_slot_is_its_own_session(parse) -> None:
    shards, run = parse
    today = _noon(0)
    _write_shard(
        shards,
        _day(today),
        [
            # One cron job, one slot, three runs: three ACP sessions.
            _row(today, "claude_code", slot="cron:nightly", acp_session_id="s-1"),
            _row(today, "claude_code", slot="cron:nightly", acp_session_id="s-2"),
            _row(today, "claude_code", slot="cron:nightly", acp_session_id="s-3"),
            # Two turns of one conversation stay one session.
            _row(today, "acp", slot="cron:hourly", harness="codex", acp_session_id="s-4"),
            _row(today, "acp", slot="cron:hourly", harness="codex", acp_session_id="s-4"),
        ],
    )
    r = run()
    # The kiro-cli transcript, three nightly runs and one hourly conversation.
    assert (r["total_sessions"], r["total_messages"]) == (5, 11)


def test_a_row_from_before_the_session_id_still_groups_by_slot(parse) -> None:
    shards, run = parse
    today = _noon(0)
    _write_shard(
        shards,
        _day(today),
        [
            _row(today, "claude_code", slot="cron:nightly"),
            _row(today, "claude_code", slot="cron:nightly"),
        ],
    )
    r = run()
    assert (r["total_sessions"], r["total_messages"]) == (2, 5)


@pytest.mark.asyncio
async def test_the_usage_row_records_the_acp_session_of_its_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(usage_mod, "_TOKEN_USAGE_DIR", tmp_path)

    class _Provider:
        session_id = "acp-session-7"

    await usage_mod.persist_token_record_async(
        "cron:nightly", "m", {}, provider="acp", model_source=_Provider(), emit_metric=False
    )
    await usage_mod.persist_token_record_async(
        "cron:nightly", "m", {}, provider="acp", emit_metric=False
    )
    # Day files in date order, so a run across midnight still reads oldest first.
    rows = [
        json.loads(ln)
        for p in sorted(tmp_path.glob("*.jsonl"))
        for ln in p.read_text().splitlines()
    ]
    assert [r.get("acp_session_id") for r in rows] == ["acp-session-7", None]
