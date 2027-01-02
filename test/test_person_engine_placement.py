"""A start for a person about to type takes a person's engine; its queue order does not move.

Pins runtime-ownership.md, "People and background on their own engines": the owner's
return to a saved chat (``focus_resume``) and the respawn after their own ``/clear``
place on a person's engine, while the start keeps its BACKGROUND queue order, and a
person's own chat takes one whatever turn starts it.
"""

from __future__ import annotations

import asyncio
import itertools
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew import cpu_lane
from kiro_crew.acp import launch_fabric
from kiro_crew.config import KiroCrewConfig
from kiro_crew.dashboard.state import SlotOrigin, _ChatSlot
from kiro_crew.runtime_ownership import table
from kiro_crew.session import SessionManager
from kiro_crew.start_priority import StartPriority
from kiro_crew.testing.ids import UNALLOCATABLE_PID

_KEY = "dashboard:chat-1-1"
_PIDS = itertools.count(1)


class _Runtime:
    def __init__(self) -> None:
        self.pid = UNALLOCATABLE_PID + next(_PIDS)

    def is_alive(self) -> bool:
        return True


def _manager() -> tuple[SessionManager, list[tuple[StartPriority, bool, bool]]]:
    """A manager whose providers take a real lease when they start, as a shared chat does."""
    seen: list[tuple[StartPriority, bool, bool]] = []

    def factory(*args: object, **kwargs: object) -> MagicMock:
        provider = MagicMock()
        provider._runtime_lease = None

        async def start(*_a: object, **_k: object) -> None:
            runtime = _Runtime()

            async def spawn() -> _Runtime:
                return runtime

            placed = await table().acquire("k", _KEY, spawn, cap=16)
            provider._runtime_lease = placed.lease
            table().mark_started(placed.lease)  # the session is up, as a real start says
            entry = table()._by_lease[placed.lease]
            seen.append(
                (cpu_lane.PRIORITY.get(), launch_fabric.no_person_waits(object()), entry.person)
            )

        async def release() -> None:
            lease, provider._runtime_lease = provider._runtime_lease, None
            if lease is not None:
                await table().release(lease)

        provider.start = AsyncMock(side_effect=start)
        provider.acquire_runtime_lease = AsyncMock()  # the share's placement took it
        provider.release_runtime_lease = AsyncMock(side_effect=release)
        provider.shutdown = AsyncMock(side_effect=release)
        provider.is_alive = MagicMock(return_value=True)
        provider.is_process_alive = MagicMock(return_value=True)
        provider.has_active_turn = MagicMock(return_value=False)
        provider.runtime_abort_target = MagicMock(return_value=None)
        provider.cwd = "/ws"
        provider.memory_mode = "persistent"
        provider.spawn_identity = ""
        provider._runtime = None
        provider.sandbox_mode = mgr._cfg.agent.sandbox
        return provider

    mgr = SessionManager(KiroCrewConfig(), provider_factory=factory)
    return mgr, seen


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")  # a person's engine is the fabric's placement
async def test_the_owners_return_to_a_saved_chat_takes_a_persons_engine():
    """The focus prefetch founds a person's engine, never a background one (CPUWeight=1)."""
    mgr, seen = _manager()
    await mgr.get_or_create(_KEY, focus_resume=True)
    assert seen == [
        (StartPriority.BACKGROUND, False, True)
    ], "queue order BACKGROUND, engine a person's"
    assert cpu_lane.PERSON_PLACEMENT.get() is False, "the flag outlived its claim"
    mgr.release(_KEY)
    await mgr.close_all()


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")  # the background class is the fabric's
async def test_an_automation_start_still_takes_a_background_engine():
    mgr, seen = _manager()
    await mgr.get_or_create(_KEY)
    assert seen == [(StartPriority.BACKGROUND, True, False)]
    mgr.release(_KEY)
    await mgr.close_all()


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")  # a person's engine is the fabric's placement
@pytest.mark.parametrize("person", [True, False])
async def test_only_a_persons_own_clear_respawns_on_a_persons_engine(person):
    """For a person, the respawn after their ``/clear`` is a person's start, not background."""
    from kiro_crew.acp_backends import ACP_BACKEND_CODEX
    from kiro_crew.dashboard import chat_runner
    from kiro_crew.dashboard.chat_turn import slash_commands

    slot = MagicMock()
    slot._pending_discard_conversation_key = None
    slot.set_todo = MagicMock(return_value=False)
    spawn = MagicMock()
    # The runner's seams are patched on the runner; a name the owner imported, on the owner.
    with (
        patch.object(slash_commands, "_reset_conversation", AsyncMock()),
        patch.object(chat_runner, "_consume_pending_reset", AsyncMock(return_value=True)),
        patch.object(chat_runner, "schedule_eager_spawn", spawn),
    ):
        await chat_runner._answer_slash_for_harness(
            MagicMock(), slot, _KEY, "/clear", ACP_BACKEND_CODEX, "/clear", person
        )
    spawn.assert_called_once()
    assert spawn.call_args.kwargs["focus_resume"] is person


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")  # off, nothing sets the flag (eager_spawn)
async def test_a_claim_without_the_flag_clears_one_its_task_inherited():
    """A task made inside a reopen's claim does not place a later start as a person's."""
    mgr, seen = _manager()
    previous = cpu_lane.PERSON_PLACEMENT.get()
    cpu_lane.PERSON_PLACEMENT.set(True)  # what a task created inside that claim carries
    try:
        await mgr.get_or_create(_KEY)
    finally:
        cpu_lane.PERSON_PLACEMENT.set(previous)
    assert seen == [(StartPriority.BACKGROUND, True, False)]
    mgr.release(_KEY)
    await mgr.close_all()


class _Tabs:
    """The dashboard's tabs, as ``person_chats_fabric.bind`` reads them."""

    def __init__(self, **slot_fields: object) -> None:
        slot = _ChatSlot(_KEY.removeprefix("dashboard:"))
        slot._origin = SlotOrigin.USER
        for name, value in slot_fields.items():
            setattr(slot, name, value)
        self._slots = {slot.key: slot}


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")  # a person's engine is the fabric's placement
@pytest.mark.parametrize(
    ("fields", "person"),
    [
        ({}, True),
        ({"_created_by": "chat-9-9"}, False),
        ({"_origin": SlotOrigin.CRON}, False),
        ({"_origin": SlotOrigin.APP, "_app": "notes"}, False),
        ({"linked_session_key": "cron:job-1"}, False),
    ],
    ids=["a_persons_chat", "an_agent_opened_it", "a_crons_tab", "an_apps_tab", "runs_on_a_cron"],
)
async def test_an_automatic_turn_starts_a_chat_in_the_chats_own_class(fields, person):
    """A cron notification wakes a hibernated chat with a turn no person sent: a person's
    chat takes a person's engine (full CPU weight, no park hook) at its BACKGROUND queue
    order, and a worker's or a cron's chat stays on a background one."""
    from kiro_crew.dashboard import person_chats_fabric

    mgr, seen = _manager()
    tabs = _Tabs(**fields)
    person_chats_fabric.bind(tabs)  # type: ignore[arg-type]
    await mgr.get_or_create(_KEY)
    assert seen == [(StartPriority.BACKGROUND, not person, person)]
    assert cpu_lane.PERSON_PLACEMENT.get() is False, "the flag outlived its claim"
    mgr.release(_KEY)
    await mgr.close_all()


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")  # a person's engine is the fabric's placement
async def test_a_restart_after_the_claim_keeps_the_chats_class():
    """A session restarted inside its turn is placed after the claim reset the flag: the
    placement asks by key, and the launch it makes reads the same class."""
    from kiro_crew.dashboard import person_chats_fabric

    tabs = _Tabs()
    person_chats_fabric.bind(tabs)  # type: ignore[arg-type]
    launched_as: list[bool] = []

    async def spawn() -> _Runtime:
        launched_as.append(launch_fabric.no_person_waits(object()))
        return _Runtime()

    placed = await table().acquire("k", _KEY, spawn, cap=16)
    other = await table().acquire("k", "dashboard:chat-2-2", spawn, cap=16)
    assert launched_as == [False, True]
    assert table()._by_lease[placed.lease].person and not table()._by_lease[other.lease].person
    assert cpu_lane.PERSON_PLACEMENT.get() is False


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")  # the start place is the fabric's
async def test_a_prewarm_of_a_persons_chat_predicts_the_class_its_claim_takes():
    from kiro_crew.dashboard import chat_eager_spawn_fabric, person_chats_fabric

    tabs = _Tabs()
    person_chats_fabric.bind(tabs)  # type: ignore[arg-type]
    slot = next(iter(tabs._slots.values()))

    async def flag() -> bool:
        async with chat_eager_spawn_fabric.start_place(StartPriority.BACKGROUND, False, slot):
            return cpu_lane.PERSON_PLACEMENT.get()

    assert await asyncio.create_task(flag()) is True


def test_a_worker_reopened_from_history_is_still_not_a_persons_chat():
    """The reopen restores USER and keeps the creator beside it, not as ``_created_by``."""
    from types import SimpleNamespace

    from kiro_crew.dashboard.person_chats_fabric import is_person_chat
    from kiro_crew.dashboard.state import SlotOrigin

    slot = SimpleNamespace(_origin=SlotOrigin.USER, _created_by="", _app="", _saved_created_by="")
    assert is_person_chat(slot)
    slot._saved_created_by = "chat-lead"
    assert not is_person_chat(slot)


@pytest.mark.usefixtures("runtime_fabric_on")  # the lease table that asks is the fabric's
@pytest.mark.parametrize(
    ("fields", "dispatched"),
    [
        ({"_created_by": "chat-9-9"}, True),
        ({"_created_by": "chat-9-9", "_saved_created_by": "chat-9-9"}, True),
        ({"_created_by": "unverified:creator", "_saved_created_by": "chat-9-9"}, True),
        ({"_saved_created_by": "chat-9-9"}, True),
        ({}, False),
        ({"_created_by": "unverified:creator"}, False),
        ({"_created_by": "unverified:creator", "_saved_created_by": "unverified:creator"}, False),
        ({"_created_by": "cron:job-1"}, False),
        ({"_saved_created_by": "cron:job-1"}, False),
        ({"_created_by": "chat-9-9", "linked_session_key": "cron:job-1"}, False),
    ],
    ids=[
        "a_session_opened_it",
        "after_a_restart",
        "after_one_that_could_not_confirm_it",
        "reopened_from_history",
        "a_persons_chat",
        "handed_to_a_manager_and_reopened",
        "that_one_after_a_restart",
        "a_script_cron_opened_it",
        "a_script_crons_reopened",
        "runs_on_a_cron",
    ],
)
def test_the_table_knows_which_chats_another_session_opened(fields, dispatched):
    """One answer for a chat's whole life: the service refuses a conversation whose requests
    open with other tools than the ones its signed blocks were made under."""
    from kiro_crew.dashboard import person_chats_fabric

    assert table().is_dispatched_chat(_KEY) is False, "no dashboard is bound yet"
    tabs = _Tabs(**fields)
    person_chats_fabric.bind(tabs)  # type: ignore[arg-type]
    assert table().is_dispatched_chat(_KEY) is dispatched
    assert table().is_dispatched_chat("slack:dm:U1") is False
