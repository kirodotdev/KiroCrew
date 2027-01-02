"""A Claude turn ending while only background agents' calls run completes.

A call of the parent's own that never returned still fails the turn.

claude-agent-acp answers a turn that reached ``end_turn`` with ``-32603`` and
``data.errorKind: "incomplete_tool_call"`` naming every call it counted as the
turn's own and saw no result for. A background Workflow agent's call that reached
the adapter's ``canUseTool`` before its task was registered is counted too, and goes
out on the root session with no ``parentToolUseId`` (``ensureToolCallEmitted`` and
``settleActive`` in claude-agent-acp 0.90.0). Its ``tool_use`` is in that agent's
transcript under ``projects/<project>/<sid>/subagents/``, never in the parent's.

Each test drives ``AcpClient``'s own prompt loop with the frames the adapter sends and
no process, on a Claude config directory written under ``tmp_path``.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from kiro_crew.acp import claude_background_calls
from kiro_crew.acp.claude_background_calls import incomplete_tool_call_ids
from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.transport_errors import AcpError
from kiro_crew.acp.types import EVENT_COMPLETE, STOP_REASON_END_TURN, JsonRpcMessage
from kiro_crew.agent_sdk.backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_PI
from kiro_crew.agent_sdk.claude_transcripts import claude_project_dir_name
from kiro_crew.testing.wait import default_timeout

SESSION = "6f1b0d2e-3c4a-4b5d-8e9f-0a1b2c3d4e5f"
WORKFLOW = "wf_6a29223b-ba6"
#: The parent's own calls: the Workflow launch, and a Read that never returned.
WORKFLOW_CALL = "toolu_bdrk_01ParentWorkflowLaunchA1"
OWN_CALL = "toolu_bdrk_01ParentOwnReadNeverReturnedZ9"
#: Three background agents' Read calls, one per agent transcript.
BACKGROUND_CALLS = (
    "toolu_bdrk_01LTAY2aJs9EPKHSZd4EhNBL",
    "toolu_bdrk_01BgAgentTwoReadCallB2",
    "toolu_bdrk_01BgAgentThreeReadCallC3",
)
_SENTENCE = "Claude ended the turn without returning results for tool calls: "
_REQ_ID = 7


def _tool_use_row(tool_call_id: str) -> dict:
    return {
        "type": "assistant",
        "message": {
            "role": "assistant",
            "content": [
                {
                    "type": "tool_use",
                    "id": tool_call_id,
                    "name": "Read",
                    "input": {"file_path": "x"},
                }
            ],
        },
    }


def _append(path: Path, *rows: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row) + "\n")


@pytest.fixture
def store(tmp_path, monkeypatch) -> tuple[Path, Path]:
    """The work directory and the session's project directory in Claude's store.

    The parent's transcript holds its own calls; each background agent's transcript
    holds that agent's call.
    """
    config = tmp_path / "claude-config"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    work = tmp_path / "work"
    work.mkdir()
    project_name = claude_project_dir_name(str(work))
    assert project_name is not None
    project = config / "projects" / project_name
    _append(project / f"{SESSION}.jsonl", _tool_use_row(WORKFLOW_CALL), _tool_use_row(OWN_CALL))
    agents = project / SESSION / "subagents" / "workflows" / WORKFLOW
    for number, call in enumerate(BACKGROUND_CALLS, start=1):
        _append(agents / f"agent-{number}.jsonl", _tool_use_row(call))
    return work, project


def _client(work: Path, backend: str = ACP_BACKEND_CLAUDE) -> tuple[AcpClient, list]:
    frames: list[JsonRpcMessage] = []
    client = AcpClient(work_dir=work, acp_backend=backend)
    client._session_id = SESSION
    client.ensure_ready = AsyncMock()
    client._send_response = AsyncMock()
    client._is_process_alive = lambda: True
    client._send_prompt = AsyncMock(return_value=_REQ_ID)

    async def _read(timeout: float = 0.0):
        return frames.pop(0) if frames else None

    client._read_message = _read
    return client, frames


def _update(update: dict) -> JsonRpcMessage:
    return JsonRpcMessage(method="session/update", params={"sessionId": SESSION, "update": update})


def _incomplete(ids: tuple[str, ...], data: object = None) -> JsonRpcMessage:
    """The adapter's answer: the stuck calls failed one by one, then the prompt's error."""
    error = {"code": -32603, "message": "Internal error: " + _SENTENCE + ", ".join(ids)}
    error["data"] = {"errorKind": "incomplete_tool_call"} if data is None else data
    return JsonRpcMessage(id=_REQ_ID, error=error)


def _turn(frames: list, ids: tuple[str, ...], data: object = None) -> None:
    """One turn: each call surfaces, the answer is delivered, each call fails, the error."""
    for call in ids:
        frames.append(
            _update(
                {
                    "sessionUpdate": "tool_call",
                    "toolCallId": call,
                    "title": "Read x",
                    "kind": "read",
                    "status": "pending",
                    "rawInput": {"file_path": "x"},
                    "_meta": {"claudeCode": {"toolName": "Read"}},
                }
            )
        )
    frames.append(
        _update(
            {
                "sessionUpdate": "agent_message_chunk",
                "content": {"type": "text", "text": "The workflow runs in the background."},
            }
        )
    )
    for call in ids:
        frames.append(
            _update({"sessionUpdate": "tool_call_update", "toolCallId": call, "status": "failed"})
        )
    frames.append(_incomplete(ids, data))


async def _via_stream_events(client: AcpClient) -> list:
    return [e async for e in client.stream_events("status?", timeout=default_timeout())]


async def _via_send_message(client: AcpClient) -> list:
    await client.send_message("status?", timeout=default_timeout())
    return []


async def _via_send_message_stream(client: AcpClient) -> list:
    return [c async for c in client.send_message_stream("status?", timeout=default_timeout())]


_ENTRIES = {
    "stream_events": _via_stream_events,
    "send_message": _via_send_message,
    "send_message_stream": _via_send_message_stream,
}


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", sorted(_ENTRIES))
async def test_a_turn_whose_only_unfinished_calls_are_background_agents_completes(
    store, entry
) -> None:
    work, _project = store
    client, frames = _client(work)
    _turn(frames, BACKGROUND_CALLS)

    events = await _ENTRIES[entry](client)

    if entry == "stream_events":
        complete = [e for e in events if e.kind == EVENT_COMPLETE]
        assert [e.stop_reason for e in complete] == [STOP_REASON_END_TURN]
    assert client._last_stop_reason == STOP_REASON_END_TURN


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", sorted(_ENTRIES))
async def test_the_parents_own_unfinished_call_still_fails_the_turn(store, entry) -> None:
    work, _project = store
    client, frames = _client(work)
    _turn(frames, (OWN_CALL,))

    with pytest.raises(AcpError) as raised:
        await _ENTRIES[entry](client)

    assert _SENTENCE + OWN_CALL in str(raised.value)


@pytest.mark.asyncio
async def test_one_own_call_beside_background_ones_still_fails_the_turn(store) -> None:
    work, _project = store
    client, frames = _client(work)
    _turn(frames, (*BACKGROUND_CALLS, OWN_CALL))

    with pytest.raises(AcpError):
        await _via_stream_events(client)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "data",
    [
        pytest.param("incomplete_tool_call", id="data-string"),
        pytest.param({}, id="no-kind"),
        pytest.param({"errorKind": "unknown"}, id="another-kind"),
    ],
)
async def test_the_kind_is_read_from_data_never_from_the_sentence(store, data) -> None:
    work, _project = store
    client, frames = _client(work)
    _turn(frames, BACKGROUND_CALLS, data=data)

    with pytest.raises(AcpError):
        await _via_stream_events(client)


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        pytest.param(
            "Internal error: " + _SENTENCE + "toolu_a1, toolu_B_2",
            ("toolu_a1", "toolu_B_2"),
            id="prefixed",
        ),
        pytest.param(_SENTENCE + "toolu_a1", ("toolu_a1",), id="unprefixed"),
        pytest.param("  " + _SENTENCE + "toolu_a1, toolu_a1\n", ("toolu_a1",), id="padded-repeat"),
        pytest.param(_SENTENCE, (), id="no-ids"),
        pytest.param(_SENTENCE + "toolu_", (), id="bare-prefix"),
        pytest.param(_SENTENCE + "call_a1", (), id="another-prefix"),
        pytest.param(_SENTENCE + "toolu_a-1", (), id="foreign-character"),
        pytest.param(_SENTENCE + "toolu_\u00e9", (), id="non-ascii-letter"),
        pytest.param(_SENTENCE + "toolu_a1,toolu_b2", (), id="no-space-after-comma"),
        pytest.param(_SENTENCE + "toolu_a1, ", (), id="trailing-separator"),
        pytest.param(_SENTENCE + "toolu_a1 and more", (), id="trailing-text"),
        pytest.param("Note: " + _SENTENCE + "toolu_a1", (), id="another-lead"),
        pytest.param(
            _SENTENCE + ", ".join(f"toolu_{n}" for n in range(65)),
            tuple(f"toolu_{n}" for n in range(65)),
            id="65-ids",
        ),
    ],
)
def test_the_ids_are_read_from_the_whole_sentence(message, expected) -> None:
    error = {"code": -32603, "message": message, "data": {"errorKind": "incomplete_tool_call"}}
    assert incomplete_tool_call_ids(error) == expected


@pytest.mark.asyncio
async def test_another_harness_keeps_the_error(store) -> None:
    work, _project = store
    client, frames = _client(work, backend=ACP_BACKEND_PI)
    _turn(frames, BACKGROUND_CALLS)

    with pytest.raises(AcpError):
        await _via_stream_events(client)


def _agents(project: Path) -> Path:
    return project / SESSION / "subagents" / "workflows" / WORKFLOW


def _filler(size: int) -> dict:
    """A row of about *size* bytes that names no call."""
    return {"type": "user", "message": {"role": "user", "content": "y" * size}}


def _calls(count: int, tag: str = "Agent") -> tuple[str, ...]:
    return tuple(f"toolu_bdrk_01{tag}Call{n:04d}" for n in range(count))


def _set_mtime(path: Path, seconds: int) -> None:
    os.utime(path, (seconds, seconds))


#: A moment in 2020, on an even second, that the tests below step their hand-set stamps
#: from. A volume that stores no date before 1980 keeps a stamp set in 1970 as that first
#: date, so stamps meant to differ would tie there.
_T0 = 1_600_000_000


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [64, 65, 453])
async def test_any_number_of_background_calls_completes_the_turn(store, count) -> None:
    work, project = store
    calls = _calls(count)
    # Six agents, as in a Workflow, each holding its share of the calls.
    for agent in range(6):
        _append(_agents(project) / f"agent-a{agent}.jsonl", *map(_tool_use_row, calls[agent::6]))
    client, frames = _client(work)
    _turn(frames, calls)

    await _via_stream_events(client)

    assert client._last_stop_reason == STOP_REASON_END_TURN


@pytest.mark.asyncio
async def test_a_call_in_the_first_line_of_a_large_transcript_completes(store) -> None:
    work, project = store
    early = "toolu_bdrk_01LongAgentFirstCallE1"
    # A long agent's first call, followed by more than the old 1 MiB tail.
    _append(_agents(project) / "agent-long.jsonl", _tool_use_row(early), *[_filler(1 << 19)] * 3)
    client, frames = _client(work)
    _turn(frames, (early, *BACKGROUND_CALLS))

    await _via_stream_events(client)

    assert client._last_stop_reason == STOP_REASON_END_TURN


@pytest.mark.asyncio
async def test_calls_in_the_oldest_of_many_transcripts_complete(store) -> None:
    work, project = store
    old = _calls(2, tag="Old")
    for number, call in enumerate(old):
        path = _agents(project) / f"agent-old{number}.jsonl"
        _append(path, _tool_use_row(call))
        _set_mtime(path, _T0 + 2 * number)
    # Newer than both: 66 transcripts naming none of the calls.
    for number in range(66):
        path = project / SESSION / "subagents" / f"agent-new{number}.jsonl"
        _append(path, _filler(16))
        _set_mtime(path, _T0 + 1_000_000 + 2 * number)
    client, frames = _client(work)
    _turn(frames, old)

    await _via_stream_events(client)

    assert client._last_stop_reason == STOP_REASON_END_TURN


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "last", [None, "cut", "no-newline"], ids=["whole-rows", "cut-row", "row-without-newline"]
)
async def test_a_last_line_still_being_written(store, last) -> None:
    """A row its newline has not reached is never read: its call keeps the error."""
    work, project = store
    partial = "toolu_bdrk_01PartialRowCallP1"
    row = json.dumps(_tool_use_row(partial))
    with (_agents(project) / "agent-1.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(row[:-3] if last == "cut" else row)
    client, frames = _client(work)
    _turn(frames, (*BACKGROUND_CALLS, partial) if last else BACKGROUND_CALLS)

    if last:
        with pytest.raises(AcpError):
            await _via_stream_events(client)
    else:
        await _via_stream_events(client)
        assert client._last_stop_reason == STOP_REASON_END_TURN


@pytest.mark.asyncio
async def test_a_row_the_budget_cuts_is_not_read(store, monkeypatch) -> None:
    """A whole JSON object before the budget's end is not a row until its newline."""
    work, project = store
    cut = "toolu_bdrk_01BudgetCutRowCallC1"
    row = json.dumps(_tool_use_row(cut))
    path = project / SESSION / "subagents" / "agent-cut.jsonl"
    path.write_text(row + " " * 2048 + "\n", encoding="utf-8")
    # Read first, so the budget ends inside its row.
    _set_mtime(path, 2_000_000_000)
    monkeypatch.setattr(
        "kiro_crew.acp.claude_background_calls._MAX_SCAN_BYTES", len(row.encode()) + 16
    )
    client, frames = _client(work)
    _turn(frames, (cut,))

    with pytest.raises(AcpError):
        await _via_stream_events(client)


@pytest.mark.asyncio
async def test_the_newest_transcripts_are_read_wherever_they_sit(store, monkeypatch) -> None:
    """The listing keeps the newest files of the whole tree, not the first ones walked."""
    work, project = store
    monkeypatch.setattr("kiro_crew.acp.claude_background_calls._MAX_LISTED", 4)
    for number in range(8):
        path = project / SESSION / "subagents" / f"agent-root{number}.jsonl"
        _append(path, _filler(16))
        _set_mtime(path, _T0 + 2 * number)
    for number in range(1, len(BACKGROUND_CALLS) + 1):
        _set_mtime(_agents(project) / f"agent-{number}.jsonl", _T0 + 1_000_000 + 2 * number)
    client, frames = _client(work)
    _turn(frames, BACKGROUND_CALLS)

    await _via_stream_events(client)

    assert client._last_stop_reason == STOP_REASON_END_TURN


def _symlink(link: Path, target: Path) -> None:
    try:
        os.symlink(target, link, target_is_directory=target.is_dir())
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"symlinks cannot be made here: {exc}")


@pytest.mark.asyncio
@pytest.mark.parametrize("linked", ["subagents", "transcript"])
async def test_a_symlink_in_the_tree_is_not_followed(store, tmp_path, linked) -> None:
    work, project = store
    subagents = project / SESSION / "subagents"
    if linked == "subagents":
        elsewhere = tmp_path / "elsewhere"
        os.replace(subagents, elsewhere)
        _symlink(subagents, elsewhere)
    else:
        outside = tmp_path / "outside.jsonl"
        _append(outside, _tool_use_row(OWN_CALL))
        _symlink(subagents / "agent-linked.jsonl", outside)
    client, frames = _client(work)
    _turn(frames, (*BACKGROUND_CALLS, OWN_CALL) if linked == "transcript" else BACKGROUND_CALLS)

    with pytest.raises(AcpError):
        await _via_stream_events(client)


@pytest.mark.asyncio
async def test_repeated_ids_complete_the_turn(store) -> None:
    work, _project = store
    client, frames = _client(work)
    frames.append(_incomplete(BACKGROUND_CALLS * 3))

    await _via_stream_events(client)

    assert client._last_stop_reason == STOP_REASON_END_TURN


@pytest.mark.asyncio
async def test_one_own_call_among_many_background_ones_still_fails_the_turn(store) -> None:
    work, project = store
    calls = _calls(100)
    _append(_agents(project) / "agent-many.jsonl", *map(_tool_use_row, calls))
    client, frames = _client(work)
    _turn(frames, (*calls[:50], OWN_CALL, *calls[50:]))

    with pytest.raises(AcpError) as raised:
        await _via_stream_events(client)

    assert OWN_CALL in str(raised.value)


def test_empty_missing_and_non_file_transcripts_read_nothing(tmp_path) -> None:
    empty = tmp_path / "agent-empty.jsonl"
    empty.touch()
    wanted = {call.encode(): call for call in BACKGROUND_CALLS}
    for path in (empty, tmp_path / "agent-missing.jsonl", tmp_path):
        found: set[str] = set()
        assert claude_background_calls._scan_transcript(str(path), wanted, found, 1 << 20) == 0
        assert found == set()


def test_a_transcript_swapped_for_a_symlink_reads_nothing(tmp_path) -> None:
    """The leaf is opened without following a link, as if one replaced it after the listing."""
    if not getattr(os, "O_NOFOLLOW", 0):
        pytest.skip("this platform has no O_NOFOLLOW")
    outside = tmp_path / "outside.jsonl"
    _append(outside, *map(_tool_use_row, BACKGROUND_CALLS))
    link = tmp_path / "agent-1.jsonl"
    _symlink(link, outside)
    wanted = {call.encode(): call for call in BACKGROUND_CALLS}
    found: set[str] = set()

    assert claude_background_calls._scan_transcript(str(link), wanted, found, 1 << 20) == 0
    assert found == set()


@pytest.mark.asyncio
@pytest.mark.parametrize("named_long", [False, True], ids=["after-it", "in-it"])
async def test_a_row_over_the_row_limit_is_passed_over(store, monkeypatch, named_long) -> None:
    """A call in an over-long row keeps the error; the rows after it are still read."""
    work, project = store
    monkeypatch.setattr("kiro_crew.acp.claude_background_calls._MAX_ROW_BYTES", 256)
    long_call, after = "toolu_bdrk_01LongRowCallL1", "toolu_bdrk_01AfterLongRowA1"
    long_row = _tool_use_row(long_call)
    long_row["message"]["content"][0]["input"]["file_path"] = "y" * 1024
    _append(_agents(project) / "agent-1.jsonl", long_row, _tool_use_row(after))
    client, frames = _client(work)
    _turn(frames, (*BACKGROUND_CALLS, long_call if named_long else after))

    if named_long:
        with pytest.raises(AcpError):
            await _via_stream_events(client)
    else:
        await _via_stream_events(client)
        assert client._last_stop_reason == STOP_REASON_END_TURN


@pytest.mark.asyncio
async def test_a_call_past_the_byte_budget_keeps_the_error(store, monkeypatch) -> None:
    work, project = store
    monkeypatch.setattr("kiro_crew.acp.claude_background_calls._MAX_SCAN_BYTES", 4096)
    for number in range(1, len(BACKGROUND_CALLS) + 1):
        _set_mtime(_agents(project) / f"agent-{number}.jsonl", _T0 + 2 * number)
    # The newest transcript uses the whole budget before the agents' calls are reached.
    newest = project / SESSION / "subagents" / "agent-busy.jsonl"
    _append(newest, *[_filler(1024)] * 8)
    _set_mtime(newest, _T0 + 1_000_000)
    client, frames = _client(work)
    _turn(frames, BACKGROUND_CALLS)

    with pytest.raises(AcpError):
        await _via_stream_events(client)
