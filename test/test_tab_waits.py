"""Who waits for a saved chat while the start still brings it back, and what each is told.

``tab_waits`` is the table. The restore here is the start's own, parked while it reads the
first chat; every other chat is owed.
"""

from __future__ import annotations

import asyncio
import inspect
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from restore_window_helpers import (
    A,
    B,
    C,
    HeldRestore,
    next_start,
    open_also,
    saved_home,
    waits_for,
    waits_for_the_last_chat,
    write_chat,
)

from kiro_crew.dashboard import (
    chat_handlers,
    chat_utils,
    crew_api_chat_close,
    crew_api_chat_rows,
    owed_tabs,
    screen_restore,
    tab_waits,
)
from kiro_crew.dashboard.slot_ownership import slot_ownership_middleware
from kiro_crew.dashboard.token_auth import MEMBER_CHAT_PRINCIPAL_KEY
from kiro_crew.mcp_core_parts import gateway as agent_tools
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until, await_until

APP = "probe"
OWN, FOREIGN = f"{APP}-chat-1", "other-chat-1"
LOADING = (409, "session_loading")
#: Who asks: an agent holds no app claim, a person an empty one, an app its name.
AGENT, PERSON = None, ""


@pytest.fixture(autouse=True)
def _generous_waits(_floor_monkeypatch):
    """No wait here ends on its own clock, unless the test says so."""
    for name in ("OPEN_WAIT_SECONDS", "CHANGE_WAIT_SECONDS"):
        _floor_monkeypatch.setattr(owed_tabs, name, FALLBACK_TIMEOUT_SECS)


@pytest.fixture
def home(tmp_path, monkeypatch):
    saved_home(tmp_path, monkeypatch)
    write_chat(tmp_path, OWN, app=APP, origin="app")
    write_chat(tmp_path, FOREIGN, app="another", origin="app")
    open_also(tmp_path, OWN, FOREIGN)
    return tmp_path


async def _seen(request: web.Request) -> web.Response:
    """A handler that says which chats it found."""
    return web.json_response({"chats": sorted(request.app["state"]._slots)})


def _client(
    state, route: tuple[str, str], *, caller: str | None, answers=_seen, bot: str = ""
) -> TestClient:
    """The checkpoint in front of the handler *answers*, with *caller* admitted.

    *bot* is the principal of the Bot whose tool an agent's request is.
    """

    @web.middleware
    async def _admitted(request, handler):
        if caller is not AGENT:
            request["app"] = caller
            request["is_dashboard_user"] = not caller
        request["user"] = "" if caller else "local-app"
        request["internal_auth"] = caller is AGENT
        request[MEMBER_CHAT_PRINCIPAL_KEY] = bot
        return await handler(request)

    app = web.Application(middlewares=[_admitted, slot_ownership_middleware])
    app["state"] = state
    app.router.add_route(*route, answers)
    return TestClient(TestServer(app))


async def _answer(response) -> tuple[int, str]:
    body = await response.json()
    return response.status, body.get("code", "")


async def _waits_for_every_chat(state, held, task) -> list[str]:
    """*task* is held until the last chat is back. The chats its handler then found."""
    await waits_for_the_last_chat(state, task)
    await held.go()
    response = await await_until(task, what="the request")
    assert response.status == 200, await response.text()
    return (await response.json())["chats"]


# ── The table ──


def test_every_route_in_the_table_exists():
    from kiro_crew.dashboard.handlers.knowledge_lifecycle import setup_knowledge_routes
    from kiro_crew.dashboard.routes import register_all
    from kiro_crew.dashboard.server_runtime.mcp_routes import _register_mcp_routes

    app = web.Application()
    app["state"], app["knowledge_pipeline"] = MagicMock(), MagicMock()
    register_all(app)
    setup_knowledge_routes(app)
    _register_mcp_routes(app)
    known = {
        (route.method, route.resource.canonical)
        for route in app.router.routes()
        if route.resource is not None
    }
    assert tab_waits.EVERY_CHAT_ROUTES <= known
    for family in tab_waits.EVERY_CHAT_FAMILIES:
        assert any(path.startswith(family) for _method, path in known), family
    assert {("GET", path) for path in tab_waits.ANSWERED_WITHOUT_THE_CHAT} <= known


def test_an_agent_is_answered_before_its_tool_gives_up():
    fresh = {"CHANGE_WAIT_SECONDS": 8.0}
    source = inspect.getsource(owed_tabs)
    assert f"CHANGE_WAIT_SECONDS = {fresh['CHANGE_WAIT_SECONDS']}\n" in source
    gives_up = inspect.signature(agent_tools._get).parameters["timeout"].default
    assert fresh["CHANGE_WAIT_SECONDS"] <= gives_up - 2


# ── A request that needs every chat ──


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("caller", "method", "path"),
    [
        # Whoever asks, unless it is a person's page that says it can do with less.
        (PERSON, "GET", "/api/chat/slots"),
        (PERSON, "GET", "/api/chat/slots?crew=all&partial=0"),
        (AGENT, "GET", "/api/chat/slots?partial=1"),
        (APP, "GET", "/api/chat/slots?partial=1"),
        (AGENT, "POST", "/api/session-control/send"),
        (AGENT, "GET", "/api/work-ledger/brief"),
        (AGENT, "GET", "/api/desktop-agent-sessions/overview"),
        (PERSON, "GET", "/api/crew-board"),
        (PERSON, "DELETE", "/api/sessions"),
        (PERSON, "GET", "/api/sessions/clearable/count"),
        (PERSON, "POST", "/api/chat/slots/model"),
        (PERSON, "DELETE", "/api/agents/{name}"),
        (PERSON, "GET", "/api/chat/slots/{slot}/crew-workers"),
    ],
)
async def test_a_request_that_needs_every_chat_waits_for_the_last_one(
    home, monkeypatch, caller, method, path
):
    state = next_start(home)
    url = path.replace("{name}", "a-bot").replace("{slot}", A)
    async with _client(state, (method, path.split("?")[0]), caller=caller) as client:
        async with HeldRestore(state, monkeypatch, at=B) as held:
            task = asyncio.create_task(client.request(method, url))
            assert await _waits_for_every_chat(state, held, task) == sorted([A, B, C, OWN, FOREIGN])


@pytest.mark.asyncio
async def test_a_wait_for_every_chat_that_runs_out_says_so(home, monkeypatch):
    monkeypatch.setattr(owed_tabs, "CHANGE_WAIT_SECONDS", 0)
    state = next_start(home)
    asked = [(AGENT, "/api/chat/slots"), (AGENT, "/api/crew-board"), (PERSON, "/api/crew-board")]
    async with HeldRestore(state, monkeypatch, at=B) as held:
        for caller, path in asked:
            async with _client(state, ("GET", path), caller=caller) as client:
                response = await client.get(path)
                body = await response.json()
                assert (response.status, body["code"]) == LOADING
                assert body["error"] == "Sessions are still loading. Try again in a few seconds."
                assert int(response.headers["Retry-After"]) > 0
        async with _client(state, ("DELETE", "/api/sessions"), caller=PERSON) as person:
            assert await _answer(await person.delete("/api/sessions")) == LOADING
            # A stop leaves the rest unbuilt: "Delete all" would take them for closed chats.
            await held.stop()
            assert await _answer(await person.delete("/api/sessions")) == LOADING


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", [PERSON, APP])
@pytest.mark.parametrize("ends", ["whole", "stopped"])
async def test_a_program_that_reads_the_list_never_meets_a_start_half_done(
    home, monkeypatch, caller, ends
):
    """It was written when ready meant that every chat is back: it gets every chat, however
    long that takes, and no code it cannot know. Only a gateway that stops refuses it."""
    monkeypatch.setattr(owed_tabs, "CHANGE_WAIT_SECONDS", 0)
    state = next_start(home)
    async with _client(state, ("GET", "/api/chat/slots"), caller=caller) as client:
        async with HeldRestore(state, monkeypatch, at=B) as held:
            task = asyncio.create_task(client.get("/api/chat/slots"))
            if ends == "whole":
                found = await _waits_for_every_chat(state, held, task)
                assert found == sorted([A, B, C, OWN, FOREIGN])
                return
            await waits_for_the_last_chat(state, task)
            await held.stop()
            assert await _answer(await await_until(task, what="the list")) == LOADING


@pytest.mark.asyncio
async def test_our_own_pages_list_does_not_wait(home, monkeypatch):
    state = next_start(home)
    async with _client(state, ("GET", "/api/chat/slots"), caller=PERSON) as client:
        async with HeldRestore(state, monkeypatch, at=A):
            response = await await_until(
                asyncio.create_task(client.get("/api/chat/slots?crew=all&partial=1")),
                what="the list",
            )
            assert (await response.json())["chats"] == []


@pytest.mark.asyncio
async def test_a_crew_api_chat_route_answers_in_its_own_shape(home, monkeypatch):
    monkeypatch.setattr(owed_tabs, "CHANGE_WAIT_SECONDS", 0)
    state = next_start(home)

    async def _crew_route(request):
        return await tab_waits.crew_api_hold(request) or await _seen(request)

    async def _would_build_a_chat(_request):
        raise owed_tabs.ChatStillLoading()

    async with HeldRestore(state, monkeypatch, at=B) as held:
        for handler in (_crew_route, _would_build_a_chat):
            route = ("GET", "/v1/crew/chats")
            async with _client(state, route, caller=PERSON, answers=handler) as client:
                response = await client.get("/v1/crew/chats")
                assert response.status == 503
                assert int(response.headers["Retry-After"]) > 0
                assert (await response.json())["error"]["code"] == "instance_unavailable"
        await held.go()
        async with _client(
            state, ("GET", "/v1/crew/chats"), caller=PERSON, answers=_crew_route
        ) as client:
            assert (await client.get("/v1/crew/chats")).status == 200


def _crew_api_id(monkeypatch, key: str) -> str:
    monkeypatch.setattr("kiro_crew.dashboard.token_secret._get_secret", lambda: b"s" * 32)
    return crew_api_chat_rows.chat_id(
        crew_api_chat_rows.id_key(b"s" * 32), chat_utils._history_key_for(key)
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("act", "answers", "said"),
    [
        ("close", crew_api_chat_close.api_chat_close, {"already_closed": False}),
        ("reopen", crew_api_chat_close.api_chat_reopen, {"already_open": True}),
    ],
)
async def test_the_crew_api_closes_and_opens_a_chat_once_it_is_back(
    home, monkeypatch, act, answers, said
):
    """An id does not say which saved chat it is, so it waits for all of them."""
    url = f"/v1/crew/chats/{_crew_api_id(monkeypatch, C)}/{act}"
    route = ("POST", f"/v1/crew/chats/{{chat_id}}/{act}")
    state = next_start(home)
    state.sessions.remove = AsyncMock()
    async with _client(state, route, caller=PERSON, answers=answers) as client:
        async with HeldRestore(state, monkeypatch, at=B) as held:
            with monkeypatch.context() as at_once:
                at_once.setattr(owed_tabs, "CHANGE_WAIT_SECONDS", 0)
                refused = await client.post(url)
                assert refused.status == 503
                assert int(refused.headers["Retry-After"]) > 0
            task = asyncio.create_task(client.post(url))
            await waits_for_the_last_chat(state, task)
            await held.go()
            response = await await_until(task, what="the request")
            body = await response.json()
            assert (response.status, body | said) == (200, body)
    assert (C in state._slots) is (act == "reopen")


@pytest.mark.asyncio
async def test_the_crew_api_closes_a_conductor_once_its_workers_are_back(home, monkeypatch):
    url = f"/v1/crew/chats/{_crew_api_id(monkeypatch, A)}/close"
    route = ("POST", "/v1/crew/chats/{chat_id}/close")
    state = next_start(home)
    monkeypatch.setattr(owed_tabs, "CHANGE_WAIT_SECONDS", 0)
    monkeypatch.setattr(
        chat_handlers, "_conductor_line", lambda _state, key: (frozenset({B}), frozenset({key}))
    )
    async with _client(
        state, route, caller=PERSON, answers=crew_api_chat_close.api_chat_close
    ) as client:
        async with HeldRestore(state, monkeypatch, at=B):
            response = await client.post(url)
            assert response.status == 503
            assert (await response.json())["error"]["message"] == "The sessions are still loading."
            assert A in state._slots


# ── A request that names one chat ──


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", [PERSON, AGENT])
async def test_a_chat_named_in_the_path_is_built_next(home, monkeypatch, caller):
    state = next_start(home)
    route = ("GET", "/api/chat/slots/{slot}/summary")
    async with _client(state, route, caller=caller) as client:
        async with HeldRestore(state, monkeypatch, at=A) as held:
            task = asyncio.create_task(client.get(f"/api/chat/slots/{C}/summary"))
            await waits_for(state, C, task)
            await held.go()
            assert (await await_until(task, what="the read")).status == 200


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("caller", "path", "shown"),
    [
        (PERSON, "/api/chat/slots/{slot}", True),
        (AGENT, "/api/chat/slots/{slot}", False),
        (PERSON, "/api/chat/slots/{slot}/summary", False),
    ],
)
async def test_the_restore_knows_which_chat_a_page_opens_until_it_has_its_answer(
    home, monkeypatch, caller, path, shown
):
    state = next_start(home)

    def _read() -> list[str]:
        readers = screen_restore._READERS.get(state)
        return sorted(readers.keys.values()) if readers is not None else []

    async def _answers(_request: web.Request) -> web.Response:
        return web.json_response({"read": _read()})

    async with _client(state, ("GET", path), caller=caller, answers=_answers) as client:
        async with HeldRestore(state, monkeypatch, at=B):
            response = await client.get(path.format(slot=A))
            assert await response.json() == {"read": [A] if shown else []}
            # A client can have the answer before the server is through with the request.
            await async_wait_until(lambda: _read() == [])


@pytest.mark.asyncio
async def test_an_apps_own_chat_is_waited_for(home, monkeypatch):
    state = next_start(home)
    async with _client(state, ("GET", "/api/chat/slots/{slot}"), caller=APP) as client:
        async with HeldRestore(state, monkeypatch, at=A) as held:
            task = asyncio.create_task(client.get(f"/api/chat/slots/{OWN}"))
            await waits_for(state, OWN, task)
            await held.go()
            assert (await await_until(task, what="the app's read")).status == 200


@pytest.mark.asyncio
async def test_an_app_cannot_tell_another_owners_chat_from_no_chat(home, monkeypatch):
    """The same answer, after the same single read, for a name that exists and one that does not."""
    state = next_start(home)
    reads: list[str] = []
    real = tab_waits._line_names_app
    monkeypatch.setattr(
        tab_waits,
        "_line_names_app",
        lambda log, key, app: reads.append(key) or real(log, key, app),
    )
    route = ("GET", "/api/chat/slots/{slot}")
    async with _client(state, route, caller=APP) as client:
        async with HeldRestore(state, monkeypatch, at=A):
            bodies = []
            for name in (FOREIGN, C, "no-such-chat"):
                response = await await_until(
                    asyncio.create_task(client.get(f"/api/chat/slots/{name}")), what=name
                )
                bodies.append((response.status, await response.read()))
                assert not owed_tabs.asked_for(state, name)
    assert bodies[0][0] == 404
    assert len(set(bodies)) == 1
    assert reads == [FOREIGN, C, "no-such-chat"]


@pytest.mark.asyncio
async def test_a_bots_tool_waits_alike_for_every_name(home, monkeypatch):
    """One not back yet, one back, one never saved: each is answered once every chat is back."""
    state = next_start(home)

    async def _files(request: web.Request) -> web.Response:
        # As the folder handler answers a Bot for a chat it did not make.
        assert owed_tabs.over(state)
        return web.json_response({"error": "slot not found"}, status=404)

    route = ("PATCH", "/api/chat/slots/{slot}/folder")
    async with _client(state, route, caller=AGENT, answers=_files, bot="member:x") as client:
        async with HeldRestore(state, monkeypatch, at=B) as held:
            assert A in state._slots
            tasks = {
                name: asyncio.create_task(client.patch(f"/api/chat/slots/{name}/folder"))
                for name in (A, C, "no-such-chat")
            }
            await waits_for_the_last_chat(state, *tasks.values())
            await held.go()
            answers = {
                (response.status, await response.read())
                for response in [await await_until(t, what=n) for n, t in tasks.items()]
            }
    assert len(answers) == 1


@pytest.mark.asyncio
async def test_a_bots_tool_learns_nothing_of_a_chat_that_could_not_be_read(home, monkeypatch):
    state = next_start(home)
    _unreadable(state, monkeypatch, C)
    async with HeldRestore(state, monkeypatch, at=A) as held:
        await held.go()
    assert owed_tabs.unread(state, C)
    route = ("PATCH", "/api/chat/slots/{slot}/folder")
    async with _client(state, route, caller=AGENT, bot="member:x") as client:
        named = await client.patch(f"/api/chat/slots/{C}/folder")
        unknown = await client.patch("/api/chat/slots/no-such-chat/folder")
        assert named.status == unknown.status == 200
        assert await named.read() == await unknown.read()


@pytest.mark.asyncio
async def test_a_handler_that_would_build_a_chat_still_owed_is_loading(home, monkeypatch):
    state = next_start(home)

    async def _builds(request):
        request.app["state"].get_or_create_slot(C)
        return web.json_response({})

    async with _client(state, ("POST", "/api/builds"), caller=PERSON, answers=_builds) as client:
        async with HeldRestore(state, monkeypatch, at=B) as held:
            assert await _answer(await client.post("/api/builds")) == LOADING
            await held.go()
            assert (await client.post("/api/builds")).status == 200


# ── A chat named in the query, the body or behind a Bot ──


def _mode():
    from kiro_crew.dashboard.chat import api_chat_mode

    return "POST", "/api/chat/mode", api_chat_mode, "/api/chat/mode", {"mode": "normal", "slot": C}


def _repositories():
    from kiro_crew.dashboard.handlers import api_project_git_repos

    path = "/api/project/git/repos"
    return "GET", path, api_project_git_repos, f"{path}?slot={C}", None


def _slash_menu():
    from kiro_crew.dashboard.handlers import api_slash_commands

    path = "/api/slash-commands"
    return "GET", path, api_slash_commands, f"{path}?slot={C}", None


def _threads():
    from kiro_crew.dashboard import chat_threads

    path = "/api/chat/threads"
    return "GET", path, chat_threads.api_chat_threads_summary, f"{path}?slot={C}", None


def _resume_named():
    from kiro_crew.dashboard.chat_resume_all import api_chat_slots_resume_all

    path = "/api/chat/slots/resume-all"
    return "POST", path, api_chat_slots_resume_all, path, {"slots": [C]}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "named", [_mode, _repositories, _slash_menu, _threads, _resume_named], ids=lambda f: f.__name__
)
async def test_a_chat_named_outside_the_path_is_built_next(home, monkeypatch, named):
    async def _on():
        return True

    monkeypatch.setattr("kiro_crew.dashboard.chat_threads.threads_enabled", _on)
    state = next_start(home)
    method, path, handler, url, body = named()
    async with _client(state, (method, path), caller=PERSON, answers=handler) as client:
        async with HeldRestore(state, monkeypatch, at=A) as held:
            task = asyncio.create_task(client.request(method, url, json=body))
            await waits_for(state, C, task)
            await held.go()
            response = await await_until(task, what=url)
            assert (response.status, "session_loading" in await response.text()) != (409, True)


#: The two that ask for their chat themselves, tested on their own handlers.
_WAIT_THEMSELVES = {"/api/slash-commands", "/api/knowledge/search-for-context"}


@pytest.mark.asyncio
@pytest.mark.parametrize("path", sorted(tab_waits.ANSWERED_WITHOUT_THE_CHAT - _WAIT_THEMSELVES))
async def test_a_read_that_has_an_answer_without_the_chat_is_never_held(home, monkeypatch, path):
    state = next_start(home)
    async with _client(state, ("GET", path), caller=PERSON) as client:
        async with HeldRestore(state, monkeypatch, at=A):
            asked = asyncio.create_task(client.get(f"{path}?slot={C}"))
            assert (await await_until(asked, what=path)).status == 200
            assert not owed_tabs.asked_for(state, C)


@pytest.mark.asyncio
async def test_a_chat_has_a_slash_menu_whether_or_not_it_comes_back(home, monkeypatch):
    """The base menu, once the wait for the chat is over: while the restore runs, and as long
    as its file cannot be read."""
    method, path, handler, url, _body = _slash_menu()
    state = next_start(home)
    _unreadable(state, monkeypatch, C)
    async with _client(state, (method, path), caller=PERSON, answers=handler) as client:
        async with HeldRestore(state, monkeypatch, at=A) as held:
            with monkeypatch.context() as short:
                short.setattr(owed_tabs, "OPEN_WAIT_SECONDS", 0)
                during = await client.get(url)
            await held.go()
            after = [await client.get(url) for _ in range(2)]
            assert C not in state._slots
        menus = [[row["name"] for row in await r.json()] for r in (during, *after)]
        assert [r.status for r in (during, *after)] == [200, 200, 200]
        assert menus[0] == menus[1] == menus[2] and "/help" in menus[0]


@pytest.mark.asyncio
async def test_an_at_kb_search_waits_for_its_chat_then_reads_what_every_chat_may(home, monkeypatch):
    """What a Bot's chat may read is known only on its slot: not back in time, it is asked as
    a chat that is not open, which reads less and never more."""
    from kiro_crew.dashboard.handlers import knowledge, knowledge_access
    from kiro_crew.knowledge import audience

    async def _owner(_request):
        return SimpleNamespace(owner=True)

    async def _reader(request):
        found = await knowledge_access.destination_reader(request, request.query["slot"])
        return web.json_response({"everywhere": found == audience.GLOBAL_ONLY})

    monkeypatch.setattr(knowledge, "knowledge_reader", _owner)
    monkeypatch.setattr(
        "kiro_crew.execution_context.read_session_execution",
        lambda _key: SimpleNamespace(member_id="scout", app=""),
    )
    path = "/api/knowledge/search-for-context"
    state = next_start(home)
    async with _client(state, ("GET", path), caller=PERSON, answers=_reader) as client:
        async with HeldRestore(state, monkeypatch, at=A) as held:
            with monkeypatch.context() as short:
                short.setattr(owed_tabs, "OPEN_WAIT_SECONDS", 0)
                late = await client.get(f"{path}?slot={C}")
            assert await late.json() == {"everywhere": True}
            task = asyncio.create_task(client.get(f"{path}?slot={C}"))
            await waits_for(state, C, task)
            await held.go()
            assert await (await await_until(task, what="the search")).json() == {
                "everywhere": False
            }


@pytest.mark.asyncio
async def test_resuming_every_chat_waits_for_the_last_one(home, monkeypatch):
    from kiro_crew.dashboard.chat_resume_all import api_chat_slots_resume_all

    state = next_start(home)
    path = "/api/chat/slots/resume-all"
    route = ("POST", path)
    async with _client(state, route, caller=PERSON, answers=api_chat_slots_resume_all) as client:
        async with HeldRestore(state, monkeypatch, at=B) as held:
            task = asyncio.create_task(client.post(path))
            await waits_for_the_last_chat(state, task)
            await held.go()
            assert (await await_until(task, what="the press")).status == 200


# ── A chat whose file could not be read ──


def _unreadable(state, monkeypatch, *names: str) -> set[str]:
    """The first lines of these chats cannot be read while they are in the returned set."""
    log, held = state.conversation_log, set(names)
    for method, failed in (("get_metadata_status", ({}, False)), ("get_metadata", {})):
        real = getattr(log, method)
        monkeypatch.setattr(
            log,
            method,
            lambda key, real=real, failed=failed: (
                failed if any(name in key for name in held) else real(key)
            ),
        )
    return held


@pytest.mark.asyncio
async def test_a_chat_that_could_not_be_read_is_read_again_when_somebody_opens_it(
    home, monkeypatch
):
    state = next_start(home)
    unreadable = _unreadable(state, monkeypatch, C)
    route = ("GET", "/api/chat/slots/{slot}")
    async with _client(state, route, caller=PERSON) as client:
        async with HeldRestore(state, monkeypatch, at=A) as held:
            await held.go()
            assert C not in state._slots
            refused = await client.get(f"/api/chat/slots/{C}")
            assert await _answer(refused) == LOADING
            assert int(refused.headers["Retry-After"]) > 0
            unreadable.clear()
            response = await client.get(f"/api/chat/slots/{C}")
            assert response.status == 200
            assert C in (await response.json())["chats"]
            assert [row["content"] for row in state.get_slot(C).messages][:1] == [f"hello {C}"]


@pytest.mark.asyncio
async def test_an_app_learns_nothing_of_another_owners_chat_that_could_not_be_read(
    home, monkeypatch
):
    state = next_start(home)
    held_back = _unreadable(state, monkeypatch, FOREIGN)
    route = ("GET", "/api/chat/slots/{slot}")
    async with HeldRestore(state, monkeypatch, at=A) as held:
        await held.go()
    assert owed_tabs.unread(state, FOREIGN)
    async with _client(state, route, caller=APP) as client:
        for readable in (False, True):
            if readable:
                held_back.clear()
            named = await client.get(f"/api/chat/slots/{FOREIGN}")
            unknown = await client.get("/api/chat/slots/no-such-chat")
            assert named.status == unknown.status == 404
            assert await named.read() == await unknown.read()
    assert FOREIGN not in state._slots


@pytest.mark.asyncio
async def test_a_send_never_starts_a_new_chat_over_one_that_could_not_be_read(home, monkeypatch):
    state = next_start(home)
    monkeypatch.setattr(owed_tabs, "SEND_WAIT_SECONDS", FALLBACK_TIMEOUT_SECS)
    _unreadable(state, monkeypatch, C)
    from kiro_crew.dashboard.chat import api_chat

    route = ("POST", "/api/chat")
    async with _client(state, route, caller=PERSON, answers=api_chat) as client:
        async with HeldRestore(state, monkeypatch, at=A) as held:
            await held.go()
            response = await client.post("/api/chat", json={"slot": C, "message": "hi"})
            assert await _answer(response) == LOADING
    assert C not in state._slots


# ── The notification inbox ──


@pytest.mark.asyncio
async def test_another_crews_bell_gets_no_part_of_the_inbox_list(home, monkeypatch):
    """It rings for each item its last list did not hold. This dashboard's own bell does not
    ring by the list, and shows what it can at once."""
    from kiro_crew.dashboard.handlers import notification_inbox

    async def _items(state, _request) -> list[dict]:
        return [{"id": key, "kind": "choice"} for key in sorted(state._slots)]

    monkeypatch.setattr(notification_inbox, "_refusal", lambda _request: None)
    monkeypatch.setattr("kiro_crew.notifications.inbox.enabled", lambda: True)
    monkeypatch.setattr(notification_inbox, "build_items", _items)
    state, path = next_start(home), notification_inbox.PATH
    client = _client(
        state, ("GET", path), caller=PERSON, answers=notification_inbox.api_notification_inbox
    )

    async def _listed(query: str = "") -> set[str]:
        response = await await_until(asyncio.create_task(client.get(path + query)), what=path)
        return {item["id"] for item in (await response.json())["items"]}

    async with HeldRestore(state, monkeypatch, at=B) as held, client:
        at_once = await _listed()
        assert A in at_once and not at_once & {B, C}
        whole = asyncio.create_task(_listed("?whole=1"))
        await waits_for_the_last_chat(state, whole)
        await held.go()
        assert {A, B, C} <= await await_until(whole, what="the whole list")


@pytest.mark.asyncio
async def test_a_full_list_of_dismissed_waits_forgets_none_before_every_chat_is_back(
    home, monkeypatch
):
    """Only a wait that has ended makes room, and a chat that is not back may still wait."""
    from kiro_crew.dashboard.messaging_api import notifications
    from kiro_crew.notifications.inbox_dismissed import MAX_IDS

    monkeypatch.setattr(notifications, "_feed_write_refusal", AsyncMock(return_value=None))
    state = next_start(home)
    before = [f"options:{C}:{i}" for i in range(MAX_IDS)]
    await asyncio.to_thread(state.inbox_dismissed.add, before)
    path = "/api/notifications/inbox/dismiss"
    client = _client(
        state, ("POST", path), caller=PERSON, answers=notifications.api_notification_inbox_dismiss
    )
    async with HeldRestore(state, monkeypatch, at=B) as held, client:
        dismiss = asyncio.create_task(client.post(path, json={"ids": ["options:new:1"]}))
        await waits_for_the_last_chat(state, dismiss)
        assert await asyncio.to_thread(state.inbox_dismissed.ids) == before
        await held.go()
        answer = await await_until(dismiss, what="the dismissal")
        assert (answer.status, (await answer.json())["dismissed"]) == (200, ["options:new:1"])
    assert await asyncio.to_thread(state.inbox_dismissed.ids) == [*before[1:], "options:new:1"]
