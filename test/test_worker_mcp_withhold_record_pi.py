# SPDX-License-Identifier: Apache-2.0
"""A server a pi session is not handed is recorded, and a bot is told why.

pi mounts only what its sealed handoff file names (``harness.pi.pi_mcp_handoff_payload``),
while the ``session/new`` array still carries every element. The array build leaves
out a spec entry with no command and no url, and a server with a switched-off tool,
which pi cannot refuse alone (``client_mcp_array._mirrorless_member_mounts``). The
handoff leaves out a name pi refuses and a transport or value pi would read
differently, and a worker's start can lack the gateway stub its spec entry was
withheld for (``_pooled_mcp_servers``). Each is recorded right after
``begin_session`` (``AcpClient._begin_session_report``), and the bot's surfaces
read it through ``mate_capability_catalog.session_unusable``.
"""

from __future__ import annotations

from acp_pi_backend_helpers import _PiLaunchRig
from acp_session_mcp_helpers import agents_dir_fixture  # noqa: F401 - fixture
from acp_session_mcp_helpers import isolated_seed_provenance  # noqa: F401 - fixture
from acp_session_mcp_helpers import _write_spec

from kiro_crew import mate_capability_catalog as cat
from kiro_crew.acp import client as client_mod
from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.harness.pi import pi_mcp_handoff_payload
from kiro_crew.acp.types import ACP_BACKEND_PI, EVENT_MCP_SERVER_INITIALIZED

_MEMBER_KEY = "dashboard:member-kirocrew"

GOOD = {"name": "good", "type": "stdio", "command": "good-mcp", "args": [], "env": []}
#: Each element the handoff leaves out, with the code it is recorded under.
REFUSED = {
    "bad.name": ({**GOOD, "name": "bad.name"}, "name_refused"),
    "remote": (
        {"name": "remote", "type": "sse", "url": "https://x.test/sse", "headers": []},
        "transport_refused",
    ),
    "expands": (
        {**GOOD, "name": "expands", "env": [{"name": "K", "value": "${HOME}"}]},
        "transport_refused",
    ),
}
ELEMENTS = [GOOD, *(element for element, _code in REFUSED.values())]


def test_the_handoff_names_each_element_it_leaves_out():
    held: dict[str, str] = {}
    _payload, names = pi_mcp_handoff_payload(ELEMENTS, "a" * 32, bytes(32), withheld_out=held)
    assert names == ("good",)
    assert held == {name: code for name, (_element, code) in REFUSED.items()}


def test_a_pi_launch_records_its_handoff_refusals_though_the_array_names_them(
    monkeypatch, tmp_path
):
    rig = _PiLaunchRig(monkeypatch, tmp_path)
    client = rig.client
    monkeypatch.setattr(client, "_resolve_session_mcp_servers", lambda: list(ELEMENTS))
    monkeypatch.setattr(client, "_pooled_mcp_servers", lambda: [])
    try:
        rig.run()
        # The wire array still carries every element, as on ``session/new``.
        client._begin_session_report(list(ELEMENTS))
        report = client._mcp_report
        expected = {name: code for name, (_element, code) in REFUSED.items()}
        assert set(report.configured) == {e["name"] for e in ELEMENTS}
        assert report.payload()["withheld"] == expected
        unusable = cat.session_unusable(report.payload())
        assert "good" not in unusable
        assert "name" in unusable["bad.name"] and "sse url" in unusable["remote"]
        # Host evidence wins: a host that reports the server has it.
        report.record_event(EVENT_MCP_SERVER_INITIALIZED, "remote")
        assert "remote" not in report.payload()["withheld"]
    finally:
        client._reset_state()


def _client(tmp_path, key=_MEMBER_KEY) -> AcpClient:
    client = AcpClient(
        work_dir=tmp_path, agent="kirocrew", acp_backend=ACP_BACKEND_PI, session_key=key
    )
    client.member_context = True
    return client


def test_the_pi_array_records_a_server_with_no_transport_or_a_switched_off_tool(
    agents_dir, tmp_path  # noqa: F811
):
    _write_spec(
        agents_dir,
        servers={
            "foo": {"command": "/bin/foo"},
            "bare": {"args": ["--no-command"]},
            "narrowed": {"command": "/bin/narrowed", "disabledTools": ["dangerous"]},
        },
        tools=["*"],
    )
    client = _client(tmp_path)
    try:
        servers = client._resolve_session_mcp_servers()
        client._begin_session_report(servers)
        # A load that falls back to new keeps the record.
        client._begin_session_report(servers)
        payload = client._mcp_report.payload()
        assert payload["withheld"] == {"bare": "no_transport", "narrowed": "tool_limit"}
        unusable = cat.session_unusable(payload)
        assert "foo" not in unusable and "command or url" in unusable["bare"]
        assert "tools is switched off" in unusable["narrowed"]
    finally:
        client._reset_state()


def test_a_pooled_stub_withheld_for_a_switched_off_tool_is_recorded_not_failed(
    agents_dir, monkeypatch, tmp_path  # noqa: F811
):
    # The spec entry gives way to the pooled stub, and the spec's allowlist mutes the
    # stub for its switched-off tool: neither reaches pi, so it is a withhold.
    _write_spec(
        agents_dir,
        servers={"jira": {"command": "/bin/jira", "disabledTools": ["delete_issue"]}},
        tools=["*"],
    )
    stub = {"name": "jira", "type": "stdio", "command": "jira-stub", "args": [], "env": []}
    asked: list[str] = []

    def _stub_names(*_args, **_kwargs):
        asked.append("jira")
        return {"jira"}

    monkeypatch.setattr(client_mod, "injection_server_names", _stub_names)
    client = _client(tmp_path)
    monkeypatch.setattr(client, "_pooled_broker_stubs", lambda: [dict(stub)])
    try:
        servers = [*client._resolve_session_mcp_servers(), *client._pooled_mcp_servers()]
        # The array build looked the stub up, so the spec entry gave way to it.
        assert asked
        assert "jira" not in {e.get("name") for e in servers}
        client._begin_session_report(servers)
        assert client._mcp_report.payload()["withheld"] == {"jira": "tool_limit"}
        # A start that also lacks that stub does not call it a failure a new session
        # fixes: the next start would mute the stub again.
        client._pi_worker_stub_names = frozenset({"jira"})
        monkeypatch.setattr(client, "_pooled_broker_stubs", lambda: [])
        client._begin_session_report(client._pooled_mcp_servers())
        payload = client._mcp_report.payload()
        assert payload["failed"] == [] and payload["withheld"] == {"jira": "tool_limit"}
    finally:
        client._reset_state()


def test_an_ordinary_pi_session_records_only_the_control_plane_it_carries(
    agents_dir, tmp_path  # noqa: F811
):
    # It takes only the control plane from the spec, so a spec server it never
    # carries is not a withhold of this session; a narrowed control plane is.
    _write_spec(
        agents_dir,
        servers={
            "bare": {"args": ["--no-command"]},
            "kirocrew-core": {"command": "x", "disabledTools": ["send_message"]},
        },
        tools=["*"],
    )
    client = _client(tmp_path, key="dashboard:chat-1")
    client.member_context = False
    try:
        client._begin_session_report(client._resolve_session_mcp_servers())
        assert client._mcp_report.payload()["withheld"] == {"kirocrew-core": "tool_limit"}
    finally:
        client._reset_state()


def test_a_worker_start_without_its_reserved_stub_names_it_failed_for_a_new_session(
    monkeypatch, tmp_path
):
    client = _client(tmp_path)
    monkeypatch.setattr(client, "_pooled_broker_stubs", lambda: [])
    client._pi_worker_stub_names = frozenset({"jira"})
    try:
        client._begin_session_report(client._pooled_mcp_servers())
        payload = client._mcp_report.payload()
        # Failed, not withheld: the next start may find the stub.
        assert payload["failed"] == ["jira"] and payload["withheld"] == {}
        assert "start a new session" in payload["failures"]["jira"]
        assert cat.session_unusable(payload)["jira"] == "failed to start"
    finally:
        client._reset_state()
