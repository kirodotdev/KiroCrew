"""A Workflow agent's finished tool call closes on the chat that shows it.

claude-agent-acp sends a Workflow agent's tool call on the root session with no parent
and never sends its result (0.115.0); Claude Code writes the result to the agent's own
transcript. ``kiro_crew.acp.workflow_agent_calls`` reads it there, on ``AcpClient`` and on
the shared runtime's handle alike. Transcripts are written under ``tmp_path``; the frames
have the shape the adapter sends, and no process runs.
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
import time
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from test_claude_shared_runtime import harness  # noqa: F401  (fixture, by name)
from test_claude_shared_surfaces import _run, _turn, _update

from kiro_crew.acp import claude_background_calls as cbc
from kiro_crew.acp import workflow_agent_calls as wac
from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.session_handle_agent_turns import AgentTurnQueue
from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_SUBAGENT_ACTIVITY,
    EVENT_TOOL_RESULT,
    JsonRpcMessage,
)
from kiro_crew.agent_sdk.backends import ACP_BACKEND_CLAUDE
from kiro_crew.agent_sdk.claude_transcripts import claude_project_dir_name
from kiro_crew.testing.wait import default_timeout

SESSION = "6f1b0d2e-3c4a-4b5d-8e9f-0a1b2c3d4e5f"
CALL = "toolu_bdrk_01WorkflowAgentBashCallA1"
_REQ_ID = 7


def _call(call_id: str = CALL) -> dict[str, Any]:
    return {
        "sessionUpdate": "tool_call",
        "toolCallId": call_id,
        "title": "ls",
        "kind": "execute",
        "status": "pending",
        "rawInput": {"command": "ls"},
        "_meta": {"claudeCode": {"toolName": "Bash"}},
    }


def _workflow_started(sid: str) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "method": "_claude/sdkMessage",
        "params": {
            "sessionId": sid,
            "message": {
                "type": "system",
                "subtype": "task_started",
                "task_id": "wtask1",
                "task_type": "local_workflow",
                "description": "A run",
            },
        },
    }


def _result_row(content: Any = "a.txt", call_id: str = CALL, **fields: Any) -> dict[str, Any]:
    block = {"type": "tool_result", "tool_use_id": call_id, "content": content, **fields}
    return {"type": "user", "message": {"role": "user", "content": [block]}}


def _append(path: Path, *rows: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.writelines(json.dumps(row) + "\n" for row in rows)


def _session_dir(work: Path, sid: str = SESSION) -> Path:
    name = claude_project_dir_name(str(work))
    assert name is not None
    return Path(os.environ["CLAUDE_CONFIG_DIR"]) / "projects" / name / sid


def _transcript(work: Path, sid: str = SESSION) -> Path:
    return _session_dir(work, sid) / "subagents" / "workflows" / "wf_1" / "agent-a1.jsonl"


@pytest.fixture(autouse=True)
def _store(tmp_path, _floor_monkeypatch) -> None:
    _floor_monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))


def _client(tmp_path) -> tuple[AcpClient, asyncio.StreamReader]:
    """A claude client whose stdout the test writes."""
    work = tmp_path / "work"
    work.mkdir()
    client = AcpClient(work_dir=work, acp_backend=ACP_BACKEND_CLAUDE)
    client._session_id = SESSION
    client.ensure_ready = AsyncMock()
    client._send_response = AsyncMock()
    client._is_process_alive = lambda: True
    client._send_prompt = AsyncMock(return_value=_REQ_ID)
    stdout = asyncio.StreamReader()
    client._process = type("Proc", (), {"stdout": stdout, "returncode": None})()
    return client, stdout


def _feed(stdout: asyncio.StreamReader, *frames: dict[str, Any]) -> None:
    for frame in frames:
        stdout.feed_data((json.dumps(frame) + "\n").encode())


_END = {"jsonrpc": "2.0", "id": _REQ_ID, "result": {"stopReason": "end_turn"}}


async def _until_result(client: AcpClient, stdout: asyncio.StreamReader, call_id: str = CALL):
    """The turn's events; its answer is fed only once *call_id* has a result."""

    async def read() -> list[Any]:
        events = []
        async for event in client.stream_events("go", timeout=default_timeout()):
            events.append(event)
            if event.kind == EVENT_TOOL_RESULT and event.tool_call_id == call_id:
                _feed(stdout, _END)
        return events

    return await asyncio.wait_for(read(), default_timeout())


@pytest.mark.asyncio
async def test_a_finished_agents_call_closes_while_the_turn_is_silent(tmp_path) -> None:
    client, stdout = _client(tmp_path)
    _append(_transcript(tmp_path / "work"), _result_row([{"type": "text", "text": "a.txt"}]))
    _feed(stdout, _workflow_started(SESSION), _update(SESSION, _call()))

    events = await _until_result(client, stdout)

    [result] = [e for e in events if e.kind == EVENT_TOOL_RESULT]
    assert (result.tool_status, result.tool_final, result.tool_output) == (
        "completed",
        True,
        "a.txt",
    )
    assert not client._active_tool_calls.possibly_open
    # Marked as a child's ahead of its result: its session directive is refused.
    kinds = [e.kind for e in events if e.tool_call_id == CALL]
    assert kinds.index(EVENT_SUBAGENT_ACTIVITY) < kinds.index(EVENT_TOOL_RESULT)
    assert events[-1].kind == EVENT_COMPLETE


@pytest.mark.asyncio
async def test_a_failed_call_with_no_text_closes_as_failed(tmp_path) -> None:
    client, stdout = _client(tmp_path)
    _append(_transcript(tmp_path / "work"), _result_row([{"type": "image"}], is_error=True))
    _feed(stdout, _workflow_started(SESSION), _update(SESSION, _call()))

    events = await _until_result(client, stdout)

    [result] = [e for e in events if e.kind == EVENT_TOOL_RESULT]
    assert (result.tool_status, result.tool_final) == ("failed", False)


def test_the_shared_runtime_closes_it_on_its_own_chat(
    tmp_path, harness, monkeypatch  # noqa: F811
) -> None:
    # The two-chat harness names its sessions "s-a" and "s-b"; Claude's are UUIDs.
    monkeypatch.setattr(wac, "claude_session_dir", lambda sid, cwd: _session_dir(Path(cwd), sid))
    _append(_transcript(tmp_path / "a", "s-a"), _result_row())

    async def scenario(rt, chat_a, chat_b, stdout):
        real = wac.next_frame
        fed = []

        async def answer_after_result(reader, read, timeout, **kwargs):
            msg = await real(reader, read, timeout, **kwargs)
            update = (msg.params or {}).get("update") or {} if msg is not None else {}
            if update.get("status") == "completed" and not fed:
                fed.append(True)
                _feed(stdout, {"jsonrpc": "2.0", "id": 100, "result": {"stopReason": "end_turn"}})
            return msg

        monkeypatch.setattr(wac, "next_frame", answer_after_result)
        return await _turn(rt, chat_a, stdout, [_workflow_started("s-a"), _update("s-a", _call())])

    events = _run(tmp_path, scenario)

    [result] = [e for e in events if e.kind == EVENT_TOOL_RESULT]
    assert (result.tool_call_id, result.tool_status, result.tool_output) == (
        CALL,
        "completed",
        "a.txt",
    )
    assert [e.tool_call_id for e in events if e.kind == EVENT_SUBAGENT_ACTIVITY] == [CALL]


@pytest.mark.asyncio
async def test_the_handles_death_sentinel_is_never_read_as_silence(tmp_path) -> None:
    client, _stdout = _client(tmp_path)
    client._raw_sdk.agent_calls.open[CALL] = None
    client._raw_sdk.tasks["wtask1"] = type("Rec", (), {"workflow": object()})()

    async def read(wait: float) -> None:
        await asyncio.sleep(wait)
        return None

    assert await wac.next_frame(client, read, 30.0, none_is_silence=False) is None


@pytest.mark.asyncio
async def test_a_session_with_no_workflow_reads_no_transcript(tmp_path, monkeypatch) -> None:
    client, _stdout = _client(tmp_path)
    monkeypatch.setattr(wac, "find_results", lambda *_: pytest.fail("read a transcript"))
    waits: list[float] = []

    async def read(wait: float) -> JsonRpcMessage | None:
        waits.append(wait)
        return None if len(waits) > 1 else JsonRpcMessage(**_message(_update(SESSION, _call())))

    assert await wac.next_frame(client, read, 20.0, none_is_silence=True) is not None
    assert await wac.next_frame(client, read, 20.0, none_is_silence=True) is None
    assert len(waits) == 2 and min(waits) > 19.0


def _message(frame: dict[str, Any]) -> dict[str, Any]:
    return {"method": frame["method"], "params": frame["params"]}


@pytest.mark.parametrize(
    ("update", "still_open"),
    [
        pytest.param({"status": "completed"}, False, id="its-own-result"),
        pytest.param({"status": "in_progress"}, True, id="progress"),
        pytest.param({"status": ["completed"]}, True, id="a-status-that-is-no-string"),
        pytest.param(
            {"_meta": {"claudeCode": {"parentToolUseId": "toolu_agent"}}}, False, id="a-subagents"
        ),
    ],
)
def test_a_call_is_watched_until_the_adapter_accounts_for_it(update, still_open) -> None:
    calls = wac.WorkflowAgentCalls()
    wac.note_frame(calls, SESSION, JsonRpcMessage(**_message(_update(SESSION, _call()))))
    frame = {"sessionUpdate": "tool_call_update", "toolCallId": CALL, **update}
    wac.note_frame(calls, SESSION, JsonRpcMessage(**_message(_update(SESSION, frame))))
    assert (CALL in calls.open) is still_open


def test_only_new_whole_rows_of_the_watched_calls_are_read(tmp_path) -> None:
    session_dir = tmp_path / "s"
    path = session_dir / "subagents" / "workflows" / "wf_1" / "agent-a1.jsonl"
    _append(path, _result_row("other", "toolu_other"))
    row = json.dumps(_result_row()).encode()
    with path.open("ab") as handle:
        handle.write(row)  # still being written: no newline yet

    found, offsets, _ = wac.find_results(session_dir, {CALL}, {})
    assert found == []

    with path.open("ab") as handle:
        handle.write(b"\n")
    found, offsets, _ = wac.find_results(session_dir, {CALL}, offsets)
    assert [(r.tool_call_id, r.agent, r.text) for r in found] == [(CALL, "a1", "a.txt")]
    assert wac.find_results(session_dir, {CALL}, offsets) == ([], offsets, {})


def test_a_long_transcript_is_read_over_several_looks(tmp_path, monkeypatch) -> None:
    session_dir = tmp_path / "s"
    path = session_dir / "subagents" / "workflows" / "wf_1" / "agent-a1.jsonl"
    _append(path, _result_row("x" * 600, "toolu_old"), _result_row("y" * 600))
    monkeypatch.setattr(wac, "MAX_LOOK_BYTES", 1000)

    first, offsets, _ = wac.find_results(session_dir, {CALL, "toolu_old"}, {})
    second, offsets, _ = wac.find_results(session_dir, {CALL}, offsets)

    assert [r.tool_call_id for r in first] == ["toolu_old"]
    assert [r.tool_call_id for r in second] == [CALL]
    assert offsets == {str(path): path.stat().st_size}


def test_a_row_longer_than_a_look_does_not_stop_the_reading(tmp_path, monkeypatch) -> None:
    session_dir = tmp_path / "s"
    path = session_dir / "subagents" / "workflows" / "wf_1" / "agent-a1.jsonl"
    _append(path, _result_row("x" * 4000, "toolu_old"), _result_row())
    monkeypatch.setattr(wac, "MAX_LOOK_BYTES", 1000)
    found: list[str] = []
    offsets: dict[str, int] = {}

    for _ in range(6):
        results, offsets, _ = wac.find_results(session_dir, {CALL}, offsets)
        found += [r.tool_call_id for r in results]

    assert found == [CALL]
    assert offsets == {str(path): path.stat().st_size}


def test_an_old_transcript_with_unread_rows_is_read(tmp_path) -> None:
    session_dir = tmp_path / "s"
    path = session_dir / "subagents" / "workflows" / "wf_1" / "agent-a1.jsonl"
    _append(path, _result_row())
    os.utime(path, (1_000.0, 1_000.0))

    found, offsets, _ = wac.find_results(session_dir, {CALL}, {})

    assert [r.tool_call_id for r in found] == [CALL]
    assert offsets == {str(path): path.stat().st_size}


@pytest.mark.skipif(os.name == "nt", reason="creating a symlink needs a privilege on Windows")
def test_a_linked_run_directory_is_not_followed(tmp_path) -> None:
    elsewhere = tmp_path / "elsewhere"
    _append(elsewhere / "agent-a1.jsonl", _result_row())
    runs = tmp_path / "s" / "subagents" / "workflows"
    runs.mkdir(parents=True)
    (runs / "wf_1").symlink_to(elsewhere, target_is_directory=True)
    assert wac.find_results(tmp_path / "s", {CALL}, {}) == ([], {}, {})


@pytest.mark.skipif(os.name == "nt", reason="creating a symlink needs a privilege on Windows")
def test_a_linked_workflows_directory_is_not_followed(tmp_path) -> None:
    elsewhere = tmp_path / "elsewhere"
    _append(elsewhere / "wf_1" / "agent-a1.jsonl", _result_row())
    subagents = tmp_path / "s" / "subagents"
    subagents.mkdir(parents=True)
    (subagents / "workflows").symlink_to(elsewhere, target_is_directory=True)
    assert wac.find_results(tmp_path / "s", {CALL}, {}) == ([], {}, {})


@pytest.mark.parametrize(
    ("bound", "others"),
    [
        pytest.param("_MAX_LISTED", "agent-other{}.jsonl", id="subagents-past-the-listing"),
        pytest.param("_MAX_WALKED", "agent-other{}.jsonl", id="subagents-past-the-walk"),
        pytest.param("_MAX_LISTED", "workflows/wf_1/log{}.jsonl", id="a-runs-other-files"),
        pytest.param("_MAX_LISTED", "workflows/wf_1/sub/agent-{}.jsonl", id="files-below-a-run"),
    ],
)
def test_newer_files_of_another_kind_do_not_hide_a_workflow_transcript(
    tmp_path, monkeypatch, bound, others
) -> None:
    monkeypatch.setattr(cbc, bound, 4)
    subagents = tmp_path / "s" / "subagents"
    path = subagents / "workflows" / "wf_1" / "agent-a1.jsonl"
    _append(path, _result_row())
    os.utime(path, (1_000.0, 1_000.0))
    for n in range(8):
        _append(subagents / others.format(n), _result_row("x", f"toolu_{n}"))

    found, offsets, unmatched = wac.find_results(tmp_path / "s", {CALL}, {})

    assert [r.tool_call_id for r in found] == [CALL]
    assert (set(offsets), unmatched) == ({str(path)}, {})


def test_the_background_readers_listing_counts_every_subagent(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(cbc, "_MAX_LISTED", 3)
    subagents = tmp_path / "s" / "subagents"
    names = ["agent-1", "workflows/wf_1/agent-2", "workflows/wf_1/log", "agent-3"]
    paths = [subagents / f"{name}.jsonl" for name in names]
    # In 2023, two seconds apart: FAT stores two-second stamps and no date before 1980.
    for age, path in enumerate(paths):
        _append(path, _result_row())
        os.utime(path, (1_700_000_000.0 + 2 * age, 1_700_000_000.0 + 2 * age))

    listed = [path for _mtime, path, _size in cbc.newest_transcripts(tmp_path / "s")]

    assert listed == [str(path) for path in reversed(paths[1:])]


LATE = "toolu_bdrk_01WorkflowAgentBashCallB2"


def _note(client: AcpClient, call_id: str) -> None:
    msg = JsonRpcMessage(**_message(_update(SESSION, _call(call_id))))
    wac.note_frame(client._raw_sdk.agent_calls, SESSION, msg)


def _watching(tmp_path) -> tuple[AcpClient, asyncio.StreamReader]:
    """A client in a session that ran a Workflow, with ``CALL`` open."""
    client, stdout = _client(tmp_path)
    client._raw_sdk.tasks["wtask1"] = type("Rec", (), {"workflow": object()})()
    _note(client, CALL)
    return client, stdout


async def _next(client: AcpClient, *, look_due: bool = True) -> JsonRpcMessage | None:
    """The next frame, by the client's own read, with a look due before it or not."""

    async def read(wait: float) -> JsonRpcMessage | None:
        return await client._read_message(timeout=wait)

    client._raw_sdk.agent_calls.next_poll = 0.0 if look_due else float("inf")
    return await wac.next_frame(client, read, default_timeout(), none_is_silence=True)


def _settled(msg: JsonRpcMessage | None) -> tuple[str, str]:
    assert msg is not None
    update = msg.params["update"]
    return update["toolCallId"], update.get("status", "")


@pytest.mark.asyncio
async def test_a_result_read_before_its_call_opens_closes_the_call(tmp_path) -> None:
    client, stdout = _watching(tmp_path)
    _append(_transcript(tmp_path / "work"), _result_row("late", LATE), _result_row())
    _feed(stdout, _update(SESSION, _call(LATE)))

    assert _settled(await _next(client)) == (CALL, "completed")
    # No call is open, so nothing is looked for until the late frame opens its call.
    assert _settled(await _next(client)) == (LATE, "pending")
    late = await _next(client)

    assert _settled(late) == (LATE, "completed")
    assert late.params["update"]["content"][0]["content"]["text"] == "late"
    assert not client._raw_sdk.agent_calls.unmatched


def test_the_index_of_unmatched_results_is_bounded(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(wac, "MAX_UNMATCHED", 2)
    session_dir = tmp_path / "s"
    path = session_dir / "subagents" / "workflows" / "wf_1" / "agent-a1.jsonl"
    _append(path, *(_result_row("x", f"toolu_{n}") for n in range(4)))

    _, _, unmatched = wac.find_results(session_dir, {CALL}, {})

    assert list(unmatched) == ["toolu_2", "toolu_3"]


@pytest.mark.asyncio
async def test_the_index_keeps_the_rows_written_last(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(wac, "MAX_UNMATCHED", 1)
    monkeypatch.setattr(wac, "MAX_LOOK_BYTES", 1000)
    client, _stdout = _watching(tmp_path)
    calls = client._raw_sdk.agent_calls
    new = _transcript(tmp_path / "work")
    old = new.with_name("agent-old.jsonl")
    _append(old, _result_row("x" * 600, "toolu_old"))
    os.utime(old, (1_000.0, 1_000.0))
    _append(new, _result_row("x" * 600, LATE))

    for _ in range(2):  # The old one fits only in the second look.
        await wac._look(client, calls)

    assert calls.offsets[str(old)] == old.stat().st_size
    assert list(calls.unmatched) == [LATE]


@pytest.mark.asyncio
async def test_the_rest_of_a_row_too_long_takes_the_room_of_one_look_only(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(wac, "MAX_LOOK_BYTES", 1000)
    client, _stdout = _watching(tmp_path)
    calls = client._raw_sdk.agent_calls
    path = _transcript(tmp_path / "work")
    row = _result_row("", "toolu_big")
    content = row["message"]["content"]
    content.append(_result_row("", LATE)["message"]["content"][0])
    content[0]["content"] = "x" * (1949 - len(json.dumps(row)))
    _append(path, row)
    for _ in range(2):
        await wac._look(client, calls)
    # What is left of the row names the call, and is no row.
    assert calls.unmatched[LATE].length > 900
    _note(client, LATE)
    _append(path.with_name("agent-a2.jsonl"), _result_row())

    for _ in range(2):
        await wac._look(client, calls)

    assert [_settled(msg) for msg in calls.ready] == [(CALL, "completed")]


@pytest.mark.asyncio
async def test_a_known_result_with_no_room_is_kept_for_the_next_look(tmp_path, monkeypatch) -> None:
    client, _stdout = _watching(tmp_path)
    calls = client._raw_sdk.agent_calls
    ids = ["toolu_1", "toolu_2"]
    _append(_transcript(tmp_path / "work"), *(_result_row("x" * 600, call) for call in ids))
    await wac._look(client, calls)
    for call in ids:
        _note(client, call)
    monkeypatch.setattr(wac, "MAX_LOOK_BYTES", 1000)

    await wac._look(client, calls)
    assert [_settled(msg)[0] for msg in calls.ready] == ids[:1]
    await wac._look(client, calls)

    assert [_settled(msg)[0] for msg in calls.ready] == ids


@pytest.mark.asyncio
async def test_a_call_whose_frame_waited_gets_a_result_written_long_before(tmp_path) -> None:
    client, stdout = _watching(tmp_path)
    path = _transcript(tmp_path / "work")
    _append(path, _result_row())
    # The process wrote on while nothing read its frames; the call's was just parsed.
    os.utime(path, (time.time() - 600, time.time() - 600))
    _feed(stdout, _END)

    assert _settled(await _next(client)) == (CALL, "completed")


@pytest.mark.asyncio
async def test_old_unread_transcripts_do_not_hide_a_result_from_the_last_look(
    tmp_path, monkeypatch
) -> None:
    client, stdout = _watching(tmp_path)
    calls = client._raw_sdk.agent_calls
    path = _transcript(tmp_path / "work")
    _append(path, _result_row("x", "toolu_earlier"))
    await wac._look(client, calls)
    olds = [path.with_name(f"agent-old{n}.jsonl") for n in range(3)]
    for old in olds:
        _append(old, _result_row("x" * 600, f"toolu_{old.stem}"))
        os.utime(old, (1_000.0, 1_000.0))
    _append(path, _result_row())
    monkeypatch.setattr(wac, "MAX_LOOK_BYTES", 1000)
    _feed(stdout, _END)

    assert _settled(await _next(client, look_due=False)) == (CALL, "completed")
    # The cap was reached: old rows are still unread, for a later look.
    assert sum(calls.offsets[str(old)] for old in olds) < sum(o.stat().st_size for o in olds)
    answer = await _next(client, look_due=False)
    assert answer is not None and answer.is_response_for(_REQ_ID)


@pytest.mark.asyncio
async def test_the_answer_waits_for_a_result_already_written(tmp_path) -> None:
    client, stdout = _watching(tmp_path)
    real = client._read_message

    async def finish_then_answer(wait: float) -> JsonRpcMessage | None:
        if not client._buffer:
            # Written after the look this read followed.
            _append(_transcript(tmp_path / "work"), _result_row())
            _feed(stdout, _END, _update(SESSION, _call(LATE)))
        return await real(timeout=wait)

    async def step() -> JsonRpcMessage | None:
        return await wac.next_frame(
            client, finish_then_answer, default_timeout(), none_is_silence=True
        )

    assert _settled(await step()) == (CALL, "completed")
    answer = await step()
    assert answer is not None and answer.is_response_for(_REQ_ID)


@pytest.mark.asyncio
@pytest.mark.parametrize("failing", [False, True], ids=["nothing-found", "a-failed-look"])
async def test_an_answer_with_no_result_to_wait_for_is_delivered(
    tmp_path, monkeypatch, failing
) -> None:
    client, stdout = _watching(tmp_path)
    looks: list[float] = []

    def find(_dir: Path, _wanted: Any, offsets: Any, _known: Any, _seen: Any) -> Any:
        looks.append(time.monotonic())
        if failing:
            raise RuntimeError("unreadable")
        return [], offsets, {}

    monkeypatch.setattr(wac, "find_results", find)
    _feed(stdout, _END, _update(SESSION, _call(LATE)))

    answer = await _next(client)

    assert answer is not None and answer.is_response_for(_REQ_ID)
    # The one due before the read, and the one before the answer.
    assert len(looks) == 2
    assert not client._buffer


@pytest.mark.asyncio
async def test_a_turn_cancelled_in_the_last_look_keeps_the_answer(tmp_path, monkeypatch) -> None:
    client, stdout = _watching(tmp_path)

    async def cancelled(*_: Any) -> None:
        raise asyncio.CancelledError

    monkeypatch.setattr(wac, "_look", cancelled)
    _feed(stdout, _END)

    with pytest.raises(asyncio.CancelledError):
        await _next(client, look_due=False)

    assert [msg.id for msg in client._buffer] == [_REQ_ID]


def test_the_shared_runtime_answers_after_the_last_result(
    tmp_path, harness, monkeypatch  # noqa: F811
) -> None:
    monkeypatch.setattr(wac, "claude_session_dir", lambda sid, cwd: _session_dir(Path(cwd), sid))
    real = wac._look
    looks: list[bool] = []

    async def written_after_the_first_look(reader: Any, calls: Any) -> None:
        await real(reader, calls)
        if not looks:
            _append(_transcript(tmp_path / "a", "s-a"), _result_row())
        looks.append(True)

    monkeypatch.setattr(wac, "_look", written_after_the_first_look)

    async def scenario(rt, chat_a, chat_b, stdout):
        frames = [_workflow_started("s-a"), _update("s-a", _call())]
        answer = {"jsonrpc": "2.0", "id": "REQ", "result": {"stopReason": "end_turn"}}
        return await _turn(rt, chat_a, stdout, [*frames, answer])

    events = _run(tmp_path, scenario)

    assert [e.kind for e in events if e.kind in (EVENT_TOOL_RESULT, EVENT_COMPLETE)] == [
        EVENT_TOOL_RESULT,
        EVENT_COMPLETE,
    ]


@pytest.mark.asyncio
async def test_the_session_directory_is_resolved_off_the_event_loop(tmp_path, monkeypatch) -> None:
    client, _stdout = _watching(tmp_path)
    threads: list[int] = []
    monkeypatch.setattr(wac, "claude_session_dir", lambda *_: threads.append(threading.get_ident()))

    await wac._look(client, client._raw_sdk.agent_calls)

    assert len(threads) == 1 and threads[0] != threading.get_ident()


@pytest.mark.asyncio
async def test_only_the_newest_transcripts_keep_a_read_position(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(wac, "MAX_FILES", 2)
    client, _stdout = _watching(tmp_path)
    calls = client._raw_sdk.agent_calls
    paths = [_transcript(tmp_path / "work").with_name(f"agent-{n}.jsonl") for n in range(4)]
    for age, path in enumerate(paths):
        _append(path, _result_row("x", f"toolu_{age}"))
        os.utime(path, (1_000.0 + age, 1_000.0 + age))
        await wac._look(client, calls)

    assert set(calls.offsets) == {str(path) for path in paths[2:]}


def test_a_transcript_that_grows_again_is_read_from_where_it_was_left(tmp_path) -> None:
    session_dir = tmp_path / "s"
    path = session_dir / "subagents" / "workflows" / "wf_1" / "agent-a1.jsonl"
    _append(path, _result_row("x", "toolu_old"))
    os.utime(path, (1_000.0, 1_000.0))
    _, offsets, unmatched = wac.find_results(session_dir, {CALL}, {})
    assert list(unmatched) == ["toolu_old"]

    # It holds nothing new, so it is not read, and its position is kept.
    _, offsets, unmatched = wac.find_results(session_dir, {CALL}, offsets)
    assert unmatched == {}
    _append(path, _result_row())
    found, _, unmatched = wac.find_results(session_dir, {CALL}, offsets)

    assert [r.tool_call_id for r in found] == [CALL]
    assert unmatched == {}


@pytest.mark.asyncio
async def test_a_call_past_the_bound_is_told_it_is_no_longer_tracked(
    tmp_path, monkeypatch, caplog
) -> None:
    monkeypatch.setattr(wac, "MAX_OPEN_CALLS", 1)
    client, stdout = _client(tmp_path)
    _append(_transcript(tmp_path / "work"), _result_row("b.txt", LATE))
    frames = [_workflow_started(SESSION), _update(SESSION, _call()), _update(SESSION, _call(LATE))]
    _feed(stdout, *frames)

    with caplog.at_level("WARNING", logger=wac.logger.name):
        events = await _until_result(client, stdout, LATE)

    [told] = [e for e in events if e.kind == EVENT_TOOL_RESULT and e.tool_call_id == CALL]
    assert (told.tool_status, told.tool_final) == ("in_progress", False)
    assert "no longer tracks" in told.tool_output
    # It can be the parent's own call, so it is not marked as a child's.
    marked = [e.tool_call_id for e in events if e.kind == EVENT_SUBAGENT_ACTIVITY]
    assert marked == [LATE]
    assert client._raw_sdk.agent_calls.overflowed == 1
    assert "no longer tracked" in caplog.text


@pytest.mark.asyncio
async def test_a_call_with_an_id_too_long_is_refused_and_told(tmp_path, caplog) -> None:
    client, stdout = _client(tmp_path)
    longest = "t" * wac.MAX_CALL_ID_BYTES
    # One byte over the bound, and well under it in characters.
    too_long = "\u00e9" * (wac.MAX_CALL_ID_BYTES // 2) + "t"
    _append(_transcript(tmp_path / "work"), _result_row("b.txt", longest))
    calls = [_update(SESSION, _call(call_id)) for call_id in (too_long, longest)]
    _feed(stdout, _workflow_started(SESSION), *calls)

    with caplog.at_level("WARNING", logger=wac.logger.name):
        events = await _until_result(client, stdout, longest)

    [told] = [e for e in events if e.kind == EVENT_TOOL_RESULT and e.tool_call_id == too_long]
    assert (told.tool_status, told.tool_final) == ("in_progress", False)
    assert "its id is too long" in told.tool_output
    assert too_long not in client._raw_sdk.agent_calls.open
    assert client._raw_sdk.agent_calls.overflowed == 1
    assert "no longer tracked" in caplog.text


def test_a_frame_put_back_is_read_first_and_tells_the_handle_nothing() -> None:
    queue = AgentTurnQueue()
    first, *behind = (JsonRpcMessage(id=n, result={}) for n in range(3))
    for msg in behind:
        queue.put_nowait(msg)
    told: list[JsonRpcMessage] = []
    queue.on_frame = told.append

    wac._put_back(type("Handle", (), {"_queue": queue})(), first)

    assert [queue.get_nowait() for _ in range(queue.qsize())] == [first, *behind]
    assert told == []


@pytest.mark.asyncio
async def test_what_the_bounds_leave_out_is_counted_and_said(tmp_path, monkeypatch, caplog) -> None:
    caplog.set_level("WARNING", logger=wac.logger.name)
    client, _stdout = _watching(tmp_path)
    calls = client._raw_sdk.agent_calls
    look = wac._LeftOut(results=1, files=3, rows=1)

    def find(_dir: Path, _wanted: Any, offsets: Any, _known: Any, seen: Any) -> Any:
        seen.left_out = look
        return [], offsets, {}

    def said_so_far() -> list[str]:
        return [r.getMessage() for r in caplog.records if r.name == wac.logger.name]

    monkeypatch.setattr(wac, "find_results", find)
    for _ in range(2):
        await wac._look(client, calls)
    # The files are the same ones in each look; what was dropped adds up.
    assert calls.left_out == wac._LeftOut(results=2, files=3, rows=2)
    [said] = said_so_far()
    assert "1 result(s) over" in said and "3 transcript(s) beyond" in said
    look = wac._LeftOut(results=wac._OVERFLOW_LOG_EVERY)
    await wac._look(client, calls)
    assert len(said_so_far()) == 2


def test_one_look_counts_what_each_bound_left_out(tmp_path, monkeypatch) -> None:
    session_dir = tmp_path / "s"
    run = session_dir / "subagents" / "workflows" / "wf_1"
    _append(run / "agent-a1.jsonl", *(_result_row("x", call_id=f"toolu_{n}") for n in range(3)))
    _append(run / "agent-a2.jsonl", _result_row("x", call_id="toolu_3"))
    monkeypatch.setattr(wac, "MAX_UNMATCHED", 1)
    seen = wac._Seen()
    wac.find_results(session_dir, set(), {}, None, seen)
    assert seen.left_out == wac._LeftOut(results=3)
    monkeypatch.setattr(wac, "MAX_FILES", 1)
    monkeypatch.setattr(wac, "MAX_LOOK_BYTES", 8)
    wac.find_results(session_dir, set(), {}, None, seen)
    assert seen.left_out == wac._LeftOut(files=1, rows=1)
