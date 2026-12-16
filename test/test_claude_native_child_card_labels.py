"""A Claude Agent-tool child's card names its task and its agent type the right way round.

claude-agent-acp's ``subagent_update`` carries a ``title`` and a ``description``. Up to
0.99.0 (``test/fixtures/claude_native_subagents/agent-task-0.94.0.jsonl``) the title is
the agent type and the description is the Agent call's task. From 0.99.1 the adapter's
``rfdLabels`` sends the child's name or task as the title and its agent type as the
description, only when the two differ: the pinned 0.113.0 recording
(``test/fixtures/acp_frames/claude/worker-native-tool-limits-live.jsonl``) announces the
child with ``"title": "Tool availability check", "description": "general-purpose"``.

Each test reads the row or card the person sees. No clock is involved.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from test_claude_shared_runtime import harness  # noqa: F401  (fixture, by name)
from test_claude_shared_surfaces import _answer, _run, _turn, _update

from kiro_crew.acp._dispatch import agent_version_from_init
from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.types import EVENT_SUBAGENT_LIST, JsonRpcMessage
from kiro_crew.agent_sdk.backends import ACP_BACKEND_CLAUDE
from kiro_crew.dashboard.chat_runner import _native_subagent_sync
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

FIXTURES = Path(__file__).parent / "fixtures"
CAPTURE = FIXTURES / "acp_frames" / "claude" / "worker-native-tool-limits-live.jsonl"
OLD_CAPTURE = FIXTURES / "claude_native_subagents" / "agent-task-0.94.0.jsonl"

CHILD = "child-0001"
#: Below 0.99.1, or with no reported version: title = agent type.
OLD_ORDER = ["", "0.94.0", "0.99.0"]
#: From 0.99.1: title = name or task, description = agent type.
NEW_ORDER = ["0.99.1", "0.107.0", "0.113.0"]


def _client(version: str) -> AcpClient:
    client = AcpClient(acp_backend=ACP_BACKEND_CLAUDE)
    client._session_id = "parent-0001"
    client._agent_version = version
    client._agent_version_read = True
    return client


def _announce(**fields: Any) -> dict[str, Any]:
    return {"sessionUpdate": "subagent_update", "sessionId": CHILD, **fields}


def _ordered(version: str, agent: str, task: str) -> dict[str, str]:
    """*agent* and *task* as *version*'s adapter labels them."""
    new = version in NEW_ORDER
    return {"title": task if new else agent, "description": agent if new else task}


def _prompt(text: str) -> dict[str, Any]:
    content = [{"type": "text", "text": text}]
    return {"sessionUpdate": "session_message", "messageId": "toolu_agent", "content": content}


def _labels(client: AcpClient) -> tuple[str, str]:
    row = client._native_child_rows[CHILD]
    return row["agentName"], row["initialQuery"]


def _recording() -> tuple[str, str, list[dict]]:
    """The version the recording's ``initialize`` answer reports, the parent session
    id, and the frames from the child's announce to the prompt's answer."""
    lines = [json.loads(line) for line in CAPTURE.read_text(encoding="utf-8").splitlines()]
    init = next(line for line in lines[1:] if line.get("id") == 1)
    version = agent_version_from_init(init["result"])
    frames: list[dict] = []
    parent = ""
    for line in lines[1:]:
        update = (line.get("params") or {}).get("update") or {}
        if update.get("sessionUpdate") == "subagent_update" and not frames:
            parent = line["params"]["sessionId"]
        if parent:
            frames.append(line)
            if line.get("id") is not None and "result" in line:
                break
    return version, parent, frames


async def _replay(client: AcpClient, frames: list[dict]) -> list:
    msgs = [JsonRpcMessage.from_dict(frame) for frame in frames]
    script = [("complete" if m.id is not None else "update", m) for m in msgs]
    if script[-1][0] != "complete":
        script.append(("complete", JsonRpcMessage(id=1, result={"stopReason": "end_turn"})))

    async def _fake_loop(req_id, timeout):
        for item in script:
            yield item

    client._prompt_loop = _fake_loop  # type: ignore[method-assign]
    return [
        e
        async for e in client._dispatch_events(
            req_id=script[-1][1].id, timeout=FALLBACK_TIMEOUT_SECS
        )
    ]


def _cards(events: list) -> list[dict]:
    """The ``subagent_spawn`` payloads the dashboard broadcasts for *events*' rosters."""
    state = MagicMock()
    slot = MagicMock()
    slot.key = "slot-1"
    tracker: dict = {}
    for event in events:
        if event.kind == EVENT_SUBAGENT_LIST:
            _native_subagent_sync(state, slot, event.subagents, tracker)
    return [c.args[1] for c in state.broadcast_ws.call_args_list if c.args[0] == "subagent_spawn"]


@pytest.mark.asyncio
async def test_the_pinned_adapters_child_card_shows_its_task_not_its_agent_type() -> None:
    version, parent, frames = _recording()
    assert version == "0.113.0"
    client = _client(version)
    client._session_id = parent

    cards = _cards(await _replay(client, frames))
    assert len(cards) == 1
    assert (cards[0]["agent"], cards[0]["task"]) == ("general-purpose", "Tool availability check")


@pytest.mark.asyncio
async def test_the_0_94_adapters_card_keeps_its_order() -> None:
    lines = [json.loads(line) for line in OLD_CAPTURE.read_text(encoding="utf-8").splitlines()]
    frames = [line for line in lines[1:] if "_turn_end" not in line]
    cards = _cards(await _replay(_client("0.94.0"), frames))
    assert [(c["agent"], c["task"]) for c in cards] == [("general-purpose", "say pong")]


@pytest.mark.parametrize("version", OLD_ORDER)
def test_below_the_floor_or_unknown_the_title_is_the_agent_type(version: str) -> None:
    client = _client(version)
    client._note_subagent_update(_announce(title="general-purpose", description="say pong"))
    assert _labels(client) == ("general-purpose", "say pong")


@pytest.mark.parametrize("version", NEW_ORDER)
def test_from_the_floor_the_title_is_the_task(version: str) -> None:
    client = _client(version)
    client._note_subagent_update(
        _announce(title="Tool availability check", description="general-purpose")
    )
    assert _labels(client) == ("general-purpose", "Tool availability check")


@pytest.mark.parametrize("version", NEW_ORDER)
def test_from_the_floor_a_title_with_no_description_is_the_agent_type(version: str) -> None:
    """From 0.99.1 the description is left out when the role equals the title, and a
    child with no role is never announced: a title alone is the role."""
    client = _client(version)
    client._note_subagent_update(_announce(title="Explore", state={"state": "running"}))
    assert _labels(client) == ("Explore", "")


@pytest.mark.parametrize("version", NEW_ORDER)
def test_from_the_floor_a_role_only_card_takes_its_task_from_the_prompt(version: str) -> None:
    client = _client(version)
    client._note_subagent_update(_announce(title="Explore", state={"state": "running"}))
    events = client._note_session_message(CHILD, _prompt("List the test files."))
    assert _labels(client) == ("Explore", "List the test files.")
    [roster] = [e.subagents for e in events if e.kind == EVENT_SUBAGENT_LIST]
    assert [(r["agentName"], r["initialQuery"]) for r in roster] == [
        ("Explore", "List the test files.")
    ]


@pytest.mark.parametrize("version", [*OLD_ORDER, *NEW_ORDER])
def test_a_state_only_frame_changes_no_label(version: str) -> None:
    client = _client(version)
    first = _ordered(version, "general-purpose", "say pong")
    client._note_subagent_update(_announce(state={"state": "running"}, **first))
    client._note_subagent_update(_announce(state={"state": "idle", "stopReason": "end_turn"}))
    assert _labels(client) == ("general-purpose", "say pong")
    assert client._native_child_rows[CHILD]["status"]["type"] == "completed"


@pytest.mark.parametrize("version", ["0.94.0", "0.113.0"])
def test_the_prompt_fills_a_task_only_when_it_is_missing(version: str) -> None:
    prompt = _prompt("Count the files.")
    client = _client(version)
    client._note_subagent_update(_announce(state={"state": "running"}))
    client._note_session_message(CHILD, prompt)
    assert _labels(client) == ("", "Count the files.")

    titled = _client(version)
    titled._note_subagent_update(_announce(**_ordered(version, "general-purpose", "say pong")))
    titled._note_session_message(CHILD, prompt)
    assert _labels(titled) == ("general-purpose", "say pong")


@pytest.mark.usefixtures("harness")
def test_the_shared_runtime_reads_the_same_order_by_its_version(tmp_path) -> None:
    """``AcpSessionHandle`` runs the same reader with its runtime's ``agent_version``."""
    labels = _ordered("0.113.0", "general-purpose", "Tool availability check")
    running = _update("s-a", _announce(state={"state": "running"}, **labels))

    async def scenario(rt, chat_a, chat_b, stdout):
        rt._agent_version = "0.113.0"
        return await _turn(rt, chat_a, stdout, [running, *_answer()])

    rosters = [e.subagents for e in _run(tmp_path, scenario) if e.kind == EVENT_SUBAGENT_LIST]
    assert rosters
    row = rosters[-1][0]
    assert (row["agentName"], row["initialQuery"]) == ("general-purpose", "Tool availability check")
