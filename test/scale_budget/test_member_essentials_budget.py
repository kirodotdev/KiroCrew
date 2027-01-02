"""Managed-source screen budget: admin-overlap passes per screened path in a Bot turn.

Every Bot follow-up turn builds the member's essentials, and every path that build
reads is screened against managed memory and member state
(``_refuse_managed_candidate``). Which workspaces a path is compared against
depends on the root table alone: a workspace that is an admin root, holds one, or
sits under one at a managed entry is admin state itself. That overlap pass
(``_admitted_workspaces``) checks each workspace against each admin root, so a
screen that runs it per path costs paths x workspaces x roots on every turn, and a
crew grows one workspace per Bot.

These tests build one Bot follow-up prompt with the default workspace alone and
with 21 workspaces, and count product calls: root tables read, overlap passes run
and paths screened. The overlap runs once per root table at both sizes, never once
per screened path.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import member_essential_context_helpers
import pytest

from kiro_crew import member_essential_context as mec
from kiro_crew.config.loader_document import update_config_locked

from .conftest import harness_fail

pytestmark = pytest.mark.scale_budget

env = member_essential_context_helpers.env
_close_skills_loaders = member_essential_context_helpers._close_skills_loaders

#: Workspaces in the large build: the default folder and one per Bot of a 20-Bot crew.
WORKSPACES = 21


@dataclass
class _ScreenCounts:
    """What one build did in the screen; ``tables`` holds each table's distinct workspaces."""

    tables: list[int] = field(default_factory=list)
    overlap_passes: int = 0
    screened: int = 0


def _count_screen(monkeypatch: pytest.MonkeyPatch) -> _ScreenCounts:
    """Count tables, overlap passes and screened paths, patched through the facade.

    Only calls on this test's thread count: the patch is seen by every thread of the
    worker, and the build runs on the thread that calls it.
    """
    counts = _ScreenCounts()
    owner = threading.get_ident()
    real_table = mec._managed_root_table
    real_overlap = mec._admitted_workspaces
    real_screen = mec._refuse_managed_candidate

    def table(**kwargs: Any) -> Any:
        built = real_table(**kwargs)
        if threading.get_ident() == owner:
            counts.tables.append(len(dict.fromkeys(built[1])))
        return built

    def overlap(built: Any) -> list[Path]:
        if threading.get_ident() == owner:
            counts.overlap_passes += 1
        return real_overlap(built)

    def screen(*args: Any, **kwargs: Any) -> None:
        if threading.get_ident() == owner:
            counts.screened += 1
        real_screen(*args, **kwargs)

    monkeypatch.setattr(mec, "_managed_root_table", table)
    monkeypatch.setattr(mec, "_admitted_workspaces", overlap)
    monkeypatch.setattr(mec, "_refuse_managed_candidate", screen)
    return counts


def _configure_workspaces(count: int) -> None:
    """Configure *count* named workspaces, each with its own folder.

    The table always lists the default folder too, so it holds ``count + 1`` workspaces.
    """

    def mutate(doc: dict) -> dict:
        workspaces = doc.setdefault("workspaces", {})
        for index in range(count):
            name = f"member-peer{index:02d}"
            workspaces[name] = {"dir": f"workspace-{name}"}
            (mec.config_dir() / f"workspace-{name}").mkdir(parents=True, exist_ok=True)
        return doc

    update_config_locked(mutate=mutate)


def _follow_up_build(env) -> str:
    message, _ = env.builder.build_message(
        "Continue",
        False,
        "dashboard:member-writer",
        memory_store=env.store,
        member=env.member,
        project=str(env.project),
    )
    return message


def _build_counts(env, workspaces: int) -> _ScreenCounts:
    _configure_workspaces(workspaces - 1)
    _follow_up_build(env)  # warm: the first build of a process reads more than a turn does
    with pytest.MonkeyPatch.context() as patch:
        counts = _count_screen(patch)
        message = _follow_up_build(env)
    if "Project rules: run the review checks." not in message:
        harness_fail("the follow-up build did not read the project's AGENTS.md")
    if set(counts.tables) != {workspaces}:
        harness_fail(f"expected tables of {workspaces} workspaces, read {counts.tables}")
    return counts


def test_the_admin_overlap_runs_once_per_root_table_not_per_screened_path(env):
    small = _build_counts(env, 1)
    large = _build_counts(env, WORKSPACES)
    for counts in (small, large):
        # Non-vacuity: the build screens more paths than it reads tables, so an overlap
        # pass per screened path could not hide inside the per-table count.
        assert counts.screened > len(counts.tables) > 0, counts
        assert counts.overlap_passes == len(counts.tables), counts
    # No more overlap passes per screened path with 21 workspaces than with one.
    assert large.overlap_passes * small.screened <= small.overlap_passes * large.screened


def test_the_screen_of_a_path_runs_no_overlap_pass(env, monkeypatch, tmp_path):
    """A path screened inside one read reuses the read's admitted workspaces, and a path
    screened outside any read pays one table and one pass, never one per workspace."""
    _configure_workspaces(WORKSPACES - 1)
    counts = _count_screen(monkeypatch)
    elsewhere = tmp_path / "elsewhere"
    with mec._managed_roots_scope():
        for index in range(10):
            mec._refuse_managed_source(elsewhere / f"guide-{index}.md")
    assert (len(counts.tables), counts.overlap_passes, counts.screened) == (1, 1, 10)
    mec._refuse_managed_source(elsewhere / "guide.md")
    assert (len(counts.tables), counts.overlap_passes, counts.screened) == (2, 2, 11)
    assert counts.tables == [WORKSPACES, WORKSPACES]
