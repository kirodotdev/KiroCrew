"""Automation wake text in a chat never attaches a picture it names.

A loop's wake in a dashboard chat (an auto-nudge cycle, a monitor wake, a
work-ledger wake) is automation wake text: the loop's message under the gateway's
header and wake lines, and the work ledger's news. It is context, not the owner's
words, and the prompt builder upgrades a readable picture path into an image block
only inside the person's own text (:mod:`kiro_crew.prompt_segments`). So the wake's
turn goes out as injected context and the picture stays a path in the text: started
at once on an idle chat, and from the queue when a work-ledger wake steered into a
running turn is not taken before that turn ends, also after a restart keeps the
queued wake. The person's own words still attach their picture.

The tests drive the real fire, steer, requeue and queue drain into the real
``_run_chat``, with a client faked at ``stream`` and a real ``ContextBuilder``, and
run the real prompt builder over the text the turn sent.
"""

from __future__ import annotations

import asyncio
import base64
import json
import pathlib
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from chat_runner_coverage_helpers import _quiet_sel, _runner_state, _set_stream

from kiro_crew import probes
from kiro_crew.acp.prompt_blocks import build_prompt_blocks
from kiro_crew.autonudge import NudgeLoop
from kiro_crew.config.loader import KiroCrewConfig

# The runner and the gateway load before any test patches a runner seam: each binds
# those seams by name when it loads, and a load inside a patch would keep the stand-in
# after the patch ends.
from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard.chat_delivery import STEER_STEERED, steer_into_running_turn
from kiro_crew.dashboard.chat_turn import queue_drain
from kiro_crew.monitoring.models import MonitorState
from kiro_crew.slack import gateway as gw
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

# Smallest valid 1x1 PNG.
_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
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


def _chat(tmp_path: pathlib.Path) -> tuple[Any, Any, Any]:
    """A dashboard state, its faked client and an idle chat it holds, ready for a turn."""
    state, client = _runner_state(tmp_path, context_builder=_context_builder(tmp_path))
    # Synchronous on the real client: an AsyncMock's would leave unawaited coroutines.
    client.set_mcp_report_changed_hook = MagicMock()
    client.set_mcp_consent_hook = MagicMock()
    client.note_user_message = MagicMock()
    state.notify = MagicMock()
    slot = state.get_or_create_slot("chat-0")
    # Titled, so the end-of-turn cycle starts no titling call of its own.
    slot._titled = True
    # An empty reply would otherwise be retried as a turn of its own.
    slot._empty_response_retries = 2
    _set_stream(client, [])
    return state, client, slot


def _gateway(state: Any, *, briefs: str = "") -> gw.GatewayOrchestrator:
    """The gateway whose loops fire into *state*'s chats; *briefs* is the ledger's news."""
    cfg = KiroCrewConfig()
    with patch.object(cfg, "load_credentials", return_value={"KIROCREW_OWNER_ID": "U_OWNER"}):
        orch = gw.GatewayOrchestrator(cfg, no_dashboard=True, no_crons=True, no_open=True)
    orch.dashboard_state = state
    service = MagicMock()
    service.remove = AsyncMock()
    service.update = AsyncMock()
    service.pending_wake_briefs = MagicMock(return_value=briefs)
    service.monitor_dispatch_is_authorized = AsyncMock(return_value=True)
    service.record_monitor_turn_completion = AsyncMock()
    orch.autonudge_svc = service
    orch._session_tasks = {}
    return orch


def _loop(slot_key: str, message: str) -> NudgeLoop:
    return NudgeLoop(id="loop-1", slot_key=slot_key, message=message, idle_secs=300, cycle_count=3)


def _monitor_loop(slot_key: str) -> NudgeLoop:
    loop = _loop(slot_key, "check the PR")
    loop.monitor = MonitorState(
        kind="github_pull_request",
        target="owner/repo#123",
        objective="review_ready",
        created_ts=1_000.0,
        last_wake_fingerprint="failure-a",
        wake_in_flight=True,
    )
    return loop


def _work_ledger_loop(slot_key: str) -> NudgeLoop:
    loop = _loop(slot_key, "patrol the goal")
    loop.gate = True
    loop.monitor = MonitorState(
        kind=probes.WORK_LEDGER, target="goal-1", objective="goal_done", created_ts=1_000.0
    )
    return loop


def _sent(client: Any) -> list[str]:
    return [call.args[0] for call in client.stream.call_args_list]


def _blocks(prompt: str) -> list[str]:
    return [block["type"] for block in build_prompt_blocks(prompt)]


def _sent_as_text(prompt: str, shot: pathlib.Path) -> None:
    """*prompt* goes out as one text block that still names *shot* as written."""
    blocks = build_prompt_blocks(prompt)
    assert [b["type"] for b in blocks] == ["text"]
    assert shot.as_posix() in blocks[0]["text"]


def _no_drain_at_turn_end() -> Any:
    """Keep the end-of-turn cycle from draining the queue; each test drains it itself."""
    return patch.object(chat_runner, "_start_next_queued_turn", new=AsyncMock(return_value=True))


def _a_turn_is_running(slot: Any) -> None:
    """A turn in flight whose session takes a steer."""
    turn = MagicMock()
    turn.done.return_value = False
    slot.task = turn
    client = MagicMock()
    client.supports_steer = True
    client.steer_needs_loss_recovery = False
    client.has_active_turn = MagicMock(return_value=True)
    client.steer = AsyncMock(return_value=True)
    slot._acp_client = client


def _the_turn_ends_without_taking_its_steer(state: Any, slot: Any) -> None:
    """The running turn ends before its session takes the steer: its teardown queues it."""
    assert slot._pending_steers, "the steer was not left for the turn to take"
    chat_runner._requeue_unconsumed_steers(state, slot)
    slot.task = None
    slot._acp_client = None


def _restart(slot: Any) -> None:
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


async def _drain(state: Any, slot: Any) -> None:
    assert await queue_drain._start_next_queued_turn(state, slot) is True
    await asyncio.wait_for(slot.task, FALLBACK_TIMEOUT_SECS)


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.parametrize("wake", ["auto-nudge", "monitor-wake"])
@pytest.mark.asyncio
async def test_a_wake_started_at_once_names_its_picture_as_a_path(tmp_path, wake):
    shot = _picture(tmp_path)
    state, client, slot = _chat(tmp_path)
    orch = _gateway(state)
    named = f"The diff is drawn in {shot.as_posix()} now."

    with _quiet_sel(), _no_drain_at_turn_end():
        if wake == "auto-nudge":
            assert await orch._fire_dashboard_nudge(_loop(slot.key, named)) is True
        else:
            fired = await orch._fire_dashboard_nudge(
                _monitor_loop(slot.key), f"[Monitor wake]\n{named}"
            )
            assert fired is gw.MonitorDispatchResult.DISPATCHED
        await asyncio.wait_for(slot.task, FALLBACK_TIMEOUT_SECS)

    [prompt] = _sent(client)
    _sent_as_text(prompt, shot)


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.parametrize("restarted", [False, True], ids=["requeued", "kept-across-a-restart"])
@pytest.mark.asyncio
async def test_a_steered_wake_the_turn_never_took_names_its_picture_as_a_path(tmp_path, restarted):
    """A work-ledger wake steered into a running turn that ends before taking it runs
    from the queue as its own turn, and that turn is the wake's too."""
    shot = _picture(tmp_path)
    state, client, slot = _chat(tmp_path)
    orch = _gateway(state, briefs=f"[work-ledger wake] item=it_1 drew {shot.as_posix()}")
    _a_turn_is_running(slot)

    with _quiet_sel(), _no_drain_at_turn_end():
        assert await orch._fire_dashboard_nudge(_work_ledger_loop(slot.key)) is True
        _the_turn_ends_without_taking_its_steer(state, slot)
        assert slot._queue[0]["meta"].get(_MARK) is True
        if restarted:
            _restart(slot)
        await _drain(state, slot)

    [prompt] = _sent(client)
    _sent_as_text(prompt, shot)


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.asyncio
async def test_the_persons_steer_the_turn_never_took_still_attaches_its_picture(tmp_path):
    shot = _picture(tmp_path)
    state, client, slot = _chat(tmp_path)
    _a_turn_is_running(slot)

    with _quiet_sel(), _no_drain_at_turn_end():
        steered = await steer_into_running_turn(
            state, slot, f"look at {shot.as_posix()}", user_origin=True, admission={}
        )
        assert steered == STEER_STEERED
        _the_turn_ends_without_taking_its_steer(state, slot)
        assert _MARK not in slot._queue[0]["meta"]
        await _drain(state, slot)

    [prompt] = _sent(client)
    assert _blocks(prompt) == ["text", "image"]


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.asyncio
async def test_the_persons_message_after_a_wake_still_attaches_its_picture(tmp_path):
    shot = _picture(tmp_path)
    state, client, slot = _chat(tmp_path)
    orch = _gateway(state)

    with _quiet_sel(), _no_drain_at_turn_end():
        assert await orch._fire_dashboard_nudge(_loop(slot.key, "Any news?")) is True
        await asyncio.wait_for(slot.task, FALLBACK_TIMEOUT_SECS)
        await chat_runner._run_chat(state, slot, f"look at {shot.as_posix()}")

    wake, person = _sent(client)
    assert _blocks(wake) == ["text"]
    assert _blocks(person) == ["text", "image"]
