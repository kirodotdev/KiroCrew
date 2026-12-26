"""A prompt the gateway writes into a chat never attaches a picture its text names.

A heartbeat task delivered with ``deliver:prompt:dashboard:<slot>`` and the
follow-up after a chat-launched workflow finishes are the gateway's words: its own
label over a task's result, or its wording around a workflow's name. The prompt
builder upgrades a readable picture path into an image block only inside the
person's own text (:mod:`kiro_crew.prompt_segments`), so each such turn goes out as
injected context and the picture stays a path in the text: started at once or
queued, kept across a restart, and on the retry of a turn that stalled. A person
who edits the queued text makes it theirs, and their picture attaches again; a
send cannot set the mark itself. Such a turn sends no picture of its own, so a
backend that rejects an image the session kept from earlier still gets the
recovery that restarts the session without it, unless the harness ran the text as
a command, which goes out the way its harness chooses.

The turn tests drive the real producer or the real ``_run_chat`` with a client
faked at ``stream`` and ``stream_command``, and run the real prompt builder over the
text the turn sent.
"""

from __future__ import annotations

import asyncio
import base64
import json
import pathlib
import types
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from chat_runner_coverage_helpers import _async_iter
from chat_runner_coverage_helpers import _complete as _chat_complete
from chat_runner_coverage_helpers import _quiet_sel, _runner_state, _set_stream, _slot

from kiro_crew.acp.prompt_blocks import build_prompt_blocks
from kiro_crew.acp.types import STOP_REASON_TOOL_STALL
from kiro_crew.agent_sdk.capabilities import capabilities_for

# The handlers and the gateway load before any test patches a runner seam: each binds
# those seams by name when it loads, and a load inside a patch would keep the stand-in
# after the patch ends.
from kiro_crew.dashboard import chat_handlers, chat_runner
from kiro_crew.dashboard.chat_turn import queue_drain
from kiro_crew.slack.gateway import GatewayOrchestrator
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

# Smallest valid 1x1 PNG.
_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)
#: What the session handle writes when a built-in's silence timer runs out.
_SILENCE = (
    "verdict=unknown; idle_secs=301; processes_terminated=0; "
    "silence_timer=builtin: no frame for this call in 301s (bound 300s)"
)
#: The queue entry's and row's meta key, spelled out: the durable queue file keeps it
#: across a restart.
_MARK = "textInjected"


def _picture(tmp_path: pathlib.Path) -> pathlib.Path:
    path = tmp_path / "shots" / "shot.png"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_PNG)
    return path


def _context_builder(tmp_path: pathlib.Path) -> Any:
    from kiro_crew.context import ContextBuilder
    from kiro_crew.learn import LessonStore
    from kiro_crew.memory import MemoryStore
    from kiro_crew.skills import SkillsLoader

    return ContextBuilder(
        memory=MemoryStore(workspace=tmp_path / "ws"),
        skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
        lessons=LessonStore(base_dir=tmp_path / "lessons"),
    )


def _chat(tmp_path: pathlib.Path, events: list | None = None) -> tuple[Any, Any, Any]:
    """A dashboard state, its faked client and an idle chat, ready for a real turn."""
    state, client = _runner_state(tmp_path, context_builder=_context_builder(tmp_path))
    state.broadcast_ws = MagicMock()
    state.notify = MagicMock()
    state.push_slots_update = MagicMock()
    slot = _slot("chat-0")
    # An empty reply would otherwise be retried as a turn of its own.
    slot._empty_response_retries = 2
    _set_stream(client, events or [])
    return state, client, slot


def _sent(client: Any) -> list[str]:
    return [call.args[0] for call in client.stream.call_args_list]


def _blocks(prompt: str) -> list[str]:
    return [block["type"] for block in build_prompt_blocks(prompt)]


def _sent_as_text(prompt: str, shot: pathlib.Path) -> None:
    """*prompt* goes out as one text block that still names *shot* as written."""
    blocks = build_prompt_blocks(prompt)
    assert [b["type"] for b in blocks] == ["text"]
    assert shot.as_posix() in blocks[0]["text"]


async def _deliver_heartbeat(state: Any, slot: Any, result: str) -> None:
    """The heartbeat's ``prompt:dashboard:<slot>`` delivery, through the real egress."""
    orch = GatewayOrchestrator.__new__(GatewayOrchestrator)
    orch.dashboard_state = state
    orch.slack = None
    orch._owner_id = None
    with patch.object(state, "resolve_slot", return_value=slot):
        await orch._deliver_result("Heartbeat", "CR check", result, "prompt:dashboard:chat-0")


async def _drain(state: Any, slot: Any) -> None:
    assert await queue_drain._start_next_queued_turn(state, slot) is True
    await asyncio.wait_for(slot.task, FALLBACK_TIMEOUT_SECS)


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.parametrize("busy", [False, True], ids=["started", "queued"])
@pytest.mark.asyncio
async def test_a_heartbeat_prompt_names_its_picture_as_a_path(tmp_path, busy):
    shot = _picture(tmp_path)
    state, client, slot = _chat(tmp_path)
    slot._turn_admission_reserved = busy

    with (
        _quiet_sel(),
        patch.object(chat_runner, "_start_next_queued_turn", new=AsyncMock(return_value=True)),
    ):
        await _deliver_heartbeat(state, slot, f"The diff is drawn in {shot.as_posix()} now.")
        if busy:
            slot._turn_admission_reserved = False
            await _drain(state, slot)
        else:
            await asyncio.wait_for(slot.task, FALLBACK_TIMEOUT_SECS)

    [prompt] = _sent(client)
    _sent_as_text(prompt, shot)


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.parametrize("busy", [False, True], ids=["started", "queued"])
@pytest.mark.asyncio
async def test_a_workflow_follow_up_names_its_picture_as_a_path(tmp_path, monkeypatch, busy):
    """The follow-up quotes the run's name in inline code, which a name holding a
    backtick leaves: the gateway's wording does not make what it quotes literal."""
    from kiro_crew.dashboard import server

    shot = _picture(tmp_path)
    state, client, slot = _chat(tmp_path)
    slot._turn_admission_reserved = busy
    created: dict[str, Any] = {}

    async def _create(**kwargs: Any) -> Any:
        created.update(kwargs)
        return types.SimpleNamespace(
            timeout_secs=kwargs["timeout_secs"],  # flake-ok: the fake's own field; nothing waits
            registry=MagicMock(),
        )

    async def _inject(_state: Any, _run_id: str, snapshot: dict, *, on_injected: Any) -> None:
        on_injected(slot, snapshot)

    monkeypatch.setattr("kiro_crew.workflows.service.WorkflowService.create", _create)
    monkeypatch.setattr("kiro_crew.dashboard.workflow_inject.inject_bound_workflow_result", _inject)
    loader = MagicMock()
    loader.load.side_effect = OSError("config unreadable")
    monkeypatch.setattr(server, "KiroCrewConfig", loader)
    state.workflow_startup_stopping = False
    state.task_runner = None

    with (
        _quiet_sel(),
        patch.object(chat_runner, "_start_next_queued_turn", new=AsyncMock(return_value=True)),
    ):
        await server._initialize_workflow_service(state)
        created["on_done"]("run-1", {"name": f"crop` {shot.as_posix()} `x", "status": "done"})
        await async_wait_until(
            lambda: slot._queue if busy else slot.task is not None,
            describe=lambda: f"queue: {slot._queue!r}; task: {slot.task!r}",
        )
        if busy:
            slot._turn_admission_reserved = False
            await _drain(state, slot)
        else:
            await asyncio.wait_for(slot.task, FALLBACK_TIMEOUT_SECS)

    [prompt] = _sent(client)
    assert prompt.count("[Workflow `crop`") == 1
    _sent_as_text(prompt, shot)


def _drained_user_row_marked(slot: Any) -> bool:
    """Whether the one user row the drain wrote carries the injected mark."""
    [row] = [m for m in slot.messages if m.get("role") == "user"]
    return (row.get("meta") or {}).get(_MARK) is True


def _restart(slot: Any) -> dict:
    """The slot's queue written and read back as a restart does; the card is sent."""
    from kiro_crew.dashboard.slot_queue_repository import (
        RESTORED_SEND_CHOSEN_KEY,
        sanitize_restored_queue,
    )

    on_disk = json.loads(json.dumps(slot.durable_queue_entries()))
    slot._queue[:] = sanitize_restored_queue(on_disk)
    [restored] = slot._queue
    assert restored["kind"] == "", "a restart keeps no kind"
    # The person pressing Send on the restored card (``chat_api.turn_stop``).
    restored[RESTORED_SEND_CHOSEN_KEY] = True
    return restored


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.asyncio
async def test_a_heartbeat_prompt_kept_across_a_restart_names_its_picture_as_a_path(tmp_path):
    shot = _picture(tmp_path)
    state, client, slot = _chat(tmp_path)
    slot._turn_admission_reserved = True

    with (
        _quiet_sel(),
        patch.object(chat_runner, "_start_next_queued_turn", new=AsyncMock(return_value=True)),
    ):
        await _deliver_heartbeat(state, slot, f"The diff is drawn in {shot.as_posix()} now.")
        _restart(slot)
        slot._turn_admission_reserved = False
        await _drain(state, slot)

    [prompt] = _sent(client)
    _sent_as_text(prompt, shot)
    # Kept without its kind, it drains as a user row, which keeps the mark for a regenerate.
    assert _drained_user_row_marked(slot) is True


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.asyncio
async def test_a_kept_heartbeat_prompt_the_person_rewrites_is_theirs(tmp_path):
    """Edited, the text is the person's own, so a picture it names attaches."""
    shot = _picture(tmp_path)
    state, client, slot = _chat(tmp_path)
    slot._turn_admission_reserved = True

    with (
        _quiet_sel(),
        patch.object(chat_runner, "_start_next_queued_turn", new=AsyncMock(return_value=True)),
    ):
        await _deliver_heartbeat(state, slot, "Two CRs have new comments.")
        restored = _restart(slot)
        edited = f"look at {shot.as_posix()}"
        assert slot.queue_edit_by_id(restored["id"], edited, directive_user_origin=True) is True
        slot._turn_admission_reserved = False
        await _drain(state, slot)

    [prompt] = _sent(client)
    assert _blocks(prompt) == ["text", "image"]
    assert _drained_user_row_marked(slot) is False


@pytest.mark.usefixtures("close_skills_loaders", "close_subagent_managers")
@pytest.mark.asyncio
async def test_the_retry_of_a_heartbeat_turn_names_its_picture_as_a_path(tmp_path):
    """The heartbeat's turn ends on a stalled call; its recovery is a second turn of
    the gateway's prompt, so its queue entry carries the mark and it goes out as
    injected context too."""
    shot = _picture(tmp_path)
    stall = _chat_complete(
        STOP_REASON_TOOL_STALL, title=f"Running: identify {shot.as_posix()}", text=_SILENCE
    )
    state, client, slot = _chat(tmp_path, [stall])

    with (
        _quiet_sel(),
        patch.object(chat_runner, "_start_next_queued_turn", new=AsyncMock(return_value=True)),
    ):
        await _deliver_heartbeat(state, slot, "Two CRs have new comments.")
        await asyncio.wait_for(slot.task, FALLBACK_TIMEOUT_SECS)
        assert slot._tool_stall_retries == 1
        [recovery] = slot._queue
        assert (recovery.get("meta") or {}).get(_MARK) is True
        await _drain(state, slot)

    prompts = _sent(client)
    assert len(prompts) == 2
    _sent_as_text(prompts[1], shot)


def _stream_turns(client: Any, *turns: Any) -> None:
    """Script the turn's sends, prompts and commands alike, turn by turn; a turn
    given an exception raises it."""
    calls = {"n": 0}

    async def _raising(exc: BaseException) -> Any:
        raise exc
        yield  # pragma: no cover

    def _stream(*_args: Any, **_kwargs: Any) -> Any:
        calls["n"] += 1
        turn = turns[min(calls["n"], len(turns)) - 1]
        if isinstance(turn, BaseException):
            return _raising(turn)
        return _async_iter(turn)

    client.stream = MagicMock(side_effect=_stream)
    client.stream_command = MagicMock(side_effect=_stream)


def test_a_send_cannot_mark_its_own_text_injected() -> None:
    """The mark is the gateway's record that a row's text is not the person's."""
    assert _MARK in chat_handlers.RESERVED_ROW_META_KEYS


@pytest.mark.usefixtures("close_skills_loaders", "close_subagent_managers")
@pytest.mark.parametrize(
    ("gateway_prompt", "command", "names_picture", "restarts"),
    [
        (True, False, True, True),
        (True, True, True, False),
        (False, False, True, False),
        (False, False, False, True),
    ],
    ids=[
        "gateway-prompt-naming-a-picture",
        "gateway-prompt-run-as-a-command",
        "persons-picture",
        "persons-words-without-a-picture",
    ],
)
@pytest.mark.asyncio
async def test_a_retained_image_the_backend_rejects_restarts_a_gateway_prompt_turn(
    tmp_path, gateway_prompt, command, names_picture, restarts
):
    """The backend rejects an image the session kept from an earlier turn. A gateway
    prompt sent no picture of its own, so a path its text names does not stop the
    recovery that restarts the session without its images and replays the turn. The
    person's own picture may be the one rejected, so that turn ends on the error, and
    so does a command, whose text went out the way its harness chose."""
    from kiro_crew.acp.client import AcpError

    shot = _picture(tmp_path)
    state, client, slot = _chat(tmp_path)
    rejected = AcpError("The model could not process an image", transient=False)
    rejected.structural_terminal = True
    rejected.image_format_unsupported = True
    _stream_turns(client, rejected, [_chat_complete()])
    text = f"The diff is drawn in {shot.as_posix()} now." if names_picture else "Any news?"
    run_kwargs = {"_synthetic_payload": True, "_text_injected": True} if gateway_prompt else {}
    cfg = await asyncio.to_thread(chat_runner.KiroCrewConfig.load)
    if command:
        # A harness that runs its own command set gets any leading /word as a command.
        text = f"/standup\n\n{text}"
        cfg.agent.acp_backend = "claude"
        client.capabilities = capabilities_for("claude")
        # A mock's auto-generated batch attribute would read as a stale re-projection.
        client.kas_auto_approved_capabilities = frozenset()

    with (
        _quiet_sel(),
        patch.object(chat_runner.KiroCrewConfig, "load", return_value=cfg),
        patch.object(chat_runner, "_start_next_queued_turn", new=AsyncMock(return_value=True)),
        patch.object(chat_runner, "_recovery_delay", new=AsyncMock()),
    ):
        await chat_runner._run_chat(state, slot, text, **run_kwargs)
        if restarts:
            await _drain(state, slot)

    commands = [call.args[0] for call in client.stream_command.call_args_list]
    # The command case reaches the harness as a command, every other case as a prompt.
    assert (len(commands) > 0) is command, (commands, _sent(client))
    prompts = _sent(client) + commands
    if restarts:
        state.sessions.discard_conversation.assert_awaited_once()
        assert len(prompts) == 2
        if names_picture:
            _sent_as_text(prompts[1], shot)
    else:
        state.sessions.discard_conversation.assert_not_awaited()
        assert len(prompts) == 1
