"""KAS workflow boot recovery (parity row 7, the owner's option B).

At gateway start Crew reattaches only ITS OWN interrupted runs: those Kiro Agent
lists for a known project folder whose parent session is one of this gateway's
chats, not finished, not driven by a live process here, and ``paused`` (Kiro
Agent's list reconciles a run whose owner stopped beating to ``paused``). Each
chat gets one reconnect turn. KAS's ``_kiro/workflow/resumeAll`` is never called:
it would take over IDE and other clients' runs. The folders the router lists and
the session map's part are tested in ``test_kas_workflows_recovery.py``.
"""

from __future__ import annotations

import asyncio
import weakref
from types import SimpleNamespace
from typing import Any

import pytest
from kas_workflow_helpers import FakeRuntime, name_chat_session

from kiro_crew.kas_workflows import router as router_mod
from kiro_crew.kas_workflows import wire
from kiro_crew.kas_workflows.router import STALE_RUNNING_PAUSE_REASON, KasWorkflowRouter
from kiro_crew.testing.wait import await_until, finished

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def _tmp_path_is_a_recent_project(_floor_monkeypatch, tmp_path):
    """Boot recovery lists only confined folders; tmp_path sits outside the home root."""
    _floor_monkeypatch.setattr(
        "kiro_crew.kas_workflows.project_root.recent_project_dirs", lambda: [str(tmp_path)]
    )


def _run(wid: str, chat: str, status: str = "paused", n: int = 0, **extra) -> dict[str, Any]:
    """A list row of a run *chat* started: its parent is that chat's session ``s-<chat>``."""
    return {
        "workflowId": wid,
        "status": status,
        "name": wid,
        "parentSessionId": f"s-{chat}",
        "createdAt": f"2026-11-0{n + 1}T00:00:00Z",
        **extra,
    }


def _router(runs: list[dict[str, Any]], chats: list[str]):
    """A router whose query process lists *runs* for every folder, *chats* named on turns."""
    reader = FakeRuntime()
    reader.answers[wire.METHOD_LIST] = {"runs": runs}

    async def factory():
        return reader

    router = KasWorkflowRouter(factory, screen=lambda _c: None)
    for chat in chats:
        name_chat_session(router, chat, f"s-{chat}")
    return router, reader


STALE = {"pauseReason": STALE_RUNNING_PAUSE_REASON}


class _Chats:
    def __init__(self, open_chats: set[str]):
        self.open_chats = open_chats
        self.sent: list[str] = []

    def exists(self, slot_key: str) -> bool:
        return slot_key in self.open_chats

    async def reconnect(self, slot_key: str) -> bool:
        self.sent.append(slot_key)
        return True


def _outcome(outcomes, wid):
    return next(o for w, _s, o in outcomes if w == wid)


async def test_a_stale_run_is_recovered_once_per_chat():
    router, reader = _router(
        [_run("w1", "chat-1", **STALE), _run("w2", "chat-1", pauseReason="Paused by user")],
        ["chat-1"],
    )
    chats = _Chats({"chat-1"})
    outcomes = await router.recover_on_boot(chats.exists, chats.reconnect)
    assert chats.sent == ["chat-1"]  # one reconnect turn for both of its runs
    assert _outcome(outcomes, "w1") == "reattached"
    assert _outcome(outcomes, "w2") == "reattached"
    # The verdict is KAS's list row; nothing loads or resumes from the query process.
    assert {m for m, _p in reader.calls} == {wire.METHOD_LIST}
    # The automatic reconnect counts it as this chat's first try, so it does not double up.
    assert router._reconnect_tries["chat-1"][0] == 1


async def test_a_run_with_a_live_owner_is_left_alone():
    router, _reader = _router([_run("w1", "chat-1", "running")], ["chat-1"])
    chats = _Chats({"chat-1"})
    outcomes = await router.recover_on_boot(chats.exists, chats.reconnect)
    assert chats.sent == []
    assert _outcome(outcomes, "w1") == "skipped: a live owner still holds it"


async def test_an_ide_run_no_chat_here_started_is_never_touched():
    # KAS lists "ide-run" (the IDE started it); no chat of this gateway is its parent.
    router, reader = _router(
        [_run("w1", "chat-1", **STALE), _run("ide-run", "ide", **STALE)], ["chat-1"]
    )
    chats = _Chats({"chat-1"})
    outcomes = await router.recover_on_boot(chats.exists, chats.reconnect)
    assert [w for w, _s, _o in outcomes] == ["w1"]
    assert chats.sent == ["chat-1"]
    assert {m for m, _p in reader.calls} == {wire.METHOD_LIST}


async def test_a_finished_run_is_not_considered_and_each_outcome_is_logged(caplog):
    router, _reader = _router(
        [_run("done", "chat-1", "completed"), _run("w1", "chat-1", **STALE)], ["chat-1"]
    )
    chats = _Chats({"chat-1"})
    with caplog.at_level("INFO", logger=router_mod.logger.name):
        outcomes = await router.recover_on_boot(chats.exists, chats.reconnect)
    assert "done" not in {w for w, _s, _o in outcomes}
    assert "run w1 (chat chat-1) reattached" in caplog.text


async def test_a_gone_chat_is_skipped_not_recreated():
    router, _reader = _router(
        [_run("w-gone", "chat-gone", **STALE), _run("w-mine", "chat-2", **STALE)],
        ["chat-gone", "chat-2"],
    )
    chats = _Chats({"chat-2"})
    outcomes = await router.recover_on_boot(chats.exists, chats.reconnect)
    assert chats.sent == ["chat-2"]
    assert _outcome(outcomes, "w-gone") == "skipped: its chat no longer exists"
    assert _outcome(outcomes, "w-mine") == "reattached"


async def test_chats_are_capped_per_boot_most_recent_first():
    chat_keys = [f"chat-{n}" for n in range(4)]
    router, _reader = _router(
        [_run(f"w{n}", f"chat-{n}", n=n, **STALE) for n in range(4)], chat_keys
    )
    chats = _Chats(set(chat_keys))
    outcomes = await router.recover_on_boot(chats.exists, chats.reconnect, max_chats=2)
    assert sorted(chats.sent) == ["chat-2", "chat-3"]
    assert _outcome(outcomes, "w0") == "skipped: over the 2-chat boot cap"


async def _peak_while_held(concurrency: int, *, want: int, timeout: float | None = None) -> int:
    """Boot-recover five chats with every reconnect held open; the peak once *want* run.

    The wait for *want* reconnects in flight at once is bounded, so a recovery that
    never runs that many fails naming the bound instead of hanging. The held
    reconnects are released and the recovery awaited either way.
    """
    chat_keys = [f"chat-{n}" for n in range(5)]
    router, _reader = _router(
        [_run(f"w{n}", f"chat-{n}", n=n, **STALE) for n in range(5)], chat_keys
    )
    in_flight = 0
    peak = 0
    enough = asyncio.Event()
    release = asyncio.Event()

    async def reconnect(_slot_key: str) -> bool:
        nonlocal in_flight, peak
        in_flight += 1
        peak = max(peak, in_flight)
        if in_flight >= want:
            enough.set()
        try:
            await release.wait()
        finally:
            in_flight -= 1
        return True

    recovery = asyncio.ensure_future(
        router.recover_on_boot(lambda _s: True, reconnect, concurrency=concurrency)
    )
    try:
        await await_until(
            enough,
            timeout=timeout,
            what=f"{want} reconnects in flight at once with concurrency={concurrency}",
        )
        # Every reconnect task has run up to its first wait by the time the
        # event wakes this test, so a fan-out past the bound shows in the peak.
        return peak
    finally:
        release.set()
        await finished(recovery, "the boot recovery after its reconnects were released")


async def test_reconnects_run_at_most_concurrency_at_a_time():
    # Given: five chats to reconnect at boot, each reconnect held open
    # When: the recovery runs with a concurrency of two
    # Then: two reconnects are in flight at once, never more
    assert await _peak_while_held(2, want=2) == 2


async def test_a_serial_recovery_fails_the_concurrency_check_by_name():
    # Given: a recovery that runs one reconnect at a time
    # When: the check waits for two reconnects in flight at once
    # Then: it fails naming the bound instead of hanging
    with pytest.raises(AssertionError, match="2 reconnects in flight at once with concurrency=1"):
        await _peak_while_held(
            1,
            want=2,
            timeout=0.2,  # flake-ok: the expiry is the result under test, no second one starts
        )


async def test_a_run_already_driven_here_is_not_considered():
    router, reader = _router([_run("w1", "chat-1", **STALE)], ["chat-1"])
    driver = FakeRuntime()
    router._route_run("w1", weakref.ref(driver))
    chats = _Chats({"chat-1"})
    assert await router.recover_on_boot(chats.exists, chats.reconnect) == []
    assert chats.sent == []
    assert {m for m, _p in reader.calls} == {wire.METHOD_LIST}


# ── The gateway side: gate and wiring ──


def _config(backend: str, switch: bool):
    return SimpleNamespace(agent=SimpleNamespace(acp_backend=backend, kas_workflows=switch))


@pytest.mark.parametrize(("backend", "switch"), [("kas", False), ("", True), ("", False)])
async def test_switch_off_or_a_non_kas_backend_does_nothing(monkeypatch, backend, switch):
    from kiro_crew.dashboard.handlers import kas_workflows as handlers
    from kiro_crew.kas_workflows.engine import ENGINE_KAS, engine_for

    if backend == "kas":
        assert engine_for(backend) == ENGINE_KAS
    slept: list[float] = []

    async def sleep(secs: float) -> None:
        slept.append(secs)

    def no_router():
        raise AssertionError("the router must not be reached")

    monkeypatch.setattr(router_mod, "get_router", no_router)
    result = await handlers.recover_runs_on_boot(
        SimpleNamespace(), sleep=sleep, load_config=lambda: _config(backend, switch)
    )
    assert result == [] and slept == []


async def test_the_gateway_waits_out_kas_abandonment_then_reconnects(monkeypatch):
    from kiro_crew.dashboard.handlers import kas_workflows as handlers

    slept: list[float] = []

    async def sleep(secs: float) -> None:
        slept.append(secs)

    seen: dict[str, Any] = {}

    class _Router:
        async def recover_on_boot(self, chat_exists, reconnect, *, folders, channel_tabs):
            seen["exists"] = chat_exists("chat-1"), chat_exists("chat-x")
            seen["folders"] = list(folders)
            seen["channel_tabs"] = channel_tabs
            seen["sent"] = await reconnect("chat-1"), await reconnect("chat-x")
            return [("w1", "chat-1", "reattached")]

        def prepare_reconnect(self, slot_key):
            return f"Reconnect workflow runs (reconnect {'0' * 32})"

    started: list[str] = []
    slot = SimpleNamespace(key="chat-1", project="/work/app", running=False, task=None)
    slot.enqueue_or_run_prompt = lambda message, *_a, **_k: started.append(message) or True
    no_project = SimpleNamespace(key="chat-2", project="", running=False, task=None)
    state = SimpleNamespace(
        get_slot=lambda k: slot if k == "chat-1" else None,
        push_slots_update=lambda: None,
        _slots={"chat-1": slot, "chat-2": no_project},
    )
    monkeypatch.setattr(router_mod, "get_router", lambda: _Router())
    result = await handlers.recover_runs_on_boot(
        state, sleep=sleep, load_config=lambda: _config("kas", True)
    )
    assert result == [("w1", "chat-1", "reattached")]
    assert slept == [router_mod.OWNER_ABANDON_SECS + router_mod.BOOT_RECOVERY_SLACK_SECS]
    assert router_mod.OWNER_ABANDON_SECS == 135.0  # KAS STALE_AFTER_MS, 4.5 x 30s beats
    # The open chats' folders go to the router, a chat with no project left out.
    assert seen == {
        "exists": (True, False),
        "folders": ["/work/app"],
        "channel_tabs": {},
        "sent": (True, False),
    }
    assert len(started) == 1 and router_mod.KasWorkflowRouter.reconnect_token(started[0])


async def test_a_busy_chat_is_left_to_its_own_turn(monkeypatch):
    from kiro_crew.dashboard.handlers import kas_workflows as handlers

    class _Router:
        async def recover_on_boot(self, chat_exists, reconnect, *, folders, channel_tabs):
            return [("w1", "chat-1", str(await reconnect("chat-1")))]

    async def sleep(_secs: float) -> None:
        return None

    slot = SimpleNamespace(key="chat-1", project="/work/app", running=True)
    slot.enqueue_or_run_prompt = lambda *_a, **_k: pytest.fail("a busy chat gets no extra turn")
    state = SimpleNamespace(get_slot=lambda _k: slot, push_slots_update=lambda: None)
    monkeypatch.setattr(router_mod, "get_router", lambda: _Router())
    result = await handlers.recover_runs_on_boot(
        state, sleep=sleep, load_config=lambda: _config("kas", True)
    )
    assert result == [("w1", "chat-1", "False")]


async def test_a_chat_pause_all_holds_gets_no_reconnect_turn_and_keeps_its_runs(monkeypatch):
    from kiro_crew import crew_pause
    from kiro_crew.dashboard.handlers import kas_workflows as handlers

    # Given: an idle chat that Pause all holds, with an interrupted run of its own
    router, _reader = _router([_run("w1", "chat-1", **STALE)], ["chat-1"])
    slot = SimpleNamespace(key="chat-1", project="", running=False, task=None)
    slot.enqueue_or_run_prompt = lambda *_a, **_k: pytest.fail("a paused chat gets no turn")
    state = SimpleNamespace(
        get_slot=lambda k: slot if k == "chat-1" else None, push_slots_update=lambda: None
    )
    monkeypatch.setattr(router_mod, "get_router", lambda: router)
    monkeypatch.setattr(crew_pause, "holds_slot", lambda held: held is slot)

    async def sleep(_secs: float) -> None:
        return None

    # When: the boot pass reaches the chat
    outcomes = await handlers.recover_runs_on_boot(
        state, sleep=sleep, load_config=lambda: _config("kas", True)
    )

    # Then: no reconnect turn was queued, and the run waits for the chat's next turn
    assert outcomes == [("w1", "chat-1", "skipped: its chat could not take the turn")]
    assert router._undriven_live("chat-1") == ["w1"]


async def test_a_turn_started_while_a_cold_chat_reads_its_window_is_left_to_itself(monkeypatch):
    from kiro_crew.dashboard.handlers import kas_workflows as handlers

    # Given: a chat restored at gateway start, in which the person starts a turn
    # while the boot pass reads its transcript window
    class _Router:
        async def recover_on_boot(self, chat_exists, reconnect, *, folders, channel_tabs):
            return [("w1", "chat-1", str(await reconnect("chat-1")))]

    async def sleep(_secs: float) -> None:
        return None

    slot = SimpleNamespace(key="chat-1", project="/work/app", running=False, window_pending=True)

    def read(_slot):
        slot.running = True
        return ()

    slot._lazy_window = SimpleNamespace(read=read)
    slot.load_window = lambda *_p: setattr(slot, "window_pending", False)
    slot.enqueue_or_run_prompt = lambda *_a, **_k: pytest.fail("a busy chat gets no extra turn")
    state = SimpleNamespace(get_slot=lambda _k: slot, push_slots_update=lambda: None)
    monkeypatch.setattr(router_mod, "get_router", lambda: _Router())

    # When: the boot pass reaches the chat
    result = await handlers.recover_runs_on_boot(
        state, sleep=sleep, load_config=lambda: _config("kas", True)
    )

    # Then: the window was loaded, the busy check saw the turn and sent nothing
    assert result == [("w1", "chat-1", "False")] and slot.window_pending is False


async def test_boot_recovery_starts_once_per_process_and_stops_at_shutdown(monkeypatch):
    from kiro_crew.dashboard.handlers import kas_workflows as handlers

    # Given: a boot pass that waits until it is stopped
    started: list[object] = []
    began, release = asyncio.Event(), asyncio.Event()

    async def recover(state):
        started.append(state)
        began.set()
        await release.wait()

    monkeypatch.setattr(handlers, "recover_runs_on_boot", recover)
    state = SimpleNamespace(_background_tasks=set())

    # When: the gateway starts it twice, then shuts down
    handlers.start_kas_boot_recovery(state)
    handlers.start_kas_boot_recovery(state)
    (task,) = list(state._background_tasks)
    await await_until(began)
    handlers.cancel_kas_boot_recovery()
    await await_until(asyncio.gather(task, return_exceptions=True))

    # Then: one pass ran, tracked with the state's tasks, and the shutdown cancelled it
    assert started == [state]
    assert task.cancelled()
    assert state._background_tasks == set()


async def test_a_failed_boot_recovery_ends_its_task_without_raising(monkeypatch):
    from kiro_crew.dashboard.handlers import kas_workflows as handlers

    # Given: a boot pass that fails
    async def recover(_state):
        raise RuntimeError("Kiro Agent did not answer")

    monkeypatch.setattr(handlers, "recover_runs_on_boot", recover)
    state = SimpleNamespace(_background_tasks=set())

    # When: the gateway starts it
    handlers.start_kas_boot_recovery(state)
    (task,) = list(state._background_tasks)
    await await_until(asyncio.gather(task, return_exceptions=True))

    # Then: the task ended without raising, so the failure stops nothing else at startup
    assert task.done() and not task.cancelled() and task.exception() is None


def test_only_a_tab_bound_to_its_channel_session_is_passed_to_recovery():
    from kiro_crew.dashboard.channel_slots import channel_slot_name
    from kiro_crew.dashboard.handlers import kas_workflows as handlers

    thread = "slack:1785370133.085469"
    bound = SimpleNamespace(key=channel_slot_name(thread), linked_session_key=thread)
    other = "slack:1785370999.000001"
    # Carries the channel-shaped name but runs on its own dashboard session.
    named_only = SimpleNamespace(key=channel_slot_name(other), linked_session_key="")
    dashboard = SimpleNamespace(key="chat-1", linked_session_key="")
    state = SimpleNamespace(_slots={s.key: s for s in (bound, named_only, dashboard)})
    assert handlers._bound_channel_tabs(state) == {thread: bound.key}
