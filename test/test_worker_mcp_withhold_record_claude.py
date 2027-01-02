# SPDX-License-Identifier: Apache-2.0
"""A server a Claude Code session is not handed is recorded, and a bot is told why.

Claude Code is handed only the session array (a bot's worker also runs with
``strictMcpConfig``), so each server of the spec that array leaves out is a
withhold Kiro Crew decided: registry mode, a ``disabled`` switch, or an entry with
no command and no url. The mirror names each (``SessionProjection.withheld_servers``),
the client records them right after each ``begin_session``
(``AcpClient._begin_session_report``), and the bot's surfaces read them through
``mate_capability_catalog.session_unusable``. Before any session exists the spec
answers first (``mate_capability_catalog.spec_unusable``). An array withheld whole is
named too: for a settings file Kiro Crew does not govern under ``settings_ungoverned``,
and for a worker whose settings lag its spec as failed, which a new session fixes.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from codex_session_mcp_helpers import _write_spec, agents_dir  # noqa: F401 - fixture
from test_mate_capability_catalog import MEMBER, WORKER

from kiro_crew import mate_capability_catalog as cat
from kiro_crew.acp import client as client_mod
from kiro_crew.acp import session_mcp
from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.types import EVENT_MCP_SERVER_INITIALIZED
from kiro_crew.acp_backends import ACP_BACKEND_CLAUDE
from kiro_crew.providers.mirrors.claude_code import ClaudeCodeMirror

SERVERS = {
    "jira": {"command": "jira-mcp"},
    "off": {"command": "off-mcp", "disabled": True},
    "bare": {"args": ["--no-command"]},
}


def _projection(tmp_path):
    return ClaudeCodeMirror().session_projection(
        "kirocrew", permission_surface_owned=True, work_dir=tmp_path
    )


def test_the_claude_array_names_each_spec_server_it_leaves_out(agents_dir, tmp_path):  # noqa: F811
    _write_spec(agents_dir, servers=SERVERS, tools=["*"])
    projection = _projection(tmp_path)
    names = {e["name"] for e in projection.params["mcpServers"]}
    assert "jira" in names and not names & {"off", "bare"}
    assert dict(projection.withheld_servers) == {"off": "switched_off", "bare": "no_transport"}


def test_in_registry_mode_every_spec_server_is_the_registrys_but_the_control_plane(
    agents_dir, tmp_path, monkeypatch  # noqa: F811
):
    monkeypatch.setattr(session_mcp, "_mcp_registry_mode", lambda: True)
    _write_spec(agents_dir, servers={**SERVERS, "kirocrew-core": {"command": "x"}}, tools=["*"])
    withheld = dict(_projection(tmp_path).withheld_servers)
    # The control plane is put back from the managed source, so it is delivered.
    assert withheld == {"jira": "registry", "off": "registry", "bare": "registry"}


def test_in_registry_mode_a_switched_off_control_plane_is_named_switched_off(
    agents_dir, tmp_path, monkeypatch  # noqa: F811
):
    # The registry never withholds the control plane: it is put back, so its own
    # switch decides the code, not the registry's.
    monkeypatch.setattr(session_mcp, "_mcp_registry_mode", lambda: True)
    _write_spec(
        agents_dir, servers={"kirocrew-core": {"command": "x", "disabled": True}}, tools=["*"]
    )
    assert dict(_projection(tmp_path).withheld_servers) == {"kirocrew-core": "switched_off"}


def test_in_registry_mode_a_control_plane_the_spec_excludes_is_not_called_the_registrys(
    agents_dir, tmp_path, monkeypatch  # noqa: F811
):
    monkeypatch.setattr(session_mcp, "_mcp_registry_mode", lambda: True)
    path = agents_dir / "kirocrew.json"
    _write_spec(agents_dir, servers={"kirocrew-core": {"command": "x"}}, tools=["*"])
    spec = json.loads(path.read_text(encoding="utf-8"))
    spec["excludedTools"] = ["@kirocrew-core"]
    path.write_text(json.dumps(spec), encoding="utf-8")
    held: dict[str, str] = {}
    session_mcp.session_mcp_servers("kirocrew", spec=spec, withheld_out=held)
    # The array build names its own reason; the projection drops it, because the
    # agent's own exclusion means it does not have the server, not that it was withheld.
    assert held == {"kirocrew-core": "switched_off"}
    assert dict(_projection(tmp_path).withheld_servers) == {}


def test_a_server_the_tools_list_never_selected_is_not_named(agents_dir, tmp_path):  # noqa: F811
    _write_spec(agents_dir, servers=SERVERS, tools=["@jira"])
    assert _projection(tmp_path).withheld_servers == ()


def test_an_ungoverned_settings_file_names_every_server_the_array_would_carry(
    agents_dir, tmp_path  # noqa: F811
):
    # Crew does not govern the session's settings file, so the whole array is withheld:
    # each server the governed array carries is named for it, pooled stubs included,
    # and one the build left out anyway keeps its own reason.
    _write_spec(agents_dir, servers=SERVERS, tools=["*"])
    stub = {"name": "pooled", "command": "stub-mcp", "args": [], "env": []}

    def project(owned):
        return ClaudeCodeMirror().session_projection(
            "kirocrew", stub_elements=[stub], permission_surface_owned=owned, work_dir=tmp_path
        )

    carried = {e["name"] for e in project(True).params["mcpServers"]}
    ungoverned = project(False)
    assert ungoverned.params["mcpServers"] == [] and {"jira", "pooled"} <= carried
    assert dict(ungoverned.withheld_servers) == {
        **dict.fromkeys(carried, "settings_ungoverned"),
        "off": "switched_off",
        "bare": "no_transport",
    }


# ── the client records it after begin_session, with no wait for a host frame ──


def _client(monkeypatch, tmp_path, withheld, array, *, worker: bool = True) -> AcpClient:
    projection = SimpleNamespace(
        params={"mcpServers": array},
        denied_tools=frozenset(),
        agent_spec={},
        unhonoured_servers=(),
        harness_deny_rules=(),
        zero_tools=False,
        builtin_tools=None,
        derived_spec_snapshot=None,
        restricted_servers=frozenset(),
        disabled_servers=frozenset(),
        hidden_tools=frozenset(),
        withheld_servers=withheld,
    )
    mirror = SimpleNamespace(session_projection=lambda *a, **k: projection)
    monkeypatch.setattr(client_mod, "mirror_for", lambda _backend: mirror)
    monkeypatch.setattr(client_mod, "injection_server_names", lambda *a, **k: frozenset())
    # A Bot's worker runs with ``strictMcpConfig``, so only the array can start a server.
    monkeypatch.setattr("kiro_crew.members.is_crewmate_worker_session", lambda _key: worker)
    return AcpClient(work_dir=tmp_path, agent="kirocrew", acp_backend=ACP_BACKEND_CLAUDE)


@pytest.mark.parametrize("frame", ["none", "another server", "the same server"])
def test_the_client_records_a_registry_withhold_whatever_frames_arrive(
    monkeypatch, tmp_path, frame
):
    array = [{"name": "kirocrew-core", "command": "x", "args": [], "env": []}]
    client = _client(monkeypatch, tmp_path, (("jira", "registry"),), array)
    try:
        client._begin_session_report(client._resolve_session_mcp_servers())
        report = client._mcp_report
        if frame == "another server":
            report.record_event(EVENT_MCP_SERVER_INITIALIZED, "kirocrew-core")
        if frame == "the same server":
            # Host evidence wins: a host that reports it has it.
            report.record_event(EVENT_MCP_SERVER_INITIALIZED, "jira")
        expected = {} if frame == "the same server" else {"jira": "registry"}
        assert report.payload()["withheld"] == expected
    finally:
        client._reset_state()


def test_another_claude_session_waits_for_a_host_frame_before_a_registry_record(
    monkeypatch, tmp_path
):
    # Without ``strictMcpConfig`` Claude Code may load a same-named server itself.
    client = _client(monkeypatch, tmp_path, (("jira", "registry"),), [], worker=False)
    try:
        client._begin_session_report(client._resolve_session_mcp_servers())
        report = client._mcp_report
        assert report.payload()["withheld"] == {}
        report.record_event(EVENT_MCP_SERVER_INITIALIZED, "kirocrew-core")
        assert report.payload()["withheld"] == {"jira": "registry"}
    finally:
        client._reset_state()


def test_a_name_the_array_still_carries_is_not_recorded(monkeypatch, tmp_path):
    array = [{"name": "jira", "command": "jira-mcp", "args": [], "env": []}]
    client = _client(monkeypatch, tmp_path, (("jira", "switched_off"),), array)
    try:
        client._begin_session_report(client._resolve_session_mcp_servers())
        payload = client._mcp_report.payload()
        assert payload["withheld"] == {} and payload["failed"] == []
    finally:
        client._reset_state()


def test_a_load_that_falls_back_to_new_keeps_the_record(monkeypatch, tmp_path):
    client = _client(monkeypatch, tmp_path, (("off", "switched_off"),), [])
    try:
        servers = client._resolve_session_mcp_servers()
        client._begin_session_report(servers)
        client._begin_session_report(servers)
        assert client._mcp_report.payload()["withheld"] == {"off": "switched_off"}
    finally:
        client._reset_state()


def test_an_ungoverned_settings_withhold_reaches_the_bot_with_its_fix(monkeypatch, tmp_path):
    client = _client(monkeypatch, tmp_path, (("jira", "settings_ungoverned"),), [])
    try:
        client._begin_session_report(client._resolve_session_mcp_servers())
        payload = client._mcp_report.payload()
        assert payload["withheld"] == {"jira": "settings_ungoverned"}
        how = cat.session_unusable(payload).get("jira", "")
        assert ".claude/settings.local.json" in how and "new session" in how
        # The fix is a folder, not a page, so the bot is given no link.
        assert cat.fix_link(how) == ""
    finally:
        client._reset_state()


def test_a_worker_whose_settings_lag_its_spec_has_its_whole_array_named_failed(
    monkeypatch, tmp_path
):
    array = [{"name": "jira", "command": "jira-mcp", "args": [], "env": []}]
    client = _client(monkeypatch, tmp_path, (("off", "switched_off"),), array)
    monkeypatch.setattr(client, "_worker_settings_lag", lambda _spec: True)
    try:
        servers = client._resolve_session_mcp_servers()
        # Every attempt names it, as a load that falls back to new does.
        client._begin_session_report(servers)
        client._begin_session_report(servers)
        payload = client._mcp_report.payload()
        assert servers == [] and payload["failed"] == ["jira"]
        assert payload["withheld"] == {"off": "switched_off"}
        assert "new session" in payload["failures"].get("jira", "")
        assert cat.session_unusable(payload) == {
            "jira": "failed to start",
            "off": "switched off in an MCP config",
        }
    finally:
        client._reset_state()


# ── the reader: a bot whose workers run on claude is told before any session ──


def test_a_claude_bots_hand_off_line_names_a_switched_off_server_before_any_session(
    monkeypatch,
):
    from kiro_crew import mate_worker

    spec = json.loads(json.dumps(WORKER))
    spec["tools"].append("@outlook")
    spec["mcpServers"]["outlook"] = {"command": "outlook-mcp", "disabled": True}
    monkeypatch.setattr(cat, "worker_spec", lambda _m: json.loads(json.dumps(spec)))
    monkeypatch.setattr(
        mate_worker, "crewmate_worker_backend", lambda _cfg, _m=None: ACP_BACKEND_CLAUDE
    )
    text = cat.dispatch_summary(cat.worker_spec(MEMBER), {}, None, member=MEMBER)
    assert "outlook (switched off in an MCP config)" in text


@pytest.mark.parametrize(
    "code, how",
    [
        ("no_transport", "it has no command or url"),
        (
            "tool_limit",
            "one of its tools is switched off, and this harness cannot switch off one tool",
        ),
    ],
)
def test_each_new_reason_is_named_in_words_with_a_fix_at_mcp(monkeypatch, code, how):
    assert cat.session_unusable({"withheld": {"outlook": code}}) == {"outlook": how}
    monkeypatch.setattr(
        "kiro_crew.dashboard.urls.dashboard_origin", lambda _url: "https://crew.example"
    )
    assert cat.fix_link(how) == "https://crew.example/mcp"
