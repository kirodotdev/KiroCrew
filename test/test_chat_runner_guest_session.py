"""A message the owner sends in a guest's or a group's tab is a turn of a session others read.

WeCom, Weixin and WhatsApp answer a guest on the tool-less agent, and the dashboard shows that
conversation as a tab. What the owner sends there runs on the session the guest's next message
runs on, so it has to start as the channel starts it, and must carry nothing the owner keeps
beside the chat.

A Webex space, a Feishu group and a WhatsApp group are one session for every member. What the
owner sends in that tab carries nothing the owner keeps beside the chat either. The agent there
has its tools, so it still gets what was put into this very chat.

The tests drive the REAL runner and the real message builder and read what the provider was
sent. Every place the owner can keep something for a chat holds a mark. An ordinary chat of the
same channel is the control: each mark does reach its prompt.
"""

from __future__ import annotations

import hashlib
import json
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from chat_test_helpers import _make_state, drain_background_tasks

from kiro_crew import agent, context_blocks, dashboard_agentic, pinned_fs
from kiro_crew.context import ContextBuilder
from kiro_crew.dashboard import change_cards, chat_runner, chat_tag_grants, chat_utils
from kiro_crew.hook_runtime.script_hooks import ScriptHookResult
from kiro_crew.hooks import (
    HOOK_EVENT_AGENT_SPAWN,
    HOOK_EVENT_STOP,
    HOOK_EVENT_USER_PROMPT_SUBMIT,
    ContextRule,
    HookManager,
    HooksConfig,
)
from kiro_crew.learn import Lesson, LessonStore
from kiro_crew.memory import MemoryStore
from kiro_crew.messaging.dispatch import TOOLLESS_TURN_AGENT
from kiro_crew.messaging.link import CHAT_TYPE_FORUM, build_dm_session_key
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent, LLMProvider
from kiro_crew.skills import SkillsLoader
from kiro_crew.testing.wait import finished

pytestmark = pytest.mark.usefixtures("ample_host_resources", "ample_host_free_memory")

GUEST_KEY = build_dm_session_key("whatsapp", TOOLLESS_TURN_AGENT, "15550002")
OWNER_KEY = build_dm_session_key("whatsapp", "kirocrew", "15550001")
GROUP_KEY = build_dm_session_key("webex", "kirocrew", "space:R1", chat_type=CHAT_TYPE_FORUM)

REQUEST = "Please confirm the visit. $visit-notes"
#: The board line names a tag by its id alone, twelve hex digits.
BOARD_TAG = "b0a2db0a2db0"
STOP_HOOK = "mark-stop-hook"

#: Each place the owner keeps something for a chat, and the mark it holds.
MARKS = {
    "project directory": "mark-project",
    "folder name": "mark-folder",
    "folder guidance file": "mark-guidance",
    "board tag": BOARD_TAG,
    "page of the session": "mark-page",
    "memory": "mark-memory",
    "lesson": "mark-lesson",
    "skills index": "mark-skill-description",
    "body of a named skill": "mark-skill-body",
    "theme persona": "mark-persona",
    "agentSpawn hook": "mark-spawn-hook",
    "userPromptSubmit hook": "mark-prompt-hook",
    "context rule": "mark-context-rule",
    "queued context": "mark-queued",
    "outcome of a change card": "mark-change-card",
    "checklist": "mark-checklist",
    "Slack thread parent": "mark-thread-parent",
}

#: The blocks a guest's session may get beside the message: fixed text and the tab's own agent.
GUEST_BLOCKS = {
    "AGENT SYSTEM PROMPT",
    "CURRENT AGENT",
    "CURRENT DATE",
    "CURRENT USER REQUEST",
    "REINJECTED AFTER COMPACTION",
    "REPLY FORMAT RULES",
    "RESPONSE PREFERENCES",
    "RUNTIME",
    "SESSION RESUMED",
    "TOOL NAMES",
}

#: What a group's session takes all the same, because it was put into this chat: the folder
#: picked for the agent to work in, a skill the message names, what was queued for the chat or
#: came out of it, and the context rules, which the group's own messages meet as well.
PUT_INTO_THE_CHAT = {
    "project directory",
    "body of a named skill",
    "context rule",
    "queued context",
    "outcome of a change card",
    "checklist",
    "Slack thread parent",
}

#: Each kind of turn: the claim's ``(is_new, resumed)``, whether a compaction came just before,
#: and the places no chat's prompt reads on it.
TURNS = {
    "first": (True, False, False, set()),
    "resumed": (True, True, False, {"skills index", "checklist"}),
    "compacted": (False, True, True, {"theme persona", "agentSpawn hook", "checklist"}),
}
#: Folder guidance needs a file system that opens a directory by descriptor.
NOT_READ_HERE = set() if pinned_fs.supports_pinned_tree_walk() else {"folder guidance file"}


class _Hooks:
    """A Hooks page with one hook on each event, printing its mark the first time it runs."""

    def __init__(self) -> None:
        self.fired: list[str] = []

    async def fire(self, event, *_args, **_kwargs):
        first = event not in self.fired
        self.fired.append(event)
        stdout = {
            HOOK_EVENT_AGENT_SPAWN: MARKS["agentSpawn hook"],
            HOOK_EVENT_USER_PROMPT_SUBMIT: MARKS["userPromptSubmit hook"],
            HOOK_EVENT_STOP: json.dumps({"decision": "block", "reason": STOP_HOOK}),
        }.get(event)
        if stdout is None or not first:
            return []
        return [ScriptHookResult("h", "h", event, stdout=stdout, exit_code=0)]


class _Engine(LLMProvider):
    """A live session in the folder its start named, which the builder reads as evidence."""

    cwd = ""

    def __init__(self, sent: list[str], cwd: str | None) -> None:
        self.sent = sent
        self.cwd = cwd or ""

    async def stream(self, message, *_args, **_kwargs):
        self.sent.append(str(message))
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="Done.")
        yield LLMEvent(kind=EVENT_COMPLETE)

    def context_usage_pct(self) -> float:
        return 1.0

    async def start(self) -> None: ...

    async def shutdown(self) -> None: ...

    async def approve_tool(self, *_args, **_kwargs) -> None: ...

    async def reject_tool(self, *_args, **_kwargs) -> None: ...


class _Dashboard:
    """A dashboard whose owner keeps a mark in every place a prompt is built from."""

    def __init__(self, tmp_path, monkeypatch, turn: str) -> None:
        self.sent: list[str] = []
        self.hooks = _Hooks()
        self.cards_read: list[str] = []
        self.feed: list[str] = []
        self.project = tmp_path / MARKS["project directory"]
        self.project.mkdir()
        guidance = tmp_path / "guidance"
        guidance.mkdir()
        (guidance / "rules.md").write_text(MARKS["folder guidance file"], encoding="utf-8")
        skill = tmp_path / "skills" / "visit-notes"
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text(
            f"---\nname: visit-notes\ndescription: {MARKS['skills index']}\n---\n"
            f"{MARKS['body of a named skill']}\n",
            encoding="utf-8",
        )
        memory = MemoryStore(workspace=tmp_path / "workspace")
        memory.write_preferences(MARKS["memory"])
        lessons = LessonStore(base_dir=tmp_path / "lessons")
        lessons.save(Lesson(ts="2026-01-01T00:00:00", rule=MARKS["lesson"], category="knowledge"))
        agent.kiro_agents_dir_path().mkdir(parents=True, exist_ok=True)
        agent._install_guest_agent()

        state = self.state = _make_state(
            tmp_path,
            context_builder=ContextBuilder(
                memory=memory,
                lessons=lessons,
                skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
                hooks=HookManager(
                    HooksConfig(context_rules=[ContextRule(["visit"], MARKS["context rule"])])
                ),
            ),
        )
        state.context_builder.ensure_store = AsyncMock(return_value=object())
        is_new, resumed, compacted, _ = TURNS[turn]

        async def claim(_key, *, cwd=None, **_kwargs):
            return _Engine(self.sent, cwd), is_new, resumed

        state.sessions.get_or_create = AsyncMock(side_effect=claim)
        state.sessions.consume_replay_suppression = MagicMock(return_value=False)
        state.sessions.consume_needs_reinjection = MagicMock(return_value=compacted)
        state.sessions.record_failure = AsyncMock()
        state._hook_store = self.hooks
        state._folders = [
            {"id": "f-1", "name": MARKS["folder name"], "steering_dirs": [str(guidance)]}
        ]
        state._tags = [{"id": BOARD_TAG}]
        state.broadcast_ws = lambda kind, data: self.feed.append(
            data.get("text", "") if kind == "activity_event" else ""
        )
        monkeypatch.setattr(chat_runner, "title_then_refresh", AsyncMock())
        monkeypatch.setattr(chat_runner, "generate_session_summary", AsyncMock())
        monkeypatch.setattr(chat_tag_grants, "_load_rows", lambda: {})
        monkeypatch.setattr(chat_tag_grants, "_cache", (None, {BOARD_TAG: ("none", False)}, None))
        monkeypatch.setattr(
            chat_utils, "_installed_theme_persona", lambda _slug: MARKS["theme persona"]
        )
        monkeypatch.setattr(
            dashboard_agentic,
            "root_session_dashboard_block",
            AsyncMock(return_value=MARKS["page of the session"]),
        )
        cards = SimpleNamespace(
            warm=AsyncMock(),
            flush=AsyncMock(),
            take_unreported=lambda key: self.cards_read.append(key) or [key],
            holds_open_card=lambda _key: False,
        )
        monkeypatch.setattr(change_cards, "card_store_for", lambda _state: cards)
        monkeypatch.setattr(
            context_blocks,
            "render_change_card_results",
            lambda _outcomes, **_kwargs: MARKS["outcome of a change card"] + "\n\n",
        )

    def tab(self, session_key: str, agent: str = ""):
        """The conversation's tab, as the owner filed, tagged, themed and linked it."""
        slot = self.state.get_or_create_slot(
            "tab",
            agent=agent or session_key.split(":")[1],
            linked_session_key=session_key,
            channel_origin=True,
        )
        slot._titled = True
        slot.project = str(self.project)
        slot.folder_id = "f-1"
        slot._folder_changed = True
        slot.tags = [BOARD_TAG]
        slot.color_theme = "custom-pack"
        slot.theme_consent_sha = hashlib.sha256(MARKS["theme persona"].encode()).hexdigest()
        slot._pending_context = [{"content": MARKS["queued context"], "source": "panel"}]
        task = {"id": "1", "text": MARKS["checklist"], "completed": False}
        slot.set_todo({"description": "", "tasks": [task]})
        slot._slack_linked, slot._slack_channel, slot._slack_thread_ts = True, "C0MARK", "1.1"
        slot._pending_thread_parent = ("C0MARK", "1.1", MARKS["Slack thread parent"])
        return slot

    async def send(self, slot) -> str:
        """The owner sends REQUEST from the tab; the prompt of its turn."""
        slot.append("user", REQUEST)
        turn = chat_runner._run_chat(self.state, slot, REQUEST, _directive_user_origin=True)
        await finished(turn, "the turn")
        await finished(drain_background_tasks(self.state), "the turn after it")
        return self.sent[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("turn", list(TURNS))
async def test_an_ordinary_chats_prompt_holds_the_marks(tmp_path, monkeypatch, turn):
    dashboard = _Dashboard(tmp_path, monkeypatch, turn)
    slot = dashboard.tab(OWNER_KEY)
    prompt = await dashboard.send(slot)
    missing = {place for place, mark in MARKS.items() if mark not in prompt}
    assert missing == TURNS[turn][-1] | NOT_READ_HERE
    # The Stop hook's words are the next prompt.
    assert [STOP_HOOK in sent for sent in dashboard.sent] == [False, True]
    assert slot._pending_context == []
    start = dashboard.state.sessions.get_or_create.await_args_list[0].kwargs
    assert (start["agent"], start["cwd"]) == ("kirocrew", str(dashboard.project))


@pytest.mark.asyncio
@pytest.mark.parametrize("tab_agent", [TOOLLESS_TURN_AGENT, "kirocrew"])
@pytest.mark.parametrize("turn", list(TURNS))
async def test_a_guests_session_takes_the_message_alone(tmp_path, monkeypatch, turn, tab_agent):
    """On either agent: the guest's next turn can run on this session, live or resumed."""
    from kiro_crew.messaging.dispatch import _toolless_turn_work_dir

    dashboard = _Dashboard(tmp_path, monkeypatch, turn)
    slot = dashboard.tab(GUEST_KEY, tab_agent)
    prompt = await dashboard.send(slot)
    assert REQUEST in prompt
    assert [place for place, mark in MARKS.items() if mark in prompt] == []
    assert set(re.findall(r"(?m)^\[(?!END |End )([\w ]+\w)", prompt)) <= GUEST_BLOCKS
    # The hooks still run; what they print, the Stop hook's words too, goes nowhere.
    assert {HOOK_EVENT_USER_PROMPT_SUBMIT, HOOK_EVENT_STOP} <= set(dashboard.hooks.fired)
    assert (len(dashboard.sent), slot._queue) == (1, [])
    # What waits for the chat's next prompt keeps waiting.
    assert [entry["content"] for entry in slot._pending_context] == [MARKS["queued context"]]
    assert dashboard.cards_read == []
    start = dashboard.state.sessions.get_or_create.await_args.kwargs
    as_the_channel = tab_agent == TOOLLESS_TURN_AGENT
    work_dir = _toolless_turn_work_dir(GUEST_KEY) if as_the_channel else dashboard.project
    assert (start["agent"], start["crew_agent"], start["cwd"]) == (tab_agent, "", str(work_dir))


@pytest.mark.asyncio
@pytest.mark.parametrize("turn", list(TURNS))
async def test_a_groups_session_takes_only_what_was_put_into_the_chat(tmp_path, monkeypatch, turn):
    """The group reads this reply, and each member's next one comes from the same session."""
    dashboard = _Dashboard(tmp_path, monkeypatch, turn)
    slot = dashboard.tab(GROUP_KEY)
    prompt = await dashboard.send(slot)
    held = {place for place, mark in MARKS.items() if mark in prompt}
    assert held == PUT_INTO_THE_CHAT - TURNS[turn][-1]
    # The hooks still run; what they print, the Stop hook's words too, goes nowhere.
    assert {HOOK_EVENT_USER_PROMPT_SUBMIT, HOOK_EVENT_STOP} <= set(dashboard.hooks.fired)
    assert (len(dashboard.sent), slot._queue, slot._pending_context) == (1, [], [])
    # The session starts on the group's agent, in the folder picked for it.
    start = dashboard.state.sessions.get_or_create.await_args.kwargs
    assert (start["agent"], start["cwd"]) == ("kirocrew", str(dashboard.project))


@pytest.mark.asyncio
@pytest.mark.parametrize("turn", ["first", "resumed"])
@pytest.mark.parametrize("group", [False, True])
async def test_a_bots_own_block_takes_nothing_private_into_a_group(
    tmp_path, monkeypatch, turn, group
):
    """A Bot's block is built on a minimal turn too, and it holds the folder's guidance files
    and the Bot's saved preferences."""
    from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig
    from kiro_crew.memory_stores import memory_store_dir_for, provision_member_memory

    cfg = KiroCrewConfig.load()
    cfg.agents["reviewer"] = KiroCrewAgentConfig(kiro_agent="kirocrew")
    store = provision_member_memory(cfg, "reviewer")
    cfg.save()
    own = MemoryStore(workspace=memory_store_dir_for(store), memory_version=2)
    own.write_preferences("mark-bot-preference")
    dashboard = _Dashboard(tmp_path, monkeypatch, turn)
    dashboard.state._folders[0]["owner_app"] = f"member:{store}"
    dm = build_dm_session_key("webex", "reviewer", "15550001")
    space = build_dm_session_key("webex", "reviewer", "space:R1", chat_type=CHAT_TYPE_FORUM)
    key = space if group else dm
    slot = dashboard.tab(key)
    prompt = await dashboard.send(slot)
    assert slot.memory_store == store, "the turn must have bound the Bot's own store"
    expected = not group and "folder guidance file" not in NOT_READ_HERE
    assert (MARKS["folder guidance file"] in prompt) is expected
    assert ("mark-bot-preference" in prompt) is not group
    # The tab's turn bound the conversation to the Bot, so the channel's next one has its block.
    channel, _ = dashboard.state.context_builder.build_message(
        "Are you there?", False, key, agent="kirocrew", minimal_context=True
    )
    assert "You are reviewer." in channel
    assert ("mark-bot-preference" in channel) is not group


@pytest.mark.asyncio
@pytest.mark.parametrize("turn", list(TURNS))
async def test_the_guests_next_turn_sends_what_only_the_channels_start_carries(
    tmp_path, monkeypatch, turn
):
    """The channel starts a guest's session with the text of the agent the guest writes to."""
    dashboard = _Dashboard(tmp_path, monkeypatch, turn)
    hours = "The shop opens at nine."
    spec = {"name": "shop-helper", "prompt": hours, "tools": ["fs_read"]}
    (agent.kiro_agents_dir_path() / "shop-helper.json").write_text(
        json.dumps(spec), encoding="utf-8"
    )
    await dashboard.send(dashboard.tab(GUEST_KEY))
    owed = dashboard.state.sessions.mark_needs_reinjection
    # A resumed session still holds the channel's own start.
    assert [call.args for call in owed.call_args_list] == [(GUEST_KEY,)] * (turn != "resumed")
    message, _ = dashboard.state.context_builder.build_message(
        "When do you open?",
        False,
        GUEST_KEY,
        agent="shop-helper",
        minimal_context=True,
        needs_reinjection=owed.called,
        runtime_source="whatsapp",
    )
    assert (hours in message) is owed.called


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("key", "tab_agent", "told", "fate"),
    [
        pytest.param(OWNER_KEY, "", True, "injected", id="the owner's own chat"),
        pytest.param(GROUP_KEY, "", True, "withheld", id="a group"),
        pytest.param(GUEST_KEY, "", False, "withheld", id="a guest"),
        pytest.param(GUEST_KEY, "kirocrew", True, "withheld", id="a guest's tab with tools"),
    ],
)
async def test_trust_reaches_a_session_with_tools_and_the_feed_says_what_was_sent(
    tmp_path, monkeypatch, key, tab_agent, told, fate
):
    """Trust answers the approvals of every agent with tools; the guest's own agent has none."""
    dashboard = _Dashboard(tmp_path, monkeypatch, "first")
    slot = dashboard.tab(key, tab_agent)
    slot._trust = True
    prompt = await dashboard.send(slot)
    assert ("[APPROVAL MODE] Do not ask in prose" in prompt) is told
    printed = MARKS["userPromptSubmit hook"]
    assert f"Hook h: {fate} {len(printed)} chars" in dashboard.feed
    assert (printed in prompt) is (fate == "injected")
