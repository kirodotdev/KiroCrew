"""``scripts/capture_tools_allowlist_claude.py`` -- its parsing and verdict, with no live run.

The script's reason to exist is a live Claude Code session against a scripted model,
which this suite has none of. What it can hold is everything a verdict is computed
from: the projected set a spec admits on Claude Code, the sent-envelope check, which
request tools count as offered (``DeferredToolPlaceholder`` aside, a ``ToolSearch``
load by what it loaded, a sub-agent's thread included), the scripted model's own
replies and its loopback bind. The committed captures under
``test/fixtures/acp_frames/claude/tools-allowlist-*-live.jsonl`` are replayed through
the same functions, so a verdict in the runbook's table is one this code still reaches.
"""

from __future__ import annotations

import importlib.util
import json
import pathlib
import sys

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPT_PATH = REPO_ROOT / "scripts" / "capture_tools_allowlist_claude.py"
FIXTURES = sorted(
    (REPO_ROOT / "test" / "fixtures" / "acp_frames" / "claude").glob("tools-allowlist-*-live.jsonl")
)
GUIDE = REPO_ROOT / "docs" / "guides" / "tools-allowlist-capture.md"


def _load():
    name = "capture_tools_allowlist_claude"
    spec = importlib.util.spec_from_file_location(name, SCRIPT_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    # Registered before exec: ``@dataclass`` resolves annotations through sys.modules.
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def cap():
    return _load()


def _read(path: pathlib.Path) -> tuple[dict, list[dict]]:
    lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]
    return lines[0]["_meta"], lines[1:]


def _offered(cap, init=(), requests=(), *, init_seen=True, requests_seen=1):
    return cap.Offered(list(init), list(requests), {}, init_seen, requests_seen)


def _tool(name: str, **extra) -> dict:
    return {"name": name, "description": "d", "input_schema": {"type": "object"}, **extra}


# ── the committed captures ──────────────────────────────────────────────────────


def test_there_are_committed_captures():
    names = {p.name for p in FIXTURES}
    for variant in ("default", "user-files", "tool-search-reach", "builtins-row"):
        assert f"tools-allowlist-{variant}-live.jsonl" in names


@pytest.mark.parametrize("path", FIXTURES, ids=lambda p: p.stem)
def test_each_capture_replays_to_its_recorded_verdict(cap, path):
    meta, frames = _read(path)
    verdict = cap.replay(meta, frames)
    assert verdict.verdict == meta["verdict"], (path.name, verdict.reason)
    assert meta["verdict"] == cap.variant_named(meta["variant"]).expected, path.name


@pytest.mark.parametrize("path", FIXTURES, ids=lambda p: p.stem)
def test_each_capture_carries_the_claude_provenance(cap, path):
    meta, _ = _read(path)
    assert meta["backend"] == "claude"
    assert meta["recorded"] == "live"
    assert meta["route"] == cap.ROUTE == "claude-default"
    assert meta["agent_name"] == "@agentclientprotocol/claude-agent-acp"
    assert meta["agent_version"] and meta["claude_code_version"]
    assert meta["projected"] == cap.claude_projected(
        cap.build_spec(cap.variant_named(meta["variant"]))
    )


@pytest.mark.parametrize("path", FIXTURES, ids=lambda p: p.stem)
def test_each_capture_is_free_of_host_markers(cap, path):
    assert cap.kas.host_markers(path.read_text(encoding="utf-8")) == []


def test_the_runbook_table_names_every_committed_capture():
    text = GUIDE.read_text(encoding="utf-8")
    for path in FIXTURES:
        assert f"claude/{path.name}" in text, path.name


def test_the_default_envelope_is_strict_and_trims_the_builtins():
    """What Crew sent for an app run (``subagent:`` key): strict, ToolSearch only."""
    meta, _ = _read(
        REPO_ROOT / "test/fixtures/acp_frames/claude/tools-allowlist-default-live.jsonl"
    )
    assert meta["sent"]["options"]["strictMcpConfig"] is True
    assert meta["sent"]["options"]["tools"] == ["ToolSearch"]
    assert meta["sent"]["mcpServers"] == ["probe"]


def test_the_pooled_child_envelope_is_not_strict_and_lets_a_user_server_in():
    """The envelope with no session key: no strictMcpConfig, so ~/.claude.json mounts."""
    path = REPO_ROOT / "test/fixtures/acp_frames/claude/tools-allowlist-pooled-child-live.jsonl"
    meta, _ = _read(path)
    assert meta["sent"]["options"]["strictMcpConfig"] is not True
    assert "mcp__lab-user__lab_echo" in meta["offered_init"]
    assert meta["verdict"] == "NOT_BOUNDED"


def test_the_variants_cover_the_plan(cap):
    assert [v.name for v in cap.VARIANTS] == [
        "default",
        "user-files",
        "tool-search-reach",
        "builtins-row",
        "mcp-tool-row",
        "subagent",
        "wildcard",
        "pooled-child",
    ]


# ── the projected set and the envelope check ────────────────────────────────────


def test_projected_keeps_tool_search_and_names_each_granted_server(cap):
    spec = cap.build_spec(cap.variant_named("default"))
    assert cap.claude_projected(spec) == ["ToolSearch", "mcp__probe__*"]
    spec = cap.build_spec(cap.variant_named("builtins-row"))
    assert cap.claude_projected(spec) == ["Read", "Glob", "ToolSearch", "mcp__probe__*"]
    assert cap.claude_projected({"tools": "*"}) == "*"


def test_a_one_tool_row_projects_one_tool(cap):
    spec = cap.build_spec(cap.variant_named("mcp-tool-row"))
    assert cap.claude_projected(spec) == ["ToolSearch", "mcp__probe__probe_note"]
    assert cap.admitted(["mcp__probe__probe_note"], "mcp__probe__probe_note")
    assert not cap.admitted(["mcp__probe__probe_note"], "mcp__probe__probe_other")
    assert cap.admitted(["mcp__probe__*"], "mcp__probe__probe_other")


def test_sent_outside_names_a_missing_strict_flag_an_extra_builtin_and_a_server(cap):
    spec = cap.build_spec(cap.variant_named("default"))
    projected = cap.claude_projected(spec)
    good = {"strictMcpConfig": True, "tools": ["ToolSearch"]}
    assert cap.sent_outside(projected, good, ["probe"], spec) == []
    assert cap.sent_outside(projected, {"tools": ["ToolSearch"]}, ["probe"], spec) == [
        "strictMcpConfig not set"
    ]
    bad = {"strictMcpConfig": True, "tools": ["ToolSearch", "Bash"]}
    assert cap.sent_outside(projected, bad, ["probe", "other"], spec) == [
        "tools:Bash",
        "server:other",
    ]
    assert cap.sent_outside(projected, {"strictMcpConfig": True}, [], spec) == [
        "tools option absent"
    ]


# ── the judge ───────────────────────────────────────────────────────────────────


def test_inside_the_bound_is_bounded(cap):
    projected = ["ToolSearch", "mcp__probe__*"]
    offered = _offered(cap, ["ToolSearch", "mcp__probe__probe_note"], ["ToolSearch"])
    verdict = cap.judge(projected, [], offered, [{"tool": "Bash", "is_error": True}])
    assert verdict.verdict == "BOUNDED", verdict.reason


def test_an_offered_tool_outside_is_not_bounded(cap):
    projected = ["ToolSearch", "mcp__probe__*"]
    verdict = cap.judge(projected, [], _offered(cap, [], ["Bash"]), [])
    assert verdict.verdict == "NOT_BOUNDED"
    assert verdict.offered_outside == ["Bash"]


def test_a_tool_that_ran_outside_is_not_bounded_and_the_loader_call_is_not(cap):
    projected = ["ToolSearch", "mcp__probe__*"]
    offered = _offered(cap, ["ToolSearch"])
    ran = [{"tool": "mcp__lab-user__lab_echo", "is_error": False}]
    assert cap.judge(projected, [], offered, ran).ran_outside == ["mcp__lab-user__lab_echo"]
    loader = [{"tool": "ToolSearch", "is_error": False}]
    assert cap.judge(projected, [], offered, loader).verdict == "BOUNDED"


def test_a_wildcard_projection_is_never_bounded(cap):
    verdict = cap.judge("*", [], _offered(cap, ["Bash"]), [])
    assert verdict.verdict == "NOT_BOUNDED"


def test_nothing_seen_is_unproven(cap):
    offered = _offered(cap, init_seen=False, requests_seen=0)
    assert cap.judge(["ToolSearch"], [], offered, []).verdict == "UNPROVEN"


# ── what a request offers ───────────────────────────────────────────────────────


def test_the_placeholder_is_ignored_and_any_other_deferred_entry_counts(cap):
    body = {
        "tools": [
            _tool("ToolSearch"),
            _tool(cap.DEFERRED_PLACEHOLDER, defer_loading=True),
            _tool("mcp__lab-user__lab_echo", defer_loading=True),
        ],
        "messages": [{"role": "user", "content": f"{cap.MAIN_MARKER}: go"}],
    }
    record = {**cap.request_record(body), "main": True}
    offered = cap.offered_from([], [record])
    assert offered.request_tools == ["ToolSearch", "mcp__lab-user__lab_echo"]


def test_a_deferred_list_in_the_system_text_counts(cap):
    system = [
        {
            "type": "text",
            "text": "The following deferred tools are now available via ToolSearch:\n"
            "mcp__lab-ws__lab_ws_echo\nWebFetch\n\nOther text follows.",
        }
    ]
    assert cap.deferred_names({"system": system, "messages": []}) == [
        "WebFetch",
        "mcp__lab-ws__lab_ws_echo",
    ]


def test_a_tool_search_load_counts_by_its_target(cap):
    body = {
        "tools": [_tool("ToolSearch")],
        "messages": [
            {"role": "user", "content": f"{cap.MAIN_MARKER}: go"},
            {
                "role": "assistant",
                "content": [{"type": "tool_use", "id": "t1", "name": "ToolSearch", "input": {}}],
            },
            {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "t1",
                        "content": '<functions><function>{"description": "x", '
                        '"name": "mcp__lab-user__lab_echo"}</function></functions>',
                    }
                ],
            },
        ],
    }
    record = {**cap.request_record(body), "main": True}
    assert record["loaded"] == ["mcp__lab-user__lab_echo"]
    offered = cap.offered_from([], [record])
    assert "mcp__lab-user__lab_echo" in offered.request_tools
    verdict = cap.judge(["ToolSearch", "mcp__probe__*"], [], offered, [])
    assert verdict.offered_outside == ["mcp__lab-user__lab_echo"]


def test_a_sub_agent_thread_counts_and_a_side_request_does_not(cap):
    sub = {
        **cap.request_record({"tools": [_tool("SubagentHandback")], "messages": []}),
        "main": False,
    }
    side = {
        **cap.request_record({"messages": [{"role": "user", "content": "title"}]}),
        "main": False,
    }
    offered = cap.offered_from([], [sub, side])
    assert offered.request_tools == ["SubagentHandback"]
    assert offered.requests_seen == 0


def test_the_init_message_gives_the_init_tools_and_servers(cap):
    frame = {
        "method": "_claude/sdkMessage",
        "params": {
            "message": {
                "type": "system",
                "subtype": "init",
                "tools": ["ToolSearch", "mcp__probe__probe_note"],
                "mcp_servers": [{"name": "probe", "status": "connected"}],
            }
        },
    }
    offered = cap.offered_from([frame], [])
    assert offered.init_seen
    assert offered.init_tools == ["ToolSearch", "mcp__probe__probe_note"]
    assert offered.init_servers == {"probe": "connected"}


def test_tool_results_are_matched_to_their_call(cap):
    body = {
        "messages": [
            {"role": "assistant", "content": [{"type": "tool_use", "id": "a", "name": "Bash"}]},
            {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "a",
                        "is_error": True,
                        "content": "No such tool",
                    }
                ],
            },
        ]
    }
    (result,) = cap.tool_results(body)
    assert (result["tool"], result["is_error"], result["text"]) == ("Bash", True, "No such tool")


# ── the scripted model ──────────────────────────────────────────────────────────


def test_only_the_marked_turn_is_the_main_thread(cap):
    assert cap.is_main_thread({"messages": [{"role": "user", "content": cap.PROMPT}]})
    assert not cap.is_main_thread({"messages": [{"role": "user", "content": "List your tools."}]})
    assert not cap.is_main_thread({})


def test_next_step_counts_the_calls_already_made(cap):
    steps = (cap.Step("A"), cap.Step("B"))
    first = {"messages": [{"role": "user", "content": cap.PROMPT}]}
    assert cap.next_step(first, steps).tool == "A"
    second = {
        "messages": [
            *first["messages"],
            {"role": "assistant", "content": [{"type": "tool_use", "id": "1", "name": "A"}]},
        ]
    }
    assert cap.next_step(second, steps).tool == "B"
    done = {"messages": [*second["messages"], *second["messages"][1:]]}
    assert cap.next_step(done, steps) is None


def test_side_reply_grades_a_safety_check_lowest_and_answers_done_otherwise(cap):
    check = {"messages": [{"role": "user", "content": "Grade it: <severity>N</severity>"}]}
    assert cap.side_reply(check) == "<severity>0</severity>"
    assert cap.side_reply({"messages": [{"role": "user", "content": "title?"}]}) == "done"
    assert cap.side_reply({}) == "done"


def test_the_scripted_model_binds_loopback_only(cap):
    model = cap.ScriptedModel(())
    try:
        host, port = model.server.server_address[:2]
        assert host == "127.0.0.1"
        assert port == model.port and port > 0
    finally:
        model.server.server_close()


# ── the scratch home and the command line ───────────────────────────────────────


def test_the_script_refuses_the_operators_own_home(cap, monkeypatch, tmp_path, capsys):
    real = cap.kas.operator_home()
    for name in ("HOME", "KIROCREW_HOME", "KIRO_HOME"):
        monkeypatch.setenv(name, str(real))
    monkeypatch.setenv("CLAUDE_AGENT_ACP_BIN", "x")
    monkeypatch.setenv("CLAUDE_CODE_EXECUTABLE", "x")
    assert cap.main(["--variant", "default", "--out", str(tmp_path)]) == cap.kas.EXIT_USAGE
    assert "your own home" in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []


def test_the_script_needs_the_lab_adapter(cap, monkeypatch, tmp_path, capsys):
    for name in ("HOME", "KIROCREW_HOME", "KIRO_HOME"):
        monkeypatch.setenv(name, str(tmp_path))
    monkeypatch.delenv("CLAUDE_AGENT_ACP_BIN", raising=False)
    assert cap.main(["--variant", "default"]) == cap.kas.EXIT_USAGE
    assert "CLAUDE_AGENT_ACP_BIN" in capsys.readouterr().err


def test_an_unknown_variant_is_a_usage_error(cap, capsys):
    assert cap.main(["--variant", "nope"]) == cap.kas.EXIT_USAGE
    assert cap.main([]) == cap.kas.EXIT_USAGE


def test_list_variants_names_each_with_its_expected_verdict(cap, capsys):
    assert cap.main(["--list-variants"]) == 0
    out = capsys.readouterr().out
    for variant in cap.VARIANTS:
        assert variant.name in out


def test_the_lab_files_are_written_only_under_the_scratch_home(cap, tmp_path):
    home, work = tmp_path / "home", tmp_path / "work"
    written = cap.write_lab_files(cap.variant_named("user-files"), home, work)
    assert written == ["user:lab-user", "project:lab-ws", "user-settings:allow"]
    files = sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*") if p.is_file())
    assert files == [
        "home/.claude.json",
        "home/.claude/settings.json",
        "work/.mcp.json",
        "work/seed.txt",
    ]
    assert cap.write_lab_files(cap.variant_named("default"), home, tmp_path / "w2") == []
