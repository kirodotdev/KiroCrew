"""The card of a sub-agent a KAS chat's own agent dispatched lists the child's tool calls.

A KAS child's tool call reaches the turn only as its activity event. In a chat whose
registration mounted Kiro Crew's helper the child's card is an engine card and lists
the call. A chat whose own agent mounts the engine's sub-agent tool itself starts its
children in the engine too, and their cards are not engine cards.

Every test replays frames a KAS engine sent (``fixtures/kas_native_subagents``:
kiro-cli 3.5.0 on the KAS engine) through a real session handle that registered what
``KasHarness.session_extras`` built for the chat's agent, and through a real dashboard
turn. Each is one kind of chat that can hold a KAS child and states the whole stream
its card is sent.

In the two-helpers recording each child runs one shell command and then writes its
answer. The child's name is rewritten where the chat's agent names its own; nothing
else in a recording is changed. The pipeline frames are not recorded: no fixture holds
a pipeline, so they have the shapes ``test_kas_subagent_progress.py`` reads.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from engine_turn_helpers import client, session
from kas_engine_child_helpers import (
    _agents_dir,
    _batch,
    _default_spec,
    _handle,
    _own,
    _setting,
    _write,
)

from kiro_crew import agent_state
from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_TEXT_CHUNK,
    STOP_REASON_END_TURN,
    AcpEvent,
    JsonRpcMessage,
)
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.dashboard import engine_subagent_cards as cards

agents_dir = pytest.fixture(_agents_dir)
setting = pytest.fixture(_setting)

_FIXTURES = Path(__file__).parent / "fixtures" / "kas_native_subagents"
_HELPER = "kirocrew-helper"
#: The first child of the two-helpers recording, its one tool call and what it wrote.
_SUBTASK = "9890b798-fec7-422a-90ee-08528e755770"
_CALL = "run_command_toolu_bdrk_01LP12DFuVXtgJ8Av5yepuup"
_TITLE = "Run echo and report output"
_OUTPUT = "Output:\none\n\n\nExit Code: 0\n"
_ANSWER = "The command `echo one` printed `one` and exited with code 0."

#: The stream of a card that lists its child's call: the call when it starts, then the
#: child's own text. The finished call's output is not in it.
_LISTED = ["spawn", f"tool: {_TITLE}", f"text: {_ANSWER}", "done"]
#: The stream of an engine card: the call, its output, then the child's text.
_ENGINE = ["spawn", f"tool: {_TITLE}", f"text: {_OUTPUT}{_ANSWER}", "done"]

_OWN_TOOLS = ["fs_read", "use_subagent"]
_OWN_SETTINGS = {"subagent": {"availableAgents": ["own-model"]}}


def _kiro(params: dict[str, Any]) -> dict[str, Any]:
    return (params["update"].get("_meta") or {}).get("kiro") or {}


def _recorded(child: str = _HELPER) -> tuple[str, list[dict[str, Any]]]:
    """The session id and the sub-agent frames of the two-helpers recording, its child named *child*."""
    lines = (_FIXTURES / "two-helpers-turn.jsonl").read_text(encoding="utf-8").splitlines()
    text = "\n".join(lines[1:]).replace(_HELPER, child)
    params = [json.loads(line)["params"] for line in text.splitlines() if line.strip()]
    frames = [p for p in params if _kiro(p).get("agentSubtaskId")]
    return str(frames[0]["sessionId"]), frames


def _is_first_childs_call(params: dict[str, Any]) -> bool:
    return params["update"].get("toolCallId") == _CALL


def _kas_session(handle: Any) -> Any:
    """A scripted provider on *handle*'s session whose backend is KAS, as the ACP
    session provider's is."""

    class _Kas(session(handle)):  # type: ignore[misc]
        capabilities = capabilities_for(ACP_BACKEND_KAS)

    return _Kas


async def _card_frames(
    handle: Any,
    frames: list[dict[str, Any]],
    *,
    subtask: str = _SUBTASK,
    look_after: int | None = None,
    seen: list[Any] | None = None,
) -> list[tuple[str, dict[str, Any]]]:
    """The frames the card of *subtask* is sent in a real dashboard turn over *frames*.

    With *look_after*, the turn's reconnect snapshots are read into *seen* once the
    frame at that index has been handled, as a page that reconnects there reads them.
    """
    from turn_harness import Do, TurnScript, run_turn

    steps: list[Any] = []
    for index, params in enumerate(frames):
        steps.extend(handle._handle_update(JsonRpcMessage(method="session/update", params=params)))
        if index == look_after and seen is not None:
            steps.append(Do(lambda ctx: seen.extend(ctx.state.native_subagent_snapshots())))
    turn = await run_turn(
        TurnScript(
            events=[
                *steps,
                AcpEvent(kind=EVENT_TEXT_CHUNK, text="Both ran."),
                AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
            ],
            provider=_kas_session(handle),
        )
    )
    card = f"native:{subtask}"
    return [
        (frame.kind, frame.payload)
        for frame in turn.ws_frames
        if frame.kind.startswith("subagent_")
        and isinstance(frame.payload, dict)
        and frame.payload.get("id") == card
    ]


def _stream(frames: list[tuple[str, dict[str, Any]]]) -> list[str]:
    """A card's frames in order, the text chunks between two other frames joined."""
    out: list[str] = []
    for kind, payload in frames:
        name = kind.removeprefix("subagent_")
        if name == "tool":
            out.append(f"tool: {payload['tool']}")
        elif name != "chunk":
            out.append(name)
        elif out and out[-1].startswith("text: "):
            out[-1] += payload["text"]
        else:
            out.append(f"text: {payload['text']}")
    return out


def _is_engine_chat(handle: Any) -> bool:
    """Whether a turn on *handle*'s session draws its sub-agents as engine cards."""
    return cards.session_runs_engine_children(SimpleNamespace(_acp_client=client(handle)))


def _marked(frames: list[tuple[str, dict[str, Any]]]) -> bool:
    """Whether a card's own frames carry the engine mark."""
    return any(payload.get("engine") for kind, payload in frames if kind != "subagent_chunk")


async def _own_agent_chat(agents_dir: Path, tmp_path: Path, **spec: Any) -> tuple[Any, list[Any]]:
    """A chat on the person's own agent ``boss``, which starts ``own-model`` itself."""
    _write(
        agents_dir, _own("boss", **{"tools": _OWN_TOOLS, "toolsSettings": _OWN_SETTINGS, **spec})
    )
    _write(agents_dir, _own("own-model"))
    sid, frames = _recorded("own-model")
    handle = _handle(await _batch("boss"), tmp_path, agent="boss", sid=sid)
    return handle, frames


# ── a person's own agent ──────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("preview", ["off", "on"])
async def test_the_child_of_a_persons_own_agent_has_its_call_listed_when_it_starts(
    agents_dir, setting, tmp_path, preview: str
) -> None:
    setting(preview)
    handle, frames = await _own_agent_chat(agents_dir, tmp_path)
    # Kiro Crew mounted nothing for it on either value of the preview.
    assert _is_engine_chat(handle) is False

    sent = await _card_frames(handle, frames)
    assert _stream(sent) == _LISTED
    [tool] = [payload for kind, payload in sent if kind == "subagent_tool"]
    assert tool == {
        "id": f"native:{_SUBTASK}",
        "slot": tool["slot"],
        "tool": _TITLE,
        "tool_call_id": _CALL,
        "tool_count": 1,
    }
    # The card stays a plain native card: no mark, and the dispatch's title as its task.
    assert not _marked(sent)
    assert sent[0][1]["task"] == "Sub-agent: own-model"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tools",
    [
        ["fs_read", "subagent"],
        ["fs_read", "invoke_sub_agent"],
        ["*"],
        ["fs_read", "@builtin"],
        ["fs_read", "subagent/own-model"],
    ],
    ids=["subagent", "invoke_sub_agent", "star", "builtin-tag", "per-agent"],
)
async def test_every_way_an_agent_file_mounts_the_tool_lists_the_call(
    agents_dir, setting, tmp_path, tools: list[str]
) -> None:
    setting("off")
    handle, frames = await _own_agent_chat(agents_dir, tmp_path, tools=tools)
    assert _is_engine_chat(handle) is False

    assert _stream(await _card_frames(handle, frames)) == _LISTED


@pytest.mark.asyncio
async def test_a_finished_calls_output_stays_off_a_card_that_is_no_engine_card(
    agents_dir, setting, tmp_path
) -> None:
    """Only an engine card takes a call's output: this card's text is the child's own."""
    setting("off")
    handle, frames = await _own_agent_chat(agents_dir, tmp_path)

    sent = await _card_frames(handle, frames)
    # The call has four frames, the last one finished and carrying its output.
    assert [kind for kind, _payload in sent].count("subagent_tool") == 1
    text = "".join(payload["text"] for kind, payload in sent if kind == "subagent_chunk")
    assert text == _ANSWER
    assert "Exit Code" not in text
    assert sent[-1][1]["result"] == _ANSWER


@pytest.mark.asyncio
async def test_a_page_that_reconnects_mid_run_is_sent_the_call_and_the_count(
    agents_dir, setting, tmp_path
) -> None:
    """The snapshot a reconnect replays carries what the live frame did."""
    setting("off")
    handle, frames = await _own_agent_chat(agents_dir, tmp_path)
    started = next(i for i, params in enumerate(frames) if _is_first_childs_call(params))
    seen: list[Any] = []

    await _card_frames(handle, frames, look_after=started, seen=seen)
    [running] = [snap for snap in seen if snap["id"] == f"native:{_SUBTASK}"]
    assert running["done"] is False
    assert running["last_tool"] == _TITLE
    assert running.get("frame_extras") == {"tool_count": 1, "last_tool_call_id": _CALL}


@pytest.mark.asyncio
async def test_text_the_child_writes_before_its_call_keeps_its_place(
    agents_dir, setting, tmp_path
) -> None:
    setting("off")
    handle, frames = await _own_agent_chat(agents_dir, tmp_path)
    texts = [
        i
        for i, params in enumerate(frames)
        if params["update"].get("sessionUpdate") == "agent_message_chunk"
        and _kiro(params).get("agentSubtaskId") == _SUBTASK
    ]
    started = next(i for i, params in enumerate(frames) if _is_first_childs_call(params))
    early = [frames[i] for i in texts[:3]]
    rest = [params for i, params in enumerate(frames) if i not in texts[:3]]
    reordered = [*rest[:started], *early, *rest[started:]]

    stream = _stream(await _card_frames(handle, reordered))
    assert [entry.split(":")[0] for entry in stream] == ["spawn", "text", "tool", "text", "done"]
    assert stream[2] == f"tool: {_TITLE}"
    assert stream[1].removeprefix("text: ") + stream[3].removeprefix("text: ") == _ANSWER


@pytest.mark.asyncio
async def test_a_child_another_child_started_has_its_call_listed_too(
    agents_dir, setting, tmp_path
) -> None:
    """The nested recording: the session's agent starts ``star``, ``star`` starts ``b``
    and ``b`` runs one command. It holds no later frame, so the turn's end closes the card."""
    setting("off")
    steps = {
        row["label"]: row
        for row in map(
            json.loads,
            (_FIXTURES / "nested-dispatch-chain.jsonl").read_text(encoding="utf-8").splitlines(),
        )
        if "label" in row
    }
    order = (
        "the session's agent starting star",
        "star starting b",
        "b, started by star, running a command",
    )
    sid = steps[order[-1]]["request"]["sessionId"]
    frames = [{"sessionId": sid, "update": steps[label]["tool_call"]} for label in order]
    _write(agents_dir, _own("boss", tools=_OWN_TOOLS, toolsSettings=_OWN_SETTINGS))
    _write(agents_dir, _own("own-model"))
    handle = _handle(await _batch("boss"), tmp_path, agent="boss", sid=sid)

    sent = await _card_frames(handle, frames, subtask="9a5b2718-26c0-4f0e-b75b-d33b44a21f86")
    assert _stream(sent) == ["spawn", "tool: Create the r8.txt file", "done"]


# ── the other chats that can hold a KAS child ─────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("preview", ["off", "on"])
async def test_the_child_of_an_agent_a_tool_installed_has_its_call_listed(
    agents_dir, setting, tmp_path, preview: str
) -> None:
    """An installed agent's file carries a ``permissions`` block beside its kiro-cli keys."""
    setting(preview)
    held = {"permissions": {"rules": []}}
    _write(agents_dir, _own("packaged", tools=_OWN_TOOLS, toolsSettings=_OWN_SETTINGS, **held))
    _write(agents_dir, _own("own-model", **held))
    sid, frames = _recorded("own-model")
    handle = _handle(await _batch("packaged"), tmp_path, agent="packaged", sid=sid)
    assert _is_engine_chat(handle) is False

    sent = await _card_frames(handle, frames)
    assert _stream(sent) == _LISTED
    assert not _marked(sent)


def _saved_choices(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, agent: str) -> None:
    """Give *agent* saved capability choices, which make it an agent Kiro Crew manages."""
    state_path = tmp_path / "agent_state.json"
    monkeypatch.setattr(agent_state, "_state_path", lambda: state_path)
    record = {
        "schema_version": 1,
        "parent": {
            "name": "parent",
            "source": "user",
            "path": str(tmp_path / "parent.json"),
            "scope": "global",
            "project": "",
        },
        "accepted": {section: {} for section in agent_state.CAPABILITY_SECTIONS},
        "overrides": {section: {} for section in agent_state.CAPABILITY_SECTIONS},
        "status": "saved",
    }
    state_path.write_text(json.dumps({agent: {"capabilities": record}}), encoding="utf-8")


def _owned_by_an_app(monkeypatch: pytest.MonkeyPatch, agent: str) -> None:
    """Make *agent* an installed app's registered agent."""
    monkeypatch.setattr(
        "kiro_crew.apps.manager.owning_app_for_agent",
        lambda name: object() if name == agent else None,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("managed_by", ["saved-choices", "an-app"])
@pytest.mark.parametrize("preview", ["off", "on"])
async def test_the_child_of_a_persons_agent_that_is_not_custom_has_its_call_listed(
    agents_dir, setting, tmp_path, monkeypatch: pytest.MonkeyPatch, managed_by: str, preview: str
) -> None:
    """An agent with saved capability choices, or one an app registered, is not a
    custom agent. Its file still mounts the engine's tool, and no helper is mounted."""
    from kiro_crew.acp.default_crew_servers import is_custom_agent

    setting(preview)
    spec = _own("boss", tools=_OWN_TOOLS, toolsSettings=_OWN_SETTINGS)
    _write(agents_dir, spec)
    _write(agents_dir, _own("own-model"))
    if managed_by == "saved-choices":
        _saved_choices(tmp_path, monkeypatch, "boss")
    else:
        _owned_by_an_app(monkeypatch, "boss")
    assert is_custom_agent("boss", spec) is False
    sid, frames = _recorded("own-model")
    handle = _handle(await _batch("boss"), tmp_path, agent="boss", sid=sid)
    assert _is_engine_chat(handle) is False

    sent = await _card_frames(handle, frames)
    assert _stream(sent) == _LISTED
    assert not _marked(sent)


@pytest.mark.asyncio
@pytest.mark.parametrize("preview", ["off", "unset"])
async def test_a_dispatch_in_the_default_agents_chat_with_the_preview_off_is_listed(
    agents_dir, setting, tmp_path, preview: str
) -> None:
    """The shipped default agent mounts no engine sub-agent tool while the preview is
    off, so the engine starts no child there and no such card is drawn. The rule reads
    the dispatch the engine reported, not the chat: fed the recording, the card lists
    the call."""
    from kiro_crew.acp.kas_subagent_targets import mounts_subagent_tool

    _write(agents_dir, _default_spec())
    setting(preview)
    sid, frames = _recorded()
    batch = await _batch()
    assert not mounts_subagent_tool(next(a for a in batch if a["id"] == "kirocrew"))
    handle = _handle(batch, tmp_path, sid=sid)
    assert _is_engine_chat(handle) is False

    sent = await _card_frames(handle, frames)
    assert _stream(sent) == _LISTED
    assert not _marked(sent)


@pytest.mark.asyncio
async def test_an_engine_childs_card_is_sent_what_it_was(agents_dir, setting, tmp_path) -> None:
    """The default agent with the preview on: the helper is mounted, the card is an
    engine card, and it takes the call, the call's output and the child's text."""
    _write(agents_dir, _default_spec())
    setting("on")
    sid, frames = _recorded()
    handle = _handle(await _batch(), tmp_path, sid=sid)
    assert _is_engine_chat(handle) is True

    sent = await _card_frames(handle, frames)
    assert _stream(sent) == _ENGINE
    assert _marked(sent)
    assert sent[0][1]["task"] == "Run the shell command `echo one` and report its output."


_STAGE = "stage-1"


def _stage_frames(sid: str) -> list[dict[str, Any]]:
    """One pipeline stage that makes one call and writes one line, then completes."""

    def pipeline(update: str, status: str) -> dict[str, Any]:
        stage = {"name": "research", "role": "researcher", "status": status, "dependsOn": []}
        return {
            "sessionUpdate": update,
            "toolCallId": "pipeline-call",
            "title": "Pipeline",
            "_meta": {
                "kiro": {
                    "pipeline": {"groupId": "g1", "stages": [{**stage, "agentSubtaskId": _STAGE}]}
                }
            },
        }

    of_stage = {"_meta": {"kiro": {"agentSubtaskId": _STAGE}}}
    updates = [
        pipeline("tool_call", "in_progress"),
        {
            "sessionUpdate": "tool_call",
            "toolCallId": "stage-call",
            "title": "read_file src/main.py",
            "status": "in_progress",
            **of_stage,
        },
        {
            "sessionUpdate": "agent_message_chunk",
            "content": {"type": "text", "text": "Found it."},
            **of_stage,
        },
        pipeline("tool_call_update", "completed"),
    ]
    return [{"sessionId": sid, "update": update} for update in updates]


@pytest.mark.asyncio
async def test_a_pipeline_stages_card_outside_an_engine_turn_lists_no_call(
    agents_dir, setting, tmp_path
) -> None:
    """A stage's roster row names no dispatch, so its card is left as it is."""
    setting("off")
    handle, _recording = await _own_agent_chat(agents_dir, tmp_path)

    sent = await _card_frames(handle, _stage_frames(handle._session_id), subtask=_STAGE)
    assert _stream(sent) == ["spawn", "text: Found it.", "done"]


@pytest.mark.asyncio
async def test_a_pipeline_stages_card_in_an_engine_turn_lists_its_call(
    agents_dir, setting, tmp_path
) -> None:
    """In a chat that mounted the helper every card of the turn is an engine card."""
    _write(agents_dir, _default_spec())
    setting("on")
    handle = _handle(await _batch(), tmp_path, sid="sess-stage")
    assert _is_engine_chat(handle) is True

    sent = await _card_frames(handle, _stage_frames("sess-stage"), subtask=_STAGE)
    assert _stream(sent) == ["spawn", "tool: read_file src/main.py", "text: Found it.", "done"]
