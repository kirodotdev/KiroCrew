# SPDX-License-Identifier: Apache-2.0
"""A capability approved mid-task reaches the SAME running worker (option A).

Every capability a crewmate's file approves is mounted on every one of its
workers, so a card applied (or the user adding one in advanced settings) changes
what the next spawn of each worker mounts. The gateway then reloads that same
worker session onto the rebuilt spec, conversation kept, and opens no new one
(``dashboard/crewmate_worker_reload.py``). Only an idle worker is reloaded; a
busy one is reloaded once its turn ends.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from aiohttp import web

from kiro_crew import change_card_catalog as catalog
from kiro_crew import crewmate_prompts
from kiro_crew.dashboard import crewmate_worker_reload as reload_mod
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS


class _Provider:
    def __init__(self) -> None:
        self.busy = False

    def has_active_turn(self) -> bool:
        return self.busy


class _Sessions:
    def __init__(self) -> None:
        self.providers: dict[str, _Provider] = {}
        self.created: list[str] = []

    def get_provider(self, key: str):
        return self.providers.get(key)

    def create(self, key: str):  # a new session would land here
        self.created.append(key)


class _Slot:
    """Like ``_ChatSlot``: ``__slots__``, so no attribute can be added to it."""

    __slots__ = ("key", "_queue")

    def __init__(self, key: str) -> None:
        self.key = key
        self._queue: list = []


def _state(*keys: str):
    state = SimpleNamespace(_slots={}, sessions=_Sessions())
    for key in keys:
        state._slots[key] = _Slot(key)
        state.sessions.providers["dashboard_" + key] = _Provider()
    return state


@pytest.fixture
def reloads(monkeypatch):
    """Record each teardown the reload runs, as the tab menu's Reload session would."""
    from kiro_crew.dashboard import chat_handlers

    seen: list[tuple[str, object]] = []

    async def fake_reload(state, slot, name, *, still_ours, denied, busy, notice, refuse_if):
        assert still_ours(False) and denied(name) is None
        if busy("dashboard_" + name) or refuse_if("dashboard_" + name):
            return web.json_response({"code": "turn_in_flight"}, status=409)
        seen.append((name, slot))
        return web.json_response({"ok": True})

    monkeypatch.setattr(chat_handlers, "reload_slot_session", fake_reload)
    monkeypatch.setattr(chat_handlers, "_switch_target_busy", lambda *a: False)
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_utils.effective_session_key", lambda slot: "dashboard_" + slot.key
    )
    monkeypatch.setattr(reload_mod, "RETRY_SECS", 0)
    return seen


def test_an_applied_card_reloads_the_same_worker_and_opens_none(reloads, monkeypatch):
    state = _state("w1", "w2", "other")
    monkeypatch.setattr(
        reload_mod, "_workers_of", lambda st, member: [st._slots["w1"], st._slots["w2"]]
    )
    out = asyncio.run(reload_mod.reload_workers(state, "Scout"))
    assert out == {"w1": reload_mod.RELOADED, "w2": reload_mod.RELOADED}
    # The SAME slot objects, by their own keys: the conversation lives on.
    assert reloads == [("w1", state._slots["w1"]), ("w2", state._slots["w2"])]
    assert state.sessions.created == [] and set(state._slots) == {"w1", "w2", "other"}


def test_a_worker_not_running_is_left_to_its_next_spawn(reloads):
    state = _state("w1")
    state.sessions.providers.clear()
    assert asyncio.run(reload_mod.reload_if_idle(state, state._slots["w1"])) == (
        reload_mod.NOT_RUNNING
    )
    assert reloads == []


def test_a_worker_still_cold_starting_keeps_the_reload_owed(reloads, monkeypatch):
    """No provider yet, but its first turn is in flight: it spawns on the old kit."""
    from kiro_crew.dashboard import chat_handlers

    state = _state("w1")
    state.sessions.providers.clear()
    monkeypatch.setattr(chat_handlers, "_switch_target_busy", lambda *a: True)
    slot = state._slots["w1"]
    assert asyncio.run(reload_mod.reload_if_idle(state, slot)) == reload_mod.BUSY
    assert reload_mod.is_owed(state, slot)
    assert reloads == []


def test_a_busy_worker_is_reloaded_once_its_turn_ends(reloads):
    state = _state("w1")
    slot = state._slots["w1"]
    provider = state.sessions.providers["dashboard_w1"]
    provider.busy = True
    assert asyncio.run(reload_mod.reload_if_idle(state, slot)) == reload_mod.BUSY
    assert reloads == [] and reload_mod.is_owed(state, slot) is True

    async def turn_ends_then_settles():
        reload_mod.note_turn_end(state, slot)
        await asyncio.sleep(0)
        provider.busy = False  # the turn has let go of the slot
        await asyncio.wait_for(
            asyncio.gather(*list(state._crewmate_reload_tasks)), FALLBACK_TIMEOUT_SECS
        )

    asyncio.run(turn_ends_then_settles())
    assert reloads == [("w1", slot)]
    assert reload_mod.is_owed(state, slot) is False

    # Nothing owed: a later turn end reloads nothing more.
    async def later():
        reload_mod.note_turn_end(state, slot)
        await asyncio.sleep(0)

    asyncio.run(later())
    assert reloads == [("w1", slot)]


def test_a_reload_deferred_to_the_turn_end_keeps_the_notice_it_was_asked_with(reloads, monkeypatch):
    from kiro_crew.dashboard import chat_handlers

    notices: list[str] = []
    fake = chat_handlers.reload_slot_session

    async def noting(state, slot, name, **kw):
        response = await fake(state, slot, name, **kw)
        if response.status < 400:
            notices.append(kw["notice"])
        return response

    monkeypatch.setattr(chat_handlers, "reload_slot_session", noting)
    state = _state("w1")
    slot = state._slots["w1"]
    provider = state.sessions.providers["dashboard_w1"]
    provider.busy = True
    assert asyncio.run(reload_mod.reload_if_idle(state, slot, notice="app tools")) == (
        reload_mod.BUSY
    )

    async def turn_ends_then_settles():
        reload_mod.note_turn_end(state, slot)
        await asyncio.sleep(0)
        provider.busy = False
        await asyncio.wait_for(
            asyncio.gather(*list(state._crewmate_reload_tasks)), FALLBACK_TIMEOUT_SECS
        )

    asyncio.run(turn_ends_then_settles())
    assert notices == ["app tools"]


def test_the_follow_up_runs_once_and_only_after_the_deferred_reload(reloads):
    """Run the follow-up on BUSY, or drop it from what the turn end retries, and
    the count below is wrong: the Bot is told before, or never."""
    told: list[str] = []
    state = _state("w1")
    slot = state._slots["w1"]
    provider = state.sessions.providers["dashboard_w1"]
    provider.busy = True
    outcome = asyncio.run(
        reload_mod.reload_if_idle(state, slot, notice="n", on_reloaded=lambda: told.append("n"))
    )
    assert outcome == reload_mod.BUSY and told == []

    async def turn_ends_then_settles():
        reload_mod.note_turn_end(state, slot)
        await asyncio.sleep(0)
        provider.busy = False
        await asyncio.wait_for(
            asyncio.gather(*list(state._crewmate_reload_tasks)), FALLBACK_TIMEOUT_SECS
        )

    asyncio.run(turn_ends_then_settles())
    assert reloads == [("w1", slot)] and told == ["n"]
    asyncio.run(turn_ends_then_settles())
    assert told == ["n"]


def test_a_refused_reload_runs_no_follow_up(reloads, monkeypatch):
    from kiro_crew.dashboard import chat_handlers

    async def refused(*_a, **_kw):
        return web.json_response({"code": "nope"}, status=500)

    monkeypatch.setattr(chat_handlers, "reload_slot_session", refused)
    told: list[str] = []
    state = _state("w1")
    outcome = asyncio.run(
        reload_mod.reload_if_idle(state, state._slots["w1"], on_reloaded=lambda: told.append("x"))
    )
    assert outcome == reload_mod.GONE and told == []


def test_the_capabilities_route_schedules_the_reload(monkeypatch):
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.dashboard.handlers import agent_capabilities as route

    scheduled: list[str] = []

    class _Service:
        def put(self, name, body):
            return {"mode": "mate", "name": name}

    async def owner(_request, _operation):
        return None

    monkeypatch.setattr(route, "require_owner_dashboard_request", owner)
    monkeypatch.setattr(
        "kiro_crew.dashboard.crewmate_worker_reload.schedule_reload_workers",
        lambda state, member: scheduled.append(member),
    )

    async def go():
        app = web.Application()
        app["state"] = SimpleNamespace(
            push_refresh=lambda *_a: None, sessions=None, _agent_folder_signatures={}
        )
        app[route._SERVICE] = _Service()
        app.router.add_put("/api/agents/{name}/capabilities", route.api_member_capabilities)
        async with TestClient(TestServer(app)) as client:
            resp = await client.put("/api/agents/scout/capabilities", json={"operations": []})
            assert resp.status == 200, await resp.text()

    asyncio.run(go())
    assert scheduled == ["scout"]


# ── an applied capabilities card wakes its crewmate ──


def _complete(monkeypatch, kind, params):
    from kiro_crew.dashboard import goal_setup
    from kiro_crew.dashboard.handlers import change_cards

    nudged: list[tuple[str, str]] = []
    store = SimpleNamespace(complete_apply=lambda rec, **kw: None)
    monkeypatch.setattr(change_cards, "card_store_for", lambda state: store)

    async def read_state(*a, **k):
        return {}

    monkeypatch.setattr(change_cards.cards, "read_state", read_state)
    monkeypatch.setattr(change_cards.cards, "after_shows_the_write", lambda *a: True)
    monkeypatch.setattr(catalog, "applied_write_count", lambda *a: 1)
    monkeypatch.setattr(catalog, "build_undo", lambda *a: (None, "x"))
    monkeypatch.setattr(
        goal_setup,
        "schedule_capabilities_nudge",
        lambda s, k, t, *, card_member: nudged.append(("caps", k, card_member)),
    )
    rec = {
        "id": "c1",
        "kind": kind,
        "params": params,
        "before": {},
        "evidence": [],
        "plan": {"apply": []},
        "slot_key": "member-scout",
        "session_key": "dashboard:member-scout",
        "title": "t",
    }
    asyncio.run(change_cards._complete(SimpleNamespace(app={"state": None}), rec, partial=False))
    return nudged


def test_an_applied_capabilities_card_wakes_its_crewmate(monkeypatch):
    """``request_capabilities``' own card: its kind and its nudge."""
    got = _complete(monkeypatch, catalog.KIND_CREWMATE_CAPABILITIES, {"member": "scout"})
    assert got == [("caps", "member-scout", "scout")]
    # A crewmate update wakes nobody.
    other = {"name": "scout", "fields": {"model": "x"}}
    assert _complete(monkeypatch, catalog.KIND_CREWMATE_UPDATE, other) == []
    text = crewmate_prompts.text("goal_setup.capabilities_added")
    assert "SAME worker" in text and "session_send" in text and "session_create" not in text


def test_a_turn_that_starts_inside_the_teardown_leaves_the_reload_owed(reloads, monkeypatch):
    """The fast probe said idle, the teardown's own check saw a turn: owed, not done."""
    from kiro_crew.dashboard import chat_handlers

    async def refused(state, slot, name, **_kw):
        return web.json_response({"code": "turn_in_flight"}, status=409)

    monkeypatch.setattr(chat_handlers, "reload_slot_session", refused)
    state = _state("w1")
    slot = state._slots["w1"]
    assert asyncio.run(reload_mod.reload_if_idle(state, slot)) == reload_mod.BUSY
    assert reload_mod.is_owed(state, slot) is True


# ── the edges: a replaced slot, a failed or refused reload, the roster read ──


def test_a_slot_replaced_under_the_same_key_is_gone(reloads):
    state = _state("w1")
    stale = _Slot("w1")
    assert asyncio.run(reload_mod.reload_if_idle(state, stale)) == reload_mod.GONE
    assert reloads == []


def test_a_reload_that_raises_or_is_refused_leaves_nothing_owed(reloads, monkeypatch):
    from kiro_crew.dashboard import chat_handlers

    state = _state("w1")
    slot = state._slots["w1"]

    async def broken(*_a, **_k):
        raise RuntimeError("teardown failed")

    monkeypatch.setattr(chat_handlers, "reload_slot_session", broken)
    assert asyncio.run(reload_mod.reload_if_idle(state, slot)) == reload_mod.GONE

    async def refused(*_a, **_k):
        return web.json_response({"code": "forbidden"}, status=403)

    monkeypatch.setattr(chat_handlers, "reload_slot_session", refused)
    assert asyncio.run(reload_mod.reload_if_idle(state, slot)) == reload_mod.GONE
    assert reload_mod.is_owed(state, slot) is False


def test_a_queued_message_counts_as_busy(reloads):
    state = _state("w1")
    slot = state._slots["w1"]
    slot._queue.append({"text": "next"})
    assert asyncio.run(reload_mod.reload_if_idle(state, slot)) == reload_mod.BUSY
    assert reloads == [] and reload_mod.is_owed(state, slot)


def test_a_queued_notice_keeps_no_idle_worker_from_its_reload(reloads):
    """It waits for the next message, so a reload owed for its turn's end would wait too."""
    from kiro_crew.dashboard.chat_utils_injected_rows import AUTOMATION_NOTICE_KIND

    state = _state("w1")
    slot = state._slots["w1"]
    notice = {"text": "[Automation notice] x", "kind": AUTOMATION_NOTICE_KIND}
    slot._queue.append(notice)
    assert asyncio.run(reload_mod.reload_if_idle(state, slot)) == reload_mod.RELOADED
    assert reloads == [("w1", slot)] and slot._queue == [notice]


def test_the_workers_of_a_crewmate_are_its_own_worker_records(monkeypatch):
    from kiro_crew import execution_context
    from kiro_crew.config import loader
    from kiro_crew.dashboard import chat_utils
    from kiro_crew.mate_worker import MATE_WORKER_AGENT

    state = _state("mine", "theirs", "chat", "broken", "none")
    records = {
        "mine": SimpleNamespace(template_id=MATE_WORKER_AGENT, member_id="m-scout"),
        "theirs": SimpleNamespace(template_id=MATE_WORKER_AGENT, member_id="m-briar"),
        "chat": SimpleNamespace(template_id="kirocrew", member_id="m-scout"),
        "none": None,
    }

    def read(key):
        if key == "broken":
            raise OSError("unreadable record")
        return records[key]

    roster = SimpleNamespace(
        agents={"Scout": SimpleNamespace(member_id="m-scout"), "Nemo": SimpleNamespace()}
    )
    monkeypatch.setattr(loader.KiroCrewConfig, "load", classmethod(lambda cls: roster))
    monkeypatch.setattr(chat_utils, "slot_history_key", lambda slot: slot.key)
    monkeypatch.setattr(execution_context, "read_session_execution", read)
    assert reload_mod._workers_of(state, "Scout") == [state._slots["mine"]]
    # No member id, or no record: no workers.
    assert reload_mod._workers_of(state, "Nemo") == []
    assert reload_mod._workers_of(state, "Ghost") == []


def test_an_unreadable_roster_reloads_nobody(monkeypatch):
    def unreadable(*_a):
        raise OSError("config unreadable")

    monkeypatch.setattr(reload_mod, "_workers_of", unreadable)
    assert asyncio.run(reload_mod.reload_workers(_state("w1"), "Scout")) == {}


def test_the_scheduled_reload_runs_as_a_task_and_is_tracked(reloads, monkeypatch):
    state = _state("w1")
    monkeypatch.setattr(reload_mod, "_workers_of", lambda st, member: [st._slots["w1"]])
    # Nothing to do without a state, a crewmate, or a running loop.
    assert reload_mod.schedule_reload_workers(None, "Scout") is None
    assert reload_mod.schedule_reload_workers(state, "") is None
    assert reload_mod.schedule_reload_workers(state, "Scout") is None

    async def go():
        task = reload_mod.schedule_reload_workers(state, "Scout")
        assert task is not None and task in state._crewmate_reload_tasks
        return await task

    assert asyncio.run(go()) == {"w1": reload_mod.RELOADED}
    assert state._crewmate_reload_tasks == set()


def test_a_worker_busy_through_every_retry_stays_owed(reloads, monkeypatch):
    state = _state("w1")
    slot = state._slots["w1"]
    state.sessions.providers["dashboard_w1"].busy = True
    tries: list[str] = []
    real = reload_mod.reload_if_idle

    async def counted(st, sl, **kw):
        tries.append(sl.key)
        return await real(st, sl, **kw)

    monkeypatch.setattr(reload_mod, "reload_if_idle", counted)
    reload_mod._mark(state, slot, True)
    # Outside a loop the turn end schedules nothing.
    reload_mod.note_turn_end(state, slot)
    assert tries == []

    async def go():
        reload_mod.note_turn_end(state, slot)
        await asyncio.wait_for(
            asyncio.gather(*list(state._crewmate_reload_tasks)), FALLBACK_TIMEOUT_SECS
        )

    asyncio.run(go())
    assert tries == ["w1"] * reload_mod.RETRIES
    assert reloads == [] and reload_mod.is_owed(state, slot)


# ── one owed reload runs once, however many turn ends start a try ──


@pytest.fixture
def notices(reloads, monkeypatch):
    """The notice row each teardown writes, in order: one row per teardown."""
    from kiro_crew.dashboard import chat_handlers

    seen: list[str] = []
    fake = chat_handlers.reload_slot_session

    async def noting(state, slot, name, **kw):
        response = await fake(state, slot, name, **kw)
        if response.status < 400:
            seen.append(kw["notice"])
        return response

    monkeypatch.setattr(chat_handlers, "reload_slot_session", noting)
    return seen


def _two_turn_ends_then_idle(state, slot, provider):
    async def go():
        # Turn 1 ends while the chat is still busy (its queued message runs
        # next), then turn 2 ends inside the first retry's window.
        reload_mod.note_turn_end(state, slot)
        reload_mod.note_turn_end(state, slot)
        provider.busy = False
        await asyncio.wait_for(
            asyncio.gather(*list(state._crewmate_reload_tasks)), FALLBACK_TIMEOUT_SECS
        )

    asyncio.run(go())


def test_a_reload_owed_across_two_turn_ends_runs_once(notices):
    state = _state("bot")
    slot = state._slots["bot"]
    provider = state.sessions.providers["dashboard_bot"]
    told: list[str] = []
    provider.busy = True
    outcome = asyncio.run(
        reload_mod.reload_if_idle(
            state, slot, notice="app tools", on_reloaded=lambda: told.append("told")
        )
    )
    assert outcome == reload_mod.BUSY

    _two_turn_ends_then_idle(state, slot, provider)

    assert notices == ["app tools"], f"the chat was torn down {len(notices)} times: {notices}"
    assert told == ["told"]
    assert reload_mod.is_owed(state, slot) is False


def test_the_follow_up_queued_by_the_reload_owes_no_second_reload(notices):
    """The Bot-chat follow-up queues a row right after the reload; a second turn end's
    retry must not take that for a new reload owed with the worker-capabilities
    default text."""
    state = _state("bot")
    slot = state._slots["bot"]
    provider = state.sessions.providers["dashboard_bot"]
    provider.busy = True
    outcome = asyncio.run(
        reload_mod.reload_if_idle(
            state,
            slot,
            notice="app tools",
            on_reloaded=lambda: slot._queue.append({"text": "app tools"}),
        )
    )
    assert outcome == reload_mod.BUSY

    _two_turn_ends_then_idle(state, slot, provider)

    assert notices == ["app tools"]
    assert reload_mod.is_owed(state, slot) is False, getattr(state, reload_mod.OWED_ATTR)


def test_a_direct_reload_while_the_retry_waits_leaves_the_retry_nothing(notices):
    """A second change reloads the idle chat directly before the turn-end retry's
    first try: the retry finds nothing owed and tears nothing down again."""
    state = _state("bot")
    slot = state._slots["bot"]
    provider = state.sessions.providers["dashboard_bot"]
    provider.busy = True
    assert asyncio.run(reload_mod.reload_if_idle(state, slot, notice="first")) == reload_mod.BUSY

    async def go():
        reload_mod.note_turn_end(state, slot)
        provider.busy = False
        # The fake teardown never yields, so this reload runs before the
        # retry's first try.
        assert await reload_mod.reload_if_idle(state, slot, notice="second") == reload_mod.RELOADED
        await asyncio.wait_for(
            asyncio.gather(*list(state._crewmate_reload_tasks)), FALLBACK_TIMEOUT_SECS
        )

    asyncio.run(go())

    assert notices == ["second"], f"the chat was torn down {len(notices)} times: {notices}"
    assert reload_mod.is_owed(state, slot) is False


def test_a_retry_whose_reload_fails_leaves_it_owed_with_what_it_was_asked(reloads, monkeypatch):
    from kiro_crew.dashboard import chat_handlers

    async def refused(*_a, **_k):
        return web.json_response({"code": "forbidden"}, status=403)

    state = _state("w1")
    slot = state._slots["w1"]
    state.sessions.providers["dashboard_w1"].busy = True
    told: list[str] = []

    def asked() -> None:
        told.append("x")

    assert asyncio.run(reload_mod.reload_if_idle(state, slot, notice="n", on_reloaded=asked)) == (
        reload_mod.BUSY
    )
    state.sessions.providers["dashboard_w1"].busy = False
    monkeypatch.setattr(chat_handlers, "reload_slot_session", refused)

    async def go():
        reload_mod.note_turn_end(state, slot)
        await asyncio.wait_for(
            asyncio.gather(*list(state._crewmate_reload_tasks)), FALLBACK_TIMEOUT_SECS
        )

    asyncio.run(go())
    assert told == []
    assert getattr(state, reload_mod.OWED_ATTR) == {"w1": ("n", asked)}


@pytest.mark.parametrize("then", ["another change", "a direct reload"])
def test_a_later_change_keeps_what_an_owed_reload_tells(reloads, runtime_fabric_on, then) -> None:
    """A grant's notice is told by its reload alone; a capability save asks for one too."""
    state = _state("w1")
    slot = state._slots["w1"]
    provider = state.sessions.providers["dashboard_w1"]
    provider.busy = True
    told: list[str] = []

    async def go() -> None:
        await reload_mod.reload_if_idle(state, slot, on_reloaded=lambda: told.append("grant"))
        if then == "another change":
            await reload_mod.reload_if_idle(state, slot)
            await reload_mod.reload_if_idle(state, slot, on_reloaded=lambda: told.append("app"))
        provider.busy = False
        await reload_mod.reload_if_idle(state, slot)

    asyncio.run(go())
    assert told == (["grant", "app"] if then == "another change" else ["grant"])
    assert reload_mod.is_owed(state, slot) is False


@pytest.mark.parametrize("job", [True, False], ids=["job stopped", "no job"])
@pytest.mark.parametrize("when", ["idle", "turn end"])
def test_a_chat_whose_job_the_reload_stopped_gets_one_turn_that_names_it(
    reloads, monkeypatch, when, job
):
    """Its agent ended the turn to wait for the job, whose end never comes."""
    from kiro_crew.agent_sdk import background_tasks as bt
    from kiro_crew.dashboard import background_tasks as dash_bt
    from kiro_crew.dashboard import chat_handlers, interrupted_job_turns

    woken: list[tuple[str, list]] = []
    monkeypatch.setattr(
        interrupted_job_turns,
        "wake_after_reload",
        lambda state, slot, jobs: woken.append((slot.key, list(jobs))),
    )
    monkeypatch.setattr(bt, "STORE", bt.BackgroundTaskStore())
    state = _state("w1")
    slot = state._slots["w1"]
    state.sessions.providers["dashboard_w1"].busy = when == "turn end"
    dash_bt._registry(state)["sid_by_slot"]["w1"] = "sid"
    if job:
        bt.STORE.upsert("sid", bt.BACKEND_KAS, "j1", status=bt.STATUS_RUNNING, description="tests")
    fake = chat_handlers.reload_slot_session

    async def teardown(*args, **kwargs):
        response = await fake(*args, **kwargs)
        bt.STORE.forget("sid")  # the jobs go with the session
        return response

    monkeypatch.setattr(chat_handlers, "reload_slot_session", teardown)

    async def go():
        first = await reload_mod.reload_if_idle(state, slot)
        if when == "turn end":
            assert first == reload_mod.BUSY and woken == []
            state.sessions.providers["dashboard_w1"].busy = False
            reload_mod.note_turn_end(state, slot)
            await asyncio.wait_for(
                asyncio.gather(*state._crewmate_reload_tasks), FALLBACK_TIMEOUT_SECS
            )

    asyncio.run(go())
    assert reloads == [("w1", slot)]
    assert woken == [("w1", [("j1", "tests")] if job else [])]


@pytest.mark.parametrize("ends", ["before", "in the locks", "unread"])
@pytest.mark.parametrize("wake", [True, False], ids=["its turn comes", "no turn comes"])
def test_a_reload_waits_for_the_turn_that_reads_an_ended_job(reloads, monkeypatch, wake, ends):
    """The job has ended and its turn is still to start, or waits unread: a teardown now
    would lose the result. The job can end while the reset waits for its lock. The reload
    runs once that turn has ended, or once none can come any more."""
    from kiro_crew.agent_sdk import background_tasks as bt
    from kiro_crew.dashboard import interrupted_job_turns

    monkeypatch.setattr(interrupted_job_turns, "wake_after_reload", lambda *_a: None)
    monkeypatch.setattr(bt, "provider_session", lambda provider: ("sid", bt.BACKEND_KAS))
    due = {"now": ends != "in the locks"}

    def wake_may_follow(sid):
        return sid == "sid" and due["now"] and ends != "unread"

    monkeypatch.setattr(bt, "STORE", SimpleNamespace(wake_may_follow=wake_may_follow))
    state = _state("w1")
    slot = state._slots["w1"]
    if ends == "unread":
        state.sessions.providers["dashboard_w1"].agent_turn_pending = lambda: due["now"]
    timers: list[tuple] = []

    def running_jobs(_state, _key):
        due["now"] = True  # the job ends after the last probe before the reset
        return []

    if ends == "in the locks":
        monkeypatch.setattr(interrupted_job_turns, "running_jobs", running_jobs)

    async def go():
        loop = asyncio.get_running_loop()
        real = loop.call_later

        def call_later(delay, callback, *args, **kwargs):
            if delay == bt.WAKE_GRACE_SECS:
                timers.append((callback, args))
                return None
            return real(delay, callback, *args, **kwargs)

        monkeypatch.setattr(loop, "call_later", call_later)
        assert await reload_mod.reload_if_idle(state, slot) == reload_mod.BUSY
        assert await reload_mod.reload_if_idle(state, slot) == reload_mod.BUSY
        assert reloads == [] and reload_mod.is_owed(state, slot)
        assert len(timers) == 1, "one timer per chat, however many callers ask"
        monkeypatch.setattr(interrupted_job_turns, "running_jobs", lambda *_a: [])
        due["now"] = False
        if wake:
            reload_mod.note_turn_end(state, slot)
        else:
            callback, args = timers[0]
            callback(*args)
        await asyncio.wait_for(asyncio.gather(*state._crewmate_reload_tasks), FALLBACK_TIMEOUT_SECS)

    asyncio.run(go())
    assert reloads == [("w1", slot)]
    assert not reload_mod.is_owed(state, slot)


@pytest.mark.parametrize("caller", ["direct", "workers", "turn end", "apply", "app tools"])
def test_issue_56763_a_reload_that_was_asked_for_does_not_wait_for_a_background_job(
    reloads, monkeypatch, caller
):
    from kiro_crew import bot_chat_app_tools as tools
    from kiro_crew.channel_host import boot

    monkeypatch.setattr("kiro_crew.dashboard.background_tasks.jobs_held", lambda provider: True)
    state = _state("w1")
    slot = state._slots["w1"]
    state.get_slot = lambda key: slot
    monkeypatch.setattr(reload_mod, "_workers_of", lambda st, member: [slot])
    monkeypatch.setattr(tools, "_live_slot", lambda st, slug: slot)

    async def ask():
        if caller == "direct":
            return await reload_mod.reload_if_idle(state, slot)
        if caller == "workers":
            return await reload_mod.reload_workers(state, "Scout")
        if caller == "apply":
            return await boot._reload_chat(SimpleNamespace(dashboard_state=state), "dashboard:w1")
        if caller == "app tools":
            return await tools.reload_bot_chats(state, ["w1"])
        reload_mod._mark(state, slot, True)
        reload_mod.note_turn_end(state, slot)
        return await asyncio.wait_for(
            asyncio.gather(*state._crewmate_reload_tasks), FALLBACK_TIMEOUT_SECS
        )

    asyncio.run(ask())
    assert reloads == [("w1", slot)] and not reload_mod.is_owed(state, slot)
