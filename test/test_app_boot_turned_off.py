"""An app somebody turns off, or takes the trust of, before it has started or while it does.

A start holds its app's lifecycle lock, and gives the app up instead of letting the
change wait until it is up: no hook of it is loaded and no backend launched after the press.
A change that is refused leaves the app on, so the app then comes up.
What another app is doing, such as installing its dependencies for a minute, never matters.
No process is started here.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import apps_routes_coverage_helpers as routes
import pytest
from aiohttp.test_utils import TestClient, TestServer
from app_boot_helpers import Start, row, start_over
from trusted_apps_api_helpers import (  # noqa: F401 - fixtures
    _client,
    _install,
    _stored,
    home_fixture,
    mock_sel_fixture,
)

from kiro_crew.apps import boot_start, crew_api_grant, hooks_integration, teardown
from kiro_crew.apps.manager import _read_installed, app_lifecycle_lock
from kiro_crew.config.loader_document import _config_write_lock
from kiro_crew.cron import CronStoreBusy
from kiro_crew.testing.wait import async_wait_until, await_until, until_parked

SLOW, UP = "aaa-installs", "bbb-up"


async def _lock_of(name: str) -> str:
    async with app_lifecycle_lock(name):
        return name


async def _turn_off(name: str) -> None:
    """What a change of *name* does once it has its lock: the teardown ends its start."""
    async with app_lifecycle_lock(name):
        boot_start.note_handled(name)


def _held(*names: str) -> Start:
    """A start in which each of *names* is held in its spawn, and then in its hooks."""
    start = Start()
    start.held = {name: asyncio.Event() for name in names}
    start.let_go()
    return start


async def _spawning(start: Start, *names: str) -> None:
    """Somebody asked for each of *names*, and its spawn has begun."""
    for name in names:
        boot_start.ask(name)
        await until_parked(start.held[name])


# ── what a press waits for ───────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_an_app_whose_spawn_has_begun_is_let_go_once_it_has_ended() -> None:
    """Told to stop, it ends its own child. Freed earlier, the lock would let a teardown run
    beside a spawn that still has one."""
    start = _held("other", UP).begin("other", UP)
    await _spawning(start, "other", UP)
    async with boot_start.given_up(UP):
        asked = [boot_start.stopping(name) for name in (UP, "other", "")]
        assert asked == [True, False, False]
        change = asyncio.create_task(_turn_off(UP))
        await until_parked(app_lifecycle_lock(UP))
        start.held[UP].set()
        await await_until(change)
    assert start.loads == [] and boot_start.never_began(UP)
    assert boot_start.is_starting("other", backend=False)
    await _finish(start)
    assert start.spawns == ["other", UP]


@pytest.mark.asyncio
@pytest.mark.parametrize("asked", [False, True])
async def test_an_app_whose_spawn_has_not_begun_is_let_go_at_once(
    monkeypatch: pytest.MonkeyPatch, asked: bool
) -> None:
    """Nobody asked for it, or it waits behind as many others as may start at a time. Who
    waits for it is answered, and it is started by nothing afterwards."""
    monkeypatch.setattr(boot_start, "ASKED_AT_ONCE", 1)
    start = _held("other").begin("other", UP)
    await _spawning(start, "other")
    waits = asyncio.create_task(boot_start.bring_up(UP, backend=False)) if asked else None
    if asked:
        await until_parked(start_over(UP))
    async with boot_start.given_up(UP):
        await await_until(asyncio.create_task(_turn_off(UP)))
    if waits is not None:
        assert await await_until(waits) is True
    start.held["other"].set()
    boot_start.ask(UP)
    await start.finish()
    assert start.spawns == ["other"]


@pytest.mark.asyncio
async def test_an_app_whose_hooks_are_loading_or_loaded_is_not_given_up() -> None:
    """Its code runs, so its own start ends first and its shutdown hook is owed."""
    start = Start()
    start.spawn_may_end.set()
    start.begin(UP)
    boot_start.ask(UP)
    await until_parked(start.hooks_may_end)
    async with boot_start.given_up(UP, "installed-since"):
        assert app_lifecycle_lock(UP).locked() and not boot_start.stopping(UP)
        await start.finish()
    async with boot_start.given_up(UP):
        assert not boot_start.stopping(UP)
    assert start.loads == [UP] and not boot_start.never_began(UP)


# ── a change that is refused ─────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("spawning", [False, True])
async def test_an_app_that_a_refused_change_left_on_comes_up(spawning: bool) -> None:
    """Whoever waits for it waits on, and is answered by the app. Its spawn was told to end,
    so it is made again."""
    start = _held(UP).begin(UP)
    if spawning:
        await _spawning(start, UP)
    waits = asyncio.create_task(boot_start.bring_up(UP, backend=False))
    async with boot_start.given_up(UP):
        start.held[UP].set()
        await await_until(asyncio.create_task(_lock_of(UP)))
        boot_start.ask(UP)
        assert start.loads == [] and not waits.done()
    assert await await_until(waits) is True
    assert (start.spawns, start.loads) == ([UP] * (2 if spawning else 1), [UP])


@pytest.mark.asyncio
async def test_a_change_whose_caller_goes_away_leaves_a_spawn_that_is_made_again() -> None:
    """The change is over before the spawn it cut has ended."""
    start = _held(UP).begin(UP)
    await _spawning(start, UP)
    async with boot_start.given_up(UP):
        pass
    assert boot_start.stopping(UP), "a spawn cut in the middle has no backend to load beside"
    start.held[UP].set()
    assert await await_until(asyncio.create_task(boot_start.bring_up(UP, backend=False)))
    assert (start.spawns, start.loads) == ([UP, UP], [UP])


@pytest.mark.asyncio
async def test_an_app_is_given_up_until_the_last_of_its_changes_is_over() -> None:
    start = Start().begin(UP)
    start.let_go()
    async with boot_start.given_up(UP):
        async with boot_start.given_up(UP):
            pass
        assert boot_start.stopping(UP)
        await start.finish()
        assert start.spawns == []
    assert await await_until(asyncio.create_task(boot_start.bring_up(UP, backend=False)))


# ── the presses ──────────────────────────────────────────────────────────────


@pytest.fixture
def loaded(home: Path, tmp_path: Path, mock_sel: Any, monkeypatch: Any) -> list[str]:
    """The apps whose hooks the start loads. Both apps are installed and enabled."""
    names: list[str] = []

    async def _load(name: str, _info: dict[str, Any], **_kw: Any) -> None:
        names.append(name)

    async def _torn_down(name: str, _record: dict[str, Any], **_kw: Any) -> dict[str, Any]:
        boot_start.note_handled(name)
        return {}

    for name in (SLOW, UP):
        _install(tmp_path, name, enabled=True)
    monkeypatch.setattr(hooks_integration, "_lifecycle_dispatcher", AsyncMock())
    monkeypatch.setattr(hooks_integration, "_start_app_hooks", _load)
    monkeypatch.setattr(teardown, "on_app_disable", _torn_down)
    monkeypatch.setattr(teardown, "stop_app_backend", lambda _name: True)
    monkeypatch.setattr(teardown, "deregister_app", lambda _name: None)
    return names


async def _gateway_start(*spawning: str) -> Start:
    """A start in which the spawn of each of *spawning* has begun."""
    start = _held(SLOW, UP)
    boot_start.arm([row(SLOW), row(UP)])
    boot_start.begin(start.spawn, hooks_integration.on_gateway_startup)
    await _spawning(start, *spawning)
    return start


async def _allowed_on_disk(home: Path) -> Any:
    """The stored blanket flag, read off the loop under the lock the press's write holds.

    The press replaces config.json on a worker thread, and on Windows a file being replaced
    cannot be opened, so the read waits for the write to end.
    """

    def _read() -> Any:
        with _config_write_lock(home / "config.json"):
            return _stored(home).get("apps_allow_third_party")

    return await asyncio.to_thread(_read)


async def _finish(start: Start) -> None:
    for held in start.held.values():
        held.set()
    await start.finish()


@pytest.mark.asyncio
async def test_no_app_waits_for_the_spawn_of_one_that_sorts_first(loaded: list[str]) -> None:
    """For its own hooks, for a request to it or for a change of it."""
    start = await _gateway_start(SLOW)
    start.held[UP].set()
    assert await await_until(asyncio.create_task(boot_start.bring_up(UP, backend=False)))
    assert loaded == [UP]
    assert await await_until(asyncio.create_task(_lock_of(UP))) == UP
    assert boot_start.is_starting(SLOW, backend=False)
    await _finish(start)
    assert await await_until(asyncio.create_task(boot_start.wait_until_all_started()))
    assert loaded == [UP, SLOW]


@pytest.mark.asyncio
@pytest.mark.parametrize("spawning", [False, True])
@pytest.mark.parametrize("change", ["disable", "uninstall"])
async def test_an_app_is_turned_off_without_coming_up_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str, spawning: bool
) -> None:
    routes._setup_env(tmp_path, monkeypatch)
    routes._install(tmp_path)
    monkeypatch.setattr(teardown, "stop_app_backend", lambda _name: True)
    begun = ["other", *([routes.APP] if spawning else [])]
    start = _held(*begun).begin("other", routes.APP)
    await _spawning(start, *begun)
    async with TestClient(TestServer(routes._make_app(dashboard_user="owner"))) as client:
        press = asyncio.create_task(client.post(f"/api/apps/{routes.APP}/{change}", json={}))
        if spawning:
            await until_parked(app_lifecycle_lock(routes.APP))
            start.held[routes.APP].set()
        answer = await await_until(press, what=change)
        assert answer.status == 200, await answer.text()
    assert boot_start.is_starting("other", backend=False)
    start.held["other"].set()
    await start.finish()
    assert (start.spawns, start.loads) == (begun, ["other"])


@pytest.mark.asyncio
@pytest.mark.parametrize("refusal", ["grant kept", "cron store busy", "not a migrated builtin"])
async def test_an_uninstall_that_is_refused_leaves_the_app_to_come_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, refusal: str
) -> None:
    """It answers that nothing has been changed."""
    from kiro_crew.apps import routes_uninstall

    routes._setup_env(tmp_path, monkeypatch)
    routes._install(tmp_path)
    app: dict[str, Any] = {}
    if refusal == "grant kept":
        monkeypatch.setattr(
            "kiro_crew.apps.routes.trust_grant_removal_blocked",
            lambda _name: "the file is read-only",
        )
    elif refusal == "cron store busy":
        app["state"] = SimpleNamespace(crons=object())
        busy = AsyncMock(side_effect=CronStoreBusy("another process holds the lock"))
        monkeypatch.setattr(routes_uninstall, "_deregister_crons_with_retry", busy)
    start = _held(routes.APP).begin(routes.APP)
    await _spawning(start, routes.APP)
    press = asyncio.create_task(
        routes_uninstall._run_uninstall_fenced(
            routes_uninstall._InProcessRequest(app),  # type: ignore[arg-type]
            routes.APP,
            {},
            keep_data=True,
            keep_dependencies=False,
            keep_specific=[],
            retired_builtin=refusal == "not a migrated builtin",
        )
    )
    await until_parked(app_lifecycle_lock(routes.APP))
    start.held[routes.APP].set()
    assert (await await_until(press)).status in (400, 409)
    assert await await_until(asyncio.create_task(boot_start.bring_up(routes.APP, backend=False)))
    assert start.loads == [routes.APP]


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["revoke", "revoke as it spawns", "allow all off"])
async def test_an_app_that_lost_its_trust_is_not_loaded_after_the_press(
    home: Path, loaded: list[str], how: str
) -> None:
    async with _client() as client:
        api = "/api/security/trusted-apps"
        trusted = [SLOW] if how == "allow all off" else [SLOW, UP]
        for name in trusted:
            assert (await client.post(f"{api}/{name}", json={"confirm": True})).status == 200
        if how == "allow all off":
            assert (await client.put(f"{api}/allow-all", json={"value": True})).status == 200
        # Another app is still spawning, and nobody may have asked for this one.
        spawning = how == "revoke as it spawns"
        start = await _gateway_start(SLOW, *([UP] if spawning else []))
        if how != "allow all off":
            press = asyncio.create_task(client.delete(f"{api}/{UP}"))
            if spawning:
                await until_parked(app_lifecycle_lock(UP))
                start.held[UP].set()
        else:
            press = asyncio.create_task(client.put(f"{api}/allow-all", json={"value": False}))
        answer = await await_until(press, what=how)
        assert answer.status == 200, await answer.text()
        assert _read_installed(UP).enabled is False
        assert UP not in _stored(home).get("apps_trusted", [])
        assert _stored(home).get("apps_allow_third_party", False) is False
        await _finish(start)
        assert await await_until(asyncio.create_task(boot_start.wait_until_all_started()))
    assert loaded == [SLOW]


@pytest.mark.asyncio
async def test_blanket_trust_is_off_on_disk_before_an_install_has_ended(
    home: Path, loaded: list[str]
) -> None:
    """The app the flag admitted is installing its dependencies. A gateway that ends in that
    time must not start with the trust the owner took away."""
    async with _client() as client:
        api = "/api/security/trusted-apps"
        assert (await client.put(f"{api}/allow-all", json={"value": True})).status == 200
        start = await _gateway_start(SLOW, UP)
        press = asyncio.create_task(client.put(f"{api}/allow-all", json={"value": False}))

        async def _off_or_answered() -> bool:
            return press.done() or await _allowed_on_disk(home) is False

        await async_wait_until(_off_or_answered, describe=lambda: press)
        assert not press.done()
        assert boot_start.stopping(SLOW) and boot_start.stopping(UP)
        for held in start.held.values():
            held.set()
        answer = await await_until(press, what="the press")
        assert (await answer.json())["stopped"] == [SLOW, UP]
        await start.finish()
    assert loaded == []
    assert [_read_installed(name).enabled for name in (SLOW, UP)] == [False, False]


@pytest.mark.asyncio
async def test_an_app_that_spawns_as_blanket_trust_goes_runs_its_on_disable_once_before(
    home: Path, loaded: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """What an earlier process's onEnable left running is known to that script alone, and it
    may not run once the flag is off on disk."""
    trusted: list[tuple[str, bool]] = []

    async def _script(name: str, _command: str, **_kw: Any) -> dict[str, Any]:
        trusted.append((name, _stored(home).get("apps_allow_third_party")))
        return {}

    declared = {"setup": {"onDisable": "stop-the-helper"}}
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.security_trusted_apps.get_app",
        lambda name: {"name": name, "enabled": True, "manifest": declared},
    )
    monkeypatch.setattr(teardown, "run_lifecycle_script", _script)
    async with _client() as client:
        api = "/api/security/trusted-apps/allow-all"
        assert (await client.put(api, json={"value": True})).status == 200
        start = await _gateway_start(SLOW)
        press = asyncio.create_task(client.put(api, json={"value": False}))

        async def _off() -> bool:
            return await _allowed_on_disk(home) is False

        await async_wait_until(_off)
        await _finish(start)
        answer = await await_until(press, what="the press")
        assert (await answer.json())["stopped"] == [SLOW, UP]
    assert sorted(trusted) == [(SLOW, True), (UP, True)]


@pytest.mark.asyncio
@pytest.mark.parametrize("why", ["it holds no grant", "the setting cannot be written"])
async def test_a_revoke_that_stops_nothing_lets_the_app_come_up(
    home: Path, loaded: list[str], why: str
) -> None:
    async with _client() as client:
        api = f"/api/security/trusted-apps/{UP}"
        if why != "it holds no grant":
            assert (await client.post(api, json={"confirm": True})).status == 200
        start = await _gateway_start(SLOW, UP)
        if why != "it holds no grant":
            (home / "config.json").write_text("{", encoding="utf-8")
        press = asyncio.create_task(client.delete(api))
        await until_parked(app_lifecycle_lock(UP))
        await _finish(start)
        assert (await await_until(press)).status in (200, 409)
        assert await await_until(asyncio.create_task(boot_start.wait_until_all_started()))
    assert sorted(loaded) == [SLOW, UP]


# ── what the teardown then runs ──────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("given_up", [True, False])
async def test_the_shutdown_hook_of_an_app_that_was_given_up_is_not_what_starts_it(
    monkeypatch: pytest.MonkeyPatch, given_up: bool
) -> None:
    dispatcher = AsyncMock(_invoke=AsyncMock(return_value=True))
    monkeypatch.setattr(hooks_integration, "_lifecycle_dispatcher", dispatcher)
    start = _held(UP).begin(UP)
    await _spawning(start, UP)
    hooks = {"on_shutdown": "backend.hooks:on_shutdown"}
    record = {"name": UP, "enabled": True, "manifest": {"backend": {"hooks": hooks}}}
    async with boot_start.given_up(*([UP] if given_up else [])):
        start.held[UP].set()
        await await_until(asyncio.create_task(_lock_of(UP)))
        await hooks_integration.on_app_disable(UP, record, startup_stopped=True)
    assert dispatcher._invoke.await_count == (0 if given_up else 1)


# ── who else takes these locks ───────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_grant_pass_holds_no_app_while_another_one_starts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """It waits for the lock of an app that is being started with no other app's lock held:
    each one is let go before the next is asked for."""
    judged: list[str] = []
    monkeypatch.setattr(crew_api_grant, "reconcile_app", judged.append)
    monkeypatch.setattr(
        "kiro_crew.dashboard.local_authorization_installed.apps_with_grant",
        lambda _store: ["aa-up", "zz-installs"],
    )
    start = _held("zz-installs").begin("aa-up", "zz-installs")
    await _spawning(start, "zz-installs")
    assert await boot_start.bring_up("aa-up", backend=False)
    grants = asyncio.create_task(crew_api_grant.reconcile_after_listen())
    await until_parked(app_lifecycle_lock("zz-installs"))
    assert judged == ["aa-up"]
    assert await await_until(asyncio.create_task(_lock_of("aa-up"))) == "aa-up"
    start.held["zz-installs"].set()
    await await_until(grants)
    assert judged == ["aa-up", "zz-installs"]
