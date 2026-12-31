"""A launch in a Bot worker's reopened chat starts its run in the worker's own worktree.

The launch route reads the chat's project ahead of the chat's next turn, as the
background start, a thread reply and a side chat do, so it settles a worker's
project first (``crewmate_worktree_scope.settle_worker_project``): a project a
close moved into the checkout is back in the worker's worktree before the route
starts the session the run starts on.
"""

from __future__ import annotations

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from crewmate_worktree_helpers import (  # noqa: F401 - fixtures
    edition_runtime_fixture,
    git_here_fixture,
    repo_fixture,
)
from test_crewmate_worktree_close import lifecycle_env  # noqa: F401 -- a worker and its close
from test_crewmate_worktree_close import _assert_key_free, _lifecycle
from test_kas_workflows_parity_routes import kas  # noqa: F401 -- the routes' fixture
from test_kas_workflows_parity_routes import _Chat, _claimed, _kas_session, _own_start, _Sessions

from kiro_crew.dashboard import server
from kiro_crew.mate_worker import MATE_WORKER_AGENT

# ``kas`` puts the routes' router in place and stubs the switch and owner check.
pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("kas")]


class _WorkerChat(_Chat):
    """A Bot worker's open chat, compared by identity as the worker scope compares a slot."""

    __eq__ = object.__eq__
    __hash__ = object.__hash__


async def test_a_launch_in_a_reopened_worker_starts_its_run_in_the_worktree(
    lifecycle_env, monkeypatch  # noqa: F811 -- the worker's fixture
):
    # Given: a worker whose clean close moved its project into the checkout, reopened
    _own_start(monkeypatch)
    async with _lifecycle(lifecycle_env) as lifecycle:
        await lifecycle.close()
        await lifecycle.settle()
        chat = _WorkerChat(lifecycle.log.meta["project"], agent=MATE_WORKER_AGENT, _dirty=False)
        chat.key = "w1"
        lifecycle.slots["w1"] = chat
        _rt, live = _kas_session()
        lifecycle.state.sessions = _Sessions(starts=live.provider)
        lifecycle.state.push_slots_update = lambda: None
        app = web.Application()
        app["state"] = lifecycle.state
        server._register_mcp_routes(app)

        # When: a run is launched in it
        async with TestClient(TestServer(app)) as client:
            resp = await client.post(
                "/api/workflows/kas/runs", json={"slot": "w1", "source": "bundled://x"}
            )
            assert resp.status == 200, await resp.text()

        # Then: the session the run started on runs in the worker's own worktree
        assert [claim[2] for claim in _claimed(lifecycle.state.sessions)] == [lifecycle.own.cwd]
        lifecycle.assert_back_in_its_worktree(chat)
        _assert_key_free(lifecycle.state)
