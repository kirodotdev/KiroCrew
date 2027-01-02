"""What a kept answer of ``GET /api/skills`` notices: every change a fresh build would show.

The measure is a gateway that keeps nothing. After each change the running gateway must
answer what one opened after the change answers, for the bare list, for every agent and for
a chat's project. Where nothing changed it must answer from the kept bytes.
"""

from __future__ import annotations

import asyncio
import os
import time
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from conftest_resets_prepared_view import forget_prepared_answers
from skill_browser_helpers import _make_app
from skills_home_helpers import (
    SkillsHome,
    fill_home,
    read_agents_from,
    skill_text,
    unreadable,
    write_agent,
    write_skill,
)

from kiro_crew import agent_discovery, skill_listing_version, skill_trust, skills
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard import read_facts
from kiro_crew.dashboard.handlers import prompts
from kiro_crew.skill_runtime import shared_walk
from kiro_crew.testing.links import make_dir_link
from kiro_crew.testing.wait import async_wait_until

_AGENTS = ("all-user", "one", "relative", "by-link", "unmapped", "written", "local", "nobody")
#: Every list the page asks for: chat ("" has no project), agent.
_LISTS = [("", None), ("chat", None)] + [(chat, a) for chat in ("", "chat") for a in _AGENTS]
#: The status and the body of each.
_Lists = dict[tuple[str, str | None], tuple[int, bytes]]
#: Windows lists no project skill, so nothing below one can show there.
_WITH_PROJECT_SKILLS = pytest.mark.skipif(
    not skill_trust.project_skill_traversal_supported(),
    reason="project skills need the no-follow project walk",
)


@pytest.fixture
def at(tmp_path, monkeypatch) -> SkillsHome:
    """The seeded home, as settled as an installed one."""
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("KIROCREW_HOME", raising=False)
    monkeypatch.setattr("pathlib.Path.home", lambda: home)
    monkeypatch.setattr(read_facts, "SETTLE_NS", 0)
    filled = fill_home(home, tmp_path / "project", tmp_path / "outside")
    read_agents_from(monkeypatch, filled.agents)
    return filled


@pytest.fixture
def builds(monkeypatch) -> list[object]:
    """The project of every whole build of the rows."""
    made: list[object] = []
    real = prompts.collect_skills_blocking

    def counted(loader, package_skills, project_dir):
        made.append(project_dir)
        return real(loader, package_skills, project_dir)

    monkeypatch.setattr(prompts, "collect_skills_blocking", counted)
    return made


class _Gateway:
    """The skills route of one process, with a chat open in the project."""

    def __init__(self, at: SkillsHome) -> None:
        self.loader = skills.SkillsLoader(install_builtins=False)
        self.state: Any = SimpleNamespace(
            _slots={"chat": SimpleNamespace(project=str(at.project), _app="")},
            context_builder=None,
            _standalone_skills=self.loader,
        )
        self.app = _make_app(self.state)

    async def __aenter__(self) -> _Gateway:
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.client.close()
        self.loader.close()

    async def ask(
        self, chat: str = "", agent: str | None = None, tag: str = ""
    ) -> tuple[int, bytes, str]:
        headers = {}
        if chat:
            headers["X-Session-Key"] = chat
        if tag:
            headers["If-None-Match"] = tag
        response = await self.client.get(
            "/api/skills", params={"agent": agent} if agent else {}, headers=headers
        )
        return response.status, await response.read(), response.headers.get("ETag", "")

    async def lists(self) -> _Lists:
        return {(chat, agent): (await self.ask(chat, agent))[:2] for chat, agent in _LISTS}

    async def walk_again(self) -> None:
        """What the loader does on its own once its list is due: one read queues the walk."""
        with self.loader._catalog_lock:
            _due, rows = self.loader._iter_cache[""]
            self.loader._iter_cache[""] = (time.monotonic() - 1.0, rows)
        walk = shared_walk._SHARED_WALKS.get(self.loader._catalog_scope_id(""))
        if walk is not None:
            await async_wait_until(walk.done.is_set, describe=lambda: "a walk has not ended")
            walk.started -= skills._ITER_CACHE_TTL_SECS + 1.0
        served = self.loader._iter_cache[""][1]
        await self.ask()
        await async_wait_until(
            lambda: self.loader._iter_cache.get("", (0, served))[1] is not served,
            describe=lambda: "the walk that the read queued has not published its list",
        )


async def _fresh_lists(at: SkillsHome) -> _Lists:
    """What a gateway with nothing kept anywhere answers now."""
    forget_prepared_answers()
    agent_discovery.clear_list_agents_cache()
    with shared_walk._LOCK:
        shared_walk._SHARED_WALKS.clear()
    async with _Gateway(at) as gateway:
        return await gateway.lists()


@pytest.mark.asyncio
async def test_an_unchanged_home_is_answered_from_the_kept_bytes(at, builds):
    async with _Gateway(at) as gateway:
        first = await gateway.lists()
        assert {status for status, _body in first.values()} == {200}
        assert len(builds) == 2, "one build without the project, one with it"
        assert await gateway.lists() == first
        assert len(builds) == 2
        *answer, tag = await gateway.ask()
        assert tuple(answer) == first[("", None)]
        assert await gateway.ask(tag=tag) == (304, b"", tag)
    assert await _fresh_lists(at) == first, "a kept list differs from a built one"


@pytest.mark.asyncio
async def test_a_list_over_the_limit_is_sent_and_not_kept(at, builds, monkeypatch):
    """However few rows it has: each one names every agent that loads it."""
    for n in range(200):
        write_agent(at.agents, f"{n:064d}", "skill://~/.kiro/crew/skills/**/SKILL.md")
    monkeypatch.setattr(prompts._catalog_rows, "_max_bytes", 500_000)
    monkeypatch.setattr(prompts._catalog_bodies, "_max_bytes", 0)
    async with _Gateway(at) as gateway:
        sent = await gateway.ask()
        assert await gateway.ask() == sent
    assert len(builds) == 2


def _edit_with_the_same_size(at: SkillsHome) -> None:
    path = at.user / "beta" / "SKILL.md"
    before = path.stat().st_size
    path.write_text(skill_text("beta", "SECOND"), encoding="utf-8")
    assert path.stat().st_size == before


def _edit_what_two_links_lead_to(at: SkillsHome) -> None:
    write_skill(at.outside, "shared", "edited")


def _rename_a_user_skill(at: SkillsHome) -> None:
    (at.user / "beta").rename(at.user / "renamed")  # rename-ok: the test swap


def _give_a_dangling_link_its_target(at: SkillsHome) -> None:
    write_skill(at.outside, "later", "appeared")


def _point_a_link_elsewhere(at: SkillsHome) -> None:
    write_skill(at.outside, "another", "behind the same name")
    (at.user / "twin").unlink()
    make_dir_link(at.user / "twin", at.outside / "another")


def _map_an_agent_to_other_skills(at: SkillsHome) -> None:
    write_agent(at.agents, "one", "skill://~/.kiro/crew/skills/*/SKILL.md")


def _add_an_agent(at: SkillsHome) -> None:
    write_agent(at.agents, "nobody", "skill://~/.kiro/skills/beta/SKILL.md")


def _create_a_project_skill(at: SkillsHome) -> None:
    write_skill(at.project_skills, "epsilon", "in the project")


def _edit_a_project_skill(at: SkillsHome) -> None:
    write_skill(at.project_skills, "gamma", "THIRD")


def _shadow_an_agent_in_the_project(at: SkillsHome) -> None:
    write_agent(at.project_agents, "one", "skill://.kiro/skills/gamma/SKILL.md")


_CHANGES: list[Any] = [
    _edit_with_the_same_size,
    _edit_what_two_links_lead_to,
    _rename_a_user_skill,
    _give_a_dangling_link_its_target,
    _point_a_link_elsewhere,
    _map_an_agent_to_other_skills,
    _add_an_agent,
    pytest.param(_create_a_project_skill, marks=_WITH_PROJECT_SKILLS),
    pytest.param(_edit_a_project_skill, marks=_WITH_PROJECT_SKILLS),
    _shadow_an_agent_in_the_project,
]


@pytest.mark.asyncio
@pytest.mark.parametrize("change", _CHANGES)
async def test_a_change_from_outside_is_in_the_next_answer(at, change):
    async with _Gateway(at) as gateway:
        before = await gateway.lists()
        change(at)
        after = await gateway.lists()
    assert after != before, "the change shows in no list, so this case proves nothing"
    assert after == await _fresh_lists(at)


@pytest.mark.skipif(
    os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0), reason="POSIX modes"
)
@pytest.mark.asyncio
@pytest.mark.parametrize("closed", ["beta", "beta/SKILL.md"])
async def test_a_permission_that_is_taken_away_and_given_back_is_seen(at, closed):
    """Python up to 3.12 fails the whole list on a folder it may not look into, as a build
    always did; a list that failed is not kept."""
    path = at.user / closed
    mode = path.stat().st_mode
    async with _Gateway(at) as gateway:
        before = await gateway.lists()
        path.chmod(0)
        try:
            shut = await gateway.lists()
            assert shut == await _fresh_lists(at)
        finally:
            path.chmod(mode)
        assert shut != before
        assert await gateway.lists() == before


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "which", ["user/beta/SKILL.md", "user", "crew/alpha/SKILL.md"], ids=lambda which: which
)
async def test_what_could_not_be_read_for_a_moment_is_in_the_next_answer(at, which, monkeypatch):
    """Nothing about the file changes when it can be read again, so no stamp would say so."""
    scope, _, inside = which.partition("/")
    path = getattr(at, scope) / inside
    async with _Gateway(at) as gateway:
        with unreadable(monkeypatch, path) as refused:
            short = await gateway.lists()
        assert refused
        whole = await gateway.lists()
        assert {status for status, _body in short.values()} == {200}
        assert short != whole, "the list shows nothing of this file, so this case proves nothing"
        assert whole == await _fresh_lists(at)


@pytest.mark.asyncio
async def test_a_skill_folder_that_is_aside_for_a_moment_is_in_the_next_answer(at, monkeypatch):
    """An update puts it aside, and it can come back with every stamp it had."""
    folder, aside = at.crew / "alpha", at.crew / ".alpha.aside"
    real, moves = skill_listing_version.listed_rows, [folder, aside]

    def listed(*args):
        if not moves:
            return real(*args)
        moves.clear()
        folder.rename(aside)  # rename-ok: the test swap
        try:
            return real(*args)
        finally:
            aside.rename(folder)  # rename-ok: the test swap

    monkeypatch.setattr(skill_listing_version, "listed_rows", listed)
    async with _Gateway(at) as gateway:
        short = await gateway.lists()
        whole = await gateway.lists()
        assert whole == await _fresh_lists(at) != short


@pytest.mark.asyncio
async def test_a_crew_skill_that_cannot_be_read_for_good_is_left_out_of_a_list_that_is_kept(
    at, builds
):
    """Its bytes, or a link to nothing, decide that: reading it again would change nothing."""
    if os.name != "nt":  # a link to a file takes a right of its own there
        (at.crew / "not-text-link").mkdir()
        (at.crew / "not-text-link" / "SKILL.md").symlink_to(at.outside / "nothing.md")
    async with _Gateway(at) as gateway:
        first = await gateway.lists()
        assert b"not-text" not in first[("", None)][1]
        made = len(builds)
        assert await gateway.lists() == first
        assert len(builds) == made


def _edit_a_crew_skill(at: SkillsHome) -> None:
    write_skill(at.crew, "alpha", "FIRST")


def _create_a_crew_skill_by_hand(at: SkillsHome) -> None:
    write_skill(at.crew, "group/by-hand", "new")


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [_edit_a_crew_skill, _create_a_crew_skill_by_hand])
async def test_a_crew_skill_changed_by_hand_shows_with_the_loaders_next_walk(at, change):
    """The loader lists crew skills from a walk of its own, which is what finds the change."""
    async with _Gateway(at) as gateway:
        before = await gateway.lists()
        change(at)
        await gateway.walk_again()
        after = await gateway.lists()
    assert after != before
    assert after == await _fresh_lists(at)


def _create_in_process(at: SkillsHome, loader: skills.SkillsLoader) -> None:
    assert loader.create_skill("made-here", skill_text("made-here", "by the gateway"))


def _trust_the_project(at: SkillsHome, _loader: skills.SkillsLoader) -> None:
    skill_trust.grant_project_trust(at.project)


def _switch_project_skills_off(at: SkillsHome, _loader: skills.SkillsLoader) -> None:
    config = KiroCrewConfig.load()
    config.skills.project_skills_enabled = not config.skills.project_skills_enabled
    config.save()


_WRITES: list[Any] = [
    _create_in_process,
    pytest.param(_trust_the_project, marks=_WITH_PROJECT_SKILLS),
    pytest.param(_switch_project_skills_off, marks=_WITH_PROJECT_SKILLS),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("write", _WRITES)
async def test_a_write_in_this_process_is_in_the_next_answer(at, write):
    if write is _switch_project_skills_off:
        skill_trust.grant_project_trust(at.project)
    async with _Gateway(at) as gateway:
        before = await gateway.lists()
        await asyncio.to_thread(write, at, gateway.loader)
        after = await gateway.lists()
        assert after != before
        assert after == await _fresh_lists(at)


@pytest.mark.asyncio
async def test_a_delivery_moves_the_count_and_builds_no_rows(at, builds):
    """A count moves with every delivery of a day, and each page that asks sees it."""
    async with _Gateway(at) as gateway:
        before = await gateway.lists()
        made = len(builds)
        gateway.loader._usage.record("alpha")
        after = await gateway.lists()
        assert after != before
        assert len(builds) == made
        assert after == await _fresh_lists(at)


@pytest.mark.asyncio
async def test_a_kept_list_is_never_the_reason_a_caller_gets_one(at, monkeypatch):
    """Two apps, one chat each: the owner of a chat reads its project's list, before and
    after it is kept, and another app is refused the same way both times."""
    callers = {"mine": "app-A"}
    monkeypatch.setattr(prompts, "_sel", lambda: SimpleNamespace(log_api_access=lambda **_: None))
    async with _Gateway(at) as gateway:
        pass
    gateway.state._slots["chat"]._app = "app-A"

    @web.middleware
    async def as_app(request, handler):
        request["app"] = callers["mine"]
        return await handler(request)

    gateway.app = _make_app(gateway.state)
    gateway.app.middlewares.insert(0, as_app)
    async with gateway:
        answers = []
        for app in ("app-B", "app-A", "app-B", "app-A"):
            callers["mine"] = app
            status, body, _tag = await gateway.ask("chat")
            answers.append((status, b"gamma" in body))
        listed = skill_trust.project_skill_traversal_supported()
        assert answers == [(404, False), (200, listed)] * 2
