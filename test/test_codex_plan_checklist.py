"""Codex's checklist reaches the task progress bar, read-only, as Claude Code's does.

Codex offers the model its checklist tool, ``update_plan``, only when
``tools.update_plan.enabled`` is set; without it a call is answered "unsupported call:
update_plan". The codex launch sets it in ``CODEX_CONFIG``
(``acp.harness.codex.CODEX_PLAN_TOOL_CONFIG``), and codex-acp sends each list the tool
writes as the legacy ACP ``plan`` update Crew already reads for claude
(``acp.plan_checklist``), because Crew declares no ``clientCapabilities.plan``.

``plan-checklist-live.jsonl`` is one live codex-acp 2.12.1 turn (the lane pin) against a
stub model that made three ``update_plan`` calls: a three-step plan started, its first
step done and the second in progress, then every step done.

Section 1 replays the frames through the real ``AcpClient._dispatch_events``, section 2
a real dashboard turn, section 3 the spawn env that turns the tool on.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from acp_frame_replay_harness import CORPUS, read_fixture
from turn_harness import ScriptedProvider, TurnContext, TurnScript, run_turn

from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.harness.codex import CodexHarness
from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_TODO_UPDATE,
    STOP_REASON_END_TURN,
    AcpEvent,
    JsonRpcMessage,
)
from kiro_crew.agent_sdk.backends import ACP_BACKEND_CODEX, ACP_BACKEND_KIRO
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

FIXTURE = CORPUS / "codex" / "plan-checklist-live.jsonl"
SESSION = "codex-session-1"


def _tasks(*rows: tuple[str, bool]) -> dict[str, Any]:
    return {
        "description": "",
        "tasks": [
            {"id": str(i + 1), "text": text, "completed": done}
            for i, (text, done) in enumerate(rows)
        ],
        "read_only": True,
    }


SNAPSHOTS = [
    _tasks(("Read the failing test", False), ("Fix the parser", False), ("Run the tests", False)),
    _tasks(("Read the failing test", True), ("Fix the parser", False), ("Run the tests", False)),
    _tasks(("Read the failing test", True), ("Fix the parser", True), ("Run the tests", True)),
]


def _messages() -> list[JsonRpcMessage]:
    meta, frames = read_fixture(FIXTURE)
    assert meta["backend"] == ACP_BACKEND_CODEX
    # The prompt's own answer closes the turn below; replay the updates only.
    return [JsonRpcMessage.from_dict(f) for f in frames if f.get("method")]


async def _turn(backend: str = ACP_BACKEND_CODEX) -> list[AcpEvent]:
    client = AcpClient(acp_backend=backend)
    client._session_id = SESSION
    frames: list[tuple[str, JsonRpcMessage]] = [("update", m) for m in _messages()]
    frames.append(("complete", JsonRpcMessage(id=1, result={"stopReason": STOP_REASON_END_TURN})))

    async def _fake_loop(req_id, timeout):
        for frame in frames:
            yield frame

    client._prompt_loop = _fake_loop  # type: ignore[assignment]
    return [e async for e in client._dispatch_events(req_id=1, timeout=FALLBACK_TIMEOUT_SECS)]


# ── 1. The live frames, through the real client ────────────────────────────────


@pytest.mark.asyncio
async def test_the_live_update_plan_frames_become_todo_updates_in_order() -> None:
    events = await _turn()
    assert [e.todo for e in events if e.kind == EVENT_TODO_UPDATE] == SNAPSHOTS
    assert events[-1].kind == EVENT_COMPLETE


def test_codex_keeps_its_own_checklist() -> None:
    assert capabilities_for(ACP_BACKEND_CODEX).keeps_own_checklist is True


# ── 2. A dashboard turn ────────────────────────────────────────────────────────


class _CodexProvider(ScriptedProvider):
    capabilities = capabilities_for(ACP_BACKEND_CODEX)


class _KiroProvider(ScriptedProvider):
    capabilities = capabilities_for(ACP_BACKEND_KIRO)


@pytest.mark.asyncio
async def test_a_dashboard_turn_draws_codexs_plan_read_only() -> None:
    todo_events = [e for e in await _turn() if e.kind == EVENT_TODO_UPDATE]
    done = AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN)
    record = await run_turn(TurnScript(events=[*todo_events, done], provider=_CodexProvider))
    sent = [frame.payload["todo"] for frame in record.frames("todo_update")]
    assert [(t["total"], t["completed"], t["current"]) for t in sent] == [
        (3, 0, "Read the failing test"),
        (3, 1, "Fix the parser"),
        (3, 3, ""),
    ]
    assert all(t["read_only"] is True for t in sent)


def _seed_list_from_another_harness(ctx: TurnContext) -> None:
    """The list a chat holds after its earlier seat (kiro-cli or claude) wrote one."""
    ctx.slot.set_todo(
        {
            "description": "Earlier seat",
            "tasks": [
                {"id": "1", "text": "read runbook", "completed": True},
                {"id": "2", "text": "RCA SC", "completed": False},
            ],
        }
    )


def _prompt_sent(record: Any) -> str:
    [call] = [call for call in record.provider_calls if call.name == "stream"]
    return str(call.args[0])


@pytest.mark.asyncio
async def test_a_chat_switched_to_codex_is_not_told_to_call_todo_list() -> None:
    """The recovery block names kiro-cli's ``todo_list``, which Codex does not have."""
    done = AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN)
    codex = await run_turn(
        TurnScript(events=[done], provider=_CodexProvider, setup=_seed_list_from_another_harness)
    )
    assert "[Task checklist" not in _prompt_sent(codex)
    # The same cold start on kiro-cli carries it, so the check above measures the gate.
    kiro = await run_turn(
        TurnScript(events=[done], provider=_KiroProvider, setup=_seed_list_from_another_harness)
    )
    assert "[Task checklist — automatic recovery]" in _prompt_sent(kiro)


# ── 3. The codex launch turns update_plan on ───────────────────────────────────


def test_a_codex_spawn_turns_the_update_plan_tool_on() -> None:
    env: dict[str, str] = {"CODEX_PATH": ""}
    CodexHarness().apply_spawn_env(env)
    assert json.loads(env["CODEX_CONFIG"]) == {"tools": {"update_plan": {"enabled": True}}}
    from kiro_crew.acp.harness import codex as codex_mod

    assert codex_mod.CODEX_PLAN_TOOL_CONFIG == {"tools": {"update_plan": {"enabled": True}}}


@pytest.mark.parametrize(
    "operator_value", ['{"model":"custom"}', '{"tools":{"update_plan":{"enabled":false}}}']
)
def test_the_operators_codex_config_wins_whole(operator_value: str) -> None:
    env: dict[str, str] = {"CODEX_PATH": "", "CODEX_CONFIG": operator_value}
    CodexHarness().apply_spawn_env(env)
    assert env["CODEX_CONFIG"] == operator_value
