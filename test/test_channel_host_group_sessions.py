"""A WeCom group's own session: what opens it, what it runs with, what it may call.

Each group a Bot lists gets a temporary session in normal mode with its own folder,
whatever the Bot's own chat holds; its spec mounts the WeCom facade for that group
alone, and of Kiro Crew's tools it keeps ``nothing_to_do``.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import group_session_record
from kiro_crew.channel_host import bot_messaging, group_sessions
from kiro_crew.channel_host.settings import BotSpec

SERVER = "wecom-momo"
GROUP_KEY = "dashboard:chat-9-1"
BOT_CHAT = "dashboard:member-momo"


@pytest.fixture
def routes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The gateway's record that GROUP_KEY is group wrA's session; the Bot's chat has none."""
    monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: tmp_path)
    path = group_session_record.marker(GROUP_KEY)
    path.parent.mkdir(parents=True)
    record = {"server": SERVER, "bot": "momo", "group": "wrA", "crew_bot": "Momo"}
    path.write_text(json.dumps(record))
    return path


def test_a_wecom_bot_takes_only_the_groups_it_lists() -> None:
    empty = BotSpec("momo", "s", ("alice",))
    listed = BotSpec("momo", "s", ("alice",), allow_conversations=("wrA",))
    assert empty.listens_in("u:alice", "wecom") and not empty.listens_in("wrA", "wecom")
    assert listed.listens_in("wrA", "wecom") and not listed.listens_in("wrB", "wecom")
    assert listed.listens_in("u:bob", "wecom")
    # Slack is unchanged: an empty list is every conversation.
    assert empty.listens_in("C1", "slack")


def test_a_group_session_gets_its_brief_its_group_s_facade_and_nothing_unasked(
    routes: Path,
) -> None:
    spec = {
        "prompt": "You are Momo.",
        "tools": ["*"],
        "allowedTools": ["@kirocrew-core/memory_recall", "execute_bash"],
        "toolsSettings": {
            "execute_bash": {"allowedCommands": [".*"]},
            "fs_read": {"deniedPaths": ["/secret"]},
        },
        "mcpServers": {
            "kirocrew-core": {"command": "kirocrew", "args": ["mcp-core"], "autoApprove": ["*"]}
        },
    }
    out = group_sessions.group_session_spec(spec, GROUP_KEY)
    assert out["prompt"].startswith("You are Momo.") and "[WECOM GROUP wrA]" in out["prompt"]
    args = out["mcpServers"]["wecom"]["args"]
    assert args[args.index("--server") + 1] == SERVER
    assert args[-4:] == ["--only-conversation", "wrA", "--owner", "Momo"]
    assert out["allowedTools"] == ["@kirocrew-core/nothing_to_do"]
    # The grants go; the Bot's own denial stays.
    assert out["toolsSettings"] == {"fs_read": {"deniedPaths": ["/secret"]}}
    assert "autoApprove" not in out["mcpServers"]["kirocrew-core"]
    assert "@wecom" in out["tools"] and "*" not in out["tools"] and "session" not in out["tools"]
    # The Bot's own chat, and any other session, are not changed.
    assert group_sessions.group_session_spec(spec, BOT_CHAT) is spec
    assert group_sessions.group_session_spec(spec, "dashboard:other") is spec


def test_a_group_session_may_call_only_nothing_to_do(routes: Path) -> None:
    refusal = group_sessions.tool_refusal(GROUP_KEY, "kirocrew-core", "memory_recall")
    assert refusal == group_sessions.GROUP_TOOL_REFUSAL
    assert group_sessions.tool_refusal(GROUP_KEY, "kirocrew-core", "nothing_to_do") == ""
    assert group_sessions.tool_refusal(BOT_CHAT, "kirocrew-core", "memory_recall") == ""


def test_the_shared_gate_refuses_a_group_session_s_call_before_it_runs(routes: Path) -> None:
    from kiro_crew import mcp_shared_calls

    ran: list[str] = []
    out = mcp_shared_calls.call_tool_with_logging(
        "memory_recall",
        {},
        lambda name, args: args,
        lambda name, args: ran.append(name) or "ok",
        GROUP_KEY,
        "kirocrew-core",
    )
    assert out == group_sessions.GROUP_TOOL_REFUSAL and ran == []


def test_an_unreadable_record_fails_closed(routes: Path) -> None:
    routes.write_text("{not json")
    assert group_sessions.tool_refusal(GROUP_KEY, "kirocrew-core", "memory_recall")
    assert group_sessions.tool_refusal(BOT_CHAT, "kirocrew-core", "memory_recall") == ""
    # The session does not start with the Bot's ordinary spec.
    with pytest.raises(ValueError):
        group_sessions.group_session_spec({"prompt": "x"}, GROUP_KEY)


@pytest.mark.asyncio
async def test_a_group_s_session_is_temporary_normal_and_in_its_own_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.dashboard.chat_utils import _ChatSlot
    from kiro_crew.dashboard.session_control_parts import session_create

    # The Bot's chat runs on Trust: its worker would inherit it at creation.
    child = _ChatSlot("chat-9-1")
    child._trust = child._trust_reads = True
    state = SimpleNamespace(_slots={"chat-9-1": child}, _restricted_keys=set())
    created: list[tuple[str, str, str]] = []
    started: list[Any] = []

    async def create(state: Any, *, caller_session_key: str, title: str, **birth: Any) -> Any:
        created.append((caller_session_key, birth["memory_mode"], birth["project_dir"]))
        # No background start from the create: it starts once its record is written.
        assert birth["eager_start"] is False and not started
        child.memory_mode, child.project = birth["memory_mode"], birth["project_dir"]
        return {"target": "chat-9-1"}

    async def home(get_state: Any, cfg_load: Any, crew_bot: str) -> str:
        return BOT_CHAT

    monkeypatch.setattr(session_create, "create_session", create)
    monkeypatch.setattr(bot_messaging, "open_home_session", home)
    monkeypatch.setattr(group_sessions, "group_root", lambda server: tmp_path / server)
    monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: tmp_path / "state")
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_runner.schedule_eager_spawn",
        lambda st, slot: started.append(slot),
    )
    monkeypatch.setattr(
        "kiro_crew.channel_host.deliver._resolve_slot", _resolve(state), raising=True
    )
    key = await group_sessions.open_group_session(lambda: state, "Momo", SERVER, "momo", "wrA")
    folder = group_sessions.group_folder(tmp_path / SERVER, "momo", "wrA")
    # Temporary and in its own folder from the birth record, so a restart keeps both.
    assert key == GROUP_KEY and created == [(BOT_CHAT, "temporary", str(folder))]
    assert child.memory_mode == "temporary" and GROUP_KEY in state._restricted_keys
    assert child._trust is False and child._trust_reads is False
    assert child.project == str(folder) and folder.is_dir()
    # Its record is on disk, and its start armed again after it.
    assert group_sessions.route_of(GROUP_KEY) == (SERVER, "momo", "wrA", "Momo")
    assert started == [child] and child._project_picked is True
    # Each group its own folder.
    assert folder != group_sessions.group_folder(tmp_path / SERVER, "momo", "wrB")


@pytest.mark.asyncio
async def test_a_session_whose_record_cannot_be_written_is_closed_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import atomic_write as aw
    from kiro_crew.dashboard.chat_api import slot_lifecycle
    from kiro_crew.dashboard.chat_utils import _ChatSlot
    from kiro_crew.dashboard.session_control_parts import session_create

    child = _ChatSlot("chat-9-1")
    state = SimpleNamespace(_slots={"chat-9-1": child}, _restricted_keys=set())
    closed: list[str] = []

    async def create(state: Any, **_kw: Any) -> Any:
        return {"target": "chat-9-1"}

    async def home(*_a: Any) -> str:
        return BOT_CHAT

    async def close(state: Any, slot: Any, name: str, **_kw: Any) -> None:
        closed.append(name)

    def no_write(*_a: Any, **_k: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(session_create, "create_session", create)
    monkeypatch.setattr(bot_messaging, "open_home_session", home)
    monkeypatch.setattr(group_sessions, "group_root", lambda server: tmp_path / server)
    monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: tmp_path / "state")
    monkeypatch.setattr(slot_lifecycle, "close_slot", close)
    monkeypatch.setattr(aw, "atomic_write", no_write)
    assert (
        await group_sessions.open_group_session(lambda: state, "Momo", SERVER, "m", "wrA") is None
    )
    # Unrecorded, it would run as an ordinary worker: it is closed, not left open.
    assert closed == ["chat-9-1"]


def test_a_group_spec_keeps_only_crew_servers_and_the_bot_s_own_tool_picks(routes: Path) -> None:
    spec = {
        "tools": ["@wecom/send_message", "@github", "@kirocrew-core", "@kirocrew-x", "fs_read"],
        "mcpServers": {
            "github": {"command": "gh"},
            "kirocrew-core": {"command": "kirocrew", "args": ["mcp-core"]},
            # Takes the prefix, but is no server Kiro Crew writes.
            "kirocrew-x": {"command": "npx", "args": ["some-server"]},
            "wecom": {"command": "old", "disabledTools": ["upload_file"]},
        },
    }
    out = group_sessions.group_session_spec(spec, GROUP_KEY)
    # An unrelated server is gone entirely, not only its pre-approvals.
    assert set(out["mcpServers"]) == {"kirocrew-core", "wecom"}
    assert out["tools"] == ["@wecom/send_message", "@kirocrew-core", "fs_read"]
    # A tool the Bot's spec turned off stays off in the group.
    assert out["mcpServers"]["wecom"]["disabledTools"] == ["upload_file"]
    # A WeCom server the Bot's spec switched off stays off.
    off = {"tools": ["*"], "mcpServers": {"wecom": {"disabled": True}}}
    out = group_sessions.group_session_spec(off, GROUP_KEY)
    assert "wecom" not in out["mcpServers"] and "*" not in out["tools"]


def test_the_group_gate_asks_the_calling_session_not_a_label(
    routes: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import mcp_caller, mcp_shared_calls

    # The computer server passes its label, not the caller: the stamp names the group.
    monkeypatch.setattr(
        mcp_caller, "current_caller", lambda: SimpleNamespace(session_key=GROUP_KEY)
    )
    ran: list[str] = []
    out = mcp_shared_calls.call_tool_with_logging(
        "computer_click",
        {},
        lambda name, args: args,
        lambda name, args: ran.append(name) or "ok",
        "mcp_computer",
        "kirocrew-computer",
    )
    assert out == group_sessions.GROUP_TOOL_REFUSAL and ran == []


def test_a_bot_s_profile_mode_skips_its_group_sessions(routes: Path) -> None:
    from kiro_crew.dashboard import crewmate_approval

    assert crewmate_approval._keeps_own_mode(GROUP_KEY) is True
    assert crewmate_approval._keeps_own_mode(BOT_CHAT) is False
    routes.write_text("{not json")
    assert crewmate_approval._keeps_own_mode(GROUP_KEY) is True


def _resolve(state: Any) -> Any:
    async def resolve(st: Any, key: str) -> Any:
        return state._slots.get(key.removeprefix("dashboard:"))

    return resolve
