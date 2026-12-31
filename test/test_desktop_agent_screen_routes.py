"""The desktop agent's drawing tools: who has them, their three routes, what ends a drawing.

``dashboard.handlers.desktop_agent_screen_routes`` answers a desktop agent chat's attested
session alone, as the session tools' routes do, and on a Mac only. The handlers run behind
the stand-in middleware of the session routes' tests, over a drawing on fakes. The hooks
that end one (Stop, Computer Use off, the gateway's end) run for real, and so do those that
must not (Pause, a turn's end, another chat's ask, an action).
"""

from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
import test_desktop_agent_sessions_routes as session_routes_tests
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from test_desktop_agent_drawing import LINE, TEXT, _World
from test_desktop_agent_sessions_routes import CALLERS, DESK, _app, _call, _State, _Who

from kiro_crew import mcp_core, mcp_tools, platform_compat, session_environment
from kiro_crew.computer_use import enable_state
from kiro_crew.computer_use.desktop_agent import drawing
from kiro_crew.computer_use.desktop_agent import hold as hold_mod
from kiro_crew.dashboard.handlers import computer_use_desktop_agent as cuda
from kiro_crew.dashboard.handlers import desktop_agent_screen_routes as routes
from kiro_crew.mcp_shared_listing import within_policy
from kiro_crew.mcp_shared_policy import ToolPolicy
from kiro_crew.mcp_tools import desktop_screen as tools
from kiro_crew.session_directive import CORE_MCP_SERVER

#: The sessions routes' own surroundings and run, for the same callers.
_environment = session_routes_tests._environment
_hold = session_routes_tests.hold

DRAW = {"items": [LINE, TEXT]}
STRICT = (
    ("POST", routes.DRAW_PATH, DRAW),
    ("POST", routes.CLEAR_PATH, {}),
    ("POST", routes.CLEAR_ITEMS_PATH, {"ids": ["1.1"]}),
)


class _Gateway:
    def __init__(self, client: TestClient, who: _Who, state: _State, world: _World) -> None:
        self.client, self.who, self.state, self.world = client, who, state, world

    async def call(self, path: str, body: Any) -> Any:
        return await _call(self.client, self.who, "POST", path, body)

    @property
    def agent(self) -> Any:
        return cuda.desktop_agent_for(self.client.server.app)  # type: ignore[union-attr]


async def _open(who: _Who, state: _State, world: _World, *, macos: bool = True) -> _Gateway:
    app: web.Application = _app(who, state, macos=macos)
    app.router.add_post(routes.DRAW_PATH, routes.api_desktop_agent_screen_draw)
    app.router.add_post(routes.CLEAR_PATH, routes.api_desktop_agent_screen_clear)
    app.router.add_post(routes.CLEAR_ITEMS_PATH, routes.api_desktop_agent_screen_clear_items)
    client = TestClient(TestServer(app))
    await client.start_server()
    return _Gateway(client, who, state, world)


@pytest.fixture
def world(monkeypatch) -> _World:
    made = _World()
    monkeypatch.setattr(drawing.Drawings, "_start_watch", lambda self: None)
    monkeypatch.setattr(drawing, "_shared", made.drawings)
    monkeypatch.setattr(enable_state, "load_state", lambda: {})
    monkeypatch.setattr(enable_state, "is_enabled", lambda _state: not made.off)
    return made


@pytest_asyncio.fixture
async def gateway(world):
    made = await _open(_Who(), _State(), world)
    yield made
    await made.client.close()


# ── who is answered ──


@pytest.mark.asyncio
@pytest.mark.parametrize("_method, path, body", STRICT)
@pytest.mark.parametrize(
    "key, code",
    [
        ("dashboard:plain", "not_desktop_agent"),
        ("dashboard:app-desk", "not_desktop_agent"),
        ("subagent:desk:1", "not_desktop_agent"),
        ("slack:1.2", "not_desktop_agent"),
        ("dashboard:unproven", "session_unattested"),
        ("", "session_unattested"),
    ],
)
async def test_any_caller_but_a_desktop_chat_is_refused(
    gateway, _method, path, body, key, code
) -> None:
    gateway.who.key = key
    status, answer = await gateway.call(path, body)
    assert (status, answer["code"]) == (403, code)
    assert gateway.world.child.scenes == []


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", sorted(CALLERS))
@pytest.mark.parametrize("_method, path, body", STRICT)
async def test_no_browser_or_app_token_is_answered(gateway, _method, path, body, caller) -> None:
    gateway.who.who = caller
    status, answer = await gateway.call(path, body)
    assert (status, answer["code"]) == (403, "session_unattested")


@pytest.mark.asyncio
@pytest.mark.parametrize("_method, path, body", STRICT)
async def test_off_macos_and_with_the_preview_off_nothing_is_drawn(
    world, monkeypatch, _method, path, body
) -> None:
    linux = await _open(_Who(), _State(), world, macos=False)
    try:
        assert (await linux.call(path, body))[0] == 404
    finally:
        await linux.client.close()
    monkeypatch.setattr(cuda, "preview_on", lambda: False)
    off = await _open(_Who(), _State(), world)
    try:
        status, answer = await off.call(path, body)
    finally:
        await off.client.close()
    assert (status, answer["code"]) == (409, "desktop_agent_off")
    assert world.child.scenes == []


def test_a_slack_shared_users_session_is_refused_by_path() -> None:
    from kiro_crew.dashboard import shared_turn

    assert "desktop-agent-screen" in shared_turn._OWNER_DATA_AREAS


# ── the routes ──


@pytest.mark.asyncio
async def test_a_draw_answers_what_is_shown_and_a_clear_how_many_went(gateway) -> None:
    status, answer = await gateway.call(routes.DRAW_PATH, DRAW)
    assert status == 200 and answer["ok"] is True
    assert (answer["drawn"], answer["on_screen"]) == (2, 2)
    assert await gateway.call(routes.CLEAR_PATH, {}) == (200, {"ok": True, "cleared": 2})
    assert await gateway.call(routes.CLEAR_PATH, {}) == (200, {"ok": True, "cleared": 0})


@pytest.mark.asyncio
async def test_a_clear_takes_the_ids_the_draw_answered(gateway) -> None:
    _status, answer = await gateway.call(routes.DRAW_PATH, DRAW)
    one = {"ids": answer["ids"][:1]}
    assert await gateway.call(routes.CLEAR_ITEMS_PATH, one) == (200, {"ok": True, "cleared": 1})
    assert gateway.world.on == answer["ids"][1:]
    # None is not all, and what is no list of ids clears nothing.
    assert await gateway.call(routes.CLEAR_ITEMS_PATH, {"ids": []}) == (
        200,
        {"ok": True, "cleared": 0},
    )
    for bad in ("1.2", [1], {}, None):
        assert (await gateway.call(routes.CLEAR_ITEMS_PATH, {"ids": bad}))[0] == 400
    assert gateway.world.on == answer["ids"][1:]


@pytest.mark.asyncio
async def test_a_clear_that_can_not_be_sure_says_so(gateway) -> None:
    await gateway.call(routes.DRAW_PATH, DRAW)
    gateway.world.child.hangs = True
    status, answer = await gateway.call(routes.CLEAR_PATH, {})
    assert (status, answer["code"]) == (409, "not_cleared") and "may still" in answer["error"]


@pytest.mark.asyncio
async def test_a_clear_before_anything_was_drawn_makes_nothing(gateway, monkeypatch) -> None:
    monkeypatch.setattr(drawing, "_shared", None)
    assert await gateway.call(routes.CLEAR_PATH, {}) == (200, {"ok": True, "cleared": 0})
    assert drawing.made() is None


@pytest.mark.asyncio
async def test_a_wrong_or_a_huge_body_is_refused(gateway) -> None:
    status, answer = await gateway.call(routes.DRAW_PATH, {"items": []})
    assert (status, answer["code"]) == (400, "invalid_drawing")
    big = {"items": [{"kind": "text", "text": "x" * routes.MAX_BODY_BYTES}]}
    assert (await gateway.call(routes.DRAW_PATH, big))[0] == 413
    assert (await gateway.call(routes.DRAW_PATH, [1]))[0] == 400
    assert gateway.world.child.scenes == []


@pytest.mark.asyncio
@pytest.mark.parametrize("held", ["pause", "stop", "ended"])
async def test_while_the_person_holds_the_run_nothing_new_is_drawn(gateway, held) -> None:
    hold = hold_mod.get_hold()
    {"pause": hold.pause, "stop": hold.stop, "ended": lambda: hold.turn_ended(DESK)}[held]()
    status, answer = await gateway.call(routes.DRAW_PATH, DRAW)
    assert (status, answer["code"]) == (409, "not_drawn")
    assert gateway.world.child.scenes == []
    assert (await gateway.call(routes.CLEAR_PATH, {}))[0] == 200


@pytest.mark.asyncio
async def test_computer_use_off_draws_nothing(gateway) -> None:
    gateway.world.off = "off"
    status, answer = await gateway.call(routes.DRAW_PATH, DRAW)
    assert (status, answer["code"]) == (409, "not_drawn") and "off" in answer["error"]


@pytest.mark.asyncio
async def test_the_audit_names_the_call_and_never_the_text(gateway, monkeypatch) -> None:
    rows: list[dict] = []
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.sel",
        lambda: SimpleNamespace(log_api_access=lambda **row: rows.append(row)),
    )
    await gateway.call(routes.DRAW_PATH, {"items": [{**TEXT, "text": "my own words"}]})
    await gateway.call(routes.CLEAR_PATH, {})
    gateway.who.key = "dashboard:plain"
    await gateway.call(routes.DRAW_PATH, DRAW)
    assert [(r["operation"], r["outcome"], r["resources"]) for r in rows] == [
        (routes.OP_DRAW, "allowed", "/api/desktop-agent-screen"),
        (routes.OP_CLEAR, "allowed", "/api/desktop-agent-screen"),
        (routes.OP_DRAW, "denied", "/api/desktop-agent-screen"),
    ]
    assert "own words" not in json.dumps(rows)


@pytest.mark.asyncio
async def test_a_call_whose_every_item_is_refused_is_audited_as_denied(
    gateway, monkeypatch
) -> None:
    rows: list[dict] = []
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.sel",
        lambda: SimpleNamespace(log_api_access=lambda **row: rows.append(row)),
    )
    status, answer = await gateway.call(routes.DRAW_PATH, {"items": [{"kind": "image"}]})
    assert status == 200 and answer["drawn"] == 0
    await gateway.call(routes.DRAW_PATH, DRAW)
    assert [(r["outcome"], r["error"]) for r in rows] == [
        ("denied", "not_drawn"),
        ("allowed", ""),
    ]


@pytest.mark.asyncio
async def test_a_chat_that_may_not_draw_any_more_is_told_why(gateway, monkeypatch) -> None:
    await gateway.call(routes.DRAW_PATH, DRAW)
    why_off = gateway.world.drawings.shown[0].why_off
    assert why_off() == ""
    monkeypatch.setitem(session_environment._remote_workspaces, DESK, ("box", "/w"))
    assert why_off() == "its chat runs on another computer"
    monkeypatch.delitem(session_environment._remote_workspaces, DESK)
    monkeypatch.setattr(cuda, "preview_on", lambda: False)
    assert why_off() == "Ask Kiro Crew is off"
    monkeypatch.setattr(cuda, "preview_on", lambda: True)

    def unreadable(_state: Any) -> bool:
        raise OSError("no")

    monkeypatch.setattr(enable_state, "is_enabled", unreadable)
    assert why_off() == "Computer Use is off"
    monkeypatch.setattr(enable_state, "is_enabled", lambda _state: True)
    del gateway.state._slots["desk"]
    assert why_off() == "its chat is closed"
    await gateway.world.look()
    assert gateway.world.over


@pytest.mark.asyncio
async def test_the_display_is_the_one_of_the_app_the_person_asked_about(gateway) -> None:
    gateway.agent.front = cuda.FrontApp("Other", "x", pid=502)
    _status, answer = await gateway.call(routes.DRAW_PATH, DRAW)
    assert answer["display"] == 2
    hold_mod.get_hold().note_target("Editor", 501)
    _status, answer = await gateway.call(routes.DRAW_PATH, DRAW)
    assert answer["display"] == 1


@pytest.mark.asyncio
async def test_a_clear_that_comes_while_the_caller_is_checked_ends_the_draw(
    gateway, monkeypatch
) -> None:
    check = routes.sessions_routes._desktop_caller
    hits: list[str] = []

    async def slow(request: Any, operation: str, **kw: Any) -> Any:
        if operation == routes.OP_DRAW and not hits:
            hits.append(operation)
            assert (await gateway.call(routes.CLEAR_PATH, {}))[0] == 200
        return await check(request, operation, **kw)

    monkeypatch.setattr(routes.sessions_routes, "_desktop_caller", slow)
    status, answer = await gateway.call(routes.DRAW_PATH, DRAW)
    assert hits and (status, answer["code"]) == (409, "not_drawn")
    assert gateway.world.child.scenes == []
    assert (await gateway.call(routes.DRAW_PATH, DRAW))[0] == 200


# ── what ends one, through the real hooks ──


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["the panel's Stop", "the chat's Stop", "Computer Use off"])
async def test_what_the_person_ends_takes_a_drawing_down(gateway, monkeypatch, how) -> None:
    from kiro_crew.dashboard import chat_handlers

    await gateway.call(routes.DRAW_PATH, DRAW)
    assert gateway.world.on == ["1.1", "1.2"]
    hold_mod.get_hold().turn_ended(DESK)  # it outlives its run
    if how == "Computer Use off":
        cuda.computer_use_turned_off()
    elif how == "the panel's Stop":
        request = SimpleNamespace(
            app=gateway.client.server.app, get=lambda *_a: None, query={"lost": "1"}
        )

        async def passes(_request: Any, _operation: str) -> Any:
            return gateway.agent, None

        async def payload() -> dict:
            return {}

        monkeypatch.setattr(cuda, "_gate", passes)
        monkeypatch.setattr(gateway.agent, "payload", payload)
        # The app sends this one when the panel's page is gone, and nobody pressed.
        await cuda.api_desktop_agent_stop(request)  # type: ignore[arg-type]
        await gateway.world.settle()
        assert gateway.world.on == ["1.1", "1.2"]
        assert hold_mod.get_hold().snapshot().state == "stopped"
        # A Stop sent again says when it was pressed. What was asked for since goes on, and what
        # was drawn since stays; so does all of a run when only the drawing part is left.
        gateway.agent.asked_at = asyncio.get_running_loop().time()
        run = hold_mod.get_hold().start_run(DESK)
        assert run.state == "running"
        gateway.world.now += 60
        for ago, more in ((3600, {}), (3600, {"drawn": "1"}), (30, {"drawn": "1"})):
            request.query = {"pressed": str(int((time.time() - ago) * 1000)), **more}
            await cuda.api_desktop_agent_stop(request)  # type: ignore[arg-type]
            await gateway.world.settle()
            assert gateway.world.over is (ago == 30)
            assert hold_mod.get_hold().snapshot().state == "running"
        await gateway.call(routes.DRAW_PATH, DRAW)
        hold_mod.get_hold().turn_ended(DESK)
        request.query = {}
        await cuda.api_desktop_agent_stop(request)  # type: ignore[arg-type]
    else:

        async def stopped(*_a: Any, **_kw: Any) -> dict:
            return {"ok": True}

        monkeypatch.setattr(chat_handlers, "stop_slot_turn_for_person", stopped)
        monkeypatch.setattr(chat_handlers, "deny_app_slot_access", lambda *_a: None)
        monkeypatch.setattr(chat_handlers, "_app_cancel_denied", lambda *_a: None)
        monkeypatch.setattr(chat_handlers, "_cancel_target", lambda _slot: DESK)
        for who, over in (({"app": "x"}, False), ({"internal_auth": True}, False), ({}, True)):
            request = SimpleNamespace(
                app={"state": gateway.state},
                match_info={"slot": "desk"},
                query={},
                get=lambda key, default=None, who=who: who.get(key, default),
            )
            await chat_handlers.api_chat_slot_stop(request)  # type: ignore[arg-type]
            await gateway.world.settle()
            assert gateway.world.over is over
            # As after the panel's Stop, a routine that waits does not start right behind it.
            assert (gateway.agent.stopped_at > 0) is over
    await gateway.world.settle()
    assert gateway.world.over


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "asked, pressed, stops, went_on",
    [
        (300, None, True, False),
        (300, 200, True, False),
        (100, 200, False, False),
        (100, None, True, False),
        (300, 200, False, True),
        (300, None, True, True),
    ],
    ids=[
        "the first try",
        "sent again",
        "sent again, asked for since",
        "the first try, just asked",
        "sent again, for a run that is over: one that was set aside goes on since",
        "the first try, for one that was set aside and goes on",
    ],
)
async def test_a_stop_goes_by_when_the_request_was_made_not_by_when_its_run_began(
    gateway, monkeypatch, asked, pressed, stops, went_on
) -> None:
    """The run begins some time after its request, here after the press."""

    async def passes(_request: Any, _operation: str) -> Any:
        return gateway.agent, None

    async def payload() -> dict:
        return {}

    def ends(agent: Any, _run: Any, **_more: Any) -> None:
        agent.stop = SimpleNamespace(work=asyncio.get_running_loop().create_future())
        agent.stop.work.set_result(None)

    monkeypatch.setattr(cuda, "_gate", passes)
    monkeypatch.setattr(cuda, "begin_stop", ends)
    monkeypatch.setattr(gateway.agent, "payload", payload)
    gateway.agent.asked_at = asyncio.get_running_loop().time() - asked
    hold = hold_mod.get_hold()
    assert hold.start_run(DESK).state == "running"
    if went_on:
        waits = hold.turn_left_helpers(hold.snapshot().run_id)
        hold.start_run("dashboard:desk-2", past=waits.run_id)
        hold.turn_ended("dashboard:desk-2")
        await gateway.agent.goes_on(gateway.state._slots["desk"])
        assert hold.snapshot().session_key == DESK
    query = {} if pressed is None else {"pressed": str(int((time.time() - pressed) * 1000))}
    request = SimpleNamespace(app=gateway.client.server.app, get=lambda *_a: None, query=query)
    await cuda.api_desktop_agent_stop(request)  # type: ignore[arg-type]
    assert (hold.snapshot().state == "stopped") is stops


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "how", ["pause", "taken back", "turn over", "another chat's ask", "a routine's time is over"]
)
async def test_what_only_moves_the_run_leaves_the_drawing(gateway, how) -> None:
    from kiro_crew.dashboard.chat_turn import queue_cycle

    slot, hold = gateway.state._slots["desk"], hold_mod.get_hold()
    await gateway.call(routes.DRAW_PATH, DRAW)
    if how == "pause":
        hold.pause()
    elif how == "taken back":
        hold.pause(hold_mod.REASON_TAKEOVER)
    elif how == "turn over":  # also one that failed: its end has one path
        await queue_cycle._end_desktop_agent_turn(gateway.state, slot)
        assert hold.snapshot().state == "idle"
    elif how == "another chat's ask":
        hold.start_run("dashboard:next")
    else:
        hold.stop()
    await gateway.world.settle()
    await gateway.world.look()
    assert gateway.world.on == ["1.1", "1.2"]


@pytest.mark.asyncio
async def test_the_gateways_end_ends_it(world) -> None:
    gateway = await _open(_Who(), _State(), world)
    try:
        await gateway.call(routes.DRAW_PATH, DRAW)
        assert world.child.up
    finally:
        await gateway.client.close()
    assert world.over


# ── the tools ──


NAMES = [tools.DRAW_TOOL, tools.CLEAR_TOOL]


@pytest.mark.parametrize("mac", [True, False])
def test_only_a_desktop_chat_on_a_mac_lists_them(monkeypatch, mac) -> None:
    monkeypatch.setattr(platform_compat, "IS_MACOS", mac)
    given = ToolPolicy(frozenset(), "", desktop_tools=True)
    listed = [t["name"] for t in within_policy(CORE_MCP_SERVER, [], given)]
    assert [n for n in listed if n in NAMES] == (NAMES if mac else [])
    assert "sessions_find" in listed
    assert given.gives_desktop_tool(CORE_MCP_SERVER, tools.DRAW_TOOL) is mac
    assert within_policy(CORE_MCP_SERVER, [], ToolPolicy(frozenset(), "")) == []
    assert not set(NAMES) & {t["name"] for t in mcp_tools.build_tool_list()}
    withheld = ToolPolicy(frozenset({tools.DRAW_TOOL}), "", desktop_tools=True)
    assert not withheld.gives_desktop_tool(CORE_MCP_SERVER, tools.DRAW_TOOL)


def test_every_ask_says_that_the_agent_can_draw() -> None:
    text = cuda.request_entry_text(cuda.PromptFront(), screenshots=False)
    assert text.count("You can write and draw on the whole screen with screen_draw") == 1


# ── the approval card ──


@pytest.fixture
def desk_chat(monkeypatch) -> None:
    """The lookups a gateway installs: one desktop agent chat, and its sub-agent."""
    from kiro_crew.computer_use.desktop_agent import identity

    monkeypatch.setattr(platform_compat, "IS_MACOS", True)
    origins = {DESK: "desktop_agent"}
    parents = {"subagent:desk:1": DESK}
    monkeypatch.setattr(identity, "_lookups", None)
    identity.install_lookups(
        slot_origin=lambda key: origins.get(key, ""), parent_of=lambda key: parents.get(key, "")
    )


def _asks(tool: str, *, server: str = CORE_MCP_SERVER, config: Any = None, **surface: Any) -> bool:
    """Whether the call gets a card, on the gate the dashboard asks."""
    from denied_builtins_on import manager_with_builtins_on

    from kiro_crew.hooks import TOOL_ALLOW, TOOL_AUTO_APPROVE

    trusted = surface.pop("trusted", True)
    verdict = manager_with_builtins_on(**(config or {})).on_tool_call(
        f"Running: @{server}/{tool}",
        mcp_server_name=server,
        mcp_tool_name=tool,
        mcp_identity_trusted=trusted,
        **{"session_key": DESK, **surface},
    )
    assert verdict.action in (TOOL_ALLOW, TOOL_AUTO_APPROVE)
    assert not verdict.read_only or tool in ("sessions_overview", "sessions_find")
    return verdict.action == TOOL_ALLOW


@pytest.mark.parametrize("reads", [False, True])
@pytest.mark.parametrize("name", NAMES)
def test_the_desktop_chat_draws_without_a_card(desk_chat, name, reads) -> None:
    assert not _asks(name, trust_reads=reads)


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize(
    "other",
    [
        {"session_key": "dashboard:plain"},
        {"session_key": "subagent:desk:1"},
        {"session_key": "slack:1.2"},
        {"session_key": ""},
        {"app": "someapp"},
        {"trusted": False},
        {"server": "other-core"},
        {"classifier_only": True},
        {"config": {"confirm_tools": ["@kirocrew-core/screen_*"]}},
        {"config": {"defer_reads_to_approver": True}},
    ],
)
def test_every_other_caller_and_a_mode_that_must_ask_keep_the_card(desk_chat, name, other) -> None:
    assert _asks(name, trust_reads=True, **other)


def test_off_macos_the_card_stays(desk_chat, monkeypatch) -> None:
    monkeypatch.setattr(platform_compat, "IS_MACOS", False)
    assert _asks("screen_draw")


def test_every_other_tool_of_the_desktop_chat_keeps_its_card(desk_chat) -> None:
    others = [n for n in mcp_tools.build_tool_names() if n not in NAMES]
    assert len(others) > 50 and "open_in_app" in others
    assert [n for n in others if not _asks(n)] == []
    assert _asks("computer_click", server="kirocrew-computer")
    assert _asks("Screen_Draw") and _asks("screen_draw2")


def test_the_exempt_names_are_the_two_drawing_tools() -> None:
    from kiro_crew.computer_use import desktop_agent

    assert desktop_agent.DRAWING_TOOLS == set(mcp_tools.GIVEN_DOMAINS["desktop_screen"])


@pytest.fixture
def posted(monkeypatch) -> Any:
    calls: list[tuple] = []
    answers: list[Any] = []

    def post(path: str, body: dict, **kw: Any) -> Any:
        calls.append((path, body, kw["session_key"]))
        return answers.pop(0)

    monkeypatch.setattr(mcp_core, "require_strict_session_key", lambda _m: (DESK, ""))
    monkeypatch.setattr(mcp_core, "_post", post)
    return SimpleNamespace(calls=calls, answers=answers)


def test_the_tools_send_the_arguments_and_tell_the_answer(posted) -> None:
    posted.answers += [
        {"ok": True, "drawn": 2},
        {"ok": True, "cleared": 2},
        {"ok": True, "cleared": 0},
        {"ok": True, "cleared": 1},
    ]
    assert json.loads(mcp_tools.dispatch("screen_draw", DRAW)) == {"drawn": 2}
    assert mcp_tools.dispatch("screen_clear", {}) == "Your drawing is off the screen."
    assert tools.screen_clear("screen_clear", {}) == "You had nothing on the screen."
    some = mcp_tools.dispatch("screen_clear", {"ids": ["1.1", "1.2"]})
    assert some == "1 of those items cleared; the rest of your drawing stays."
    assert posted.calls[3] == (routes.CLEAR_ITEMS_PATH, {"ids": ["1.1", "1.2"]}, DESK)
    assert posted.calls[0] == (routes.DRAW_PATH, DRAW, DESK)
    assert posted.calls[1] == (routes.CLEAR_PATH, {}, DESK)


@pytest.mark.parametrize("answer", [None, {"error": "gone", "transport_error": True}])
def test_a_lost_answer_claims_neither(posted, answer) -> None:
    posted.answers += [answer, answer]
    for said in (tools.screen_draw("", DRAW), tools.screen_clear("", {})):
        assert "it is not known whether the screen changed" in said


@pytest.mark.parametrize("answer", [{"error": "the screen is locked"}, {}])
def test_a_fault_is_a_clear_error(posted, answer) -> None:
    posted.answers += [answer, answer]
    for said in (tools.screen_draw("", DRAW), tools.screen_clear("", {})):
        assert said.startswith("Error: ") and len(said) > 30


def test_a_session_that_is_not_verified_sends_nothing(posted, monkeypatch) -> None:
    monkeypatch.setattr(mcp_core, "require_strict_session_key", lambda message: ("", message))
    assert "could not be verified, so nothing was drawn" in tools.screen_draw("", DRAW)
    assert posted.calls == []


def test_the_argument_schema_takes_what_the_tool_declares() -> None:
    from kiro_crew.validation import MCP_CORE_SCHEMAS, ValidationError, validate_tool_args

    full = {**DRAW, "app": "Editor", "display": 2, "seconds": 10**9}
    assert validate_tool_args(full, MCP_CORE_SCHEMAS["screen_draw"])["items"] == DRAW["items"]
    for bad in ({}, {"items": [LINE] * 25}, {**DRAW, "seconds": 0}, {**DRAW, "x": 1}):
        with pytest.raises(ValidationError):
            validate_tool_args(bad, MCP_CORE_SCHEMAS["screen_draw"])
    assert validate_tool_args({"ids": ["1.1"]}, MCP_CORE_SCHEMAS["screen_clear"])["ids"] == ["1.1"]
    for bad in ({"ids": [1]}, {"ids": ["1.1"] * 41}, {"x": 1}):
        with pytest.raises(ValidationError):
            validate_tool_args(bad, MCP_CORE_SCHEMAS["screen_clear"])


def test_the_tools_say_what_ends_a_drawing_and_when_to_clear_it() -> None:
    draw, clear = (tool["description"] for tool in tools.schemas())
    for word in ("screen_clear", "Stop", "Computer Use or Ask Kiro Crew", "chat closed", "hidden"):
        assert word in draw, word
    assert "by your own judgement" in clear and "Not merely because a turn" in clear
    seconds = tools.schemas()[0]["inputSchema"]["properties"]["seconds"]
    assert "maximum" not in seconds and "stay until cleared" in seconds["description"]
    assert "when a new request begins" in clear
