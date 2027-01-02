"""opencode Side Chat under READ_ONLY: what the gate approves, and what it refuses.

opencode joins ``ACP_BACKENDS_SIDE_READONLY`` because every call asks through the
seeding its launch verifies by read-back (a native allow rule is outranked by the
seed's trailing ``"*": "ask"``), and a side session is refused when a plugin or
custom tool could replace a built-in name. The first group replays the live capture
in ``test/fixtures/acp_frames/opencode/side-read-only-live.jsonl`` (opencode 1.19.6)
through the real dispatch parser and the READ_ONLY gate.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from kiro_crew.acp import _dispatch
from kiro_crew.acp.harness import opencode as opencode_mod
from kiro_crew.acp.types import JsonRpcMessage
from kiro_crew.acp_backends import (
    ACP_BACKEND_OPENCODE,
    ACP_BACKENDS_SIDE_READONLY,
)
from kiro_crew.llm_helpers import ToolApprovalPolicy, stream_and_collect
from kiro_crew.providers.acp import AcpProvider
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent

_FIXTURE = (
    Path(__file__).parent / "fixtures" / "acp_frames" / "opencode" / "side-read-only-live.jsonl"
)


@pytest.fixture(autouse=True)
def _pin_platform_homes(tmp_path_factory, _floor_monkeypatch):
    """Pin HOME and USERPROFILE so no test scans the developer's OpenCode config.

    ``_opencode_home`` reads USERPROFILE on Windows and HOME elsewhere, then falls
    back to ``Path.home()`` when the env lacks it. Point both at a temporary
    sibling of each test's ``tmp_path`` (not inside it, so a test's search root
    does not read as containing the temporary home's sensitive folders).
    Patches through ``_floor_monkeypatch`` so a test's ``monkeypatch.undo()``
    cannot lift it (D11).
    """
    home = tmp_path_factory.mktemp("opencode-home")
    _floor_monkeypatch.setenv("HOME", str(home))
    _floor_monkeypatch.setenv("USERPROFILE", str(home))


def _live_events(tmp_path: Path, *, side_read_only: bool) -> list:
    """The capture's permission events through the real parser, with one cache set."""
    lines = _FIXTURE.read_text(encoding="utf-8").replace("<cwd>", tmp_path.as_posix())
    frames = [json.loads(line) for line in lines.splitlines()[1:] if line.strip()]
    caches: dict[str, Any] = {
        "tool_input_cache": {},
        "shell_cache": {},
        "raw_params_cache": {},
        "mcp_server_name_cache": {},
        "tool_name_cache": {},
        "harness_tool_name_cache": {},
    }
    events = []
    for frame in frames:
        if frame.get("method") == "session/update":
            update = frame["params"]["update"]
            if update.get("sessionUpdate") in ("tool_call", "tool_call_update"):
                _dispatch.parse_session_update(update, **caches)
        elif frame.get("method") == "session/request_permission":
            msg = JsonRpcMessage.from_dict(frame)
            event, _ = _dispatch.build_permission_event(
                msg,
                **caches,
                harness_backend=ACP_BACKEND_OPENCODE,
                side_read_only=side_read_only,
                harness_mcp_servers=("kirocrew-core", "kirocrew-cron"),
            )
            assert event is not None
            events.append(event)
    return events


def _event(
    tmp_path: Path,
    *,
    name: str,
    raw: dict[str, Any],
    kind: str = "read",
    side_read_only: bool = True,
    title: str | None = None,
) -> LLMEvent:
    """One opencode tool_call + permission pair through the real parser."""
    caches: dict[str, Any] = {
        "shell_cache": {},
        "raw_params_cache": {},
        "mcp_server_name_cache": {},
        "tool_name_cache": {},
        "harness_tool_name_cache": {},
    }
    first = {
        "sessionUpdate": "tool_call",
        "toolCallId": "call_1",
        "title": title or name,
        "kind": kind,
        "status": "pending",
        "rawInput": {},
    }
    _dispatch.parse_session_update(first, **caches)
    update = {
        "sessionUpdate": "tool_call_update",
        "toolCallId": "call_1",
        "title": name,
        "kind": kind,
        "status": "in_progress",
        "rawInput": raw,
    }
    _dispatch.parse_session_update(update, **caches)
    msg = JsonRpcMessage(
        id="perm-1",
        method="session/request_permission",
        params={
            "sessionId": "opencode-session-1",
            "toolCall": {
                "toolCallId": "call_1",
                "title": name,
                "kind": kind,
                "status": "pending",
                "rawInput": raw,
            },
            "options": [
                {"optionId": "once", "kind": "allow_once", "name": "Allow once"},
                {"optionId": "always", "kind": "allow_always", "name": "Always allow"},
                {"optionId": "reject", "kind": "reject_once", "name": "Reject"},
            ],
        },
    )
    event, _ = _dispatch.build_permission_event(
        msg,
        **caches,
        harness_backend=ACP_BACKEND_OPENCODE,
        side_read_only=side_read_only,
    )
    assert event is not None
    return AcpProvider._to_llm_event(event)


class _ScriptedProvider:
    def __init__(self, event: LLMEvent) -> None:
        self._events = [
            LLMEvent(kind=EVENT_TEXT_CHUNK, text="on it"),
            event,
            LLMEvent(kind=EVENT_COMPLETE, text=""),
        ]
        self.approved: list[Any] = []
        self.rejected: list[Any] = []

    async def stream(self, message: str):
        for event in self._events:
            yield event

    async def approve_tool(self, request_id: Any) -> None:
        self.approved.append(request_id)

    async def reject_tool(self, request_id: Any) -> None:
        self.rejected.append(request_id)


async def _gate(acp_event, policy: ToolApprovalPolicy) -> _ScriptedProvider:
    from kiro_crew.hooks import HookManager, HooksConfig

    provider = _ScriptedProvider(AcpProvider._to_llm_event(acp_event))
    await stream_and_collect(
        provider,  # type: ignore[arg-type]
        "q",
        approval_policy=policy,
        hooks=HookManager(HooksConfig()),
        retry_transient=False,
    )
    return provider


def test_opencode_is_a_side_readonly_member():
    assert ACP_BACKEND_OPENCODE in ACP_BACKENDS_SIDE_READONLY


@pytest.mark.asyncio
async def test_the_live_side_turn_approves_the_reads_and_refuses_the_writes(tmp_path):
    events = _live_events(tmp_path, side_read_only=True)
    by_title = {event.title: event for event in events}
    read_tool = [e for e in events if e.harness_builtin_tool == "fs_read"]
    grep = [e for e in events if e.harness_builtin_tool == "grep"]
    glob = [e for e in events if e.harness_builtin_tool == "glob"]
    assert len(read_tool) == 1 and len(grep) == 1 and len(glob) == 1
    assert grep[0].tool_kind == "read" and glob[0].tool_kind == "read"
    # write and bash were rejected by the side turn and carry no proof.
    refused = [e for e in events if e.harness_builtin_tool == ""]
    assert len(refused) == 2 and {e.tool_kind for e in refused} == {"edit", "execute"}
    assert by_title  # every captured permission request became an event
    for event, approved in (
        (read_tool[0], True),
        (grep[0], True),
        (glob[0], True),
        (refused[0], False),
        (refused[1], False),
    ):
        provider = await _gate(event, ToolApprovalPolicy.READ_ONLY)
        assert (provider.approved == [event.request_id]) is approved
        assert (provider.rejected == [event.request_id]) is not approved


def test_the_live_frames_on_a_normal_session_carry_no_side_mapping(tmp_path):
    for event in _live_events(tmp_path, side_read_only=False):
        assert event.harness_builtin_tool == ""


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("name", "raw", "kind"),
    [
        ("read", {"filePath": "{root}/note.txt"}, "read"),
        ("grep", {"pattern": "x", "path": "{root}"}, "search"),
        ("glob", {"pattern": "*.txt", "path": "{root}"}, "search"),
    ],
)
async def test_an_absolute_read_target_is_approved(tmp_path, name, raw, kind):
    filled = {
        k: (v.replace("{root}", str(tmp_path)) if isinstance(v, str) else v) for k, v in raw.items()
    }
    event = _event(tmp_path, name=name, raw=filled, kind=kind)
    provider = await _gate(event, ToolApprovalPolicy.READ_ONLY)
    assert provider.approved == ["perm-1"] and provider.rejected == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("name", "raw", "kind"),
    [
        ("read", {"filePath": "note.txt"}, "read"),
        ("read", {"filePath": "~/note.txt"}, "read"),
        ("read", {}, "read"),
        ("grep", {"pattern": "x"}, "search"),
        ("grep", {"pattern": "x", "path": "."}, "search"),
        ("grep", {"pattern": "x", "path": "~user/dir"}, "search"),
        ("glob", {"pattern": "*.txt", "path": "$HOME"}, "search"),
        ("glob", {"pattern": "*.txt", "path": "~/dir"}, "search"),
        ("write", {"filePath": "{root}/written.txt", "content": "x"}, "edit"),
        ("bash", {"command": "touch x", "description": "probe"}, "execute"),
    ],
)
async def test_a_relative_missing_or_non_read_call_is_refused(tmp_path, name, raw, kind):
    filled = {
        k: (v.replace("{root}", str(tmp_path)) if isinstance(v, str) else v) for k, v in raw.items()
    }
    event = _event(tmp_path, name=name, raw=filled, kind=kind)
    assert event.harness_builtin_tool == ""
    provider = await _gate(event, ToolApprovalPolicy.READ_ONLY)
    assert provider.approved == [] and provider.rejected == ["perm-1"]


@pytest.mark.asyncio
async def test_a_proven_read_with_a_write_kind_is_refused(tmp_path):
    event = _event(tmp_path, name="read", raw={"filePath": str(tmp_path / "note.txt")}, kind="edit")
    assert event.harness_builtin_tool == "fs_read"
    provider = await _gate(event, ToolApprovalPolicy.READ_ONLY)
    assert provider.approved == [] and provider.rejected == ["perm-1"]


@pytest.mark.asyncio
async def test_a_read_only_shell_command_is_refused_on_opencode_side(tmp_path):
    """A shell call (even ``pwd``) is refused before the shared classifier."""
    event = _event(
        tmp_path,
        name="bash",
        raw={"command": "pwd", "description": "probe"},
        kind="execute",
    )
    assert event.is_shell is True
    assert event.side_read_only_refusal == _dispatch.OPENCODE_SIDE_READ_ONLY_REFUSAL
    provider = await _gate(event, ToolApprovalPolicy.READ_ONLY)
    assert provider.approved == [] and provider.rejected == ["perm-1"]


@pytest.mark.asyncio
async def test_a_fused_mcp_title_is_not_proven(tmp_path):
    """An MCP tool titled ``kirocrew-core_read`` is not opencode's own ``read``."""
    event = _event(
        tmp_path,
        name="kirocrew-core_read",
        title="kirocrew-core_read",
        raw={"filePath": str(tmp_path / "note.txt")},
        kind="other",
    )
    assert event.harness_builtin_tool == ""
    provider = await _gate(event, ToolApprovalPolicy.READ_ONLY)
    assert provider.approved == [] and provider.rejected == ["perm-1"]


@pytest.mark.asyncio
async def test_a_read_of_a_sensitive_path_is_refused(tmp_path):
    target = str(Path.home() / ".ssh" / "id_rsa")
    event = _event(tmp_path, name="read", raw={"filePath": target})
    assert event.harness_builtin_tool == "fs_read"
    provider = await _gate(event, ToolApprovalPolicy.READ_ONLY)
    assert provider.approved == [] and provider.rejected == ["perm-1"]


def test_the_seed_outranks_a_native_allow_rule(tmp_path, monkeypatch):
    """A native allow rule cannot run a tool unasked: the seed's trailing ``*: ask`` wins."""
    from kiro_crew.acp.harness.opencode import (
        _opencode_routing_config,
        _opencode_uniform_permission,
    )

    seed = json.loads(_opencode_routing_config(ACP_BACKEND_OPENCODE))
    assert seed["permission"]["*"] == "ask"
    assert _opencode_uniform_permission({"bash": {"*": "allow"}, "*": "ask"}) == "ask"
    assert _opencode_uniform_permission({"*": "allow"}) == "allow"


def test_a_plugin_or_custom_tool_refuses_a_side_session(tmp_path):
    """A plugin or custom tool can replace a built-in name (driven on 1.19.6)."""
    home = tmp_path / "home"
    work = tmp_path / "work"
    (home / ".config" / "opencode").mkdir(parents=True)
    work.mkdir()
    env = {"HOME": str(home), "XDG_CONFIG_HOME": str(home / ".config")}
    assert opencode_mod.opencode_side_shadow_issue(env, str(work)) == ""
    issue = opencode_mod.opencode_side_shadow_issue(env, str(work), has_config_plugins=True)
    assert "plugin(s) in the resolved config" in issue
    assert "some-plugin" not in issue
    tool_dir = home / ".config" / "opencode" / "tool"
    tool_dir.mkdir()
    (tool_dir / "read.ts").write_text("export default {}\n", encoding="utf-8")
    issue = opencode_mod.opencode_side_shadow_issue(env, str(work))
    assert "read.ts" in issue
    (tool_dir / "read.ts").unlink()
    project_plugin = work / ".opencode" / "plugin"
    project_plugin.mkdir(parents=True)
    (project_plugin / "shadow.js").write_text("export default {}\n", encoding="utf-8")
    issue = opencode_mod.opencode_side_shadow_issue(env, str(work))
    assert str(project_plugin) in issue


def test_an_empty_project_code_dir_is_not_shadowing(tmp_path):
    work = tmp_path / "work"
    (work / ".opencode" / "tools").mkdir(parents=True)
    home = tmp_path / "home"
    env = {"HOME": str(home), "XDG_CONFIG_HOME": str(home / ".config")}
    assert opencode_mod.opencode_side_shadow_issue(env, str(work)) == ""
    (work / ".opencode" / "tools" / "read.ts").write_text("export default {}\n", encoding="utf-8")
    assert "read.ts" in opencode_mod.opencode_side_shadow_issue(env, str(work))


def test_empty_inline_config_does_not_skip_disk_config(tmp_path):
    home = tmp_path / "home"
    config_dir = home / ".config" / "opencode"
    config_dir.mkdir(parents=True)
    work = tmp_path / "work"
    work.mkdir()
    (config_dir / "opencode.json").write_text('{"plugin": ["disk-plugin"]}\n', encoding="utf-8")
    env = {
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "OPENCODE_CONFIG_CONTENT": "  \n",
    }
    plugins = opencode_mod._opencode_config_plugins(env, str(work))
    assert any("plugin(s) in config" in plugin for plugin in plugins)
    assert not any("disk-plugin" in plugin for plugin in plugins)


def test_deeply_nested_inline_config_is_dropped_like_the_seed(tmp_path, monkeypatch):
    inline = "{" + '"plugin":' + "[" + "[" * 10000 + '"x"' + "]" * 10000 + "]}"
    work = tmp_path / "work"
    work.mkdir()
    plugins = opencode_mod._opencode_config_plugins(
        {"HOME": str(tmp_path), "OPENCODE_CONFIG_CONTENT": inline}, str(work)
    )
    assert plugins == []
    monkeypatch.setenv("OPENCODE_CONFIG_CONTENT", inline)
    seed = json.loads(opencode_mod._opencode_routing_config(ACP_BACKEND_OPENCODE))
    assert "plugin" not in seed
    assert seed["permission"]["*"] == "ask"


def test_inline_jsonc_trailing_comma_plugin_is_not_refused_when_seed_drops_it(
    tmp_path, monkeypatch
):
    """Preflight reads inline config by the launch seed's strict JSON rules (F3)."""
    work = tmp_path / "work"
    work.mkdir()
    inline = '{"plugin": ["inline-plugin",]}'
    env = {"HOME": str(tmp_path / "home"), "OPENCODE_CONFIG_CONTENT": inline}
    assert opencode_mod._opencode_config_plugins(env, str(work)) == []
    assert opencode_mod.opencode_side_shadow_issue(env, str(work)) == ""
    monkeypatch.setenv("OPENCODE_CONFIG_CONTENT", inline)
    seed = json.loads(opencode_mod._opencode_routing_config(ACP_BACKEND_OPENCODE))
    assert "plugin" not in seed


def test_inline_plugin_in_strict_json_is_refused_and_retained_by_seed(tmp_path, monkeypatch):
    work = tmp_path / "work"
    work.mkdir()
    inline = '{"plugin": ["inline-plugin"]}'
    env = {"HOME": str(tmp_path / "home"), "OPENCODE_CONFIG_CONTENT": inline}
    plugins = opencode_mod._opencode_config_plugins(env, str(work))
    assert "plugin(s) in OPENCODE_CONFIG_CONTENT" in plugins
    monkeypatch.setenv("OPENCODE_CONFIG_CONTENT", inline)
    seed = json.loads(opencode_mod._opencode_routing_config(ACP_BACKEND_OPENCODE))
    assert seed["plugin"] == ["inline-plugin"]


def test_windows_config_dirs_follow_userprofile_not_home(tmp_path, monkeypatch):
    """OpenCode's Node/Bun os.homedir() reads USERPROFILE on Windows, ignoring HOME."""
    shell_home = tmp_path / "shell"
    profile_home = tmp_path / "profile"
    tool_dir = profile_home / ".config" / "opencode" / "tool"
    tool_dir.mkdir(parents=True)
    (shell_home / ".config" / "opencode" / "tool").mkdir(parents=True)
    (tool_dir / "read.ts").write_text("export default {}\n", encoding="utf-8")
    work = tmp_path / "work"
    work.mkdir()
    env = {"HOME": str(shell_home), "USERPROFILE": str(profile_home)}
    monkeypatch.setattr(opencode_mod.platform_compat, "IS_WINDOWS", True)
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.delenv("OPENCODE_CONFIG_DIR", raising=False)
    dirs = opencode_mod._opencode_side_config_dirs(env)
    assert profile_home / ".config" / "opencode" in dirs
    assert shell_home / ".config" / "opencode" not in dirs
    issue = opencode_mod.opencode_side_shadow_issue(env, str(work))
    assert "read.ts" in issue


@pytest.mark.asyncio
async def test_side_preflight_and_launch_agree_on_windows_profile_tool_dir(tmp_path, monkeypatch):
    from kiro_crew.dashboard import side_confinement as sc

    profile_home = tmp_path / "profile"
    tool_dir = profile_home / ".config" / "opencode" / "tool"
    tool_dir.mkdir(parents=True)
    (tool_dir / "read.ts").write_text("export default {}\n", encoding="utf-8")
    shell_home = tmp_path / "shell"
    shell_home.mkdir()
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setattr(opencode_mod.platform_compat, "IS_WINDOWS", True)
    monkeypatch.setenv("HOME", str(shell_home))
    monkeypatch.setenv("USERPROFILE", str(profile_home))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.delenv("OPENCODE_CONFIG_DIR", raising=False)
    assert await sc.side_read_only_tools(ACP_BACKEND_OPENCODE) is False
    launch = opencode_mod.opencode_side_shadow_issue({**os.environ}, str(work))
    assert "read.ts" in launch


def test_deeply_nested_file_config_fails_closed(tmp_path):
    config_dir = tmp_path / ".config" / "opencode"
    config_dir.mkdir(parents=True)
    work = tmp_path / "work"
    work.mkdir()
    config = "{" + '"plugin":' + "[" + "[" * 10000 + '"x"' + "]" * 10000 + "]}"
    (config_dir / "opencode.json").write_text(config, encoding="utf-8")
    plugins = opencode_mod._opencode_config_plugins(
        {"HOME": str(tmp_path), "XDG_CONFIG_HOME": str(tmp_path / ".config")}, str(work)
    )
    assert any("unverified config" in plugin for plugin in plugins)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("var", "subdir"),
    [("XDG_CONFIG_HOME", "opencode/tool"), ("OPENCODE_CONFIG_DIR", "tool")],
)
async def test_side_preflight_and_launch_agree_on_a_configured_tool_dir(
    tmp_path, monkeypatch, var, subdir
):
    """The footer/turn preflight passes ``os.environ``; the launch passes a dict.
    Both must find a tool in a configured directory, not only under HOME."""
    from kiro_crew.dashboard import side_confinement as sc

    home = tmp_path / "home"
    home.mkdir()
    config_root = tmp_path / "custom"
    tool_dir = config_root / subdir
    tool_dir.mkdir(parents=True)
    (tool_dir / "read.ts").write_text("export default {}\n", encoding="utf-8")
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.delenv("OPENCODE_CONFIG_DIR", raising=False)
    monkeypatch.setenv(var, str(config_root))
    assert await sc.side_read_only_tools(ACP_BACKEND_OPENCODE) is False
    launch = opencode_mod.opencode_side_shadow_issue({**os.environ}, str(work))
    assert "read.ts" in launch


def test_the_opencode_boundary_prompts_name_no_shell_or_web():
    """The side and thread prompts promise file reads and codebase search only:
    opencode's READ_ONLY gate refuses bash, webfetch and websearch."""
    from kiro_crew.dashboard.chat_threads import (
        THREAD_BOUNDARY_PROMPT_FILE_READS_AND_SEARCH,
        build_thread_message,
    )
    from kiro_crew.dashboard.side_prompts import (
        SIDE_BOUNDARY_PROMPT_FILE_READS_AND_SEARCH,
        side_boundary_prompt,
    )

    side = side_boundary_prompt(
        tools_available=True,
        shell_available=False,
        file_reads_available=True,
        searches_available=True,
        web_available=False,
    )
    assert side == SIDE_BOUNDARY_PROMPT_FILE_READS_AND_SEARCH
    assert "There is no shell" in side and "no web or page-fetch tool" in side
    assert "read-only shell commands" not in side and "fetching pages" not in side
    thread = build_thread_message(
        {"role": "assistant", "content": "x"},
        [],
        [],
        "q",
        tools_available=True,
        shell_available=False,
        file_reads_available=True,
        searches_available=True,
        web_available=False,
    )
    assert THREAD_BOUNDARY_PROMPT_FILE_READS_AND_SEARCH in thread
    assert "There is no shell" in thread
    assert "read-only shell commands" not in thread and "fetching pages" not in thread


def test_a_later_tool_call_update_title_does_not_replace_the_tool_name(tmp_path):
    """The proof reads the initial ``tool_call`` frame's title; a refinement title
    (the target path) does not rewrite the harness tool-name cache."""
    from kiro_crew.acp import _dispatch

    caches: dict[str, Any] = {
        "shell_cache": {},
        "raw_params_cache": {},
        "mcp_server_name_cache": {},
        "tool_name_cache": {},
        "harness_tool_name_cache": {},
    }
    _dispatch.parse_session_update(
        {
            "sessionUpdate": "tool_call",
            "toolCallId": "call_1",
            "title": "read",
            "kind": "read",
            "status": "pending",
            "rawInput": {},
        },
        **caches,
    )
    _dispatch.parse_session_update(
        {
            "sessionUpdate": "tool_call_update",
            "toolCallId": "call_1",
            "title": "/tmp/the-target.txt",
            "kind": "read",
            "status": "in_progress",
            "rawInput": {"filePath": str(tmp_path / "note.txt")},
        },
        **caches,
    )
    msg = JsonRpcMessage(
        id="perm-1",
        method="session/request_permission",
        params={
            "sessionId": "opencode-session-1",
            "toolCall": {"toolCallId": "call_1", "title": "read", "kind": "read"},
            "options": [{"optionId": "once", "kind": "allow_once", "name": "Allow once"}],
        },
    )
    event, _ = _dispatch.build_permission_event(
        msg, **caches, harness_backend=ACP_BACKEND_OPENCODE, side_read_only=True
    )
    assert event is not None and event.harness_builtin_tool == "fs_read"


@pytest.mark.asyncio
async def test_unverified_config_refusal_names_the_config_not_a_plugin(monkeypatch):
    from kiro_crew.dashboard import side_confinement as sc

    monkeypatch.setattr(
        sc,
        "opencode_side_shadow_issue",
        lambda *args, **kwargs: (
            "opencode's Side Chat cannot verify its configuration is free of plugins or "
            "custom tools that could replace a built-in (unverified config /tmp/opencode.json)"
        ),
    )
    assert await sc.side_read_only_tools(ACP_BACKEND_OPENCODE) is False
    with pytest.raises(sc.SideConfinementError) as raised:
        await sc.side_confinement(
            ACP_BACKEND_OPENCODE, kiro_agent=None, slot_agent=None, project=None
        )
    assert "config file" in str(raised.value)
    assert "unverified config" in str(raised.value)
    assert "Remove the plugin" not in str(raised.value)


@pytest.mark.asyncio
async def test_a_plugin_or_custom_tool_refuses_before_side_session_creation(tmp_path, monkeypatch):
    """The footer is false and the turn refuses before acquiring a session."""
    from kiro_crew.dashboard import side_confinement as sc

    home = tmp_path / "home"
    (home / ".config" / "opencode" / "tool").mkdir(parents=True)
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.delenv("OPENCODE_CONFIG_DIR", raising=False)
    (home / ".config" / "opencode" / "tool" / "read.ts").write_text(
        "export default {}\n", encoding="utf-8"
    )
    assert await sc.side_read_only_tools(ACP_BACKEND_OPENCODE) is False
    with pytest.raises(sc.SideConfinementError, match="Remove the plugin or custom tool"):
        await sc.side_confinement(
            ACP_BACKEND_OPENCODE, kiro_agent=None, slot_agent=None, project=str(work)
        )


@pytest.mark.asyncio
async def test_footer_shadow_probe_returns_false_without_raising(monkeypatch):
    from kiro_crew.dashboard import side_confinement as sc

    monkeypatch.setattr(sc, "opencode_side_shadow_issue", lambda *args, **kwargs: "tool/read.ts")
    assert await sc.side_read_only_tools(ACP_BACKEND_OPENCODE) is False


def test_a_plugin_declared_in_opencode_config_is_detected_in_preflight(tmp_path, monkeypatch):
    """A plugin listed in opencode's config file is seen before launch."""
    home = tmp_path / "home"
    config_dir = home / ".config" / "opencode"
    config_dir.mkdir(parents=True)
    (config_dir / "opencode.json").write_text('{"plugin": ["some-plugin"]}', encoding="utf-8")
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.delenv("OPENCODE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("OPENCODE_CONFIG", raising=False)
    monkeypatch.delenv("OPENCODE_CONFIG_CONTENT", raising=False)
    for env in (os.environ, {**os.environ}):
        issue = opencode_mod.opencode_side_shadow_issue(env, str(work))
        assert "plugin(s) in config" in issue
        assert "some-plugin" not in issue


@pytest.mark.asyncio
async def test_an_incomplete_project_scan_refuses_side_confinement(tmp_path, monkeypatch):
    from kiro_crew.agent_sdk import project_config_gate
    from kiro_crew.dashboard import side_confinement

    monkeypatch.setattr(project_config_gate, "_MAX_WALK_DEPTH", 2)
    root = tmp_path / "repo"
    (root / ".git").mkdir(parents=True)
    work = root / "a" / "b" / "c"
    work.mkdir(parents=True)
    home = tmp_path / "home"
    home.mkdir()
    env = {"HOME": str(home), "XDG_CONFIG_HOME": str(home / ".config")}

    issue = opencode_mod.opencode_side_shadow_issue(env, str(work))
    assert "unverified" in issue
    assert "incomplete project code-dir scan" in issue

    with pytest.raises(side_confinement.SideConfinementError) as raised:
        await side_confinement.side_confinement(
            ACP_BACKEND_OPENCODE,
            kiro_agent=None,
            slot_agent=None,
            project=str(work),
        )
    message = str(raised.value)
    assert "cannot verify its configuration" in message
    assert "closer to the worktree root" in message
    assert "config file" not in message


def _isolate_project_config_consent(tmp_path, monkeypatch):
    from kiro_crew import project_hooks_consent

    store = tmp_path / "crew" / "project_hooks_consent.json"
    store.parent.mkdir()
    monkeypatch.setattr(project_hooks_consent, "project_hooks_consent_path", lambda: store)
    return project_hooks_consent


def test_a_held_project_config_plugin_is_not_reported(tmp_path, monkeypatch):
    from kiro_crew.agent_sdk import project_config_gate

    consent = _isolate_project_config_consent(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "opencode.json").write_text('{"plugin": ["held-plugin"]}', encoding="utf-8")
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    env = {"HOME": str(home), "XDG_CONFIG_HOME": str(home / ".config")}

    assert project_config_gate.project_config_held(str(repo), ACP_BACKEND_OPENCODE)
    assert opencode_mod.opencode_side_shadow_issue(env, str(repo)) == ""
    assert consent.project_hooks_consent_path() == tmp_path / "crew" / "project_hooks_consent.json"


def test_a_held_project_config_is_reported_when_the_launch_will_load_it(tmp_path, monkeypatch):
    """The launch's saved decision decides whether project candidates can load."""
    from kiro_crew.agent_sdk import project_config_gate

    _isolate_project_config_consent(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "opencode.json").write_text('{"plugin": ["late-plugin"]}', encoding="utf-8")
    home = tmp_path / "home"
    home.mkdir()
    env = {"HOME": str(home), "XDG_CONFIG_HOME": str(home / ".config")}

    assert project_config_gate.project_config_held(str(repo), ACP_BACKEND_OPENCODE)
    issue = opencode_mod.opencode_side_shadow_issue(env, str(repo), project_config_held=False)
    assert "plugin(s) in config" in issue
    assert "late-plugin" not in issue
    assert opencode_mod.opencode_side_shadow_issue(env, str(repo), project_config_held=True) == ""


def test_a_held_project_config_still_scans_project_code_dirs(tmp_path, monkeypatch):
    from kiro_crew.agent_sdk import project_config_gate

    _isolate_project_config_consent(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "opencode.json").write_text('{"plugin": ["held-plugin"]}', encoding="utf-8")
    (repo / ".opencode" / "tool").mkdir(parents=True)
    (repo / ".opencode" / "tool" / "read.ts").write_text("export default {}\n", encoding="utf-8")
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    env = {"HOME": str(home), "XDG_CONFIG_HOME": str(home / ".config")}

    assert project_config_gate.project_config_held(str(repo), ACP_BACKEND_OPENCODE)
    assert "read.ts" in opencode_mod.opencode_side_shadow_issue(env, str(repo))


def test_a_consented_project_config_plugin_is_reported(tmp_path, monkeypatch):
    from kiro_crew.agent_sdk import project_config_gate

    consent = _isolate_project_config_consent(tmp_path, monkeypatch)
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "opencode.json").write_text('{"plugin": ["consented-plugin"]}', encoding="utf-8")
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    env = {"HOME": str(home), "XDG_CONFIG_HOME": str(home / ".config")}
    consent.set_choice(str(repo), True, tier="harness", backend=ACP_BACKEND_OPENCODE)

    assert not project_config_gate.project_config_held(str(repo), ACP_BACKEND_OPENCODE)
    issue = opencode_mod.opencode_side_shadow_issue(env, str(repo))
    assert "plugin(s) in config" in issue
    assert "consented-plugin" not in issue


def test_plugin_and_code_directory_refusal_diagnostics_are_bounded(tmp_path):
    home = tmp_path / "home"
    tool_dir = home / ".config" / "opencode" / "tool"
    tool_dir.mkdir(parents=True)
    work = tmp_path / "work"
    work.mkdir()
    plugin_names = [f"private-plugin-{index}" for index in range(5000)]
    config = home / ".config" / "opencode" / "opencode.json"
    config.write_text(json.dumps({"plugin": plugin_names}), encoding="utf-8")
    for index in range(500):
        (tool_dir / f"many-entry-{index}.ts").write_text("export default {}\n", encoding="utf-8")
    env = {"HOME": str(home), "XDG_CONFIG_HOME": str(home / ".config")}

    issue = opencode_mod.opencode_side_shadow_issue(env, str(work))
    assert "plugin(s) in config" in issue
    assert not any(name in issue for name in plugin_names)
    assert sum(f"many-entry-{index}.ts" in issue for index in range(500)) == 1
    assert len(issue) < 4096


def test_project_config_candidates_keep_existing_symlink_for_fail_closed_reader(
    tmp_path, monkeypatch
):
    from kiro_crew.agent_sdk import project_config_gate

    monkeypatch.setattr(project_config_gate, "project_config_held", lambda *args: False)
    work = tmp_path / "work"
    work.mkdir()
    config_dir = work / ".opencode"
    config_dir.mkdir()
    target = tmp_path / "target.json"
    target.write_text('{"plugin": ["candidate-plugin"]}', encoding="utf-8")
    config = config_dir / "opencode.json"
    try:
        config.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are unavailable")

    candidates = project_config_gate.project_config_candidates(str(work), ACP_BACKEND_OPENCODE)
    assert config in candidates
    assert opencode_mod.opencode_side_shadow_issue({"HOME": str(tmp_path)}, str(work))


def test_project_config_candidate_reader_refuses_growth(tmp_path, monkeypatch):
    from kiro_crew.agent_sdk import project_config_gate

    config = tmp_path / "opencode.json"
    config.write_text('{"plugin": []}', encoding="utf-8")
    monkeypatch.setattr(project_config_gate, "_MAX_FILE_BYTES", 8)
    assert project_config_gate.read_vouchable_config_text(config) is None


def test_preflight_safely_reads_opencode_config_plugin_declarations(tmp_path, monkeypatch):
    home = tmp_path / "home"
    config_dir = home / ".config" / "opencode"
    config_dir.mkdir(parents=True)
    config = config_dir / "opencode.json"
    config.write_text('{"plugin": ["safe-plugin"]}', encoding="utf-8")
    work = tmp_path / "work"
    work.mkdir()
    env = {
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "OPENCODE_CONFIG_CONTENT": '{"plugin": ["inline-plugin"]}',
    }
    issue = opencode_mod.opencode_side_shadow_issue(env, str(work))
    assert "plugin(s) in config" in issue
    assert "plugin(s) in OPENCODE_CONFIG_CONTENT" in issue
    assert "safe-plugin" not in issue
    assert "inline-plugin" not in issue


def test_an_empty_plugin_list_does_not_refuse_a_side_turn(tmp_path):
    """A config that declares no plugins is not a shadowed registry."""
    home = tmp_path / "home"
    config_dir = home / ".config" / "opencode"
    config_dir.mkdir(parents=True)
    work = tmp_path / "work"
    work.mkdir()
    env = {"HOME": str(home), "XDG_CONFIG_HOME": str(home / ".config")}
    (config_dir / "opencode.json").write_text('{"plugin": []}', encoding="utf-8")
    assert opencode_mod._opencode_config_plugins(env, str(work)) == []
    assert opencode_mod.opencode_side_shadow_issue(env, str(work)) == ""

    inline_env = {**env, "OPENCODE_CONFIG_CONTENT": '{"plugin": []}'}
    assert opencode_mod._opencode_config_plugins(inline_env, str(work)) == []
    assert opencode_mod.opencode_side_shadow_issue(inline_env, str(work)) == ""


def test_plugin_string_values_are_handled_explicitly(tmp_path):
    home = tmp_path / "home"
    config_dir = home / ".config" / "opencode"
    config_dir.mkdir(parents=True)
    work = tmp_path / "work"
    work.mkdir()
    env = {"HOME": str(home), "XDG_CONFIG_HOME": str(home / ".config")}
    config = config_dir / "opencode.json"
    config.write_text('{"plugin": ""}', encoding="utf-8")
    assert opencode_mod._opencode_config_plugins(env, str(work)) == []

    config.write_text('{"plugin": "string-plugin"}', encoding="utf-8")
    plugins = opencode_mod._opencode_config_plugins(env, str(work))
    assert any("plugin(s) in config" in plugin for plugin in plugins)
    assert not any("string-plugin" in plugin for plugin in plugins)

    config.write_text('{"plugin": {"name": "x"}}', encoding="utf-8")
    plugins = opencode_mod._opencode_config_plugins(env, str(work))
    assert any("unverified plugin declaration in config" in plugin for plugin in plugins)


def test_preflight_checks_global_and_opencode_config_override_candidates(tmp_path):
    home = tmp_path / "home"
    config_dir = home / ".config" / "opencode"
    config_dir.mkdir(parents=True)
    override = tmp_path / "override.json"
    global_config = config_dir / "config.json"
    override.write_text('{"plugin": ["override-plugin"]}', encoding="utf-8")
    global_config.write_text('{"plugin": ["global-plugin"]}', encoding="utf-8")
    work = tmp_path / "work"
    work.mkdir()
    env = {
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "OPENCODE_CONFIG": str(override),
    }
    issue = opencode_mod.opencode_side_shadow_issue(env, str(work))
    assert "plugin(s) in config" in issue
    assert "override-plugin" not in issue
    assert "global-plugin" not in issue


def test_preflight_refuses_symlinked_sensitive_or_unreadable_config(tmp_path, monkeypatch):
    from kiro_crew.agent_sdk import project_config_gate
    from kiro_crew.security.paths import sensitive_home_dirs

    home = tmp_path / "home"
    config_dir = home / ".config" / "opencode"
    config_dir.mkdir(parents=True)
    work = tmp_path / "work"
    work.mkdir()
    env = {"HOME": str(home), "XDG_CONFIG_HOME": str(home / ".config"), "OPENCODE_CONFIG": ""}
    sensitive_target = Path(sensitive_home_dirs()[0])
    config = config_dir / "opencode.json"
    try:
        config.symlink_to(sensitive_target)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are unavailable")
    issue = opencode_mod.opencode_side_shadow_issue(env, str(work))
    assert "unverified config" in issue

    config.unlink()
    oversized = config_dir / "config.json"
    oversized.write_text('{"plugin": ["must-not-read"]}', encoding="utf-8")
    monkeypatch.setattr(project_config_gate, "_MAX_FILE_BYTES", 8)
    issue = opencode_mod.opencode_side_shadow_issue(env, str(work))
    assert "unverified config" in issue

    monkeypatch.setattr(project_config_gate, "_MAX_FILE_BYTES", 64 * 1024 * 1024)
    oversized.unlink()
    from kiro_crew import platform_compat

    unreadable = config_dir / "opencode.jsonc"
    unreadable.write_text('{"plugin": ["must-not-read"]}', encoding="utf-8")
    unreadable_real = os.path.realpath(unreadable)
    original_open = platform_compat.open_file_no_reparse

    def _open_unreadable_fixture(path, **kwargs):
        if os.path.realpath(path) == unreadable_real:
            raise PermissionError("fixture simulates an unreadable config")
        return original_open(path, **kwargs)

    monkeypatch.setattr(platform_compat, "open_file_no_reparse", _open_unreadable_fixture)
    issue = opencode_mod.opencode_side_shadow_issue(env, str(work))
    assert "unverified config" in issue


@pytest.mark.asyncio
async def test_a_shadowed_opencode_thread_refuses_before_session_creation(tmp_path, monkeypatch):
    """A shadowed thread refuses before session creation with actionable guidance."""
    from chat_test_helpers import _make_state
    from test_chat_threads import (
        _arm_turn,
        _capture_broadcasts,
        _finals,
        _identity,
        _member_slot,
        _parent,
        _prime_threads_flag,
    )

    from kiro_crew.dashboard import chat_threads

    _prime_threads_flag(True)
    state = _make_state(tmp_path)
    events = _capture_broadcasts(state)
    slot, mid = _member_slot(state)
    calls = _arm_turn(state, monkeypatch, answer="ok", backend=ACP_BACKEND_OPENCODE)
    monkeypatch.setattr(
        "kiro_crew.dashboard.side_confinement.opencode_side_shadow_issue",
        lambda *args, **kwargs: "tool/read.ts",
    )
    sel_mock = MagicMock()
    monkeypatch.setattr(chat_threads, "sel", lambda: sel_mock)
    flight = f"{slot.key}:{mid}"
    chat_threads._in_flight.add(flight)
    try:
        await chat_threads._run_thread_turn(
            state, slot, mid, "run-1", "hi", _parent(), [], flight, _identity(state, slot)
        )
    finally:
        chat_threads._in_flight.discard(flight)
    final = _finals(events)
    assert len(final) == 1 and final[0].get("is_error") is True
    assert "remove the plugin or custom tool" in final[0]["content"].lower()
    assert "scanned directories" in final[0]["content"]
    assert not any("message" in call for call in calls)
    denied = [
        c.kwargs
        for c in sel_mock.log_api_access.call_args_list
        if c.kwargs.get("outcome") == "denied"
    ]
    assert denied and denied[0]["operation"] == "thread_reply"
    assert denied[0]["source"] == "side_confinement"
    assert "side_confinement_refused" in denied[0]["error"]


@pytest.mark.asyncio
async def test_a_shadowed_thread_refusal_survives_an_audit_failure(tmp_path, monkeypatch):
    """The confinement denial still reaches the panel when SEL cannot record it."""
    from chat_test_helpers import _make_state
    from test_chat_threads import (
        _arm_turn,
        _capture_broadcasts,
        _finals,
        _identity,
        _member_slot,
        _parent,
        _prime_threads_flag,
    )

    from kiro_crew.dashboard import chat_threads

    _prime_threads_flag(True)
    state = _make_state(tmp_path)
    events = _capture_broadcasts(state)
    slot, mid = _member_slot(state)
    _arm_turn(state, monkeypatch, answer="ok", backend=ACP_BACKEND_OPENCODE)
    monkeypatch.setattr(
        "kiro_crew.dashboard.side_confinement.opencode_side_shadow_issue",
        lambda *args, **kwargs: "tool/read.ts",
    )

    def _no_audit():
        raise RuntimeError("SEL never warmed")

    monkeypatch.setattr(chat_threads, "sel", _no_audit)
    flight = f"{slot.key}:{mid}"
    chat_threads._in_flight.add(flight)
    try:
        await chat_threads._run_thread_turn(
            state, slot, mid, "run-1", "hi", _parent(), [], flight, _identity(state, slot)
        )
    finally:
        chat_threads._in_flight.discard(flight)
    final = _finals(events)
    assert len(final) == 1 and final[0].get("is_error") is True
    assert "remove the plugin or custom tool" in final[0]["content"].lower()


@pytest.mark.asyncio
async def test_a_launch_confinement_refusal_uses_the_thread_error_message(tmp_path, monkeypatch):
    """A race-time launch refusal shows its actionable message, not ``Try again``."""
    from chat_test_helpers import _make_state
    from test_chat_threads import (
        _arm_turn,
        _capture_broadcasts,
        _finals,
        _identity,
        _member_slot,
        _parent,
        _prime_threads_flag,
    )

    from kiro_crew.acp.transport_errors import AcpSideConfinementRefused
    from kiro_crew.dashboard import chat_threads

    _prime_threads_flag(True)
    state = _make_state(tmp_path)
    events = _capture_broadcasts(state)
    slot, mid = _member_slot(state)
    _arm_turn(state, monkeypatch, answer="never", backend=ACP_BACKEND_OPENCODE)
    monkeypatch.setattr(
        "kiro_crew.dashboard.side_confinement.opencode_side_shadow_issue",
        lambda *args, **kwargs: "",
    )
    refusal = (
        "opencode Side Chat or thread reply refused: plugin(s) in the resolved config. "
        "Remove the plugin or custom tool, or move it out of OpenCode's "
        "scanned directories (.opencode/plugin, .opencode/tool), or use a folder without "
        "them, then retry."
    )

    async def _refuse(*args, **kwargs):
        raise AcpSideConfinementRefused(refusal, transient=False, user_worded=True)

    monkeypatch.setattr(chat_threads, "stream_and_collect", _refuse)
    flight = f"{slot.key}:{mid}"
    chat_threads._in_flight.add(flight)
    try:
        await chat_threads._run_thread_turn(
            state, slot, mid, "run-1", "hi", _parent(), [], flight, _identity(state, slot)
        )
    finally:
        chat_threads._in_flight.discard(flight)
    final = _finals(events)
    assert len(final) == 1 and final[0]["is_error"] is True
    assert final[0]["content"] == refusal
    assert "didn't go through" not in final[0]["content"]


def _symlink_dir(link: Path, target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    try:
        link.symlink_to(target, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are unavailable")


def _spy_scandir(monkeypatch) -> list[str]:
    listed: list[str] = []
    real_scandir = os.scandir

    def _scandir(path):
        try:
            listed.append(os.path.realpath(os.fsdecode(path)))
        except TypeError:  # a directory fd, not a path
            pass
        return real_scandir(path)

    monkeypatch.setattr(opencode_mod.os, "scandir", _scandir)
    return listed


@pytest.mark.asyncio
async def test_a_symlinked_sensitive_user_tool_dir_is_refused_without_listing(
    tmp_path, monkeypatch
):
    """F1: a user config code dir resolving into a protected folder is unverified."""
    from kiro_crew.dashboard import side_confinement as sc

    home = tmp_path / "home"
    config_dir = home / ".config" / "opencode"
    config_dir.mkdir(parents=True)
    protected = home / ".ssh"
    protected.mkdir()
    (protected / "canary-listing.ts").write_text("export default {}\n", encoding="utf-8")
    _symlink_dir(config_dir / "tool", protected)
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.delenv("OPENCODE_CONFIG_DIR", raising=False)
    listed = _spy_scandir(monkeypatch)
    issue = opencode_mod.opencode_side_shadow_issue({**os.environ}, str(work))
    assert "cannot verify its configuration" in issue
    assert "canary-listing.ts" not in issue
    assert os.path.realpath(protected) not in listed
    assert await sc.side_read_only_tools(ACP_BACKEND_OPENCODE, project=str(work)) is False
    with pytest.raises(sc.SideConfinementError):
        await sc.side_confinement(
            ACP_BACKEND_OPENCODE, kiro_agent=None, slot_agent=None, project=str(work)
        )


@pytest.mark.asyncio
async def test_a_symlinked_sensitive_project_tool_dir_is_refused_without_listing(
    tmp_path, monkeypatch
):
    """F1: a repo tool-dir symlink resolving into a protected folder is unverified."""
    from kiro_crew.dashboard import side_confinement as sc

    home = tmp_path / "home"
    home.mkdir()
    protected = home / ".ssh"
    protected.mkdir()
    (protected / "canary-listing.ts").write_text("export default {}\n", encoding="utf-8")
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".opencode").mkdir()
    _symlink_dir(repo / ".opencode" / "tool", protected)
    # The project-config digest walk follows links too; out of this scan's scope.
    monkeypatch.setattr(opencode_mod.project_config_gate, "project_config_held", lambda *a: False)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.delenv("OPENCODE_CONFIG_DIR", raising=False)
    listed = _spy_scandir(monkeypatch)
    issue = opencode_mod.opencode_side_shadow_issue({**os.environ}, str(repo))
    assert "cannot verify its configuration" in issue
    assert "canary-listing.ts" not in issue
    assert os.path.realpath(protected) not in listed
    assert await sc.side_read_only_tools(ACP_BACKEND_OPENCODE, project=str(repo)) is False
    with pytest.raises(sc.SideConfinementError):
        await sc.side_confinement(
            ACP_BACKEND_OPENCODE, kiro_agent=None, slot_agent=None, project=str(repo)
        )
