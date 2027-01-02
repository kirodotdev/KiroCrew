# SPDX-License-Identifier: Apache-2.0
"""A conductor whose own ``skill_search`` misses is told to ask about its worker.

A Bot's added skills go to its worker, so the Bot's own search does not find them.
A bare "no skills matched" made the Bot tell the user the skill does not exist.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from urllib.parse import parse_qsl, urlencode

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from kiro_crew import mcp_core
from kiro_crew.dashboard.handlers import prompts, worker_capabilities
from kiro_crew.execution_context import ExecutionContext, MemoryStoreRef
from kiro_crew.mate_capability_catalog import LOOKUP_QUERY_MAX
from kiro_crew.mate_worker import MATE_CONDUCTOR_AGENT, MATE_WORKER_AGENT
from kiro_crew.mcp_tools.skills import skill_search
from kiro_crew.skills import SkillsLoader

SESSION = "dashboard:bot-chat"


def _run_as(monkeypatch, template: str) -> None:
    """The chat's execution record says it runs *template* for the Bot ``pixel``."""
    record = ExecutionContext(
        "pixel", MemoryStoreRef("member-pixel", "pixel"), "template", template, "persistent"
    )
    monkeypatch.setattr(
        "kiro_crew.execution_context.read_session_execution", lambda key, **_: record
    )


@pytest.fixture
def search(tmp_path, monkeypatch):
    """``skill_search`` through the real gateway route, for a chat that maps one skill."""
    root = tmp_path / "skills"
    for name in ("mine", "added-to-worker"):
        (root / name).mkdir(parents=True)
        (root / name / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: {name}\n---\nBODY {name}\n", encoding="utf-8"
        )
    loader = SkillsLoader(root, install_builtins=False)
    monkeypatch.setattr(prompts, "_read_session_key", lambda request: SESSION)
    monkeypatch.setattr(prompts, "_deny_foreign_app_skill_slot", lambda *a, **k: None)
    monkeypatch.setattr(prompts, "_get_skills", lambda state: loader)
    monkeypatch.setattr(prompts, "requesting_slot_project", lambda *a: None)
    monkeypatch.setattr(prompts, "_named_slot", lambda *a: SimpleNamespace(agent="pixel"))
    monkeypatch.setattr(
        prompts, "session_skill_globs", lambda *a, **k: [str(root / "mine" / "SKILL.md")]
    )
    monkeypatch.setattr(mcp_core, "require_strict_session_key", lambda message: (SESSION, None))
    app = web.Application()
    provider = SimpleNamespace(member_dispatch_mounted=True)
    app["state"] = SimpleNamespace(
        sessions=SimpleNamespace(get_agent=lambda key: "", get_provider=lambda key: provider)
    )

    async def run(**args) -> str:
        loop = asyncio.get_running_loop()

        def route(params: dict) -> dict:
            request = make_mocked_request("GET", "/api/skills?" + urlencode(params), app=app)
            answer = asyncio.run_coroutine_threadsafe(prompts.api_skills(request), loop)
            return json.loads(answer.result(30).body)

        monkeypatch.setattr(
            mcp_core,
            "_get",
            lambda path, **k: route(dict(parse_qsl(path.split("?", 1)[1], keep_blank_values=True))),
        )
        monkeypatch.setattr(mcp_core, "_post", lambda path, body, **k: route(body))
        return await asyncio.to_thread(skill_search, "skill_search", args)

    run.provider = provider
    yield run
    loader.close()


@pytest.mark.asyncio
async def test_a_bot_that_finds_no_skill_is_told_to_ask_about_its_worker(search, monkeypatch):
    _run_as(monkeypatch, MATE_CONDUCTOR_AGENT)

    missed = await search(query="added-to-worker")
    refused = await search(action="read", key="added-to-worker")
    listed = await search(action="list")

    assert missed.startswith("No skills matched") and "worker_capabilities" in missed
    assert refused.startswith("Error: ") and "worker_capabilities" in refused
    assert "`mine`" in listed and "worker_capabilities" in listed


@pytest.mark.asyncio
async def test_the_note_asks_about_the_worker_that_will_be_dispatched(search, monkeypatch):
    """Without ``agent`` the lookup answers about the caller, and a search's own text can be
    longer than the lookup takes."""
    _run_as(monkeypatch, "kirocrew-conductor")
    long_query = "added-to-worker " * 20
    assert len(long_query) > LOOKUP_QUERY_MAX

    note = (await search(query=long_query)).split("call worker_capabilities", 1)[1]

    assert "the same agent and backend you will give session_create" in note
    assert "the skill's name as the query" in note
    assert "added-to-worker" not in note


@pytest.mark.asyncio
@pytest.mark.parametrize("mounted", [False, None])
async def test_a_bot_without_session_control_is_not_sent_to_it(search, monkeypatch, mounted):
    _run_as(monkeypatch, MATE_CONDUCTOR_AGENT)
    search.provider.member_dispatch_mounted = mounted

    for args in (
        {"query": "added-to-worker"},
        {"action": "read", "key": "added-to-worker"},
        {"action": "list"},
    ):
        assert "worker_capabilities" not in await search(**args)


@pytest.mark.asyncio
async def test_a_bot_that_finds_its_skill_gets_no_worker_note(search, monkeypatch):
    _run_as(monkeypatch, MATE_CONDUCTOR_AGENT)

    assert "worker_capabilities" not in await search(query="mine")
    assert "worker_capabilities" not in await search(action="read", key="mine")


@pytest.mark.asyncio
async def test_a_worker_is_not_sent_to_a_tool_it_does_not_have(search, monkeypatch):
    _run_as(monkeypatch, MATE_WORKER_AGENT)

    for args in (
        {"query": "added-to-worker"},
        {"action": "read", "key": "added-to-worker"},
        {"action": "list"},
    ):
        assert "worker_capabilities" not in await search(**args)


@pytest.mark.parametrize(
    ("agent", "expected"),
    [
        ("kirocrew-conductor", True),
        ("kirocrew-ledger-conductor", True),
        ("kirocrew", False),
        ("kirocrew-worker", False),
        ("reviewer", False),
    ],
)
def test_the_chats_that_ask_about_a_worker(monkeypatch, agent, expected):
    monkeypatch.setattr("kiro_crew.execution_context.read_session_execution", lambda key, **_: None)
    assert worker_capabilities.loads_through_a_worker(SESSION, agent, None) is expected
