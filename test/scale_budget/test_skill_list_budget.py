"""Skill list budgets: whole catalog builds per Bot burst, and the pool they run on.

Opening a Bot's chat focuses its composer, which asks ``GET /api/skills`` for the
skill list of that chat's project. Every Bot works in its own folder, so a person
clicking down their Bots asks for one list per Bot, and each list is a whole build:
every skill root walked, every agent mapping matched. These tests seed a catalog and
21 Bot folders, the size of the busy install the budget comes from, and count:

* the builds a burst of every Bot's open costs, pinned at 1;
* whether the builds can hold the discovery pool, whose short reads (the agent
  catalog, the agent folder checks) the same opens wait on. They must not;
* whether held builds keep a new reader from settling its key. They must not.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import threading
from pathlib import Path

import pytest

from kiro_crew import skill_trust
from kiro_crew.dashboard.handlers import prompts
from kiro_crew.executors import _MAX_DISCOVERY_WORKERS, discovery_executor
from kiro_crew.testing.wait import async_wait_until, await_until, default_timeout

from .conftest import harness_fail

pytestmark = pytest.mark.scale_budget

BOTS = 21
SKILLS = 40
AGENTS = 6


async def _drain(readers: asyncio.Future) -> None:
    """Let released readers end on a slice of the lost-run bound, the share the wait
    helpers give a task's cleanup, so a failed wait plus this drain, or the bounded read
    after it, stays inside the test's timeout and fails by name. A reader's own error is
    left for that read to raise."""
    with contextlib.suppress(Exception):
        await await_until(
            readers,
            # flake-ok: a cleanup slice of the lost-run bound, never a second whole bound
            timeout=default_timeout() / 8,
            what="the released readers",
        )


@pytest.fixture(autouse=True)
def _no_burst_state():
    prompts._catalog_handoff.clear()
    prompts._catalog_waiters.clear()
    prompts._catalog_assembly_locks.clear()
    yield
    prompts._catalog_handoff.clear()
    prompts._catalog_waiters.clear()
    prompts._catalog_assembly_locks.clear()


@pytest.fixture
def catalog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A real loader over seeded skills and agent specs, with each build counted and gated."""
    from kiro_crew.config import paths
    from kiro_crew.skills import SkillsLoader

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("KIROCREW_HOME", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    agents = tmp_path / "kiro" / "agents"
    agents.mkdir(parents=True)
    monkeypatch.setattr(paths, "_agents_dir_override", lambda: agents)
    crew = tmp_path / ".kiro" / "crew" / "skills"
    for i in range(SKILLS):
        folder = crew / f"group-{i % 4}" / f"skill-{i}"
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(f"---\nname: skill-{i}\ndescription: d{i}\n---\nbody\n")
    for i in range(AGENTS):
        resources = [f"skill://~/.kiro/crew/skills/group-{i % 4}/skill-{i}/SKILL.md"]
        (agents / f"agent-{i}.json").write_text(
            json.dumps({"name": f"agent-{i}", "resources": resources})
        )
    folders = []
    for i in range(BOTS):
        folder = tmp_path / ".kiro" / "crew" / f"workspace-member-bot-{i}"
        folder.mkdir(parents=True)
        folders.append(folder)

    class _NoCapabilities:
        def available(self) -> bool:
            return False

    monkeypatch.setattr(prompts, "_capability_manager", lambda: _NoCapabilities())
    gate = threading.Event()
    builds: list[object] = []
    real_build = prompts.collect_skills_blocking

    def counted(skills, package_skills, project_dir):
        builds.append(project_dir)
        if not gate.wait(60):
            raise TimeoutError("the test never released the build")
        return real_build(skills, package_skills, project_dir)

    monkeypatch.setattr(prompts, "collect_skills_blocking", counted)
    return SkillsLoader(install_builtins=False), folders, gate, builds


@pytest.mark.asyncio
@pytest.mark.skipif(
    not skill_trust.project_skill_traversal_supported(),
    reason="no-follow project traversal is unsupported on this platform",
)
async def test_every_bot_opened_at_once_costs_one_skill_list_build(catalog) -> None:
    loader, folders, gate, builds = catalog
    burst = asyncio.ensure_future(
        asyncio.gather(*(prompts._assemble_skills_catalog(loader, f) for f in folders))
    )
    try:
        await async_wait_until(
            lambda: sum(prompts._catalog_waiters.values()) == len(folders),
            describe=lambda: f"readers in: {prompts._catalog_waiters}",
        )
    finally:
        gate.set()
        await _drain(burst)
    lists = await await_until(burst, what="the released Bot skill list readers")
    if not lists[0]:
        harness_fail("the seeded catalog listed no skill, so the count measured nothing")
    assert len(builds) <= 1, (
        f"opening {len(folders)} Bots at once ran {len(builds)} whole skill list builds "
        "(budget 1): each Bot's own folder took its own build"
    )


@pytest.mark.asyncio
async def test_skill_list_builds_leave_the_discovery_pool_free(catalog) -> None:
    """More projects of their own than the discovery pool has workers, each build held: a
    discovery read still runs."""
    loader, folders, gate, builds = catalog
    projects = []
    for i in range(_MAX_DISCOVERY_WORKERS + 1):
        (folders[i] / ".kiro" / "skills").mkdir(parents=True)
        projects.append(folders[i])
    burst = asyncio.ensure_future(
        asyncio.gather(*(prompts._assemble_skills_catalog(loader, p) for p in projects))
    )
    try:
        await async_wait_until(
            lambda: len(builds) >= _MAX_DISCOVERY_WORKERS,
            describe=lambda: f"builds started: {len(builds)}",
        )
        probe = asyncio.wrap_future(discovery_executor().submit(lambda: "ran"))
        try:
            answered = await asyncio.wait_for(probe, timeout=30)
        except asyncio.TimeoutError:
            answered = None
    finally:
        gate.set()
        await _drain(burst)
    await await_until(burst, what="the released project skill list readers")
    assert answered == "ran", (
        "a short discovery read waited behind held skill list builds: the builds run "
        "on the pool the agent catalog and the agent folder checks need"
    )


@pytest.mark.asyncio
async def test_skill_list_key_checks_leave_the_discovery_pool_free(catalog, monkeypatch) -> None:
    """More key checks than discovery workers may run without holding discovery reads."""
    loader, folders, build_gate, _builds = catalog
    check_gate = threading.Event()
    checks: list[Path] = []

    def held_check(project_dir: Path) -> bool:
        checks.append(project_dir)
        if not check_gate.wait(60):
            raise TimeoutError("the test never released the key check")
        return False

    monkeypatch.setattr(prompts, "project_adds_no_skills", held_check)
    projects = folders[: _MAX_DISCOVERY_WORKERS + 1]
    burst = asyncio.ensure_future(
        asyncio.gather(*(prompts._assemble_skills_catalog(loader, p) for p in projects))
    )
    try:
        await async_wait_until(
            lambda: len(checks) >= _MAX_DISCOVERY_WORKERS,
            describe=lambda: f"key checks started: {len(checks)}",
        )
        probe = asyncio.wrap_future(discovery_executor().submit(lambda: "ran"))
        answered = await await_until(probe, what="a discovery read behind held skill key checks")
    finally:
        check_gate.set()
        build_gate.set()
        await _drain(burst)
    await await_until(burst, what="the released skill key checks")
    assert answered == "ran"


@pytest.mark.asyncio
async def test_a_key_check_does_not_wait_behind_held_builds(catalog, monkeypatch) -> None:
    """Held builds that fill the skill list's pool: a new reader still settles its key, so
    it can join a build already under way instead of waiting for one to end."""
    # Imported here: at the top it would stop this file collecting on a tree without the
    # pool module, and the build count test above must fail there by its assert.
    from kiro_crew.skill_list_pool import MAX_SKILL_LIST_WORKERS

    loader, folders, gate, builds = catalog
    projects = []
    for i in range(MAX_SKILL_LIST_WORKERS):
        (folders[i] / ".kiro" / "skills").mkdir(parents=True)
        projects.append(folders[i])
    checked: list[Path] = []
    real_check = prompts.project_adds_no_skills

    def counted_check(project_dir: Path) -> bool:
        checked.append(project_dir)
        return real_check(project_dir)

    monkeypatch.setattr(prompts, "project_adds_no_skills", counted_check)
    burst = asyncio.ensure_future(
        asyncio.gather(*(prompts._assemble_skills_catalog(loader, p) for p in projects))
    )
    late = None
    try:
        await async_wait_until(
            lambda: len(builds) >= MAX_SKILL_LIST_WORKERS,
            describe=lambda: f"builds started: {len(builds)}",
        )
        late = asyncio.ensure_future(prompts._assemble_skills_catalog(loader, folders[-1]))
        await async_wait_until(
            lambda: folders[-1] in checked,
            describe=lambda: "the new reader's key check waits behind the held builds",
        )
    finally:
        gate.set()
        readers = [burst] if late is None else [burst, late]
        await _drain(asyncio.gather(*readers, return_exceptions=True))
    await await_until(
        asyncio.gather(*readers), what="the released project skill list readers and the new reader"
    )
