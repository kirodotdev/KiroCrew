"""With the switch on, a page on a chat nobody has written in starts its session again.

The gateway is a real one down to its engines' processes: the session manager, the lease
table, the create of a chat and the page's socket are the dashboard's own. Only an engine's
process is a stand-in (:class:`Engine`).
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import json
import sys
from types import SimpleNamespace
from typing import Any, AsyncContextManager, AsyncIterator, Callable, cast
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from dashboard_owner_helpers import as_owner
from eager_spawn_helpers import (  # noqa: F401
    _fresh_eager_spawn_sem,
    _isolate_armed_registry,
    _pin_prewarm_allowance,
)
from governance_chokepoints_helpers import _install, _isolate  # noqa: F401

from kiro_crew import (
    cold_start_sizing,
    dashboard,
    platform_compat,
    runtime_ownership,
    runtime_spare,
)
from kiro_crew.acp import runtime_start
from kiro_crew.acp.transport_errors import AcpAuthRequired
from kiro_crew.acp_backends import ACP_BACKEND_CODEX, ACP_BACKEND_KAS
from kiro_crew.agent_budget import AGENT_BUDGET
from kiro_crew.config import live
from kiro_crew.config.loader import KiroCrewConfig, config_path
from kiro_crew.config.paths import kiro_home
from kiro_crew.dashboard import (
    cautious_boot,
    chat_eager_spawn_fabric,
    chat_handlers,
    chat_persistence,
    chat_runner,
    person_chats_fabric,
    ws,
)
from kiro_crew.dashboard.state import DashboardState, SlotOrigin
from kiro_crew.history import ConversationLog
from kiro_crew.runtime_ownership_leases_fabric import FabricRuntimeOwnership
from kiro_crew.session import SessionManager
from kiro_crew.shared_crew import turn_gate
from kiro_crew.start_priority import PrioritySemaphore, StartPriority
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import async_wait_until, finished

pytestmark = [pytest.mark.usefixtures("runtime_fabric_on"), pytest.mark.asyncio]

CHAT = "chat-1-1790000000"
OTHER = "chat-2-1790000000"
FG = StartPriority.FOREGROUND


@pytest.fixture(autouse=True)
def _as_on_linux(_floor_monkeypatch):
    """Everywhere an engine is kept as a spare. And the pause that absorbs tab flipping
    never ends, so a start that waits for it is never made."""
    _floor_monkeypatch.setattr(runtime_spare, "sys", SimpleNamespace(platform="linux"))
    _floor_monkeypatch.setattr(
        chat_runner, "_EAGER_SPAWN_DEBOUNCE_SECS", 1e6  # flake-ok: never waited out
    )


class Engine:
    """One engine process: it starts, holds sessions and ends."""

    acp_backend = ACP_BACKEND_KAS
    work_scratch_dir = None
    _unconfirmed_teardowns = ()

    def __init__(self, crew: Crew) -> None:
        self._crew = crew
        self.pid: int | None = None
        self.up = self.process_tree_confirmed_dead = False
        self.sessions: list[str] = []

    async def spawn(self, **_kw: Any) -> None:
        self.pid = next(self._crew.pids)
        self._crew.engines.append(self)
        await self._crew.go.wait()
        if self._crew.fails is not None:
            raise self._crew.fails
        self.up = True

    async def create_session(self, *, session_key: str = "", cwd: Any = "", **_kw: Any) -> Any:
        self.sessions.append(session_key)
        return MagicMock(
            session_id=f"sess-{self.pid}-{len(self.sessions)}",
            memory_mode="persistent",
            available_models=[],
            is_turn_active=False,
            holds_engine_state=False,
            kas_memory_mode="",
            _bound_cwd=str(cwd),
            set_model=AsyncMock(),
            destroy=AsyncMock(),
            refresh_available_models=AsyncMock(return_value=[]),
        )

    def keep_record_on_teardown(self, _session_id: str) -> Any:
        return contextlib.nullcontext()

    async def kill(self, *, expected: bool = False, reason: str = "") -> None:
        self.up, self.process_tree_confirmed_dead = False, True

    async def settle_stderr(self) -> None: ...

    def is_alive(self) -> bool:
        return self.up

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__"):
            raise AttributeError(name)
        value = self.__dict__[name] = MagicMock(return_value=False)
        return value


class Crew:
    """A started gateway. ``async with`` ends it."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        #: Every engine process that was started, in order.
        self.engines: list[Engine] = []
        self.pids = itertools.count(UNALLOCATABLE_PID)
        #: Set while a started engine may come up, and what it fails with then.
        self.go = asyncio.Event()
        self.go.set()
        self.fails: Exception | None = None
        #: What each session's start asked the provider factory for, in order.
        self.asked: list[tuple[Any, ...]] = []

        config_path().parent.mkdir(parents=True, exist_ok=True)
        config_path().write_text(json.dumps({}), encoding="utf-8")
        config = KiroCrewConfig.load()
        live.watch().prime(config)
        build = config.create_provider_factory()

        def factory(*args: Any, **wanted: Any) -> Any:
            self.asked.append((args, wanted))
            return build(*args, **wanted)

        monkeypatch.setattr("kiro_crew.providers.acp.AcpRuntime", lambda **_launch: Engine(self))
        monkeypatch.setattr(platform_compat, "pid_exists", lambda pid: pid in self.pids_up())
        for reader in ("acp.chat_runtime_sharing_fabric", "providers.chat_share_fabric"):
            monkeypatch.setattr(
                f"kiro_crew.{reader}.kas_chat_sharing_ready", lambda pin="", floor=None: True
            )
        self.sessions = SessionManager(config, provider_factory=factory)
        self.sessions.spawn_identity_reader = AsyncMock(return_value="account-a")
        self.state = DashboardState(
            sessions=self.sessions,
            crons=MagicMock(
                list_jobs=MagicMock(return_value=[]), status=MagicMock(return_value={})
            ),
            lessons=MagicMock(load_all=MagicMock(return_value=[])),
            start_time=0.0,
        )
        person_chats_fabric.bind(self.state)

    async def __aenter__(self) -> Crew:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        self.go.set()
        await finished(self.sessions.close_all(), "the gateway's shutdown")
        assert self.pids_up() == []

    def pids_up(self) -> list[int | None]:
        return [engine.pid for engine in self.engines if engine.up]

    @property
    def leases(self) -> FabricRuntimeOwnership:
        return cast(FabricRuntimeOwnership, runtime_ownership.table())

    def chat(self, key: str = CHAT) -> Any:
        """A chat the owner opened and nobody has written in, as the gateway's start brings
        it back: it has no session."""
        return self.state.get_or_create_slot(key, origin=SlotOrigin.USER)

    async def create(self) -> str:
        """The owner clicks "New chat": the chat's key, its own start under way."""
        app = web.Application()
        app["state"] = self.state
        app.router.add_post("/api/chat/slots", chat_handlers.api_chat_slot_create)
        async with TestClient(TestServer(as_owner(app))) as client:
            resp = await client.post(
                "/api/chat/slots", json={"memory_mode": "persistent", "default_folder": True}
            )
            assert resp.status == 200, await resp.text()
            return (await resp.json())["key"]

    async def engine_of(self, key: str) -> Engine:
        """The engine the chat's session is on, once it has one."""
        session_key = f"dashboard:{key}"
        await async_wait_until(
            lambda: self.sessions.has_session(session_key),
            describe=lambda: f"no session of {key} on {[e.pid for e in self.engines]}",
        )
        return next(e for e in reversed(self.engines) if session_key in e.sessions)

    async def message(self, key: str) -> tuple[Any, bool, bool]:
        """A person's message claims the chat's session: (provider, is_new, resumed)."""
        return await self.sessions.get_or_create(f"dashboard:{key}", start_priority=FG)

    async def rests(self, key: str) -> None:
        """Nobody was there: the idle sweep ends the chat's session, and the last one's
        end is its engine's."""
        await _ended(self.state._slots[key])
        self.sessions._sessions[f"dashboard:{key}"].last_used -= 1e6
        await self.sessions._expire_idle(3600)
        assert not self.sessions.has_session(f"dashboard:{key}")
        assert self.pids_up() == []


class Page:
    """An owner's page as its socket's loop sees it: the start its last frame asked for."""

    def __init__(self, crew: Crew) -> None:
        self._crew = crew
        self.start: asyncio.Task[Any] | None = None

    def shows(self, key: str | None) -> None:
        self.start = ws._handle_slot_focused(self._crew.state, key, self.start, owner=True)

    def hides(self) -> None:
        self.shows(None)


async def _ended(slot: Any) -> None:
    """The chat's start, if it has one, is over."""
    if slot._eager_spawn_task is not None:
        over = asyncio.gather(slot._eager_spawn_task, return_exceptions=True)
        await finished(over, "the chat's start")


@contextlib.asynccontextmanager
async def _open_page(
    crew: Crew, monkeypatch: pytest.MonkeyPatch, *, app: str = ""
) -> AsyncIterator[Any]:
    """The open socket of an owner's page, or of *app*'s."""
    monkeypatch.setattr(ws, "load_declared_events_for_connect", lambda _app: (True, frozenset()))

    @web.middleware
    async def signed_in(request: web.Request, handler: Any) -> Any:
        request["user"], request["app"] = "local-app", app
        request["is_dashboard_user"] = not app
        return await handler(request)

    site = web.Application(middlewares=[signed_in])
    site["state"], site["allowed_origins"] = crew.state, set()
    site.router.add_get("/api/ws", ws.api_ws)
    async with TestClient(TestServer(site)) as client:
        origin = str(client.make_url("/")).rstrip("/")
        site["allowed_origins"].add(origin)
        async with client.ws_connect("/api/ws", headers={"Origin": origin}) as page:
            yield page


# ── A page shows the chat ──


@pytest.mark.parametrize(
    "frames",
    [
        [{"slot": None, "announce": True}, {"slot": CHAT}],
        [{"slot": CHAT, "announce": True}],
        [{"slot": OTHER}, {"slot": None}, {"slot": CHAT}],
        [{"slot": OTHER}, {"slot": CHAT, "typing": True}],
    ],
    ids=["opens", "reconnects", "comes-back", "types"],
)
async def test_a_page_on_it_starts_its_session(monkeypatch, frames):
    async with Crew(monkeypatch) as crew, _open_page(crew, monkeypatch) as page:
        crew.chat()
        for frame in frames:
            await page.send_json({"type": "slot_focused", **frame})
        await crew.engine_of(CHAT)
        assert len(crew.engines) == 1


async def test_its_first_message_has_that_session(monkeypatch):
    async with Crew(monkeypatch) as crew:
        crew.chat()
        Page(crew).shows(CHAT)
        engine = await crew.engine_of(CHAT)
        provider, is_new, resumed = await crew.message(CHAT)
        assert provider.client._runtime is engine and (is_new, resumed) == (True, False)
        assert crew.engines == [engine]


async def test_a_message_sent_while_it_starts_waits_for_it(monkeypatch):
    async with Crew(monkeypatch) as crew:
        crew.chat()
        crew.go.clear()
        Page(crew).shows(CHAT)
        await async_wait_until(lambda: crew.engines)
        [started] = crew.sessions._allocation_state.speculative_starts.values()
        message = asyncio.create_task(crew.message(CHAT))
        await async_wait_until(lambda: started[0].claims_waiting or len(crew.engines) > 1)
        crew.go.set()
        _provider, is_new, _resumed = await finished(message, "the message's claim")
        assert is_new and len(crew.engines) == 1


async def test_after_a_rest_a_page_that_comes_back_starts_it_again(monkeypatch):
    """Its entry in the session map names a session that never ran, which nothing resumes."""
    async with Crew(monkeypatch) as crew:
        key = await crew.create()
        await crew.engine_of(key)
        page = Page(crew)
        for life in (2, 3):
            await crew.rests(key)
            assert crew.sessions.resumable_hint(f"dashboard:{key}")
            page.hides()
            page.shows(key)
            Page(crew).shows(key)  # another window on it keeps that start
            assert await crew.engine_of(key) is crew.engines[-1]
            assert len(crew.engines) == life


@pytest.mark.parametrize("wrote", [False, True], ids=["unused", "written-in"])
async def test_after_a_restart_only_an_unused_chat_is_started_again(monkeypatch, wrote):
    """The rows of one somebody wrote in stay unread: the frame is handled on the event
    loop, which the read would hold."""
    monkeypatch.setattr(chat_persistence, "EAGER_WINDOW_RESTORES", 0)
    log = ConversationLog()
    async with Crew(monkeypatch) as crew:
        crew.state.conversation_log = log
        key = await crew.create()
        await crew.engine_of(key)
        if wrote:
            _somebody_wrote_in_it(crew.state._slots[key])
        await chat_persistence.save_slot_off_loop(crew.state, crew.state._slots[key], force=True)
    open_slots = config_path().parent / "open_slots.json"
    open_slots.write_text(json.dumps({"keys": [key], "ts": 0.0}), encoding="utf-8")
    async with Crew(monkeypatch) as crew:
        crew.state.conversation_log = log
        assert await chat_persistence.restore_open_slots_async(crew.state) == 1
        page = Page(crew)
        page.shows(key)
        if wrote:
            page.hides()  # ends the look for a saved session, which every other chat gets
            assert crew.state._slots[key].window_pending
        else:
            await crew.engine_of(key)


async def test_it_is_its_creates_own_start(monkeypatch):
    """Asked for alike: what ends or passes over that one does so with this one."""
    scheduled = MagicMock(side_effect=chat_runner.schedule_eager_spawn)
    for reader in (chat_runner, chat_handlers):
        monkeypatch.setattr(reader, "schedule_eager_spawn", scheduled)
    async with Crew(monkeypatch) as crew:
        key = await crew.create()
        await crew.engine_of(key)
        await crew.rests(key)
        Page(crew).shows(key)
        await crew.engine_of(key)
        created, shown = scheduled.call_args_list
        assert created == shown
        created, shown = crew.asked
        assert created == shown


async def test_rows_the_gateway_wrote_are_nobodys(monkeypatch):
    async with Crew(monkeypatch) as crew:
        crew.chat().append("notice", "The model was changed.", "msg msg-notice")
        Page(crew).shows(CHAT)
        await crew.engine_of(CHAT)


# ── One engine ──


async def test_a_new_chat_joins_its_engine(monkeypatch):
    async with Crew(monkeypatch) as crew:
        key = await crew.create()
        await crew.engine_of(key)
        await crew.rests(key)
        Page(crew).shows(key)
        engine = await crew.engine_of(key)
        assert await crew.engine_of(await crew.create()) is engine
        assert len(crew.engines) == 2


async def test_two_pages_at_the_same_moment_make_one(monkeypatch):
    """On one chat one start, on two chats two sessions of one engine."""
    async with Crew(monkeypatch) as crew:
        chat = crew.chat()
        crew.chat(OTHER)
        crew.go.clear()
        first, second, third = Page(crew), Page(crew), Page(crew)
        first.shows(CHAT)
        second.shows(CHAT)
        third.shows(OTHER)
        assert first.start is chat._eager_spawn_task and second.start is None
        await async_wait_until(
            lambda: crew.leases._foundings and len(crew.leases._foundings[0].sessions) == 2
        )
        crew.go.set()
        assert await crew.engine_of(CHAT) is await crew.engine_of(OTHER)
        assert len(crew.asked) == 2 and len(crew.engines) == 1


async def test_a_start_already_pending_is_kept_and_is_not_the_pages_to_end(monkeypatch):
    """Its create's, whose page shows the chat right behind it, or another window's."""
    async with Crew(monkeypatch) as crew:
        chat = crew.chat()
        pending = chat._eager_spawn_task = asyncio.get_running_loop().create_future()
        page = Page(crew)
        page.shows(CHAT)
        page.hides()
        assert chat._eager_spawn_task is pending and not pending.done()


# ── Something changes while it starts ──


def _another_account_signs_in(crew: Crew) -> None:
    cast(AsyncMock, crew.sessions.spawn_identity_reader).return_value = "account-b"


def _the_policy_is_tightened(_crew: Crew) -> None:
    policy = {"version": 1, "boot": {"fail_closed": True}, "sandbox": {"min_level": "strict"}}
    _install(policy)


def _an_engine_setting_is_changed(_crew: Crew) -> None:
    settings = kiro_home() / "settings" / "cli.json"
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text(json.dumps({"telemetry.enabled": False}), encoding="utf-8")


@pytest.mark.parametrize(
    "change",
    [_another_account_signs_in, _the_policy_is_tightened, _an_engine_setting_is_changed],
)
async def test_an_engine_begun_before_a_change_is_not_used(monkeypatch, tmp_path, change):
    monkeypatch.setenv("KIRO_HOME", str(tmp_path / "kiro"))
    async with Crew(monkeypatch) as crew:
        crew.chat()
        crew.go.clear()
        Page(crew).shows(CHAT)
        await async_wait_until(lambda: crew.engines)
        change(crew)
        crew.go.set()
        engine = await crew.engine_of(CHAT)
        before, after = crew.engines
        assert engine is after and not before.up
        provider, is_new, _resumed = await crew.message(CHAT)
        assert provider.client._runtime is engine and is_new


async def test_a_pick_made_in_the_chat_ends_it(monkeypatch):
    """And the next frame starts the session with what was picked."""
    async with Crew(monkeypatch) as crew:
        chat = crew.chat()
        crew.go.clear()
        page = Page(crew)
        page.shows(CHAT)
        await async_wait_until(lambda: crew.engines)
        chat.model = "another"
        crew.go.set()
        await _ended(chat)
        assert not crew.sessions.has_session(f"dashboard:{CHAT}")
        page.shows(CHAT)
        await crew.engine_of(CHAT)


# ── Nobody there ──


async def test_with_nobody_at_a_page_none_starts(monkeypatch):
    async with Crew(monkeypatch) as crew:
        chat = crew.chat()
        async with _open_page(crew, monkeypatch) as page:
            for frame in ({"slot": None, "announce": True}, {"slot": None}):
                await page.send_json({"type": "slot_focused", **frame})
            # The server answers the close after it has read the frames.
            await finished(page.close(), "the socket's close")
        assert chat._eager_spawn_task is None and crew.engines == []


async def test_a_page_that_leaves_before_it_begins_ends_it(monkeypatch):
    async with Crew(monkeypatch) as crew:
        chat = crew.chat()
        page = Page(crew)
        page.shows(CHAT)
        page.hides()
        await _ended(chat)
        assert chat._eager_spawn_task.cancelled() and crew.engines == []


async def test_a_page_that_leaves_later_leaves_it_to_the_idle_sweep(monkeypatch):
    async with Crew(monkeypatch) as crew:
        crew.chat()
        crew.go.clear()
        page = Page(crew)
        page.shows(CHAT)
        await async_wait_until(lambda: crew.engines)
        page.hides()
        crew.go.set()
        await crew.engine_of(CHAT)
        await crew.rests(CHAT)


async def test_an_apps_page_starts_none(monkeypatch):
    async with Crew(monkeypatch) as crew:
        chat = crew.chat()
        async with _open_page(crew, monkeypatch, app="notes") as page:
            await page.send_json({"type": "slot_focused", "slot": CHAT, "typing": True})
            await finished(page.close(), "the socket's close")
        assert chat._eager_spawn_task is None


# ── Chats it is not for ──


def _somebody_wrote_in_it(slot: Any) -> None:
    slot.append("user", "hello", "msg msg-u")


def _a_turn_begins_in_it(slot: Any) -> None:
    slot._turn_admission_reserved = True


def _an_agent_opened_it(slot: Any) -> None:
    slot._created_by = OTHER


def _an_app_opened_it(slot: Any) -> None:
    slot._app = "notes"


def _it_shows_a_channels_session(slot: Any) -> None:
    slot.linked_session_key = "slack:C0123:1790000000.000100"


def _it_ran_on_another_crew(slot: Any) -> None:
    slot.executor = "remote"


def _it_is_closing(slot: Any) -> None:
    slot._closing = 1


@pytest.mark.parametrize(
    "chat",
    [
        _somebody_wrote_in_it,
        _a_turn_begins_in_it,
        _an_agent_opened_it,
        _an_app_opened_it,
        _it_shows_a_channels_session,
        _it_ran_on_another_crew,
        _it_is_closing,
    ],
)
async def test_another_kind_of_chat_is_left_to_its_first_message(monkeypatch, chat):
    async with Crew(monkeypatch) as crew:
        slot = crew.chat()
        chat(slot)
        Page(crew).shows(CHAT)
        assert slot._eager_spawn_task is None


async def test_one_whose_session_is_up_is_left_alone(monkeypatch):
    async with Crew(monkeypatch) as crew:
        key = await crew.create()
        await crew.engine_of(key)
        await _ended(crew.state._slots[key])
        page = Page(crew)
        page.shows(key)
        assert page.start is None and len(crew.asked) == 1


async def test_a_saved_session_is_brought_back_instead(monkeypatch):
    scheduled = MagicMock(return_value=None)
    monkeypatch.setattr(chat_runner, "schedule_eager_spawn", scheduled)
    async with Crew(monkeypatch) as crew:
        slot = crew.chat()
        crew.sessions._session_map.set(f"dashboard:{CHAT}", "sess-1", provider="kas")
        Page(crew).shows(CHAT)
        scheduled.assert_called_once_with(crew.state, slot, allow_resume=True, focus_resume=True)


# ── When none starts ──


def _starts_are_staggered_after_a_crash(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cautious_boot, "start_is_staggered", lambda: True)


def _early_starts_are_turned_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cast(Any, live.snapshot()).session, "eager_spawn", False)


def _people_take_turns(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(turn_gate, "admission_active", lambda: True)


def _the_host_is_short_of_memory(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chat_runner, "_prewarm_start_allowance", lambda: 0)


def _the_gateway_stops(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chat_runner, "shutdown_event", SimpleNamespace(is_set=lambda: True))


@pytest.mark.parametrize(
    "while_",
    [
        _starts_are_staggered_after_a_crash,
        _early_starts_are_turned_off,
        _people_take_turns,
        _the_host_is_short_of_memory,
        _the_gateway_stops,
    ],
)
async def test_none_starts_while(monkeypatch, while_):
    async with Crew(monkeypatch) as crew:
        slot = crew.chat()
        while_(monkeypatch)
        Page(crew).shows(CHAT)
        await _ended(slot)
        assert crew.asked == [] and slot._eager_spawn_failures == 0


@contextlib.asynccontextmanager
async def _in_the_agent_budgets_line(_crew: Crew) -> AsyncIterator[None]:
    with AGENT_BUDGET.waits.note("subagent:one", "slot"):
        yield


@contextlib.asynccontextmanager
async def _for_a_permit_of(sem: PrioritySemaphore) -> AsyncIterator[None]:
    async with sem.drain():
        start = asyncio.create_task(sem.acquire(StartPriority.BACKGROUND))
        await async_wait_until(lambda: sem.queued)
        yield
    await finished(start, "the start that waited")
    sem.release(StartPriority.BACKGROUND)


def _for_a_start_permit(crew: Crew) -> AsyncContextManager[None]:
    return _for_a_permit_of(crew.sessions._start_sem)


@contextlib.asynccontextmanager
async def _for_a_start_permit_on_another_harness(crew: Crew) -> AsyncIterator[None]:
    permits, codex = crew.sessions._start_sem, ACP_BACKEND_CODEX
    async with cold_start_sizing.unshared_permit(permits, codex, StartPriority.BACKGROUND):
        line = cold_start_sizing._UNSHARED[permits]
    async with _for_a_permit_of(line):
        yield


@contextlib.asynccontextmanager
async def _for_its_engines_process(_crew: Crew) -> AsyncIterator[None]:
    admission = runtime_start._cold_start_admission()  # kept here: the loop's is a weak one
    async with _for_a_permit_of(admission.semaphore):
        yield


def _for_an_early_starts_permit(_crew: Crew) -> AsyncContextManager[None]:
    return _for_a_permit_of(chat_eager_spawn_fabric.place_sem())


@pytest.mark.parametrize(
    "waits",
    [
        _in_the_agent_budgets_line,
        _for_a_start_permit,
        _for_a_start_permit_on_another_harness,
        _for_its_engines_process,
        _for_an_early_starts_permit,
    ],
)
async def test_a_start_that_already_waits_goes_first(
    monkeypatch, waits: Callable[[Crew], AsyncContextManager[None]]
):
    """This one would pass it. The page's next frame, a first key say, starts it then."""
    async with Crew(monkeypatch) as crew:
        chat = crew.chat()
        page = Page(crew)
        async with waits(crew):
            page.shows(CHAT)
            assert chat._eager_spawn_task is None
        page.shows(CHAT)
        await crew.engine_of(CHAT)


@pytest.mark.parametrize(
    "why",
    [
        RuntimeError("no engine today"),
        AcpAuthRequired("Nobody is signed in.", backend=ACP_BACKEND_KAS),
    ],
    ids=["broken", "signed-out"],
)
async def test_one_that_failed_is_left_to_the_first_message(monkeypatch, why):
    """However often a page comes back, after each wait a failure asks for. Nothing is said
    in the chat: the message makes its own start and shows its own error."""
    async with Crew(monkeypatch) as crew:
        chat = crew.chat()
        crew.fails = why
        page = Page(crew)
        for _ in range(4):
            page.shows(CHAT)
            await _ended(chat)
            chat._eager_spawn_retry_at = 0.0
            page.hides()
        assert len(crew.engines) == 1 and chat.messages == []
        with pytest.raises(type(why), match=str(why)):
            await crew.message(CHAT)
        crew.fails = None
        _provider, is_new, _resumed = await crew.message(CHAT)
        assert is_new


@pytest.mark.usefixtures("runtime_fabric_off")
async def test_off_it_is_left_to_its_first_message(monkeypatch):
    """And nothing of this is loaded."""
    module = "chat_eager_spawn_fabric"
    monkeypatch.delitem(sys.modules, f"kiro_crew.dashboard.{module}", raising=False)
    monkeypatch.delattr(dashboard, module, raising=False)
    scheduled = MagicMock()
    monkeypatch.setattr(chat_runner, "schedule_eager_spawn", scheduled)
    sessions = MagicMock()
    sessions.has_session.return_value = sessions.resumable_hint.return_value = False
    sessions._session_map.may_resume.return_value = False
    sessions._session_map.get_native_fork.return_value = None
    state = DashboardState(sessions=sessions, crons=MagicMock(), lessons=MagicMock(), start_time=0)
    state.get_or_create_slot(CHAT, origin=SlotOrigin.USER)
    assert ws._handle_slot_focused(state, CHAT, None, owner=True) is None
    assert not scheduled.called and not hasattr(dashboard, module)
