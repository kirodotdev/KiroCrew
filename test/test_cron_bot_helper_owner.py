"""A job a Bot's helper chat creates with ``cron_add`` is owned by the Bot's thread.

The route ``POST /api/crons/tools`` runs the tool against a real ``DashboardState``, real
execution records for the Bot's thread and the helper, and a real ``CronService`` on the
test's data home; only the transport attestation of the caller's session is stubbed, as
``test_cron_tool_chat_folder`` does.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state
from member_session_control_helpers import _MEMBER, _member_tab

from kiro_crew import member_memory_auth
from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig, config_dir
from kiro_crew.cron import CronService
from kiro_crew.cron_service.identity import cron_run_principal
from kiro_crew.dashboard import remote_woken
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard.handlers import cron
from kiro_crew.execution_context import (
    ExecutionContext,
    MemoryStoreRef,
    bind_session_execution,
    resolve_member_execution,
)
from kiro_crew.mate_worker import MATE_WORKER_AGENT
from kiro_crew.memory_stores import persist_member_config, provision_member_memory

BOT_KEY = f"dashboard:{_MEMBER}"
HELPER_KEY = "dashboard:chat-7"


@pytest.fixture
def state(tmp_path, monkeypatch: pytest.MonkeyPatch):
    async def _store(request: web.Request, state: object, operation: str):  # type: ignore[no-untyped-def]
        return "", None

    monkeypatch.setattr(cron, "resolve_lesson_memory_store", _store)
    monkeypatch.setattr(remote_woken, "_woken", {})  # read, and no Bot is in it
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


@pytest.mark.asyncio
async def test_a_bot_terminal_run_owns_its_job_and_is_told_later_runs_cannot_manage_it(
    state,
) -> None:
    """A Bot run's ``cli_chat:<run>`` key owns its job; the answer says no later run can."""
    radar = _bot("radar")
    run_key = "cli_chat:0f3a9c1d2e4b5a6978"
    other_run_key = "cli_chat:7d6c5b4a39281706f5"
    await asyncio.to_thread(bind_session_execution, run_key, radar)
    await asyncio.to_thread(bind_session_execution, other_run_key, _bot("scout"))

    added = await _tool(
        state, "cron_add", {"name": "watch", "message": "go", "every": 3600}, run_key
    )
    assert added.startswith("Added job: "), added
    job_id = added.split("Added job: ", 1)[1].split(" ", 1)[0]
    assert "this terminal chat's own run key" in added
    assert "Schedule page" in added
    assert f"kirocrew cron adopt {job_id} --session-of <session>" in added

    (job,) = CronService(base_dir=config_dir()).list_jobs(include_disabled=True)
    assert (job.session_key, job.member_id) == (run_key, radar.member_id)
    assert job.memory_store == radar.store.store_id
    assert job_id in await _tool(state, "cron_list", {}, run_key)
    for stranger in (other_run_key, "cli_chat"):
        assert job_id not in await _tool(state, "cron_list", {}, stranger)
        refused = await _tool(state, "cron_pause", {"job_id": job_id}, stranger)
        assert "job not found" in refused.lower()


@pytest.mark.asyncio
async def test_a_plain_terminal_chat_s_job_carries_no_run_key_note(state) -> None:
    added = await _tool(
        state, "cron_add", {"name": "watch", "message": "go", "every": 3600}, "cli_chat"
    )
    assert added.startswith("Added job: "), added
    assert "Note:" not in added
    job_id = added.split("Added job: ", 1)[1].split(" ", 1)[0]
    (job,) = CronService(base_dir=config_dir()).list_jobs(include_disabled=True)
    assert job.session_key == "cli_chat"
    assert (
        await _tool(state, "cron_pause", {"job_id": job_id}, "cli_chat") == f"Paused job: {job_id}"
    )


@pytest.mark.asyncio
async def test_a_run_beside_its_job_s_chat_manages_the_job_s_schedules(state) -> None:
    """Another agent is picked in the job's chat; the run on its own key is still the job."""
    job = state.crons.add_job("parent", "go", every_secs=3600, agent_id="kirocrew")
    chat, run = f"cron:{job.id}", f"cron:{job.id}:kirocrew"
    own = ExecutionContext(None, MemoryStoreRef("default"), "template", "kirocrew")
    picked = replace(own, template_id="kirocrew-worker", selection_revision="r1")
    await asyncio.to_thread(bind_session_execution, chat, picked)
    await asyncio.to_thread(bind_session_execution, run, own)
    older = state.crons.add_job("older", "go", every_secs=3600, session_key=chat).id

    assert older in await _tool(state, "cron_list", {}, run)
    assert await _tool(state, "cron_pause", {"job_id": older}, run) == f"Paused job: {older}"
    added = await _tool(state, "cron_add", {"name": "new", "message": "go", "every": 3600}, run)
    assert added.startswith("Added job: "), added
    newer = added.split("Added job: ", 1)[1].split(" ", 1)[0]
    stored = {j.id: j for j in CronService(base_dir=config_dir()).list_jobs(include_disabled=True)}
    assert stored[newer].session_key == run
    assert stored[newer].execution_context["template_id"] == "kirocrew"
    assert newer in await _tool(state, "cron_list", {}, chat)
    assert newer not in await _tool(state, "cron_list", {}, "dashboard:x")

    await _tool(state, "cron_remove_all", {}, run)
    left = CronService(base_dir=config_dir()).list_jobs(include_disabled=True)
    assert [j.id for j in left] == [job.id]
    state.get_or_create_slot(f"cron-{job.id}").linked_session_key = chat
    assert sc.caller_slot_key(state, chat) == f"cron-{job.id}"
    assert sc.caller_slot_key(state, run) == ""


def test_only_a_run_beside_its_job_s_chat_is_mapped_to_the_job(state) -> None:
    crons = state.crons
    one = crons.add_job("one", "go", every_secs=3600).id
    steps = crons.add_job("steps", "go", every_secs=3600, agent_sequence=["a", "b"]).id
    fresh = crons.add_job("fresh", "go", every_secs=3600, persistent_session=False).id
    assert cron_run_principal(crons, f"cron:{one}:alpha") == f"cron:{one}"
    for key in (
        f"cron:{one}",
        f"cron:{one}:0a1b2c3d",  # made while the job had no lasting session
        f"cron:{steps}:a",
        f"cron:{fresh}:0a1b2c3d",
        f"cron:{fresh}:alpha",
        "cron:gone:alpha",
        "dashboard:chat-7",
    ):
        assert cron_run_principal(crons, key) == key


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
