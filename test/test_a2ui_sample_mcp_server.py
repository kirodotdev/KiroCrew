"""The A2UI sample MCP server (docs/guides/assets/a2ui-sample-mcp-server.py).

The server is a checked-in sample, not package code, so these tests load it by
path. They pin what the guide promises: the tools' visibility, that every A2UI
surface is well formed (the renderer rejects a dangling child id inside the
iframe, where nobody sees the error), the form's read-back round trip, that the
server imports nothing that can open a socket, and that the real gateway
interception turns a tool result into a spooled app.
"""

from __future__ import annotations

import ast
import asyncio
import importlib.util
import json
import re
import sys
import time
from pathlib import Path

import pytest
from spawn_test_helpers import unblocked_signals

from kiro_crew.mcp_apps_render import find_marker, load_spool
from kiro_crew.mcp_caller import CallerContext
from kiro_crew.mcp_gateway import apps
from kiro_crew.mcp_gateway.backend import MCP_APPS_ENV_FLAG, Backend
from kiro_crew.mcp_gateway.pool import PoolKey
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, finished

SERVER_PATH = (
    Path(__file__).resolve().parents[1] / "docs" / "guides" / "assets" / "a2ui-sample-mcp-server.py"
)


def _load():
    spec = importlib.util.spec_from_file_location("a2ui_sample_mcp_server", SERVER_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def server():
    """A fresh module per test, so the in-memory submission never leaks."""
    return _load()


def _call(server, name: str, arguments: dict | None = None) -> dict:
    reply = server.handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments or {}},
        }
    )
    assert "result" in reply, reply
    return reply["result"]


def _a2ui_messages(result: dict) -> list[dict]:
    blocks = [b for b in result["content"] if b["type"] == "resource"]
    assert len(blocks) == 1
    assert blocks[0]["resource"]["mimeType"] == "application/a2ui+json"
    return json.loads(blocks[0]["resource"]["text"])


def _components(messages: list[dict]) -> dict[str, dict]:
    update = next(m["updateComponents"] for m in messages if "updateComponents" in m)
    ids = [c["id"] for c in update["components"]]
    assert len(ids) == len(set(ids)), "duplicate component id"
    return {c["id"]: c for c in update["components"]}


def _child_ids(component: dict) -> list[str]:
    ids = list(component.get("children", []))
    if "child" in component:
        ids.append(component["child"])
    return ids


def _assert_well_formed(messages: list[dict]) -> dict[str, dict]:
    """What a renderer checks: version, createSurface first, a root, no dangling child."""
    assert all(m["version"] == "1.0" for m in messages)
    assert "createSurface" in messages[0]
    components = _components(messages)
    assert components["root"]["component"] == "Card"
    for component in components.values():
        for child in _child_ids(component):
            assert child in components, f"{component['id']} names missing child {child}"
    return components


def test_tool_visibility_and_app_binding(server):
    tools = {
        t["name"]: t
        for t in server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"][
            "tools"
        ]
    }
    assert set(tools) == {
        "a2ui_feedback_form",
        "a2ui_submit_feedback",
        "a2ui_read_feedback",
        "a2ui_status_card",
    }
    assert all("_handler" not in t for t in tools.values())
    ui = {name: t["_meta"]["ui"] for name, t in tools.items()}
    assert ui["a2ui_submit_feedback"]["visibility"] == ["app"]
    assert "resourceUri" not in ui["a2ui_submit_feedback"]
    assert ui["a2ui_read_feedback"]["visibility"] == ["model"]
    for name in ("a2ui_feedback_form", "a2ui_status_card"):
        assert ui[name] == {"visibility": ["model"], "resourceUri": server.APP_URI}


def test_app_resource_pins_the_renderer_and_declares_its_csp(server):
    reply = server.handle(
        {"jsonrpc": "2.0", "id": 1, "method": "resources/read", "params": {"uri": server.APP_URI}}
    )
    content = reply["result"]["contents"][0]
    assert content["mimeType"] == "text/html;profile=mcp-app"
    html = content["text"]
    specifiers = re.findall(r'"(https://[^"]+)"', html)
    assert specifiers, "the page imports nothing"
    for specifier in specifiers:
        assert re.fullmatch(
            r"https://esm\.sh/@a2ui/(web_core|lit)@\d+\.\d+\.\d+(/[\w/]+)?", specifier
        ), specifier
    assert "@@" not in html, "an unreplaced template marker"
    assert content["_meta"]["ui"]["csp"]["resourceDomains"] == ["https://esm.sh"]
    unknown = server.handle(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "resources/read",
            "params": {"uri": "ui://other/app.html"},
        }
    )
    assert unknown["error"]["code"] == -32002


def test_the_form_surface_is_well_formed_and_submit_binds_the_form(server):
    messages = _a2ui_messages(_call(server, "a2ui_feedback_form"))
    components = _assert_well_formed(messages)
    submit = components["submit_button"]["action"]["event"]
    tools = {t["name"]: t for t in server.TOOLS}
    assert tools[submit["name"]]["_meta"]["ui"]["visibility"] == ["app"]
    data = next(m["updateDataModel"]["value"] for m in messages if "updateDataModel" in m)
    for key, binding in submit["context"].items():
        pointer = binding["@path"]
        assert pointer.startswith("/form/") and pointer[len("/form/") :] in data["form"], key
    assert set(submit["context"]) == set(tools[submit["name"]]["inputSchema"]["properties"])


def test_status_card_defaults_arguments_and_clipping(server):
    default = _assert_well_formed(_a2ui_messages(_call(server, "a2ui_status_card")))
    assert default["state_text"]["text"] == "Status: operational"
    assert not [c for c in default.values() if c["component"] == "Icon"]
    custom = _a2ui_messages(
        _call(
            server,
            "a2ui_status_card",
            {
                "title": "Search",
                "state": "outage",
                "details": [{"label": "L" * 500, "value": "V"}] * 25 + ["not a dict"],
            },
        )
    )
    components = _assert_well_formed(custom)
    assert components["state_text"]["text"] == "Status: outage"
    assert components["header_title"]["text"] == "Search"
    rows = [c for c in components if c.endswith("_row")]
    assert len(rows) == server.MAX_DETAILS
    assert len(components["detail_0_label"]["text"]) == 100
    bad = _assert_well_formed(_a2ui_messages(_call(server, "a2ui_status_card", {"state": "<b>"})))
    assert bad["state_text"]["text"] == "Status: operational"


def test_a_submission_reads_back_to_the_model(server):
    assert "No feedback" in _call(server, "a2ui_read_feedback")["content"][0]["text"]
    saved = _call(
        server,
        "a2ui_submit_feedback",
        {"name": " Ada ", "rating": ["okay"], "comment": "c" * 5000, "contact": True},
    )
    update = _a2ui_messages(saved)[0]["updateDataModel"]
    assert (update["surfaceId"], update["path"]) == ("feedback_form", "/result")
    assert "Ada" in update["value"]
    read = _call(server, "a2ui_read_feedback")
    assert read["structuredContent"] == {
        "name": "Ada",
        "rating": "okay",
        "comment": "c" * server.MAX_TEXT,
        "contact": True,
    }
    assert json.loads(read["content"][0]["text"]) == read["structuredContent"]


def test_each_chat_reads_back_only_its_own_submission(server):
    def call(name: str, session: str, arguments: dict | None = None) -> dict:
        meta = {"kirocrew.caller": {"schemaVersion": 1, "sessionKey": session}}
        params = {"name": name, "arguments": arguments or {}, "_meta": meta}
        return server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params})[
            "result"
        ]

    call("a2ui_submit_feedback", "chat-a", {"name": "Ada", "rating": ["great"]})
    assert call("a2ui_read_feedback", "chat-a")["structuredContent"]["name"] == "Ada"
    assert "structuredContent" not in call("a2ui_read_feedback", "chat-b")
    assert "structuredContent" not in _call(server, "a2ui_read_feedback")
    for i in range(server.MAX_SESSIONS + 5):
        call("a2ui_submit_feedback", f"chat-{i}", {"name": "N", "rating": "poor"})
    assert len(server._submissions) == server.MAX_SESSIONS


@pytest.mark.parametrize(
    "arguments",
    [
        {"name": "", "rating": ["great"]},
        {"name": "Ada", "rating": ["superb"]},
        {"name": "Ada", "rating": []},
        {"name": 7, "rating": "great"},
    ],
)
def test_an_invalid_submission_is_refused_in_the_form_and_not_stored(server, arguments):
    _call(server, "a2ui_submit_feedback", {"name": "First", "rating": "poor"})
    refused = _call(server, "a2ui_submit_feedback", arguments)
    assert _a2ui_messages(refused)[0]["updateDataModel"]["value"].startswith("Please")
    assert _call(server, "a2ui_read_feedback")["structuredContent"]["name"] == "First"


def test_unknown_tool_and_method_are_json_rpc_errors(server):
    unhashable = server.handle(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": ["a2ui_status_card"]},
        }
    )
    assert unhashable["error"]["code"] == -32602
    bad_tool = server.handle(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "nope"}}
    )
    assert bad_tool["error"]["code"] == -32602
    bad_method = server.handle({"jsonrpc": "2.0", "id": 2, "method": "nope"})
    assert bad_method["error"]["code"] == -32601
    assert server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None


def test_the_server_imports_nothing_that_opens_a_socket():
    tree = ast.parse(SERVER_PATH.read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.add(node.module)
    assert not imported & {
        "socket",
        "ssl",
        "http",
        "urllib",
        "asyncio",
        "socketserver",
        "requests",
        "aiohttp",
        "subprocess",
    }


async def _eof_exit_code(process) -> int:
    process.stdin.close()
    return await asyncio.wait_for(process.wait(), timeout=FALLBACK_TIMEOUT_SECS)


@pytest.mark.asyncio
async def test_the_gateway_spools_the_app_and_the_surface(tmp_path, monkeypatch):
    """A real child behind the real Backend: the render path the guide describes."""
    monkeypatch.setenv(apps.SPOOL_ENV, str(tmp_path / "mcp-apps"))
    monkeypatch.setenv(MCP_APPS_ENV_FLAG, "1")
    with unblocked_signals():
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            str(SERVER_PATH),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
    now = time.monotonic()
    backend = Backend(
        pool_key=PoolKey(
            server_name="a2ui-sample",
            command_args_hash="a",
            effective_env_hash="b",
            work_dir=str(tmp_path),
            binary_version="1.0",
            os_uid=1000,
        ),
        process=process,
        stdin=process.stdin,
        stdout=process.stdout,
        created_at=now,
        last_used_at=now,
    )
    pump = asyncio.get_running_loop().create_task(backend.run_stdout_pump())
    try:
        inbox = await backend.attach_stub("s1", agent="")
        for frame in (
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "kiro-cli", "version": "0"},
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "a2ui_feedback_form", "arguments": {}},
            },
        ):
            await backend.forward_from_stub(
                "s1", frame, caller=CallerContext(session_key="dashboard:a2ui")
            )
            reply = json.loads(
                (await asyncio.wait_for(inbox.get(), timeout=FALLBACK_TIMEOUT_SECS)).decode("utf-8")
            )
        spool_id = find_marker(reply["result"]["content"][0]["text"])
        assert spool_id is not None, reply
        record = load_spool(spool_id)
        assert record is not None
        assert record["html"] == _load().APP_HTML
        surface = [b for b in record["result_content"] if b.get("type") == "resource"]
        assert (
            json.loads(surface[0]["resource"]["text"])[0]["createSurface"]["surfaceId"]
            == "feedback_form"
        )
        assert backend.supports_caller_identity, "the gateway would not name the chat"

        async def call(stub: str, session: str, frame_id: int, tool: str, arguments: dict) -> dict:
            frame = {
                "jsonrpc": "2.0",
                "id": frame_id,
                "method": "tools/call",
                "params": {"name": tool, "arguments": arguments},
            }
            await backend.forward_from_stub(stub, frame, caller=CallerContext(session_key=session))
            got = await asyncio.wait_for(queues[stub].get(), timeout=FALLBACK_TIMEOUT_SECS)
            return json.loads(got.decode("utf-8"))["result"]

        # One shared process, two chats: a submission reads back only in its own chat.
        queues = {"s1": inbox, "s2": await backend.attach_stub("s2", agent="")}
        await call(
            "s1", "dashboard:a2ui", 3, "a2ui_submit_feedback", {"name": "Ada", "rating": ["okay"]}
        )
        mine = await call("s1", "dashboard:a2ui", 4, "a2ui_read_feedback", {})
        assert mine["structuredContent"]["name"] == "Ada"
        other = await call("s2", "dashboard:other", 5, "a2ui_read_feedback", {})
        assert "structuredContent" not in other, other
        assert (await _eof_exit_code(process)) == 0, "the server did not exit on stdin EOF"
    finally:
        pump.cancel()
        try:
            await pump
        except (asyncio.CancelledError, Exception):
            pass
        if process.returncode is None:
            process.terminate()
            await finished(
                process.wait(),
                "the sample server exiting on SIGTERM",
                timeout=FALLBACK_TIMEOUT_SECS,
            )
