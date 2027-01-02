"""Behavioural tests for the ``GET /api/skills`` single-flight join.

Covers:
- concurrent readers coalesce onto ONE assembly (the measured fix: 0% -> 87.5%
  redundant-scan elimination at 8-way)
- NOTHING is retained past the burst, so a later read always rescans and the
  base's recorded "no result cache" default still holds
- a different loader is a different catalog and never joins
- readers of different projects serialize on the one global assembly lock
- a project the build does not read, such as a Bot's own folder, shares the
  projectless scan, and its rows are the projectless ones
- no module owes the catalog an invalidation: no invalidator exists to call

Every test stubs the two expensive collaborators (the edition capability manager
and ``collect_skills_blocking``) and counts calls, so "shared one assembly" is
asserted by the assembler NOT running rather than by a latency measurement.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import threading
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from aiohttp.test_utils import TestClient, TestServer

# Reused rather than re-implemented: these are the same scaffolding helpers the
# skills-browser suite builds its endpoint tests from. Imported instead of
# copied, and the test lives HERE instead of being appended there, because that
# module carries 155 lines of pre-existing black drift -- touching it would bury
# this fix under unrelated reformatting.
from test_skill_browser import _make_app, _write_skill  # type: ignore[import-not-found]

from kiro_crew import skill_trust
from kiro_crew.dashboard.handlers import prompts
from kiro_crew.testing.links import make_dir_link
from kiro_crew.testing.wait import async_wait_until, await_until, default_timeout

#: A folder can share the projectless scan only where a project tree can be walked
#: without following a link; elsewhere every project keeps its own key.
_SHARING_PLATFORM = pytest.mark.skipif(
    not skill_trust.project_skill_traversal_supported(),
    reason="no-follow project traversal is unsupported on this platform",
)


@pytest.fixture(autouse=True)
def clean_protocol_state():
    """Each test starts and ends with no in-flight bookkeeping.

    This is module state, so a leaked handoff or waiter count from a neighbour
    could serve one test from another's rows -- which would make a broken join
    look correct.
    """
    prompts._catalog_handoff.clear()
    prompts._catalog_waiters.clear()
    prompts._catalog_assembly_locks.clear()
    yield
    prompts._catalog_handoff.clear()
    prompts._catalog_waiters.clear()
    prompts._catalog_assembly_locks.clear()


@pytest.fixture
def stub_assembly(monkeypatch):
    """Replace both expensive collaborators and count assembler invocations."""
    calls = {"n": 0}

    class _NoCapabilities:
        def available(self) -> bool:
            return False

    def _collect(skills, package_skills, project_dir):
        calls["n"] += 1
        # Echo BOTH inputs the catalog varies by, so a key that omits either
        # shows up as a wrong value rather than only as a wrong call count.
        return [
            {
                "key": f"skill-for-{project_dir}",
                "name": "s",
                "description": "",
                "loader": id(skills),
            }
        ]

    monkeypatch.setattr(prompts, "_capability_manager", lambda: _NoCapabilities())
    monkeypatch.setattr(prompts, "collect_skills_blocking", _collect)
    return calls


@pytest.fixture
def loader():
    """One SkillsLoader stand-in per test.

    Reused across calls WITHIN a test on purpose: a gateway has a single loader,
    so passing a fresh object per call would exercise the isolation gate instead
    of the behaviour each test names.
    """
    return object()


@pytest.fixture
def agents_dir(tmp_path, monkeypatch):
    """An empty agents directory the catalog reads, for a test to add specs to."""
    from kiro_crew.config import paths

    directory = tmp_path / "kiro" / "agents"
    directory.mkdir(parents=True)
    monkeypatch.setattr(paths, "_agents_dir_override", lambda: directory)
    return directory


def _project_with_skills(root: Path, name: str) -> Path:
    """A project whose own ``.kiro/skills`` folder the catalog lists, so it has its own key."""
    project = root / name
    (project / ".kiro" / "skills").mkdir(parents=True)
    return project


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


class TestSkillsCatalogSingleFlight:
    """Concurrent readers must share one assembly.

    This is the whole fix. Measured against a counting assembler, 8 simultaneous
    reads produced 8 assemblies -- a 0% elimination rate precisely under the
    contention the slow samples came from.
    """

    @pytest.mark.asyncio
    async def test_concurrent_misses_coalesce_into_one_assembly(
        self, stub_assembly, loader, monkeypatch, tmp_path, agents_dir
    ):
        # The contract is "readers that arrive WHILE an assembly is in flight share
        # it", so the assembly must still be in flight when they arrive. The
        # counting stub returns instantly, and that turned this into a race the
        # test did not control: the leader's executor job can finish before the
        # loop reaches the ``await`` -- Python 3.13 sets the wrapped future's state
        # synchronously when the pool thread is already done -- and awaiting a
        # done future does not yield. The leader then completes with a waiter
        # count of 1, offers nothing, and the second reader assembles again
        # (observed once in five full runs under load: n == 2). Hold the assembly
        # on a gate until every reader has queued behind the leader; that is the
        # situation being asserted, established rather than hoped for.
        gate = threading.Event()
        counting = prompts.collect_skills_blocking

        def _gated(skills, package_skills, project_dir):
            gate.wait(10)
            return counting(skills, package_skills, project_dir)

        monkeypatch.setattr(prompts, "collect_skills_blocking", _gated)
        project = _project_with_skills(tmp_path, "a")
        key = (loader, str(project))

        burst = asyncio.ensure_future(
            asyncio.gather(*[prompts._assemble_skills_catalog(loader, project) for _ in range(8)])
        )
        try:
            # Each reader settles its key on the key-check pool first, so count
            # until all eight queue rather than for a number of loop turns.
            await async_wait_until(
                lambda: prompts._catalog_waiters.get(key) == 8,
                describe=lambda: f"readers queued: {prompts._catalog_waiters.get(key)}",
            )
        finally:
            gate.set()
            await _drain(burst)
        results = await await_until(burst, what="the released catalog readers")

        assert stub_assembly["n"] == 1, (
            "each concurrent reader assembled its own catalog; without coalescing the "
            "endpoint pays N scans exactly when it is contended"
        )
        assert all(r is results[0] for r in results), "joined readers got different objects"

    @pytest.mark.asyncio
    async def test_a_later_sequential_read_reassembles(self, stub_assembly, loader):
        """Nothing survives the burst, so the recorded no-result-cache default holds.

        This is the property that removes every invalidation obligation: a read
        that is not part of a concurrent burst scans current on-disk state, so an
        out-of-app edit can never be hidden and no mutator owes this code a call.
        """
        await prompts._assemble_skills_catalog(loader, Path("/proj/a"))
        await prompts._assemble_skills_catalog(loader, Path("/proj/a"))
        assert stub_assembly["n"] == 2, (
            "a second, non-concurrent read was served from retained rows -- the join "
            "is storing a result past its burst, which reintroduces staleness"
        )
        assert not prompts._catalog_handoff, "the handoff outlived its burst"
        assert not prompts._catalog_waiters, "waiter bookkeeping leaked"

    @pytest.mark.asyncio
    async def test_different_keys_assemble_in_parallel(
        self, monkeypatch, loader, tmp_path, agents_dir
    ):
        """Two projects hold DIFFERENT assembly locks, so neither waits on the other.

        Coalescing is per key: it must not turn unrelated catalogs into a queue.
        Assembly is not reliably sub-second, so a shared lock would give a
        multi-project burst worse tail latency than the base's parallel scans. If a
        single global lock is ever reintroduced, this fails. Each project has its
        own skills folder, so their catalogs really differ.
        """
        overlap = {"now": 0, "max": 0}
        both_in = asyncio.Event()

        async def _assemble(skills, project_dir):
            overlap["now"] += 1
            overlap["max"] = max(overlap["max"], overlap["now"])
            if overlap["now"] == 2:
                both_in.set()
            # Each reader reaches the assembly after its own project check, so hold
            # the first one in it until the second arrives, or a bound passes.
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(both_in.wait(), timeout=30)
            overlap["now"] -= 1
            return [{"name": str(project_dir)}]

        monkeypatch.setattr(prompts, "_assemble_skills_catalog_uncached", _assemble)
        await asyncio.gather(
            prompts._assemble_skills_catalog(loader, _project_with_skills(tmp_path, "a")),
            prompts._assemble_skills_catalog(loader, _project_with_skills(tmp_path, "b")),
        )
        assert overlap["max"] == 2, (
            "two different projects did not assemble concurrently, so they are "
            "serializing on a shared lock and one project's burst now delays another"
        )

    @pytest.mark.asyncio
    async def test_a_key_lock_does_not_outlive_its_burst(self, stub_assembly, loader):
        """The per-key lock registry is bounded by the waiter count, not unbounded.

        A lock dict keyed on (loader, project) would otherwise retain an entry per
        project ever browsed, holding the loader alive with it.
        """
        await prompts._assemble_skills_catalog(loader, Path("/proj/a"))
        assert prompts._catalog_assembly_locks == {}, (
            "a key's assembly lock survived the last reader leaving, so the registry "
            "grows once per project visited"
        )

    @pytest.mark.asyncio
    async def test_a_different_loader_does_not_join(self, stub_assembly):
        """Two readers holding DIFFERENT loaders never share one assembly.

        The loader is the key's first element, so a different loader is a different
        key and the two cannot collide on one in-flight entry. Were the loader left
        out of the key, these two would collide and the second would be handed rows
        assembled from a catalog it never asked for.
        """
        loader_a = object()
        loader_b = object()
        results = await asyncio.gather(
            prompts._assemble_skills_catalog(loader_a, Path("/proj/a")),
            prompts._assemble_skills_catalog(loader_b, Path("/proj/a")),
        )
        assert stub_assembly["n"] == 2, (
            "a reader with a different loader joined an assembly started under another "
            "loader, so it received rows for a catalog it never asked for"
        )
        assert results[0] is not results[1], "two distinct loaders were served the same object"


class TestProjectsTheCatalogDoesNotReadShareOneScan:
    """A project the build would not read lists what a projectless chat lists.

    Each Bot works in its own folder, so a person clicking down their Bots asks for
    one catalog per Bot. Such folders share the projectless scan; a project the
    build does read keeps its own key, so no chat is served another's rows.
    """

    @_SHARING_PLATFORM
    @pytest.mark.asyncio
    async def test_bot_folders_opened_together_share_one_scan(
        self, stub_assembly, loader, monkeypatch, tmp_path, agents_dir
    ):
        gate = threading.Event()
        asked: list[object] = []
        counting = prompts.collect_skills_blocking

        def _gated(skills, package_skills, project_dir):
            asked.append(project_dir)
            if not gate.wait(10):
                raise TimeoutError("the test never released the scan")
            return counting(skills, package_skills, project_dir)

        monkeypatch.setattr(prompts, "collect_skills_blocking", _gated)
        folders = []
        for i in range(8):
            folder = tmp_path / f"workspace-member-bot-{i}"
            folder.mkdir()
            folders.append(folder)
        burst = asyncio.ensure_future(
            asyncio.gather(*[prompts._assemble_skills_catalog(loader, f) for f in folders])
        )
        try:
            # Every reader in, under whatever key it took, before the scan may end.
            await async_wait_until(
                lambda: sum(prompts._catalog_waiters.values()) == len(folders),
                describe=lambda: f"waiters {prompts._catalog_waiters}",
            )
        finally:
            gate.set()
            await _drain(burst)
        results = await await_until(burst, what="the released catalog readers")

        assert stub_assembly["n"] == 1, (
            f"{len(folders)} Bot folders that add no skill ran {stub_assembly['n']} scans; "
            "each Bot's open pays a whole catalog build again"
        )
        assert asked == [None], f"the shared scan was asked for {asked}, not the projectless one"
        assert all(r is results[0] for r in results)

    @pytest.mark.asyncio
    async def test_a_project_with_its_own_skills_keeps_its_own_scan(
        self, stub_assembly, loader, tmp_path, agents_dir
    ):
        project = _project_with_skills(tmp_path, "repo")
        rows = await prompts._assemble_skills_catalog(loader, project)
        assert rows[0]["key"] == f"skill-for-{project}", "a project's own skills were left out"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "resource",
        ["skill://.kiro/skills/*/SKILL.md", "skill://{project}/notes/*/SKILL.md"],
        ids=["relative", "inside"],
    )
    async def test_a_mapping_anchored_in_the_project_keeps_its_own_scan(
        self, stub_assembly, loader, tmp_path, agents_dir, resource
    ):
        project = tmp_path / "repo"
        project.mkdir()
        spec = {"name": "mapper", "resources": [resource.format(project=project)]}
        (agents_dir / "mapper.json").write_text(json.dumps(spec))
        rows = await prompts._assemble_skills_catalog(loader, project)
        assert (
            rows[0]["key"] == f"skill-for-{project}"
        ), "an agent mapping that resolves inside the project was matched without it"


class TestTheProjectlessRowsAreTheProjectsOwn:
    """The rows the shared key serves equal the ones the project's own build gives."""

    @pytest.fixture
    def home(self, tmp_path, monkeypatch, agents_dir):
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.delenv("KIROCREW_HOME", raising=False)
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        crew = tmp_path / ".kiro" / "crew" / "skills"
        _write_skill(crew, "crew-one")
        _write_skill(crew / "group", "crew-two")
        _write_skill(tmp_path / ".kiro" / "skills", "user-one")
        _write_skill(tmp_path / "elsewhere", "linked")
        make_dir_link(tmp_path / ".kiro" / "skills" / "linked", tmp_path / "elsewhere" / "linked")
        mappings = {
            "home-mapper": ["skill://~/.kiro/skills/user-one/SKILL.md"],
            "abs-mapper": [f"skill://{tmp_path}/elsewhere/*/SKILL.md"],
            "crew-mapper": ["skill://~/.kiro/crew/skills/**/SKILL.md"],
        }
        for name, resources in mappings.items():
            (agents_dir / f"{name}.json").write_text(
                json.dumps({"name": name, "resources": resources})
            )
        return tmp_path

    @_SHARING_PLATFORM
    def test_a_bot_folder_lists_exactly_the_projectless_rows(self, home):
        from kiro_crew.dashboard.handlers._shared import (
            collect_skills_blocking,
            project_adds_no_skills,
        )
        from kiro_crew.skills import SkillsLoader

        bot_folder = home / ".kiro" / "crew" / "workspace-member-bot"
        # What a Bot's folder holds besides skills: an agent of its own and skill-shaped
        # files outside .kiro/skills. The build reads none of them, so a build that
        # starts to read one changes these rows and fails here.
        (bot_folder / ".kiro" / "agents").mkdir(parents=True)
        (bot_folder / ".kiro" / "agents" / "bot-agent.json").write_text(
            json.dumps(
                {"name": "bot-agent", "resources": ["skill://~/.kiro/skills/user-one/SKILL.md"]}
            )
        )
        _write_skill(bot_folder / "notes", "loose")
        _write_skill(bot_folder / ".kiro" / "steering", "steered")
        loader = SkillsLoader(install_builtins=False)

        assert project_adds_no_skills(bot_folder)
        rows = collect_skills_blocking(loader, [], bot_folder)
        assert rows == collect_skills_blocking(loader, [], None)
        assert {"crew-one", "user-one", "linked"} <= {row["name"] for row in rows}
        credited = {row["name"]: row["loaded_by_agents"] for row in rows}
        assert credited["user-one"] == ["home-mapper"], credited

    @_SHARING_PLATFORM
    def test_a_folder_the_build_reads_is_not_shared(self, home, agents_dir):
        from kiro_crew.dashboard.handlers._shared import project_adds_no_skills

        repo = _project_with_skills(home, "repo")
        assert not project_adds_no_skills(repo), "a project's own skills folder was ignored"
        spelled = Path("~") / "repo"
        assert not project_adds_no_skills(spelled), "a path the build expands was read as spelled"
        plain = home / "plain"
        plain.mkdir()
        assert project_adds_no_skills(plain)
        linked = home / "linked"
        linked.mkdir()
        make_dir_link(linked / ".kiro", home / "elsewhere")
        assert not project_adds_no_skills(linked), "a linked .kiro was looked through"
        (agents_dir / "sibling.json").write_text(
            json.dumps({"name": "sibling", "resources": [f"skill://{home}/plain-two/*/SKILL.md"]})
        )
        assert project_adds_no_skills(plain), "a mapping into a sibling folder was read as inside"
        (agents_dir / "relative.json").write_text(
            json.dumps({"name": "relative", "resources": ["skill://.kiro/skills/*/SKILL.md"]})
        )
        assert not project_adds_no_skills(plain), "a workspace-relative mapping was ignored"

    def test_an_unsupported_platform_never_touches_the_project(self, monkeypatch, tmp_path):
        from kiro_crew.dashboard.handlers._shared import project_adds_no_skills

        project = tmp_path / "network-project"
        touched: list[str] = []

        class RecordedProject:
            # Stands in for the project path and records each time the check spells
            # it, joins under it or calls a Path method on it. A filesystem call needs
            # one of those, on every platform, and no os function is patched.
            def __fspath__(self) -> str:
                touched.append("fspath")
                return os.fspath(project)

            def __str__(self) -> str:
                touched.append("str")
                return str(project)

            def __truediv__(self, name):
                touched.append(f"/ {name}")
                return project / name

            def __getattr__(self, name):
                touched.append(name)
                return getattr(project, name)

        monkeypatch.setattr(skill_trust, "project_skill_traversal_supported", lambda: False)

        assert not project_adds_no_skills(RecordedProject())
        assert touched == [], f"the check used the project path: {touched}"


@pytest.mark.asyncio
async def test_the_first_skill_list_read_builds_its_pools_off_the_event_loop(
    stub_assembly, loader, monkeypatch, tmp_path
):
    from kiro_crew import skill_list_pool

    event_loop_thread = threading.get_ident()
    built_on: list[tuple[int, str]] = []
    real_pool = skill_list_pool.EnqueueOnlyThreadPoolExecutor

    def recording_pool(*args, **kwargs):
        built_on.append((threading.get_ident(), threading.current_thread().name))
        return real_pool(*args, **kwargs)

    monkeypatch.setattr(skill_list_pool, "_pool", None)
    monkeypatch.setattr(skill_list_pool, "_key_pool", None)
    monkeypatch.setattr(skill_list_pool, "EnqueueOnlyThreadPoolExecutor", recording_pool)
    try:
        await prompts._assemble_skills_catalog(loader, tmp_path / "workspace-member-bot")
    finally:
        for pool in (skill_list_pool._pool, skill_list_pool._key_pool):
            if pool is not None:
                pool.shutdown(wait=True, cancel_futures=True)

    assert len(built_on) == 2, f"pools built: {len(built_on)} (the build's and the key check's)"
    assert all(thread_id != event_loop_thread for thread_id, _ in built_on)
    assert all(
        not name.startswith("mc-subproc") for _, name in built_on
    ), f"pools built on subprocess teardown workers: {built_on}"


@pytest.mark.asyncio
async def test_a_reader_during_a_cold_pool_build_takes_no_worker_of_its_own(monkeypatch):
    """Bots opened at once on a cold gateway: one default-executor job builds the pool, and
    the readers that come during it wait on the loop."""
    from concurrent.futures import ThreadPoolExecutor

    from kiro_crew import skill_list_pool

    jobs: list[object] = []

    class CountingExecutor(ThreadPoolExecutor):
        def submit(self, fn, /, *args, **kwargs):
            jobs.append(fn)
            return super().submit(fn, *args, **kwargs)

    released = threading.Event()
    real_build = skill_list_pool.skill_key_executor

    def held_build():
        if not released.wait(default_timeout()):
            raise TimeoutError("the test never released the pool build")
        return real_build()

    asyncio.get_running_loop().set_default_executor(CountingExecutor(max_workers=2))
    monkeypatch.setattr(skill_list_pool, "_key_pool", None)
    monkeypatch.setattr(skill_list_pool, "skill_key_executor", held_build)
    second_in = asyncio.Event()

    async def second_reader():
        second_in.set()
        return await skill_list_pool.skill_key_pool_off_loop()

    first = asyncio.ensure_future(skill_list_pool.skill_key_pool_off_loop())
    second = None
    try:
        await async_wait_until(lambda: len(jobs) == 1, describe=lambda: f"jobs: {len(jobs)}")
        second = asyncio.ensure_future(second_reader())
        # Set at the second reader's first step, which runs to its first wait: a reader
        # that would take a worker has submitted its job by the time this returns.
        await await_until(second_in, what="the second reader's first step")
        jobs_during_build = len(jobs)
    finally:
        released.set()
    readers = asyncio.gather(*(r for r in (first, second) if r is not None))
    pools = await await_until(readers, what="the readers of the released build")
    pools[0].shutdown(wait=True, cancel_futures=True)

    assert jobs_during_build == 1, (
        f"a reader that came during the pool build took a worker of its own: "
        f"{jobs_during_build} default-executor jobs for one build"
    )
    assert pools[0] is pools[1]


class TestCrossAgentIsolationEndToEnd:
    """Two agents in ONE process must each get their own listing, either order.

    This is the shape a coarsened cache key produces: one caller sees too few
    skills and another too many, decided by which asked first — an
    order-dependent pair that reads like flakiness. Driving both agents through
    the real endpoint in one process pins it directly, so a join that ever shared
    the FILTERED result fails whichever agent asked second.

    ``?agent=`` is applied downstream as a comprehension over the assembled rows,
    so it correctly does NOT belong in the key — this test is what keeps that true
    rather than merely currently-true.
    """

    @pytest.fixture
    def home(self, tmp_path, monkeypatch):
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.delenv("KIROCREW_HOME", raising=False)
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        # agent_skill_globs resolves its agents dir from a module constant
        # computed at import time off the REAL home, so $HOME alone would leave
        # it reading the operator's own ~/.kiro/agents and skipping the filter.
        monkeypatch.setattr(
            "kiro_crew.agent_discovery._KIRO_AGENTS_DIR", tmp_path / ".kiro" / "agents"
        )
        return tmp_path

    @staticmethod
    def _state() -> MagicMock:
        from kiro_crew.skills import SkillsLoader

        # A real loader, not a bare MagicMock: _get_skills treats any attribute
        # as "already built", and a mock would be serialized into the response.
        state = MagicMock(_slots={}, context_builder=None)
        state._standalone_skills = SkillsLoader(install_builtins=False)
        return state

    @pytest.mark.asyncio
    @pytest.mark.parametrize("order", [("custom", "plain"), ("plain", "custom")])
    async def test_each_agent_gets_its_own_listing(self, home, order):
        _write_skill(home / ".kiro" / "skills", "alpha")
        _write_skill(home / ".kiro" / "skills", "beta")
        agents_dir = home / ".kiro" / "agents"
        agents_dir.mkdir(parents=True)
        # `custom` maps one skill explicitly -> filtered envelope, {alpha}.
        agents_dir.joinpath("custom.json").write_text(
            json.dumps({"name": "custom", "resources": ["skill://~/.kiro/skills/alpha/SKILL.md"]})
        )
        # `plain` maps none -> legacy bare array, the whole catalog.
        agents_dir.joinpath("plain.json").write_text(json.dumps({"name": "plain"}))

        expected = {"custom": ({"alpha"}, True), "plain": ({"alpha", "beta"}, False)}
        async with TestClient(TestServer(_make_app(self._state()))) as client:
            for position, agent in enumerate(order, start=1):
                resp = await client.get("/api/skills", params={"agent": agent})
                assert resp.status == 200
                payload = await resp.json()
                want_names, want_envelope = expected[agent]
                assert isinstance(
                    payload, dict if want_envelope else list
                ), f"{agent} got the wrong response shape when asked {position} of {len(order)}"
                rows = payload["skills"] if want_envelope else payload
                assert {
                    s["name"] for s in rows
                } == want_names, f"{agent} was served another agent's listing (order {order})"
