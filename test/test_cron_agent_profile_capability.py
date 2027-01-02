"""An agent's own ``task`` profile turns scheduled jobs off for that agent.

``cron_add`` asks ``capabilities.cron`` under the caller's surface, so the gateway's
tool route stamps the agents the caller runs as on the call: a ``task`` profile can
refuse there, never permit. The job records those agents, and every fire asks them
again. Driven through the real route, cron store and profile store.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from governance_chokepoints_helpers import _isolate  # noqa: F401
from governance_chokepoints_helpers import _install
from test_kept_pause import (  # noqa: F401
    CHAT,
    WAIT,
    _ping,
    _removed,
    _start,
    _waits_again,
    taken,
    world,
)

from kiro_crew import mcp_cron, member_memory_auth
from kiro_crew.cron import CronService
from kiro_crew.dashboard import cron_creator_agents, remote_woken, session_control
from kiro_crew.dashboard.handlers import cron as cron_handlers
from kiro_crew.platform import governance_profiles as gp
from kiro_crew.scheduling import chat_wakes

RUN = "subagent:run1"
BLOCKED = "cron scheduling blocked by governance policy"


@pytest.fixture(autouse=True)
def _gateway(_floor_monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    async def _store(request: web.Request, state: object, operation: str):
        return "", None

    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    _floor_monkeypatch.setattr(cron_handlers, "resolve_lesson_memory_store", _store)
    _floor_monkeypatch.setattr(remote_woken, "_woken", {})  # read, and no Bot is in it
    _floor_monkeypatch.setattr(session_control, "is_person_tab", lambda state, key: False)
    _floor_monkeypatch.setattr(
        member_memory_auth,
        "memory_request_identity",
        lambda request: (request.headers.get("X-Session-Key", ""), True),
    )
    _install(None)


@pytest.fixture
def svc(tmp_path, _floor_monkeypatch: pytest.MonkeyPatch) -> CronService:
    service = CronService(base_dir=tmp_path / "crons")
    _floor_monkeypatch.setattr(mcp_cron, "CronService", lambda **kwargs: service)
    return service


def _lock(agent: str, *, enabled: bool = False) -> None:
    assert gp._PROFILES_DIR is not None
    (gp._PROFILES_DIR / f"{agent}.json").write_text(
        json.dumps(
            {
                "name": f"{agent}-profile",
                "bind": {"type": "task", "id": agent},
                "capabilities": {"cron": {"enabled": enabled}},
            }
        ),
        encoding="utf-8",
    )
    gp.reset_store()


async def _cron_add(agent: str) -> str:
    """``cron_add`` from a background run of *agent*, through the gateway's tool route."""

    @web.middleware
    async def internal(request: web.Request, handler):
        request["internal_auth"] = True
        return await handler(request)

    app = web.Application(middlewares=[internal])
    run = MagicMock(id="run1", agent=agent, done=False, conversation_key=RUN)
    app["state"] = SimpleNamespace(
        push_refresh=MagicMock(), _slots={}, subagents=SimpleNamespace(_agents={"run1": run})
    )
    app.router.add_post("/api/crons/tools", cron_handlers.api_cron_tools)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(
            "/api/crons/tools",
            json={"name": "cron_add", "arguments": {"name": "j", "message": "m", "every": 3600}},
            headers={"X-Session-Key": RUN},
        )
        return (await resp.json())["result"]


@pytest.mark.asyncio
async def test_its_own_agent_cannot_add_a_job(svc: CronService) -> None:
    _lock("researcher")
    assert BLOCKED in await _cron_add("researcher")
    assert svc.list_jobs(include_disabled=True) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("profile", [None, ("researcher", False), ("writer", True)])
async def test_every_other_add_is_unchanged(svc: CronService, profile) -> None:
    if profile:
        _lock(profile[0], enabled=profile[1])
    assert BLOCKED not in await _cron_add("writer")
    [job] = svc.list_jobs(include_disabled=True)
    assert job.creator_agents == ["writer"]
    assert mcp_cron.vet_job_at_fire_time(job) is None


@pytest.mark.asyncio
async def test_a_job_stops_firing_once_its_makers_profile_turns_cron_off(
    svc: CronService, tmp_path
) -> None:
    await _cron_add("researcher")
    # Read back from disk: the maker survives a restart.
    [job] = CronService(base_dir=tmp_path / "crons").list_jobs(include_disabled=True)
    assert mcp_cron.vet_job_at_fire_time(job) is None
    assert chat_wakes.creator_refusal(job) is None

    _lock("researcher")

    assert BLOCKED in str(mcp_cron.vet_job_at_fire_time(job))
    assert BLOCKED in str(chat_wakes.creator_refusal(job))


def test_a_session_no_tab_or_run_names_answers_with_its_agent() -> None:
    sessions = SimpleNamespace(get_agent=lambda key: "researcher" if key == "wf:1" else "")
    state = SimpleNamespace(_slots={}, sessions=sessions)
    assert cron_creator_agents.creating_agents(state, "wf:1") == ("researcher",)
    assert cron_creator_agents.creating_agents(state, "wf:2") == ()


def test_a_terminal_chat_answers_with_its_recorded_agent(
    _floor_monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew import execution_context

    record = SimpleNamespace(selection_name="researcher", template_id="kirocrew")
    _floor_monkeypatch.setattr(
        execution_context,
        "read_session_execution",
        lambda key: record if key == "cli_chat:1" else None,
    )
    assert cron_creator_agents.recorded_agents("cli_chat:1") == ("researcher",)
    assert cron_creator_agents.recorded_agents("cli_chat:2") == ()


def test_live_bot_thread_records_template_and_selected_member() -> None:
    sessions = SimpleNamespace(
        get_agent=lambda key: "template", get_agent_selection=lambda key: ("member", "researcher")
    )
    state = SimpleNamespace(_slots={}, sessions=sessions)
    assert set(cron_creator_agents.creating_agents(state, "thread")) == {"template", "researcher"}


def test_local_terminal_add_checks_and_records_its_bot(svc, monkeypatch) -> None:
    monkeypatch.setenv("KIROCREW_SESSION_KEY", "cli_chat:1")
    monkeypatch.setattr(
        cron_creator_agents,
        "recorded_agents",
        lambda key: ("researcher",) if key == "cli_chat:1" else (),
    )
    args = {"name": "j", "message": "m", "every": 3600}
    _lock("researcher")
    assert BLOCKED in mcp_cron._call_tool_locally("cron_add", args)
    _lock("researcher", enabled=True)
    assert BLOCKED not in mcp_cron._call_tool_locally("cron_add", args)
    [job] = svc.list_jobs(include_disabled=True)
    assert job.creator_agents == ["researcher"]


@pytest.mark.asyncio
async def test_pauses_keep_their_creators(world, monkeypatch) -> None:  # noqa: F811
    from kiro_crew.dashboard import kept_pause

    wakes = await _start(world)
    creator = "first"
    monkeypatch.setattr(kept_pause, "creating_agents", lambda state, key: (creator,))
    try:
        await _ping(world)
        creator = "second"
        _waits_again(world, "another step")
        await _ping(world)
        await _removed()
        assert {
            tuple(j.creator_agents): kept_pause._reasons(j) for j in wakes.kept_pauses(CHAT)
        } == {("first",): [WAIT["reason"]], ("second",): ["another step"]}
    finally:
        await wakes.stop()


@pytest.mark.parametrize("enabled", [True, False])
def test_bound_agent_decision_gets_one_audit_row(enabled, monkeypatch) -> None:
    audit = MagicMock()
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: audit)
    _lock("researcher", enabled=enabled)
    refused = mcp_cron._vet_cron_capability_governance("cli_chat:1", agents=("researcher",))
    assert (refused is None) == enabled
    [row] = audit.log_governance_decision.call_args_list
    assert row.kwargs["agent"] == "researcher"
    assert row.kwargs["outcome"] == ("allowed" if enabled else "denied")


def test_the_claim_time_check_leaves_the_surface_to_the_claim() -> None:
    assert gp._PROFILES_DIR is not None
    (gp._PROFILES_DIR / "crons-off.json").write_text(
        json.dumps(
            {
                "name": "crons-off",
                "bind": {"type": "surface", "id": "cron"},
                "capabilities": {"cron": {"enabled": False}},
            }
        ),
        encoding="utf-8",
    )
    gp.reset_store()
    job = SimpleNamespace(id="j1", creator_agents=["writer"])
    assert chat_wakes.creator_refusal(job) is None


def test_a_job_with_a_damaged_maker_list_does_not_load(svc: CronService, tmp_path) -> None:
    job = svc.add_job(name="j", message="m", every_secs=3600, creator_agents=("researcher",))
    [path] = (tmp_path / "crons").rglob("crons.json")
    data = json.loads(path.read_text(encoding="utf-8"))
    data["jobs"][0]["creator_agents"] = ["researcher", 7]
    path.write_text(json.dumps(data), encoding="utf-8")
    jobs = CronService(base_dir=tmp_path / "crons").list_jobs(include_disabled=True)
    assert job.id not in [j.id for j in jobs]


def test_a_schedules_own_ask_is_refused_for_its_agent() -> None:
    _lock("researcher")
    refused = chat_wakes.governance_refusal("dashboard:chat1", agents=("researcher",))
    assert BLOCKED in str(refused)
    assert chat_wakes.governance_refusal("dashboard:chat1", agents=("writer",)) is None
