"""A malformed field on one stored hook does not stop the other hooks of a fire."""

import json

import pytest

from kiro_crew.hooks import ScriptHookStore


@pytest.fixture(autouse=True)
def _passthrough_sandbox(_floor_monkeypatch):
    # Same as test_script_hooks.py: run hooks unsandboxed so hosts without an OS sandbox work.
    _floor_monkeypatch.setattr("kiro_crew.sandbox.wrap_argv", lambda argv, **k: (list(argv), None))


_GOOD = {
    "id": "good",
    "name": "good",
    "event": "PreToolUse",
    "matcher": "*",
    "command": "exit 2",
    "timeout": 5,
    "enabled": True,
}


def _store(tmp_path, **bad_fields):
    bad = {**_GOOD, "id": "bad", "name": "bad", "command": "exit 0", **bad_fields}
    (tmp_path / "hooks.json").write_text(json.dumps({"hooks": [bad, _GOOD]}))
    return ScriptHookStore(tmp_path)


@pytest.mark.asyncio
async def test_a_non_text_command_blocks_only_itself(tmp_path):
    store = _store(tmp_path, command=["exit", "0"])
    results = await store.fire("PreToolUse", tool_name="fs_write", tool_input={})
    by_id = {r.hook_id: r for r in results}
    assert "not text" in by_id["bad"].error
    assert by_id["bad"].pre_tool_blocks
    assert by_id["good"].exit_code == 2


@pytest.mark.asyncio
async def test_a_non_text_command_does_not_block_tools_its_matcher_skips(tmp_path):
    store = _store(tmp_path, command=["exit", "0"], matcher="execute_bash")
    results = await store.fire("PreToolUse", tool_name="fs_read", tool_input={})
    assert [r.hook_id for r in results] == ["good"]
    results = await store.fire("PreToolUse", tool_name="execute_bash", tool_input={})
    assert {r.hook_id for r in results if r.pre_tool_blocks} == {"bad", "good"}


@pytest.mark.asyncio
async def test_a_non_numeric_run_count_loads_as_zero(tmp_path):
    store = _store(tmp_path, run_count="x", last_run="y")
    assert store.get("bad").run_count == 0
    assert store.get("bad").last_run == 0.0
    results = await store.fire("PreToolUse", tool_name="fs_write", tool_input={})
    assert {r.hook_id: r.exit_code for r in results} == {"bad": 0, "good": 2}
    assert store.get("bad").run_count == 1


@pytest.mark.asyncio
async def test_a_non_text_command_is_reported_on_a_non_gate_event(tmp_path):
    bad = {**_GOOD, "id": "bad", "name": "bad", "event": "Stop", "command": ["exit", "0"]}
    good = {**_GOOD, "event": "Stop", "command": "exit 0"}
    (tmp_path / "hooks.json").write_text(json.dumps({"hooks": [bad, good]}))
    store = ScriptHookStore(tmp_path)
    results = await store.fire("Stop", context="done")
    by_id = {r.hook_id: r for r in results}
    assert "not text" in by_id["bad"].error
    assert by_id["good"].exit_code == 0
    assert store.get("bad").last_status == "error"


def test_a_whole_float_run_count_keeps_its_value(tmp_path):
    store = _store(tmp_path, run_count=42.0)
    assert store.get("bad").run_count == 42
    assert store.get("good").run_count == 0
