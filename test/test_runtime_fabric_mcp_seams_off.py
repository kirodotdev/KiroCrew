"""Switch-off pins for the MCP-selection lane's seams: off is main's answer.

Each test runs with ``KIROCREW_RUNTIME_FABRIC=0`` and pins the value main
(41b3bb88f3c) gives, so a seam whose switch read is lost (forced on) turns red here.
"""

from __future__ import annotations

import asyncio

import pytest

from kiro_crew.execution_context import ExecutionContext, MemoryStoreRef


@pytest.fixture(autouse=True)
def _switch_off(_floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")


def test_off_a_childs_server_list_reads_no_spec(monkeypatch):
    """Main has no ``mcp_servers`` on a child: off, a list sent anyway changes nothing
    and no spec is read for it (a stale spec would otherwise refuse the create)."""
    from kiro_crew import fabric_worker_mcp_servers as worker_mcp_servers

    def no_read(*args, **kwargs):
        raise AssertionError("a spec was read with the switch off")

    monkeypatch.setattr(worker_mcp_servers, "_child_spec", no_read)
    record = ExecutionContext(None, MemoryStoreRef("default"), "template", "kirocrew-worker")
    out = asyncio.run(
        worker_mcp_servers.mcp_selection_for_child(["slack"], record, None, None, None, "kas", None)
    )
    assert out == (record, {})


# The seams below had no off pin a mutation could turn red (the check's S3). Each pins
# main's answer; forcing that seam's ``runtime_fabric_on()`` to True turns it red.


def test_off_a_kas_builtin_keeps_the_process_folder_as_its_anchor():
    """Main judges every relative path against the process folder: no session anchor."""
    from kiro_crew.hook_runtime.tool_identity import ToolCall

    call = ToolCall(
        title="Read File",
        kas_builtin_ids=("read",),
        identity_trusted=True,
        spec_write_cwd="/srv/session-folder",
    )
    assert call.path_base_dir is None


def test_off_the_worker_lookup_asks_mains_catalog_question(monkeypatch):
    """Main: ``lookup(spec, query)``, with no server list of the caller's narrowing."""
    from types import SimpleNamespace

    from kiro_crew import mate_capability_catalog
    from kiro_crew.agent_sdk import worker_session_spec as wss
    from kiro_crew.dashboard.handlers import worker_capabilities as wc

    asked: list[tuple] = []
    monkeypatch.setattr(wc, "_own_worker_member", lambda *a: None)
    monkeypatch.setattr(wc, "_spec_agent", lambda name, project: name)
    monkeypatch.setattr(wss, "worker_session_spec", lambda *a: {"mcpServers": {"slack": {}}})
    monkeypatch.setattr(
        mate_capability_catalog, "lookup", lambda *a, **kw: asked.append((a, kw)) or {}
    )
    slot = SimpleNamespace(agent="kirocrew-worker", project="")
    assert wc._answer(slot, "kirocrew-worker", "slack", False) == {"agent": "kirocrew-worker"}
    assert asked == [(({"mcpServers": {"slack": {}}}, "slack"), {})]


def test_off_a_member_mount_carries_no_fabric_env(monkeypatch):
    """Main's member mount env: the session key and the bound port, nothing else."""
    from kiro_crew import agent
    from kiro_crew.members_parts import member_sessions

    monkeypatch.setattr(agent, "_kirocrew_mcp_invocation", lambda inv: ("crew", ["mcp", inv]))
    monkeypatch.setattr(agent, "_managed_mcp_env", lambda: {})
    monkeypatch.setenv("KIROCREW_BOUND_PORT", "7777")
    element = member_sessions._member_session_element("kirocrew-core", "core", "member:a", "")
    assert element is not None
    assert [e["name"] for e in element["env"]] == ["KIROCREW_SESSION_KEY", "KIROCREW_BOUND_PORT"]


def test_off_file_send_takes_a_relative_path_as_main_does(tmp_path, monkeypatch):
    """Main has no absolute-path refusal: a relative path is read like any other."""
    from kiro_crew.mcp_tools import messaging

    monkeypatch.chdir(tmp_path)
    out = messaging.file_send("file_send", {"path": "missing.txt"})
    assert "pass an absolute path" not in out


def test_off_a_workflow_reply_names_no_withheld_server():
    from kiro_crew.mcp_tools import workflows

    assert workflows._step_receipt({"mcp_servers_left_out": ["slack"]}) == ""


def test_off_the_gateway_registers_mains_routes_only():
    """Main has no batch dispatch, no work_grant_mcp route and no ask watch."""
    from aiohttp import web

    from kiro_crew.dashboard import server  # noqa: F401 - the facade the routes read
    from kiro_crew.dashboard.server_runtime import mcp_routes

    app = web.Application()
    mcp_routes._register_mcp_routes(app)
    paths = {r.resource.canonical for r in app.router.routes() if r.resource is not None}
    fabric_paths = {
        "/api/work-ledger/dispatch",
        "/api/work-ledger/grant-mcp",
        "/api/agent-ask/watch",
    }
    assert paths & fabric_paths == set()
    assert "/api/work-ledger/record" in paths


def test_off_a_parked_ask_waits_as_mains_class():
    from kiro_crew.mcp_tools import control

    step = control._await_ask_outcome("dashboard:s", "ask-1", confirmed=True)
    assert type(step) is control._AskStep


def test_off_a_parked_browser_call_waits_as_mains_class():
    from kiro_crew.mcp_tools import browser

    wait = browser._card_wait(
        "js", {}, 200, {"code": "needs_approval", "ask_id": "ask-1"}, "body", "h", 5.0
    )
    assert type(wait) is browser._CardWait


def test_off_task_run_sends_and_answers_as_main(monkeypatch):
    """Main's body has no ``mcp_servers`` and main's reply no left-out line."""
    from kiro_crew import mcp_core
    from kiro_crew.mcp_tools import control

    sent: list[dict] = []
    monkeypatch.setattr(mcp_core, "_resolve_session_key", lambda: "dashboard:s")
    monkeypatch.setattr(
        mcp_core,
        "_post",
        lambda path, body: sent.append(body) or {"mcp_servers_left_out": ["slack"]},
    )
    out = control.task_run("task_run", {"spec": "do x", "name": "job"})
    assert out == "Task runner started: job"
    assert sent == [{"spec": "do x", "name": "job", "source": "mcp", "memory_default": True}]
