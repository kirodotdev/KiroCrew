"""A job a Bot's helper chat creates with ``cron_add`` is owned by the Bot's thread.

The route ``POST /api/crons/tools`` runs the tool against a real ``DashboardState``, real
execution records for the Bot's thread and the helper, and a real ``CronService`` on the
test's data home; only the transport attestation of the caller's session is stubbed, as
``test_cron_tool_chat_folder`` does.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state
from member_session_control_helpers import _MEMBER, _member_tab

from kiro_crew import member_memory_auth
from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig, config_dir
from kiro_crew.cron import CronService
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard.handlers import cron
from kiro_crew.execution_context import bind_session_execution, resolve_member_execution
from kiro_crew.mate_worker import MATE_WORKER_AGENT
from kiro_crew.memory_stores import persist_member_config, provision_member_memory

BOT_KEY = f"dashboard:{_MEMBER}"
HELPER_KEY = "dashboard:chat-7"


@pytest.fixture
def state(tmp_path, monkeypatch: pytest.MonkeyPatch):
    async def _store(request: web.Request, state: object, operation: str):  # type: ignore[no-untyped-def]
        return "", None

    monkeypatch.setattr(cron, "resolve_lesson_memory_store", _store)
    monkeypatch.setattr(
        member_memory_auth,
        "memory_request_identity",
        lambda request: (request.headers.get("X-Session-Key", ""), True),
    )
    built = _make_state(tmp_path)
    built.crons = CronService(base_dir=config_dir())
    _member_tab(built)
    built.get_or_create_slot("chat-7")._created_by = _MEMBER
    return built


def _bot(name: str):  # type: ignore[no-untyped-def]
    """A Bot with its own memory, as ``test_app_bot_identity_cron_spawn`` makes one."""
    cfg = KiroCrewConfig.load()
    cfg.agents[name] = KiroCrewAgentConfig(kiro_agent="kirocrew")
    provision_member_memory(cfg, name)
    persist_member_config(cfg, name, create=True)
    return resolve_member_execution(KiroCrewConfig.load(), name)


async def _tool(state, name: str, arguments: dict[str, Any], key: str) -> str:  # type: ignore[no-untyped-def]
    @web.middleware
    async def _internal(request: web.Request, handler):  # type: ignore[no-untyped-def]
        request["internal_auth"] = True
        return await handler(request)

    app = web.Application(middlewares=[_internal])
    app["state"] = state
    app.router.add_post("/api/crons/tools", cron.api_cron_tools)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(
            "/api/crons/tools",
            json={"name": name, "arguments": arguments},
            headers={"X-Session-Key": key},
        )
        assert resp.status == 200, await resp.text()
        return str((await resp.json())["result"])


@pytest.mark.asyncio
async def test_the_bot_s_thread_owns_and_manages_a_job_its_helper_created(state) -> None:
    radar = _bot("radar")
    await asyncio.to_thread(bind_session_execution, BOT_KEY, radar)
    await asyncio.to_thread(
        bind_session_execution,
        HELPER_KEY,
        radar.with_template(MATE_WORKER_AGENT, MATE_WORKER_AGENT),
    )

    added = await _tool(
        state, "cron_add", {"name": "watch", "message": "go", "every": 3600}, HELPER_KEY
    )
    assert added.startswith("Added job: "), added
    assert f"the owner recorded is the Bot's thread that started this session ({BOT_KEY})" in added
    job_id = added.split("Added job: ", 1)[1].split(" ", 1)[0]

    (job,) = CronService(base_dir=config_dir()).list_jobs(include_disabled=True)
    assert (job.id, job.session_key, job.member_id) == (job_id, BOT_KEY, radar.member_id)
    assert job_id in await _tool(state, "cron_list", {}, BOT_KEY)
    assert job_id not in await _tool(state, "cron_list", {}, HELPER_KEY)
    stranger = await _tool(state, "cron_pause", {"job_id": job_id}, "dashboard:x")
    assert "job not found" in stranger.lower()
    assert await _tool(state, "cron_pause", {"job_id": job_id}, BOT_KEY) == f"Paused job: {job_id}"


@pytest.mark.asyncio
async def test_a_session_the_bot_started_as_another_crewmate_keeps_its_own_job(state) -> None:
    """The job of a session the thread started as another Bot stays that session's."""
    await asyncio.to_thread(bind_session_execution, BOT_KEY, _bot("radar"))
    scout = _bot("scout")
    await asyncio.to_thread(bind_session_execution, HELPER_KEY, scout)

    added = await _tool(
        state, "cron_add", {"name": "watch", "message": "go", "every": 3600}, HELPER_KEY
    )
    assert added.startswith("Added job: "), added
    assert "the owner recorded is the Bot's thread" not in added
    (job,) = CronService(base_dir=config_dir()).list_jobs(include_disabled=True)
    assert (job.session_key, job.member_id) == (HELPER_KEY, scout.member_id)


@pytest.mark.parametrize(
    ("caller", "expected"),
    [
        ("helper", BOT_KEY),
        ("helper's helper", BOT_KEY),
        ("bot thread", ""),
        ("person's chat", ""),
        ("chat a person's chat started", ""),
        ("restricted helper", ""),
        ("helper of a closed session", ""),
    ],
)
def test_only_a_live_line_up_to_a_bot_thread_names_it(tmp_path, caller: str, expected: str) -> None:
    """What ``POST /api/crons/tools`` lets ``cron_add`` record (``helper_bot_thread_key``)."""
    state = _make_state(tmp_path)
    _member_tab(state)
    state.get_or_create_slot("chat-1")._created_by = _MEMBER
    state.get_or_create_slot("chat-2")
    caller_slot = state.get_or_create_slot("chat-9")
    caller_slot._created_by = {
        "helper": _MEMBER,
        "helper's helper": "chat-1",
        "bot thread": "",
        "person's chat": "",
        "chat a person's chat started": "chat-2",
        "restricted helper": _MEMBER,
        "helper of a closed session": "chat-closed",
    }[caller]
    if caller == "restricted helper":
        caller_slot.memory_mode = "incognito"
    key = BOT_KEY if caller == "bot thread" else "dashboard:chat-9"
    assert sc.helper_bot_thread_key(state, key) == expected
