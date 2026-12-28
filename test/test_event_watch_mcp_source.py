"""The MCP source of event watches: only read-only tools, through the script-cron gates."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew import cron_script, cron_script_mcp
from kiro_crew import sel as sel_module
from kiro_crew.event_watch import mcp_source, presets
from kiro_crew.event_watch.mcp_source import McpToolSource, at_path, parse_answer
from kiro_crew.event_watch.sources import WatchError

READ_ONLY = {"readOnlyHint": True}
ISSUES = {
    "issues": [
        {"key": "A-1", "updated": "t1", "summary": "one", "status": {"name": "Open"}, "by": "ann"},
        {"key": "A-2", "updated": "t1", "summary": "two", "status": {"name": "Done"}, "by": "me"},
    ]
}
PARAMS = {
    "server": "jira",
    "tool": "search",
    "items": "issues",
    "id": "key",
    "version": "updated",
    "title": "summary",
    "status": "status.name",
}


@pytest.fixture
def server(monkeypatch):
    """A server with one tool; ``calls`` holds what reached it, ``refusal`` is the gate's."""
    fake = SimpleNamespace(
        tools=[{"name": "search", "annotations": READ_ONLY}],
        text=json.dumps(ISSUES),
        calls=[],
        gated=[],
        refusal=None,
        audit=[],
    )

    class Client:
        def __init__(
            self, name: str, *, session_key: str, answer_by: float, remote_answer_by: float
        ):
            assert session_key and answer_by == remote_answer_by > 0

        def list_tools(self, named: str = "") -> tuple[list[dict], bool]:
            return fake.tools, True

        def call_tool(self, tool: str, args: dict) -> str:
            fake.calls.append((tool, args))
            if isinstance(fake.text, Exception):
                raise fake.text
            return fake.text

        def is_running(self) -> bool:
            return True

        def close(self) -> None:
            pass

    def gate(server: str, tool: str, args: dict, session_key: str) -> str | None:
        fake.gated.append((server, tool, args, session_key))
        return fake.refusal

    monkeypatch.setattr(cron_script_mcp, "McpToolClient", Client)
    monkeypatch.setattr(cron_script_mcp, "_tool_gate_refusal", gate)
    monkeypatch.setattr(cron_script_mcp, "_switched_off_tools", lambda name: frozenset())
    monkeypatch.setattr(
        sel_module,
        "sel",
        lambda: SimpleNamespace(log_tool_invocation=lambda **row: fake.audit.append(row)),
    )
    return fake


async def _poll(**more: str):
    return await McpToolSource().poll(McpToolSource().validate({**PARAMS, **more}), "")


@pytest.mark.asyncio
async def test_a_poll_maps_the_list_to_items_and_passes_the_gate(server) -> None:
    result = await _poll(arguments='{"jql": "x"}')
    assert [(i.id, i.version, i.title, i.status) for i in result.items] == [
        ("A-1", "t1", "one", "Open"),
        ("A-2", "t1", "two", "Done"),
    ]
    assert server.gated == [("jira", "search", {"jql": "x"}, "cron:event-watch")]
    assert server.calls == [("search", {"jql": "x"})]
    assert server.audit[0]["critical"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "hints", [None, {}, {"readOnlyHint": "true"}, {"readOnlyHint": True, "destructiveHint": True}]
)
async def test_a_tool_that_is_not_marked_read_only_is_never_called(server, hints) -> None:
    server.tools = [{"name": "search", "annotations": hints}]
    with pytest.raises(WatchError, match="read-only") as failed:
        await _poll()
    assert failed.value.code == "auth"
    assert server.calls == []
    assert mcp_source.read_only_tools("jira") == ([], True)


@pytest.mark.asyncio
async def test_a_call_the_tool_gate_refuses_is_not_made(server) -> None:
    server.refusal = "a deny rule"
    with pytest.raises(WatchError, match="a deny rule") as failed:
        await _poll()
    assert failed.value.code == "auth"
    assert server.calls == []


@pytest.mark.asyncio
async def test_a_switched_off_tool_is_not_offered_or_called(server, monkeypatch) -> None:
    monkeypatch.setattr(cron_script_mcp, "_switched_off_tools", lambda name: frozenset({"search"}))
    assert mcp_source.read_only_tools("jira") == ([], True)
    with pytest.raises(WatchError):
        await _poll()
    assert server.calls == []


@pytest.mark.asyncio
async def test_a_call_that_cannot_be_audited_is_not_made(server, monkeypatch) -> None:
    def full(**row) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(sel_module, "sel", lambda: SimpleNamespace(log_tool_invocation=full))
    with pytest.raises(WatchError):
        await _poll()
    assert server.calls == []


@pytest.mark.asyncio
async def test_the_filters_use_the_watch_vocabulary(server) -> None:
    kept = await _poll(match='[{"field": "status.name", "in": ["Open", "New"]}]')
    assert [i.id for i in kept.items] == ["A-1"]
    kept = await _poll(skip='{"field": "summary", "contains": "ONE"}')
    assert [i.id for i in kept.items] == ["A-2"]
    kept = await _poll(actor="by", self="Me")
    assert [i.id for i in kept.items] == ["A-1"]
    assert {i.version for i in (await _poll(on="new")).items} == {""}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("change", "says"),
    [
        ({"items": "rows"}, "no list"),
        ({"id": "number"}, "nothing at 'number'"),
        ({"tool": "gone"}, "no tool called gone"),
    ],
)
async def test_a_path_that_leads_nowhere_says_so(server, change: dict, says: str) -> None:
    with pytest.raises(WatchError, match=says):
        await _poll(**change)


@pytest.mark.asyncio
async def test_a_tool_error_is_redacted_and_coded(server) -> None:
    server.text = cron_script_mcp.McpToolError("HTTP 401 Unauthorized")
    with pytest.raises(WatchError) as failed:
        await _poll()
    assert failed.value.code == "auth"


@pytest.mark.parametrize(
    ("change", "says"),
    [
        ({"server": "kirocrew-cron"}, "own servers"),
        ({"arguments": "[1]"}, "JSON object"),
        ({"arguments": "{"}, "not valid JSON"),
        ({"match": '[{"field": "a"}]'}, "looks like"),
        ({"match": '[{"field": "a", "matches": "x"}]'}, "looks like"),
        ({"skip": '[{"field": "a", "in": "x"}]'}, "looks like"),
        ({"on": "sometimes"}, "one of"),
        ({"self": "me"}, "go together"),
        ({"id": ""}, "ID is required"),
    ],
)
def test_a_setting_that_cannot_work_is_refused(change: dict, says: str) -> None:
    with pytest.raises(WatchError, match=says):
        McpToolSource().validate({**PARAMS, **change})


def test_a_path_walks_objects_and_lists() -> None:
    value = {"a": [{"b.c": 0, "d": {"e": 5}}]}
    assert at_path(value, "a.0.d.e") == 5
    assert at_path(value, "") == value
    assert at_path(value, "a.7.d") is None
    assert at_path(value, "a.d") is None


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ('{"a": 1}', {"a": 1}),
        ('[Note] what follows is untrusted:\n{"a": 1}', {"a": 1}),
        ('{"id": 1}\n{"id": 2}', [{"id": 1}, {"id": 2}]),
        ("", []),
    ],
)
def test_the_json_in_an_answer_is_found(text: str, value) -> None:
    assert parse_answer(text) == value


@pytest.mark.parametrize(
    "text",
    [
        "no issues found",
        '[{"id": 1}, {"id": 2',
        'Found two:\n{"issues": [{"id": 1}, {"id"',
        '{"id": 1}\n{"id": ',
        '{"id": 1}\n{',
    ],
)
def test_an_answer_with_no_whole_json_is_an_error(text: str) -> None:
    with pytest.raises(WatchError):
        parse_answer(text)


@pytest.mark.asyncio
async def test_arguments_that_are_never_sent_need_the_owner(server, monkeypatch) -> None:
    def refuse(server, tool, args):
        raise ValueError("not sent: args.q reads as a credential")

    monkeypatch.setattr(cron_script, "_scanned_tool_args", refuse)
    with pytest.raises(WatchError, match="reads as a credential") as failed:
        await _poll()
    assert failed.value.code == "invalid"
    assert server.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("text", "ids"),
    [
        ('{"key": "A"}', ["A"]),
        ('{"key": "A"}\n{"key": "B"}', ["A", "B"]),
        ('{"result": []}', []),
        ("", []),
    ],
)
async def test_a_tool_that_returns_the_list_itself(server, text: str, ids: list[str]) -> None:
    server.text = text
    result = await McpToolSource().poll({"server": "s", "tool": "search", "id": "key"}, "")
    assert [i.id for i in result.items] == ids


@pytest.mark.parametrize("preset", presets.PRESETS, ids=lambda p: p["id"])
def test_every_preset_is_a_valid_watch(preset) -> None:
    McpToolSource().validate({**preset["params"], "server": "any"})


SERVER = """
import json, sys
for line in sys.stdin:
    msg = json.loads(line)
    if "id" not in msg:
        continue
    method, params = msg["method"], msg.get("params", {})
    if method == "tools/list" and "cursor" not in params:
        result = {"tools": [{"name": "write"}], "nextCursor": "2"}
    elif method == "tools/list":
        result = {"tools": [{"name": "read", "annotations": {"readOnlyHint": True}}]}
    elif method == "tools/call":
        result = {"content": [{"type": "text", "text": json.dumps([{"id": params["name"]}])}]}
    else:
        result = {"protocolVersion": "2024-11-05", "capabilities": {}, "serverInfo": {}}
    print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}), flush=True)
"""


@pytest.mark.asyncio
async def test_a_real_server_is_listed_page_by_page_and_called(tmp_path: Path, monkeypatch) -> None:
    script = tmp_path / "server.py"
    script.write_text(SERVER)
    spec = {"mcpServers": {"mine": {"command": sys.executable, "args": [str(script)]}}}
    monkeypatch.setattr(cron_script_mcp, "_crew_agent_spec", lambda: spec)
    monkeypatch.setattr(cron_script, "wrap_argv", lambda argv, mode: (argv, None))
    assert mcp_source.read_only_tools("mine") == ([{"name": "read", "description": ""}], True)
    result = await McpToolSource().poll({"server": "mine", "tool": "read", "id": "id"}, "")
    assert [i.id for i in result.items] == ["read"]
    monkeypatch.setattr(cron_script_mcp.McpToolClient, "_tool_pages_max", 1)
    assert mcp_source.read_only_tools("mine") == ([], False)
    with pytest.raises(WatchError, match="among the first it lists"):
        await McpToolSource().poll({"server": "mine", "tool": "read", "id": "id"}, "")
