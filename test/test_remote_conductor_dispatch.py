"""A conductor on a session environment dispatches, hears back and accepts.

The whole loop for a conductor whose chat runs on a Coder, Sprites or boxd
workspace, through the real routes: ``session_create`` places the worker in the
conductor's environment, the conductor binds it to an item, the worker's
``work_report`` lands on that item, and ``accept_eval`` settles the item's
``pr_merged`` bar. The ledger is keyed by session, not by machine, so nothing
here may depend on where the worker's files live.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from chat_test_helpers import _make_state, drain_background_tasks
from eager_spawn_helpers import (  # noqa: F401 -- autouse fixtures register by import
    _isolate_armed_registry,
    _pin_prewarm_allowance,
)
from session_control_helpers import (  # noqa: F401 -- autouse fixtures register by import
    _agent_resolves,
    _enabled_fixture,
    _fresh_create_budget,
    _fresh_stop_windows,
    _key,
    _slot,
)

from kiro_crew import mcp_work
from kiro_crew import work_ledger as wl
from kiro_crew.coder.session_launch import SessionEnvironmentChoices
from kiro_crew.config import paths
from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard.chat_utils_slots import effective_session_key
from kiro_crew.dashboard.handlers import work_ledger as routes
from kiro_crew.session_environment import DEVELOPER_FLAG

REPO = "owner/name"


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setenv(DEVELOPER_FLAG, "1")
    home = tmp_path / "crewhome"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setattr(paths, "data_home", lambda: home)

    async def _recognized(*a: Any, **k: Any) -> None:
        return None

    monkeypatch.setattr(routes, "_recognize_session", _recognized)
    monkeypatch.setattr(routes, "_is_restricted_session", lambda *a: False)
    monkeypatch.setattr(routes, "reaches_a_channel", lambda state, sk: False)
    monkeypatch.setattr(routes.crew_log_emit, "enabled", lambda: True)
    monkeypatch.setattr(routes, "unit_for_session_key", lambda sessions, key: f"unit:{key}")
    monkeypatch.setattr(routes.crew_log_emit, "on_work_recorded", lambda unit, data: True)
    monkeypatch.setattr(chat_runner, "schedule_eager_spawn", lambda st, slot, **kw: None)
    state = _make_state(tmp_path)
    # No session runs for the newborn until its first turn (the mock answers truthy).
    state.sessions.has_session = MagicMock(return_value=False)
    conductor = _slot(state, "chat-conductor")
    _agent_resolves(monkeypatch, conductor.workspace)
    choices = SessionEnvironmentChoices(home / "coder" / "session-choices.json")
    choices.set(effective_session_key(conductor), "dev")
    return state, conductor, choices


def _req(state, method: str, path: str, sk: str, body: Any = None) -> web.Request:
    app = web.Application()
    app["state"] = state
    req = make_mocked_request(method, path, app=app, headers={"X-Session-Key": sk})
    req["internal_auth"] = True
    req.json = AsyncMock(return_value=body)  # type: ignore[method-assign]
    return req


async def _post(state, route, path: str, slot, body: dict[str, Any]) -> dict[str, Any]:
    resp = await route(_req(state, "POST", path, _key(slot), body))
    assert resp.status == 200, resp.text
    return json.loads(resp.text)


async def _record(state, slot, body: dict[str, Any]) -> dict[str, Any]:
    return await _post(state, routes.api_work_ledger_record, "/api/work-ledger/record", slot, body)


def _merged_gh(monkeypatch) -> list[list[str]]:
    """``gh pr view`` answers MERGED; the argvs the evaluator ran."""
    mod = mcp_work._skill_script("accept_eval")
    seen: list[list[str]] = []

    class _Proc:
        returncode = 0
        stderr = ""
        stdout = json.dumps(
            {"state": "MERGED", "headRefOid": "a" * 40, "mergeCommit": {"oid": "c" * 40}}
        )

    def _run(argv, **kwargs):
        seen.append(list(argv))
        return _Proc()

    monkeypatch.setattr(mod.subprocess, "run", _run)
    return seen


def test_a_remote_conductors_worker_reports_on_its_item_and_passes_a_pr_bar(world, monkeypatch):
    state, conductor, choices = world
    root = effective_session_key(conductor)
    seen = _merged_gh(monkeypatch)

    async def run() -> str:
        created = await sc.create_session(state, caller_session_key=_key(conductor))
        worker = state.get_slot(created["target"])
        # The worker runs on the conductor's profile, in a workspace of its own.
        worker_key = effective_session_key(worker)
        assert choices.resolve(worker_key) == ("dev", worker_key)
        assert choices.get(root) == "dev"

        await _record(state, conductor, {"action": "goal", "goal": "g", "round": 1})
        item = await _record(
            state,
            conductor,
            {
                "action": "create",
                "title": "ship it",
                "acceptance": {"kind": "pr_merged", "pr": 42, "repo": REPO},
            },
        )
        item_id = item["item"]["item_id"]
        await _record(
            state,
            conductor,
            {"action": "bind", "item_id": item_id, "worker_session_key": worker.key},
        )
        await _post(
            state,
            routes.api_work_report,
            "/api/work-ledger/report",
            worker,
            {"status": "done", "summary": "PR 42 merged", "pr": 42},
        )
        stored = wl.read_work_item(conductor.key, item_id)
        assert (stored.status, stored.summary) == ("done", "PR 42 merged")

        resp = await routes.api_work_ledger_get(
            _req(state, "GET", "/api/work-ledger", _key(conductor))
        )
        assert resp.status == 200, resp.text
        verdicts = mcp_work._accept_eval({}, json.loads(resp.text))
        await drain_background_tasks(state)
        return verdicts

    verdicts = json.loads(asyncio.run(run()))

    assert [r["verdict"] for r in verdicts["results"]] == ["pass"]
    assert seen and seen[0][:4] == ["gh", "pr", "view", "42"]
