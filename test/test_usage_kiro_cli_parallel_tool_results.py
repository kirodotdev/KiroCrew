"""A kiro-cli ``ToolResults`` row answers every tool use of the reply before it.

When the model calls several tools at once, kiro-cli writes ONE ``ToolResults``
row whose ``data.content`` holds one ``toolResult`` per call (the shape
``acp/client_tool_events._jsonl_tool_results`` reads back). The Usage page's
Session Activity must count each of those calls, as it counts each KAS
``tool_call`` row and each call in a usage row's ``tool_calls``.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import pytest

import kiro_crew.dashboard.handlers.usage as usage_mod
import kiro_crew.dashboard.handlers.usage_sessions as sessions_mod
import kiro_crew.dashboard.handlers.usage_store as store_mod
from kiro_crew.dashboard.handlers.usage import _parse_sessions
from kiro_crew.testing.clock import ManualClock

#: One instant for the rows and for the parser's own "today", so a run that
#: crosses local midnight cannot file the two on different days.
FROZEN_LOCAL = datetime(2026, 10, 2, 12, 0)


def _result(tool_use_id: str) -> dict:
    return {
        "kind": "toolResult",
        "data": {"toolUseId": tool_use_id, "content": [{"kind": "text", "data": "ok"}]},
    }


def _rows(stamp: str) -> list[dict]:
    return [
        {
            "kind": "Prompt",
            "timestamp": stamp,
            "data": {"content": [{"kind": "text", "data": "go"}]},
        },
        {"kind": "AssistantMessage", "timestamp": stamp, "data": {"content": []}},
        # Three parallel tool uses, answered in one row.
        {
            "kind": "ToolResults",
            "timestamp": stamp,
            "data": {"content": [_result("t1"), _result("t2"), _result("t3")]},
        },
        {"kind": "AssistantMessage", "timestamp": stamp, "data": {"content": []}},
        # One more single call.
        {"kind": "ToolResults", "timestamp": stamp, "data": {"content": [_result("t4")]}},
        {"kind": "AssistantMessage", "timestamp": stamp, "data": {"content": []}},
    ]


def test_each_tool_result_in_a_kiro_cli_row_is_a_tool_call(tmp_path: Path, monkeypatch) -> None:
    clock = ManualClock(start=FROZEN_LOCAL.timestamp())
    clock.install(monkeypatch, sessions_mod, time=True, datetime=True)
    clock.install(monkeypatch, store_mod, time=False, datetime=True)
    shards = tmp_path / "tokens"
    shards.mkdir()
    monkeypatch.setattr(usage_mod, "_TOKEN_USAGE_DIR", shards)
    monkeypatch.setattr(sessions_mod, "_TRANSCRIPT_COUNTS", {})
    cli = tmp_path / "sessions" / "cli"
    cli.mkdir(parents=True)
    stamp = FROZEN_LOCAL.astimezone().isoformat()
    (cli / "s1.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in _rows(stamp)), encoding="utf-8"
    )

    with patch.object(usage_mod, "_SESSIONS_DIR", cli):
        result = _parse_sessions()

    assert result["total_sessions"] == 1
    # Four tools ran: three in parallel, then one.
    assert result["total_tool_calls"] == 4
    assert result["today"]["tool_calls"] == 4
    assert result["avg_tools_per_session"] == 4.0


@pytest.mark.parametrize(
    ("data", "tool_calls"),
    [
        pytest.param({"content": [_result("a"), _result("b")]}, 2, id="two-results"),
        pytest.param({"content": [_result("a")]}, 1, id="one-result"),
        pytest.param({"content": [_result("a"), "junk", _result("b")]}, 2, id="junk-item"),
        pytest.param({"content": [{"kind": "text", "data": "x"}]}, 1, id="no-result-item"),
        pytest.param({"content": []}, 1, id="empty-content-list"),
        pytest.param({"content": "x"}, 1, id="content-not-a-list"),
        pytest.param([_result("a")], 1, id="data-not-an-object"),
        pytest.param(None, 1, id="no-data"),
    ],
)
def test_a_tool_results_row_adds_one_call_per_result_and_one_when_it_lists_none(
    data: object, tool_calls: int
) -> None:
    row: dict = {"kind": "ToolResults"}
    if data is not None:
        row["data"] = data
    assert sessions_mod._count_row(row, kas=False) == (0, tool_calls)
