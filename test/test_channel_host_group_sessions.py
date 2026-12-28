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

from kiro_crew.channel_host import bot_messaging, group_sessions
from kiro_crew.channel_host.settings import BotSpec

SERVER = "wecom-momo"
GROUP_KEY = "dashboard:chat-9-1"
BOT_CHAT = "dashboard:member-momo"


@pytest.fixture
def routes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The host's routes file: group wrA has a session; Alice's chat is the Bot's."""
    monkeypatch.setattr(group_sessions, "_state_root", lambda: tmp_path)
    path = group_sessions.routes_file(tmp_path, SERVER)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"momo": {"wrA": GROUP_KEY, "u:alice": BOT_CHAT}}))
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
        "toolsSettings": {"execute_bash": {"allowedCommands": [".*"]}},
        "mcpServers": {"kirocrew-core": {"command": "x", "autoApprove": ["*"]}},
    }
    out = group_sessions.group_session_spec(spec, GROUP_KEY)
    assert out["prompt"].startswith("You are Momo.") and "[WECOM GROUP wrA]" in out["prompt"]
    args = out["mcpServers"]["wecom"]["args"]
    assert args[args.index("--server") + 1] == SERVER
    assert args[-2:] == ["--only-conversation", "wrA"]
    assert out["allowedTools"] == ["@kirocrew-core/nothing_to_do"]
    assert "toolsSettings" not in out and "autoApprove" not in out["mcpServers"]["kirocrew-core"]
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


def test_an_unreadable_routes_file_holds_a_temporary_session_to_the_list(
    routes: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    routes.write_text("{not json")
    monkeypatch.setattr(group_sessions, "_temporary", lambda key: key == GROUP_KEY)
    assert group_sessions.tool_refusal(GROUP_KEY, "kirocrew-core", "memory_recall")
    assert group_sessions.tool_refusal(BOT_CHAT, "kirocrew-core", "memory_recall") == ""


@pytest.mark.asyncio
async def test_a_group_s_session_is_temporary_normal_and_in_its_own_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.dashboard.chat_utils import _ChatSlot
    from kiro_crew.dashboard.session_control_parts import session_create

    # The Bot's chat runs on Trust: its worker would inherit it at creation.
    child = _ChatSlot("chat-9-1")
    child._trust = child._trust_reads = True
    child.project = "/the/bot/s/repo"
    state = SimpleNamespace(_slots={"chat-9-1": child}, _restricted_keys=set())
    created: list[str] = []

    async def create(state: Any, *, caller_session_key: str, title: str) -> dict[str, str]:
        created.append(caller_session_key)
        return {"target": "chat-9-1"}

    async def home(get_state: Any, cfg_load: Any, crew_bot: str) -> str:
        return BOT_CHAT

    monkeypatch.setattr(session_create, "create_session", create)
    monkeypatch.setattr(bot_messaging, "open_home_session", home)
    monkeypatch.setattr(group_sessions, "group_root", lambda server: tmp_path / server)
    monkeypatch.setattr(
        "kiro_crew.channel_host.deliver._resolve_slot", _resolve(state), raising=True
    )
    key = await group_sessions.open_group_session(lambda: state, "Momo", SERVER, "momo", "wrA")
    assert key == GROUP_KEY and created == [BOT_CHAT]
    assert child.memory_mode == "temporary" and GROUP_KEY in state._restricted_keys
    assert child._trust is False and child._trust_reads is False
    folder = group_sessions.group_folder(tmp_path / SERVER, "momo", "wrA")
    assert child.project == str(folder) and folder.is_dir()
    # Each group its own folder.
    assert folder != group_sessions.group_folder(tmp_path / SERVER, "momo", "wrB")


def _resolve(state: Any) -> Any:
    async def resolve(st: Any, key: str) -> Any:
        return state._slots.get(key.removeprefix("dashboard:"))

    return resolve
