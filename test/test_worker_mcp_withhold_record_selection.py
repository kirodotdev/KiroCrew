# SPDX-License-Identifier: Apache-2.0
"""A server the session's own MCP selection withheld is not in the withheld record.

With the Runtime Fabric on, ``worker_mcp_selection.narrowed_spec`` keeps each server
a conductor's selection does not keep in the spec, switched off. The session's
"not given" block is the one report of those servers, so the withheld record
(``McpSessionReport.record_withheld``) leaves them out and keeps its own entries for
the servers the selection kept. With no selection the record is main's.
"""

from __future__ import annotations

import pytest
from acp_session_mcp_helpers import agents_dir_fixture  # noqa: F401 - fixture
from acp_session_mcp_helpers import isolated_seed_provenance  # noqa: F401 - fixture
from acp_session_mcp_helpers import _write_spec
from test_worker_mcp_withhold_record import agent_home  # noqa: F401 - fixture

from kiro_crew import worker_mcp_selection
from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.types import ACP_BACKEND_PI
from kiro_crew.acp_backends import ACP_BACKEND_CLAUDE

_MEMBER_KEY = "dashboard:member-kirocrew"
_SERVERS = {
    "foo": {"command": "/bin/foo"},
    "dropme": {"command": "/bin/dropme"},
    "bare": {"args": ["--no-command"]},
    "narrowed": {"command": "/bin/narrowed", "disabledTools": ["delete_[ab]*"]},
    "dropbare": {"args": ["--no-command"]},
}


def _withheld(agents_dir, tmp_path, monkeypatch, selection) -> dict[str, str]:
    _write_spec(agents_dir, servers=_SERVERS, tools=["*"])
    monkeypatch.setattr(worker_mcp_selection, "session_scope", lambda key: (selection, False))
    client = AcpClient(
        work_dir=tmp_path, agent="kirocrew", acp_backend=ACP_BACKEND_PI, session_key=_MEMBER_KEY
    )
    client.member_context = True
    try:
        client._begin_session_report(client._resolve_session_mcp_servers())
        return client._mcp_report.payload()["withheld"]
    finally:
        client._reset_state()


@pytest.mark.usefixtures("runtime_fabric_on")
def test_servers_the_selection_kept_keep_their_record_and_the_others_have_none(
    agents_dir, tmp_path, monkeypatch  # noqa: F811
):
    withheld = _withheld(agents_dir, tmp_path, monkeypatch, ("foo", "bare", "narrowed"))
    assert withheld == {"bare": "no_transport", "narrowed": "tool_limit"}


@pytest.mark.usefixtures("runtime_fabric_on")
def test_a_selection_of_one_server_leaves_nothing_in_the_record(
    agents_dir, tmp_path, monkeypatch  # noqa: F811
):
    assert _withheld(agents_dir, tmp_path, monkeypatch, ("foo",)) == {}


def test_with_no_selection_the_record_is_mains(agents_dir, tmp_path, monkeypatch):  # noqa: F811
    assert _withheld(agents_dir, tmp_path, monkeypatch, None) == {
        "bare": "no_transport",
        "dropbare": "no_transport",
        "narrowed": "tool_limit",
    }


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")
async def test_a_kas_start_leaves_the_selections_servers_out_of_its_record(
    agent_home, monkeypatch  # noqa: F811
):
    from kiro_crew.acp.harness.kas import KasHarness

    monkeypatch.setattr(worker_mcp_selection, "session_scope", lambda key: (("jira",), False))
    extras = await KasHarness().session_extras(
        "shared", work_dir=str(agent_home), session_key="dashboard:chat-1"
    )
    assert extras.withheld_servers == ()


@pytest.mark.usefixtures("runtime_fabric_on")
def test_a_claude_session_leaves_the_selections_servers_out_of_its_record(
    agents_dir, tmp_path, monkeypatch  # noqa: F811
):
    _write_spec(agents_dir, servers=_SERVERS, tools=["*"])
    monkeypatch.setattr(worker_mcp_selection, "session_scope", lambda key: (("foo", "bare"), False))
    client = AcpClient(
        work_dir=tmp_path,
        agent="kirocrew",
        acp_backend=ACP_BACKEND_CLAUDE,
        session_key="dashboard:chat-1",
    )
    try:
        client._begin_session_report(client._resolve_session_mcp_servers())
        withheld = client._mcp_report.payload()["withheld"]
        assert withheld["bare"] == "no_transport"
        assert not withheld.keys() & {"dropme", "narrowed", "dropbare"}
    finally:
        client._reset_state()
