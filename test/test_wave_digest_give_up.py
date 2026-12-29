"""A wave digest the gateway gave up on leaves every result it held recoverable.

The member that flushes a wave digest carries its held siblings' delivery marks
(``_digest_settle_deliveries``), and the run loop settles them once ``_on_done``
returns (``_settle_digest_holds``). A channel or cron parent's route returns
normally after its last injection attempt fails, so that return is not a
delivery: the held members must keep no ``delivered`` tombstone, so the next
start's orphan reconciliation still finds them, and the failure notice must name
each of them by the line the digest held for it: its result path, or the kept
answer (partial ones named partial) of an incognito or temporary run, which has
no result file to point at and whose record may already be gone. The drain that
hands the notice to the parent settles them.

The run loop's terminal report runs for real on a tmp_path home; ``on_done``
stands for the gateway's ``_subagent_done``.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

PARENT = "dashboard:chat-7"

#: A ceiling that turns a hang into a failure that names itself. It never decides
#: whether a test passes, so it is far above anything these waits take.
_HANG_CEILING_SECS = 30.0

_INCOGNITO_ANSWER = "the incognito answer, kept whole"


@pytest.fixture(autouse=True)
def _pinned_paths(tmp_path, _floor_monkeypatch):
    for var, sub in (("KIROCREW_HOME", "home"), ("KIROCREW_WORKSPACE", "workspace")):
        path = tmp_path / sub
        path.mkdir()
        _floor_monkeypatch.setenv(var, str(path))


@pytest.fixture(autouse=True)
def _managers(close_subagent_managers):
    """Managers built here are closed at teardown (``conftest``)."""


def _finished_run(agent_id: str):  # type: ignore[no-untyped-def]
    from kiro_crew import subagent_persistence as sp
    from kiro_crew.subagent import SubagentInfo

    sp.create_agent_folder(agent_id, task="summarise the logs", parent_session=PARENT)
    assert sp.write_finished_result(agent_id, "the whole answer", sp.update_state)
    info = SubagentInfo(id=agent_id, task="summarise the logs")
    info.parent_session_key = PARENT
    info.done = True
    info.result = "the whole answer"
    info.result_path = str(sp._agent_dir(agent_id) / "result.txt")
    return info


def _incognito_run(agent_id: str):  # type: ignore[no-untyped-def]
    from kiro_crew.subagent import SubagentInfo

    info = SubagentInfo(id=agent_id, task="look it up", memory_mode="incognito")
    info.parent_session_key = PARENT
    info.done = True
    info.result = _INCOGNITO_ANSWER
    return info


def _wave(manager):  # type: ignore[no-untyped-def]
    """The flusher and its held siblings: a persistent run, an incognito run whose
    answer was partial, a stopped run (which owes no delivery mark) and a
    memory-wait expiry. Each delivery carries the line
    the digest held for it. Only the flusher is registered on *manager*: a held
    member's record can leave ``_agents`` (a dismissed card) before the give-up,
    and its line is then the only copy of what it produced."""
    from kiro_crew.subagent import SubagentDelivery

    flusher = _finished_run("wavF001")
    held_run = _finished_run("wavH001")
    held_stopped = _finished_run("wavS001")
    manager._agents[flusher.id] = flusher
    flusher._digest_settle_deliveries = [
        SubagentDelivery(
            held_run.id,
            1.0,
            0.1,
            notice_line=f"— `wavH001` completed · summarise the logs\n  → {held_run.result_path}",
        ),
        SubagentDelivery(
            "wavH002",
            2.0,
            0.2,
            notice_line=(
                "— `wavH002` completed (partial: backend failed to generate the final "
                f"response) · look it up\n  {_INCOGNITO_ANSWER}"
            ),
        ),
        SubagentDelivery(
            held_stopped.id,
            3.0,
            0.3,
            notice_only=True,
            notice_line="— `wavS001` stopped · summarise the logs\n  Usage: 3s\n  STOPPED ANSWER",
        ),
        SubagentDelivery(
            "wavX001",
            0.0,
            0.0,
            report_owed=True,
            notice_line="— `wavX001` failed · never started",
        ),
    ]
    return flusher


def _manager(events: list[dict]):  # type: ignore[no-untyped-def]
    from kiro_crew.subagent import SubagentManager

    async def _on_event(etype, _info, data=None):  # type: ignore[no-untyped-def]
        if etype == "subagent_injection_failed":
            events.append(dict(data or {}))

    return SubagentManager(
        sessions=MagicMock(), ctx_builder=MagicMock(), on_done=AsyncMock(), on_event=_on_event
    )


async def _report(manager, info) -> None:  # type: ignore[no-untyped-def]
    """Report the flusher's end with the digest settle, then wait for the
    background work the report started (the queued failure notice)."""
    before = asyncio.all_tasks()
    await manager._report_terminal(
        info,
        source="test",
        # flake-ok: the notice's reason text, not a duration
        injection_timeout_reason="injection timed out",
        mark_delivered_on_success=True,
        settle_digest=True,
    )
    started = asyncio.all_tasks() - before
    if started:
        _done, pending = await asyncio.wait(started, timeout=_HANG_CEILING_SECS)
        assert not pending, f"the report's background work did not finish: {pending}"


def _gives_up(manager):  # type: ignore[no-untyped-def]
    async def _on_done(done_info):  # type: ignore[no-untyped-def]
        # The channel and cron routes: every attempt failed, so the route
        # announces the failure and returns normally.
        manager.notify_injection_failed(done_info, reason="all 3 injection attempts failed")

    return _on_done


@pytest.mark.asyncio
async def test_a_given_up_digest_leaves_every_held_result_undelivered():
    from kiro_crew import subagent_persistence as sp

    events: list[dict] = []
    manager = _manager(events)
    manager._on_done = _gives_up(manager)
    await _report(manager, _wave(manager))

    assert sp.read_tombstone("wavH001") is None, "a held result was marked delivered"
    assert sp.read_tombstone("wavF001") is None
    assert {"wavF001", "wavH001"} <= {o.get("id") for o in sp.list_orphans()}
    assert len(events) == 1
    assert [d.agent_id for d in events[0]["held_deliveries"]] == [
        "wavH001",
        "wavH002",
        "wavS001",
        "wavX001",
    ]


@pytest.mark.asyncio
async def test_the_failure_notice_names_every_held_result():
    from kiro_crew import subagent_persistence as sp

    events: list[dict] = []
    manager = _manager(events)
    manager._on_done = _gives_up(manager)
    await _report(manager, _wave(manager))

    notice = events[0]["failure_msg"]
    for agent_id in ("wavF001", "wavH001", "wavH002", "wavS001", "wavX001"):
        assert f"Agent `{agent_id}`" in notice, notice
    held_run = notice.split("Agent `wavH001`", 1)[1].split("\n\nAgent `", 1)[0]
    held_result_path = str(sp._agent_dir("wavH001") / "result.txt")
    assert held_result_path in held_run, held_run
    # An incognito run writes no result.txt and its record is gone: the held
    # line is the notice's copy of its partial answer, named partial.
    held_incognito = notice.split("Agent `wavH002`", 1)[1].split("\n\nAgent `", 1)[0]
    assert _INCOGNITO_ANSWER in held_incognito and "(partial: " in held_incognito
    assert "never started" in notice.split("Agent `wavX001`", 1)[1]
    # A held stopped member is named by its own line too.
    assert "STOPPED ANSWER" in notice.split("Agent `wavS001`", 1)[1]


@pytest.mark.asyncio
async def test_a_transient_partial_answer_travels_in_its_own_notice():
    """A run with no result file whose answer is partial still hands it over."""
    events: list[dict] = []
    manager = _manager(events)
    manager._on_done = _gives_up(manager)
    run = _incognito_run("wavP001")
    run.partial = True
    await _report(manager, run)

    notice = events[0]["failure_msg"]
    assert (
        "This run keeps no result file; its partial answer, which is incomplete:\n"
        + _INCOGNITO_ANSWER
    ) in notice, notice


@pytest.mark.asyncio
async def test_a_delivered_digest_still_settles_its_held_results():
    from kiro_crew import subagent_persistence as sp

    events: list[dict] = []
    manager = _manager(events)
    await _report(manager, _wave(manager))

    assert (sp.read_tombstone("wavH001") or {}).get("cause") == "delivered"
    # A held stopped member keeps its own record: the settle writes nothing for it.
    assert sp.read_tombstone("wavS001") is None
    assert events == []


@pytest.mark.asyncio
async def test_the_drained_notice_settles_the_held_results():
    from kiro_crew import subagent_persistence as sp
    from kiro_crew.dashboard.chat_runner import settle_drained_subagent_notices
    from kiro_crew.dashboard.state import _ChatSlot

    events: list[dict] = []
    manager = _manager(events)
    manager._on_done = _gives_up(manager)
    await _report(manager, _wave(manager))
    notice = events[0]["failure_msg"]
    slot = _ChatSlot("chat-7")
    # What the gateway's ``subagent_injection_failed`` handler records.
    slot._pending_subagent_failures.append(notice)
    slot.note_pending_subagent_delivery(notice, list(events[0]["held_deliveries"]))
    state = MagicMock()
    state.subagents = manager
    state._background_tasks = set()
    drained = slot._pending_subagent_failures[:]
    slot._pending_subagent_failures.clear()
    settle_drained_subagent_notices(state, slot, drained)
    await asyncio.wait_for(asyncio.gather(*state._background_tasks), timeout=_HANG_CEILING_SECS)

    assert (sp.read_tombstone("wavH001") or {}).get("cause") == "delivered"
    assert sp.read_tombstone("wavS001") is None
    assert not slot.owes_subagent_delivery(drained)
