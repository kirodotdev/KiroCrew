"""The apps nobody asked for: they start in the background, and give way to a person.

Two at a time, what may work with nobody at the page first; an app that hangs holds up no
other one; one a person asks for goes ahead of them all; and all of them end up started.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from app_boot_helpers import Start, current, row

from kiro_crew import shutdown_event
from kiro_crew.apps import boot_start
from kiro_crew.dashboard import quiet_queue, tab_restore
from kiro_crew.testing.wait import async_wait_until, await_until, until_parked


def _rest(busy: Any = lambda: False) -> asyncio.Task[None]:
    return asyncio.create_task(boot_start.start_the_rest(busy))


@pytest.mark.asyncio
async def test_what_may_work_with_nobody_at_the_page_starts_first() -> None:
    """A fixed port may be dialled from outside the gateway, hooks and crons run by
    themselves, and any other app is reached through a request, which asks for it."""
    server = {"entryPoint": "server.py"}
    boot_start.arm(
        [
            row("a-page", ui={"pages": []}),
            row("b-backend", backend=server),
            row("c-cron", crons=[{"name": "sync"}]),
            row("d-hooks", backend={"hooks": {"on_startup": "backend.hooks:start"}}),
            row("e-fixed", backend={**server, "port": "9150"}),
        ]
    )
    assert current().names == ("e-fixed", "c-cron", "d-hooks", "b-backend", "a-page")


@pytest.mark.asyncio
async def test_two_start_at_a_time_and_all_of_them_start() -> None:
    names = [f"app-{n}" for n in range(6)]
    start = Start()
    start.held = {name: asyncio.Event() for name in names}
    rest = asyncio.ensure_future(_begun(start, names))
    for turn, name in enumerate(names):
        running = min(turn + 2, len(names))
        await async_wait_until(lambda: len(start.spawns) >= running)
        assert start.spawns == names[:running]
        start.held[name].set()
    await await_until(rest)
    assert start.loads == names
    assert await boot_start.wait_until_all_started()


async def _begun(start: Start, names: list[str]) -> None:
    start.begin(*names)
    await boot_start.start_the_rest(lambda: False)


@pytest.mark.asyncio
async def test_an_app_that_hangs_holds_up_no_other(monkeypatch: pytest.MonkeyPatch) -> None:
    """One installs its dependencies for minutes, another's hook waits for a server that
    never answers. Both start beside the others once they have had their time."""
    monkeypatch.setattr(boot_start, "SLOW_START_SECS", 0.0)
    start = Start()
    start.held = {"a-hangs": asyncio.Event(), "b-hangs": asyncio.Event()}
    start.let_go()
    start.begin("a-hangs", "b-hangs", "c", "d", "e")
    rest = _rest()
    await async_wait_until(lambda: start.loads == ["c", "d", "e"])
    await await_until(rest)
    for held in start.held.values():
        held.set()
    assert await boot_start.wait_until_all_started()


@pytest.mark.asyncio
async def test_hanging_apps_are_not_piled_up(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(boot_start, "SLOW_START_SECS", 0.0)
    names = [f"app-{n:02}" for n in range(12)]
    start = Start().begin(*names)
    rest = _rest()
    most = boot_start._MAX_SLOW + boot_start.AT_ONCE
    await until_parked(start.spawn_may_end, count=boot_start._MAX_SLOW)
    assert len(start.spawns) <= most
    start.let_go()
    await await_until(rest)
    assert await boot_start.wait_until_all_started()
    assert sorted(start.loads) == names


@pytest.mark.asyncio
async def test_an_app_somebody_asks_for_goes_ahead_of_the_line() -> None:
    names = [f"app-{n}" for n in range(6)]
    start = Start()
    start.held = {"app-0": asyncio.Event(), "app-1": asyncio.Event()}
    start.let_go()
    start.begin(*names)
    rest = _rest()
    await until_parked(start.held["app-1"])
    assert await await_until(asyncio.create_task(boot_start.bring_up("app-5", backend=False)))
    assert start.loads == ["app-5"]
    for held in start.held.values():
        held.set()
    await await_until(rest)
    assert start.loads.count("app-5") == 1


@pytest.mark.asyncio
async def test_an_app_somebody_asks_for_waits_behind_no_app_with_an_mcp_server(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A session start waits for all of those, so the gateway starts them by itself, and a
    home can have more of them than start at a time."""
    monkeypatch.setattr(boot_start, "SERVING_AT_ONCE", 2)
    monkeypatch.setattr(boot_start, "ASKED_AT_ONCE", 1)
    tools = {"tools": {"url": "http://127.0.0.1:9100/mcp"}}
    serving = [f"serves-{n}" for n in range(5)]
    start = Start()
    start.held = {name: asyncio.Event() for name in serving}
    start.let_go()
    backend = {"entryPoint": "server.py"}
    boot_start.arm([*(row(n, backend=backend, mcpServers=tools) for n in serving), row("opened")])
    boot_start.begin(start.spawn, start.load)
    boot_start.start_serving()
    await until_parked(start.held["serves-1"])
    assert start.spawns == serving[:2]
    assert await await_until(asyncio.create_task(boot_start.bring_up("opened", backend=False)))
    # One of them that somebody asks for jumps that line too.
    asked = asyncio.create_task(boot_start.bring_up("serves-4", backend=False))
    await until_parked(start.held["serves-4"])
    assert start.spawns == [*serving[:2], "opened", "serves-4"]
    for held in start.held.values():
        held.set()
    assert await await_until(asked) is True
    assert await await_until(asyncio.create_task(boot_start.wait_until_all_started()))
    assert sorted(start.loads) == sorted([*serving, "opened"])


@pytest.mark.asyncio
async def test_a_job_puts_its_app_at_the_head_of_the_line() -> None:
    names = [f"app-{n}" for n in range(5)]
    start = Start()
    start.held = {"app-0": asyncio.Event(), "app-1": asyncio.Event()}
    start.let_go()
    start.begin(*names)
    waits = boot_start.bring_up_for_job("app-4")
    assert waits is not None
    job = asyncio.ensure_future(waits)
    await until_parked(current()._over["app-4"])
    assert start.spawns == [], "a job starts nothing beside the background"
    rest = _rest()
    await until_parked(start.held["app-0"])
    assert start.spawns[0] == "app-4"
    assert await await_until(job) is True
    assert boot_start.bring_up_for_job("app-4") is None, "an app that is up holds no run"
    for held in start.held.values():
        held.set()
    await await_until(rest)


class _Clock:
    """The clock ``boot_start`` bounds its waits with. It moves when the test says so."""

    def __init__(self) -> None:
        self.now = 100.0

    def monotonic(self) -> float:
        return self.now


@pytest.mark.asyncio
async def test_a_start_gives_way_to_a_person_but_not_for_ever(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A turn can run for hours, and an app may be needed by nobody at the page. An app that
    starts no process and no hook has nothing to give way with."""
    clock = _Clock()
    monkeypatch.setattr(boot_start, "time", clock)
    monkeypatch.setattr(boot_start, "_GIVE_WAY_POLL_SECS", 0)
    looks: list[int] = []

    def _busy() -> bool:
        looks.append(1)
        return True

    start = Start()
    start.let_go()
    boot_start.arm([row("page", ui={"pages": []}), row("server")])
    boot_start.begin(start.spawn, start.load)
    rest = _rest(_busy)
    await async_wait_until(lambda: len(looks) > 4)
    assert start.loads == []
    clock.now += boot_start.GIVE_WAY_SECS
    await await_until(rest)
    assert start.loads == ["server", "page"]


@pytest.mark.asyncio
async def test_a_start_goes_on_once_the_person_is_served(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(boot_start, "_GIVE_WAY_POLL_SECS", 0)
    monkeypatch.setattr(boot_start, "GIVE_WAY_SECS", 3600.0)  # flake-ok: never waited out
    start = Start()
    start.held = {"asked": asyncio.Event()}
    start.let_go()
    start.begin("asked", "other")
    boot_start.ask("asked")
    await until_parked(start.held["asked"])
    rest = _rest()
    for _turn in range(50):  # far more turns of the loop than a start takes to begin
        await asyncio.sleep(0)
    assert start.spawns == ["asked"], "the app a person waits for has the machine"
    start.held["asked"].set()
    await await_until(rest)
    assert start.loads == ["asked", "other"]


@pytest.mark.asyncio
async def test_an_app_that_hangs_while_a_person_waits_holds_up_the_rest_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = _Clock()
    monkeypatch.setattr(boot_start, "time", clock)
    monkeypatch.setattr(boot_start, "_GIVE_WAY_POLL_SECS", 0)
    start = Start()
    start.held = {"asked": asyncio.Event()}
    start.let_go()
    start.begin("asked", "a", "b", "c", "d", "e")
    boot_start.ask("asked")
    await until_parked(start.held["asked"])
    clock.now += boot_start.SLOW_START_SECS
    await await_until(_rest())
    assert start.loads == ["a", "b", "c", "d", "e"]
    start.held["asked"].set()
    assert await boot_start.wait_until_all_started()


@pytest.mark.asyncio
async def test_a_stop_starts_none_of_the_rest() -> None:
    start = Start().begin("a", "b", "c", "d")
    rest = _rest()
    await until_parked(start.spawn_may_end, count=2)
    await await_until(asyncio.create_task(boot_start.stop()))
    assert (start.spawns, start.loads, rest.cancelled()) == (["a", "b"], [], True)
    boot_start.ask("c")
    await boot_start.start_the_rest(lambda: False)
    assert start.spawns == ["a", "b"]


# ── when the background begins ───────────────────────────────────────────────


class _State(SimpleNamespace):
    """A dashboard state a weak dictionary can hold."""

    __hash__ = object.__hash__


@pytest.mark.asyncio
async def test_background_work_waits_for_the_chats_and_the_first_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(quiet_queue, "AFTER_CLIENT_SECS", 0.0)
    monkeypatch.setattr(quiet_queue, "IDLE_NO_CLIENT_SECS", 3600.0)  # flake-ok: never waited out
    state = _State(_background_tasks=set())
    chats_back = asyncio.Event()
    order: list[str] = []

    async def _over(_state: Any, _stop: Any) -> str:
        await chats_back.wait()
        order.append("chats")
        return tab_restore.DONE

    async def _job() -> None:
        order.append("job")

    monkeypatch.setattr(tab_restore, "wait_until_over", _over)
    task = quiet_queue.when_idle(state, "work", _job)  # type: ignore[arg-type]
    await until_parked(chats_back)
    chats_back.set()
    await async_wait_until(lambda: quiet_queue._queue_of(state) is not None)  # type: ignore[arg-type]
    assert order == ["chats"]
    quiet_queue.note_client(state)  # type: ignore[arg-type]
    await await_until(task)
    assert order == ["chats", "job"]


@pytest.mark.asyncio
async def test_background_work_never_runs_for_a_start_that_was_stopped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _over(_state: Any, _stop: Any) -> str:
        return tab_restore.STOPPED

    monkeypatch.setattr(tab_restore, "wait_until_over", _over)
    job = MagicMock(side_effect=AssertionError("ran after the stop"))
    await await_until(quiet_queue.when_idle(_State(_background_tasks=set()), "work", job))  # type: ignore[arg-type]
    job.assert_not_called()
    assert not shutdown_event.is_set()
