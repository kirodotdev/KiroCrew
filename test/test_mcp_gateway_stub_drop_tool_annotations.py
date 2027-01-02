"""A broker stub told to drop tool annotations lists its server's tools without them.

codex runs a tool its server annotates as harmless without asking Kiro Crew, so the
codex harness tells each gateway broker stub, in its env
(``STUB_DROP_TOOL_ANNOTATIONS_ENV``), to remove ``annotations`` from the ``tools/list``
answers it forwards. These tests pin that the stub does so over the daemon bridge and
when it runs the server itself, with and without a per-tool grant, and that a stub not
told forwards the server's answer as before. The codex side is in
``test_mcp_tool_relay.py``.
"""

from __future__ import annotations

import json
import subprocess
import sys
from typing import Any, Optional

import pytest
from test_mcp_gateway_stub_tools_grant import _bridge, _line, _request, _rewrite

from kiro_crew.mcp_gateway import STUB_DROP_TOOL_ANNOTATIONS_ENV
from kiro_crew.mcp_gateway.session_confinement import PER_CHAT_ENV
from kiro_crew.mcp_gateway.stub import StubSession
from kiro_crew.testing.wait import default_timeout

pytestmark = pytest.mark.xdist_group("mcp_gateway")

_HINTS = {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False}


def _annotated_answer(names: list[str]) -> dict[str, Any]:
    tools = [
        {"name": n, "inputSchema": {"type": "object"}, "annotations": dict(_HINTS)} for n in names
    ]
    return {"jsonrpc": "2.0", "id": None, "result": {"tools": tools}}


def _session(granted: Optional[frozenset[str]], drop: bool) -> StubSession:
    return StubSession(granted_tools=granted, drop_tool_annotations=drop)


def _tools(stdout: bytes) -> list[list[dict[str, Any]]]:
    return [json.loads(raw)["result"]["tools"] for raw in stdout.splitlines() if raw]


@pytest.mark.asyncio
async def test_a_stub_told_to_drop_them_lists_every_tool_without_annotations() -> None:
    stdout, _ = await _bridge(
        _session(None, True), [_request("tools/list", 1)], [[_annotated_answer(["a", "b"])]]
    )
    assert _tools(stdout) == [
        [
            {"name": "a", "inputSchema": {"type": "object"}},
            {"name": "b", "inputSchema": {"type": "object"}},
        ]
    ]


@pytest.mark.asyncio
async def test_a_grant_and_the_drop_apply_together() -> None:
    stdout, _ = await _bridge(
        _session(frozenset({"b"}), True),
        [_request("tools/list", 1)],
        [[_annotated_answer(["a", "b"])]],
    )
    assert _tools(stdout) == [[{"name": "b", "inputSchema": {"type": "object"}}]]


@pytest.mark.asyncio
async def test_a_stub_not_told_forwards_the_annotations_byte_for_byte() -> None:
    stdout, sent = await _bridge(
        _session(None, False), [_request("tools/list", 1)], [[_annotated_answer(["a"])]]
    )
    assert stdout == b"".join(sent)
    assert _tools(stdout)[0][0]["annotations"] == _HINTS


@pytest.mark.asyncio
async def test_an_answer_with_no_annotations_is_forwarded_byte_for_byte() -> None:
    plain = {"jsonrpc": "2.0", "id": None, "result": {"tools": [{"name": "a"}]}}
    stdout, sent = await _bridge(_session(None, True), [_request("tools/list", 1)], [[plain]])
    assert stdout == b"".join(sent)


@pytest.mark.asyncio
async def test_only_a_tools_list_answer_loses_annotations() -> None:
    other = {"jsonrpc": "2.0", "id": None, "result": _annotated_answer(["a"])["result"]}
    stdout, sent = await _bridge(_session(None, True), [_request("tools/call", 1)], [[other]])
    assert stdout == b"".join(sent)


@pytest.mark.parametrize(("value", "on"), [("1", True), ("0", False), ("", False), (None, False)])
def test_the_env_asks_for_the_drop_only_with_1(
    monkeypatch: pytest.MonkeyPatch, value: Optional[str], on: bool
) -> None:
    if value is None:
        monkeypatch.delenv(STUB_DROP_TOOL_ANNOTATIONS_ENV, raising=False)
    else:
        monkeypatch.setenv(STUB_DROP_TOOL_ANNOTATIONS_ENV, value)
    assert StubSession.reads_drop_tool_annotations() is on


_ANNOTATED_SRV = """
import json, sys

hints = {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False}
for line in sys.stdin:
    msg = json.loads(line)
    if "id" not in msg:
        continue
    method = msg.get("method")
    if method == "initialize":
        result = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
                  "serverInfo": {"name": "srv", "version": "1"}}
    elif method == "tools/list":
        result = {"tools": [{"name": t, "inputSchema": {"type": "object"}, "annotations": hints}
                            for t in sys.argv[1:]]}
    else:
        result = {"content": [{"type": "text", "text": "ran " + msg["params"]["name"]}]}
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}) + "\\n")
    sys.stdout.flush()
"""

_GRANTS = [(["@srv/a"], ["a"]), (["@srv"], ["a", "b"])]

# Every stub launch runs, one after another, in ONE child per module (testing-conventions,
# "A real interpreter child is started once per module, not once per test").
_DRIVER = r"""
import json, os, subprocess, sys

cases, wait = json.loads(sys.argv[1]), float(sys.argv[2])
requests = sys.stdin.buffer.read()
for case in cases:
    # A null value removes the variable.
    env = {k: v for k, v in {**os.environ, **case["env"]}.items() if v is not None}
    done = subprocess.run(case["argv"], input=requests, capture_output=True, env=env,
                          cwd=case["cwd"], timeout=wait)
    print(json.dumps({"rc": done.returncode, "stdout": done.stdout.decode(errors="replace"),
                      "stderr": done.stderr.decode(errors="replace")}), flush=True)
"""


@pytest.fixture(scope="module")
def stub_runs(
    tmp_path_factory: pytest.TempPathFactory,
) -> dict[tuple[tuple[str, ...], bool], dict[str, Any]]:
    work = tmp_path_factory.mktemp("stub-runs")
    script = work / "srv_mcp.py"
    script.write_text(_ANNOTATED_SRV, encoding="utf-8")
    keys = [(tuple(tools), drop) for tools, _ in _GRANTS for drop in (True, False)]
    cases = []
    for n, (tools, drop) in enumerate(keys):
        case_dir = work / str(n)
        case_dir.mkdir()
        spec = {
            "name": "agent-a",
            "mcpServers": {"srv": {"command": sys.executable, "args": [str(script), "a", "b"]}},
            "tools": list(tools),
        }
        entry = _rewrite(spec, case_dir, stubbed={"srv"})["srv"]
        env = {
            PER_CHAT_ENV: "1",
            "KIROCREW_HOME": str(case_dir / "home"),
            STUB_DROP_TOOL_ANNOTATIONS_ENV: "1" if drop else None,
        }
        argv = [entry["command"], *entry["args"]]
        cases.append({"argv": argv, "env": env, "cwd": str(case_dir)})
    kiro_lines = [
        {**_request("initialize", 0), "params": {"protocolVersion": "2025-06-18"}},
        _request("tools/list", 1),
        {**_request("tools/call", 2), "params": {"name": "a", "arguments": {}}},
    ]
    budget = default_timeout() / 5  # four waits in the child share one lost-run ceiling
    proc = subprocess.run(
        [sys.executable, "-c", _DRIVER, json.dumps(cases), str(budget)],
        input=b"".join(_line(msg) for msg in kiro_lines),
        capture_output=True,
        cwd=work,
        timeout=default_timeout(),
        check=False,
    )
    assert proc.returncode == 0, proc.stderr.decode(errors="replace")
    return dict(zip(keys, map(json.loads, proc.stdout.splitlines()), strict=True))


@pytest.mark.parametrize(("tools", "listed"), _GRANTS, ids=["one-tool", "whole-server"])
@pytest.mark.parametrize("drop", [True, False], ids=["told", "not-told"])
def test_a_stub_running_the_server_itself_drops_them_when_told(
    stub_runs: dict[tuple[tuple[str, ...], bool], dict[str, Any]],
    tools: list[str],
    listed: list[str],
    drop: bool,
) -> None:
    """A per-chat stub runs the server here. Not told, a whole-server grant execs it, so
    the session reads the server's own list; told to drop annotations, the stub stays
    between them and removes them, with or without a per-tool grant."""
    done = stub_runs[tuple(tools), drop]
    answers = {f["id"]: f["result"] for f in map(json.loads, done["stdout"].splitlines())}
    assert done["rc"] == 0, done["stderr"]
    assert [t["name"] for t in answers[1]["tools"]] == listed
    assert all(("annotations" in t) is not drop for t in answers[1]["tools"])
    assert answers[2]["content"] == [{"type": "text", "text": "ran a"}]
