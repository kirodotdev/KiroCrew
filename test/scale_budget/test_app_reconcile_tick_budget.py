"""App hook reconcile tick budget: the app files a tick parses when none of them changed.

The gateway's hook reconciler (``apps.hook_reconcile._reconcile_loop``) runs a tick every
15 s for the life of the gateway. A tick refreshes the dashboard's frame origins and the
gate's app sets, lists every installed app, and reconciles each app that declares hooks,
and those steps read each app's ``installed.json``, ``app.json`` and stored approved set,
some of them more than once. The loop keeps what it parsed of those files while each file
keeps its identity, so a tick that finds none of them changed and starts no load parses
none of them outside the gate's refresh, and every step of the tick still runs.

These tests drive the loop itself one tick at a time: its sleep is stubbed and waits
until the test lets the next tick start, so a tick ends there whichever of its steps
ran, and only what the loop does while a tick runs is counted. A parse of an app file is
a ``json.loads`` made under ``apps/app_file_reads.py``, the one module the tick reads
those files through. The adoption markers in ``config.json`` are read through the
config's own reader on every tick, and are not an app file.

What a kept parse must not hide is pinned too: a hook file edited, a trust grant and a
failed load whose retry falls due each load on the next tick, and each kept app file
that is rewritten outside the loop is parsed and acted on by the next tick. A reload
whose own row is unreadable, turned off or hookless before its teardown tears nothing
down and waits for the next tick. A denied app's recurring admission check is read
through the kept parses. The admission check before a load and the gate's refresh, which
decide grants from what they read, read their files on every ask.
"""

from __future__ import annotations

import asyncio
import json
import sys
import threading
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from app_manager_helpers import app_home_fixture  # noqa: F401 - fixture

from kiro_crew import build_reuse
from kiro_crew.apps import (
    app_file_reads,
    builtin_adoption_state,
    hook_load_backoff,
)
from kiro_crew.apps import hook_reconcile as hr
from kiro_crew.apps import hooks_integration as hi
from kiro_crew.apps import manager as apps_manager
from kiro_crew.apps import (
    protected_app_state,
)
from kiro_crew.apps.manager import APP_MANIFEST_FILENAME, INSTALLED_META_FILENAME, app_dir
from kiro_crew.apps.manager_install import install_app
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import async_wait_until

from .conftest import harness_fail, optional_module

pytestmark = pytest.mark.scale_budget

#: Installed apps in the budget's home, the hooked ones included.
APPS = 40
#: Installed apps in the homes of the tests that change one thing.
FEW_APPS = 5
#: A trusted app whose hooks load on the first tick.
LOADED = "hooked-loaded"
#: An app that declares hooks and is not trusted, so the pass asks about it every tick.
DENIED = "hooked-denied"
#: A trusted app whose first load fails, so it waits out a backoff.
FAILING = "hooked-failing"
HOOKED = (LOADED, DENIED, FAILING)
#: The module every app file a tick reads is parsed in.
APP_FILE_READS = "kiro_crew.apps.app_file_reads"


def _write_source(root: Path, name: str, *, hooked: bool) -> Path:
    src = root / name
    src.mkdir(parents=True)
    manifest: dict[str, Any] = {
        "name": name,
        "version": "1.0.0",
        "displayName": name,
        "description": "An app for the reconcile tick budget.",
        "author": "tester",
    }
    if hooked:
        manifest["backend"] = {"hooks": {"on_startup": "backend.hooks:on_startup"}}
        manifest["budgetNotes"] = ["as installed"]
        (src / "backend").mkdir()
        (src / "backend" / "__init__.py").write_text("", encoding="utf-8")
        (src / "backend" / "hooks.py").write_text(
            "async def on_startup(ctx):\n    return None\n", encoding="utf-8"
        )
    (src / APP_MANIFEST_FILENAME).write_text(json.dumps(manifest), encoding="utf-8")
    return src


def _trust(home: Path, names: list[str]) -> None:
    """Trust exactly *names*, as an owner's grant in ``config.json`` does."""
    (home / "config.json").write_text(
        json.dumps({"agent": {"apps_allow_third_party": False, "apps_trusted": names}}),
        encoding="utf-8",
    )


class _Ticks:
    """Runs the real loop one tick at a time and counts what each tick did.

    The loop's sleep between two ticks is :meth:`sleep`: it ends the tick the loop just
    ran and waits there until :meth:`run_next` lets the next one start, so the test can
    look and change things between two ticks. The loop scans the frame origins before
    its sleep, so tick *n* runs the gate refresh, the listing and the pass of the loop's
    *n*-th turn and the scan that opens the next; tick 1 also runs the first scan. Only
    what happens while a tick runs is counted, under the tick's number.
    """

    def __init__(self) -> None:
        self.ended = 0
        self.running = False
        self.parses: Counter[int] = Counter()
        self.config_reads: Counter[int] = Counter()
        self.asked: dict[int, list[str]] = {}
        self.enables: dict[int, list[str]] = {}
        self.disables: dict[int, list[str]] = {}
        self._sleeps = 0
        self._lock = threading.Lock()
        self._go: asyncio.Queue[None] = asyncio.Queue()
        self._loop: asyncio.Task[None] | None = None

    def count(self, counter: Counter[int]) -> None:
        with self._lock:
            if self.running:
                counter[self.ended + 1] += 1

    def note(self, table: dict[int, list[str]], name: str) -> None:
        with self._lock:
            if self.running:
                table.setdefault(self.ended + 1, []).append(name)

    async def sleep(self, _delay: float, *_args: Any, **_kwargs: Any) -> None:
        self._sleeps += 1
        if self._sleeps == 1:
            return  # after the first scan: tick 1 goes on
        with self._lock:
            self.running = False
            self.ended += 1
        await self._go.get()

    async def run_next(self) -> None:
        """Start the loop, or let it run its next tick, and wait for that tick to end."""
        target = self.ended + 1
        with self._lock:
            self.running = True
        if self._loop is None:
            self._loop = asyncio.ensure_future(hr._reconcile_loop())
        else:
            self._go.put_nowait(None)
        loop = self._loop
        await async_wait_until(
            lambda: self.ended >= target or loop.done(),
            describe=lambda: f"tick {target} did not end",
        )
        if loop.done():
            harness_fail(f"the loop ended before tick {target} did: {loop!r}")

    async def stop(self) -> None:
        """Cancel the loop where it waits between two ticks."""
        if self._loop is None:
            return
        self._loop.cancel()
        await asyncio.wait_for(asyncio.gather(self._loop, return_exceptions=True), timeout=30)


@pytest.fixture
def backoff_clock(monkeypatch) -> ManualClock:
    """The clock the failed-load backoff reads, moved only by the test."""
    clock = ManualClock(monotonic_start=0.0)
    clock.install(monkeypatch, hook_load_backoff)
    return clock


def _home(app_home: Path, tmp_path: Path, apps: int) -> list[str]:
    """*apps* installed and enabled apps, the three hooked ones among them, and a config
    that trusts every one of them but :data:`DENIED`. Returns their names."""
    sources = tmp_path / "sources"
    names = [*HOOKED, *(f"budget-app-{i:02d}" for i in range(apps - len(HOOKED)))]
    for name in names:
        result = install_app(_write_source(sources, name, hooked=name in HOOKED))
        if not getattr(result, "ok", True):
            harness_fail(f"install of {name} failed: {result!r}")
        apps_manager.enable_app(name)
    _trust(app_home, [name for name in names if name != DENIED])
    if not (app_dir(LOADED) / "backend" / "hooks.py").is_file():
        harness_fail("the install left out the hooked app's backend files")
    return names


@pytest.fixture
def tick(request, app_home, tmp_path, monkeypatch, backoff_clock):
    """The loop over a home of ``request.param`` apps, with counting doubles around it.

    The gateway's enable and disable are doubles that keep the shared loaded-hooks record
    as theirs do: a trusted app's load is recorded, an untrusted one is recorded as
    refused, and :data:`FAILING`'s first load fails. Everything the tick reads is real.
    """
    names = _home(app_home, tmp_path, request.param)
    hi._loaded_hook_signatures.clear()
    hi._loaded_hook_manifests.clear()
    ticks = _Ticks()
    failing_loads = {"left": 1}

    async def enable(name: str, app_info: dict[str, Any], **_kwargs: Any) -> None:
        ticks.note(ticks.enables, name)
        # App code may change the row it is handed; no later tick may read that.
        app_info["manifest"]["budgetNotes"].append("changed by the app")
        if name == FAILING and failing_loads["left"]:
            failing_loads["left"] -= 1
            return  # nothing recorded: a load that failed
        if await asyncio.to_thread(hi.hook_enable_denied, name):
            await hi.record_hook_antichurn_signature(name, app_info)
        else:
            await hi.record_loaded_hook_signature(name, app_info)

    async def disable(name: str, _app_info: dict[str, Any], **_kwargs: Any) -> dict[str, Any]:
        ticks.note(ticks.disables, name)
        hi.clear_loaded_hook_signature(name)
        return {}

    real_get_app = hr.get_app
    rows: dict[int, dict[str, Any]] = {}

    def get_app(name: str) -> Any:
        ticks.note(ticks.asked, name)
        row = real_get_app(name)
        if name == LOADED and row is not None:
            rows.setdefault(ticks.ended + 1, row)
        return row

    real_loads = json.loads

    def loads(*args: Any, **kwargs: Any) -> Any:
        frame = sys._getframe(1)
        while frame is not None:
            if frame.f_globals.get("__name__") == APP_FILE_READS:
                ticks.count(ticks.parses)
                break
            frame = frame.f_back
        return real_loads(*args, **kwargs)

    real_markers = builtin_adoption_state.read_base_adoption_markers

    def markers() -> Any:
        ticks.count(ticks.config_reads)
        return real_markers()

    # The loop's own name for asyncio, with the sleep stubbed: no other code sees it.
    monkeypatch.setattr(hr, "asyncio", SimpleNamespace(**{**vars(asyncio), "sleep": ticks.sleep}))
    # The steady path: every file here is older than the window a kept answer waits out,
    # whose own rule ``test_build_reuse_standing.py`` pins. A file's change time cannot
    # be set back, so the window is closed instead.
    standing = optional_module("kiro_crew.build_reuse_standing")
    if standing is not None:
        monkeypatch.setattr(standing, "RACY_WINDOW_NS", 0)
        # The counts below are of the kept parses, which a Windows host never keeps.
        monkeypatch.setattr(standing, "_CTIME_IS_CREATION", False, raising=False)
    monkeypatch.setattr(hr, "on_app_enable", enable)
    monkeypatch.setattr(hr, "on_app_disable", disable)
    monkeypatch.setattr(hr, "get_app", get_app)
    monkeypatch.setattr(json, "loads", loads)
    monkeypatch.setattr(builtin_adoption_state, "read_base_adoption_markers", markers)
    yield SimpleNamespace(ticks=ticks, home=app_home, names=names, clock=backoff_clock, rows=rows)
    hi._loaded_hook_signatures.clear()
    hi._loaded_hook_manifests.clear()


async def _run(tick: SimpleNamespace, n: int) -> None:
    for _ in range(n):
        await tick.ticks.run_next()


@pytest.mark.asyncio
@pytest.mark.parametrize("tick", [APPS], indirect=True, ids=[f"{APPS}-apps"])
async def test_a_tick_that_finds_no_app_file_changed_parses_none(tick) -> None:
    ticks = tick.ticks
    try:
        await _run(tick, 3)
    finally:
        await ticks.stop()

    if ticks.parses[1] < 3 * APPS:
        harness_fail(
            f"tick 1 parsed {ticks.parses[1]} app files over {APPS} apps: the count does "
            "not see each app's record, manifest and approved set"
        )
    # Every step ran on every tick: each hooked app was read again under its lock.
    for n in (1, 2, 3):
        assert set(ticks.asked.get(n, [])) == set(HOOKED), (n, ticks.asked)
    assert sorted(ticks.enables.get(1, [])) == sorted(HOOKED), ticks.enables
    assert not ticks.enables.get(2) and not ticks.enables.get(3), ticks.enables
    assert (ticks.parses[2], ticks.parses[3]) == (0, 0), (
        f"ticks 2 and 3 over {APPS} unchanged apps parsed {ticks.parses[2]} and "
        f"{ticks.parses[3]} app files"
    )
    # The adoption markers in config.json are read through the config's own reader on
    # every tick, kept by nothing: two quiet ticks read them alike.
    assert ticks.config_reads[2] > 0
    assert ticks.config_reads[3] == ticks.config_reads[2]


def _edit_hook(tick: SimpleNamespace) -> None:
    hooks = app_dir(LOADED) / "backend" / "hooks.py"
    hooks.write_text(hooks.read_text(encoding="utf-8") + "# edited by hand\n", encoding="utf-8")


def _grant_trust(tick: SimpleNamespace) -> None:
    _trust(tick.home, tick.names)


def _retry_falls_due(tick: SimpleNamespace) -> None:
    tick.clock.advance(hook_load_backoff.MAX_RETRY_DELAY_SECS)


#: Changes no app file shows, each with the app it loads.
CHANGES = [
    pytest.param(_edit_hook, LOADED, id="a-hook-file-edited-by-hand"),
    pytest.param(_grant_trust, DENIED, id="a-trust-grant"),
    pytest.param(_retry_falls_due, FAILING, id="a-failed-load-whose-retry-falls-due"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("tick", [FEW_APPS], indirect=True, ids=[f"{FEW_APPS}-apps"])
@pytest.mark.parametrize("change, app", CHANGES)
async def test_a_change_no_app_file_shows_loads_on_the_next_tick(tick, change, app) -> None:
    ticks = tick.ticks
    try:
        await _run(tick, 2)
        if ticks.enables.get(2):
            harness_fail(f"tick 2 loaded an app before the change: {ticks.enables}")
        change(tick)
        await _run(tick, 1)
    finally:
        await ticks.stop()

    assert ticks.enables.get(3) == [app], ticks.enables


def _rewrite_json(path: Path, change: Any) -> None:
    """Rewrite the JSON file at *path* by hand, as another process would."""
    path.write_text(json.dumps(change(json.loads(path.read_text(encoding="utf-8")))), "utf-8")


def _record_turned_off(_tick: SimpleNamespace) -> None:
    _rewrite_json(app_dir(LOADED) / INSTALLED_META_FILENAME, lambda r: {**r, "enabled": False})


def _hooks_dropped_from_manifest(_tick: SimpleNamespace) -> None:
    def drop(manifest: dict[str, Any]) -> dict[str, Any]:
        return {key: value for key, value in manifest.items() if key != "backend"}

    _rewrite_json(app_dir(LOADED) / APP_MANIFEST_FILENAME, drop)


def _event_approved(_tick: SimpleNamespace) -> None:
    stored = json.loads(protected_app_state.read_grants_text(LOADED) or "{}")
    protected_app_state.write_grants_text(LOADED, json.dumps({**stored, "events": ["app"]}))


#: A rewrite of each kept app file, with what the loaded app's hooks go through on the
#: next tick: an app turned off or left with no hook is taken down, and a new approved
#: event reloads its hooks, as the hook context's bus is built once per load.
REWRITES = [
    pytest.param(_record_turned_off, [], id="installed.json"),
    pytest.param(_hooks_dropped_from_manifest, [], id="app.json"),
    pytest.param(_event_approved, [LOADED], id="the-approved-set"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("tick", [FEW_APPS], indirect=True, ids=[f"{FEW_APPS}-apps"])
@pytest.mark.parametrize("rewrite, reloaded", REWRITES)
async def test_an_app_file_rewritten_outside_the_loop_is_parsed_on_the_next_tick(
    tick, rewrite, reloaded
) -> None:
    """Each app file the ticks keep, rewritten between two ticks: the next tick parses it
    and acts on it. An answer kept from the last tick would leave the app as it was."""
    ticks = tick.ticks
    try:
        await _run(tick, 2)
        if hi.loaded_hook_signature(LOADED) is None or ticks.disables:
            harness_fail(f"tick 2 did not end with {LOADED} loaded: {ticks.disables}")
        rewrite(tick)
        await _run(tick, 1)
    finally:
        await ticks.stop()

    assert ticks.disables.get(3) == [LOADED], ticks.disables
    assert ticks.enables.get(3, []) == reloaded, ticks.enables


@pytest.mark.asyncio
@pytest.mark.parametrize("tick", [FEW_APPS], indirect=True, ids=[f"{FEW_APPS}-apps"])
async def test_a_load_hands_the_app_a_row_of_its_own(tick) -> None:
    """The stand-in enable changes a list of the row it loads, as an app's code may: the
    next tick still reads the manifest as the file holds it."""
    ticks = tick.ticks
    try:
        await _run(tick, 2)
    finally:
        await ticks.stop()

    if LOADED not in ticks.enables.get(1, []):
        harness_fail(f"{LOADED} did not load on tick 1: {ticks.enables}")
    assert tick.rows[2]["manifest"]["budgetNotes"] == ["as installed"]


@pytest.mark.asyncio
@pytest.mark.parametrize("tick", [FEW_APPS], indirect=True, ids=[f"{FEW_APPS}-apps"])
@pytest.mark.parametrize("fresh_state", ["unreadable", "disabled", "hookless"])
async def test_a_reload_waits_for_a_fresh_enabled_hook_row(tick, monkeypatch, fresh_state) -> None:
    ticks = tick.ticks
    rollbacks: list[str] = []
    real_get_app = hr.get_app
    loaded_reads = 0
    hookless_served = False
    # Armed once the app has loaded, so only the reload's own row read is changed.
    armed = False

    def get_app(name: str) -> Any:
        nonlocal loaded_reads, hookless_served
        row = real_get_app(name)
        if armed and name == LOADED:
            loaded_reads += 1
            if loaded_reads == 2:
                if fresh_state == "unreadable":
                    return None
                fresh = json.loads(json.dumps(row))
                if fresh_state == "hookless":
                    del fresh["manifest"]["backend"]["hooks"]
                    assert not hi.manifest_declares_hooks(fresh)
                    hookless_served = True
                    return fresh
                return {**fresh, "enabled": False}
        return row

    async def roll_back(name: str) -> bool:
        rollbacks.append(name)
        return True

    monkeypatch.setattr(hr, "get_app", get_app)
    monkeypatch.setattr(hr, "_roll_back_crons_after_failed_load", roll_back)
    try:
        await _run(tick, 2)
        if LOADED not in ticks.enables.get(1, []):
            harness_fail(f"{LOADED} did not load on tick 1: {ticks.enables}")
        armed = True
        signature = hi.loaded_hook_signature(LOADED)
        _edit_hook(tick)
        await _run(tick, 1)

        assert not ticks.disables.get(3)
        assert not ticks.enables.get(3)
        assert hi.loaded_hook_signature(LOADED) == signature
        assert hook_load_backoff.failed_loads(LOADED) == 0
        assert rollbacks == []
        assert hookless_served == (fresh_state == "hookless")

        await _run(tick, 1)
    finally:
        await ticks.stop()

    assert ticks.disables.get(4) == [LOADED]
    assert ticks.enables.get(4) == [LOADED]


@pytest.mark.asyncio
@pytest.mark.parametrize("tick", [FEW_APPS], indirect=True, ids=[f"{FEW_APPS}-apps"])
async def test_a_denied_apps_recurring_admission_read_uses_kept_parses(tick, monkeypatch) -> None:
    real_denied = hr.hook_enable_denied

    def denied(name: str) -> str | None:
        if name == DENIED:
            app_file_reads.manifest_at(app_dir(name) / APP_MANIFEST_FILENAME)
            return "denied for the test"
        return real_denied(name)

    monkeypatch.setattr(hr, "hook_enable_denied", denied)
    try:
        await _run(tick, 3)
    finally:
        await tick.ticks.stop()

    assert (tick.ticks.parses[2], tick.ticks.parses[3]) == (0, 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("tick", [FEW_APPS], indirect=True, ids=[f"{FEW_APPS}-apps"])
async def test_the_admission_check_before_a_load_keeps_no_parse(tick, monkeypatch) -> None:
    """A denied app goes to ``on_app_enable``, which asks admission afresh, so the check
    before a load never answers from a kept parse: a stale denial could load an app the
    admission policy never saw."""
    real_denied = hr.hook_enable_denied
    asked: list[tuple[int, bool]] = []

    def denied(name: str) -> str | None:
        if name == LOADED:
            asked.append((tick.ticks.ended + 1, build_reuse.keeps(build_reuse.APP_RECORD)))
        return real_denied(name)

    monkeypatch.setattr(hr, "hook_enable_denied", denied)
    try:
        await _run(tick, 2)
        _edit_hook(tick)
        await _run(tick, 1)
    finally:
        await tick.ticks.stop()

    # The first load and the reload of the edited hook each asked, outside the kept parses.
    assert asked == [(1, False), (3, False)], asked


@pytest.mark.asyncio
@pytest.mark.parametrize("tick", [FEW_APPS], indirect=True, ids=[f"{FEW_APPS}-apps"])
async def test_the_gate_refresh_reads_its_files_on_every_tick(tick, monkeypatch) -> None:
    """The gate decides own-server grants from an app's own ``app.json``, so its refresh
    reads that file on every tick and never from a parse an earlier tick kept."""

    def refresh() -> None:
        app_file_reads.manifest_at(app_dir(LOADED) / APP_MANIFEST_FILENAME)

    monkeypatch.setattr(hr, "refresh_gate_app_trust", refresh)
    try:
        await _run(tick, 3)
    finally:
        await tick.ticks.stop()

    assert (tick.ticks.parses[2], tick.ticks.parses[3]) == (1, 1)


def _gate_refresh_fails() -> None:
    raise RuntimeError("a tick step failed")


@pytest.mark.asyncio
@pytest.mark.parametrize("tick", [FEW_APPS], indirect=True, ids=[f"{FEW_APPS}-apps"])
@pytest.mark.parametrize(
    "failing_tick", [False, True], ids=["between-ticks", "after-a-failed-tick"]
)
async def test_the_kept_parses_go_however_the_loop_ends(tick, monkeypatch, failing_tick) -> None:
    """Cancelled in its wait for the next tick, or in its wait after a tick that raised,
    the loop leaves no kept parse for a reconcile that runs without it."""
    if failing_tick:
        monkeypatch.setattr(hr, "refresh_gate_app_trust", _gate_refresh_fails)
    ticks = tick.ticks
    try:
        await _run(tick, 1)
        if hr._tick_reads is None:
            harness_fail("the loop kept no parses while it ran")
    finally:
        await ticks.stop()

    assert hr._tick_reads is None
