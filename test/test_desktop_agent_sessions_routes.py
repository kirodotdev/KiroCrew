"""The desktop agent's session tool routes, and the panel's answer to an open.

``dashboard.handlers.desktop_agent_sessions_routes``: the three strict routes answer a
desktop agent chat's attested session alone; the reads push nothing to any page (the
panel's UI is unchanged); an open asks the panel through one ``desktop_agent_open`` frame
and answers with the panel's outcome, a refusal or a timeout. The policy route gives the
tools to a desktop chat alone. The handlers run behind a stand-in middleware that
publishes the claims ``token_auth`` would.
"""

from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.computer_use.desktop_agent import hold as hold_mod
from kiro_crew.dashboard import desktop_agent_sessions as das
from kiro_crew.dashboard import session_activity
from kiro_crew.dashboard.desktop_agent_sessions import RosterUnavailable, slot_identity
from kiro_crew.dashboard.handlers import computer_use_desktop_agent as cuda
from kiro_crew.dashboard.handlers import desktop_agent_sessions_routes as routes
from kiro_crew.dashboard.handlers import sessions as sessions_mod
from kiro_crew.dashboard.handlers.sessions_parts import tool_policy
from kiro_crew.dashboard.state_parts.chat_slot import _ChatSlot
from kiro_crew.testing.wait import async_wait_until

OWNER = "owner-subject"
DESK = "dashboard:desk"
#: What ``token_auth`` publishes for each caller that is no machine: app, user, dashboard user.
CALLERS = {
    "owner": ("", OWNER, True),
    "teammate": ("", "teammate-subject", True),
    "app": ("someapp", OWNER, False),
}


def _slot(key: str, **attrs: Any) -> _ChatSlot:
    slot = _ChatSlot(key)
    for name, value in attrs.items():
        setattr(slot, name, value)
    return slot


def _target(key: str) -> str:
    """The target of the session *key* of :class:`_State`."""
    return f"session:{slot_identity(_slot(key, _dashboard_card_identity='9f'))}"


class _State:
    def __init__(self) -> None:
        self.owner_id = OWNER
        self.conversation_log = None
        self.reach = 1
        self.frames: list[dict[str, Any]] = []
        slots = [
            _slot("desk", _origin="desktop_agent"),
            _slot("app-desk", _origin="desktop_agent", _app="someapp"),
            _slot("plain"),
            _slot("login", title="Fix login page"),
            _slot("member-chat", memory_store="mate-store"),
        ]
        for slot in slots:
            slot._dashboard_card_identity = "9f"
        self._slots = {s.key: s for s in slots}
        self.rows = [
            {"key": "desk", "title": "Desktop", "surface": "", "origin": "desktop_agent"},
            {"key": "plain", "title": "Groceries", "surface": ""},
            {"key": "login", "title": "Fix login page", "surface": "", "pending_approval": True},
            {"key": "member-chat", "title": "Mate notes", "surface": ""},
        ]

    async def serialize_slots_yielding(self, dashboard_user: bool = False) -> list[dict]:
        ids = {key: slot._dashboard_card_identity for key, slot in self._slots.items()}
        links = {key: slot.linked_session_key for key, slot in self._slots.items()}
        return [
            {"incarnation": ids.get(r["key"]), "linked_session_key": links.get(r["key"]), **r}
            for r in self.rows
        ]

    def get_slot(self, key: str) -> Any:
        return self._slots.get(key)

    def folder_breadcrumb(self, folder_id: str, sep: str) -> str:
        return ""

    async def deliver_ws_host_owners(self, msg_type: str, data: Any) -> int:
        self.frames.append({"type": msg_type, "data": data})
        return self.reach


class _Who:
    def __init__(self) -> None:
        self.who = "internal"
        self.key = DESK


@pytest.fixture(autouse=True)
def _environment(_floor_monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.config.memory_sections import MemoryStoreConfig
    from kiro_crew.dashboard.session_control_parts import caller_access

    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    _floor_monkeypatch.setattr(
        "kiro_crew.sel.sel", lambda: SimpleNamespace(log_api_access=lambda **_: None)
    )
    cfg = SimpleNamespace(
        memory_stores={"mate-store": MemoryStoreConfig(owner_member="Mate")},
        degraded_sections=frozenset(),
        session_summary=SimpleNamespace(enabled=False),
    )
    _floor_monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls, *a, **k: cfg))
    _floor_monkeypatch.setattr(caller_access, "_store_is_member_owned", lambda store: False)
    _floor_monkeypatch.setattr(session_activity, "session_activity", lambda state, slot, **_: ())
    _floor_monkeypatch.setattr(cuda, "preview_on", lambda: True)
    _floor_monkeypatch.setattr(
        routes, "session_key_is_attested", lambda request, key: key != "dashboard:unproven"
    )


@pytest.fixture(autouse=True)
def hold(_floor_monkeypatch: pytest.MonkeyPatch) -> Any:
    """The person's hold on the run, on fakes: a run of the desktop chat, not held."""
    fake = hold_mod.Hold(
        idle_reader=lambda _type: 3600.0, frontmost=lambda _pid: False, interval=3600.0
    )
    _floor_monkeypatch.setattr(hold_mod, "get_hold", lambda: fake)
    fake.start_run(DESK)
    yield fake
    fake.reset()


def _app(who: _Who, state: _State, *, macos: bool = True) -> web.Application:
    @web.middleware
    async def claims(request: web.Request, handler: Any) -> web.StreamResponse:
        if who.who == "internal":
            request["internal_auth"] = True
            key = request.headers.get("X-Session-Key", "")
            request["peer_verified"] = key != "dashboard:unproven"
        else:
            app, user, dashboard = CALLERS[who.who]
            request["app"], request["user"], request["is_dashboard_user"] = app, user, dashboard
        return await handler(request)

    app = web.Application(middlewares=[claims])
    app["state"] = state
    app.router.add_get(routes.OVERVIEW_PATH, routes.api_desktop_agent_sessions_overview)
    app.router.add_get(routes.FIND_PATH, routes.api_desktop_agent_sessions_find)
    app.router.add_post(routes.OPEN_PATH, routes.api_desktop_agent_open_in_app)
    app.router.add_post(routes.OPENED_PATH, routes.api_desktop_agent_opened)
    cuda.bind_desktop_agent(app, is_macos=lambda: macos)
    return app


async def _client(who: _Who, state: _State, *, macos: bool = True) -> TestClient:
    client = TestClient(TestServer(_app(who, state, macos=macos)))
    await client.start_server()
    return client


async def _call(client: TestClient, who: _Who, method: str, path: str, body: Any = None) -> Any:
    headers = {"X-Session-Key": who.key} if who.key else {}
    resp = await client.request(method, path, json=body, headers=headers)
    return resp.status, await resp.json()


STRICT = (
    ("GET", routes.OVERVIEW_PATH, None),
    ("GET", f"{routes.FIND_PATH}?q=login", None),
    ("POST", routes.OPEN_PATH, {"target": _target("login")}),
)


# ── who is answered ──


@pytest.mark.asyncio
@pytest.mark.parametrize("method, path, body", STRICT)
@pytest.mark.parametrize(
    "key, code",
    [
        ("dashboard:plain", "not_desktop_agent"),
        ("dashboard:app-desk", "not_desktop_agent"),
        ("dashboard:missing", "not_desktop_agent"),
        ("subagent:desk:1", "not_desktop_agent"),
        ("slack:1.2", "not_desktop_agent"),
        ("dashboard:unproven", "session_unattested"),
        ("", "session_unattested"),
    ],
)
async def test_any_caller_but_a_desktop_chat_is_refused(method, path, body, key, code) -> None:
    who, state = _Who(), _State()
    who.key = key
    client = await _client(who, state)
    try:
        status, answer = await _call(client, who, method, path, body)
    finally:
        await client.close()
    assert (status, answer["code"]) == (403, code)
    assert state.frames == []


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", sorted(CALLERS))
@pytest.mark.parametrize("method, path, body", STRICT)
async def test_no_browser_or_app_token_is_answered_even_with_the_desktop_key(
    method, path, body, caller
) -> None:
    who, state = _Who(), _State()
    who.who = caller
    client = await _client(who, state)
    try:
        status, answer = await _call(client, who, method, path, body)
    finally:
        await client.close()
    assert (status, answer["code"]) == (403, "session_unattested")


@pytest.mark.asyncio
@pytest.mark.parametrize("method, path, body", STRICT)
async def test_off_macos_every_route_is_not_found(method, path, body) -> None:
    who, state = _Who(), _State()
    client = await _client(who, state, macos=False)
    try:
        status, _answer = await _call(client, who, method, path, body)
    finally:
        await client.close()
    assert status == 404


@pytest.mark.asyncio
@pytest.mark.parametrize("method, path, body", STRICT)
async def test_with_the_feature_preview_off_no_tool_reads_or_opens(
    monkeypatch, method, path, body
) -> None:
    monkeypatch.setattr(cuda, "preview_on", lambda: False)
    read: list[int] = []
    who, state = _Who(), _State()

    async def _roster(_state: Any) -> Any:
        read.append(1)

    monkeypatch.setattr(routes, "read_roster", _roster)
    client = await _client(who, state)
    try:
        status, answer = await _call(client, who, method, path, body)
    finally:
        await client.close()
    assert (status, answer["code"]) == (409, "desktop_agent_off")
    assert read == [] and state.frames == []


# ── the reads ──


@pytest.mark.asyncio
async def test_the_overview_answers_the_model_and_shows_nothing_new() -> None:
    who, state = _Who(), _State()
    client = await _client(who, state)
    try:
        status, answer = await _call(client, who, "GET", routes.OVERVIEW_PATH)
    finally:
        await client.close()
    assert status == 200 and answer["ok"] is True
    # The member's chat and the desktop chat itself are left out.
    assert {s["target"] for s in answer["sessions"]} == {_target("login"), _target("plain")}
    assert answer["say"] == (
        '2 sessions, 1 idle. Waiting for you: "Fix login page". ' "1 private session was not read."
    )
    # The panel's UI is unchanged: a read pushes no frame to any page.
    assert state.frames == []


@pytest.mark.asyncio
async def test_an_unreadable_roster_is_a_clear_refusal(monkeypatch) -> None:
    from kiro_crew.config.loader import KiroCrewConfig

    broken = SimpleNamespace(degraded_sections=frozenset({"*"}), memory_stores={})
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls, *a, **k: broken))
    who, state = _Who(), _State()
    client = await _client(who, state)
    try:
        results = [await _call(client, who, m, p, b) for m, p, b in STRICT]
    finally:
        await client.close()
    assert [(s, a["code"]) for s, a in results] == [(503, "roster_unavailable")] * 3


@pytest.mark.asyncio
async def test_the_find_answers_the_best_match_and_shows_nothing_new() -> None:
    who, state = _Who(), _State()
    client = await _client(who, state)
    try:
        status, answer = await _call(
            client, who, "GET", f"{routes.FIND_PATH}?q=fixing+the+login+page"
        )
        short = await _call(client, who, "GET", f"{routes.FIND_PATH}?q=+")
        long = await _call(client, who, "GET", f"{routes.FIND_PATH}?q={'a' * 201}")
    finally:
        await client.close()
    assert status == 200
    assert [m["target"] for m in answer["matches"]] == [_target("login")]
    assert short[0] == long[0] == 400 and short[1]["code"] == "invalid_query"
    assert state.frames == []


@pytest.mark.asyncio
async def test_the_find_reads_past_the_newest_two_hundred() -> None:
    who, state = _Who(), _State()
    for i in range(300):
        stamp = "2026-01-01T00:00:00+00:00" if i == 299 else "2026-12-01T00:00:00+00:00"
        title = "Quarterly forecast" if i == 299 else f"Chat {i}"
        state._slots[f"s{i}"] = _slot(f"s{i}", title=title)
        state.rows.append({"key": f"s{i}", "title": title, "surface": "", "last_turn_ts": stamp})
    client = await _client(who, state)
    try:
        status, answer = await _call(client, who, "GET", f"{routes.FIND_PATH}?q=forecast")
    finally:
        await client.close()
    assert status == 200 and [m["target"] for m in answer["matches"]] == [
        f"session:{slot_identity(state._slots['s299'])}"
    ]


@pytest.mark.asyncio
async def test_a_find_reads_the_summaries_and_the_chats_under_one_limit(monkeypatch) -> None:
    from kiro_crew.dashboard import desktop_agent_sessions_find as finder

    given: list[float] = []

    async def _summaries(_state: Any, entries: Any, within: float) -> Any:
        # The summaries take six seconds of the loop's own clock.
        loop = asyncio.get_running_loop()
        started = loop.time
        monkeypatch.setattr(loop, "time", lambda: started() + 6)
        given.append(within)
        return entries

    async def _find(
        _log: Any, _entries: Any, _query: str, *, within: float, **_: Any
    ) -> dict[str, Any]:
        given.append(within)
        return {"say": "", "matches": []}

    monkeypatch.setattr(routes, "with_summaries", _summaries)
    monkeypatch.setattr(finder, "find", _find)
    who, state = _Who(), _State()
    client = await _client(who, state)
    try:
        status, _answer = await _call(client, who, "GET", f"{routes.FIND_PATH}?q=login")
    finally:
        await client.close()
    assert status == 200
    summaries, chats = given
    assert summaries == finder.CONTENT_WAIT_S and chats <= summaries - 6


@pytest.mark.asyncio
async def test_a_report_for_an_engine_that_cuts_results_fits_its_limit(monkeypatch) -> None:
    from kiro_crew import skills_body_reads

    asked: list[Any] = []

    def _budget(_sessions: Any, key: str) -> dict[str, int]:
        asked.append(key)
        return {"read_budget": 500}

    monkeypatch.setattr(skills_body_reads, "kas_read_budget", _budget)
    who, state = _Who(), _State()
    client = await _client(who, state)
    try:
        _status, answer = await _call(client, who, "GET", routes.OVERVIEW_PATH)
    finally:
        await client.close()
    assert asked == [DESK]
    assert [r["target"] for r in answer["sessions"]] == [_target("login")] and answer["more"] == 1


# ── the open ──


@pytest.mark.asyncio
async def test_an_open_asks_the_panel_and_answers_once_it_is_shown() -> None:
    who, state = _Who(), _State()
    client = await _client(who, state)
    before = int(time.time() * 1000)
    try:
        opening = asyncio.ensure_future(
            client.post(
                routes.OPEN_PATH,
                json={"target": _target("login")},
                headers={"X-Session-Key": DESK},
            )
        )
        await async_wait_until(lambda: state.frames, describe=lambda: "no open frame was sent")
        (frame,) = state.frames
        assert frame["type"] == routes.OPEN_EVENT
        # Only what the panel reads (``readDesktopAgentOpen``).
        open_id = frame["data"]["id"]
        ends = frame["data"]["expires_at"]
        assert frame["data"] == {
            "id": open_id,
            "route": f"/chat?sid=login&live={_target('login').removeprefix('session:')}",
            "expires_at": ends,
        }
        # The app may raise the window for less long than the answer is waited for.
        assert isinstance(ends, int)
        assert before <= ends - routes.OPEN_SHOW_WITHIN_S * 1000 <= time.time() * 1000
        assert 0 < routes.OPEN_SHOW_WITHIN_S < routes.OPEN_ANSWER_TIMEOUT_S
        # The panel's answer, as ``api_desktop_agent_opened`` sets it (tested below).
        routes._pending[open_id].answer.set_result(True)
        resp = await opening
        answer = await resp.json()
    finally:
        await client.close()
    assert resp.status == 200
    assert answer == {"ok": True, "title": "Fix login page"}
    assert routes._pending == {}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "act, said",
    [
        (lambda h: h.pause(), hold_mod.REFUSAL_PAUSED),
        (lambda h: h.pause(hold_mod.REASON_TAKEOVER), hold_mod.REFUSAL_PAUSED),
        (lambda h: h.stop(), hold_mod.REFUSAL_STOPPED),
        (lambda h: h.turn_ended(DESK), hold_mod.REFUSAL_NOT_RUNNING),
        (lambda h: h.start_run("dashboard:other-desk"), hold_mod.REFUSAL_NOT_RUNNING),
    ],
    ids=["paused", "took the app back", "stopped", "ended", "another request runs"],
)
async def test_an_open_waits_out_the_persons_hold_and_the_reads_still_answer(
    hold, act, said
) -> None:
    act(hold)
    who, state = _Who(), _State()
    client = await _client(who, state)
    try:
        status, answer = await _call(
            client, who, "POST", routes.OPEN_PATH, {"target": _target("login")}
        )
        reads = [await _call(client, who, m, p) for m, p, _body in STRICT[:2]]
    finally:
        await client.close()
    assert (status, answer["code"], answer["error"]) == (409, "run_held", said)
    assert state.frames == [], "the window was asked for while the person held the run"
    assert [s for s, _answer in reads] == [200, 200]


@pytest.mark.asyncio
async def test_a_resumed_run_opens_again(hold) -> None:
    hold.pause()
    hold.resume()
    who, state = _Who(), _State()
    state.reach = 0
    client = await _client(who, state)
    try:
        _status, answer = await _call(
            client, who, "POST", routes.OPEN_PATH, {"target": _target("login")}
        )
    finally:
        await client.close()
    assert answer["code"] == "not_opened", "past the hold, but no panel is open"


def _recreated(state: Any) -> None:
    state._slots["login"] = _slot("login", title="Another one")


def _taken_by_a_job(state: Any) -> None:
    # ``_bind_cron_slot`` binds the tab that is there to the job's transcript.
    state._slots["login"].linked_session_key = "cron:nightly"


def _left_the_sidebar(state: Any) -> None:
    # A hidden Slack chat is listed only while it waits on the person, who has now answered.
    (row,) = [r for r in state.rows if r["key"] == "login"]
    row.update(slack_list_hidden=True, pending_approval=False)


def _went_private(state: Any) -> None:
    state._slots["login"]._pending_memory_mode = "incognito"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change, allowed",
    [
        (lambda _state, _hold: None, True),
        (lambda state, _hold: _recreated(state), False),
        (lambda state, _hold: _taken_by_a_job(state), False),
        (lambda state, _hold: _went_private(state), False),
        (lambda state, _hold: _left_the_sidebar(state), False),
        (lambda state, _hold: setattr(state, "rows", None), False),
        (lambda _state, hold: hold.pause(), False),
        (lambda _state, hold: hold.stop(), False),
        (lambda _state, hold: hold.start_run(DESK), False),
        (lambda _state, _hold: setattr(cuda, "preview_on", lambda: False), False),
    ],
    ids=[
        "same",
        "recreated",
        "taken by a job",
        "private",
        "not listed",
        "unreadable",
        "paused",
        "stopped",
        "newer run",
        "preview off",
    ],
)
async def test_the_gateway_judges_an_open_again_when_its_turn_comes(hold, change, allowed) -> None:
    who, state = _Who(), _State()
    client = await _client(who, state)
    try:
        opening = asyncio.ensure_future(
            _call(client, who, "POST", routes.OPEN_PATH, {"target": _target("login")})
        )
        await async_wait_until(lambda: state.frames, describe=lambda: "no open frame was sent")
        open_id = state.frames[0]["data"]["id"]
        change(state, hold)
        assert await routes.may_still_open(state, open_id) is allowed
        routes._pending[open_id].answer.set_result(allowed)
        await opening
        assert await routes.may_still_open(state, open_id) is False, "nothing waits on it now"
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["pause", "preview off"])
async def test_a_change_while_the_list_is_read_still_holds_the_window(
    hold, monkeypatch, change
) -> None:
    who, state = _Who(), _State()
    client = await _client(who, state)
    listed = routes.still_listed

    async def changed_meanwhile(*args: Any) -> Any:
        kept = await listed(*args)
        if change == "pause":
            hold.pause()
        else:
            monkeypatch.setattr(cuda, "preview_on", lambda: False)
        return kept

    try:
        opening = asyncio.ensure_future(
            _call(client, who, "POST", routes.OPEN_PATH, {"target": _target("login")})
        )
        await async_wait_until(lambda: state.frames, describe=lambda: "no open frame was sent")
        open_id = state.frames[0]["data"]["id"]
        monkeypatch.setattr(routes, "still_listed", changed_meanwhile)
        assert await routes.may_still_open(state, open_id) is False
        routes._pending[open_id].answer.set_result(False)
        await opening
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_a_list_that_cannot_be_read_before_an_open_is_not_a_closed_session(
    monkeypatch,
) -> None:
    who, state = _Who(), _State()
    listed = routes.still_listed

    async def _unread(*_args: Any) -> Any:
        raise RosterUnavailable("the session list could not be read")

    client = await _client(who, state)
    ask = {"target": _target("login")}
    try:
        monkeypatch.setattr(routes, "still_listed", _unread)
        status, answer = await _call(client, who, "POST", routes.OPEN_PATH, ask)
        assert (status, answer["code"], state.frames) == (503, "roster_unavailable", [])

        monkeypatch.setattr(routes, "still_listed", listed)
        opening = asyncio.ensure_future(_call(client, who, "POST", routes.OPEN_PATH, ask))
        await async_wait_until(lambda: state.frames, describe=lambda: "no open frame was sent")
        open_id = state.frames[0]["data"]["id"]
        monkeypatch.setattr(routes, "still_listed", _unread)
        assert await routes.may_still_open(state, open_id) is False, "the shell opens nothing"
        routes._pending[open_id].answer.set_result(False)
        await opening
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("newer", ["resumed", "asked again"])
async def test_an_open_that_waits_past_its_run_is_not_the_next_ones(
    hold, monkeypatch, newer
) -> None:
    read = routes.read_roster

    async def _meanwhile(state: Any) -> Any:
        hold.pause()
        hold.resume() if newer == "resumed" else hold.start_run(DESK)
        return await read(state)

    monkeypatch.setattr(routes, "read_roster", _meanwhile)
    who, state = _Who(), _State()
    client = await _client(who, state)
    try:
        status, answer = await _call(
            client, who, "POST", routes.OPEN_PATH, {"target": _target("login")}
        )
    finally:
        await client.close()
    assert (status, answer["code"]) == (409, "run_held")
    assert routes.OPEN_EVENT not in [frame["type"] for frame in state.frames]


@pytest.mark.asyncio
@pytest.mark.parametrize("path", [routes.OVERVIEW_PATH, f"{routes.FIND_PATH}?q=login"])
async def test_a_list_that_cannot_be_read_again_answers_nothing(monkeypatch, path) -> None:
    who, state = _Who(), _State()

    async def _summaries(_state: Any, entries: Any, _within: float) -> Any:
        monkeypatch.setattr(state, "rows", None)
        return entries

    monkeypatch.setattr(routes, "with_summaries", _summaries)
    client = await _client(who, state)
    try:
        status, answer = await _call(client, who, "GET", path)
    finally:
        await client.close()
    assert (status, answer["code"]) == (503, "roster_unavailable")


@pytest.mark.asyncio
@pytest.mark.parametrize("path", [routes.OVERVIEW_PATH, f"{routes.FIND_PATH}?q=login"])
async def test_a_session_made_private_while_the_summaries_are_read_is_not_answered(
    monkeypatch, path
) -> None:
    who, state = _Who(), _State()

    async def _summaries(_state: Any, entries: Any, _within: float) -> Any:
        state._slots["login"]._pending_memory_mode = "incognito"
        return entries

    monkeypatch.setattr(routes, "with_summaries", _summaries)
    client = await _client(who, state)
    try:
        status, answer = await _call(client, who, "GET", path)
    finally:
        await client.close()
    assert status == 200 and "Fix login page" not in json.dumps(answer)


@pytest.mark.asyncio
async def test_a_session_that_turned_private_during_the_report_is_counted(monkeypatch) -> None:
    who, state = _Who(), _State()

    async def _summaries(_state: Any, entries: Any, _within: float) -> Any:
        state._slots["login"]._pending_memory_mode = "incognito"
        return entries

    monkeypatch.setattr(routes, "with_summaries", _summaries)
    client = await _client(who, state)
    try:
        _status, answer = await _call(client, who, "GET", routes.OVERVIEW_PATH)
    finally:
        await client.close()
    assert answer["say"] == "1 session: 1 idle. 2 private sessions were not read."


@pytest.mark.asyncio
@pytest.mark.parametrize("rows", ["none yet", "some"])
async def test_an_answer_while_the_gateway_opens_its_tabs_says_so(monkeypatch, rows) -> None:
    who, state = _Who(), _State()
    state.slot_list_rebuilding = True  # type: ignore[attr-defined]
    if rows == "none yet":
        state.rows = []

    client = await _client(who, state)
    try:
        _status, found = await _call(client, who, "GET", f"{routes.FIND_PATH}?q=invoices")
        _status, report = await _call(client, who, "GET", routes.OVERVIEW_PATH)
        assert found["say"].endswith(das.STILL_OPENING) and das.STILL_OPENING in report["say"]
        assert report["say"].startswith("No open sessions yet." if rows == "none yet" else "2 ses")

        async def _opened(_state: Any, entries: Any, _within: float) -> Any:
            state.slot_list_rebuilding = False  # type: ignore[attr-defined]
            return entries

        monkeypatch.setattr(routes, "with_summaries", _opened)
        _status, report = await _call(client, who, "GET", routes.OVERVIEW_PATH)
        assert das.STILL_OPENING in report["say"], "the first of its two reads was partial"

        _status, report = await _call(client, who, "GET", routes.OVERVIEW_PATH)
        assert das.STILL_OPENING not in report["say"] and "yet" not in report["say"]
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("broken", ["at first", "at last"])
@pytest.mark.parametrize("path", [routes.OVERVIEW_PATH, f"{routes.FIND_PATH}?q=login+page"])
async def test_a_session_either_read_could_not_read_is_counted(
    monkeypatch, tmp_path, path, broken
) -> None:
    from kiro_crew.history import ConversationLog

    who, state = _Who(), _State()
    log = ConversationLog(base_dir=tmp_path / "log")
    state.conversation_log = log  # type: ignore[assignment]
    log.append("dashboard:login", "user", "sso")
    status = log.get_metadata_status
    unread = [broken == "at first"]
    monkeypatch.setattr(
        log,
        "get_metadata_status",
        lambda k: ({}, False) if unread[0] and "login" in k else status(k),
    )

    async def _summaries(_state: Any, entries: Any, _within: float) -> Any:
        unread[0] = broken == "at last"
        return entries

    monkeypatch.setattr(routes, "with_summaries", _summaries)
    client = await _client(who, state)
    try:
        _status, answer = await _call(client, who, "GET", path)
    finally:
        await client.close()
    assert "Fix login page" not in json.dumps(answer)
    said = (
        "1 session could not be read." if path == routes.OVERVIEW_PATH else "Not read: 1 session."
    )
    assert said in answer["say"]


@pytest.mark.asyncio
@pytest.mark.parametrize("app", ["demo-app", ["demo-app"], ""])
async def test_an_apps_transcript_resumed_under_a_plain_tab_is_an_apps(tmp_path, app) -> None:
    from kiro_crew.history import ConversationLog

    who, state = _Who(), _State()
    log = ConversationLog(base_dir=tmp_path / "log")
    state.conversation_log = log  # type: ignore[assignment]
    log.append("dashboard:login", "user", "sso")
    await asyncio.to_thread(log.update_metadata, "dashboard:login", {"app": app})
    client = await _client(who, state)
    try:
        _status, report = await _call(client, who, "GET", routes.OVERVIEW_PATH)
        _status, found = await _call(client, who, "GET", f"{routes.FIND_PATH}?q=sso")
    finally:
        await client.close()
    assert ("Fix login page" in json.dumps([report, found])) is (not app)
    assert ("1 private session was not read." in report["say"]) is True
    assert ("1 app session was not read." in report["say"]) is bool(app)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "on_disk",
    [
        "incognito",
        "unreadable",
        "a member's store",
        "a malformed store",
        "an empty list",
        "a zero",
        "persistent",
    ],
)
async def test_a_transcript_another_gateway_made_private_is_not_answered(
    monkeypatch, tmp_path, on_disk
) -> None:
    from kiro_crew.history import ConversationLog

    who, state = _Who(), _State()
    log = ConversationLog(base_dir=tmp_path / "log")
    state.conversation_log = log  # type: ignore[assignment]
    log.append("dashboard:login", "user", "sso")
    # This gateway's slot still says persistent.
    if on_disk == "unreadable":
        status = log.get_metadata_status
        monkeypatch.setattr(
            log, "get_metadata_status", lambda key: ({}, False) if "login" in key else status(key)
        )
    else:
        line = {
            "a member's store": {"memory_store": "mate-store"},
            "a malformed store": {"memory_store": ["mate-store"]},
            "an empty list": {"memory_store": []},
            "a zero": {"memory_store": 0},
        }.get(on_disk, {"memory_mode": on_disk, "memory_store": "default"})
        await asyncio.to_thread(log.update_metadata, "dashboard:login", line)
    state.reach = 0
    client = await _client(who, state)
    try:
        _status, report = await _call(client, who, "GET", routes.OVERVIEW_PATH)
        _status, found = await _call(client, who, "GET", f"{routes.FIND_PATH}?q=login+page")
        opened = await _call(client, who, "POST", routes.OPEN_PATH, {"target": _target("login")})
    finally:
        await client.close()
    shown = on_disk == "persistent"
    assert ("Not read: 1 session." in found["say"]) is (on_disk == "unreadable")
    assert ("Fix login page" in json.dumps([report, found])) is shown
    assert [s["target"] for s in report["sessions"]] == [
        _target(key) for key in (("login", "plain") if shown else ("plain",))
    ]
    counted = "2 private sessions were not read."
    if on_disk == "unreadable":
        counted = "1 private session was not read. 1 session could not be read."
    assert (counted in report["say"]) is not shown
    assert opened[1]["code"] == ("not_opened" if shown else "unknown_target")


@pytest.mark.asyncio
@pytest.mark.parametrize("turned", ["before", "during the read"])
@pytest.mark.parametrize(
    "sessions, path", [(6, f"{routes.FIND_PATH}?q=pay"), (52, routes.OVERVIEW_PATH)]
)
async def test_a_session_private_on_disk_is_in_no_number_past_the_rows_shown(
    monkeypatch, tmp_path, sessions, path, turned
) -> None:
    from kiro_crew.history import ConversationLog

    who, state = _Who(), _State()
    log = ConversationLog(base_dir=tmp_path / "log")
    state.conversation_log = log  # type: ignore[assignment]
    keys = [f"pay{i}" for i in range(sessions)]
    state._slots = {"desk": state._slots["desk"], **{k: _slot(k) for k in keys}}
    # The last one is the oldest: the sixth match, and past the fifty rows of a report.
    state.rows = [
        {"key": k, "title": f"Pay {i}", "surface": "", "last_ts": f"2026-12-01T00:{59 - i:02d}:00"}
        for i, k in enumerate(keys)
    ]

    def _turn() -> None:
        for key in keys:
            log.append(f"dashboard:{key}", "user", "hello")
        log.update_metadata(f"dashboard:{keys[-1]}", {"memory_mode": "incognito"})

    async def _summaries(_state: Any, entries: Any, _within: float) -> Any:
        if turned != "before":
            await asyncio.to_thread(_turn)
        return entries

    monkeypatch.setattr(routes, "with_summaries", _summaries)
    if turned == "before":
        await asyncio.to_thread(_turn)
    client = await _client(who, state)
    try:
        status, answer = await _call(client, who, "GET", path)
    finally:
        await client.close()
    assert status == 200
    if sessions == 6:
        assert (len(answer["matches"]), answer["more"]) == (5, 0)
        return
    assert (len(answer["sessions"]), answer["more"], answer["counts"]["idle"]) == (50, 1, 51)
    assert answer["say"].startswith("51 sessions: 51 idle.")
    assert answer["say"].endswith("1 private session was not read.")


def test_a_hold_that_cannot_be_read_refuses_the_open(monkeypatch) -> None:
    from kiro_crew.computer_use import desktop_agent

    def _broken() -> Any:
        raise RuntimeError("hold")

    monkeypatch.setattr(hold_mod, "get_hold", _broken)
    assert desktop_agent.open_refusal(DESK, 0) == hold_mod.REFUSAL_STOPPED


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "target",
    [_target("member-chat"), _target("desk"), _target("nope"), "location:nope", "location:"],
)
async def test_a_target_outside_the_roster_or_the_index_opens_nothing(target) -> None:
    who, state = _Who(), _State()
    client = await _client(who, state)
    try:
        status, answer = await _call(client, who, "POST", routes.OPEN_PATH, {"target": target})
    finally:
        await client.close()
    assert (status, answer["code"]) == (404, "unknown_target")
    assert state.frames == []


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [{}, {"target": ""}, {"target": 3}, {"target": "x" * 300}])
async def test_a_bad_target_is_refused(body) -> None:
    who, state = _Who(), _State()
    client = await _client(who, state)
    try:
        status, answer = await _call(client, who, "POST", routes.OPEN_PATH, body)
    finally:
        await client.close()
    assert (status, answer["code"]) == (400, "invalid_target")


@pytest.mark.asyncio
async def test_a_panel_that_could_not_show_it_is_a_refusal() -> None:
    who, state = _Who(), _State()
    client = await _client(who, state)
    try:
        opening = asyncio.ensure_future(
            _call(client, who, "POST", routes.OPEN_PATH, {"target": _target("login")})
        )
        await async_wait_until(lambda: state.frames, describe=lambda: "no open frame was sent")
        routes._pending[state.frames[0]["data"]["id"]].answer.set_result(False)
        status, answer = await opening
    finally:
        await client.close()
    assert (status, answer["code"]) == (409, "not_opened")


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [_recreated, _taken_by_a_job])
async def test_a_tab_that_shows_another_chat_since_the_find_is_not_opened(change) -> None:
    who, state = _Who(), _State()
    client = await _client(who, state)
    try:
        _status, found = await _call(client, who, "GET", f"{routes.FIND_PATH}?q=login")
        change(state)
        status, answer = await _call(
            client, who, "POST", routes.OPEN_PATH, {"target": found["matches"][0]["target"]}
        )
    finally:
        await client.close()
    assert (status, answer["code"]) == (404, "unknown_target")
    assert answer["error"] == "that session was closed"
    assert state.frames == []


@pytest.mark.asyncio
async def test_a_session_that_closes_before_the_open_is_sent_opens_nothing(monkeypatch) -> None:
    from kiro_crew.computer_use import desktop_agent

    who, state = _Who(), _State()

    def _closes(_key: str, _run: int) -> None:
        state._slots["login"] = _slot("login", title="Another one")

    monkeypatch.setattr(desktop_agent, "open_refusal", _closes)
    client = await _client(who, state)
    try:
        status, answer = await _call(
            client, who, "POST", routes.OPEN_PATH, {"target": _target("login")}
        )
    finally:
        await client.close()
    assert (status, answer["code"]) == (404, "unknown_target")
    assert state.frames == []


@pytest.mark.asyncio
async def test_a_row_named_only_because_another_left_says_its_summary_is_unread(
    monkeypatch,
) -> None:
    from kiro_crew.dashboard import desktop_agent_sessions as das

    monkeypatch.setattr(das, "OVERVIEW_MAX_ROWS", 1)
    who, state = _Who(), _State()

    async def _summaries(_state: Any, entries: Any, _within: float) -> Any:
        assert [e.slot for e in entries] == ["login"], "the one that waits for the person"
        del state._slots["login"]
        return entries

    monkeypatch.setattr(routes, "with_summaries", _summaries)
    client = await _client(who, state)
    try:
        _status, answer = await _call(client, who, "GET", routes.OVERVIEW_PATH)
    finally:
        await client.close()
    (row,) = answer["sessions"]
    assert (row["target"], row["summary_unread"]) == (_target("plain"), True)
    assert "1 summary was not read." in answer["say"]


@pytest.mark.asyncio
async def test_no_answer_from_the_panel_times_out(monkeypatch) -> None:
    monkeypatch.setattr(routes, "OPEN_ANSWER_TIMEOUT_S", 0)
    who, state = _Who(), _State()
    client = await _client(who, state)
    try:
        status, answer = await _call(
            client, who, "POST", routes.OPEN_PATH, {"target": _target("login")}
        )
    finally:
        await client.close()
    assert (status, answer["code"]) == (504, "panel_unanswered")
    assert routes._pending == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("answered, limit", [(True, 3600), (False, 3600), (None, 0)])
async def test_a_slow_tab_holds_neither_the_panels_answer_nor_the_limit(
    monkeypatch, answered, limit
) -> None:
    who, state = _Who(), _State()
    ended: list[str] = []

    async def _slow(_type: str, data: Any) -> int:
        if answered is not None:
            routes._pending[data["id"]].answer.set_result(answered)
        try:
            await asyncio.Event().wait()  # another tab that never takes the frame
        finally:
            ended.append("delivery")
        return 1

    monkeypatch.setattr(state, "deliver_ws_host_owners", _slow)
    # With an answer there, no part of the limit is waited out.
    monkeypatch.setattr(routes, "OPEN_ANSWER_TIMEOUT_S", limit)
    client = await _client(who, state)
    try:
        status, answer = await _call(
            client, who, "POST", routes.OPEN_PATH, {"target": _target("login")}
        )
        await async_wait_until(lambda: ended, describe=lambda: "the delivery was left running")
    finally:
        await client.close()
    want = {True: (200, None), False: (409, "not_opened"), None: (504, "panel_unanswered")}
    assert (status, answer.get("code")) == want[answered]
    assert routes._pending == {}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "hinder, code",
    [(None, "not_opened"), ("paused", "run_held"), ("preview", "desktop_agent_off")],
)
async def test_a_place_opens_without_the_session_list(monkeypatch, hold, hinder, code) -> None:
    from kiro_crew.dashboard.desktop_agent_sessions import OpenTarget

    async def _place(_raw: str, entries: Any) -> Any:
        assert entries == []
        return OpenTarget("/settings", "Settings")

    who, state = _Who(), _State()
    state.rows, state.reach = None, 0  # type: ignore[assignment]
    monkeypatch.setattr(routes, "open_target", _place)
    if hinder == "paused":
        hold.pause()
    if hinder == "preview":
        monkeypatch.setattr(cuda, "preview_on", lambda: False)
    client = await _client(who, state)
    try:
        body = {"target": "location:settings.row"}
        _status, answer = await _call(client, who, "POST", routes.OPEN_PATH, body)
        who.key = "dashboard:plain"
        refused, _answer = await _call(client, who, "POST", routes.OPEN_PATH, body)
    finally:
        await client.close()
    assert answer["code"] == code and refused == 403
    assert [f["type"] for f in state.frames] == ([] if hinder else [routes.OPEN_EVENT])


@pytest.mark.asyncio
async def test_no_socket_to_reach_answers_at_once() -> None:
    who, state = _Who(), _State()
    state.reach = 0
    client = await _client(who, state)
    try:
        status, answer = await _call(
            client, who, "POST", routes.OPEN_PATH, {"target": _target("login")}
        )
    finally:
        await client.close()
    assert (status, answer["code"]) == (409, "not_opened")


# ── the panel's answer ──


@pytest.mark.asyncio
async def test_the_answer_route_is_the_owner_s_and_names_a_waiting_open() -> None:
    owner, state = _Who(), _State()
    owner.who, owner.key = "owner", ""
    client = await _client(owner, state)
    future: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
    routes._pending["abc"] = routes._Open(future, "desk", 0, None)
    try:
        bad_id = await _call(client, owner, "POST", routes.OPENED_PATH, {"id": "", "opened": True})
        bad_flag = await _call(
            client, owner, "POST", routes.OPENED_PATH, {"id": "abc", "opened": 1}
        )
        unknown = await _call(
            client, owner, "POST", routes.OPENED_PATH, {"id": "zzz", "opened": True}
        )
        ok = await _call(client, owner, "POST", routes.OPENED_PATH, {"id": "abc", "opened": True})
        again = await _call(
            client, owner, "POST", routes.OPENED_PATH, {"id": "abc", "opened": False}
        )
    finally:
        routes._pending.pop("abc", None)
        await client.close()
    assert (bad_id[0], bad_id[1]["code"]) == (400, "invalid_id")
    assert (bad_flag[0], bad_flag[1]["code"]) == (400, "invalid_opened")
    assert (unknown[0], unknown[1]["code"]) == (404, "unknown_open")
    assert ok == (200, {"ok": True})
    assert (again[0], again[1]["code"]) == (404, "unknown_open")
    assert future.result() is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "caller, code",
    [
        ("internal", "internal_secret_required"),
        ("app", "dashboard_user_required"),
        ("teammate", "owner_only"),
    ],
)
async def test_the_answer_route_refuses_every_caller_but_the_owner(caller, code) -> None:
    who, state = _Who(), _State()
    who.who = caller
    client = await _client(who, state)
    waiting = asyncio.get_running_loop().create_future()
    routes._pending["abc"] = routes._Open(waiting, "desk", 0, None)
    try:
        status, answer = await _call(
            client, who, "POST", routes.OPENED_PATH, {"id": "abc", "opened": True}
        )
    finally:
        routes._pending.pop("abc", None)
        await client.close()
    assert (status, answer["code"]) == (403, code)
    assert not waiting.done()


# ── the policy give ──


def _policy_request(slot: Any, key: str) -> MagicMock:
    state = MagicMock()
    state.get_slot = MagicMock(return_value=slot)
    state.sessions = None
    request = MagicMock()
    request.headers = {"X-Session-Key": key}
    request.query = {}
    request.app = {"state": state}
    return request


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "slot_attrs, key, given",
    [
        ({"_origin": "desktop_agent"}, "dashboard:desk", True),
        ({"_origin": "desktop_agent", "_app": "someapp"}, "dashboard:desk", False),
        ({}, "dashboard:desk", False),
        ({"_origin": "desktop_agent"}, "dashboard:other", False),
        ({}, "cron:nightly", False),
    ],
)
@pytest.mark.parametrize("in_file", [False, True])
@pytest.mark.parametrize("preview", [True, False])
async def test_the_policy_route_gives_the_tools_to_a_desktop_chat_alone(
    tmp_path, monkeypatch, slot_attrs, key, given, in_file, preview
) -> None:
    monkeypatch.setattr(cuda, "preview_on", lambda: preview)
    given = given and preview
    slot = _slot("desk", **slot_attrs)
    slot.agent = "reviewer"
    monkeypatch.setattr(sessions_mod, "kiro_agents_dir", lambda: tmp_path)
    monkeypatch.setattr(sessions_mod, "_sel", lambda: MagicMock())
    # An agent's own file cannot give them.
    monkeypatch.setattr(
        tool_policy,
        "_read_managed_tool_policy_sync",
        lambda *_a: {"desktop_tools": True} if in_file else {},
    )

    request = _policy_request(slot, key)
    if key.startswith("cron:"):
        request.app["state"].sessions = MagicMock(get_agent=lambda _key: "reviewer")
    response = await sessions_mod.api_session_tool_policy(request)

    assert response.status == 200
    body = json.loads(response.body.decode("utf-8"))
    assert (body.get("desktop_tools") is True) is given
    assert "exclude" not in body
    if not given:
        assert "desktop_tools" not in body


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["opened", "settings window"])
async def test_a_sibling_route_answers_the_gates_own_refusal(monkeypatch, route) -> None:
    from kiro_crew.dashboard.handlers import computer_use_settings_window as window

    class _Falsy(web.Response):
        def __bool__(self) -> bool:  # as on some aiohttp versions
            return False

    async def _gate(_request: Any, _operation: str) -> Any:
        return None, _Falsy(status=403)

    monkeypatch.setattr(routes, "_gate", _gate)
    monkeypatch.setattr(window, "_gate", _gate)
    handler = {
        "opened": routes.api_desktop_agent_opened,
        "settings window": window.api_desktop_agent_settings_window,
    }[route]
    assert (await handler(None)).status == 403  # type: ignore[arg-type]
