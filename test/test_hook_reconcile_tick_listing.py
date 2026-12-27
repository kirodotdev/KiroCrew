"""The hook reconcile tick lists apps without the per-family grant rows it discards.

``reconcile_once`` reads only ``name``, ``enabled`` and ``manifest`` from each listing
row, so ``_reconcile_loop`` lists with ``list_apps(grant_rows=False)``. The candidate
set must be the same with and without those rows, and every other part of the row
(the record, the contained manifest, the approved-grants row) must stay.
"""

from __future__ import annotations

import ast
import asyncio
import inspect
import textwrap
from typing import Any

import pytest
from app_manager_helpers import app_home_fixture  # noqa: F401 - fixture

from kiro_crew.apps import hook_reconcile as hr
from kiro_crew.apps import manager as apps_manager
from kiro_crew.apps import manager_lookup
from kiro_crew.apps.hooks_integration import manifest_declares_hooks
from kiro_crew.testing.wait import async_wait_until


def _hooked(name: str) -> dict[str, Any]:
    """A stand-in built-in that declares a hook and grant families, ``members`` included.

    No app that ships declares a hook, so the listing gets its hooked apps from here."""
    return {
        "name": name,
        "version": "1.0.0",
        "displayName": "Hooked stand-in",
        "description": "A built-in that declares a hook and grant families.",
        "author": "kirocrew",
        "backend": {"hooks": {"on_startup": "backend.crew:on_startup"}},
        "permissions": {
            "api": [f"/api/apps/{name}/*"],
            "events": ["notification"],
            "members": True,
            "agentTurns": True,
        },
    }


#: Two built-in apps that declare hooks and grant families, as on a full gateway.
ENABLED = ("aaa-hooked", "bbb-hooked")
#: A shipped app that declares no hooks, enabled too.
HOOKLESS = "workflows"


def _grant_keys(row: dict[str, Any]) -> set[str]:
    """A listing row's keys that end in ``Grant``, the per-family grant rows' naming."""
    return {key for key in row if key.endswith("Grant")}


@pytest.fixture
def home(app_home, monkeypatch):
    monkeypatch.setattr(apps_manager, "_BUILTIN_APPS", [_hooked(name) for name in ENABLED])
    apps_manager.register_builtin_apps()
    for name in (*ENABLED, HOOKLESS):
        apps_manager.enable_app(name)
    return app_home


def _list_apps_builders() -> list[tuple[Any, str]]:
    """The per-family grant row builders ``list_apps`` calls, in call order, read from its
    source: (module, name), the module being where the call looks the name up."""
    import importlib

    tree = ast.parse(textwrap.dedent(inspect.getsource(manager_lookup.list_apps)))
    imported = {
        alias.asname or alias.name: node.module
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
    }
    calls = sorted(
        (
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id.endswith("_grant_row")
        ),
        key=lambda node: (node.lineno, node.col_offset),
    )
    return [
        (
            (
                importlib.import_module(imported[c.func.id])
                if c.func.id in imported
                else manager_lookup
            ),
            c.func.id,
        )
        for c in calls
    ]


BUILDERS = _list_apps_builders()


def test_the_builders_are_found_in_the_listing_source():
    assert BUILDERS, "the source scan found no grant row builder"
    assert len({name for _, name in BUILDERS}) == len(BUILDERS)


def _spy_builders(monkeypatch: pytest.MonkeyPatch, calls: list[str]) -> None:
    for target, name in BUILDERS:
        real = getattr(target, name)

        def spy(*args: Any, _real: Any = real, _name: str = name, **kwargs: Any) -> Any:
            calls.append(_name)
            return _real(*args, **kwargs)

        monkeypatch.setattr(target, name, spy)


async def _scheduled(monkeypatch: pytest.MonkeyPatch, rows: list[dict[str, Any]]) -> list[str]:
    """The names ``reconcile_once`` schedules for *rows*, without running a pass."""
    scheduled: list[str] = []

    async def _done() -> None:
        return None

    def record(name: str, snapshot_info: Any) -> Any:
        scheduled.append(name)
        return _done()

    # The candidates the pass adds from process-wide state are this test's own: empty.
    monkeypatch.setattr(hr, "loaded_hook_apps", lambda: set())
    monkeypatch.setattr(hr, "apps_with_retained_startup", lambda: set())
    monkeypatch.setattr(hr, "pending_reload_cron_rollback", set())
    monkeypatch.setattr(hr, "_inflight_app_tasks", {})
    monkeypatch.setattr(hr, "_reconcile_app", record)
    await hr.reconcile_once(rows)
    return sorted(scheduled)


@pytest.mark.asyncio
async def test_the_candidate_set_is_the_same_without_the_grant_rows(home, monkeypatch):
    light = apps_manager.list_apps(grant_rows=False)  # before any full listing
    full = apps_manager.list_apps()

    by_name = {r["name"]: r for r in full}
    assert by_name[HOOKLESS]["enabled"] and not manifest_declares_hooks(by_name[HOOKLESS])
    with_rows = await _scheduled(monkeypatch, full)
    without_rows = await _scheduled(monkeypatch, light)
    assert with_rows == sorted(ENABLED), "premise: the enabled shipped apps are the candidates"
    assert without_rows == with_rows

    # A disabled app that declares hooks and has grant rows is no candidate either way.
    apps_manager.disable_app(ENABLED[1])
    full = apps_manager.list_apps()
    off = {r["name"]: r for r in full}[ENABLED[1]]
    assert not off["enabled"] and manifest_declares_hooks(off) and _grant_keys(off), "premise"
    with_rows = await _scheduled(monkeypatch, full)
    without_rows = await _scheduled(monkeypatch, apps_manager.list_apps(grant_rows=False))
    assert with_rows == without_rows == [ENABLED[0]]


def _spy_builder_keys(monkeypatch: pytest.MonkeyPatch, keys: dict[str, set[str]]) -> None:
    """Record, per app, the keys the grant row builders return."""
    for target, name in BUILDERS:
        real = getattr(target, name)

        def spy(app: str, *args: Any, _real: Any = real, **kwargs: Any) -> Any:
            result = _real(app, *args, **kwargs)
            keys.setdefault(app, set()).update(result)
            return result

        monkeypatch.setattr(target, name, spy)


def test_only_the_per_family_grant_rows_are_left_out(home, monkeypatch):
    """The keys left out are exactly what the builders returned, for an enabled app and
    for a disabled one (``ENABLED[1]`` is disabled here for that)."""
    from kiro_crew.apps import builtin_adoption

    # No app that ships is a pinned one any more, so one gets its adoption row from here.
    monkeypatch.setattr(
        builtin_adoption,
        "adoption_row",
        lambda name, *_args, **_kwargs: {"state": "pending"} if name == ENABLED[0] else None,
    )
    apps_manager.disable_app(ENABLED[1])
    light = apps_manager.list_apps(grant_rows=False)  # before any full listing
    returned: dict[str, set[str]] = {}
    _spy_builder_keys(monkeypatch, returned)
    full = apps_manager.list_apps()

    by_name = {r["name"]: r for r in full}
    assert by_name[ENABLED[0]]["enabled"] and not by_name[ENABLED[1]]["enabled"], "premise"
    assert returned.get(ENABLED[0]) and returned.get(ENABLED[1]), ("premise: grant rows", returned)
    assert set(returned) <= set(by_name), "the spy keyed each result by its app"
    assert all(k.endswith("Grant") for keys in returned.values() for k in keys), returned
    assert [r["name"] for r in light] == [r["name"] for r in full]
    assert any("adoption" in r for r in light), "premise: the adoption row is built"
    for full_row, light_row in zip(full, light):
        left_out = set(full_row) - set(light_row)
        assert left_out == returned.get(full_row["name"], set()), full_row["name"]
        assert light_row == {k: v for k, v in full_row.items() if k not in left_out}
        assert list(light_row) == [k for k in full_row if k not in left_out], "key order"


def test_the_light_listing_calls_no_grant_row_builder(home, monkeypatch):
    calls: list[str] = []
    _spy_builders(monkeypatch, calls)

    apps_manager.list_apps(grant_rows=False)
    assert calls == []
    apps_manager.list_apps()
    assert set(calls) == {name for _, name in BUILDERS}, "premise: the full listing calls all"


def _function_returns(fn: Any) -> list[ast.expr]:
    """The ``return`` values of *fn*'s own body (nested functions and lambdas excluded)."""
    tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
    found: list[ast.expr] = []

    def visit(node: ast.AST, top: bool) -> None:
        if not top and isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            return
        if isinstance(node, ast.Return) and node.value is not None:
            found.append(node.value)
        for child in ast.iter_child_nodes(node):
            visit(child, False)

    visit(tree.body[0], True)
    return found


@pytest.mark.parametrize("target,name", BUILDERS, ids=[name for _, name in BUILDERS])
def test_every_builder_returns_only_a_grant_key(target, name):
    """Each builder's own ``return`` values, read from its source, are ``{}``, a dict with
    one literal key ending in ``Grant``, or a ``FlagGrant``'s ``row`` whose ``row_key``
    ends in ``Grant``. That is a check of the return shape, not of what the code does."""
    fn = getattr(target, name)
    returns = _function_returns(fn)
    assert returns, name
    for value in returns:
        if isinstance(value, ast.Call) and isinstance(value.func, ast.Attribute):
            assert value.func.attr == "row", ast.unparse(value)
            flag = getattr(inspect.getmodule(fn), value.func.value.id)
            assert flag.row_key.endswith("Grant"), flag.row_key
            continue
        assert isinstance(value, ast.Dict), ast.unparse(value)
        keys = [k.value for k in value.keys if isinstance(k, ast.Constant)]
        assert len(keys) == len(value.keys) <= 1, ast.unparse(value)
        assert all(k.endswith("Grant") for k in keys), keys


def test_no_builder_changes_the_manifest_it_is_handed(home, monkeypatch):
    """The builders get the same ``manifest_data`` the row then carries, so one that
    changed it would make the full and the light ``manifest`` differ."""
    import copy

    changed: list[str] = []
    for target, name in BUILDERS:
        real = getattr(target, name)

        def guard(app: str, manifest: Any, *a: Any, _real: Any = real, _n: str = name, **k: Any):
            before = copy.deepcopy(manifest)
            result = _real(app, manifest, *a, **k)
            if manifest != before:
                changed.append(f"{_n}({app})")
            return result

        monkeypatch.setattr(target, name, guard)

    apps_manager.list_apps()
    assert changed == []


def test_the_light_listing_still_reads_each_approved_set(home, monkeypatch):
    """The light listing still reads the protected approved set for every app, through
    ``_approved_grants_row``; that read is where a legacy set is frozen."""
    reads: list[str] = []
    real = apps_manager._read_approved_grants

    def spy(name: str) -> Any:
        reads.append(name)
        return real(name)

    monkeypatch.setattr(apps_manager, "_read_approved_grants", spy)
    names = [r["name"] for r in apps_manager.list_apps(grant_rows=False)]
    assert reads == names


def test_the_light_listing_still_contains_each_manifest(home, monkeypatch):
    contained: list[str] = []
    real = apps_manager.contain_command_agents

    def spy(manifest_data: Any, agents: Any, entry: Any, **kwargs: Any) -> Any:
        contained.append(entry.name)
        return real(manifest_data, agents, entry, **kwargs)

    monkeypatch.setattr(apps_manager, "contain_command_agents", spy)
    names = [r["name"] for r in apps_manager.list_apps(grant_rows=False)]
    assert contained == names


def test_the_default_listing_builds_the_row_in_its_source_order(home, monkeypatch):
    order: list[str] = []
    real = apps_manager._approved_grants_row
    monkeypatch.setattr(
        apps_manager,
        "_approved_grants_row",
        lambda name: (order.append("approved"), real(name))[1],
    )
    _spy_builders(monkeypatch, order)

    rows = apps_manager.list_apps()
    one_row = ["approved", *(name for _, name in BUILDERS)]
    assert order == one_row * len(rows)


@pytest.mark.asyncio
async def test_the_tick_lists_without_the_grant_rows(monkeypatch):
    calls: list[dict[str, Any]] = []

    def listing(**kwargs: Any) -> list[dict[str, Any]]:
        calls.append(kwargs)
        return []

    async def no_pass(installed: Any) -> None:
        return None

    monkeypatch.setattr(hr, "POLL_INTERVAL_SECS", 0.0)
    monkeypatch.setattr(hr, "refresh_frame_sources", lambda: "")
    monkeypatch.setattr(hr, "refresh_gate_app_trust", lambda: None)
    monkeypatch.setattr(hr, "list_apps", listing)
    monkeypatch.setattr(hr, "reconcile_once", no_pass)

    task = asyncio.ensure_future(hr._reconcile_loop())
    try:
        await async_wait_until(lambda: bool(calls))
    finally:
        task.cancel()
        await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), timeout=30)

    assert calls[0] == {"grant_rows": False}


def test_a_grant_row_cannot_replace_the_manifest(home, monkeypatch):
    """``manifest`` is set after the grant rows, so a row that named it would lose."""
    from kiro_crew.apps import members_grant

    real = members_grant.members_grant_row

    def clashing(name: str, manifest: Any) -> dict[str, Any]:
        return {**real(name, manifest), "manifest": {"replaced": True}}

    monkeypatch.setattr(members_grant, "members_grant_row", clashing)
    rows = {r["name"]: r for r in apps_manager.list_apps()}

    assert rows["aaa-hooked"]["manifest"] != {"replaced": True}
    assert manifest_declares_hooks(rows["aaa-hooked"])


@pytest.mark.asyncio
async def test_one_tick_lists_the_real_apps_without_the_grant_rows(home, monkeypatch):
    """The real listing, through the loop's own binding, keyword included. The hookless
    app is disabled first, so the tick also lists a disabled app."""
    apps_manager.disable_app(HOOKLESS)
    seen: list[list[dict[str, Any]]] = []
    real = hr.list_apps
    real_pass = hr.reconcile_once

    def listing(**kwargs: Any) -> list[dict[str, Any]]:
        return real(**kwargs)

    async def capture(installed: Any) -> None:
        seen.append(installed)

    monkeypatch.setattr(hr, "POLL_INTERVAL_SECS", 0.0)
    monkeypatch.setattr(hr, "refresh_frame_sources", lambda: "")
    monkeypatch.setattr(hr, "refresh_gate_app_trust", lambda: None)
    monkeypatch.setattr(hr, "list_apps", listing)
    monkeypatch.setattr(hr, "reconcile_once", capture)

    task = asyncio.ensure_future(hr._reconcile_loop())
    try:
        await async_wait_until(lambda: bool(seen))
    finally:
        task.cancel()
        await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), timeout=30)

    full = real()
    assert any(_grant_keys(r) for r in full), "premise: the full listing has grant rows"
    assert any(not r["enabled"] for r in full), "premise: some listed app is disabled"
    assert [r["name"] for r in seen[0]] == [r["name"] for r in full], "every app, disabled too"
    assert [set(r) for r in seen[0]] == [set(f) - _grant_keys(f) for f in full]
    monkeypatch.setattr(hr, "reconcile_once", real_pass)
    assert await _scheduled(monkeypatch, seen[0]) == sorted(ENABLED)


@pytest.mark.asyncio
async def test_a_raising_grant_row_no_longer_stops_the_ticks_pass(home, monkeypatch, caplog):
    """On main a raising builder aborted the tick's listing and the loop skipped the pass."""
    from kiro_crew.apps import aws_cli_operations

    def broken(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("grant row failed")

    passes: list[list[str]] = []
    listings: list[int] = []
    listings_at_pass: list[int] = []
    real = hr.list_apps

    def listing(**kwargs: Any) -> list[dict[str, Any]]:
        listings.append(1)
        return real(**kwargs)

    async def capture(installed: Any) -> None:
        passes.append([r["name"] for r in installed])
        listings_at_pass.append(len(listings))

    monkeypatch.setattr(aws_cli_operations, "aws_cli_grant_row", broken)
    monkeypatch.setattr(hr, "list_apps", listing)
    monkeypatch.setattr(hr, "POLL_INTERVAL_SECS", 0.0)
    monkeypatch.setattr(hr, "refresh_frame_sources", lambda: "")
    monkeypatch.setattr(hr, "refresh_gate_app_trust", lambda: None)
    monkeypatch.setattr(hr, "reconcile_once", capture)

    task = asyncio.ensure_future(hr._reconcile_loop())
    try:
        await async_wait_until(lambda: bool(passes))
    finally:
        task.cancel()
        await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), timeout=30)

    assert set(ENABLED) <= set(passes[0])
    assert listings_at_pass[0] == 1, "the first tick's listing reached the pass"
    assert not any("hook reconcile loop error" in r.getMessage() for r in caplog.records)


def test_a_grant_row_that_raises_no_longer_stops_the_ticks_listing(home, monkeypatch):
    """A grant row builder that raises (``aws_cli_grant_row`` catches nothing) fails the full
    listing, as on main, but not the tick's: the tick never calls it."""
    from kiro_crew.apps import aws_cli_operations

    def broken(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("grant row failed")

    monkeypatch.setattr(aws_cli_operations, "aws_cli_grant_row", broken)

    with pytest.raises(RuntimeError, match="grant row failed"):
        apps_manager.list_apps()
    assert {r["name"] for r in apps_manager.list_apps(grant_rows=False)} >= set(ENABLED)
