"""A turn with tool calls, as each engine really sends it, never copies the transcript.

The frames are recordings of the engines (``fixtures/acp_frames``). They go through the
real parser and the real turn runner, and the real periodic flush runs after every frame,
so each tool row is saved while its call runs and gets its result afterwards. The chat is
then read back from disk and must be what memory holds, each result on its own row.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any

import pytest
from acp_frame_replay_harness import fixture_files, read_fixture
from chat_runner_coverage_helpers import _quiet_sel
from test_turn_saves_only_append import KEY, _Chat, _says, copies  # noqa: F401 -- a fixture

from kiro_crew import history_late_results
from kiro_crew.acp._dispatch import parse_session_update
from kiro_crew.dashboard import late_results
from kiro_crew.dashboard.slot_persistence.message_entries import _build_message_entry_uncached
from kiro_crew.providers.acp_turns import _to_llm_event
from kiro_crew.providers.base import LLMEvent

_SHOWN = ("tool_call", "tool_call_update", "agent_message_chunk")


def _updates(path: Path) -> list[dict[str, Any]]:
    _head, frames = read_fixture(path)
    found = [(frame.get("params") or {}).get("update") for frame in frames]
    return [u for u in found if isinstance(u, dict) and u.get("sessionUpdate") in _SHOWN]


def _has_tools(path: Path) -> bool:
    return any(u["sessionUpdate"] == "tool_call" for u in _updates(path))


#: Two recordings of each engine; ``LATE_RESULTS_FRAMES=all`` runs every one by hand.
_ALL = [p for p in fixture_files() if _has_tools(p)]


def _largest_two_of_each_engine() -> list[Path]:
    engines = sorted({p.parent for p in _ALL})
    ranked = sorted(_ALL, key=lambda p: (len(_updates(p)), p.name))
    return [p for engine in engines for p in [q for q in ranked if q.parent == engine][-2:]]


_RECORDINGS = (
    _ALL if os.environ.get("LATE_RESULTS_FRAMES") == "all" else _largest_two_of_each_engine()
)


#: These turns still write the whole file once, as every turn with a tool did before: a
#: call that is renamed and sends no arguments (a refused one, or a shell command on pi), a
#: file edit (its card belongs on its own row), a call id used twice, or new arguments that
#: leave out something the first ones said.
_ONE_COPY = frozenset(
    {
        "antigravity/turn-live-1.5.2-tools",
        "antigravity/turn-live-tools",
        "claude/tools-allowlist-builtins-row-live",
        "claude/tools-allowlist-default-live",
        "claude/tools-allowlist-user-files-live",
        "deepseek/tool-call-id-reuse-live",
        "kas/side-read-only-live",
        "kiro/side-read-only-live",
        "kiro/tool-classes-a-live",
        "kiro/tool-classes-b-live",
        "opencode/tool-call-live",
        "pi/permission-request-live",
        "pi/steering-live",
        "pi/zero-tools-refused-live",
        "strands/mcp-relaunch-add-live",
        "strands/mcp-relaunch-remove-live",
    }
)
#: A call it reported as failed gets its output twice after that.
_TWO_COPIES = "antigravity/turn-live-step-error"


@pytest.fixture
def chat(tmp_path, monkeypatch):
    # Every file counts as a big one, so a result waits for a row.
    monkeypatch.setattr(late_results, "_LONGEST_WAIT_BYTES", 1)
    with _quiet_sel():
        yield _Chat(tmp_path, monkeypatch)


def _saved(chat: _Chat) -> list[dict]:
    log = chat.state.conversation_log
    log._invalidate_cache(KEY)
    return [_plain(row) for row in log.read_messages(KEY)]


def _held(chat: _Chat) -> list[dict]:
    built = [_build_message_entry_uncached(m) for m in chat.slot.messages]
    return [_plain(row) for row in built if row is not None]


def _plain(row: dict) -> dict:
    return {**row, "meta": history_late_results.without_carried(row.get("meta") or {})}


def _streamed(chat: _Chat, frames: list[Any]) -> Any:
    """The engine sending *frames*, with a periodic flush after each."""
    caches: dict[str, Any] = {
        f"{name}_cache": {}
        for name in ("tool_input", "shell", "raw_params", "mcp_server_name", "tool_name")
    }

    async def _stream():
        for frame in frames:
            if isinstance(frame, LLMEvent):
                yield frame
            else:
                for event in parse_session_update(frame, **caches):
                    yield _to_llm_event(event)
            if frame is not frames[-1]:  # the reply is stamped as the end right after it
                await asyncio.to_thread(chat.state._flush_dirty_slots)

    return _stream


@pytest.mark.asyncio
@pytest.mark.parametrize("path", _RECORDINGS, ids=lambda p: f"{p.parent.name}-{p.stem}")
async def test_a_recorded_turn_only_appends_and_reads_back_whole(
    chat, copies, path  # noqa: F811
) -> None:
    await chat.turn("one", _says("first"))
    await chat.turn("two", _says("second"))
    copies.clear()

    await chat.turn("three", _streamed(chat, [*_updates(path), *_says("Done.")]))

    tools = [m for m in chat.slot.messages if m["role"] == "tool"]
    assert tools
    await asyncio.to_thread(chat.state._flush_dirty_slots)
    name = f"{path.parent.name}/{path.stem}"
    allowed = 2 if name == _TWO_COPIES else 1 if name in _ONE_COPY else 0
    assert len(copies) <= allowed
    assert _saved(chat) == _held(chat)
    restored = await asyncio.to_thread(chat.after_a_restart)
    chat.slot = restored
    assert _saved(chat) == _held(chat)
