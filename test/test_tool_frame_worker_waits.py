"""A shell command's frames wait for no worker thread (#63761): a small
frame's tool-card text is read on the loop, as a short approval option list
already was, and a frame naming no write is not sent to a thread to learn
that it snapshots nothing."""

from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest

from kiro_crew.acp.tool_call_facts import ToolCallFacts
from kiro_crew.dashboard import chat_tool_data, crew_tool_data
from kiro_crew.dashboard.chat_turn import file_change_shapes


async def _patch_threads(monkeypatch, raw_input) -> tuple[dict, list[int]]:
    threads: list[int] = []
    shown_once = chat_tool_data._shown_once

    def recording(facts, sent):
        threads.append(threading.get_ident())
        return shown_once(facts, sent)

    monkeypatch.setattr(chat_tool_data, "_shown_once", recording)
    turn = SimpleNamespace(_tool_data={}, _tool_data_sent={})
    event = SimpleNamespace(
        tool_facts=ToolCallFacts(raw_input=raw_input), tool_output="", kind="tool_call"
    )
    patch, _ = await chat_tool_data._patch(turn, "call-1", event)
    return patch, threads


@pytest.mark.asyncio
async def test_a_small_frame_is_read_without_a_worker_thread(monkeypatch) -> None:
    patch, threads = await _patch_threads(monkeypatch, {"command": "ls -la"})
    assert patch["input"] == {"command": "ls -la"}
    assert threads == [threading.get_ident()]


@pytest.mark.asyncio
async def test_a_long_frame_still_goes_to_a_worker_thread(monkeypatch) -> None:
    long = {"command": "x" * (crew_tool_data.MAX_OPTIONS_BYTES + 1)}
    _, threads = await _patch_threads(monkeypatch, long)
    assert threads and threads != [threading.get_ident()]


@pytest.mark.parametrize(
    ("event", "names_a_write"),
    [
        (SimpleNamespace(raw_tool_params={"command": "ls -la"}), False),
        (SimpleNamespace(raw_tool_params={"command": "create", "path": "/tmp/x"}), True),
        (SimpleNamespace(raw_tool_params={"file_path": "/tmp/x", "content": "y"}), True),
        (SimpleNamespace(raw_tool_params={"patchText": "*** Begin Patch\n"}), True),
        (SimpleNamespace(raw_tool_params={"command": "strReplace"}, diff_path="/tmp/x"), True),
        (SimpleNamespace(raw_tool_params=None, tool_kind="edit", tool_input_redacted=False,
                         tool_input="*** Begin Patch\n*** Add File: x\n"), True),
        (SimpleNamespace(raw_tool_params=None, tool_kind="execute", tool_input_redacted=False,
                         tool_input="ls -la"), False),
    ],
)
def test_only_a_frame_naming_a_write_is_snapshotted(event, names_a_write) -> None:
    names = getattr(file_change_shapes, "_names_a_write", None)
    assert names is not None, "a frame naming no write must skip the snapshot thread"
    assert names(event) is names_a_write
