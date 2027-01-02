"""What a kept answer of ``GET /api/agents/catalog`` notices: every change a build would show.

The measure is a gateway that keeps nothing. After each change the running gateway must
answer what one that has forgotten everything answers, for the picker with no chat, for a
chat in a project and for a reader that sees masked values. Where nothing changed it must
answer from the kept bytes.
"""

from __future__ import annotations

import dataclasses
import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from conftest_resets_prepared_view import forget_prepared_answers
from skills_home_helpers import age, edition_hiding, read_agents_from, unreadable

from kiro_crew import (
    agent_discovery,
    agent_state,
    crew_mode,
    member_goals,
    member_notes,
    member_records,
    members,
)
from kiro_crew.config import paths
from kiro_crew.config.loader import KiroCrewConfig, _invalidate_config_cache, config_path
from kiro_crew.config.sections import KiroCrewAgentConfig
from kiro_crew.dashboard import read_facts
from kiro_crew.dashboard.handlers import agent_catalog
from kiro_crew.platform import build_default_context, set_context

_OWNER = "catalog-owner"
#: Who asks: the owner, and a reader of the same rows with every value masked.
_READERS = (_OWNER, "somebody-else")
#: The chats, by what they name: none, one in the project, a crewmate's own.
_CHATS = ("", "chat", "plain")
_Answers = dict[tuple[str, str], tuple[int, bytes]]


def _spec(folder: Path, stem: str, **fields: object) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    spec = {"name": stem, "description": f"runs {stem}", "tools": ["fs_read"], **fields}
    (folder / f"{stem}.json").write_text(json.dumps(spec), encoding="utf-8")


def _markdown_spec(folder: Path, stem: str, description: str) -> None:
    text = f"---\nname: {stem}\ndescription: {description}\n---\n\nYou are {stem}.\n"
    (folder / f"{stem}.md").write_text(text, encoding="utf-8")


@dataclasses.dataclass
class _Home:
    """One home with agents from every source and three crewmates."""

    agents: Path
    project: Path
    data: Path

    @property
    def project_agents(self) -> Path:
        return self.project / ".kiro" / "agents"


@pytest.fixture
def at(tmp_path, monkeypatch) -> _Home:
    home = tmp_path / "home"
    data = home / ".kiro" / "crew"
    data.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("KIROCREW_HOME", str(data))
    monkeypatch.setattr("pathlib.Path.home", lambda: home)
    monkeypatch.setattr(agent_state, "config_dir", lambda: data)
    monkeypatch.setattr(read_facts, "SETTLE_NS", 0)
    made = _Home(home / ".kiro" / "agents", tmp_path / "project", data)
    _spec(made.agents, "reviewer")
    _spec(made.agents, "file-name", name="declared-name")
    _spec(made.agents, "writer", model="auto")
    _spec(made.agents, "私有", description="名前")
    _markdown_spec(made.agents, "prose", "a markdown agent")
    (made.agents / "broken.json").write_text("{not json", encoding="utf-8")
    _spec(made.project_agents, "local")
    _spec(made.project_agents, "writer", description="the project's own")
    read_agents_from(monkeypatch, made.agents)
    monkeypatch.setattr(paths, "_mate_agents_dir_override", lambda: home / "mates" / "agents")
    config = KiroCrewConfig()
    config.agents = {
        "shared": KiroCrewAgentConfig(kiro_agent="reviewer", description="on the shared store"),
        "by-file": KiroCrewAgentConfig(kiro_agent="file-name", memory_store="own"),
        "prose-runner": KiroCrewAgentConfig(kiro_agent="prose", memory_store="own"),
    }
    config.default_agent = "shared"
    config.save()
    # A home's first load may write its one-time changes back, and its first look for a
    # record makes the records folder.
    KiroCrewConfig.load()
    member_records.records_dir("member-rules")
    _invalidate_config_cache()
    for folder in (made.agents, made.project, data):
        age(folder)
    _forget_everything()
    return made


@pytest.fixture
def builds(monkeypatch) -> list[bool]:
    """Whether the values were masked, for every build of the rows."""
    made: list[bool] = []
    real = agent_catalog._read_choices

    def counted(scope, owner, redact, facts):
        made.append(redact)
        return real(scope, owner, redact, facts)

    monkeypatch.setattr(agent_catalog, "_read_choices", counted)
    return made


def _forget_everything() -> None:
    forget_prepared_answers()
    agent_discovery.clear_list_agents_cache()
    _invalidate_config_cache()


class _Gateway:
    """The catalog route of one process."""

    def __init__(self, at: _Home) -> None:
        self.reader = {"user": _OWNER, "app": ""}
        self.state: Any = SimpleNamespace(
            owner_id=_OWNER,
            _slots={
                "chat": SimpleNamespace(
                    project=str(at.project), _app="app-A", agent="local", agent_kind="template"
                ),
                "plain": SimpleNamespace(project="", _app="", agent="shared", agent_kind="member"),
            },
        )

        @web.middleware
        async def identity(request, handler):
            request["user"] = request.headers.get("X-Reader", self.reader["user"])
            request["app"] = self.reader["app"]
            return await handler(request)

        self.app = web.Application(middlewares=[identity])
        self.app["state"] = self.state
        self.app.router.add_get("/api/agents/catalog", agent_catalog.api_agent_catalog)

    async def __aenter__(self) -> _Gateway:
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.client.close()

    async def ask(
        self, chat: str = "", reader: str = _OWNER, tag: str = ""
    ) -> tuple[int, bytes, str]:
        headers = {"X-Reader": reader}
        if chat:
            headers["X-Session-Key"] = chat
        if tag:
            headers["If-None-Match"] = tag
        response = await self.client.get("/api/agents/catalog", headers=headers)
        return response.status, await response.read(), response.headers.get("ETag", "")

    async def answers(self) -> _Answers:
        return {(chat, who): (await self.ask(chat, who))[:2] for chat in _CHATS for who in _READERS}


async def _fresh_answers(at: _Home) -> _Answers:
    """What a gateway with nothing kept anywhere answers now."""
    _forget_everything()
    async with _Gateway(at) as gateway:
        return await gateway.answers()


def _rows(answer: tuple[int, bytes], kind: str) -> dict[str, dict[str, Any]]:
    rows = json.loads(answer[1])["agents"]
    return {row["name"]: row for row in rows if row["selection_kind"] == kind}


@pytest.mark.asyncio
async def test_an_unchanged_home_is_answered_from_the_kept_bytes(at, builds):
    async with _Gateway(at) as gateway:
        first = await gateway.answers()
        assert {status for status, _body in first.values()} == {200}
        assert sorted(builds) == [False, False, True, True], "one build a project and reader"
        assert await gateway.answers() == first
        assert len(builds) == 4
        *answer, tag = await gateway.ask("chat")
        assert tuple(answer) == first[("chat", _OWNER)]
        assert await gateway.ask("chat", tag=tag) == (304, b"", tag)
    assert await _fresh_answers(at) == first, "a kept answer differs from a built one"


def _edit_with_the_same_size(at: _Home) -> None:
    before = (at.agents / "reviewer.json").stat().st_size
    _spec(at.agents, "reviewer", description="RUNS reviewer")
    assert (at.agents / "reviewer.json").stat().st_size == before


def _rename_an_agent(at: _Home) -> None:
    (at.agents / "writer.json").rename(at.agents / "editor.json")  # rename-ok: the test swap


def _edit_a_markdown_agent(at: _Home) -> None:
    _markdown_spec(at.agents, "prose", "A MARKDOWN AGENT")


def _repair_an_agent(at: _Home) -> None:
    _spec(at.agents, "broken")


def _create_a_project_agent(at: _Home) -> None:
    _spec(at.project_agents, "second")


def _delete_the_project_agents(at: _Home) -> None:
    at.project_agents.rename(at.project / "put-away")  # rename-ok: the test swap


def _make_a_private_copy(at: _Home) -> None:
    """The sidecar as the CLI writes it."""
    sidecar = at.data / "agent_model_state.json"
    sidecar.write_text(
        json.dumps({"writer": {"forked_from": "reviewer", "private_to": "shared"}}),
        encoding="utf-8",
    )
    sidecar.chmod(0o600)


def _edit_the_config(at: _Home) -> None:
    config = json.loads(config_path().read_text(encoding="utf-8"))
    config["agents"]["shared"]["description"] = "edited by hand"
    config_path().write_text(json.dumps(config), encoding="utf-8")


def _write_permanent_rules(at: _Home) -> None:
    folder = member_records.records_dir("member-rules")
    folder.mkdir(parents=True, exist_ok=True)
    slug = members.member_slug("shared", KiroCrewConfig.load())
    (folder / f"{slug}.json").write_text(
        json.dumps({"member": "shared", "slug": slug, "rules": "Only read."}), encoding="utf-8"
    )


def _write_a_goal(at: _Home) -> None:
    slug = members.member_slug("shared", KiroCrewConfig.load())
    path = member_goals.member_goals_path(slug)
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {"member": "shared", "slug": slug, "goals": [{"id": "g0000000a", "text": "Ship"}]}
    path.write_text(json.dumps(record), encoding="utf-8")


def _write_a_briefing(at: _Home) -> None:
    slug = members.member_slug("shared", KiroCrewConfig.load())
    member_notes.write_member_notes(slug, "Working the queue.")


_CHANGES: list[Any] = [
    _edit_with_the_same_size,
    _rename_an_agent,
    _edit_a_markdown_agent,
    _repair_an_agent,
    _create_a_project_agent,
    _delete_the_project_agents,
    _make_a_private_copy,
    _edit_the_config,
    _write_permanent_rules,
    _write_a_goal,
    pytest.param(
        _write_a_briefing,
        marks=pytest.mark.skipif(
            not members.member_briefing_supported(), reason="briefing reads need O_NOFOLLOW"
        ),
    ),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("change", _CHANGES)
async def test_a_change_from_outside_is_in_the_next_answer(at, change):
    async with _Gateway(at) as gateway:
        before = await gateway.answers()
        change(at)
        after = await gateway.answers()
    assert after != before, "the change shows in no answer, so this case proves nothing"
    assert after == await _fresh_answers(at)


@pytest.mark.skipif(
    os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0), reason="POSIX modes"
)
@pytest.mark.asyncio
@pytest.mark.parametrize("closed", ["agents", "sidecar"])
async def test_a_permission_that_is_taken_away_and_given_back_is_seen(at, closed):
    """A closed sidecar fails the whole catalog: it may hold what makes a template private."""
    path = at.agents
    if closed == "sidecar":
        _make_a_private_copy(at)
        path = at.data / "agent_model_state.json"
    mode = path.stat().st_mode
    async with _Gateway(at) as gateway:
        before = await gateway.answers()
        path.chmod(0)
        try:
            shut = await gateway.answers()
            assert shut == await _fresh_answers(at)
        finally:
            path.chmod(mode)
        assert shut != before
        assert await gateway.answers() == before


@pytest.mark.skipif(
    not members.member_briefing_supported(), reason="briefing reads need O_NOFOLLOW"
)
@pytest.mark.asyncio
async def test_a_briefing_that_could_not_be_read_for_a_moment_is_in_the_next_answer(
    at, builds, monkeypatch
):
    """Its reader answers "no briefing" then, and its stamp does not move when that ends."""
    _write_a_briefing(at)
    slug = members.member_slug("shared", KiroCrewConfig.load())
    briefing = at.data / members.MEMBERS_DIR_NAME / slug / members.BRIEFING_FILE_NAME
    age(briefing.parent)
    async with _Gateway(at) as gateway:
        with unreadable(monkeypatch, briefing) as refused:
            held = await gateway.answers()
            assert refused
            made = len(builds)
            assert await gateway.answers() == held
            assert len(builds) == made, "while it stays unreadable the answer stands"
        after = await gateway.answers()
        assert _rows(held[("", _OWNER)], "member")["shared"]["own_setup"] is False
        assert _rows(after[("", _OWNER)], "member")["shared"]["own_setup"] is True
        assert after == await _fresh_answers(at)


@pytest.mark.asyncio
async def test_what_this_process_knows_in_memory_is_read_for_each_answer(at, monkeypatch):
    """The harness a chat runs, and the conductor that stands in for an unusable one."""
    async with _Gateway(at) as gateway:
        before = await gateway.answers()
        monkeypatch.setattr(
            agent_catalog, "session_backend_pick", lambda key: "kas" if key == "plain" else None
        )
        assert json.loads((await gateway.ask("plain"))[1])["session_backend"] == "kas"
        assert (await gateway.ask(""))[:2] == before[("", _OWNER)]
        configured = crew_mode.configured_crew_mode_agent(KiroCrewConfig.load())
        monkeypatch.setattr(crew_mode, "_unusable", {configured: "stand-in"})
        assert json.loads((await gateway.ask())[1])["crew_mode_agent"] == "stand-in"
        assert await gateway.answers() == await _fresh_answers(at)


@pytest.mark.asyncio
async def test_a_check_does_not_put_an_old_conductor_back(at, monkeypatch):
    """``crew_mode`` remembers the config it is given last; a check of an old answer gives none."""
    async with _Gateway(at) as gateway:
        await gateway.ask()
        newer = KiroCrewConfig.load()
        newer.agent.crew_mode_agent = "newer"
        crew_mode.remember(newer)
        monkeypatch.setattr(crew_mode, "_live_cfg", lambda: None)
        await gateway.ask()
        assert crew_mode.crew_mode_agent() == "newer"


@pytest.mark.asyncio
async def test_the_editions_policy_is_asked_for_each_answer(at):
    """It is the edition's own memory: no file and no count of this process shows a change."""
    policy: dict[str, Any] = {"note": "first"}
    context = build_default_context(KiroCrewConfig.load())

    class _Providers(type(context.providers)):  # type: ignore[misc]
        def agent_runtime_policy(self, name: str) -> dict[str, Any] | None:
            return policy if name == "declared-name" else None

    set_context(dataclasses.replace(context, providers=_Providers()))
    try:
        async with _Gateway(at) as gateway:
            first = await gateway.ask()
            assert _rows(first[:2], "member")["by-file"]["runtime_policy"] == {"note": "first"}
            assert (
                "runtime_policy"
                not in _rows((await gateway.ask("", _READERS[1]))[:2], "member")["by-file"]
            )
            policy["note"] = "second"
            second = await gateway.ask()
            assert _rows(second[:2], "member")["by-file"]["runtime_policy"] == {"note": "second"}
    finally:
        set_context(context)


@pytest.mark.asyncio
async def test_values_masked_while_the_edition_s_rules_failed_are_masked_again(at, monkeypatch):
    failing = edition_hiding(monkeypatch, "the shared store")
    async with _Gateway(at) as gateway:
        assert b"on the shared store" in (await gateway.ask(reader="somebody-else"))[1]
        failing.clear()
        assert b"on the shared store" not in (await gateway.ask(reader="somebody-else"))[1]


@pytest.mark.asyncio
async def test_an_agent_removed_by_hand_resets_the_default_at_the_next_fetch(at):
    """Each fetch looks for a removed agent, also one that would have got the kept answer."""
    (at.agents / "broken.json").unlink()  # a file nobody can read may be the one removed
    config = KiroCrewConfig.load()
    config.agents["default"] = KiroCrewAgentConfig(kiro_agent="kirocrew")
    config.agent.default_agent = "reviewer"
    config.save()
    async with _Gateway(at) as gateway:
        await gateway.ask()
        assert json.loads((await gateway.ask())[1])["default_agent"] == "reviewer"
        assert KiroCrewConfig.load().default_agent == "shared"
        (at.agents / "reviewer.json").unlink()
        assert json.loads((await gateway.ask())[1])["default_agent"] == "kirocrew"
        assert KiroCrewConfig.load().default_agent == "default"
        assert await gateway.answers() == await _fresh_answers(at)


@pytest.mark.asyncio
async def test_a_kept_answer_is_never_the_reason_a_caller_gets_one(at):
    """Two apps and one chat: the chat's own app reads its catalog, before and after it is
    kept, another app is refused both times, and no app is given the owner's values."""
    async with _Gateway(at) as gateway:
        answers = []
        for app in ("app-B", "app-A", "app-B", "app-A"):
            gateway.reader["app"] = app
            status, body, _tag = await gateway.ask("chat", "")
            answers.append((status, b'"local"' in body, b"session_source" in body))
        assert answers == [(404, False, False), (200, True, False)] * 2
        gateway.reader["app"] = ""
        owners = await gateway.ask("chat")
        assert b"session_source" in owners[1]
        masked = await gateway.ask("chat", _READERS[1])
        assert masked[0] == 200 and b"session_source" not in masked[1]
