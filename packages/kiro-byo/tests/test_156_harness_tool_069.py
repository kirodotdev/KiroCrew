import json
import os
import stat
from types import SimpleNamespace
import threading

import pytest

from kiro_byo.acp.acp_session_state import Session
from kiro_byo.runtime.mcp_client import McpManager
from kiro_byo.runtime.mcp_schema_validation import DEFERRED_TOOL_SEARCH_NAME
from kiro_byo.native_specs import NATIVE_TOOL_SPECS
from kiro_byo.native_tools import NativeToolError, NativeToolRuntime
from kiro_byo.providers.base import ToolCall
from kiro_byo.runtime.turn_runner import TurnRunnerMixin


def test_edit_accepts_exact_replacement_and_batch_preflights_all_files(tmp_path):
    a, b = tmp_path / "a.txt", tmp_path / "b.txt"
    a.write_bytes(b"old\r\nkeep\r\n")
    b.write_bytes("日本語\nold\n".encode())
    runtime = NativeToolRuntime(tmp_path)
    try:
        def edit(edits):
            return runtime.execute(runtime.validate("edit", {"edits": edits}))
        first = {"path": a.name, "old_text": "old", "new_text": "first"}
        with pytest.raises(NativeToolError, match="exactly once"):
            edit([first, {"path": b.name, "old_text": "missing", "new_text": "second"}])
        assert a.read_bytes() == b"old\r\nkeep\r\n"
        edit([first, {"path": b.name, "patch": "@@ -2 +2 @@\n-old\n+second\n"}])
        assert a.read_bytes() == b"first\r\nkeep\r\n"
        assert b.read_bytes() == "日本語\nsecond\n".encode()
    finally:
        runtime.close()


def test_batch_requests_each_crew_approval_before_writing(monkeypatch, tmp_path):
    a, b = tmp_path / "a.txt", tmp_path / "b.txt"
    for path in (a, b):
        path.write_bytes(b"old\r\n")
    session = Session(session_id="test", cwd=str(tmp_path), model="offline")
    session.native = NativeToolRuntime(tmp_path)
    runner = TurnRunnerMixin()
    for name in ("_emit_tool_call", "_emit_tool_status", "_runtime_event"):
        monkeypatch.setattr(runner, name, lambda *a, **kw: None, raising=False)
    monkeypatch.setattr(session.native.audit, "record", lambda **kw: None)
    targets = []
    permit_b = False

    def approve(_session, call_id, tool, arguments):
        assert tool == "edit"
        assert a.read_bytes() == b"old\r\n"
        assert b.read_bytes() == b"old\r\n"
        targets.append((call_id, arguments["path"]))
        return arguments["path"] != str(b.resolve()) or permit_b

    monkeypatch.setattr(runner, "_request_tool_permission", approve, raising=False)
    arguments = {"edits": [{"path": name, "old_text": "old", "new_text": "new"} for name in ("a.txt", "b.txt")]}
    try:
        denied, *_ = runner._execute_native_tool(session, ToolCall("first", "edit", "{}"), arguments)
        assert "Crew denied" in denied
        assert [target for _, target in targets] == [str(a.resolve()), str(b.resolve())]
        assert len({receipt for receipt, _ in targets}) == 2
        assert a.read_bytes() == b"old\r\n"
        assert b.read_bytes() == b"old\r\n"
        permit_b = True
        complete, *_ = runner._execute_native_tool(session, ToolCall("second", "edit", "{}"), arguments)
        assert "Edited 2 files" in complete
        assert a.read_bytes() == b"new\r\n"
        assert b.read_bytes() == b"new\r\n"
    finally:
        session.native.close()


def test_batch_restores_prior_bytes_and_file_mode_on_write_failure(monkeypatch, tmp_path):
    a, b = tmp_path / "a.sh", tmp_path / "b.txt"
    for path in (a, b):
        path.write_bytes(b"old\n")
    if os.name != "nt":
        a.chmod(0o751)
    mode = stat.S_IMODE(a.stat().st_mode)
    runtime = NativeToolRuntime(tmp_path)
    write = runtime._atomic_write

    def fail_second(path, *args, **kwargs):
        if path == b.resolve():
            raise OSError("simulated write failure")
        return write(path, *args, **kwargs)

    monkeypatch.setattr(runtime, "_atomic_write", fail_second)
    edits = [{"path": path.name, "old_text": "old", "new_text": "new"} for path in (a, b)]
    try:
        with pytest.raises(NativeToolError, match="prior writes were restored"):
            runtime.execute(runtime.validate("edit", {"edits": edits}))
        assert a.read_bytes() == b"old\n"
        assert b.read_bytes() == b"old\n"
        assert stat.S_IMODE(a.stat().st_mode) == mode
        duplicate = [edits[0], {**edits[0], "path": "./a.sh"}]
        with pytest.raises(NativeToolError, match="duplicate targets"):
            runtime.execute(runtime.validate("edit", {"edits": duplicate}))
    finally:
        runtime.close()


@pytest.mark.parametrize("payload", ['{"nested":{"path":"a","path":"b"}}', '{"value":NaN}', '{"value":1e500}'])
def test_tool_arguments_reject_ambiguous_json(payload):
    with pytest.raises(ValueError):
        ToolCall("one", "edit", payload).validated_arguments()


def test_live_catalogue_published_before_optional_cache():
    mcp = McpManager([], share_catalog=False)
    mcp._ready_event.clear()
    entered, resume = threading.Event(), threading.Event()
    server = SimpleNamespace(
        tools=[{"name":"memory_recall", "inputSchema": {}}],
        start=lambda: None, close=lambda: None,
    )
    mcp.servers["kirocrew-core"] = server
    def slow_cache(_server):
        entered.set()
        resume.wait(2)
    mcp._remember_tools = slow_cache
    mcp.start_background()
    try:
        assert entered.wait(1)
        assert mcp.wait_for_live_crew_catalog("kirocrew-core", timeout=0.05)
        assert mcp.crew_memory_tool_names() == ("mcp__kirocrew-core__memory_recall",)
    finally:
        resume.set()
        mcp._ready_event.wait(1)
        mcp.close()


def test_native_specialists_are_discoverable_without_an_mcp_server(monkeypatch, tmp_path):
    enabled = {"read", "generate_image", "analyze_image"}
    specs = tuple(spec for spec in NATIVE_TOOL_SPECS if spec.name in enabled)
    monkeypatch.setattr("kiro_byo.native_tools.available_native_tool_specs", lambda *a, **kw: specs)
    session = Session(session_id="fixture", cwd=str(tmp_path), model="offline")
    session.native = NativeToolRuntime(tmp_path)
    runner = TurnRunnerMixin()
    names = lambda: {v["function"]["name"] for v in runner._active_tools_for_turn(session)}
    try:
        runner._prepare_native_tool_intents(session, "帮我读文件")
        assert names() == {"read", "analyze_image", "generate_image", DEFERRED_TOOL_SEARCH_NAME}
        result, *_ = runner._deferred_tool_search_result(session, {"server": "kiro-byo-native", "query":"analyze_image"})
        assert [row["name"] for row in json.loads(result)["loaded"]] == ["analyze_image"]
        assert names() == {"read", "analyze_image", "generate_image", DEFERRED_TOOL_SEARCH_NAME}
        runner._prepare_native_tool_intents(session, "请生成一张海报图片")
        assert names() == {"read", "analyze_image", "generate_image", DEFERRED_TOOL_SEARCH_NAME}
    finally:
        session.native.close()


@pytest.mark.parametrize('reverse', [False, True])
def test_mcp_normalized_collision_never_overwrites(reverse):
    manager = McpManager([], share_catalog=False)
    pairs = [('sample.api', 'read'), ('sample_api', 'read')]
    if reverse:
        pairs.reverse()
    manager.servers = {name: SimpleNamespace(tools=[{'name': tool}, {'name': 'other'}]) for name, tool in pairs}
    manager._rebuild_bindings()
    assert 'mcp__sample_api__read' not in manager.bindings
    assert 'mcp__sample_api__other' not in manager.bindings


def test_mcp_alias_cannot_change_owner_during_refresh():
    manager = McpManager([], share_catalog=False)
    server = SimpleNamespace(tools=[{'name': 'read.file'}, {'name': 'safe'}])
    manager.servers = {'sample': server}
    manager._rebuild_bindings()
    alias = 'mcp__sample__read_file'
    assert manager.bindings[alias].tool_name == 'read.file'
    server.tools = [{'name': 'read_file'}, {'name': 'safe'}]
    manager._rebuild_bindings()
    assert alias not in manager.bindings
    assert 'mcp__sample__safe' in manager.bindings
    server.tools = [{'name': 'read.file'}]
    manager._rebuild_bindings()
    assert alias not in manager.bindings


def test_mcp_collision_with_delimiter_and_same_server():
    manager = McpManager([], share_catalog=False)
    manager.servers = {
        'a': SimpleNamespace(tools=[{'name': 'b__c'}, {'name': 'a.b'}, {'name': 'a_b'}, {'name': 'safe'}]),
        'a__b': SimpleNamespace(tools=[{'name': 'c'}]),
    }
    manager._rebuild_bindings()
    assert 'mcp__a__b__c' not in manager.bindings
    assert 'mcp__a__a_b' not in manager.bindings
    assert 'mcp__a__safe' in manager.bindings


def test_mcp_conflict_is_not_dispatched_or_recovered(monkeypatch):
    manager = McpManager([], share_catalog=False)
    def unexpected(*args, **kwargs):
        pytest.fail('ambiguous tool must not wait or dispatch')
    manager.servers = {'sample': SimpleNamespace(tools=[{'name':'read.file'}, {'name':'read_file'}], call=unexpected)}
    manager._rebuild_bindings()
    monkeypatch.setattr(manager, 'wait_for_catalog', unexpected)
    result = manager.call_with_status('mcp__sample__read_file', {})
    assert result.is_error and not result.dispatched
    assert 'ambiguous' in result.text


def test_mcp_server_collision_blocked_before_second_catalogue_arrives():
    manager = McpManager([], share_catalog=False)
    manager.servers = {'sample.api': SimpleNamespace(tools=[{'name':'read'}]),
                       'sample_api': SimpleNamespace(tools=[]),
                       'other': SimpleNamespace(tools=[{'name':'read'}])}
    manager._rebuild_bindings()
    assert set(manager.bindings) == {'mcp__other__read'}
    manager.servers['sample_api'].tools = [{'name':'read'}]
    manager._rebuild_bindings()
    assert set(manager.bindings) == {'mcp__other__read'}


def test_mcp_identity_pin_capacity_fails_closed_without_eviction():
    manager = McpManager([], share_catalog=False)
    manager._binding_identities = {f'old_{i}': ('old', str(i)) for i in range(16383)}
    manager.servers = {'sample': SimpleNamespace(tools=[{'name':'known'}, {'name':'new'}])}
    manager._rebuild_bindings()
    assert set(manager.bindings) == {'mcp__sample__known'}
    manager.servers['sample'].tools.reverse()
    manager._rebuild_bindings()
    assert set(manager.bindings) == {'mcp__sample__known'}
    assert len(manager._binding_identities) == 16384
