"""An automation notice never attaches a picture its text names.

A Bot's chat and a Bot's worker session never replay a ``notice`` row to the model,
so the runtime queues an ``[Automation notice]`` for the session's next turn: a loop
directive that was refused or failed, and the applied outcome of a stop. The notice
is the runtime's wording around the directive's own arguments, so its turn goes out
as injected context and a picture the text names stays a path. The person's own
words still attach their picture, and so does a queued notice the person rewrites,
since the edited text is theirs.

The tests drive the real producer and the real queue drain into the real
``_run_chat``, with a client faked at ``stream`` and ``stream_command`` and a real
``ContextBuilder``, and run the real prompt builder over the prompt the turn sent.
"""

from __future__ import annotations

import asyncio
import base64
import pathlib
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from chat_runner_coverage_helpers import _quiet_sel, _runner_state, _set_stream, _slot

from kiro_crew.acp.prompt_blocks import build_prompt_blocks
from kiro_crew.autonudge import AutoNudgeService
from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard import session_directive_apply as sda
from kiro_crew.dashboard.chat_turn import queue_drain
from kiro_crew.members import forget_crewmate_worker_session, note_crewmate_worker_session
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

# Smallest valid 1x1 PNG.
_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)
WORKER_SLOT = "chat-worker-1"


@pytest.fixture
def worker_session():
    """A Bot's worker session: the runtime queues its notices for its next turn."""
    note_crewmate_worker_session(WORKER_SLOT, "mem-builder")
    yield WORKER_SLOT
    forget_crewmate_worker_session(WORKER_SLOT)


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


def _chat(tmp_path: pathlib.Path, key: str = WORKER_SLOT) -> tuple[Any, Any, Any]:
    """A dashboard state, its faked client and an idle chat, ready for a real turn."""
    state, client = _runner_state(tmp_path, context_builder=_context_builder(tmp_path))
    state.broadcast_ws = MagicMock()
    state.notify = MagicMock()
    state.push_slots_update = MagicMock()
    slot = _slot(key)
    # An empty reply would otherwise be retried as a turn of its own.
    slot._empty_response_retries = 2
    _set_stream(client, [])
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


async def _drain(state: Any, slot: Any) -> None:
    assert await queue_drain._start_next_queued_turn(state, slot) is True
    await asyncio.wait_for(slot.task, FALLBACK_TIMEOUT_SECS)


def _queued_notice(slot: Any) -> dict:
    [entry] = slot._queue
    assert entry["content"].startswith("[Automation notice] ")
    return entry


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.asyncio
async def test_a_stop_outcome_names_its_picture_as_a_path(tmp_path, worker_session):
    """The applied outcome quotes the reason the agent gave its stop."""
    shot = _picture(tmp_path)
    state, client, slot = _chat(tmp_path)
    service = AutoNudgeService(base_dir=tmp_path / "nudges")
    await service.add(slot_key=worker_session, message="Watch it.", idle_secs=300)

    try:
        with (
            _quiet_sel(),
            patch("kiro_crew.autonudge.get_instance", return_value=service),
            patch.object(sda, "_audit", MagicMock()),
            patch.object(chat_runner, "_start_next_queued_turn", new=AsyncMock(return_value=True)),
        ):
            await sda.apply_session_directive(
                state,
                slot,
                f"dashboard:{worker_session}",
                "monitor_stop",
                {"reason": f"done, the diff is drawn in {shot.as_posix()}"},
            )
            notice = _queued_notice(slot)
            assert sda.STOP_OUTCOME_NOTICE_PREFIX in notice["content"]
            assert shot.as_posix() in notice["content"]
            await _drain(state, slot)
    finally:
        service.stop()

    [prompt] = _sent(client)
    _sent_as_text(prompt, shot)


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.asyncio
async def test_a_refused_directive_names_its_picture_as_a_path(tmp_path, worker_session):
    """The refusal quotes the directive's own argument, as an authorizer's reason can."""
    shot = _picture(tmp_path)
    state, client, slot = _chat(tmp_path)

    async def _refuse(_state: Any, _session_key: str, args: dict, **_kwargs: Any) -> str:
        raise sda._DirectiveDenied(f"this binding cannot watch {args['message']}")

    with (
        _quiet_sel(),
        patch.object(sda, "_monitor_start", new=_refuse),
        patch.object(sda, "_audit", MagicMock()),
        patch.object(chat_runner, "_start_next_queued_turn", new=AsyncMock(return_value=True)),
    ):
        await sda.apply_session_directive(
            state,
            slot,
            f"dashboard:{worker_session}",
            "monitor_start",
            {"message": f"compare {shot.as_posix()}", "idle_secs": 600},
            producer_is_user_facing=True,
        )
        notice = _queued_notice(slot)
        assert sda.ARM_REFUSAL_NOTICE_PREFIX in notice["content"]
        assert shot.as_posix() in notice["content"]
        await _drain(state, slot)

    [prompt] = _sent(client)
    _sent_as_text(prompt, shot)


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.asyncio
async def test_the_persons_own_picture_still_attaches(tmp_path, worker_session):
    """Control: the person's own queued words in the same session attach their picture."""
    shot = _picture(tmp_path)
    state, client, slot = _chat(tmp_path)

    with (
        _quiet_sel(),
        patch.object(chat_runner, "_start_next_queued_turn", new=AsyncMock(return_value=True)),
    ):
        slot.queue_append(f"look at {shot.as_posix()}", directive_user_origin=True)
        await _drain(state, slot)

    [prompt] = _sent(client)
    assert _blocks(prompt) == ["text", "image"]


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.asyncio
async def test_a_queued_notice_the_person_rewrites_is_theirs(tmp_path, worker_session):
    """Control: edited, the notice's text is the person's own, so its picture attaches."""
    shot = _picture(tmp_path)
    state, client, slot = _chat(tmp_path)
    service = AutoNudgeService(base_dir=tmp_path / "nudges")
    await service.add(slot_key=worker_session, message="Watch it.", idle_secs=300)

    try:
        with (
            _quiet_sel(),
            patch("kiro_crew.autonudge.get_instance", return_value=service),
            patch.object(sda, "_audit", MagicMock()),
            patch.object(chat_runner, "_start_next_queued_turn", new=AsyncMock(return_value=True)),
        ):
            await sda.apply_session_directive(
                state,
                slot,
                f"dashboard:{worker_session}",
                "monitor_stop",
                {"reason": "done"},
            )
            notice = _queued_notice(slot)
            assert (notice.get("meta") or {}).get("textInjected") is True
            edited = f"look at {shot.as_posix()}"
            assert slot.queue_edit_by_id(notice["id"], edited, directive_user_origin=True) is True
            await _drain(state, slot)
    finally:
        service.stop()

    [prompt] = _sent(client)
    assert _blocks(prompt) == ["text", "image"]
