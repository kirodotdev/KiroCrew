"""Which thread a held worker report wakes, and what it follows.

A report goes only to the thread its Bot's DM binding still names, follows the
notice a start owes the thread, and goes once a restored parked send that kept the
thread busy is let go without a turn. The models of a gateway are
``test_mate_pending_reports_restart``'s.
"""

from __future__ import annotations

import ast
import asyncio
import inspect

import pytest
from test_mate_pending_reports_restart import (  # noqa: F401  (``woken`` is a fixture)
    THREAD,
    _kept,
    _report,
    _settle,
    _State,
    woken,
)

from kiro_crew import mate_upgrade_notice as notice
from kiro_crew import members as members_mod
from kiro_crew.dashboard import mate_pending_reports as store
from kiro_crew.dashboard import mate_thread_wakes as wakes
from kiro_crew.dashboard import slot_queue_repository as queue_repo
from kiro_crew.testing.wait import async_wait_until, default_timeout


@pytest.mark.asyncio
async def test_a_report_wakes_the_thread_its_bots_binding_names(woken):  # noqa: F811
    members_mod.write_dm_binding("alpha", member="alpha", slot_key=THREAD)
    _report(_State())
    await _settle()

    assert [key for key, _prompt, _kept_then in woken] == [THREAD]


@pytest.mark.asyncio
async def test_a_report_for_a_thread_a_remade_bot_no_longer_owns_starts_no_turn(
    woken, monkeypatch  # noqa: F811
):
    # The Bot was deleted and made again under its name with a new memory store, so a
    # new thread, while its old thread stayed open.
    remade = {"member": "alpha", "slot_key": members_mod.member_slot_key("alpha", "store-2")}
    monkeypatch.setattr(members_mod, "read_dm_binding", lambda slug: dict(remade))
    state = _State()
    _report(state)
    await _settle()

    assert woken == []
    assert list(wakes._pending(state)[THREAD]) == ["chat-w1"]


@pytest.mark.asyncio
async def test_a_bot_remade_while_its_report_is_taken_gets_no_report_turn(
    woken, monkeypatch  # noqa: F811
):
    remade = {"member": "alpha", "slot_key": members_mod.member_slot_key("alpha", "store-2")}
    binding = {"member": "alpha", "slot_key": THREAD}
    monkeypatch.setattr(members_mod, "read_dm_binding", lambda slug: dict(binding))
    state = _State(running=True)
    _report(state)
    await _settle()
    saved = store.save

    def removal_written_while_the_bot_is_remade(path, pending, *fenced):
        if THREAD not in pending:
            binding.update(remade)
        return saved(path, pending, *fenced)

    monkeypatch.setattr(store, "save", removal_written_while_the_bot_is_remade)
    state.thread.running = False
    wakes.schedule_flush(state, THREAD)
    await _settle()

    assert woken == []
    assert list(wakes._pending(state)[THREAD]) == ["chat-w1"]
    assert list(_kept()[THREAD]) == ["chat-w1"]


@pytest.mark.asyncio
async def test_a_report_behind_a_parked_send_goes_once_the_card_is_let_go(woken):  # noqa: F811
    state = _State()
    state.push_slots_update = lambda: None
    state.thread._queue.append(
        {
            "id": "q1",
            "content": "deploy it",
            queue_repo.RESTORED_QUEUE_KEY: True,
            queue_repo.RESTORED_BOOT_ACCEPTED_KEY: True,
        }
    )
    _report(state)
    await _settle()
    assert woken == [], "the accepted card goes first"

    # The start's drain ends without starting the card: it waits for a person.
    queue_repo._release_boot_acceptance(state, [THREAD])
    await _settle()

    assert [(key, "PR #12 is green" in prompt) for key, prompt, _ in woken] == [(THREAD, True)]
    assert _kept() == {}


def _accepted_card(state) -> None:
    state.push_slots_update = lambda: None
    state.thread._queue.append(
        {
            "id": "q1",
            "content": "deploy it",
            queue_repo.RESTORED_QUEUE_KEY: True,
            queue_repo.RESTORED_BOOT_ACCEPTED_KEY: True,
        }
    )


@pytest.mark.asyncio
async def test_a_report_behind_a_card_the_drain_dropped_goes_once_the_drain_ends(
    woken,  # noqa: F811
):
    state = _State()
    _accepted_card(state)
    _report(state)
    await _settle()
    assert woken == []

    # The drain took the card out of the queue without starting a turn.
    state.thread._queue.clear()
    queue_repo._release_boot_acceptance(state, [THREAD])
    await _settle()

    assert [key for key, _prompt, _ in woken] == [THREAD]


@pytest.mark.asyncio
async def test_the_report_turn_after_a_released_card_carries_none_of_the_drains_ids(
    woken, monkeypatch  # noqa: F811
):
    from kiro_crew.dashboard import mate_welcome
    from kiro_crew.dashboard.chat_runner import _RESTORED_DRAIN_IDS

    seen: list[dict] = []
    record = mate_welcome.dispatch_hidden_turn

    def dispatch(state, slot, prompt, **kwargs):
        seen.append(dict(_RESTORED_DRAIN_IDS.get()))
        return record(state, slot, prompt, **kwargs)

    monkeypatch.setattr(mate_welcome, "dispatch_hidden_turn", dispatch)
    state = _State()
    _accepted_card(state)
    _report(state)
    await _settle()

    outside_the_drain = _RESTORED_DRAIN_IDS.get()
    _RESTORED_DRAIN_IDS.set({THREAD: frozenset({"q1"})})
    try:
        queue_repo._release_boot_acceptance(state, [THREAD])
    finally:
        _RESTORED_DRAIN_IDS.set(outside_the_drain)
    await _settle()

    assert seen == [{}]


@pytest.mark.asyncio
async def test_a_report_waits_while_memory_is_not_prepared_and_is_kept(
    woken, monkeypatch  # noqa: F811
):
    from kiro_crew import memory_startup

    monkeypatch.setattr(memory_startup, "memory_prepared", lambda: False)
    monkeypatch.setattr(memory_startup, "memory_startup_preparing", lambda: False)
    state = _State()
    _report(state)
    await _settle()

    assert woken == []
    assert list(wakes._pending(state)[THREAD]) == ["chat-w1"]
    assert list(_kept()[THREAD]) == ["chat-w1"]


@pytest.mark.asyncio
async def test_a_report_goes_once_the_memory_preparation_it_waited_for_ends(
    woken, monkeypatch  # noqa: F811
):
    from kiro_crew import memory_startup

    ready = {"done": False}
    asked = asyncio.Event()

    def failed_or_stopped() -> bool:
        asked.set()
        return False

    monkeypatch.setattr(memory_startup, "memory_prepared", lambda: ready["done"])
    monkeypatch.setattr(memory_startup, "memory_startup_preparing", lambda: not ready["done"])
    monkeypatch.setattr(memory_startup, "_failed_or_stopped", failed_or_stopped)
    state = _State()
    preparation: asyncio.Future = asyncio.get_running_loop().create_future()
    state.memory_startup_task = preparation
    _report(state)
    # The flush is in the shared memory-preparation wait.
    await asyncio.wait_for(asked.wait(), default_timeout())
    assert woken == []

    ready["done"] = True
    preparation.set_result(None)
    await _settle()

    assert [key for key, _prompt, _ in woken] == [THREAD]
    assert _kept() == {}


@pytest.mark.asyncio
async def test_a_flush_waiting_on_memory_ends_when_preparation_is_recorded_failed(
    woken, monkeypatch  # noqa: F811
):
    from kiro_crew import memory_startup

    failed = {"now": False}
    asked = asyncio.Event()

    def not_prepared() -> bool:
        asked.set()
        return False

    monkeypatch.setattr(memory_startup, "memory_prepared", not_prepared)
    monkeypatch.setattr(memory_startup, "memory_startup_preparing", lambda: not failed["now"])
    monkeypatch.setattr(memory_startup, "_failed_or_stopped", lambda: failed["now"])
    state = _State()
    # The memory worker is stuck: its task never completes.
    state.memory_startup_task = asyncio.get_running_loop().create_future()
    _report(state)
    # The flush found memory not prepared and went on, with no await between, into
    # its wait for the preparation.
    await asyncio.wait_for(asked.wait(), default_timeout())

    # The startup supervisor records the failure without completing the task.
    failed["now"] = True
    await async_wait_until(lambda: THREAD not in wakes._tasks(state))

    assert woken == []
    assert list(_kept()[THREAD]) == ["chat-w1"]
    state.memory_startup_task.cancel()


@pytest.mark.asyncio
async def test_a_kept_report_follows_the_notice_its_thread_is_owed_at_start(woken):  # noqa: F811
    members_mod.write_dm_binding("alpha", member="alpha", slot_key=THREAD)
    notice.mark_notice_owed("alpha")
    kept = {
        "key": "chat-w9",
        "title": "worker 9",
        "reply": "deploy finished",
        "cut": False,
        "turns": 1,
        "unusable": {},
    }
    store.save(store.record_path(), {THREAD: {"chat-w9": kept}})

    await wakes.offer_notices_then_restore_reports(_State())
    await _settle()

    prompts = [prompt for _key, prompt, _ in woken]
    assert len(prompts) == 2
    assert prompts[0].startswith(notice.WORKER_UPGRADE_PREFIX)
    assert "deploy finished" in prompts[1]


def test_the_dashboard_start_reads_kept_reports_back_only_after_its_notice_pass():
    from kiro_crew.dashboard.server_runtime import start_around_tabs

    called = {
        node.func.id
        for node in ast.walk(ast.parse(inspect.getsource(start_around_tabs._start_after_tabs)))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }
    assert "offer_notices_then_restore_reports" in called
    assert not called & {"offer_upgrade_notices", "restore_pending_reports"}
