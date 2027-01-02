"""The Ask Kiro Crew panel's next chat is made and started when the person chooses New.

What these tests pin, through the panel's own routes: the chat is in no list until an ask
takes it, that ask starts no second session, there is one at a time, and it is closed when
what it was made with changed, when nobody used it, or when no session came of it. One that
nobody used leaves no record of itself.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state
from dashboard_owner_helpers import as_owner

import kiro_crew.dashboard.chat_runner  # noqa: F401 - binds the chat-turn names
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard import (
    dashboard_persistence,
    desktop_chat_defaults,
    desktop_next_chat,
    late_press,
    mode_scope,
    ready_worker,
)
from kiro_crew.dashboard.chat import api_chat_slots_model
from kiro_crew.dashboard.chat_persistence import save_all_slots_to_history
from kiro_crew.dashboard.chat_turn.model_fallback import _settle_session_model
from kiro_crew.dashboard.handlers import computer_use_desktop_agent as desk
from kiro_crew.dashboard.session_control_parts.target_authorization import _resolve_slot
from kiro_crew.model_registry import ASK_PANEL_MODEL
from kiro_crew.providers.acp import AcpProvider
from kiro_crew.shared_crew.host_hooks import ensure_slot_recorded
from kiro_crew.start_priority import StartPriority
from kiro_crew.testing.wait import async_wait_until, await_until

SUMMON, ASK = f"{desk.PATH}/summon", f"{desk.PATH}/ask"
MODEL = "/api/chat/slots/model"
SWITCH = "kiro_crew.dashboard.chat_handlers._try_live_model_switch"


class _Panel:
    """The panel's routes over a real state. A session start is recorded and ended by hand."""

    def __init__(self, state: Any, app: web.Application, client: TestClient) -> None:
        self.state, self.client = state, client
        self.agent = desk.desktop_agent_for(app)
        self.starts: list[tuple[Any, dict[str, Any]]] = []
        self.live: set[str] = set()
        self.asked = 0
        state.sessions.has_session = lambda key: key in self.live

    def start(self, _state: Any, slot: Any, **how: Any) -> Any:
        self.starts.append((slot, how))
        slot._eager_spawn_task = asyncio.get_running_loop().create_future()
        return slot._eager_spawn_task

    async def ended(self, *, with_session: bool) -> None:
        """The newest start ends."""
        slot, how = self.starts[-1]
        if with_session:
            # A start writes the first line of the transcript.
            assert await ensure_slot_recorded(self.state, slot, extra={"mode": slot.mode})
            self.live.add(f"dashboard:{slot.key}")
        slot._eager_spawn_task.set_result(None)
        how["on_ended"](None)
        await self.settled()

    async def settled(self) -> None:
        await async_wait_until(lambda: not self.agent._pushes, describe=lambda: "background work")

    async def summon(self, *, new: bool) -> None:
        answer = await self.client.post(SUMMON, json={"new": new})
        assert answer.status == 200, await answer.text()
        await self.settled()

    async def ask(self, *, new: bool = True, waits: bool = False, status: int = 200) -> Any:
        self.asked += 1  # an ask with the id of one before is that one, sent again
        body = {"send_id": f"desktop-{self.asked}", "new": new, "waits": waits}
        answer = await self.client.post(ASK, json=body)
        assert answer.status == status, await answer.text()
        await self.settled()
        return self.state._slots[(await answer.json())["slot"]] if status == 200 else None

    def listed(self) -> set[str]:
        """What a list shows, and what a restart opens again."""
        rows = {row["key"] for row in self.state.serialize_slots()}
        tabs = {name for name, _ in dashboard_persistence.persistent_tabs(self.state)}
        assert rows == tabs
        return rows


@pytest.fixture
def basis(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The policy's generation and the config object in force, held still."""
    cfg = KiroCrewConfig()
    now: dict[str, Any] = {"generation": 1, "config": cfg, "stamp": (0.0, 0), "on": True}
    monkeypatch.setattr(
        "kiro_crew.platform.governance_profiles.governance_answer_generation",
        lambda: now["generation"],
    )
    monkeypatch.setattr("kiro_crew.config.live.snapshot", lambda: now["config"])
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda _cls: cfg))
    monkeypatch.setattr(desk, "preview_on", lambda *_a: True)
    monkeypatch.setattr(desk, "_computer_use_on", lambda: now["on"])
    monkeypatch.setattr(
        desk, "read_facts", lambda: desk.Facts(computer_use_on=now["on"], preview=True)
    )
    monkeypatch.setattr(desk, "_read_front_app", AsyncMock(return_value=None))
    monkeypatch.setattr("kiro_crew.sel.sel_is_warm", lambda: True)
    return now


@pytest_asyncio.fixture
async def panel(tmp_path, basis, monkeypatch: pytest.MonkeyPatch):
    state = _make_state(tmp_path)
    state.sessions.active_providers.return_value = []
    state.sessions._fold_key = lambda key: key
    state.sessions.prestart_stamp = lambda: basis["stamp"]
    app = web.Application()
    app["state"] = state
    app.router.add_post(SUMMON, desk.api_desktop_agent_summon)
    app.router.add_post(ASK, desk.api_desktop_agent_ask)
    app.router.add_post(MODEL, api_chat_slots_model)
    desk.bind_desktop_agent(app, is_macos=lambda: True)
    async with TestClient(TestServer(as_owner(app))) as client:
        panel = _Panel(state, app, client)
        monkeypatch.setattr("kiro_crew.dashboard.chat_runner.schedule_eager_spawn", panel.start)
        yield panel


@pytest.mark.asyncio
async def test_the_chat_new_opens_is_started_before_its_question_and_taken_by_it(panel):
    first = await panel.ask()
    await panel.summon(new=True)
    ((slot, how),) = panel.starts
    assert how["start_priority"] is StartPriority.FOREGROUND and how["debounce"] == 0.0
    # Open, and in no list: the panel stays on the chat it had.
    assert slot.key in panel.state._slots and panel.listed() == {first.key}
    assert panel.agent.current_slot() is first
    await panel.ended(with_session=True)
    await panel.summon(new=True)
    assert len(panel.starts) == 1, "a second New uses the same chat"

    assert await panel.ask() is slot
    assert panel.listed() == {first.key, slot.key} and panel.agent.current_slot() is slot
    assert len(panel.starts) == 1 and not panel.state._ready_workers
    await panel.summon(new=True)
    assert len(panel.starts) == 2, "and the next New gets one of its own"


@pytest.mark.asyncio
async def test_the_first_chat_is_started_ahead_and_a_chat_in_use_as_before(panel, monkeypatch):
    ahead = AsyncMock()
    monkeypatch.setattr(desk, "_start_ahead", ahead)
    await panel.summon(new=False)
    ((slot, _how),) = panel.starts
    assert await panel.ask(new=False) is slot and not ahead.await_count
    await panel.summon(new=False)
    assert ahead.await_count == 1 and len(panel.starts) == 1


def _press_for_every_chat(panel: _Panel, _basis: dict[str, Any]) -> None:
    late_press.modes_for_every_chat(panel.state)[late_press.arrive()] = False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [
        lambda _panel, basis: basis.update(config=KiroCrewConfig()),
        lambda _panel, basis: basis.update(generation=2),
        lambda _panel, basis: basis.update(stamp=(1.0, 0)),
        lambda _panel, basis: basis.update(stamp=(0.0, 1)),
        _press_for_every_chat,
    ],
    ids=["config", "policy", "account", "mcp", "a-mode-for-every-chat"],
)
@pytest.mark.parametrize("when", ["at-the-ask", "in-its-last-wait", "before-it"])
async def test_a_chat_made_with_something_else_is_closed_and_not_taken(
    panel, basis, change, when, monkeypatch
):
    await panel.summon(new=True)
    ((slot, _how),) = panel.starts
    await panel.ended(with_session=True)
    usable, waits = desktop_next_chat.usable, []

    async def refusal(*_args: Any) -> None:
        if waits and waits.pop():  # the ask saw a chat it may take, and waits once more
            change(panel, basis)

    def noted(agent: Any) -> bool:
        may = usable(agent)
        waits.append(may)
        return may

    if when == "in-its-last-wait":
        monkeypatch.setattr(desk, "_preview_refusal", refusal)
        monkeypatch.setattr(desktop_next_chat, "usable", noted)
    else:
        change(panel, basis)
    if when == "before-it":
        await desktop_next_chat._judge(panel.agent, panel.agent.next_chat)
    else:
        assert await panel.ask() is not slot
    assert slot.key not in panel.state._slots
    assert panel.agent.next_chat is None and not panel.state._ready_workers


@pytest.mark.asyncio
async def test_a_chat_nobody_used_goes_after_a_while(panel, monkeypatch):
    await panel.summon(new=True)
    ((slot, _how),) = panel.starts
    await panel.ended(with_session=True)
    kept = panel.agent.next_chat
    await desktop_next_chat._judge(panel.agent, kept)
    assert panel.agent.next_chat is kept and slot.key in panel.state._slots
    kept.wanted_at -= desktop_next_chat.KEPT_SECS
    await desktop_next_chat._judge(panel.agent, kept)
    assert panel.agent.next_chat is None and slot.key not in panel.state._slots
    # An agent can revive every chat this names, one nobody ever used as well.
    assert panel.state.conversation_log.newest_session_stems(10) == ([], False)


@pytest.mark.asyncio
async def test_a_gateway_that_stops_keeps_no_record_of_it(panel):
    await panel.summon(new=True)
    await panel.ended(with_session=True)
    used = await panel.ask()
    await panel.summon(new=True)
    await panel.ended(with_session=True)
    save_all_slots_to_history(panel.state)
    log = panel.state.conversation_log
    assert [stem for stem, _ in log.newest_session_stems(10)[0]] == [f"dashboard_{used.key}"]


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["notice", "error"])
@pytest.mark.parametrize("asked", [True, False], ids=["at-the-ask", "before-it"])
async def test_a_row_the_gateway_wrote_does_not_leave_it_open(panel, basis, role, asked):
    """Nobody asked it anything, so it is no chat of the person's."""
    await panel.summon(new=True)
    ((slot, _how),) = panel.starts
    await panel.ended(with_session=True)
    slot.append(role, "An MCP server changed.", "msg msg-warn")
    basis["stamp"] = (0.0, 1)
    if asked:
        assert await panel.ask() is not slot
    else:
        await desktop_next_chat._judge(panel.agent, panel.agent.next_chat)
    assert slot.key not in panel.state._slots
    assert panel.agent.next_chat is None and not panel.state._ready_workers


@pytest.mark.asyncio
async def test_a_chat_somebody_else_closes_is_in_no_list_until_it_is_gone(panel):
    await panel.summon(new=True)
    await panel.ended(with_session=True)
    kept = panel.agent.next_chat
    kept.wanted_at -= desktop_next_chat.KEPT_SECS
    kept.slot.begin_close()
    await desktop_next_chat._judge(panel.agent, kept)
    assert kept.key in panel.state._slots and panel.listed() == set()
    kept.slot.cancel_close()  # that close failed
    await desktop_next_chat._judge(panel.agent, panel.agent.next_chat)
    assert not panel.state._slots and not panel.state._ready_workers


@pytest.mark.asyncio
async def test_a_chat_a_message_reached_is_a_listed_chat_and_stays(panel):
    await panel.summon(new=True)
    await panel.ended(with_session=True)
    kept = panel.agent.next_chat
    kept.slot.append("user", "hello", "msg msg-u")
    await desktop_next_chat._judge(panel.agent, kept)
    assert panel.listed() == {kept.key} and panel.agent.next_chat is None


@pytest.mark.asyncio
async def test_a_start_that_gave_no_session_leaves_no_chat(panel):
    """The host was short of memory, or the engine did not come up: as if New started nothing."""
    await panel.summon(new=True)
    ((slot, _how),) = panel.starts
    await panel.ended(with_session=False)
    assert slot.key not in panel.state._slots and panel.agent.next_chat is None
    assert await panel.ask() is not slot


@pytest.mark.asyncio
@pytest.mark.parametrize("why", ["prestarts-off", "computer-use-off", "full", "failed"])
async def test_nothing_is_made_where_nothing_may_start(panel, basis, monkeypatch, why):
    if why == "prestarts-off":
        basis["config"].session.eager_spawn = False
    elif why == "computer-use-off":
        monkeypatch.setattr(desk, "_computer_use_on", lambda: False)
    elif why == "full":
        monkeypatch.setattr("kiro_crew.dashboard.state.MAX_LIVE_SLOTS", 0)
    else:
        monkeypatch.setattr(desk, "_new_desktop_slot", lambda *_a: int("failed"))
    await panel.summon(new=True)
    assert not panel.starts and not panel.state._slots and panel.agent.next_chat is None
    assert not panel.state._ready_workers


@pytest.mark.asyncio
@pytest.mark.parametrize("waits", [False, True], ids=["starts", "waits"])
async def test_a_question_that_was_faster_leaves_nothing_to_make(panel, waits):
    """It opened a chat of its own, so one made after it would be nobody's. Also where it waits
    for the run that goes on."""
    before = set()
    if waits:
        first = await panel.ask()
        first.task, before = asyncio.get_running_loop().create_future(), {first.key}
    async with panel.agent.next_chat_lock:
        answer = await await_until(
            asyncio.ensure_future(panel.client.post(SUMMON, json={"new": True}))
        )
        assert answer.status == 200
        body = {"send_id": "desktop-quick", "new": True, "waits": waits}
        quick = panel.client.post(ASK, json=body)
        asked = await await_until(asyncio.ensure_future(quick))
        assert asked.status == 200
    await panel.settled()
    assert panel.agent.next_chat is None and not panel.starts
    answer = await asked.json()
    assert answer.get("waits", False) is waits and panel.listed() == {answer["slot"]} | before
    panel.agent.line.clear()


@pytest.mark.asyncio
async def test_a_request_that_waits_takes_it_and_the_panel_stays_where_it_is(panel):
    first = await panel.ask()
    first.task = asyncio.get_running_loop().create_future()
    await panel.summon(new=True)
    ((slot, _how),) = panel.starts
    assert await panel.ask(waits=True) is slot
    assert len(panel.agent.line) == 1 and panel.agent.current_slot() is first
    assert panel.listed() == {first.key, slot.key} and panel.agent.next_chat is None
    panel.agent.line.clear()


@pytest.mark.asyncio
async def test_an_ask_that_is_refused_leaves_the_chat_for_the_next_one(panel):
    first = await panel.ask()
    await panel.summon(new=True)
    ((slot, _how),) = panel.starts
    first.task = asyncio.get_running_loop().create_future()
    await panel.ask(status=409)
    first.task = None
    assert panel.listed() == {first.key} and await panel.ask() is slot


@pytest.mark.asyncio
async def test_a_model_only_its_own_start_listed_is_set_on_the_running_session(panel, monkeypatch):
    switched: list[str] = []

    async def switch(_name: str, _slot: Any, _provider: Any, model: str) -> bool:
        # The look every 30 s falls into the switch: it waits, and finds nothing to close.
        look = desktop_next_chat._judge(panel.agent, panel.agent.next_chat)
        panel.agent.in_background(look)
        await asyncio.sleep(0)
        switched.append(model)
        return True

    monkeypatch.setattr(desktop_chat_defaults, "model_now", AsyncMock(return_value=("m", "low")))
    monkeypatch.setattr(SWITCH, switch)
    panel.state.sessions.try_acquire = AsyncMock(return_value=True)
    await panel.summon(new=True)
    await panel.ended(with_session=True)
    slot = await panel.ask()
    assert slot is panel.starts[0][0]
    assert switched == ["m"] and (slot.model, slot.reasoning_effort) == ("m", "low")
    panel.state.sessions.release.assert_called_once_with(f"dashboard:{slot.key}")


@pytest.mark.asyncio
@pytest.mark.parametrize("now", [("m", "low"), ("", "")], ids=["switch-failed", "not-in-the-list"])
async def test_a_chat_that_cannot_be_put_on_its_model_is_not_handed_over(panel, monkeypatch, now):
    """After a switch that failed half-way the engine may be on either model."""
    monkeypatch.setattr(desktop_chat_defaults, "model_now", AsyncMock(return_value=now))
    asked: list[Any] = []

    async def switch(*_a: Any) -> bool:
        assert not desktop_next_chat.usable(panel.agent), "nobody takes it meanwhile"
        asked.append(1)
        return False

    monkeypatch.setattr(SWITCH, switch)
    panel.state.sessions.try_acquire = AsyncMock(return_value=True)
    await panel.summon(new=True)
    await panel.ended(with_session=True)
    assert len(asked) == bool(now[0]) and panel.agent.next_chat is None
    assert not panel.state._slots and not panel.state._ready_workers


@pytest.mark.asyncio
async def test_a_question_while_the_model_is_settled_does_not_run_on_the_default(
    panel, monkeypatch
):
    """The list is there by then, so a chat opened as before has the panel's model."""
    known = asyncio.Event()

    async def model_now(*_a: Any) -> None:
        await known.wait()

    monkeypatch.setattr(desktop_chat_defaults, "model_now", model_now)
    await panel.summon(new=True)
    ((slot, how),) = panel.starts
    panel.live.add(f"dashboard:{slot.key}")
    how["on_ended"](None)
    quick = panel.client.post(ASK, json={"send_id": "desktop-quick", "new": True})
    try:
        answer = await await_until(asyncio.ensure_future(quick))
    finally:
        known.set()
    assert (await answer.json())["slot"] != slot.key
    await panel.settled()
    assert slot.key not in panel.state._slots


@pytest.mark.asyncio
@pytest.mark.parametrize("ended", [False, True], ids=["before-its-start-ended", "after-it"])
async def test_the_turn_sets_a_model_that_the_start_could_not(panel, basis, monkeypatch, ended):
    """A question before the start ended has the chat by then, so nothing settled its model."""
    basis["config"].agent.role_efforts = {"ask_panel": "high"}
    listed: list[str] = []
    monkeypatch.setattr(desktop_chat_defaults, "_recorded", lambda _backend: listed)
    monkeypatch.setattr(SWITCH, switch := AsyncMock(return_value=True))
    panel.state.sessions.try_acquire = AsyncMock(return_value=True)
    await panel.summon(new=True)
    listed.append(ASK_PANEL_MODEL)
    if ended:
        await panel.ended(with_session=True)
    slot = await panel.ask()
    if not ended:
        await panel.ended(with_session=True)
    assert slot is panel.starts[0][0] and switch.await_count == ended
    session = MagicMock(spec=AcpProvider, capabilities=capabilities_for(""))
    session.client = SimpleNamespace(backend="", set_model=AsyncMock())
    session.change_effort.return_value = False  # it takes no level, so the turn has none to note
    await _settle_session_model(
        slot,
        session,
        "acp",
        "Turn off the kitchen light.",
        is_new=True,
        resumed=False,
        _is_refusal_retry_turn=False,
        _synthetic_recovery_turn=False,
    )
    assert (slot.model, slot.reasoning_effort) == (ASK_PANEL_MODEL, "high")
    assert switch.await_count == ended and session.client.set_model.await_count == (not ended)


@pytest.mark.asyncio
async def test_a_create_from_a_chat_that_is_gone_does_not_get_it(panel):
    await panel.summon(new=True)
    kept = panel.agent.next_chat
    assert await ready_worker.take(panel.state, "dashboard:gone", "", {}) is None
    assert panel.agent.next_chat is kept and desktop_next_chat.usable(panel.agent)


@pytest.mark.asyncio
async def test_what_is_done_to_all_chats_or_to_a_title_passes_it_over(panel):
    first = await panel.ask()
    await panel.summon(new=True)
    ((slot, _how),) = panel.starts
    before = slot.model
    panel.state.sessions.reset = AsyncMock()
    answer = await panel.client.post(MODEL, json={"model": "claude-opus-4.8"})
    assert (await answer.json())["switched"] == [first.key] and slot.model == before
    assert first.display_title == slot.display_title
    assert _resolve_slot(panel.state, slot.display_title) is first
    assert mode_scope.all_chats_targets(panel.state) == [first]


@pytest.mark.asyncio
async def test_a_second_new_starts_again_when_the_engine_is_gone(panel):
    """Another chat's start took its place on a host short of memory."""
    await panel.summon(new=True)
    await panel.ended(with_session=True)
    panel.live.clear()
    await panel.summon(new=True)
    (gone, _), (slot, _) = panel.starts
    assert gone.key not in panel.state._slots and await panel.ask() is slot


@pytest.mark.asyncio
async def test_a_close_that_failed_keeps_the_chat_out_of_the_lists_and_is_tried_again(
    panel, monkeypatch
):
    await panel.summon(new=True)
    await panel.ended(with_session=True)
    kept = panel.agent.next_chat
    kept.wanted_at -= desktop_next_chat.KEPT_SECS
    close = "kiro_crew.dashboard.chat_handlers.close_slot"
    with monkeypatch.context() as broken:
        broken.setattr(close, AsyncMock(side_effect=OSError("no space left")))
        await desktop_next_chat._judge(panel.agent, kept)
        earlier = kept.timer
        await desktop_next_chat._judge(panel.agent, kept)
    assert earlier.cancelled() and not kept.timer.cancelled()
    assert kept.key in panel.state._slots and panel.listed() == set()
    await desktop_next_chat._judge(panel.agent, panel.agent.next_chat)
    assert not panel.state._slots and not panel.state._ready_workers


@pytest.mark.asyncio
async def test_the_open_tab_snapshot_never_has_it_while_it_is_made(panel, monkeypatch):
    """The snapshot is taken on a thread of its own, at any moment."""
    make, seen = desk._new_desktop_slot, []

    def made(*args: Any) -> Any:
        slot = make(*args)
        seen.append(panel.listed())
        return slot

    monkeypatch.setattr(desk, "_new_desktop_slot", made)
    await panel.summon(new=True)
    assert seen == [set()] and panel.starts


def test_a_chat_closed_while_the_snapshot_is_taken_is_not_in_it(monkeypatch):
    slots = {"chat-1": SimpleNamespace(), "chat-2": SimpleNamespace()}

    def closed_meanwhile(_owner: Any) -> frozenset[str]:
        del slots["chat-2"]
        return frozenset()

    monkeypatch.setattr(dashboard_persistence, "unlisted_ready_workers", closed_meanwhile)
    tabs = dashboard_persistence.persistent_tabs(SimpleNamespace(_slots=slots))
    assert [name for name, _ in tabs] == ["chat-1"]


def test_a_conductors_ready_worker_and_the_panels_chat_are_unlisted_side_by_side():
    worker = SimpleNamespace(key="chat-2", before=frozenset())
    kept = SimpleNamespace(key="chat-3")
    state = SimpleNamespace(_ready_workers={"chat-1": worker, desktop_next_chat._HOLDER: kept})
    assert ready_worker.unlisted(state) == {"chat-2", "chat-3"}
