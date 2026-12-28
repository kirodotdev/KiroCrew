"""A server the spec writer dropped for a missing command is named by the session and doctor.

The spec writer (``mcp_sources.resolve_mcp_servers``) leaves such a server out of
the default agent's spec, so no session array carries it and the array prune never
sees it: on claude, codex, opencode and pi the session said nothing, its MCP report
listed no failure and ``kirocrew doctor`` had no line, while the Connections page
showed the server as an error. These tests pin that the rebuild's drop record
(``mcp_dropped_servers``) reaches each of the three:

1. ``mcp_prune.spec_dropped_servers`` reads it for the agents that carry the
   default agent's servers, minus a name the session's spec still defines.
2. An ``AcpClient`` session on any harness records each drop as failed, with its
   reason, on every attempt's report, and the ref guard does not call it
   unconfigured too.
3. A new chat session gets one warn notice naming it.
4. ``kirocrew doctor`` prints a line for it and counts an issue.
5. A session on the shared ``AcpRuntime`` (kiro, KAS and codex chats) records each
   drop the same way, new or resumed: the pooled and mirrored hops read the record.
6. None of them names a recorded server some MCP scope switches off now: the toggle
   runs no rebuild, so the record can predate the switch.
"""

from __future__ import annotations

import os
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import codex_session_mcp_helpers
import pytest
from acp_runtime_helpers import _answering_send_for_answer
from codex_session_mcp_helpers import _write_spec

from kiro_crew import mcp_dropped_servers
from kiro_crew.acp import runtime as runtime_mod
from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.mcp_prune import record_pruned, spec_dropped_servers
from kiro_crew.acp.mcp_session_report import BUCKET_CAP, McpSessionReport
from kiro_crew.acp.runtime import AcpRuntime, AcpSessionHandle
from kiro_crew.acp.types import EVENT_MCP_SERVER_INIT_FAILURE
from kiro_crew.acp_backends import (
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_CODEX,
    ACP_BACKEND_KIRO,
    ACP_BACKEND_OPENCODE,
    ACP_BACKEND_PI,
)
from kiro_crew.dashboard import chat_runner
from kiro_crew.doctor_checks import mcp as doctor_mcp

# abspath gives it a drive on Windows, where a drive-less rooted path is not absolute.
_MISSING = os.path.abspath(os.path.join(os.sep, "nonexistent", "bin", "no-such-server"))

agents_dir = codex_session_mcp_helpers.agents_dir


@pytest.fixture
def dropped_store(tmp_path, monkeypatch):
    """The rebuild's drop record, in *tmp_path*, holding ``p-dead``."""
    path = tmp_path / mcp_dropped_servers.STORE_FILENAME
    monkeypatch.setattr(mcp_dropped_servers, "store_path", lambda: path)
    mcp_dropped_servers.record_rebuild_drops({"p-dead": _MISSING})
    return path


# ── The read ─────────────────────────────────────────────────────────────────


def test_the_default_agent_and_the_worker_read_the_drop(dropped_store):
    for agent in ("kirocrew", "kirocrew-worker"):
        [server] = spec_dropped_servers(agent, {"mcpServers": {}})
        assert server.name == "p-dead"
        assert server.reason == (
            "command not found (install it, or fix the command on the MCP Servers page): "
            f"{_MISSING}; restart Kiro Crew if you installed it after the gateway started"
        )


def test_other_agents_and_a_name_the_spec_defines_read_nothing(dropped_store):
    # The record describes the default agent's server set only.
    assert spec_dropped_servers("kirocrew-conductor", None) == ()
    assert spec_dropped_servers(None, None) == ()
    # A spec that still defines the name (a project-level copy) is not missing it.
    assert spec_dropped_servers("kirocrew", {"mcpServers": {"p-dead": {"command": "x"}}}) == ()


def test_a_slashed_key_is_read_under_the_alias_the_spec_uses(tmp_path, monkeypatch):
    """The record keeps the raw key; the spec and its ``@`` refs use the alias."""
    from kiro_crew.mcp_utils import mcp_server_alias

    monkeypatch.setattr(mcp_dropped_servers, "store_path", lambda: tmp_path / "drops.json")
    mcp_dropped_servers.record_rebuild_drops({"npm:@playwright/mcp": _MISSING})
    alias = mcp_server_alias("npm:@playwright/mcp")
    assert alias != "npm:@playwright/mcp"

    [server] = spec_dropped_servers("kirocrew", {"mcpServers": {}})
    assert server.name == alias
    # A spec that defines the alias still has the server.
    assert spec_dropped_servers("kirocrew", {"mcpServers": {alias: {"command": "x"}}}) == ()


def test_no_record_reads_nothing(tmp_path, monkeypatch):
    from kiro_crew import mcp_cleanup

    monkeypatch.setattr(mcp_dropped_servers, "store_path", lambda: tmp_path / "absent.json")
    # Nor the MCP scope files: every session start on these agents runs this read.
    monkeypatch.setattr(
        mcp_cleanup, "mcp_scope_muted_aliases", lambda: pytest.fail("read the MCP scopes")
    )
    assert spec_dropped_servers("kirocrew", None) == ()


# ── The session report ───────────────────────────────────────────────────────


def _client(
    tmp_path, monkeypatch, backend: str, *, agent: str = "kirocrew", tools: tuple = ("@p-dead",)
) -> tuple[AcpClient, list[dict]]:
    client = AcpClient(work_dir=tmp_path, agent=agent, acp_backend=backend)
    sent: list[dict] = []

    async def _work_dir():
        return str(tmp_path)

    async def _send(_method, params):
        sent.append(params)
        return len(sent)

    async def _wait(_rid, **_kw):
        return {"sessionId": "s-1"}

    monkeypatch.setattr(client, "_session_work_dir", _work_dir)
    monkeypatch.setattr(client, "_send_request", _send)
    monkeypatch.setattr(client, "_wait_for_response", _wait)
    monkeypatch.setattr(client, "_read_mcp_ref_spec", lambda: {"tools": list(tools)})
    good = {"name": "good", "command": sys.executable, "args": [], "env": [], "type": "stdio"}
    monkeypatch.setattr(client, "_session_mcp_servers", lambda: [good])
    monkeypatch.setattr(client, "_pooled_mcp_servers", lambda: [])
    return client, sent


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "backend",
    [ACP_BACKEND_CLAUDE, ACP_BACKEND_CODEX, ACP_BACKEND_OPENCODE, ACP_BACKEND_PI, ACP_BACKEND_KIRO],
)
async def test_every_harness_session_names_the_dropped_server_as_failed(
    tmp_path, monkeypatch, dropped_store, backend
):
    client, sent = _client(tmp_path, monkeypatch, backend)
    # The spawn's off-loop hop: the snapshot, then the record read beside it.
    client._prepare_spawn_workspace()
    client._begin_session_report([])
    client._guard_unresolved_mcp_refs([])

    report = client.mcp_session_report()
    payload = report.payload() or {}
    assert payload["failed"] == ["p-dead"]
    assert payload["failures"]["p-dead"].endswith(
        f"{_MISSING}; restart Kiro Crew if you installed it after the gateway started"
    )
    assert report.crew_left_out == ("p-dead",)
    # Configured, so not also "declared by the agent spec but not configured".
    assert "@p-dead" not in payload["unresolved_refs"]
    assert "failed to start: p-dead (command not found" in report.problem_summary()
    # A session/load that fails falls back to session/new: the drop is on that
    # attempt's report too.
    client._begin_session_report([])
    assert (client.mcp_session_report().payload() or {})["failed"] == ["p-dead"]


@pytest.mark.asyncio
async def test_without_a_record_the_report_is_unchanged(tmp_path, monkeypatch):
    monkeypatch.setattr(mcp_dropped_servers, "store_path", lambda: tmp_path / "absent.json")
    client, _sent = _client(tmp_path, monkeypatch, ACP_BACKEND_KIRO)
    client._prepare_spawn_workspace()
    client._begin_session_report([])
    assert (client.mcp_session_report().payload() or {})["failed"] == []
    assert client.mcp_session_report().crew_left_out == ()


def test_drops_past_the_failed_bucket_cap_are_counted(tmp_path, monkeypatch):
    path = tmp_path / mcp_dropped_servers.STORE_FILENAME
    monkeypatch.setattr(mcp_dropped_servers, "store_path", lambda: path)
    mcp_dropped_servers.record_rebuild_drops({f"d{i:03d}": _MISSING for i in range(BUCKET_CAP + 2)})
    client, _sent = _client(tmp_path, monkeypatch, ACP_BACKEND_OPENCODE)
    client._prepare_spawn_workspace()
    client._begin_session_report([])
    payload = client.mcp_session_report().payload() or {}
    assert len(payload["failed"]) == BUCKET_CAP
    assert payload["pruned_omitted"] == 2


# ── The chat notice ──────────────────────────────────────────────────────────


@pytest.fixture
def notices(monkeypatch):
    seen: list[tuple[str, str, str, dict]] = []
    monkeypatch.setattr(
        chat_runner,
        "append_and_surface",
        lambda state, slot, role, text, cls="", **kw: seen.append((role, text, cls, kw)),
    )
    return seen


class _Provider:
    def __init__(self, report: McpSessionReport) -> None:
        self._report = report

    def mcp_session_report(self) -> McpSessionReport:
        return self._report


def test_a_new_session_gets_one_notice_naming_the_left_out_server(notices):
    report = McpSessionReport()
    report.begin_session([])
    report.record_pruned("p-dead", f"command not found: {_MISSING}")

    chat_runner._notice_crew_left_out_mcp(SimpleNamespace(), SimpleNamespace(), _Provider(report))

    [(role, text, cls, kw)] = notices
    assert role == "notice"
    assert cls == "msg msg-warn"
    # The tag that keeps it out of the folded steps (TurnBlock.isAlwaysVisible).
    assert kw["meta"] == {"kind": "mcp_servers_left_out"}
    assert text.startswith("⚠ ")
    assert f"p-dead: command not found: {_MISSING}" in text
    assert "Fix what the reason names" in text


def test_a_pi_registration_refusal_is_named_with_its_own_cause(notices):
    """A refusal that is not a command problem is not blamed on the command."""
    from kiro_crew.acp.pi_mcp_registration import UNREGISTERED_REASONS

    report = McpSessionReport()
    report.begin_session([])
    report.record_pruned("probe", UNREGISTERED_REASONS["mcp_json"])

    chat_runner._notice_crew_left_out_mcp(SimpleNamespace(), SimpleNamespace(), _Provider(report))

    [(_role, text, _cls, _kw)] = notices
    assert "same name" in text
    assert "command" not in text


def test_a_clean_session_or_a_host_failure_gets_no_notice(notices):
    report = McpSessionReport()
    report.begin_session([])
    chat_runner._notice_crew_left_out_mcp(SimpleNamespace(), SimpleNamespace(), _Provider(report))
    # A server the host itself reported as failed is not one Crew left out.
    report.record_event(EVENT_MCP_SERVER_INIT_FAILURE, "slow", "boom")
    assert (report.payload() or {})["failed"] == ["slow"]
    chat_runner._notice_crew_left_out_mcp(SimpleNamespace(), SimpleNamespace(), _Provider(report))
    chat_runner._notice_crew_left_out_mcp(SimpleNamespace(), SimpleNamespace(), object())
    assert notices == []


# ── The shared runtime ───────────────────────────────────────────────────────

#: What each host answers ``session/new`` and the restore with: kiro names the agent
#: it runs, codex its permission tiers.
_RUNTIME_ANSWERS = {
    ACP_BACKEND_KIRO: {"sessionId": "s-1", "modes": {"currentModeId": "kirocrew"}},
    ACP_BACKEND_CODEX: {
        "sessionId": "s-1",
        "modes": {"currentModeId": "agent"},
        "configOptions": [{"id": "mode", "options": [{"value": "read-only"}, {"value": "agent"}]}],
    },
}


def _shared_runtime(tmp_path, monkeypatch, backend: str) -> AcpRuntime:
    """An initialized shared runtime whose control plane answers every request.

    The array is built as it is on each host: kiro's pooled hop, codex's mirror. Only
    what they read besides the spec is supplied: no gateway overlay is running.
    """
    (tmp_path / "rt").mkdir()
    rt = AcpRuntime(work_dir=str(tmp_path / "rt"), acp_backend=backend, expect_mcp_reports=False)
    rt._initialized = True
    rt._can_load_session = True
    monkeypatch.setattr(runtime_mod, "pooled_session_servers", lambda *_a, **_k: [])
    monkeypatch.setattr(runtime_mod, "injection_server_names", lambda *_a, **_k: frozenset())
    # Not under test, and each reads more of the spec than this test writes.
    monkeypatch.setattr(rt, "_refuse_over_ceiling_start", AsyncMock())
    monkeypatch.setattr(
        rt, "_unpooled_control_planes", AsyncMock(side_effect=lambda entries, *_a: entries)
    )
    answer = _RUNTIME_ANSWERS[backend]

    async def _send_and_await(_method, _params, timeout=None):
        return answer

    async def _send_request(_method, _params, **_kw):
        return 999

    async def _send_notification(_method, _params):
        return None

    async def _wait_for_response(_self, _req_id, timeout=None):
        return {}

    monkeypatch.setattr(rt, "_send_and_await", _send_and_await)
    monkeypatch.setattr(rt, "send_request", _send_request)
    # ``session/set_config_option`` (codex's permission tier) reads its answer here.
    monkeypatch.setattr(rt, "send_request_for_answer", _answering_send_for_answer())
    monkeypatch.setattr(rt, "send_notification", _send_notification)
    monkeypatch.setattr(AcpSessionHandle, "_wait_for_response", _wait_for_response)
    return rt


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["create", "load"])
@pytest.mark.parametrize("backend", [ACP_BACKEND_KIRO, ACP_BACKEND_CODEX])
async def test_a_shared_runtime_session_names_the_dropped_server_as_failed(
    tmp_path, monkeypatch, dropped_store, agents_dir, notices, backend, path
):
    """kiro, KAS and codex chats run here, never through ``AcpClient``."""
    # The rebuild keeps a dropped server's ``@`` ref (``ResolvedServers.narrowed_away``).
    _write_spec(agents_dir, servers={}, tools=["@p-dead"])
    rt = _shared_runtime(tmp_path, monkeypatch, backend)
    chat = tmp_path / "chat"
    chat.mkdir()

    if path == "create":
        handle = await rt.create_session(cwd=str(chat), agent="kirocrew")
    else:
        handle = await rt.load_session("", "s-1", cwd=str(chat), agent="kirocrew")

    report = handle.mcp_session_report()
    payload = report.payload() or {}
    assert payload["failed"] == ["p-dead"]
    assert payload["failures"]["p-dead"].endswith(
        f"{_MISSING}; restart Kiro Crew if you installed it after the gateway started"
    )
    assert report.crew_left_out == ("p-dead",)
    # Configured, so not also "declared by the agent spec but not configured".
    assert "@p-dead" not in payload["unresolved_refs"]
    chat_runner._notice_crew_left_out_mcp(SimpleNamespace(), SimpleNamespace(), _Provider(report))
    [(_role, text, _cls, kw)] = notices
    assert kw["meta"] == {"kind": "mcp_servers_left_out"}
    assert "p-dead: command not found" in text


# ── Doctor ───────────────────────────────────────────────────────────────────


def test_doctor_names_the_dropped_server_and_counts_an_issue(dropped_store, capsys):
    issues: list[str] = []
    doctor_mcp._doctor_dropped_mcp_servers(issues)
    out = capsys.readouterr().out
    assert "'p-dead' left out of the default agent: command not found" in out
    assert issues == ["1 MCP server(s) left out: command not found"]


@pytest.fixture
def scopes(tmp_path, monkeypatch):
    """The Kiro Crew store and the Kiro global, the scopes ``POST /api/mcp/toggle`` writes."""
    from kiro_crew import mcp_discovery

    store = tmp_path / "crew" / "mcp.json"
    kiro_global = tmp_path / "kiro" / "settings" / "mcp.json"
    for path in (store, kiro_global):
        path.parent.mkdir(parents=True)
    monkeypatch.setattr(
        mcp_discovery, "_MCP_SOURCES", ((store, "kirocrew"), (kiro_global, "kiroGlobal"))
    )
    monkeypatch.setattr(mcp_discovery, "_MCP_JSON_PATHS", None)
    return store, kiro_global


def _write_servers(path, servers: dict) -> None:
    import json

    path.write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")


def test_doctor_leaves_out_a_server_switched_off_since_the_rebuild(dropped_store, scopes, capsys):
    """The toggle writes ``disabled`` into a scope and runs no rebuild, so the record keeps it.

    The MCP page already leaves such a row's note out (``mcp_probe._annotate_agent_drops``).
    The record keeps the raw ``npm:`` name. The toggle writes a bare stub under the alias when
    no file holds the server (``acme-notes``) and keeps the raw key a file already holds
    (``npm:@acme/tasks``); both are matched by alias, as the page matches them.
    """
    store, kiro_global = scopes
    mcp_dropped_servers.record_rebuild_drops(
        {
            "p-dead": _MISSING,
            "p-kept": _MISSING,
            "npm:@acme/notes": _MISSING,
            "npm:@acme/tasks": _MISSING,
        }
    )
    _write_servers(
        kiro_global,
        {
            "p-dead": {"command": _MISSING, "disabled": True},
            "p-kept": {"command": _MISSING, "disabled": False},
            "acme-notes": {"disabled": True},
        },
    )
    _write_servers(store, {"npm:@acme/tasks": {"command": _MISSING, "disabled": True}})

    issues: list[str] = []
    doctor_mcp._doctor_dropped_mcp_servers(issues)
    out = capsys.readouterr().out
    assert "p-dead" not in out and "acme" not in out, out
    assert "'p-kept' left out of the default agent: command not found" in out
    assert issues == ["1 MCP server(s) left out: command not found"]


def test_doctor_is_clean_once_every_dropped_server_is_switched_off(dropped_store, scopes, capsys):
    store, _kiro_global = scopes
    _write_servers(store, {"p-dead": {"command": _MISSING, "disabled": True}})

    issues: list[str] = []
    doctor_mcp._doctor_dropped_mcp_servers(issues)
    out = capsys.readouterr().out
    assert out == (
        "  mcp servers: ✅ every server the latest default-agent rebuild dropped is switched off\n"
    )
    assert issues == []


# ── The session, for a server switched off since the rebuild ─────────────────

_NOT_FOUND = "command not found (install it, or fix the command on the MCP Servers page): "
_RESTART_HINT = "; restart Kiro Crew if you installed it after the gateway started"


@pytest.mark.parametrize("agent", ["kirocrew", "kirocrew-worker"])
def test_the_session_read_leaves_out_a_server_switched_off_since_the_rebuild(
    dropped_store, scopes, agent
):
    """The worker starts without a rebuild, so only this read can leave the server out.

    The same four records as doctor's test above, matched by alias the same way: a
    switch-off in the Kiro global, a ``disabled: false``, the toggle's bare stub under
    the alias, and a raw ``npm:`` key switched off in the Kiro Crew store.
    """
    store, kiro_global = scopes
    mcp_dropped_servers.record_rebuild_drops(
        {
            "p-dead": _MISSING,
            "p-kept": _MISSING,
            "npm:@acme/notes": _MISSING,
            "npm:@acme/tasks": _MISSING,
        }
    )
    _write_servers(
        kiro_global,
        {
            "p-dead": {"command": _MISSING, "disabled": True},
            "p-kept": {"command": _MISSING, "disabled": False},
            "acme-notes": {"disabled": True},
        },
    )
    _write_servers(store, {"npm:@acme/tasks": {"command": _MISSING, "disabled": True}})

    # Still on, so named exactly as it was.
    servers = spec_dropped_servers(agent, {"mcpServers": {}})
    assert [(s.name, s.reason) for s in servers] == [
        ("p-kept", _NOT_FOUND + _MISSING + _RESTART_HINT)
    ]


def test_the_session_read_follows_the_switch_not_the_record(dropped_store, scopes):
    """Each read asks the scopes again: off leaves the server out, on names it again."""
    _store, kiro_global = scopes
    spec = {"mcpServers": {}}

    _write_servers(kiro_global, {"p-dead": {"command": _MISSING, "disabled": True}})
    assert spec_dropped_servers("kirocrew-worker", spec) == ()
    # Switched back on with no rebuild in between: the record is right again.
    _write_servers(kiro_global, {"p-dead": {"command": _MISSING, "disabled": False}})
    assert [s.name for s in spec_dropped_servers("kirocrew-worker", spec)] == ["p-dead"]
    # Removed from every file: no scope switches it off, so it is named as before.
    _write_servers(kiro_global, {})
    assert [s.name for s in spec_dropped_servers("kirocrew-worker", spec)] == ["p-dead"]


def test_a_scope_that_cannot_be_read_switches_nothing_off(dropped_store, scopes):
    """An unparsable MCP config must not hide a server that is still on."""
    store, kiro_global = scopes
    kiro_global.write_text('{"mcpServers": {"p-dead": {"disabled": true}', encoding="utf-8")
    assert [s.name for s in spec_dropped_servers("kirocrew-worker", {})] == ["p-dead"]
    # The other scope is still read.
    _write_servers(store, {"p-dead": {"disabled": True}})
    assert spec_dropped_servers("kirocrew-worker", {}) == ()


@pytest.mark.asyncio
@pytest.mark.parametrize("agent", ["kirocrew", "kirocrew-worker"])
@pytest.mark.parametrize("backend", [ACP_BACKEND_CLAUDE, ACP_BACKEND_KIRO])
async def test_a_session_does_not_name_a_switched_off_server_as_failed(
    tmp_path, monkeypatch, dropped_store, scopes, backend, agent
):
    """What a sub-agent run's first turn is told comes from this report."""
    _store, kiro_global = scopes
    _write_servers(kiro_global, {"p-dead": {"command": _MISSING, "disabled": True}})
    client, _sent = _client(tmp_path, monkeypatch, backend, agent=agent, tools=())
    client._prepare_spawn_workspace()
    client._begin_session_report([])
    client._guard_unresolved_mcp_refs([])

    report = client.mcp_session_report()
    assert (report.payload() or {})["failed"] == []
    assert report.crew_left_out == ()
    assert report.problem_summary() == ""


@pytest.mark.asyncio
async def test_a_session_still_names_the_server_left_on_beside_a_switched_off_one(
    tmp_path, monkeypatch, dropped_store, scopes
):
    _store, kiro_global = scopes
    mcp_dropped_servers.record_rebuild_drops({"p-dead": _MISSING, "p-kept": _MISSING})
    _write_servers(kiro_global, {"p-dead": {"command": _MISSING, "disabled": True}})
    client, _sent = _client(
        tmp_path, monkeypatch, ACP_BACKEND_CLAUDE, agent="kirocrew-worker", tools=("@p-kept",)
    )
    client._prepare_spawn_workspace()
    client._begin_session_report([])
    client._guard_unresolved_mcp_refs([])

    report = client.mcp_session_report()
    payload = report.payload() or {}
    assert payload["failed"] == ["p-kept"]
    assert payload["failures"]["p-kept"] == _NOT_FOUND + _MISSING + _RESTART_HINT
    assert report.crew_left_out == ("p-kept",)
    assert payload["unresolved_refs"] == []
    summary = report.problem_summary()
    assert "failed to start: p-kept (command not found" in summary
    assert "p-dead" not in summary


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["create", "load"])
@pytest.mark.parametrize("backend", [ACP_BACKEND_KIRO, ACP_BACKEND_CODEX])
async def test_a_shared_runtime_session_does_not_name_a_switched_off_server(
    tmp_path, monkeypatch, dropped_store, scopes, agents_dir, notices, backend, path
):
    _store, kiro_global = scopes
    _write_servers(kiro_global, {"p-dead": {"command": _MISSING, "disabled": True}})
    _write_spec(agents_dir, servers={}, tools=[])
    rt = _shared_runtime(tmp_path, monkeypatch, backend)
    chat = tmp_path / "chat"
    chat.mkdir()

    if path == "create":
        handle = await rt.create_session(cwd=str(chat), agent="kirocrew")
    else:
        handle = await rt.load_session("", "s-1", cwd=str(chat), agent="kirocrew")

    report = handle.mcp_session_report()
    assert (report.payload() or {})["failed"] == []
    assert report.crew_left_out == ()
    assert report.problem_summary() == ""
    chat_runner._notice_crew_left_out_mcp(SimpleNamespace(), SimpleNamespace(), _Provider(report))
    assert notices == []


def test_a_server_the_user_turned_off_is_not_reported_as_left_out(
    tmp_path, monkeypatch, notices, capsys, _floor_monkeypatch
):
    """A muted server whose command is missing was never meant to launch.

    Resolution skips one turned off in a source scope, and the writer skips one
    turned off only in the agent's own spec (``off-local``). Muted in any scope
    wins: here ``off-kiro`` is turned off in the Kiro global only, while the
    dashboard store keeps an entry of the same name without the flag, as
    ``POST /api/mcp/toggle`` leaves it.
    """
    from mcp_merge_helpers import bundled_defaults, run_install_mcp_merge

    from kiro_crew.kiro_cli import SPEC_PERMISSIONS_MIN_VERSION

    _floor_monkeypatch.setattr(
        "kiro_crew.kiro_cli.installed_kiro_cli_version", lambda: SPEC_PERMISSIONS_MIN_VERSION
    )
    monkeypatch.setenv("PATH", "/usr/bin")
    missing = {"on-missing", "off-missing", "off-kiro", "off-local"}
    # An agent-local server, in the existing spec only and in no source scope.
    import json

    from kiro_crew.agent_files import AGENT_FILENAME

    kiro_dir = tmp_path / "kiro_agents"
    kiro_dir.mkdir()
    (kiro_dir / AGENT_FILENAME).write_text(
        json.dumps({"mcpServers": {"off-local": {"command": "off-local", "disabled": True}}}),
        encoding="utf-8",
    )
    run_install_mcp_merge(
        tmp_path,
        bundled_defaults(tmp_path),
        cc_servers={},
        kiro_servers={
            "on-missing": {"command": "on-missing"},
            "off-missing": {"command": "off-missing", "disabled": True},
            "off-kiro": {"command": "off-kiro", "disabled": True},
        },
        kirocrew_servers={"off-kiro": {"command": "off-kiro"}},
        which_side_effect=lambda c, **kw: None if c in missing else c,
    )

    # Only the server the user left on is in the record and the session's read.
    assert set(mcp_dropped_servers.load_dropped()) == {"on-missing"}
    dropped = spec_dropped_servers("kirocrew", {"mcpServers": {}})
    assert [s.name for s in dropped] == ["on-missing"]

    report = McpSessionReport()
    report.begin_session([])
    record_pruned(report, dropped, 0)
    chat_runner._notice_crew_left_out_mcp(SimpleNamespace(), SimpleNamespace(), _Provider(report))
    [(_role, text, _cls, _kw)] = notices
    assert "on-missing" in text
    assert "off-" not in text

    issues: list[str] = []
    doctor_mcp._doctor_dropped_mcp_servers(issues)
    out = capsys.readouterr().out
    assert "off-" not in out
    assert issues == ["1 MCP server(s) left out: command not found"]


def test_a_mute_the_user_did_not_write_does_not_hide_a_drop(
    tmp_path, monkeypatch, _floor_monkeypatch
):
    """Only the user's own mute keeps a missing command out of the record.

    ``back-on`` still carries a mute in the agent's spec while its source has
    turned it on. ``held`` is agent-local and carries the rebuild's own withheld
    mute, which resolution lifts.
    """
    import json

    from mcp_merge_helpers import bundled_defaults, run_install_mcp_merge

    from kiro_crew.agent_files import AGENT_FILENAME
    from kiro_crew.kiro_cli import SPEC_PERMISSIONS_MIN_VERSION
    from kiro_crew.mcp_provenance import WITHHELD_KEY

    _floor_monkeypatch.setattr(
        "kiro_crew.kiro_cli.installed_kiro_cli_version", lambda: SPEC_PERMISSIONS_MIN_VERSION
    )
    monkeypatch.setenv("PATH", "/usr/bin")
    kiro_dir = tmp_path / "kiro_agents"
    kiro_dir.mkdir()
    (kiro_dir / AGENT_FILENAME).write_text(
        json.dumps(
            {
                "mcpServers": {
                    "back-on": {"command": "back-on", "disabled": True},
                    "held": {"command": "held", "disabled": True, WITHHELD_KEY: True},
                }
            }
        ),
        encoding="utf-8",
    )
    run_install_mcp_merge(
        tmp_path,
        bundled_defaults(tmp_path),
        cc_servers={},
        kiro_servers={"back-on": {"command": "back-on"}},
        kirocrew_servers={},
        which_side_effect=lambda c, **kw: None if c in {"back-on", "held"} else c,
    )

    assert set(mcp_dropped_servers.load_dropped()) == {"back-on", "held"}


def test_doctor_is_clean_without_a_drop(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(mcp_dropped_servers, "store_path", lambda: tmp_path / "absent.json")
    issues: list[str] = []
    doctor_mcp._doctor_dropped_mcp_servers(issues)
    assert "✅" in capsys.readouterr().out
    assert issues == []
