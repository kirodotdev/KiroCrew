"""The apps that a request of a fast desktop run may name, and the list of them that is made as
the panel opens.

The list is the shipped ``apps.Listing``. Only the worker pool that it is made on, and what the
system says about its apps, are stand-ins. The fakes are those of ``desktop_fast_run_fakes``.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any, Callable

import pytest
from computer_use_api_helpers import home_fixture  # noqa: F401 -- requested by name
from desktop_fast_run_fakes import (  # noqa: F401 -- the fixtures are requested by name
    CALC,
    DESK,
    NEW_NOTE,
    NOTES,
    OPEN_APPS,
    Env,
    clock_fixture,
    held_fixture,
    judge_fixture,
    limits_fixture,
    mac_fixture,
    run_request,
)

from kiro_crew.computer_use import launch_macos
from kiro_crew.computer_use.desktop_agent import apps, loop
from kiro_crew.computer_use.desktop_agent.moves import AppName
from kiro_crew.computer_use.types import AppRef
from kiro_crew.dashboard import desktop_run
from kiro_crew.decisions import gate
from kiro_crew.testing.wait import async_wait_until, await_until, finished


class Lists:
    """Stands where the worker pool does, and for what the system says: how often the apps are
    listed, and what comes of it."""

    def __init__(self) -> None:
        self.made = 0
        self.answer: "tuple[AppName, ...] | Exception" = OPEN_APPS
        #: A list is ready once this is set.
        self.ready = asyncio.Event()
        self.ready.set()

    async def run(self, call: "Callable[[], Any]", refuse: "Callable[[], Any]") -> Any:
        assert refuse() == ()
        self.made += 1
        await await_until(self.ready, what="the list of the apps")
        return call()

    def known(self, *_listed: Any) -> "tuple[AppName, ...]":
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


@pytest.fixture
def lists(clock, monkeypatch: pytest.MonkeyPatch) -> Lists:
    fake = Lists()
    clock.install(monkeypatch, apps)
    # For this module alone: the calls of a run go through the pool too.
    monkeypatch.setattr(apps, "dispatch_pool", SimpleNamespace(run_dispatch=fake.run))
    monkeypatch.setattr(apps, "known", fake.known)
    return fake


class Listed(Env):
    """A gateway whose apps are those of *listing*, as the one of a turn hands them out."""

    def __init__(self, listing: apps.Listing) -> None:
        super().__init__()
        turn: Any = SimpleNamespace(
            session_key=DESK, state=None, slot=None, message="", _current_message=None
        )
        self.of_turn = desktop_run._Env(turn, listing, 150)

    async def apps(self) -> "tuple[AppName, ...]":
        return await self.of_turn.apps()


# ── which apps ──


def test_the_apps_a_request_may_name(monkeypatch: pytest.MonkeyPatch) -> None:
    refused = AppRef("Secret", 5, "x.secret", window_id=5)
    state = SimpleNamespace(on=True, refusal=None, mac=True)
    svc = SimpleNamespace(
        session_refusal=lambda: state.refusal,
        list_apps=lambda: (CALC, refused, AppRef("", 6, "x.nameless")),
        anchor_verifier=lambda: None,
    )
    monkeypatch.setattr(apps.enable_state, "load_state", lambda: {})
    monkeypatch.setattr(apps.enable_state, "is_enabled", lambda _state: state.on)
    monkeypatch.setattr(apps.enable_state, "load_policy_config", lambda _state: None)
    monkeypatch.setattr(apps.service, "get_shared_service", lambda: svc)
    monkeypatch.setattr(
        apps.policy, "check_app", lambda ref, _cfg, **_kw: "no" if ref == refused else None
    )
    installed = tuple(SimpleNamespace(name=name) for name in ("calculator", "Music"))
    monkeypatch.setattr(launch_macos, "installed_apps", lambda: installed)
    monkeypatch.setattr(apps.platform_compat, "IS_MACOS", True)
    calc = AppName("Calculator", "com.apple.calculator", running=True, pid=CALC.pid)
    assert apps.known() == (calc, AppName("Music"))
    monkeypatch.setattr(apps.platform_compat, "IS_MACOS", False)
    assert apps.known() == (calc,)
    state.refusal = "locked"
    assert apps.known() == ()
    state.refusal, state.on = None, False
    assert apps.known() == ()


# ── the list ──


@pytest.mark.asyncio
async def test_the_first_request_has_the_list_that_was_begun_as_the_panel_opened(lists) -> None:
    listing = apps.Listing()
    listing.begin()
    assert await finished(listing.get(), "the list") == OPEN_APPS
    assert lists.made == 1


@pytest.mark.asyncio
async def test_a_list_is_made_for_a_request_that_finds_none(lists) -> None:
    assert await finished(apps.Listing().get(), "the list") == OPEN_APPS
    assert lists.made == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(("past", "made"), [(0.0, 1), (1.0, 2)])
async def test_an_old_list_is_made_again(lists, clock, past: float, made: int) -> None:
    """A panel can stand open for long before its first words."""
    listing = apps.Listing()
    listing.begin()
    clock.advance(apps.LIST_SECS + past)
    assert await finished(listing.get(), "the list") == OPEN_APPS
    assert lists.made == made


@pytest.mark.asyncio
@pytest.mark.parametrize("was", [(), OSError("no windows")], ids=["empty", "failed"])
async def test_a_list_with_nothing_on_it_is_made_again(
    lists, was: "tuple[AppName, ...] | Exception"
) -> None:
    """Computer Use was off, or the system did not answer. The next request asks anew."""
    listing = apps.Listing()
    lists.answer = was
    listing.begin()
    await async_wait_until(lambda: lists.made == 1)
    lists.answer = OPEN_APPS
    assert await finished(listing.get(), "the list") == OPEN_APPS
    assert lists.made == 2


@pytest.mark.asyncio
async def test_one_list_is_made_at_a_time(lists) -> None:
    lists.ready.clear()
    listing = apps.Listing()
    listing.begin()
    asked = [asyncio.ensure_future(listing.get()) for _ in range(2)]
    await async_wait_until(lambda: lists.made)
    listing.begin()
    lists.ready.set()
    for one in asked:
        assert await finished(one, "the list") == OPEN_APPS
    assert lists.made == 1


@pytest.mark.asyncio
async def test_a_list_that_takes_too_long_serves_the_next_request(
    mac, held, judge, limits, lists
) -> None:
    """A request that gives up does not take the list with it."""
    lists.ready.clear()
    env = Listed(apps.Listing())
    slow = asyncio.ensure_future(run_request(NEW_NOTE, env=env))
    await async_wait_until(lambda: lists.made)
    limits.over()
    outcome = await finished(slow, "the run")
    assert (outcome.kind, outcome.why) == (loop.UNFIT, loop.WHY_NO_ANSWER)
    assert (judge.requests, env.sent) == ([], [])
    lists.ready.set()
    assert (await run_request(NEW_NOTE, env=env)).kind == loop.DONE
    assert lists.made == 1


@pytest.mark.asyncio
async def test_a_list_that_cannot_be_made_leaves_the_request_to_the_agent(
    mac, held, judge, lists
) -> None:
    lists.answer = OSError("no windows")
    env = Listed(apps.Listing())
    outcome = await run_request(NEW_NOTE, env=env)
    assert (outcome.kind, outcome.done, judge.requests, env.sent) == (loop.UNFIT, (), [], [])


@pytest.mark.asyncio
async def test_an_app_that_the_last_request_opened_is_open_for_the_next(
    mac, held, judge, monkeypatch
) -> None:
    """The panel stays open between the two, and people name the app again."""
    mac.apps, mac.launchable = (CALC,), (NOTES,)
    monkeypatch.setattr(apps, "_installed", lambda: (CALC.name, NOTES.name))
    listing = apps.Listing()
    listing.begin()
    env = Listed(listing)
    judge.opens(NOTES.name)
    opened = await run_request("open Notes", env=env)
    assert (opened.kind, opened.done) == (loop.DONE, ("Opened Notes.",))
    judge.wishes = None
    outcome = await run_request(NEW_NOTE, env=env)
    assert (outcome.kind, outcome.done) == (loop.DONE, ("Pressed New Note.",))


# ── as the panel opens ──


@pytest.mark.asyncio
async def test_the_apps_are_listed_as_the_panel_opens(lists, monkeypatch) -> None:
    """With or without a decision model: an exact order needs none."""
    monkeypatch.setattr(gate, "capabilities", lambda *_: None)
    agent = SimpleNamespace(apps=apps.Listing())
    await finished(desktop_run.list_apps(agent), "the list of the apps")
    assert lists.made == 1
    assert await finished(agent.apps.get(), "the list") == OPEN_APPS
    assert lists.made == 1


@pytest.mark.asyncio
async def test_what_fails_as_the_panel_opens_is_asked_again_by_the_request(lists) -> None:
    lists.answer = OSError("no windows")
    agent = SimpleNamespace(apps=apps.Listing())
    await finished(desktop_run.list_apps(agent), "the list of the apps")
    lists.answer = OPEN_APPS
    assert await finished(agent.apps.get(), "the list") == OPEN_APPS


@pytest.mark.asyncio
async def test_a_run_gets_the_apps_of_its_panel(lists) -> None:
    listing = apps.Listing()
    listing.begin()
    assert await finished(Listed(listing).apps(), "the list") == OPEN_APPS
    assert lists.made == 1
