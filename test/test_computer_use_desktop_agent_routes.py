"""The desktop agent's nine routes: the machine owner alone, on macOS, then the panel's moves.

Every route refuses the Computer Use shim's internal credential, then an app token,
then anyone the owner gate refuses (another dashboard session, a Shared Crew teammate
by path), and answers 404 off macOS. Ask seats the ``[Desktop agent request]`` entry on
the desktop chat and sets the run going; stop, pause and resume move the hold; a panel
mark records the panel's own input; every change pushes one state frame to the host
owner's sockets. Every refusal names its ``code``. The handlers run behind a
stand-in middleware that publishes the claims ``token_auth`` would, the real owner
predicate decides, and the hold runs on fakes whose poll never starts.
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import inspect
import threading
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request
from teammate_caller import enable_teammates, publish_teammate

from kiro_crew import crew_pause, platform_compat
from kiro_crew.computer_use import desktop_agent, policy
from kiro_crew.computer_use.desktop_agent import hold as hold_mod
from kiro_crew.computer_use.desktop_agent import identity
from kiro_crew.computer_use.types import AppRef
from kiro_crew.computer_use.types_tools import TOOL_CLICK, TOOL_TYPE_TEXT
from kiro_crew.config.section_builders import _build_computer_use_config
from kiro_crew.config.sections_computer_use import ComputerUseDesktopAgentConfig
from kiro_crew.dashboard import desktop_run
from kiro_crew.dashboard.chat_utils_slots import effective_session_key
from kiro_crew.dashboard.handlers import computer_use_desktop_agent as mod
from kiro_crew.dashboard.handlers import computer_use_settings_window as settings_window
from kiro_crew.dashboard.state_parts.chat_slot import _ChatSlot
from kiro_crew.dashboard.state_parts.slot_directory import SlotOrigin, request_slot_origin
from kiro_crew.decisions import gate
from kiro_crew.decisions.provider import Capabilities
from kiro_crew.shared_crew.teammate_access import is_owner_only_for_teammates
from kiro_crew.start_priority import StartPriority
from kiro_crew.testing.synthetic_credentials import SAMPLE_SLACK_BOT_TOKEN
from kiro_crew.testing.wait import async_wait_until, await_until, finished

OWNER = "owner-subject"
BASE = mod.PATH
ROUTES = (
    ("GET", BASE),
    ("POST", f"{BASE}/summon"),
    ("POST", f"{BASE}/ask"),
    ("POST", f"{BASE}/stop"),
    ("POST", f"{BASE}/pause"),
    ("POST", f"{BASE}/resume"),
    ("POST", f"{BASE}/panel-input"),
    ("GET", f"{BASE}/settings-window"),
)
ON = mod.Facts(computer_use_on=True, screenshots=False, speak_replies=True, preview=True)
OFF = mod.Facts(computer_use_on=False)
STATE_KEYS = {
    "available",
    "reason",
    "screenshots",
    "speak_replies",
    "preview",
    "duplex_voice",
    "voice_converses",
    "voice_forgotten",
    "voice_consent",
    "voice_input",
    "routine_due",
    "timed_stop",
    "waiting",
    "cleared",
    "slot",
    "session_key",
    "run",
}


class _State:
    """The dashboard state the routes read: the owner, the slots, the two pushes."""

    def __init__(self) -> None:
        self.owner_id = OWNER
        self._slots: dict[str, _ChatSlot] = {}
        self.frames: list[dict[str, Any]] = []
        self.slot_pushes = 0
        self.created_origins: list[Any] = []
        self.subagents: Any = None
        self._background_tasks: set[asyncio.Task[Any]] = set()
        self.superseded: list[tuple[str, int]] = []
        self.sessions = SimpleNamespace(supersede=self._supersede)

    def _supersede(self, key: str, *, grace_secs: int) -> None:
        self.superseded.append((key, grace_secs))

    def get_or_create_slot(self, name: Any, *, origin: Any = None, **_: Any) -> _ChatSlot:
        self.created_origins.append(origin)
        n = len(self._slots) + 1
        slot = _ChatSlot(f"chat-{n}")
        slot._origin = origin or ""
        slot.created_at = f"2026-12-15T00:00:{n:02d}+00:00"
        self._slots[slot.key] = slot
        return slot

    def suspend_slots_push(self) -> Any:
        return contextlib.nullcontext()

    def push_slots_update(self) -> None:
        self.slot_pushes += 1

    async def deliver_ws_host_owners(self, msg_type: str, data: Any) -> int:
        """The hub's host-owner send, kept as the frame it writes: ``{"type", "data"}``."""
        self.frames.append({"type": msg_type, "data": data})
        return 1


class _Idle:
    """No person input for a long while."""

    def __call__(self, _event_type: int) -> float:
        return 1_000.0


@pytest.fixture
def held(monkeypatch: pytest.MonkeyPatch) -> hold_mod.Hold:
    """The gateway's hold, replaced by one on fakes whose poll thread never runs."""
    fresh = hold_mod.Hold(idle_reader=_Idle(), frontmost=lambda _pid: True, clock=lambda: 50.0)
    monkeypatch.setattr(hold_mod, "_HOLD", fresh)
    yield fresh
    fresh.reset()


@pytest.fixture(autouse=True)
def _quiet_audit(_floor_monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    _floor_monkeypatch.setattr(
        "kiro_crew.sel.sel", lambda: SimpleNamespace(log_api_access=lambda **_: None)
    )


@pytest.fixture(autouse=True)
def _preview(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """The feature preview on, as every test but its own needs it."""
    _floor_monkeypatch.setattr(mod, "preview_on", lambda: True)


class _Facts:
    def __init__(self) -> None:
        self.facts = ON

    def __call__(self) -> mod.Facts:
        return self.facts


@pytest.fixture
def facts(monkeypatch: pytest.MonkeyPatch) -> _Facts:
    reader = _Facts()
    monkeypatch.setattr(mod, "read_facts", reader)
    return reader


def _hold_refusal(tool: str, key: str) -> "str | None":
    """The hold's answer for *key*'s *tool*, the key attested as the shim's would be."""
    return desktop_agent.hold_refusal(tool, desktop_agent.desktop_caller(key, attested=True))


def _claims(request: Any, who: str) -> None:
    if who == "owner":
        request["app"], request["user"], request["is_dashboard_user"] = "", OWNER, True
    elif who == "teammate":
        publish_teammate(request)
    elif who == "app":
        request["app"], request["user"] = "some-app", "app:some-app"
    elif who == "internal":
        request["internal_auth"] = True
        request["app"], request["user"], request["is_dashboard_user"] = "", OWNER, True
    elif who == "other-session":
        request["app"], request["user"], request["is_dashboard_user"] = "", "slack:U0123", True


class _Who:
    def __init__(self, who: str) -> None:
        self.who = who


def _app(who: _Who, state: _State, *, macos: bool = True) -> web.Application:
    @web.middleware
    async def claims(request: web.Request, handler: Any) -> web.StreamResponse:
        _claims(request, who.who)
        return await handler(request)

    app = web.Application(middlewares=[claims])
    app["state"] = state
    app.router.add_get(BASE, mod.api_desktop_agent_read)
    app.router.add_post(f"{BASE}/summon", mod.api_desktop_agent_summon)
    app.router.add_post(f"{BASE}/ask", mod.api_desktop_agent_ask)
    app.router.add_post(f"{BASE}/stop", mod.api_desktop_agent_stop)
    app.router.add_post(f"{BASE}/pause", mod.api_desktop_agent_pause)
    app.router.add_post(f"{BASE}/resume", mod.api_desktop_agent_resume)
    app.router.add_post(f"{BASE}/panel-input", mod.api_desktop_agent_panel_input)
    app.router.add_get(f"{BASE}/settings-window", settings_window.api_desktop_agent_settings_window)
    mod.bind_desktop_agent(app, is_macos=lambda: macos)
    return app


class _Panel:
    """One gateway app and its client, with the pushes drained after each call."""

    def __init__(self, client: TestClient, app: web.Application, state: _State, who: _Who):
        self.client = client
        self.app = app
        self.state = state
        self.who = who

    @property
    def agent(self) -> mod.DesktopAgent:
        agent = mod.desktop_agent_for(self.app)
        assert agent is not None
        return agent

    async def drain(self) -> None:
        """Wait for every state push in flight. Waits on the tasks, not the set: a
        finished task leaves the set on a later loop turn."""
        while True:
            pending = [task for task in self.agent._pushes if not task.done()]
            if not pending:
                return
            await asyncio.gather(*pending)

    async def call(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        if method == "GET":
            resp = await self.client.get(path)
        elif body is None:
            resp = await self.client.post(path)
        else:
            resp = await self.client.post(path, json=body)
        payload = await resp.json()
        await self.drain()
        return resp.status, payload


def _judges_no_plain_front(monkeypatch: pytest.MonkeyPatch) -> None:
    """Let a front app that names no listed app through: a test that gives none judges none."""
    real = mod._allowed_now
    monkeypatch.setattr(
        mod,
        "_allowed_now",
        lambda front: front != mod.REFUSED_FRONT and front.ref is None or real(front),
    )


async def _begins(panel: _Panel, slot: Any, ask: Any) -> Any:
    """As ``desktop_run.begin`` does with the ask of a turn's words."""
    return await panel.agent.begin(slot, await panel.agent.judged(ask))


@pytest_asyncio.fixture
async def panel(held, facts, monkeypatch) -> Any:
    _judges_no_plain_front(monkeypatch)
    state = _State()
    who = _Who("owner")
    app = _app(who, state)
    async with TestClient(TestServer(app)) as client:
        yield _Panel(client, app, state, who)


async def _call_as(who: str, method: str, path: str, *, macos: bool = True) -> tuple[int, Any]:
    state = _State()
    async with TestClient(TestServer(_app(_Who(who), state, macos=macos))) as client:
        resp = await (client.get(path) if method == "GET" else client.post(path, json={}))
        return resp.status, await resp.json()


# ── who may call ──


@pytest.mark.parametrize(("method", "path"), ROUTES)
@pytest.mark.asyncio
async def test_the_internal_secret_is_refused(held, facts, method: str, path: str) -> None:
    status, body = await _call_as("internal", method, path)
    assert (status, body["error"], body["code"]) == (403, *["internal_secret_required"] * 2)
    assert held.snapshot().state == hold_mod.RUN_IDLE


@pytest.mark.parametrize(("method", "path"), ROUTES)
@pytest.mark.asyncio
async def test_an_app_token_is_refused(held, facts, method: str, path: str) -> None:
    status, body = await _call_as("app", method, path)
    assert (status, body["error"], body["code"]) == (403, *["dashboard_user_required"] * 2)


@pytest.mark.parametrize(("method", "path"), ROUTES)
@pytest.mark.asyncio
async def test_a_caller_with_no_claims_is_refused(held, facts, method: str, path: str) -> None:
    status, body = await _call_as("anon", method, path)
    assert (status, body["error"], body["code"]) == (403, *["dashboard_user_required"] * 2)


@pytest.mark.parametrize(("method", "path"), ROUTES)
@pytest.mark.asyncio
async def test_another_dashboard_session_is_refused(held, facts, method: str, path: str) -> None:
    status, body = await _call_as("other-session", method, path)
    assert (status, body["code"]) == (403, "owner_only")


@pytest.mark.parametrize(("method", "path"), ROUTES)
@pytest.mark.asyncio
async def test_a_teammate_is_refused(held, facts, monkeypatch, method: str, path: str) -> None:
    enable_teammates(monkeypatch)
    status, body = await _call_as("teammate", method, path)
    assert (status, body["code"]) == (403, "owner_only")
    assert held.snapshot().state == hold_mod.RUN_IDLE


@pytest.mark.asyncio
async def test_the_teammate_row_covers_every_route() -> None:
    for method, path in ROUTES:
        assert is_owner_only_for_teammates(make_mocked_request(method, path))


@pytest.mark.parametrize(("method", "path"), ROUTES)
@pytest.mark.asyncio
async def test_every_route_answers_404_off_macos(held, facts, method: str, path: str) -> None:
    status, body = await _call_as("owner", method, path, macos=False)
    assert (status, body["error"], body["code"]) == (404, "not_found", "not_found")
    assert held.snapshot().state == hold_mod.RUN_IDLE


@pytest.mark.parametrize(("method", "path"), ROUTES)
@pytest.mark.asyncio
async def test_the_owner_is_answered(held, facts, method: str, path: str) -> None:
    status, _body = await _call_as("owner", method, path)
    assert status == 200


# ── the State ──


@pytest.mark.asyncio
async def test_the_state_reads_the_facts_and_the_run(panel: _Panel) -> None:
    status, body = await panel.call("GET", BASE)
    assert status == 200
    assert set(body) == STATE_KEYS
    assert body["available"] is True and body["reason"] == ""
    assert (body["speak_replies"], body["screenshots"]) == (True, False)
    assert body["run"] == {"state": "idle", "reason": "", "target_app": "", "stops": 0}
    assert (body["slot"], body["session_key"]) == ("", "")


@pytest.mark.asyncio
async def test_the_state_says_computer_use_is_off(panel: _Panel, facts: _Facts) -> None:
    facts.facts = OFF
    _status, body = await panel.call("GET", BASE)
    assert (body["available"], body["reason"]) == (False, mod.REASON_COMPUTER_USE_OFF)


@pytest.mark.asyncio
async def test_the_state_off_macos_says_so() -> None:
    agent = mod.DesktopAgent(_State(), is_macos=lambda: False, hold=hold_mod.Hold())
    body = agent.payload_from(ON)
    assert (body["available"], body["reason"]) == (False, mod.REASON_NOT_MACOS)


# ── ask ──


@pytest.mark.asyncio
async def test_an_ask_while_computer_use_is_off_is_refused(panel: _Panel, facts: _Facts) -> None:
    facts.facts = OFF
    status, body = await panel.call("POST", f"{BASE}/ask", {})
    assert (status, body) == (409, {"error": mod.ERR_COMPUTER_USE_OFF, "code": "computer_use_off"})
    assert panel.state._slots == {}
    assert panel.agent.hold.snapshot().state == hold_mod.RUN_IDLE


@pytest.mark.asyncio
async def test_an_ask_opens_the_desktop_chat_and_seats_the_request(panel: _Panel) -> None:
    status, body = await panel.call("POST", f"{BASE}/ask")
    assert status == 200
    slot = panel.state._slots[body["slot"]]
    assert slot._origin == SlotOrigin.DESKTOP_AGENT
    assert panel.state.created_origins == [SlotOrigin.DESKTOP_AGENT]
    assert body["session_key"] == effective_session_key(slot)
    entries = [e for e in slot._pending_context if e["source"] == mod.CONTEXT_SOURCE]
    assert len(entries) == 1
    assert str(entries[0]["content"]).startswith(mod.DESKTOP_AGENT_REQUEST_PREFIX)
    assert entries[0]["ephemeral"] is True
    assert entries[0]["maxAge"] == mod.CONTEXT_MAX_AGE_SECS
    run = panel.agent.hold.snapshot()
    assert (run.state, run.session_key, run.turn_open) == ("running", body["session_key"], True)
    assert panel.state.slot_pushes == 1
    # The hold's change pushed the State to the host owner's sockets.
    assert panel.state.frames[-1]["type"] == mod.STATE_EVENT
    assert panel.state.frames[-1]["data"]["run"]["state"] == "running"
    assert panel.state.frames[-1]["data"]["slot"] == body["slot"]


@pytest.mark.asyncio
@pytest.mark.parametrize("send_id", [None, "", 7, "a b\n", "x" * 500, "s-1"])
async def test_an_ask_of_an_older_panel_starts_the_run_itself(panel: _Panel, send_id: Any) -> None:
    """As it did, and the run ends with its turn: that panel shows no Stop for longer."""
    status, body = await panel.call("POST", f"{BASE}/ask", {"send_id": send_id})
    run = panel.agent.hold.snapshot()
    assert status == 200 and (run.session_key, run.ends_with_turn) == (body["session_key"], True)
    assert panel.state._slots[body["slot"]]._desktop_ask is None


@pytest.mark.asyncio
async def test_an_ask_that_names_its_message_holds_and_starts_nothing(panel: _Panel) -> None:
    """So words that never come leave nothing to take back."""
    before = panel.agent.hold.snapshot()
    _s, body = await panel.call("POST", f"{BASE}/ask", {"send_id": "desktop-1"})
    slot = panel.state._slots[body["slot"]]
    assert body == {"slot": slot.key, "session_key": effective_session_key(slot), "stops": 0}
    assert panel.agent.hold.snapshot() == before and slot._pending_context == []
    assert not crew_pause.holds_slot(slot)
    # One for each chat, the newest: asks without words do not pile up.
    await panel.call("POST", f"{BASE}/ask", {"send_id": "desktop-2", "clicked": True})
    assert (slot._desktop_ask.send_id, slot._desktop_ask.fast) == ("desktop-2", False)
    _s, other = await panel.call("POST", f"{BASE}/ask", {"send_id": "desktop-3", "new": True})
    assert panel.state._slots[other["slot"]]._desktop_ask.send_id == "desktop-3"
    assert slot._desktop_ask.send_id == "desktop-2"


@pytest.mark.asyncio
async def test_the_words_of_an_ask_start_its_run_with_what_is_so_then(
    panel: _Panel, facts: _Facts, monkeypatch
) -> None:
    """The ask says what the person had in front. Whether, and how, is read at the start."""
    hold = panel.agent.hold
    panel.agent.front = NOTES_FRONT
    _s, body = await panel.call("POST", f"{BASE}/ask", {"send_id": "desktop-1"})
    slot = panel.state._slots[body["slot"]]
    asked = slot._desktop_ask
    panel.agent.front = MAIL_FRONT
    before = hold.snapshot()
    facts.facts = OFF
    assert await _begins(panel, slot, asked) is None
    facts.facts = replace(ON, screenshots=True, screen=mod.SCREEN_SCREENSHOTS_ON)
    monkeypatch.setattr(mod, "preview_on", lambda: False)
    assert await _begins(panel, slot, asked) is None
    assert hold.snapshot() == before and slot._pending_context == []
    monkeypatch.setattr(mod, "preview_on", lambda: True)
    run = await _begins(panel, slot, asked)
    assert run == hold.snapshot() and run.state == hold_mod.RUN_RUNNING
    [entry] = slot._pending_context
    assert "Front app: Notes" in entry["content"]
    assert f"Screen: {mod.SCREEN_SCREENSHOTS_ON}" in entry["content"]
    # An ask that a Stop overtook takes nothing over, also while a newer run goes on.
    hold.stop()
    newer = hold.start_run(body["session_key"])
    assert await _begins(panel, slot, asked) is None and hold.snapshot() == newer


@pytest.mark.asyncio
async def test_the_state_frame_is_the_owner_envelope_around_the_state(panel: _Panel) -> None:
    """The frame is the hub's ``{"type", "data"}`` envelope, ``data`` the State a read answers."""
    await panel.call("POST", f"{BASE}/ask")
    _status, read = await panel.call("GET", BASE)
    assert panel.state.frames[-1] == {"type": mod.STATE_EVENT, "data": read}


@pytest.mark.asyncio
async def test_a_second_ask_reuses_the_chat_and_replaces_its_request(panel: _Panel) -> None:
    _s, first = await panel.call("POST", f"{BASE}/ask")
    panel.agent.hold.turn_ended(first["session_key"])
    status, second = await panel.call("POST", f"{BASE}/ask")
    assert status == 200 and second["slot"] == first["slot"]
    slot = panel.state._slots[first["slot"]]
    assert [e["source"] for e in slot._pending_context] == [mod.CONTEXT_SOURCE]
    assert panel.state.slot_pushes == 1


@pytest.mark.asyncio
async def test_an_ask_keeps_other_context_on_the_chat(panel: _Panel) -> None:
    _s, first = await panel.call("POST", f"{BASE}/ask")
    slot = panel.state._slots[first["slot"]]
    slot._pending_context.append({"content": "note", "source": "other", "injectedAt": 0})
    panel.agent.hold.turn_ended(first["session_key"])
    await panel.call("POST", f"{BASE}/ask")
    assert sorted(e["source"] for e in slot._pending_context) == [mod.CONTEXT_SOURCE, "other"]


@pytest.mark.asyncio
async def test_new_opens_another_chat_and_it_becomes_current(panel: _Panel) -> None:
    _s, first = await panel.call("POST", f"{BASE}/ask")
    status, second = await panel.call("POST", f"{BASE}/ask", {"new": True})
    assert status == 200 and second["slot"] != first["slot"]
    assert panel.agent.current_slot().key == second["slot"]
    _s, state = await panel.call("GET", BASE)
    assert state["slot"] == second["slot"]


@pytest.mark.asyncio
async def test_only_the_chat_that_new_leaves_is_given_up_soon(panel: _Panel) -> None:
    _s, first = await panel.call("POST", f"{BASE}/ask", {"new": True})
    await panel.call("POST", f"{BASE}/ask")
    await panel.call("POST", f"{BASE}/summon", {"new": True})
    assert panel.state.superseded == []
    await panel.call("POST", f"{BASE}/ask", {"new": True})
    assert panel.state.superseded == [(first["session_key"], 300)]


@pytest.mark.parametrize("value", ["true", 1, None, [], {}])
@pytest.mark.asyncio
async def test_new_must_be_a_bool(panel: _Panel, value: Any) -> None:
    status, body = await panel.call("POST", f"{BASE}/ask", {"new": value})
    assert (status, body) == (400, {"error": "invalid_new", "code": "invalid_new"})
    assert panel.state._slots == {}


@pytest.mark.asyncio
async def test_an_oversized_ask_body_is_refused(panel: _Panel) -> None:
    status, _body = await panel.call("POST", f"{BASE}/ask", {"pad": "x" * 5000})
    assert status == 413
    assert panel.state._slots == {}


@pytest.mark.asyncio
async def test_an_ask_while_the_desktop_turn_runs_is_busy(panel: _Panel) -> None:
    _s, first = await panel.call("POST", f"{BASE}/ask")
    slot = panel.state._slots[first["slot"]]
    pending = asyncio.get_running_loop().create_future()
    slot._task = pending  # type: ignore[assignment]
    try:
        for body in ({}, {"new": True}):
            status, answer = await panel.call("POST", f"{BASE}/ask", body)
            assert (status, answer) == (409, {"error": mod.ERR_BUSY, "code": "desktop_agent_busy"})
        assert list(panel.state._slots) == [first["slot"]]
    finally:
        slot._task = None
        pending.cancel()


@pytest.mark.asyncio
async def test_the_ask_sets_the_run_going_before_it_answers(panel: _Panel, monkeypatch) -> None:
    """The panel sends the words only once ask answered, so the turn's first tool call,
    which can come only after that send, finds the run going."""
    at_answer: list[Any] = []
    audit = mod._audit

    def recording(request: Any, operation: str, outcome: str, error: str = "") -> None:
        if operation == mod.OP_ASK:
            at_answer.append(panel.agent.hold.snapshot())
        audit(request, operation, outcome, error)

    monkeypatch.setattr(mod, "_audit", recording)
    status, asked = await panel.call("POST", f"{BASE}/ask")
    assert status == 200
    [run] = at_answer
    assert (run.state, run.session_key) == (hold_mod.RUN_RUNNING, asked["session_key"])
    assert identity.is_desktop_session(asked["session_key"])
    assert _hold_refusal(TOOL_CLICK, asked["session_key"]) is None


@pytest.mark.asyncio
async def test_a_stop_that_lands_while_the_ask_is_answered_wins(panel: _Panel) -> None:
    """The shell's Stop can reach the gateway while the panel's ask is still being
    answered; the ask then leaves the run stopped instead of setting it going."""
    seen = panel.agent.read_facts

    def stopped_meanwhile() -> mod.Facts:
        panel.agent.read_facts = seen  # one Stop: the frame that tells of it reads them too
        panel.agent.hold.stop(hold_mod.REASON_PERSON)
        return seen()

    panel.agent.read_facts = stopped_meanwhile
    status, body = await panel.call("POST", f"{BASE}/ask")
    assert (status, body) == (409, {"error": mod.ERR_STOPPED, "code": "desktop_agent_stopped"})
    run = panel.agent.hold.snapshot()
    assert (run.state, run.session_key) == (hold_mod.RUN_STOPPED, "")
    assert panel.state._slots == {}
    # A stop before the ask arrived does not hold the next one back.
    panel.agent.read_facts = seen
    status, _body = await panel.call("POST", f"{BASE}/ask")
    assert status == 200
    assert panel.agent.hold.snapshot().state == hold_mod.RUN_RUNNING


def test_only_an_ask_starts_a_run() -> None:
    """Its words' own turn does (``desktop_run``), or an older panel's ask. A turn the chat page, a channel or an injected
    event (a sub-agent's completion, a cron notification, an auto-nudge) runs on the
    desktop chat finds the hold idle, which refuses every mutating verb. The second place puts
    back a run that was set aside at its card (``goes_on``), and starts none of its own."""
    root = Path(mod.__file__).resolve().parents[2]
    # ``agent.hold.start_run(`` and ``get_hold().start_run(`` both read as the first.
    starters = sorted(
        path.relative_to(root).as_posix()
        for path in root.rglob("*.py")
        if "hold.start_run(" in path.read_text(encoding="utf-8").replace("get_hold()", "hold")
    )
    assert starters == ["dashboard/handlers/computer_use_desktop_agent.py"]
    source = Path(mod.__file__).read_text(encoding="utf-8")
    assert source.count("hold.start_run(") == 2


@pytest.mark.asyncio
async def test_a_slot_the_registry_refuses_is_busy(panel: _Panel, monkeypatch) -> None:
    def refuse(*_a: Any, **_k: Any) -> Any:
        raise ValueError("still being built")

    monkeypatch.setattr(panel.state, "get_or_create_slot", refuse)
    status, body = await panel.call("POST", f"{BASE}/ask")
    assert (status, body) == (409, {"error": mod.ERR_BUSY, "code": "desktop_agent_busy"})
    assert panel.agent.hold.snapshot().state == hold_mod.RUN_IDLE


# ── the session a summon starts ahead ──


class _Sessions:
    """The session manager as the start ahead reads it: live keys and saved ones."""

    def __init__(self) -> None:
        self._session_map = self
        self.live: set[str] = set()
        self.saved: set[str] = set()

    def has_session(self, key: str) -> bool:
        return key in self.live

    def may_resume(self, key: str) -> bool:
        return key in self.saved

    def get_native_fork(self, _key: str) -> None:
        return None

    def supersede(self, _key: str, *, grace_secs: int) -> None: ...


@pytest.fixture
def starts(panel: _Panel, monkeypatch) -> list[tuple[str, dict[str, Any]]]:
    """The starts ahead a summon asks for, as (chat, keywords), Computer Use on."""
    seen: list[tuple[str, dict[str, Any]]] = []
    panel.state.sessions = _Sessions()  # type: ignore[attr-defined]
    monkeypatch.setattr(mod, "_computer_use_on", lambda: True)
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_runner.schedule_eager_spawn",
        lambda _state, slot, **kw: seen.append((slot.key, kw)),
    )
    return seen


@pytest.mark.parametrize("saved", [True, False])
@pytest.mark.asyncio
async def test_a_summon_starts_the_session_of_the_chat_in_use(
    panel: _Panel, starts, saved: bool
) -> None:
    await panel.call("POST", f"{BASE}/ask")
    _s, asked = await panel.call("POST", f"{BASE}/ask", {"new": True})
    panel.agent.hold.turn_ended(asked["session_key"])
    slot = panel.state._slots[asked["slot"]]
    if saved:
        panel.state.sessions.saved.add(asked["session_key"])
    seated = list(slot._pending_context)
    assert (await panel.call("POST", f"{BASE}/summon"))[0] == 200
    [(key, kw)] = starts
    assert key == asked["slot"]
    assert (kw["allow_resume"], kw["debounce"]) == (saved, 0.0)
    assert kw["start_priority"] is StartPriority.FOREGROUND
    assert (slot._pending_context, slot.messages) == (seated, [])
    assert len(panel.state._slots) == 2
    assert panel.agent.hold.snapshot().state == hold_mod.RUN_IDLE


@pytest.mark.parametrize("why", ["no chat", "off", "preview off", "live", "starting", "turn"])
@pytest.mark.asyncio
async def test_a_summon_starts_nothing(panel: _Panel, starts, monkeypatch, why: str) -> None:
    asked = None
    if why != "no chat":
        _s, asked = await panel.call("POST", f"{BASE}/ask")
    slot = panel.state._slots[asked["slot"]] if asked else None
    pending: asyncio.Future[None] = asyncio.get_running_loop().create_future()
    if why == "off":
        monkeypatch.setattr(mod, "_computer_use_on", lambda: False)
    elif why == "preview off":

        def goes_off_during_the_read() -> bool:
            monkeypatch.setattr(mod, "preview_on", lambda: False)
            return True

        monkeypatch.setattr(mod, "_computer_use_on", goes_off_during_the_read)
    elif why == "live":
        panel.state.sessions.live.add(asked["session_key"])
    elif why == "starting":
        slot._eager_spawn_task = pending
    elif why == "turn":
        slot._task = pending
    before = list(panel.state._slots)
    try:
        assert (await panel.call("POST", f"{BASE}/summon"))[0] == 200
        assert starts == []
        assert list(panel.state._slots) == before
    finally:
        pending.cancel()


@pytest.mark.asyncio
async def test_a_summon_with_new_chosen_starts_nothing(panel: _Panel, starts) -> None:
    await panel.call("POST", f"{BASE}/ask")
    assert (await panel.call("POST", f"{BASE}/summon", {"new": True}))[0] == 200
    assert (starts, len(panel.state._slots)) == ([], 1)


@pytest.mark.asyncio
async def test_a_summon_answers_before_its_start_ahead_ends(
    panel: _Panel, starts, monkeypatch
) -> None:
    held = asyncio.Event()

    async def never_ending(*_args: Any) -> None:
        await held.wait()

    monkeypatch.setattr(mod, "_start_ahead", never_ending)
    resp = await panel.client.post(f"{BASE}/summon")
    assert resp.status == 200
    held.set()
    await panel.drain()


@pytest.mark.asyncio
async def test_a_refused_summon_keeps_the_last_app(panel: _Panel, monkeypatch) -> None:
    async def read() -> mod.FrontApp:
        return NOTES_FRONT

    monkeypatch.setattr(mod, "_read_front_app", read)
    await panel.call("POST", f"{BASE}/summon")
    status, body = await panel.call("POST", f"{BASE}/summon", {"new": 1})
    assert (status, body) == (400, {"error": "invalid_new", "code": "invalid_new"})
    assert panel.agent.front == NOTES_FRONT


@pytest.mark.asyncio
async def test_a_summon_a_newer_one_replaced_starts_nothing(panel: _Panel, starts) -> None:
    await panel.call("POST", f"{BASE}/ask")
    request = SimpleNamespace()
    await mod._start_ahead(panel.agent, request, panel.agent.summons - 1)
    assert starts == []


# ── summon and the request entry ──


@pytest.mark.asyncio
async def test_summon_keeps_the_front_app_for_the_next_ask(panel: _Panel, monkeypatch) -> None:
    front = mod.FrontApp("Notes", "com.apple.Notes", window_title="Groceries", pid=42)

    async def read() -> mod.FrontApp:
        return front

    monkeypatch.setattr(mod, "_read_front_app", read)
    status, body = await panel.call("POST", f"{BASE}/summon")
    assert (status, body) == (200, {"front_app": {"name": "Notes", "bundle_id": "com.apple.Notes"}})
    _s, asked = await panel.call("POST", f"{BASE}/ask")
    content = str(panel.state._slots[asked["slot"]]._pending_context[0]["content"])
    assert "Front app: Notes" in content
    assert "Front window: Groceries" in content
    assert f"Screen: {mod.SCREEN_TEXT_ONLY}" in content


@pytest.mark.asyncio
@pytest.mark.parametrize("slow", ["warm", "list_apps"])
async def test_summon_waits_neither_for_the_decision_model_nor_for_the_apps(
    panel: _Panel, monkeypatch, slow: str
) -> None:
    started, let_go = asyncio.Event(), asyncio.Event()

    async def begins(*_args: Any) -> None:
        started.set()
        await let_go.wait()

    async def read() -> None:
        return None

    monkeypatch.setattr(desktop_run, slow, begins)
    monkeypatch.setattr(mod, "_read_front_app", read)
    try:
        async with asyncio.timeout(30):
            answered = await panel.client.post(f"{BASE}/summon")
            await started.wait()
        assert answered.status == 200
    finally:
        let_go.set()
    await panel.drain()


@pytest.mark.asyncio
async def test_summon_with_nothing_found_answers_null(panel: _Panel, monkeypatch) -> None:
    async def read() -> None:
        return None

    monkeypatch.setattr(mod, "_read_front_app", read)
    status, body = await panel.call("POST", f"{BASE}/summon")
    assert (status, body) == (200, {"front_app": None})
    assert panel.agent.front is None


MAIL_FRONT = mod.FrontApp("Mail", "com.apple.mail", window_title="Inbox", pid=7)
NOTES_FRONT = mod.FrontApp("Notes", "com.apple.Notes", window_title="Groceries", pid=42)


class _HeldReads:
    """Front-app reads the test answers one by one, in the order the summons asked."""

    def __init__(self, count: int) -> None:
        self.started = [asyncio.Event() for _ in range(count)]
        self.answers: list[asyncio.Future[mod.FrontApp]] = []

    async def __call__(self) -> mod.FrontApp:
        answer: asyncio.Future[mod.FrontApp] = asyncio.get_running_loop().create_future()
        self.answers.append(answer)
        self.started[len(self.answers) - 1].set()
        return await answer


def _summon(panel: _Panel) -> "asyncio.Task[tuple[int, Any]]":
    async def post() -> tuple[int, Any]:
        resp = await panel.client.post(f"{BASE}/summon")
        return resp.status, await resp.json()

    return asyncio.ensure_future(post())


async def _seated_front(panel: _Panel) -> str:
    """The request entry the next ask seats."""
    _s, asked = await panel.call("POST", f"{BASE}/ask")
    return str(panel.state._slots[asked["slot"]]._pending_context[0]["content"])


@pytest.mark.asyncio
async def test_an_older_summon_that_answers_last_never_replaces_a_newer_one(
    panel: _Panel, monkeypatch
) -> None:
    reads = _HeldReads(2)
    monkeypatch.setattr(mod, "_read_front_app", reads)
    first = _summon(panel)
    await await_until(reads.started[0], what="the first summon's read")
    second = _summon(panel)
    await await_until(reads.started[1], what="the second summon's read")
    reads.answers[1].set_result(NOTES_FRONT)
    assert (await await_until(second, what="the second summon"))[0] == 200
    reads.answers[0].set_result(MAIL_FRONT)
    assert (await await_until(first, what="the first summon"))[0] == 200
    content = await _seated_front(panel)
    assert "Front app: Notes" in content
    assert "Mail" not in content


@pytest.mark.asyncio
async def test_an_ask_while_a_summon_reads_seats_no_app_from_before_it(
    panel: _Panel, monkeypatch
) -> None:
    reads = _HeldReads(2)
    monkeypatch.setattr(mod, "_read_front_app", reads)
    first = _summon(panel)
    await await_until(reads.started[0], what="the first summon's read")
    reads.answers[0].set_result(MAIL_FRONT)
    assert (await await_until(first, what="the first summon"))[0] == 200
    second = _summon(panel)
    await await_until(reads.started[1], what="the second summon's read")
    content = await _seated_front(panel)
    assert "Front app: unknown" in content
    assert "Mail" not in content
    reads.answers[1].set_result(NOTES_FRONT)
    assert (await await_until(second, what="the second summon"))[0] == 200
    assert panel.agent.front == NOTES_FRONT


@pytest.mark.asyncio
async def test_a_read_answers_for_an_open_only_when_it_is_asked(panel: _Panel) -> None:
    _status, body = await panel.call("GET", BASE)
    assert "open" not in body
    _status, body = await panel.call("GET", f"{BASE}?open=gone")
    assert body["open"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [4711, None])
async def test_a_read_for_the_presses_answers_them_and_reads_nothing_else(
    panel: _Panel, monkeypatch, count: "int | None"
) -> None:
    monkeypatch.setattr(hold_mod, "presses_so_far", lambda: count)
    _status, body = await panel.call("GET", BASE)
    assert "presses" not in body

    def read_facts() -> None:
        raise AssertionError("a click waits for this answer")

    monkeypatch.setattr(panel.agent, "read_facts", read_facts)
    status, body = await panel.call("GET", f"{BASE}?presses=1")
    assert (status, body) == (200, {"presses": count})


@pytest.mark.asyncio
@pytest.mark.parametrize("front", [None, NOTES_FRONT, "a refused title"])
async def test_every_ask_carries_the_routing_rule_once(panel: _Panel, monkeypatch, front) -> None:
    """The first ask, the next one in the same chat and one in a new chat; also when the
    window title is refused and the entry is seated without it."""
    if front == "a refused title":
        front = mod.FrontApp("Terminal", "com.apple.Terminal", window_title=SAMPLE_SLACK_BOT_TOKEN)
    panel.agent.front = front
    slots = []
    for body in ({}, {}, {"new": True}):
        _s, asked = await panel.call("POST", f"{BASE}/ask", body)
        slot = panel.state._slots[asked["slot"]]
        assert slot._origin == "desktop_agent", "the origin the three tools are listed for"
        entries = [str(e["content"]) for e in slot._pending_context]
        assert "\n".join(entries).count(mod.DESKTOP_AGENT_SESSIONS_ROUTING) == 1
        slots.append(asked["slot"])
        panel.agent.hold.stop("person")
    assert slots[0] == slots[1] != slots[2]


def test_the_routing_rule_asks_for_the_persons_language() -> None:
    rule = mod.DESKTOP_AGENT_SESSIONS_ROUTING
    assert "tell the person in their own language, with session titles unchanged" in rule
    assert "never the computer_* tools on the Kiro Crew window" in rule
    assert "For a closed chat use search_chat_history" in rule


def test_the_request_entry_names_the_app_window_and_screen_mode(monkeypatch) -> None:
    _judges_no_plain_front(monkeypatch)
    long_title = "w" * 300
    text = mod.request_entry_text(
        mod.prompt_front(
            mod.FrontApp("Pages", "com.apple.Pages", window_title=f"a\nb {long_title}")
        ),
        screen=mod.SCREEN_SCREENSHOTS_ON,
    )
    lines = text.split("\n")
    assert lines[0] == mod.DESKTOP_AGENT_REQUEST_PREFIX
    assert lines[2] == mod.DESKTOP_AGENT_QUESTIONS
    assert lines[3] == "Front app: Pages"
    window = lines[4][len("Front window: ") :]
    assert window.startswith("a b ") and len(window) == mod.TITLE_MAX_CHARS
    assert window.endswith("…")
    assert lines[6] == f"Screen: {mod.SCREEN_SCREENSHOTS_ON}"
    assert lines[1] == mod.DESKTOP_AGENT_ROUTES
    assert lines[5] == mod.DESKTOP_AGENT_NOTHING_WENT_ALONG
    assert lines[7:] == [
        mod.DESKTOP_AGENT_SESSIONS_ROUTING,
        mod.DESKTOP_AGENT_DRAWING,
        mod.DESKTOP_AGENT_HELPERS,
        mod.DESKTOP_AGENT_ROUTINES,
    ]
    assert "when the person asks" in lines[8] and "for no other answer" in lines[8]


def test_the_request_entry_with_no_app_says_unknown() -> None:
    text = mod.request_entry_text(mod.prompt_front(None), screen=mod.SCREEN_TEXT_ONLY)
    assert "Front app: unknown" in text and "Front window: unknown" in text


@pytest.mark.parametrize("lead", ["", "w" * (mod.TITLE_MAX_CHARS - 12)])
def test_a_credential_in_the_window_title_never_reaches_the_entry(monkeypatch, lead) -> None:
    """The whole title is redacted, and only then cut: a cut token is known to nobody."""
    _judges_no_plain_front(monkeypatch)
    text = mod.request_entry_text(
        mod.prompt_front(
            mod.FrontApp(
                "Terminal", "com.apple.Terminal", window_title=f"{lead} {SAMPLE_SLACK_BOT_TOKEN}"
            )
        ),
        screen=mod.SCREEN_TEXT_ONLY,
    )
    assert SAMPLE_SLACK_BOT_TOKEN[:9] not in text
    assert "Front app: Terminal" in text


def test_a_refused_entry_is_seated_without_the_window_title(monkeypatch) -> None:
    from kiro_crew.dashboard import chat_handlers

    slot = _ChatSlot("chat-9")
    built = chat_handlers._build_pending_context_entry
    seen: list[str] = []

    def screen(target: Any, text: str, *args: Any) -> Any:
        seen.append(text)
        if "Secret window" in text:
            return None, web.json_response({"code": "context_secret_shaped"}, status=400)
        return built(target, text, *args)

    monkeypatch.setattr(chat_handlers, "_build_pending_context_entry", screen)
    _judges_no_plain_front(monkeypatch)
    front = mod.prompt_front(mod.FrontApp("Notes", "com.apple.Notes", window_title="Secret window"))
    assert mod._seat_request(slot, front, screen=mod.SCREEN_TEXT_ONLY) is True
    assert len(seen) == 2
    content = str(slot._pending_context[0]["content"])
    assert "Secret window" not in content and "Front window: unknown" in content


def test_nothing_goes_around_the_one_way_to_a_prompt() -> None:
    """A front app itself is no text for a model, and no other code makes what is."""
    with pytest.raises(TypeError):
        mod.request_entry_text(mod.FrontApp("Notes", "com.apple.Notes"), screen="")  # type: ignore[arg-type]
    tree = ast.parse(Path(mod.__file__).read_text(encoding="utf-8"))
    made: dict[str, set[str]] = {"PromptFront": set(), "AppName": set(), "window_title": set()}
    for fn in ast.walk(tree):
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for node in ast.walk(fn):
                # A bare ``PromptFront()`` names nothing.
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.keywords:
                    made.get(node.func.id, set()).add(fn.name)
                if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "AppName":
                    made["AppName"].add(fn.name)
                if isinstance(node, ast.Attribute) and node.attr == "window_title":
                    made["window_title"].add(fn.name)
    assert made == {
        "PromptFront": {"prompt_front"},
        "AppName": {"prompt_front"},
        # Judged by it, and read from the window list and the window.
        "window_title": {"prompt_front", "_allowed_now", "read_front_context", "read_front_app"},
    }
    assert "AppName(" not in inspect.getsource(desktop_run)


# ── stop, pause, resume ──


@pytest.mark.asyncio
async def test_stop_latches_and_stops_the_chats_turn(panel: _Panel, monkeypatch) -> None:
    from kiro_crew.dashboard import chat_handlers

    _s, asked = await panel.call("POST", f"{BASE}/ask")
    slot = panel.state._slots[asked["slot"]]
    pending = asyncio.get_running_loop().create_future()
    slot._task = pending  # type: ignore[assignment]
    stopped: list[tuple[Any, str]] = []

    async def stop_slot_turn(state: Any, target: Any, **kwargs: Any) -> dict[str, Any]:
        stopped.append((target, kwargs["source"]))
        target._task = None
        return {"ok": True}

    monkeypatch.setattr(chat_handlers, "stop_slot_turn", stop_slot_turn)
    try:
        status, body = await panel.call("POST", f"{BASE}/stop")
    finally:
        slot._task = None
        pending.cancel()
    assert status == 200
    over = {"state": "stopped", "reason": hold_mod.REASON_PERSON, "target_app": "", "stops": 1}
    assert body["run"] == over
    assert stopped == [(slot, "desktop_agent")]
    assert _hold_refusal(TOOL_CLICK, asked["session_key"]) == hold_mod.REFUSAL_STOPPED
    assert panel.state.frames[-1]["data"]["run"]["state"] == "stopped"


@pytest.mark.asyncio
async def test_stop_with_no_turn_running_closes_the_run(panel: _Panel, monkeypatch) -> None:
    from kiro_crew.dashboard import chat_handlers

    _s, asked = await panel.call("POST", f"{BASE}/ask")
    calls: list[Any] = []

    async def stop_slot_turn(*args: Any, **kwargs: Any) -> dict[str, Any]:
        calls.append(args)
        return {"ok": True}

    monkeypatch.setattr(chat_handlers, "stop_slot_turn", stop_slot_turn)
    status, body = await panel.call("POST", f"{BASE}/stop")
    assert status == 200 and body["run"]["state"] == "stopped"
    # The slot stop path all the same: an earlier turn can have left a card open.
    assert [args[1].key for args in calls] == [asked["slot"]]
    run = panel.agent.hold.snapshot()
    assert (run.turn_open, run.session_key) == (False, asked["session_key"])


@pytest.mark.asyncio
async def test_resume_all_does_not_continue_the_turn_on_screen_a_stop_ended(
    panel: _Panel, monkeypatch
) -> None:
    from kiro_crew.dashboard import chat_handlers

    _s, asked = await panel.call("POST", f"{BASE}/ask")
    slot = panel.state._slots[asked["slot"]]
    sources: list[str] = []

    async def stop_slot_turn(_state: Any, _slot: Any, **kwargs: Any) -> dict[str, Any]:
        sources.append(kwargs["source"])
        return {"ok": True}

    monkeypatch.setattr(chat_handlers, "stop_slot_turn", stop_slot_turn)
    await panel.call("POST", f"{BASE}/stop")  # ends the run, so the panel owns no turn now
    crew_pause.forget_stop(slot)
    sources.clear()
    await panel.call("POST", f"{BASE}/stop")  # a pause may have stopped its turn already
    assert sources == [] and crew_pause.stop_pressed(slot)
    crew_pause.forget_stop(slot)
    slot._task = asyncio.get_running_loop().create_future()  # type: ignore[assignment]
    try:
        status, _body = await panel.call("POST", f"{BASE}/stop")
    finally:
        slot._task = None
    assert status == 200 and sources == ["desktop_agent"]
    assert crew_pause.stop_pressed(slot)


@pytest.mark.asyncio
async def test_no_ask_is_taken_until_a_stop_has_ended_all_of_its_run(
    panel: _Panel, monkeypatch
) -> None:
    from kiro_crew.dashboard import chat_handlers, desktop_run_end
    from kiro_crew.subagent_manager import spawn_tree

    left = asyncio.Event()
    roots: list[str] = []

    async def stop_slot_turn(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        return {"ok": True}

    class _TreeStop:
        ids: set[str] = set()

        def __init__(self, _manager: Any, root: str) -> None:
            roots.append(root)

        def close(self) -> None:
            pass

        async def look(self) -> bool:
            await await_until(left, what="the test's word that all has ended")
            return True

    monkeypatch.setattr(chat_handlers, "stop_slot_turn", stop_slot_turn)
    monkeypatch.setattr(spawn_tree, "TreeStop", _TreeStop)
    monkeypatch.setattr(desktop_run_end, "STOP_WAIT_SECS", 0.0)
    panel.state.subagents = object()
    await panel.call("POST", f"{BASE}/ask")
    _s, body = await panel.call("POST", f"{BASE}/stop")
    assert (body["run"]["state"], body["run"]["helpers"]) == ("stopped", True)
    # A second press joins the first one's work.
    await panel.call("POST", f"{BASE}/stop")
    assert len(roots) == 1
    for new in (False, True):
        status, answer = await panel.call("POST", f"{BASE}/ask", {"new": new})
        assert (status, answer["code"]) == (409, mod.ERR_BUSY)
    left.set()
    await async_wait_until(lambda: panel.agent.stop is None, describe=lambda: "the stop's end")
    assert not panel.agent.hold.snapshot().helpers
    status, _body = await panel.call("POST", f"{BASE}/ask")
    assert status == 200 and panel.agent.hold.snapshot().state == "running"


@pytest.mark.asyncio
@pytest.mark.parametrize("asked", ["another chat", "the same chat"])
async def test_a_stop_with_no_run_open_ends_no_work_of_an_earlier_one(
    panel: _Panel, monkeypatch, asked: str
) -> None:
    """The run ended, and its chat went on from the chat page. A Stop before the words of the
    next ask is for that ask."""
    from kiro_crew.dashboard import desktop_run_end

    monkeypatch.setattr(desktop_run_end, "RunStop", None)
    _s, first = await panel.call("POST", f"{BASE}/ask")
    panel.agent.hold.turn_ended(first["session_key"])
    body = {"send_id": "desktop-1", "new": asked == "another chat"}
    _s, second = await panel.call("POST", f"{BASE}/ask", body)
    _s, state = await panel.call("POST", f"{BASE}/stop")
    assert (state["run"]["state"], "helpers" in state["run"]) == ("stopped", False)
    # The ask is gone, so its words, still on their way, start nothing.
    assert panel.state._slots[second["slot"]]._desktop_ask is None


@pytest.mark.asyncio
async def test_a_stop_with_no_run_is_one_of_a_routine_that_waits(panel: _Panel) -> None:
    before = platform_compat.awake_now()
    status, _state = await panel.call("POST", f"{BASE}/stop")
    assert status == 200 and panel.agent.stopped_at >= before


@pytest.mark.asyncio
@pytest.mark.parametrize("switch", ["idle", "after a run"])
async def test_computer_use_turned_off_and_on_ends_an_ask_that_waits(
    panel: _Panel, switch: str
) -> None:
    if switch == "after a run":
        _s, first = await panel.call("POST", f"{BASE}/ask")
        panel.agent.hold.turn_ended(first["session_key"])
    _s, asked = await panel.call("POST", f"{BASE}/ask", {"send_id": "desktop-1"})
    mod.computer_use_turned_off()
    slot = panel.state._slots[asked["slot"]]
    assert await _begins(panel, slot, slot._desktop_ask) is None


@pytest.mark.asyncio
async def test_an_ask_takes_no_run_from_a_chat_whose_turn_works(panel: _Panel) -> None:
    _s, one = await panel.call("POST", f"{BASE}/ask", {"send_id": "desktop-1"})
    _s, two = await panel.call("POST", f"{BASE}/ask", {"send_id": "desktop-2", "new": True})
    first, second = (panel.state._slots[asked["slot"]] for asked in (one, two))
    assert await _begins(panel, first, first._desktop_ask) is not None
    turn = asyncio.get_running_loop().create_future()
    first._task = turn  # type: ignore[assignment]
    before = panel.agent.hold.snapshot()
    assert await _begins(panel, second, second._desktop_ask) is None
    assert panel.agent.hold.snapshot() == before
    first._task = None
    turn.cancel()


@pytest.mark.asyncio
async def test_a_run_makes_its_chat_the_panels_and_only_a_newer_panel_joins_it(
    panel: _Panel,
) -> None:
    _s, one = await panel.call("POST", f"{BASE}/ask", {"send_id": "desktop-1"})
    _s, two = await panel.call("POST", f"{BASE}/ask", {"send_id": "desktop-2", "new": True})
    first = panel.state._slots[one["slot"]]
    await _begins(panel, first, first._desktop_ask)
    assert (await panel.call("GET", BASE))[1]["slot"] == one["slot"] != two["slot"]
    panel.agent.hold.turn_left_helpers(panel.agent.hold.snapshot().run_id)
    # An older panel stops the run when its words are not sent: the sub-agents would go too.
    status, answer = await panel.call("POST", f"{BASE}/ask", {"send_id": "s-3"})
    assert (status, answer["code"]) == (409, mod.ERR_BUSY)
    status, _body = await panel.call("POST", f"{BASE}/ask", {"send_id": "desktop-3"})
    assert status == 200


@pytest.mark.asyncio
async def test_a_stop_is_for_the_runs_own_chat_also_when_it_is_closed(
    panel: _Panel, monkeypatch
) -> None:
    from kiro_crew.dashboard import chat_handlers

    stops: list[str] = []

    async def stop_slot_turn(_state: Any, slot: Any, **_kwargs: Any) -> dict[str, Any]:
        stops.append(slot.key)
        return {"ok": True}

    monkeypatch.setattr(chat_handlers, "stop_slot_turn", stop_slot_turn)
    _s, other = await panel.call("POST", f"{BASE}/ask")
    panel.agent.hold.turn_ended(other["session_key"])
    _s, mine = await panel.call("POST", f"{BASE}/ask", {"new": True})
    hold = panel.agent.hold
    hold.turn_left_helpers(hold.snapshot().run_id)
    del panel.state._slots[mine["slot"]]
    assert panel.agent.current_slot().key == other["slot"]
    # An ask that would fall back to the other chat would leave these helpers with no run.
    status, answer = await panel.call("POST", f"{BASE}/ask")
    assert (status, answer["code"]) == (409, mod.ERR_BUSY)
    _s, body = await panel.call("POST", f"{BASE}/stop")
    assert body["run"]["state"] == "stopped" and stops == []


@pytest.mark.asyncio
async def test_pause_then_resume(panel: _Panel) -> None:
    _s, asked = await panel.call("POST", f"{BASE}/ask")
    key = asked["session_key"]
    _s, paused = await panel.call("POST", f"{BASE}/pause")
    assert paused["run"]["state"] == "paused"
    assert _hold_refusal(TOOL_TYPE_TEXT, key) == hold_mod.REFUSAL_PAUSED
    _s, resumed = await panel.call("POST", f"{BASE}/resume")
    assert resumed["run"]["state"] == "running"
    assert _hold_refusal(TOOL_TYPE_TEXT, key) is None


@pytest.mark.asyncio
async def test_pause_with_no_run_changes_nothing(panel: _Panel) -> None:
    _s, body = await panel.call("POST", f"{BASE}/pause")
    assert body["run"]["state"] == "idle"
    assert panel.state.frames == []


@pytest.mark.asyncio
async def test_a_panel_mark_is_kept_and_moves_nothing(panel: _Panel, monkeypatch) -> None:
    await panel.call("POST", f"{BASE}/ask")
    frames = len(panel.state.frames)
    assert panel.agent.hold._marks == ()
    # A key went down on the panel just now, and the hold's clock reads 50.0.
    asked: "set[threading.Thread]" = set()

    def idle(kind: int) -> float:
        asked.add(threading.current_thread())
        return 0.0 if kind == 10 else 99.0

    monkeypatch.setattr(panel.agent.hold, "_idle_reader", idle)
    status, body = await panel.call("POST", f"{BASE}/panel-input")
    assert (status, body) == (200, {"ok": True})
    assert asked and threading.current_thread() not in asked  # macOS is asked off the loop
    assert panel.agent.hold._marks == ((hold_mod.CG_EVENT_KEY_DOWN, 50.0),)
    assert panel.agent.hold.snapshot().state == hold_mod.RUN_RUNNING
    assert len(panel.state.frames) == frames


@pytest.mark.asyncio
async def test_a_refused_panel_mark_is_not_kept(held, facts) -> None:
    for who in ("internal", "app", "other-session"):
        status, body = await _call_as(who, "POST", f"{BASE}/panel-input")
        assert status == 403 and body["code"]
    assert held._marks == ()


@pytest.mark.asyncio
async def test_turning_computer_use_off_stops_the_run_and_pushes(panel: _Panel) -> None:
    await panel.call("POST", f"{BASE}/ask")
    mod.computer_use_turned_off()
    await panel.drain()
    run = panel.agent.hold.snapshot()
    assert (run.state, run.reason) == ("stopped", hold_mod.REASON_COMPUTER_USE_OFF)
    assert panel.state.frames[-1]["data"]["run"]["reason"] == hold_mod.REASON_COMPUTER_USE_OFF


@pytest.mark.asyncio
async def test_a_change_from_another_thread_is_pushed_on_the_loop(panel: _Panel) -> None:
    await panel.call("POST", f"{BASE}/ask")
    before = len(panel.state.frames)
    delivered = asyncio.Event()
    deliver = panel.state.deliver_ws_host_owners

    async def recording(msg_type: str, data: Any) -> int:
        delivered.set()
        return await deliver(msg_type, data)

    panel.state.deliver_ws_host_owners = recording  # type: ignore[method-assign]
    await asyncio.to_thread(panel.agent.hold.pause)
    await await_until(delivered, what="the frame pushed from the pausing thread")
    await panel.drain()
    assert len(panel.state.frames) == before + 1
    assert panel.state.frames[-1]["data"]["run"]["reason"] == hold_mod.REASON_PERSON


@pytest.mark.asyncio
async def test_a_failing_frame_delivery_never_fails_the_route(panel: _Panel, monkeypatch) -> None:
    async def broken(_msg_type: str, _data: Any) -> int:
        raise ConnectionResetError("gone")

    monkeypatch.setattr(panel.state, "deliver_ws_host_owners", broken)
    status, _body = await panel.call("POST", f"{BASE}/ask")
    assert status == 200


# ── the turn end, and the gateway lifecycle ──


@pytest.mark.asyncio
async def test_the_chat_turn_end_closes_the_run(panel: _Panel) -> None:
    from kiro_crew.dashboard.chat_turn import queue_cycle

    _s, asked = await panel.call("POST", f"{BASE}/ask")
    other = _ChatSlot("chat-other")
    await queue_cycle._end_desktop_agent_turn(panel.state, other)
    assert panel.agent.hold.snapshot().state == "running"
    await queue_cycle._end_desktop_agent_turn(panel.state, panel.state._slots[asked["slot"]])
    run = panel.agent.hold.snapshot()
    assert (run.state, run.reason, run.turn_open) == ("idle", hold_mod.REASON_DONE, False)
    # The desktop chat's next turn, or a sub-agent its turn left running, acts no more.
    assert identity.is_desktop_session(asked["session_key"])
    assert _hold_refusal(TOOL_CLICK, asked["session_key"]) == (hold_mod.REFUSAL_NOT_RUNNING)


def _child(
    run_id: str, parent: str, root: str = "", *, on: str = "", done: bool = False
) -> SimpleNamespace:
    """A sub-agent's record; *on*: the earlier one whose conversation it goes on with."""
    return SimpleNamespace(
        id=run_id,
        parent_session_key=parent,
        root_session_key=root,
        conversation_key=on,
        done=done,
        started=1.0,
    )


class _Subagents:
    """The sub-agent manager the parent lookup reads."""

    def __init__(self, *runs: SimpleNamespace) -> None:
        self._agents = {run.id: run for run in runs}


@pytest.mark.asyncio
async def test_a_new_request_gives_the_last_ones_work_no_permission_back(panel: _Panel) -> None:
    """Chat A's turn started a background child and ended; the person chose New
    request and asked in chat B. A's child, and A itself, act on nothing under B's
    run; B and its own child act. The lookups are the dashboard's own."""
    from kiro_crew.dashboard.chat_turn import queue_cycle

    manager = _Subagents()
    panel.state.subagents = manager
    _s, first = await panel.call("POST", f"{BASE}/ask")
    manager._agents["child-a"] = _child("child-a", first["session_key"])
    await queue_cycle._end_desktop_agent_turn(panel.state, panel.state._slots[first["slot"]])
    status, second = await panel.call("POST", f"{BASE}/ask", {"new": True})
    assert status == 200 and second["slot"] != first["slot"]
    manager._agents["child-b"] = _child("child-b", second["session_key"])
    for key in ("subagent:child-a", first["session_key"], "subagent:child-gone"):
        assert _hold_refusal(TOOL_CLICK, key) == hold_mod.REFUSAL_NOT_RUNNING, key
    for key in ("subagent:child-b", second["session_key"]):
        assert _hold_refusal(TOOL_CLICK, key) is None, key
    # Pause and Resume move B's run, and A gets nothing from either.
    await panel.call("POST", f"{BASE}/pause")
    await panel.call("POST", f"{BASE}/resume")
    assert panel.agent.hold.snapshot().state == hold_mod.RUN_RUNNING
    assert _hold_refusal(TOOL_CLICK, "subagent:child-a") == (hold_mod.REFUSAL_NOT_RUNNING)
    # The screenshot switch still sees A's child as a desktop session.
    assert identity.is_desktop_session("subagent:child-a")


@pytest.mark.asyncio
async def test_cleanup_drops_the_lookups_and_the_listener(held, facts) -> None:
    app = _app(_Who("owner"), _State())
    async with TestClient(TestServer(app)):
        assert identity._lookups is not None
        assert held._listener is not None
    assert identity._lookups is None
    assert held._listener is None


@pytest.mark.asyncio
async def test_a_state_without_slots_binds_nothing(held) -> None:
    app = web.Application()
    mod.bind_desktop_agent(app, is_macos=lambda: True)
    assert mod.desktop_agent_for(app) is None
    assert identity._lookups is None


# ── the identity lookups ──


def test_the_slot_origin_lookup() -> None:
    state = _State()
    desk = state.get_or_create_slot(None, origin=SlotOrigin.DESKTOP_AGENT)
    plain = state.get_or_create_slot(None, origin=SlotOrigin.USER)
    lookup = mod.slot_origin_lookup(state)
    assert lookup(desk.key) == SlotOrigin.DESKTOP_AGENT
    assert lookup(effective_session_key(desk)) == SlotOrigin.DESKTOP_AGENT
    assert lookup(plain.key) == SlotOrigin.USER
    assert lookup("chat-404") == ""
    assert lookup("subagent:abc") == ""
    assert lookup("slack:123.456") == ""
    assert mod.slot_origin_lookup(SimpleNamespace())(desk.key) is None


def test_the_slot_origin_lookup_answers_unknown_when_it_fails() -> None:
    class _Broken:
        def get(self, _key: str) -> Any:
            raise RuntimeError("boom")

    assert mod.slot_origin_lookup(SimpleNamespace(_slots=_Broken()))("chat-1") is None


def test_the_parent_lookup() -> None:
    """The root a run was filed with, also once the runs between are gone; else its parent. Of
    the runs on one conversation it is the live one that asks."""
    gone, desk, other = "subagent:gone", "dashboard:desk", "dashboard:other"
    manager = _Subagents(_child("a1", gone, desk, done=True), _child("a2", gone))
    lookup = mod.parent_lookup(SimpleNamespace(subagents=manager))
    assert (lookup("subagent:a1"), lookup("subagent:a2")) == (desk, gone)
    manager._agents["a3"] = _child("a3", other, other, on="subagent:a1")
    assert lookup("subagent:a1") == other
    assert lookup("subagent:zz") is None and lookup("dashboard:chat-1") == ""
    for broken in (None, object()):
        assert mod.parent_lookup(SimpleNamespace(subagents=broken))("subagent:a1") is None


def test_no_request_made_slot_takes_the_desktop_agent_origin() -> None:
    """Only the ask route opens a desktop chat: the generic create derives USER or APP."""
    for app_name in ("", "some-app", SlotOrigin.DESKTOP_AGENT):
        for cron in ("", "cron:job-1"):
            assert request_slot_origin(app_name, cron_creator=cron) != SlotOrigin.DESKTOP_AGENT


# ── the front app ──


class _Svc:
    def __init__(self, apps: list[AppRef], front: dict[int, "bool | None"]) -> None:
        self.apps = apps
        self.front = front

    def session_refusal(self) -> None:
        return None

    def list_apps(self) -> list[AppRef]:
        return list(self.apps)

    def frontmost(self, app: AppRef) -> "bool | None":
        return self.front.get(app.pid)

    def anchor_verifier(self) -> None:
        return None


CREW = AppRef(name="Kiro Crew", pid=11, bundle_id="dev.kiro.crew.app", window_title="Kiro Crew")
NOTES = AppRef(name="Notes", pid=12, bundle_id="com.apple.Notes", window_title="Groceries")
MAIL = AppRef(name="Mail", pid=13, bundle_id="com.apple.mail", window_title="Inbox")


@pytest.fixture
def desk(monkeypatch: pytest.MonkeyPatch) -> Any:
    from kiro_crew.computer_use import enable_state, service

    holder = SimpleNamespace(svc=_Svc([], {}), on=True, refused=False)
    monkeypatch.setattr(enable_state, "load_state", lambda: {})
    monkeypatch.setattr(enable_state, "is_enabled", lambda _s=None: holder.on)
    monkeypatch.setattr(enable_state, "load_policy_config", lambda _s=None: policy.PolicyConfig())
    monkeypatch.setattr(service, "get_shared_service", lambda: holder.svc)
    monkeypatch.setattr(
        policy,
        "check_app",
        lambda *_a, **_k: "refused" if holder.refused else None,
    )
    return holder


def test_the_front_app_skips_kiro_crew(desk) -> None:
    desk.svc = _Svc([CREW, NOTES, MAIL], {11: True, 12: False, 13: False})
    front = mod.read_front_app()
    assert front == mod.FrontApp("Notes", "com.apple.Notes", "Groceries", 12)


# The Ask app's id is its containing app's plus ".ask", so one per prefix the
# self rule refuses.
_SELF_RULE = next(
    rule
    for rule in policy._DENIED_BUNDLE_PREFIXES
    if rule.category == policy.CATEGORY_KIROCREW_SELF
)


@pytest.mark.parametrize("ask_id", [f"{prefix}.ask" for prefix in _SELF_RULE.bundle_prefixes])
def test_the_front_app_passes_over_the_ask_app_while_it_is_still_front(desk, ask_id: str) -> None:
    # The Ask app opens kirocrew://ask after a short fallback even when macOS
    # leaves it the active app. It has no window, so the window list does not
    # name it; were it ever listed, its id is a Kiro Crew one. Either way the
    # summon names the app the person was in, first in window order.
    ask = AppRef(name="Ask Kiro Crew", pid=14, bundle_id=ask_id, window_title="")
    for listed in ([NOTES, MAIL], [ask, NOTES, MAIL]):
        desk.svc = _Svc(listed, {14: True, 12: False, 13: False})
        assert mod.read_front_app() == mod.FrontApp("Notes", "com.apple.Notes", "Groceries", 12)


def test_the_front_app_is_the_frontmost_one(desk) -> None:
    desk.svc = _Svc([CREW, NOTES, MAIL], {11: False, 12: False, 13: True})
    front = mod.read_front_app()
    assert front is not None and front.name == "Mail"


@pytest.mark.parametrize("where", [{"other_space": True}, {"off_screen": "minimized"}])
def test_an_app_nobody_sees_is_not_what_the_person_has_in_front(desk, where) -> None:
    parked = AppRef(name="Mail", pid=13, bundle_id="com.apple.mail", **where)
    for frontmost in (False, True):  # its app can be the active one with no window here
        desk.svc = _Svc([CREW, parked], {11: not frontmost, 13: frontmost})
        assert mod.read_front_app() is None


@pytest.mark.parametrize("case", ["off", "nothing", "only_crew", "refused"])
def test_no_front_app(desk, case: str) -> None:
    desk.svc = _Svc([NOTES], {12: True})
    if case == "off":
        desk.on = False
    elif case == "nothing":
        desk.svc = _Svc([], {})
    elif case == "only_crew":
        desk.svc = _Svc([CREW], {11: True})
    else:
        desk.refused = True
    assert mod.read_front_app() is None


def test_a_failing_read_is_no_front_app(desk) -> None:
    class _Broken(_Svc):
        def list_apps(self) -> list[AppRef]:
            raise RuntimeError("boom")

    desk.svc = _Broken([], {})
    assert mod.read_front_app() is None


@pytest.mark.asyncio
async def test_a_summon_goes_over_the_windows_once(panel: _Panel, desk, monkeypatch) -> None:
    """An app that does not answer holds up each walk over them. A second one, for the apps that a
    request may name, would hold up a request that is made at once."""
    walks: list[int] = []

    class _Counted(_Svc):
        def list_apps(self) -> list[AppRef]:
            walks.append(1)
            return super().list_apps()

    async def warm(*_args: Any, **_kwargs: Any) -> bool:
        return True

    quick = Capabilities(max_in_flight=1, latency_ms=150)
    monkeypatch.setattr(gate, "is_enabled", lambda *_a, **_k: True)
    monkeypatch.setattr(gate, "capabilities", lambda *_a: quick)
    monkeypatch.setattr(gate, "warm", warm)
    desk.svc = _Counted([NOTES, MAIL], {12: True})
    status, body = await panel.call("POST", f"{BASE}/summon")
    assert (status, body["front_app"]["name"]) == (200, "Notes")
    listed = await finished(panel.agent.apps.get(), "the list of the apps")
    assert [app.name for app in listed[:2]] == ["Notes", "Mail"] and len(walks) == 1


# ── config ──


@pytest.mark.parametrize(
    ("raw", "speak"),
    [
        (None, False),
        ({}, False),
        ({"speak_replies": True}, True),
        ({"speak_replies": "true"}, False),
        ({"speak_replies": 1}, False),
        ("on", False),
    ],
)
def test_the_desktop_agent_section_parses(raw: Any, speak: bool) -> None:
    data = {} if raw is None else {"desktop_agent": raw}
    section = _build_computer_use_config(data).desktop_agent
    assert isinstance(section, ComputerUseDesktopAgentConfig)
    assert section.speak_replies is speak


def test_the_desktop_agent_section_holds_no_mode() -> None:
    """A mode ships with the code that reads it, so no key promises one before then."""
    fields = set(ComputerUseDesktopAgentConfig.__dataclass_fields__)
    assert fields == {"speak_replies", "start_mode"}
    section = _build_computer_use_config({"desktop_agent": {"mode": "realtime"}}).desktop_agent
    assert not hasattr(section, "mode")


def test_the_facts_read_the_live_config(monkeypatch) -> None:
    from kiro_crew.config import live as config_live

    cfg = SimpleNamespace(
        computer_use=SimpleNamespace(
            desktop_agent=ComputerUseDesktopAgentConfig(speak_replies=True)
        )
    )
    monkeypatch.setattr(config_live, "snapshot", lambda: cfg)
    assert mod._speak_replies() is True
    monkeypatch.setattr(config_live, "snapshot", lambda: SimpleNamespace(computer_use=None))
    assert mod._speak_replies() is False
