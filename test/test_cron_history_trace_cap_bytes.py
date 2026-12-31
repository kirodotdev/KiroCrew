"""``cron_history.cron_trace_cap_kb`` bounds a run's trace in kilobytes of UTF-8, not characters.

The setting is "Max kilobytes for run trace field" and the store's attribute is in
bytes (``CronHistoryStore.reconfigure``). A trace in a script that takes more than one
UTF-8 byte a character (accented Latin, Chinese, Japanese, Korean, emoji) is cut at
the same byte budget as an English one, and on a whole character.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kiro_crew.cron_history import CronHistoryStore, CronRunRecord

_MARKER = "\n...[truncated]"
_CAP_KB = 50
_CAP = _CAP_KB * 1024


def _utf8_len(text: str) -> int:
    return len(text.encode("utf-8", "surrogatepass"))


def _stored_trace(tmp_path: Path, trace: str, cap_kb: int = _CAP_KB) -> str:
    store = CronHistoryStore(base_dir=tmp_path, cron_trace_cap_kb=cap_kb)
    record = CronRunRecord(
        run_id="r1",
        job_id="daily-report",
        job_name="Daily report",
        trigger="schedule",
        started_at=0.0,
        finished_at=1.0,
        duration_ms=1000,
        status="success",
        summary="done",
        trace=trace,
    )
    assert store.append_sync(record)
    line = (tmp_path / "cron-history" / "daily-report.jsonl").read_text(encoding="utf-8")
    return json.loads(line)["trace"]


@pytest.mark.parametrize(
    "unit",
    ["été ", "日报已生成。", "🙂", "\udcff"],
    ids=["accented-latin", "cjk", "emoji", "lone-surrogate"],
)
def test_a_multibyte_trace_is_cut_at_the_kilobyte_cap_on_a_whole_character(
    tmp_path: Path, unit: str
) -> None:
    trace = unit * (2 * _CAP // len(unit))  # twice the cap in characters, more in bytes
    kept = _stored_trace(tmp_path, trace)
    assert kept.endswith(_MARKER)
    body = kept[: -len(_MARKER)]
    # At most the cap, and at most one character (4 bytes) short of it.
    assert (
        _CAP - 4 < _utf8_len(body) <= _CAP
    ), f"kept {_utf8_len(body)} bytes ({len(body)} characters) under a {_CAP_KB} KB cap"
    assert trace.startswith(body)


def test_an_ascii_trace_is_cut_at_exactly_the_cap(tmp_path: Path) -> None:
    trace = "line of output\n" * 10_000
    assert _stored_trace(tmp_path, trace) == trace[:_CAP] + _MARKER


@pytest.mark.parametrize(
    "trace", ["完成 " * 1000, "é" * (_CAP // 2)], ids=["under-the-cap", "exactly-the-cap"]
)
def test_a_trace_within_the_cap_is_unchanged(tmp_path: Path, trace: str) -> None:
    assert _stored_trace(tmp_path, trace) == trace


@pytest.mark.parametrize(
    "trace", ["ok\n" * 100, "x" * (200 * 1024)], ids=["short", "over-the-default-cap"]
)
def test_a_zero_trace_cap_keeps_every_trace_whole(tmp_path: Path, trace: str) -> None:
    # 0 means no limit, as it does on the record caps (``_trim_file`` skips at 0).
    assert _stored_trace(tmp_path, trace, cap_kb=0) == trace
