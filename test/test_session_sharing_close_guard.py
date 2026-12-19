"""Session sharing with the runtime fabric on: a process holding an unconfirmed close.

Split out of ``test_session_sharing.py`` (the 2,000-line cap); its helpers stay there.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest
from test_session_sharing import (
    _cfg_patch,
    _mock_ctx_builder_auto,
    _mock_sessions,
    _wait_until_done,
)

from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS, ACP_BACKEND_KIRO
from kiro_crew.subagent import SubagentManager

# ``SubagentManager.spawn`` refuses -- registering no task -- while the host
# looks short of memory, which is the runner's state, not this test's input.
pytestmark = pytest.mark.usefixtures("healthy_host_memory")


@pytest.fixture(autouse=True)
def _close_subagent_managers(close_subagent_managers) -> None:
    """Every manager built here opens tasks.db; close it at teardown, not at GC."""


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")  # the guard is the fabric's (row 5.97)
@pytest.mark.parametrize(
    ("backend", "unconfirmed", "in_flight", "shares"),
    [
        (ACP_BACKEND_KIRO, set(), set(), True),
        (ACP_BACKEND_KIRO, {"sess-old"}, set(), False),
        # A sibling's close still on the wire: on its way out, not resident.
        (ACP_BACKEND_KIRO, {"sess-old"}, {"sess-old"}, True),
        (ACP_BACKEND_KIRO, {"sess-old", "sess-stuck"}, {"sess-old"}, False),
        # KAS ends a closed session whether or not its answer beat the bound.
        (ACP_BACKEND_KAS, {"sess-old"}, set(), True),
        (ACP_BACKEND_KAS, {"sess-old", "sess-stuck"}, {"sess-old"}, True),
    ],
    ids=["none", "settled", "in-flight", "one-settled", "kas-settled", "kas-one-settled"],
)
@pytest.mark.usefixtures("runtime_fabric_on")  # the guard is the fabric's; main shares
async def test_a_process_holding_an_unconfirmed_close_takes_no_subagent(
    backend, unconfirmed, in_flight, shares
):
    """A close the host never confirmed may have left that session resident;
    one still awaiting its answer has not (64 queued sub-agents fell back
    to their own processes behind their siblings' closes). KAS answers a close
    late under load and still ends the session, so its process keeps sharing."""
    sessions = _mock_sessions(sharing_eligible=True)
    runtime = sessions.get_subagent_runtime.return_value
    runtime.acp_backend = backend
    runtime._unconfirmed_teardowns = unconfirmed
    runtime._closes_in_flight = in_flight
    sessions._subagent_runtimes = {"dashboard:slot1": runtime}
    manager = SubagentManager(
        sessions=sessions,
        ctx_builder=_mock_ctx_builder_auto(),
        is_yolo=lambda: True,
    )
    cfg_patch = _cfg_patch(session_sharing=True)
    # No configured session effort: an unpinned KAS start with one is dedicated.
    cfg_patch.kwargs["return_value"].resolve_session_effort.return_value = ""
    with (
        cfg_patch,
        patch("kiro_crew.subagent.Stats"),
        patch("kiro_crew.subagent.sel"),
    ):
        info = manager.spawn("task A", parent_session_key="dashboard:slot1")
        await _wait_until_done(info)
    assert info._session_sharing is shares
    assert runtime.create_session.await_count == (1 if shares else 0)
