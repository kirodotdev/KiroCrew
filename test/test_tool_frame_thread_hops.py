"""The frames of a shell call are handled without a worker thread.

A turn handles the frames of one call in order, so each thread it waits for on a
``tool_call`` frame delays the answer to that call's permission request. A shell call
names no file to snapshot and its input is short, so nothing of it needs a thread. A call
that writes a file, or sends a long input, keeps the thread, and every call is shown the
same whichever way it was read.
"""

from __future__ import annotations

import asyncio
import functools
from types import SimpleNamespace
from typing import Any

import pytest
from test_crew_api_tool_details import ASK, CALL, _calls, _end, _ended, _Turn

from kiro_crew.acp.tool_call_facts import ToolCallFacts
from kiro_crew.dashboard import chat_runner, chat_tool_data
from kiro_crew.dashboard.chat_turn import file_change_shapes as shapes
from kiro_crew.testing.synthetic_credentials import github_classic

SHELL = {"command": "ls -la", "background": True, "__tool_use_purpose": "look around"}


def _frames(raw_input: dict[str, Any], kind: str = "execute") -> list[Any]:
    call = {"toolCallId": CALL, "title": "Run", "kind": kind, "rawInput": raw_input}
    later = {"sessionUpdate": "tool_call_update", **call}
    return [
        {"sessionUpdate": "tool_call", **call, "status": "pending"},
        ASK,
        {**later, "status": "in_progress"},
        {**later, "status": "completed"},
        _end(),
    ]


@pytest.fixture
def in_threads(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The name of each function the test handed to a worker thread."""
    names: list[str] = []
    to_thread = asyncio.to_thread

    async def _recorded(func: Any, /, *args: Any, **kwargs: Any) -> Any:
        whole = func
        while isinstance(whole, functools.partial):
            whole = whole.func
        names.append(getattr(whole, "__name__", ""))
        return await to_thread(func, *args, **kwargs)

    monkeypatch.setattr(asyncio, "to_thread", _recorded)
    return names


@pytest.mark.asyncio
async def test_a_shell_calls_frames_wait_for_no_thread(tmp_path, monkeypatch, in_threads) -> None:
    turn = _Turn(tmp_path, monkeypatch)
    await turn.run(_frames(SHELL))
    (call,) = _calls(_ended(turn.live))
    assert (call["crew"]["input"], call["crew"]["status"]) == (SHELL, "completed")
    assert not {"_shown_once", "_snapshot_tool_writes"} & set(in_threads)


@pytest.mark.asyncio
async def test_a_write_and_a_long_input_keep_the_thread(tmp_path, monkeypatch, in_threads) -> None:
    turn = _Turn(tmp_path, monkeypatch)
    text = "x" * (chat_tool_data._INLINE_CHARS + 1)
    write = {"command": "create", "path": str(tmp_path / "new.txt"), "text": text}
    await turn.run(_frames(write, "edit"))
    assert _calls(_ended(turn.live))[0]["crew"]["input"] == write
    assert {"_shown_once", "_snapshot_tool_writes"} <= set(in_threads)


# ── which frame is short ─────────────────────────────────────────────────────


class _Unread(list):
    """A list that fails the test when it is walked."""

    def __iter__(self) -> Any:
        raise AssertionError("walked")


@pytest.mark.parametrize(
    ("facts", "short"),
    [
        (ToolCallFacts(raw_input=SHELL), True),
        (ToolCallFacts(raw_input={"command": "x" * 1900}), True),
        (ToolCallFacts(raw_input={"command": "x" * 2049}), False),
        (ToolCallFacts(raw_input={"x" * 2049: 1}), False),
        (ToolCallFacts(raw_input={"values": list(range(500))}), False),
        (ToolCallFacts(raw_input={"values": _Unread(range(5000))}), False),
        (ToolCallFacts(raw_input={"timeout": 120_000}), True),
        (ToolCallFacts(raw_input={"value": 10**4000}), False),
        (ToolCallFacts(raw_input={"k": {"a": "b"}, "paths": ["a.py", "b.py"]}), True),
        (ToolCallFacts(raw_input={"k": {"a": {"b": _Unread()}}}), False),
        (ToolCallFacts(diffs=(("a.py", "x" * 1100, "y" * 1100),)), False),
        (ToolCallFacts(diffs=(("a.py", None, "x"), ("b.py", "x", "y"))), True),
        (ToolCallFacts(locations=(("a.py", 3),)), True),
        (ToolCallFacts(locations=tuple((f"{n}.py", n) for n in range(200))), False),
    ],
)
def test_a_frame_is_short_by_its_text_its_values_and_its_depth(facts: Any, short: bool) -> None:
    assert chat_tool_data._is_short(facts) is short


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "facts",
    [
        ToolCallFacts(status="pending", kind="execute", raw_input=SHELL),
        ToolCallFacts(
            raw_input={"command": f"curl -H 'token: {github_classic(seed=7)}' a.example"}
        ),
        ToolCallFacts(raw_input={"password": "hunter2hunter2", "n": [1, 2.5, None, "a"]}),
        ToolCallFacts(diffs=(("a.py", None, f"key = '{github_classic(seed=8)}'"),)),
        ToolCallFacts(locations=((f"/{github_classic(seed=9)}", 3),)),
    ],
)
async def test_a_short_frame_reads_the_same_on_the_loop_and_in_a_thread(
    facts: Any, monkeypatch, in_threads
) -> None:
    event = SimpleNamespace(kind="tool_call", tool_facts=facts)
    read = []
    for most in (chat_tool_data._INLINE_CHARS, 0):
        monkeypatch.setattr(chat_tool_data, "_INLINE_CHARS", most)
        turn = SimpleNamespace(_tool_data_sent={})
        first = await chat_tool_data._patch(turn, CALL, event)
        # The second frame repeats the parts, so it says nothing of them.
        read.append((first, await chat_tool_data._patch(turn, CALL, event), turn._tool_data_sent))
        assert in_threads == ([] if most else ["_shown_once"] * 2)
    assert read[0] == read[1]


# ── which call names no write ────────────────────────────────────────────────


def _event(raw_params: Any, **fields: Any) -> Any:
    return SimpleNamespace(raw_tool_params=raw_params, **fields)


def test_no_write_shape_has_a_command() -> None:
    """Else a call with that key and no write command of kiro-cli's would still be a write."""
    keys = [key for _path, shape in shapes._HARNESS_WRITE_SHAPES for key in shape]
    assert "command" not in {*keys, *shapes._PATCH_PARAM_KEYS}


@pytest.mark.parametrize("command", ["ls -la", "view", "", None, 7, ["ls"], {"run": "ls"}])
@pytest.mark.parametrize("server", ["", "probe"])
def test_a_call_passed_over_has_no_snapshot(tmp_path, command: Any, server: str) -> None:
    file = tmp_path / "a.txt"
    file.write_text("before", encoding="utf-8")
    fields = {"mcp_server_name": server, "tool_kind": "edit", "diff_path": str(file)}
    for path_key, shape in (("path", ()), *shapes._HARNESS_WRITE_SHAPES):
        raw_params = {**dict.fromkeys(shape, "x"), path_key: str(file), "command": command}
        event = _event(raw_params, diff_old_text="before", tool_input="", **fields)
        assert chat_runner._names_no_write(event)
        assert chat_runner._snapshot_tool_writes(event, str(tmp_path)) == []


@pytest.mark.parametrize("command", ["create", "strReplace", "insert"])
def test_a_write_command_is_not_passed_over(command: str) -> None:
    assert not chat_runner._names_no_write(_event({"command": command, "path": "a.txt"}))


@pytest.mark.parametrize("raw_params", [None, {}, {"file_path": "a", "content": "b"}, "*** Begin"])
def test_a_call_with_no_command_is_not_passed_over(raw_params: Any) -> None:
    assert not chat_runner._names_no_write(_event(raw_params))
