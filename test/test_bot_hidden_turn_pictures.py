"""A Bot's hidden turn never attaches a picture its text names.

``mate_welcome.dispatch_hidden_turn`` starts the turns a Bot's own thread runs with
no row of its own: the first welcome, goal setup, the goal check-ins, a worker's
report, a note of what the user did with a card, the upgrade, kept and rebind
notices, the stale wake and an app's wake. Their text is the gateway's wording, the
owner's goal and the replies of the owner's workers. The prompt builder upgrades a
readable picture path into an image block only inside the person's own text
(:mod:`kiro_crew.prompt_segments`), so each such turn goes out as injected context
and the picture stays a path in the text: started at once, started when a busy
thread's turn ends, and on the retry of a turn that stalled. The person's own words
in the same thread still attach the picture they name.

The tests drive the real producer into the real ``_run_chat`` with a client faked at
``stream`` and ``stream_command``, and run the real prompt builder over the text the
turn sent.
"""

from __future__ import annotations

import asyncio
import base64
import pathlib
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from chat_runner_coverage_helpers import _complete as _chat_complete
from chat_runner_coverage_helpers import _quiet_sel, _runner_state, _set_stream
from chat_test_helpers import drain_background_tasks

from kiro_crew import members as members_mod
from kiro_crew.acp.prompt_blocks import build_prompt_blocks
from kiro_crew.acp.types import STOP_REASON_TOOL_STALL
from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig

# ``chat`` and ``chat_handlers``, which the dispatch loads on its first call, load
# before any test patches a runner seam: each binds those seams by name when it loads,
# and a load inside a patch would keep the stand-in after the patch ends.
from kiro_crew.dashboard import (  # noqa: F401
    chat,
    chat_handlers,
    chat_runner,
    mate_thread_wakes,
    mate_welcome,
)
from kiro_crew.dashboard.chat_turn import queue_drain
from kiro_crew.memory_stores import provision_member_memory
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
#: The queue entry's meta key, spelled out.
_MARK = "textInjected"
#: The Bot whose pinned thread the hidden turns run in.
_BOT = "atlas"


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


@pytest.fixture(autouse=True)
def _host_home(tmp_path, _floor_monkeypatch):
    """A Bot's turn reads global steering under the home: give it an empty one."""
    home = tmp_path / "host-home"
    home.mkdir()
    _floor_monkeypatch.setenv("HOME", str(home))
    _floor_monkeypatch.setenv("USERPROFILE", str(home))
    _floor_monkeypatch.setenv("KIRO_HOME", str(home / ".kiro"))
    _floor_monkeypatch.setattr(pathlib.Path, "home", classmethod(lambda cls: home))


def _bot_thread(
    tmp_path: pathlib.Path, *, description: str = "", events: list | None = None
) -> tuple[Any, Any, Any]:
    """A dashboard state, its faked client and the Bot's idle pinned thread."""
    cfg = KiroCrewConfig.load()
    cfg.agents[_BOT] = KiroCrewAgentConfig(kiro_agent="kirocrew", description=description)
    provision_member_memory(cfg, _BOT)
    cfg.save()
    state, client = _runner_state(tmp_path, context_builder=_context_builder(tmp_path))
    # Sync accessors the turn calls inline, which an AsyncMock would answer with coroutines.
    client.set_mcp_report_changed_hook = MagicMock()
    client.set_mcp_consent_hook = MagicMock()
    client.client.pop_pending_oauth_requests = MagicMock(return_value=[])
    state.broadcast_ws = MagicMock()
    state.notify = MagicMock()
    state.push_slots_update = MagicMock()
    slug = members_mod.member_slug(_BOT)
    key = members_mod.member_slot_key(slug)
    members_mod.write_dm_binding(slug, member=_BOT, slot_key=key)
    slot = state.get_or_create_slot(key, agent=_BOT, mode=members_mod.DM_SLOT_MODE)
    slot._titled = True
    _no_empty_reply_retry(slot)
    _set_stream(client, events or [])
    return state, client, slot


def _no_empty_reply_retry(slot: Any) -> None:
    """An empty reply would otherwise be retried as a turn of its own."""
    slot._empty_response_retries = 2


@contextmanager
def _turns() -> Iterator[None]:
    """A turn's end hands the queue to a stand-in, so a retry waits for the test."""
    with (
        _quiet_sel(),
        patch.object(chat_runner, "_start_next_queued_turn", new=AsyncMock(return_value=True)),
    ):
        yield


def _sent(client: Any) -> list[str]:
    return [call.args[0] for call in client.stream.call_args_list]


def _blocks(prompt: str) -> list[str]:
    return [block["type"] for block in build_prompt_blocks(prompt)]


def _sent_as_text(prompt: str, shot: pathlib.Path) -> None:
    """*prompt* goes out as one text block that still names *shot* as written."""
    blocks = build_prompt_blocks(prompt)
    assert [b["type"] for b in blocks] == ["text"]
    assert shot.as_posix() in blocks[0]["text"]


async def _finish(state: Any, slot: Any) -> None:
    await asyncio.wait_for(slot.task, FALLBACK_TIMEOUT_SECS)
    await asyncio.wait_for(drain_background_tasks(state), FALLBACK_TIMEOUT_SECS)


class _RunningTurn(asyncio.Future):
    """The thread's turn in flight, counting the waiters that park on its end."""

    def __init__(self) -> None:
        super().__init__()
        self.waiters = 0

    def add_done_callback(self, fn: Callable[..., Any], *, context: Any = None) -> None:
        self.waiters += 1
        super().add_done_callback(fn, context=context)


async def _report(state: Any, slot: Any, reply: str, *, busy: bool) -> None:
    """A worker the Bot created ends a turn with *reply*: the real report wake."""
    worker = state.get_or_create_slot("chat-worker-1")
    worker._created_by = slot.key
    worker._lineage_minted = True
    running = _RunningTurn() if busy else None
    if running is not None:
        slot.task = running
    mate_thread_wakes.note_turn_end(state, worker, reply)
    flush = state._mate_wake_tasks[slot.key]
    if running is not None:
        # The wake waits for the thread's own turn to end, then starts.
        await async_wait_until(lambda: running.waiters > 0, describe=lambda: f"flush: {flush!r}")
        assert not flush.done()
        running.set_result(None)
    await asyncio.wait_for(flush, FALLBACK_TIMEOUT_SECS)


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.asyncio
async def test_a_goal_welcome_names_its_picture_as_a_path_and_the_persons_picture_attaches(
    tmp_path,
):
    """The welcome quotes the goal the Bot was created with; the person's own reply in
    the same thread is theirs, so the picture it names attaches."""
    shot = _picture(tmp_path)
    state, client, slot = _bot_thread(
        tmp_path, description=f"Watch the release charts in {shot.as_posix()}"
    )
    assert members_mod.mark_welcome_owed(_BOT, kind=members_mod.WELCOME_KIND_GOAL)

    with _turns():
        slug = members_mod.member_slug(_BOT)
        assert await mate_welcome.maybe_start_first_greeting(state, slug) == mate_welcome.STARTED
        await _finish(state, slot)
        text = f"Here is the chart: {shot.as_posix()}"
        slot.append("user", text, "msg msg-u")
        _no_empty_reply_retry(slot)
        await chat_runner._run_chat(state, slot, text)
        await asyncio.wait_for(drain_background_tasks(state), FALLBACK_TIMEOUT_SECS)

    welcome, reply = _sent(client)
    assert [_blocks(welcome), _blocks(reply)] == [["text"], ["text", "image"]]
    _sent_as_text(welcome, shot)


@pytest.mark.usefixtures("close_skills_loaders")
@pytest.mark.parametrize("busy", [False, True], ids=["idle", "busy"])
@pytest.mark.asyncio
async def test_a_worker_report_names_its_picture_as_a_path(tmp_path, busy):
    shot = _picture(tmp_path)
    state, client, slot = _bot_thread(tmp_path)

    with _turns():
        await _report(state, slot, f"The chart is drawn in {shot.as_posix()} now.", busy=busy)
        await _finish(state, slot)

    [prompt] = _sent(client)
    assert f"The chart is drawn in {shot.as_posix()} now." in prompt
    _sent_as_text(prompt, shot)


@pytest.mark.usefixtures("close_skills_loaders", "close_subagent_managers")
@pytest.mark.asyncio
async def test_the_retry_of_a_worker_report_names_its_picture_as_a_path(tmp_path):
    """The wake ends on a stalled call; its recovery is a second turn of the gateway's
    prompt, so its queue entry carries the mark and it goes out as injected context."""
    shot = _picture(tmp_path)
    stall = _chat_complete(
        STOP_REASON_TOOL_STALL, title=f"Running: identify {shot.as_posix()}", text=_SILENCE
    )
    state, client, slot = _bot_thread(tmp_path, events=[stall])

    with _turns():
        await _report(state, slot, f"The chart is drawn in {shot.as_posix()} now.", busy=False)
        await _finish(state, slot)
        assert slot._tool_stall_retries == 1
        [recovery] = slot._queue
        assert (recovery.get("meta") or {}).get(_MARK) is True
        assert await queue_drain._start_next_queued_turn(state, slot) is True
        await _finish(state, slot)

    prompts = _sent(client)
    assert len(prompts) == 2
    for prompt in prompts:
        _sent_as_text(prompt, shot)
