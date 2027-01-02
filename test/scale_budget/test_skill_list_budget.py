"""Skill list budgets: whole catalog builds per Bot burst, and the pool they run on.

Opening a Bot's chat focuses its composer, which asks ``GET /api/skills`` for the
skill list of that chat's project. Every Bot works in its own folder, so a person
clicking down their Bots asks for one list per Bot, and each list is a whole build:
every skill root walked, every agent mapping matched. These tests seed a catalog and
21 Bot folders, the size of the busy install the budget comes from, and count:

* the builds a burst of every Bot's open costs, pinned at 1;
* whether the builds can hold the discovery pool, whose short reads (the agent
  catalog, the agent folder checks) the same opens wait on. They must not;
* whether held builds keep a new reader from settling its key. They must not;
* what a second request asks of the disk: no file opened, no folder listed, and a few
  stats per skill.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp.test_utils import TestClient, TestServer
from disk_calls_helpers import DiskCalls
from skill_browser_helpers import _make_app
from skills_home_helpers import read_agents_from

from kiro_crew import skill_trust
from kiro_crew.dashboard import read_facts
from kiro_crew.dashboard.handlers import crew_board_flight, prompts
from kiro_crew.executors import _MAX_DISCOVERY_WORKERS, discovery_executor
from kiro_crew.security import paths_targets
from kiro_crew.testing.clock import ManualClock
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


@pytest.fixture
def catalog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A real loader over seeded skills and agent specs, with each build counted and gated."""
    from kiro_crew.skills import SkillsLoader

    # The seeded files are as young as the test, and a build that read a file changed a
    # moment ago is not kept. An installed catalog is older than that.
    monkeypatch.setattr(read_facts, "SETTLE_NS", 0)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("KIROCREW_HOME", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    agents = tmp_path / "kiro" / "agents"
    agents.mkdir(parents=True)
    read_agents_from(monkeypatch, agents)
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
async def test_every_bot_opened_at_once_costs_one_skill_list_build(catalog, monkeypatch) -> None:
    loader, folders, gate, builds = catalog
    arrived: list[str] = []
    real = crew_board_flight.shared_board

    async def counting(name, key, build):
        arrived.append(key)
        return await real(name, key, build)

    monkeypatch.setattr(crew_board_flight, "shared_board", counting)
    burst = asyncio.ensure_future(
        asyncio.gather(*(prompts._assemble_skills_catalog(loader, f) for f in folders))
    )
    try:
        await async_wait_until(
            lambda: len(arrived) == len(folders),
            describe=lambda: f"readers in: {len(arrived)}",
        )
    finally:
        gate.set()
        await _drain(burst)
    lists = await await_until(burst, what="the released Bot skill list readers")
    if not lists[0].answer.rows:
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


@pytest.mark.asyncio
@pytest.mark.skipif(os.name == "nt", reason="Windows asks each path's resolution again")
@pytest.mark.parametrize(
    ("chat", "agent", "rows", "opens", "listings"),
    [
        # The agents folder is listed to see whether a spec came or went.
        ("", "", SKILLS, 0, 1),
        # And again for the agent's own mapping, once per scope and once for the project,
        # whose ``.kiro`` is opened without following links.
        ("bot", "agent-0", 1, 1, 6),
    ],
)
async def test_a_second_request_reads_no_file_and_stats_each_skill_a_few_times(
    catalog, monkeypatch, tmp_path, chat, agent, rows, opens, listings
) -> None:
    loader, folders, gate, builds = catalog
    gate.set()
    # The path gate resolves its own targets again after a time that follows their cost.
    ManualClock().install(monkeypatch, paths_targets)
    state = SimpleNamespace(
        _slots={"bot": SimpleNamespace(project=str(folders[0]), _app="")},
        context_builder=None,
        _standalone_skills=loader,
    )
    disk = DiskCalls(monkeypatch, tmp_path)
    async with TestClient(TestServer(_make_app(state))) as client:

        async def ask() -> list[dict]:
            answer = await client.get(
                "/api/skills",
                params={"agent": agent} if agent else {},
                headers={"X-Session-Key": chat} if chat else {},
            )
            assert answer.status == 200
            body = await answer.json()
            return body["skills"] if agent else body

        first = await ask()
        if len(first) != rows:
            harness_fail(f"{len(first)} skills listed for {agent!r}, seeded {rows}")
        built = len(builds)
        with disk.counted() as calls:
            assert await ask() == first
    if not calls:
        harness_fail("the counter saw no call, so the count measured nothing")
    assert len(builds) == built, "nothing changed, yet the list was built again"
    assert calls["opens"] <= opens and calls["listings"] <= listings, (
        f"{dict(calls)}, budget {opens} opens and {listings} listings: "
        f"{[path for path in disk.paths if not path.startswith('stats')]}"
    )
    assert (
        calls["stats"] <= 3 * SKILLS
    ), f"a second request for {SKILLS} skills took {calls['stats']} stats (budget {3 * SKILLS})"
