"""A layout file damaged past its meta table is rebuilt from its store: the upkeep
pass checks the file (``LayoutSidecar.find_damage``), and a damaged one reads as
unusable until its build is adopted. Helpers and the ``env`` fixture are the layout
API tests' own; the page damage is the layout tests' (``_smash``)."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest
from member_memory_helpers import env as _member_env
from test_memory_graph_layout import _root_pages, _smash
from test_memory_graph_layout_api import (
    EVERYWHERE,
    _build_here,
    _db,
    _finished_from,
    _get,
    _ready,
    _seed,
    _spawned,
    _tier,
)

from kiro_crew import memory_graph_service
from kiro_crew.dashboard.handlers import memory_graph_layout_api as api

env = _member_env
pytestmark = pytest.mark.xdist_group("member_memory_api")

BOX = (-1e9, -1e9, 1e9, 1e9)
STORE = "member-alice"


def _served(env, monkeypatch) -> tuple[memory_graph_service.StoreGraph, Path, list[Path]]:
    """Store :data:`STORE` with 30 memories and its layout in place, after one
    pass on it, and the build children started from then on, each writing a
    build of the store as it is when this returns."""
    tier = _tier(env, STORE)
    _seed(tier, 30)
    layout = _build_here(env, STORE)
    built = _build_here(env, STORE, layout.with_name("built-copy.sqlite"))
    started = _spawned(monkeypatch, _finished_from(built))
    graph = memory_graph_service.graph_for(_db(env, STORE))
    assert graph.refresh(tier) == memory_graph_service.STATUS_READY
    return graph, layout, started


def _damage_lines(caplog) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.name == memory_graph_service.logger.name and "damaged" in r.getMessage()
    ]


@pytest.mark.asyncio
async def test_the_first_pass_on_a_damaged_layout_rebuilds_it(env, monkeypatch, caplog):
    """A layout damaged while no gateway ran: the first pass on the file, as
    after a restart, finds the damage before it reads the file."""
    tier = _tier(env, STORE)
    _seed(tier, 30)
    layout = _build_here(env, STORE)
    built = _build_here(env, STORE, layout.with_name("built-copy.sqlite"))
    started = _spawned(monkeypatch, _finished_from(built))
    _smash(layout, _root_pages(layout)["clusters"])
    graph = memory_graph_service.graph_for(_db(env, STORE))
    assert graph.sidecar.meta() is not None
    caplog.set_level(logging.WARNING, logger=memory_graph_service.logger.name)

    assert graph.refresh(tier) == memory_graph_service.STATUS_BUILDING
    assert started == [_db(env, STORE)]
    assert _damage_lines(caplog) == [
        "memory graph layout of store member-alice is damaged; rebuilding it from the store"
    ]
    assert str(env.home) not in _damage_lines(caplog)[0]
    body = await _ready(env, STORE)
    assert body["clusters"]
    assert len(graph.sidecar.ids_in_box(BOX)) == 30
    assert started == [_db(env, STORE)]
    assert len(_damage_lines(caplog)) == 1


@pytest.mark.asyncio
async def test_a_pass_that_fails_on_a_damaged_page_rebuilds_the_layout(env, monkeypatch):
    """Damaged in place after its first check: the next pass that reads the page
    fails on it, finds the damage and starts the build, instead of failing again
    at every pass."""
    graph, layout, started = _served(env, monkeypatch)
    tier = _tier(env, STORE)
    _smash(layout, _root_pages(layout)["nodes"])
    assert tier.set_semantic("user.late", "a late note", 0.9, "user_explicit") is None

    assert graph.refresh(tier) == memory_graph_service.STATUS_BUILDING
    assert started == [_db(env, STORE)]
    await _ready(env, STORE)
    assert "user.late" in graph.sidecar.ids_in_box(BOX)
    assert len(graph.sidecar.ids_in_box(BOX)) == 31


@pytest.mark.asyncio
async def test_refresh_checks_the_layout_again_and_rebuilds_it(env, monkeypatch):
    """Damage no pass reads (the links, which a node page reads), in place after
    the file's first check: a pass nobody forced leaves it, and the tab's Refresh
    checks the file again and starts its build."""
    graph, layout, started = _served(env, monkeypatch)
    tier = _tier(env, STORE)
    _smash(layout, _root_pages(layout)["links"])

    assert graph.refresh(tier) == memory_graph_service.STATUS_READY
    assert started == []
    assert graph.refresh(tier, force=True) == memory_graph_service.STATUS_BUILDING
    assert started == [_db(env, STORE)]
    await _ready(env, STORE)
    page = await _get(env, api.api_memory_graph_nodes, STORE, bbox=EVERYWHERE)
    assert len(page["nodes"]) == 30


@pytest.mark.asyncio
async def test_a_failed_pass_on_a_sound_layout_starts_no_build(env, monkeypatch):
    """A SQLite error that is not the layout file's (the store's own damage, a
    busy lock): the check finds the file sound, the pass fails as it would
    anyway, and the file keeps serving."""
    graph, layout, started = _served(env, monkeypatch)
    tier = _tier(env, STORE)
    checks: list[bool] = []
    find_damage = graph.sidecar.find_damage

    def checked(again=False):
        checks.append(again)
        return find_damage(again)

    def failing(_db_path):
        raise memory_graph_service.sqlite3.DatabaseError("database disk image is malformed")

    monkeypatch.setattr(graph.sidecar, "find_damage", checked)
    monkeypatch.setattr(graph.sidecar, "catch_up_plan", failing)
    assert tier.set_semantic("user.late", "a late note", 0.9, "user_explicit") is None

    with pytest.raises(memory_graph_service.sqlite3.DatabaseError):
        graph.refresh(tier)
    assert checks == [False, True]
    assert started == []
    assert graph.sidecar.meta() is not None and layout.exists()
