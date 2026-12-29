"""Off POSIX, the JSONL writers that run concurrently append through an append-only handle.

The Windows C runtime emulates ``O_APPEND`` with a seek then a write, so two writers
that reach the end of the file together write over each other and a line is lost.
Each writer here opens its file with
``platform_compat.win_open_no_reparse(..., append=True)`` there instead, whose
append-only access has the filesystem place every write at end-of-file.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

import pytest

from kiro_crew import injection_receipts, platform_compat, subagent_cost
from kiro_crew.dashboard.handlers import usage


def _append_cost_sample(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "subagents" / "cost_samples.jsonl"
    monkeypatch.setattr(subagent_cost, "_cost_log_path", lambda: path)
    subagent_cost.append_cost_sample("kirocrew", 0.5, 0.25)
    return path


def _write_token_record(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(usage, "_token_usage_dir", lambda: tmp_path / "tokens")
    now = datetime.now(timezone.utc)
    usage._write_token_record({"_type": "tokens", "credits": 1.5}, now)
    return usage._shard_path_for(now)


def _write_receipt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(injection_receipts, "_receipt_dir", lambda: tmp_path / "injections")
    now = datetime(2026, 10, 13, 15, 42, 22, tzinfo=timezone.utc)
    line = injection_receipts.build_line(
        {injection_receipts.LESSONS: {"ids": ["lesson.a"], "omitted": 0}},
        session_key="dashboard_chat-1-2",
        turn_index=4,
        user_msg_id="m-1",
        model="m",
        agent="kirocrew",
        phase="session_start",
        store="",
        now=now,
    )
    injection_receipts.write_line(line)
    return tmp_path / "injections" / f"{now.astimezone().strftime('%Y-%m-%d')}.jsonl"


@pytest.mark.parametrize(
    "write",
    [_append_cost_sample, _write_token_record, _write_receipt],
    ids=["cost-log", "usage-shard", "receipts"],
)
def test_off_posix_each_writer_appends_through_an_append_only_handle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, write
) -> None:
    if platform_compat.IS_POSIX:
        # Stand in for the Windows open with the kernel append it gives.
        def open_append(path, **_kwargs) -> int:
            return os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)

        monkeypatch.setattr(platform_compat, "IS_POSIX", False)
    else:
        open_append = platform_compat.win_open_no_reparse
    opened: list[tuple[Path, dict]] = []

    def recording_open(path, **kwargs) -> int:
        opened.append((Path(path), kwargs))
        return open_append(path, **kwargs)

    monkeypatch.setattr(platform_compat, "win_open_no_reparse", recording_open)

    path = write(tmp_path, monkeypatch)

    assert opened == [(path, {"directory": False, "links_only": True, "append": True})]
    rows = [json.loads(text) for text in path.read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 1
