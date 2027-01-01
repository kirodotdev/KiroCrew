"""A managed ``spawn_run`` card's finished calls: what each ran with, returned and took.

On a call's terminal result the run loop sends one ``subagent_tool_result`` frame
(``{tool_call_id, input?, output?, status, duration_ms}``, redacted, then cut to 2,000
and 4,000 characters, a cut one ending in ``…``), keeps the row with the call's title in
``SubagentInfo.tool_calls`` (the newest 50), and appends it to the run folder's
``tool_calls.jsonl`` while the run is persistent; every 50th write rewrites that file to
the kept rows instead, so a held run's file stays under 100 rows. ``GET /api/spawn/{id}`` returns the
kept rows of a held run, else the file's newest 50, as ``tool_calls``. A native KAS
child's finished call sends nothing.
"""

from __future__ import annotations

import asyncio
import importlib
import importlib.util
import json
import threading
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from handlers_messaging_coverage_helpers import _payload, _Req, _run, _state
from subagent_helpers import _mock_ctx_builder_auto_spawn, _mock_sessions

import kiro_crew.dashboard.handlers.messaging as messaging
from kiro_crew.acp.types import ACP_BACKEND_KAS
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.execution_context import execution_for_store
from kiro_crew.providers.base import (
    EVENT_SUBAGENT_ACTIVITY,
    EVENT_TOOL_CALL,
    EVENT_TOOL_CALL_UPDATE,
    EVENT_TOOL_RESULT,
    LLMEvent,
)
from kiro_crew.subagent import SubagentInfo, SubagentManager
from kiro_crew.subagent_persistence import _agent_dir
from kiro_crew.testing.synthetic_credentials import github_classic

# ``SubagentManager.spawn`` refuses -- registering no task -- while the host
# looks short of memory, which is the runner's state, not this test's input; and
# every manager a test builds is closed, so its task store's files do not leak.
pytestmark = pytest.mark.usefixtures("healthy_host_memory", "close_subagent_managers")

# The contract's values, restated so a changed cap or file name is a decision.
_INPUT_CHARS = 2_000
_OUTPUT_CHARS = 4_000
_KIND_CHARS = 32
_KEPT = 50
_FILE = "tool_calls.jsonl"

_TOKEN = github_classic()


def _module() -> ModuleType:
    """The module under test; where it does not exist the test fails by assertion."""
    name = "kiro_crew.subagent_manager.card_tool_results"
    assert importlib.util.find_spec(name) is not None, f"{name} is missing"
    return importlib.import_module(name)


async def _run_managed(
    events: list[LLMEvent], run_id: str = "tr1"
) -> tuple[SubagentInfo, list[dict]]:
    """Run one managed child whose provider streams *events*; return it and its result rows."""

    async def _stream(*_a, **_kw):  # type: ignore[no-untyped-def]
        for event in events:
            yield event

    provider = AsyncMock()
    provider.context_usage_pct = lambda: 0.0
    provider.stream = MagicMock(side_effect=lambda *a, **kw: _stream())
    sessions = _mock_sessions()
    sessions.get_or_create = AsyncMock(return_value=(provider, True, False))
    manager = SubagentManager(sessions=sessions, ctx_builder=_mock_ctx_builder_auto_spawn())
    info = SubagentInfo(execution_context=execution_for_store(""), id=run_id, task="t")
    # The folder seed runs on a worker thread; the record must not race it.
    _agent_dir(run_id).mkdir(parents=True, exist_ok=True)
    manager._log_spawned(info)
    rows: list[dict] = []

    async def _record(etype: str, _info: object, extra: dict | None = None) -> None:
        if etype == "subagent_tool_result":
            rows.append(dict(extra or {}))

    with (
        patch.object(manager, "_fire_event", side_effect=_record),
        patch("kiro_crew.subagent.Stats"),
        patch("kiro_crew.subagent.sel"),
    ):
        await manager._run_inner(info, f"subagent:{run_id}")
    return info, rows


def _call(call_id: str, **kw: Any) -> LLMEvent:
    return LLMEvent(kind=EVENT_TOOL_CALL, tool_call_id=call_id, **kw)


def _result(call_id: str, **kw: Any) -> LLMEvent:
    return LLMEvent(kind=EVENT_TOOL_RESULT, tool_call_id=call_id, **kw)


def _recorded(run_id: str) -> list[dict]:
    path = _agent_dir(run_id) / _FILE
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


# ── the frame ────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_finished_call_sends_its_latest_input_result_status_and_duration() -> None:
    # The call names no input; the refinement that follows carries it.
    info, rows = await _run_managed(
        [
            _call("tc-1", title="Read file"),
            LLMEvent(
                kind=EVENT_TOOL_CALL_UPDATE, tool_call_id="tc-1", tool_input='{"path": "a.txt"}'
            ),
            _result("tc-1", tool_output="contents", tool_final=True, tool_status="completed"),
        ]
    )

    assert len(rows) == 1
    [row] = rows
    duration = row.get("duration_ms")
    assert isinstance(duration, int) and duration >= 0
    assert row == {
        "tool_call_id": "tc-1",
        "input": '{"path": "a.txt"}',
        "output": "contents",
        "status": "completed",
        "duration_ms": duration,
    }
    assert getattr(info, "tool_calls", None) == [{**row, "tool": "Read file"}]


@pytest.mark.asyncio
async def test_the_kept_and_recorded_row_carries_the_calls_kind() -> None:
    # The card derives a collapsed row's label from the kind, so a row read back
    # after a reload needs it; the frame's row does not, its call frame sent it.
    info, rows = await _run_managed(
        [
            _call("tc-k", title="Read File", tool_kind="read", tool_input='{"path": "src/a.ts"}'),
            _result("tc-k", tool_output="contents", tool_final=True, tool_status="completed"),
        ],
        run_id="tr-kind",
    )

    [row] = rows
    assert "tool_kind" not in row
    assert getattr(info, "tool_calls", None) == [{**row, "tool": "Read File", "tool_kind": "read"}]
    assert _recorded("tr-kind") == [{**row, "tool": "Read File", "tool_kind": "read"}]


@pytest.mark.asyncio
async def test_a_kind_at_its_cap_is_kept_and_a_longer_one_is_not() -> None:
    # Every other kept field is bounded, and the record's tail read is sized for that.
    at_cap, over = "r" * _KIND_CHARS, "r" * (_KIND_CHARS + 1)
    info, rows = await _run_managed(
        [
            _call("tc-a", title="Read File", tool_kind=at_cap),
            _result("tc-a", tool_output="contents", tool_final=True, tool_status="completed"),
            _call("tc-x", title="Read File", tool_kind=over),
            _result("tc-x", tool_output="contents", tool_final=True, tool_status="completed"),
        ],
        run_id="tr-kind-long",
    )

    first, second = rows
    assert getattr(info, "tool_calls", None) == [
        {**first, "tool": "Read File", "tool_kind": at_cap},
        {**second, "tool": "Read File"},
    ]


@pytest.mark.asyncio
async def test_a_secret_across_the_cut_is_redacted_before_the_text_is_cut() -> None:
    _info, rows = await _run_managed(
        [
            _call("tc-1", title="Run", tool_input=f"{'i' * 1_989} {_TOKEN} {'j' * 200}"),
            _result("tc-1", tool_output=f"{'o' * 3_989} {_TOKEN} {'p' * 200}", tool_final=True),
        ]
    )

    assert len(rows) == 1
    [row] = rows
    assert len(row.get("input", "")) == _INPUT_CHARS
    assert len(row.get("output", "")) == _OUTPUT_CHARS
    assert row["input"].startswith("i" * 1_989) and row["output"].startswith("o" * 3_989)
    for text in (row["input"], row["output"]):
        assert _TOKEN[:10] not in text


@pytest.mark.asyncio
@pytest.mark.parametrize("over", [1, 0], ids=["over-its-cap", "at-its-cap"])
async def test_a_cut_title_input_or_result_ends_in_an_ellipsis(over: int) -> None:
    # Spaced, so no run of it reads as a credential-shaped blob to the redactor.
    spaced = "x " * _OUTPUT_CHARS
    title = given = spaced[: _INPUT_CHARS + over]
    out = spaced[: _OUTPUT_CHARS + over]
    info, _rows = await _run_managed(
        [
            _call("tc-1", title=title, tool_input=given),
            _result("tc-1", tool_output=out, tool_final=True),
        ]
    )

    [kept] = info.tool_calls
    for field, text, cap in (
        ("tool", title, _INPUT_CHARS),
        ("input", given, _INPUT_CHARS),
        ("output", out, _OUTPUT_CHARS),
    ):
        assert kept.get(field) == (text[: cap - 1] + "…" if over else text), field


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("ending", "status"),
    [
        ({"tool_status": "failed"}, "failed"),
        ({"tool_status": "cancelled"}, "cancelled"),
        ({"tool_status": "refused"}, "refused"),
        ({"tool_final": True}, "completed"),
    ],
    ids=["failed", "cancelled", "refused", "final-only"],
)
async def test_the_terminal_status_is_sent_verbatim(ending: dict, status: str) -> None:
    _info, rows = await _run_managed(
        [_call("tc-1", title="Run"), _result("tc-1", tool_output="boom", **ending)]
    )

    assert [(row.get("status"), row.get("output")) for row in rows] == [(status, "boom")]


@pytest.mark.asyncio
async def test_a_progress_result_sends_nothing_and_its_output_reaches_the_finished_row() -> None:
    _info, rows = await _run_managed(
        [
            _call("tc-1", title="Run"),
            _result("tc-1", tool_output="partial", tool_status="in_progress"),
            _result("tc-1", tool_status="completed", tool_final=True),
        ]
    )

    assert [row.get("output") for row in rows] == ["partial"]


@pytest.mark.asyncio
async def test_a_native_childs_finished_call_sends_nothing(monkeypatch) -> None:
    from kiro_crew.agent_sdk import kas_child_finished as sdk_child

    # The run is read as a KAS session at the finished-child check only.
    kas = capabilities_for(ACP_BACKEND_KAS)
    monkeypatch.setattr(sdk_child, "capabilities_of", lambda _provider: kas)
    child = LLMEvent(
        kind=EVENT_SUBAGENT_ACTIVITY,
        sub_session_id="sa-1",
        tool_call_id="child-tc",
        title="echo hi",
        hook_subject="echo hi",
        tool_final=True,
        tool_status="completed",
        tool_output="hi",
        is_shell=True,
    )
    _info, rows = await _run_managed(
        [
            _call("child-tc", title="echo hi"),
            child,
            _call("tc-1", title="Run"),
            _result("tc-1", tool_output="ok", tool_final=True),
        ]
    )

    assert [row.get("tool_call_id") for row in rows] == ["tc-1"]


# ── what the run keeps and records ───────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_persistent_run_records_every_call_and_keeps_the_newest_fifty() -> None:
    events: list[LLMEvent] = []
    for n in range(_KEPT + 5):
        events += [
            _call(f"tc-{n}", title=f"step {n}"),
            _result(f"tc-{n}", tool_output=f"out {n}", tool_final=True),
        ]
    info, rows = await _run_managed(events, run_id="tr-many")

    assert len(rows) == _KEPT + 5
    recorded = _recorded("tr-many")
    assert [row.get("tool_call_id") for row in recorded] == [f"tc-{n}" for n in range(_KEPT + 5)]
    assert recorded[0].get("tool") == "step 0" and recorded[0].get("output") == "out 0"
    assert getattr(info, "tool_calls", None) == recorded[-_KEPT:]


@pytest.mark.asyncio
async def test_every_fiftieth_write_rewrites_the_record_to_the_kept_calls_across_turns() -> None:
    mod = _module()
    run_id = "tr-rewrite"
    _agent_dir(run_id).mkdir(parents=True, exist_ok=True)
    manager = SimpleNamespace(_fire_event=AsyncMock())
    info = SimpleNamespace(
        id=run_id,
        memory_mode="persistent",
        tool_calls=[],
        tool_call_appends=0,
        _tool_calls_write=None,
    )
    seen: list[int] = []
    for n in range(2 * _KEPT + 5):
        # A new turn's results object every 10 calls: the count lives on the run.
        if n % 10 == 0:
            results = mod.CardToolResults(object())
        results.note_call(_call(f"tc-{n}", title=f"step {n}"))
        await results.finish(
            manager, info, _result(f"tc-{n}", tool_output="ok", tool_final=True), True
        )
        seen.append(len(_recorded(run_id)))

    assert max(seen) < 2 * _KEPT
    assert seen[_KEPT - 1] == _KEPT and seen[2 * _KEPT - 1] == _KEPT
    assert [row.get("tool_call_id") for row in _recorded(run_id)] == [
        f"tc-{n}" for n in range(_KEPT, 2 * _KEPT + 5)
    ]
    assert info.tool_calls == _recorded(run_id)[-_KEPT:]


@pytest.mark.asyncio
async def test_a_run_that_is_not_persistent_at_the_write_records_nothing() -> None:
    mod = _module()
    run_id = "tr-temp"
    _agent_dir(run_id).mkdir(parents=True, exist_ok=True)
    manager = SimpleNamespace(_fire_event=AsyncMock())
    info = SimpleNamespace(
        id=run_id,
        memory_mode="temporary",
        tool_calls=[],
        tool_call_appends=0,
        _tool_calls_write=None,
    )
    results = mod.CardToolResults(object())

    results.note_call(_call("tc-1", title="Run"))
    await results.finish(manager, info, _result("tc-1", tool_output="ok", tool_final=True), True)
    # The same run turned persistent records the next call only.
    info.memory_mode = "persistent"
    results.note_call(_call("tc-2", title="Run"))
    await results.finish(manager, info, _result("tc-2", tool_output="ok", tool_final=True), True)

    assert manager._fire_event.await_count == 2
    assert [row.get("tool_call_id") for row in info.tool_calls] == ["tc-1", "tc-2"]
    assert [row.get("tool_call_id") for row in _recorded(run_id)] == ["tc-2"]


@pytest.mark.asyncio
async def test_a_removed_run_folder_is_not_recreated_by_a_finished_call() -> None:
    mod = _module()
    run_id = "tr-gone"
    manager = SimpleNamespace(_fire_event=AsyncMock())
    info = SimpleNamespace(
        id=run_id,
        memory_mode="persistent",
        tool_calls=[],
        tool_call_appends=0,
        _tool_calls_write=None,
    )
    results = mod.CardToolResults(object())

    results.note_call(_call("tc-1", title="Run"))
    await results.finish(manager, info, _result("tc-1", tool_output="ok", tool_final=True), True)

    manager._fire_event.assert_awaited_once()
    assert not _agent_dir(run_id).exists()


# ── the status read ──────────────────────────────────────────────────────────


def _write_record(run_dir: Path, rows: list[object]) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    lines = [row if isinstance(row, str) else json.dumps(row) for row in rows]
    (run_dir / _FILE).write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_the_status_read_returns_a_held_runs_kept_calls_redacted(monkeypatch, tmp_path) -> None:
    run_dir = tmp_path / "a1"
    _write_record(run_dir, [{"tool_call_id": "from-file", "status": "completed"}])
    monkeypatch.setattr(messaging, "_agent_dir", lambda _aid: run_dir)
    info = SubagentInfo(id="a1", task="t")
    mgr = MagicMock()
    mgr.get.return_value = info
    req = _Req(_state(subagents=mgr), None, match_info={"agent_id": "a1"})

    assert "tool_calls" not in _payload(_run(messaging.api_spawn_status, req))

    kept = {
        "tool_call_id": "tc-1",
        "tool": "Run",
        "input": "{}",
        "output": f"token {_TOKEN}",
        "status": "failed",
        "duration_ms": 12,
    }
    info.tool_calls = [kept]
    data = _payload(_run(messaging.api_spawn_status, req))

    assert data.get("tool_calls") == [{**kept, "output": messaging._redact(kept["output"])}]
    assert _TOKEN not in json.dumps(data["tool_calls"])


def test_the_status_read_of_a_run_on_disk_returns_the_records_newest_fifty(
    monkeypatch, tmp_path
) -> None:
    run_dir = tmp_path / "a1"
    rows: list[object] = []
    for n in range(_KEPT + 10):
        rows.append({"tool_call_id": f"tc-{n}", "status": "completed", "duration_ms": n})
        if n % 7 == 0:
            rows += ["not json", "[1, 2]"]
    _write_record(run_dir, rows)
    (run_dir / "result.txt").write_text("done\n", encoding="utf-8")
    mgr = MagicMock()
    mgr.get.return_value = None
    monkeypatch.setattr(messaging, "read_state", lambda _aid: {"task": "t", "started": 1.0})
    monkeypatch.setattr(messaging, "_agent_dir", lambda _aid: run_dir)
    req = _Req(
        _state(subagents=mgr),
        None,
        match_info={"agent_id": "a1"},
        extra={"spawn_queued_lookup": None},
    )

    data = _payload(_run(messaging.api_spawn_status, req))

    assert [row.get("tool_call_id") for row in data.get("tool_calls", [])] == [
        f"tc-{n}" for n in range(10, _KEPT + 10)
    ]


def _disk_run_request(monkeypatch, run_dir: Path) -> _Req:
    """A status read of a run the manager does not hold, answered from *run_dir*."""
    (run_dir / "result.txt").write_text("done\n", encoding="utf-8")
    mgr = MagicMock()
    mgr.get.return_value = None
    monkeypatch.setattr(messaging, "read_state", lambda _aid: {"task": "t", "started": 1.0})
    monkeypatch.setattr(messaging, "_agent_dir", lambda _aid: run_dir)
    return _Req(
        _state(subagents=mgr),
        None,
        match_info={"agent_id": "a1"},
        extra={"spawn_queued_lookup": None},
    )


def _on_the_loop() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


def test_the_status_read_of_a_run_on_disk_reads_and_redacts_off_the_loop(
    monkeypatch, tmp_path
) -> None:
    run_dir = tmp_path / "a1"
    _write_record(run_dir, [{"tool_call_id": "tc-1", "output": f"token {_TOKEN}"}])
    req = _disk_run_request(monkeypatch, run_dir)
    threads: dict[str, tuple[int, bool]] = {}
    read = getattr(messaging, "read_tool_calls", None)
    field = getattr(messaging, "_tool_calls_field", None)
    assert read is not None and field is not None, "the status read reads the run's record"

    def _read(path: Path) -> list[dict[str, Any]]:
        threads["read"] = (threading.get_ident(), _on_the_loop())
        return read(path)

    def _field(rows: object) -> dict[str, object]:
        threads["redact"] = (threading.get_ident(), _on_the_loop())
        return field(rows)

    monkeypatch.setattr(messaging, "read_tool_calls", _read)
    monkeypatch.setattr(messaging, "_tool_calls_field", _field)

    data = _payload(_run(messaging.api_spawn_status, req))

    assert [row.get("tool_call_id") for row in data.get("tool_calls", [])] == ["tc-1"]
    assert _TOKEN not in json.dumps(data["tool_calls"])
    # One worker-thread hop for both, never the event loop.
    assert threads["read"] == threads["redact"]
    assert threads["read"][1] is False


def test_the_status_read_does_not_read_a_record_on_a_sensitive_path(monkeypatch, tmp_path) -> None:
    run_dir = tmp_path / "a1"
    _write_record(run_dir, [{"tool_call_id": "tc-1", "status": "completed"}])
    req = _disk_run_request(monkeypatch, run_dir)
    sensitive = messaging.is_sensitive_path
    checked: list[str] = []

    def _sensitive(path: str) -> bool:
        checked.append(path)
        return path.endswith(_FILE) or sensitive(path)

    monkeypatch.setattr(messaging, "is_sensitive_path", _sensitive)

    data = _payload(_run(messaging.api_spawn_status, req))

    # The record's own path is checked, and on a sensitive one it is not read.
    assert any(path.endswith(_FILE) for path in checked)
    assert "tool_calls" not in data
    assert data.get("result") == "done\n"


def test_the_record_is_read_from_its_bounded_tail(tmp_path) -> None:
    mod = _module()
    # Two lines fit the read; it starts inside the third from the end.
    big = "x" * (mod.MAX_READ_BYTES // 3)
    rows: list[object] = [{"tool_call_id": f"tc-{n}", "output": big} for n in range(4)]
    _write_record(tmp_path, rows)

    read = mod.read_tool_calls(tmp_path)

    assert [row["tool_call_id"] for row in read] == ["tc-2", "tc-3"]
    assert mod.read_tool_calls(tmp_path / "missing") == []
