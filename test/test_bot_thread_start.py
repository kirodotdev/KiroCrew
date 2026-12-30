"""A Bot's own thread is re-opened before a message only on the record it has.

A chat that runs a Bot reads that Bot's private memory. Its session starts before a
message only where nothing about its identity is left for the first turn to settle.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from eager_spawn_helpers import (  # noqa: F401 -- fixtures are used by name
    _fresh_eager_spawn_sem,
    _isolate_armed_registry,
    _mock_state,
    _pin_prewarm_allowance,
)

from kiro_crew import crew_pause, crewmate_harness, mate_worker
from kiro_crew.channel_host import boot, bot_messaging
from kiro_crew.channel_host.bot_grant import facade_entry
from kiro_crew.config import live
from kiro_crew.config.loader import (
    KiroCrewAgentConfig,
    KiroCrewConfig,
    MemoryStoreConfig,
    ResolvedBindings,
)
from kiro_crew.dashboard import bot_thread_start, cautious_boot, chat_runner
from kiro_crew.dashboard.session_channel import session_channel_id
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.execution_context import ExecutionContext, MemoryStoreRef
from kiro_crew.mate_worker import MATE_CONDUCTOR_AGENT
from kiro_crew.messaging.link import ChannelLink

_STORE = "member-ada-store"
_RECORD = ExecutionContext("ada", MemoryStoreRef(_STORE, "ada"), "member", "kirocrew-conductor")


def _config() -> KiroCrewConfig:
    cfg = KiroCrewConfig(
        agents={
            "default": KiroCrewAgentConfig(),
            "Ada": KiroCrewAgentConfig(
                member_id="ada", kiro_agent="kirocrew-conductor", memory_store=_STORE
            ),
        },
        memory_stores={
            "default": MemoryStoreConfig(),
            _STORE: MemoryStoreConfig(memory_version=2, owner_member="Ada", owner_member_id="ada"),
        },
    )
    cfg.session.eager_spawn = True
    return cfg


def _bindings(record: ExecutionContext | None = _RECORD, **changed) -> ResolvedBindings:
    values = {
        "workspace_dir": Path("workspace"),
        "effective_memory_config": {},
        "kiro_agent": "kirocrew-conductor",
        "model": "",
        "resolved_alias": "Ada",
        "requested_resolved": True,
        "memory_store_name": _STORE,
        "selection_kind": "member",
        "execution_context": record,
    }
    return ResolvedBindings(**{**values, **changed})


def _thread(key: str = "member-ada", **changed) -> _ChatSlot:
    slot = _ChatSlot(key)
    slot.agent, slot.agent_kind, slot.memory_store = "Ada", "member", _STORE
    for name, value in changed.items():
        setattr(slot, name, value)
    return slot


def test_the_thread_starts_on_its_own_record():
    assert bot_thread_start.settled_execution(_thread(), _config(), _bindings()) is _RECORD


@pytest.mark.parametrize(
    "slot,bindings",
    [
        # A chat that runs the Bot is not its thread: its key names no member.
        (_thread("chat-7"), _bindings()),
        # The thread of another Bot, whatever its record's line says.
        (_thread("member-bob"), _bindings()),
        # A conversation with no record yet, and one that ran on a template.
        (_thread(), _bindings(None)),
        (
            _thread(),
            _bindings(ExecutionContext(None, MemoryStoreRef("default"), "template", "kirocrew")),
        ),
        # The Bot runs another template, or keeps another memory, than the record names.
        (_thread(), _bindings(replace(_RECORD, template_id="kirocrew-lite"))),
        (_thread(), _bindings(replace(_RECORD, store=MemoryStoreRef("member-old", "ada")))),
        # Its name resolves to nothing any more, or to a name no turn may dispatch.
        (_thread(), _bindings(requested_resolved=False)),
        (_thread(), _bindings(resolved_alias="Gone")),
        # An app's session, and a chat that keeps nothing.
        (_thread(_app="notes"), _bindings()),
        (_thread(), _bindings(replace(_RECORD, app="notes"))),
        (_thread(), _bindings(replace(_RECORD, memory_mode="incognito"))),
        (_thread(memory_mode="incognito"), _bindings()),
    ],
)
def test_anything_a_turn_would_have_to_settle_is_left_to_it(slot, bindings):
    assert bot_thread_start.settled_execution(slot, _config(), bindings) is None


def test_the_thread_of_a_paused_bot_is_left_to_the_turn_that_follows_resume(monkeypatch):
    """A message to it waits in the queue, so an agent started now would wait for nothing."""
    slot = _thread()
    paused = {slot}
    monkeypatch.setattr(crew_pause, "holds_slot", lambda asked: asked in paused)
    assert bot_thread_start.settled_execution(slot, _config(), _bindings()) is None
    paused.clear()
    assert bot_thread_start.settled_execution(slot, _config(), _bindings()) is _RECORD


def test_the_thread_of_a_bot_whose_harness_cannot_start_is_left_to_its_turn(monkeypatch):
    """The turn says so to the person; a look at the thread logs no failure each time."""

    def _no_harness(*_args):
        raise crewmate_harness.CrewmateHarnessUnavailable("Ada", "gone")

    monkeypatch.setattr(crewmate_harness, "pinned_backend", _no_harness)
    assert bot_thread_start.settled_execution(_thread(), _config(), _bindings()) is None


def _goal_conductor() -> tuple[_ChatSlot, ResolvedBindings]:
    """A goal conductor's chat: no Bot, so nothing about it waits for a turn but its cap."""
    slot = _ChatSlot("chat-9")
    slot.agent = "kirocrew-conductor"
    record = ExecutionContext(None, MemoryStoreRef("default"), "template", "kirocrew-conductor")
    return slot, _bindings(
        record,
        resolved_alias="kirocrew-conductor",
        memory_store_name="default",
        selection_kind="template",
    )


@pytest.fixture
def start(monkeypatch):
    """One background start of a saved chat: its state, and the selections it recorded."""

    async def _start(
        slot: _ChatSlot,
        bindings: ResolvedBindings | None = None,
        *,
        focus_resume: bool = True,
        tokens: int = 0,
        bot_worker: bool = False,
        creator: _ChatSlot | None = None,
    ) -> tuple[MagicMock, list]:
        cfg = _config()
        live.watch().prime(cfg)
        state = _mock_state(slot)
        state._slots = {slot.key: slot}
        if creator is not None:
            state._slots[creator.key] = creator
            state.get_slot = MagicMock(side_effect=state._slots.get)
        state.sessions.get_or_create.return_value = (MagicMock(), True, True)
        state.sessions.conversation_provider.return_value = "kas"
        # What the chat's last turn stored, longer ago than any prompt cache lives.
        state.context_snapshot_for.return_value = {
            "pct": tokens / 10_000,
            "window_tokens": 1_000_000,
            "at": 0.0,
        }
        recorded: list[object] = []
        monkeypatch.setattr(chat_runner, "_EAGER_SPAWN_DEBOUNCE_SECS", 0)
        monkeypatch.setattr(
            chat_runner,
            "resolve_session_agent_bindings",
            lambda *_a, **_k: bindings or _bindings(),
        )
        monkeypatch.setattr(chat_runner, "_require_session_memory_assignment", lambda *_a: None)
        monkeypatch.setattr(
            chat_runner, "record_agent_selection", lambda *a, **_k: recorded.append(a)
        )
        monkeypatch.setattr(chat_runner, "_schedule_prefetch_ttl", lambda *_a: None)
        with patch.object(chat_runner.KiroCrewConfig, "load", MagicMock(return_value=cfg)):
            await chat_runner._eager_spawn(
                state,
                slot,
                allow_resume=not bot_worker,
                focus_resume=focus_resume and not bot_worker,
                **({"bot_worker": True} if bot_worker else {}),
            )
        return state, recorded

    return _start


@pytest.mark.asyncio
async def test_opening_the_thread_starts_its_session_as_its_turn_would(start, monkeypatch):
    slot = _thread()
    seeded: list[object] = []
    monkeypatch.setattr(
        "kiro_crew.dashboard.crewmate_approval.seed_for_turn",
        lambda _state, seeded_slot, _cfg, execution: seeded.append((seeded_slot, execution)),
    )
    state, recorded = await start(slot)
    claim = state.sessions.get_or_create.await_args.kwargs
    assert claim["crew_agent"] == "Ada"
    assert claim["speculative"] is True and claim["speculative_resume"] is True
    assert claim["focus_resume"] is True
    assert claim["channel_id"] is None
    # The Bot's approval mode is on the thread before the claim, and no record is written.
    assert seeded == [(slot, _RECORD)]
    assert recorded == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "key,focus_resume",
    [
        ("chat-7", True),  # a chat that runs the Bot
        ("member-ada", False),  # a start nobody came back for (a reload, an agent switch)
    ],
)
async def test_every_other_start_of_a_bots_chat_waits_for_its_turn(start, key, focus_resume):
    state, recorded = await start(_thread(key), focus_resume=focus_resume)
    state.sessions.get_or_create.assert_not_called()
    assert recorded == []


@pytest.mark.asyncio
@pytest.mark.parametrize("chat", ["bot", "goal conductor"])
@pytest.mark.parametrize("tokens,started", [(375_000, False), (160_000, True)])
async def test_a_conversation_its_turn_would_trim_is_not_loaded_before_it(
    start, monkeypatch, chat, tokens, started
):
    """The context cap judges a chat as its last turn left it (``chat_turn.context_cap``)."""
    slot, bindings = _goal_conductor()
    if chat == "bot":
        # A Bot made in Kiro Crew: its row names its own file, its chat runs the conductor.
        monkeypatch.setattr(mate_worker, "is_mate_owned_agent", lambda _agent: True)
        slot = _thread()
        bindings = _bindings(
            replace(_RECORD, template_id=MATE_CONDUCTOR_AGENT), kiro_agent=MATE_CONDUCTOR_AGENT
        )
    state, _recorded = await start(slot, bindings, tokens=tokens)
    assert state.sessions.get_or_create.await_count == (1 if started else 0)


@pytest.mark.asyncio
async def test_a_thread_opened_during_a_staggered_start_waits_for_its_turn(start, monkeypatch):
    """The last gateway wedged minutes ago: nobody asked for this process yet."""
    monkeypatch.setattr(
        cautious_boot, "_decision", cautious_boot.CautiousBootDecision(True, 2.0, "wedged")
    )
    state, _recorded = await start(_thread())
    state.sessions.get_or_create.assert_not_called()
    # An ordinary chat keeps the start it has without this module.
    state, _recorded = await start(*_goal_conductor())
    state.sessions.get_or_create.assert_awaited_once()

    cautious_boot.battery_started()
    state, _recorded = await start(_thread())
    state.sessions.get_or_create.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("chat", ["bot", "goal conductor"])
async def test_a_linked_chat_gets_the_channel_its_turn_would_pass(start, chat):
    """Its process, hooks and tools read the channel once, when the session starts."""
    slot, bindings = _goal_conductor() if chat != "bot" else (_thread(), _bindings())
    slot._slack_channel = "C0LINKED1"
    state, _recorded = await start(slot, bindings)
    assert state.sessions.get_or_create.await_args.kwargs["channel_id"] == "C0LINKED1"


@pytest.mark.parametrize(
    "slack,link,takes_messages,channel",
    [
        ("", None, False, None),
        ("C0LINKED1", None, False, "C0LINKED1"),
        ("", ChannelLink("discord", channel_id="77"), True, "77"),
        # It only sends out, so a message typed here is a direct one.
        ("", ChannelLink("discord", channel_id="77"), False, None),
        ("C0LINKED1", ChannelLink("discord", channel_id="77"), True, "C0LINKED1"),
    ],
)
def test_the_channel_of_a_chats_session(slack, link, takes_messages, channel):
    slot = _thread(_slack_channel=slack)
    sessions = MagicMock()
    sessions.get_mirror_link.return_value = link
    sessions.mirror_accepts_inbound.return_value = takes_messages
    assert session_channel_id(sessions, slot, "dashboard:member-ada") == channel


class TestChannelServers:
    """A Bot's chat mounts its channel servers once, and a gateway starts them late."""

    @staticmethod
    def _preview(name: str) -> KiroCrewConfig:
        cfg = _config()
        cfg.dashboard.feature_previews = {"mcp_events": True, name: True}
        return cfg

    def test_the_thread_waits_until_its_servers_listen(self, monkeypatch):
        cfg = self._preview(boot.PREVIEW_NAME)
        thread = _thread()
        assert bot_thread_start.settled_execution(thread, cfg, _bindings()) is None, "no host yet"
        up: set[str] = set()
        monkeypatch.setattr(boot, "_listens", up.__contains__)
        monkeypatch.setattr(
            boot,
            "host_grants",
            {
                "Ada": {"slack": facade_entry("slack-ada", "ada", "/home")},
                "Bob": {"slack": facade_entry("slack-bob", "bob", "/home")},
            },
        )
        assert bot_thread_start.settled_execution(thread, cfg, _bindings()) is None, "not up yet"
        up.add("slack-ada")
        assert bot_thread_start.settled_execution(thread, cfg, _bindings()) is _RECORD

    def test_the_thread_waits_for_bot_messaging(self, monkeypatch):
        cfg = self._preview(bot_messaging.PREVIEW_NAME)
        assert bot_thread_start.settled_execution(_thread(), cfg, _bindings()) is None
        monkeypatch.setattr(bot_messaging, "_RUNNING", MagicMock(running=lambda: True))
        assert bot_thread_start.settled_execution(_thread(), cfg, _bindings()) is _RECORD


# A Bot thread's spare worker (``ready_worker``): started on the record its create vouched.

_WORKER_RECORD = ExecutionContext(
    "ada", MemoryStoreRef(_STORE, "ada"), "template", mate_worker.MATE_WORKER_AGENT
)
_WORKER_SK = "dashboard:chat-spare"


def _spare(**changed) -> _ChatSlot:
    slot = _ChatSlot("chat-spare")
    slot.agent, slot.agent_kind, slot.memory_store = (
        mate_worker.MATE_WORKER_AGENT,
        "template",
        _STORE,
    )
    slot._created_by = "member-ada"
    for name, value in changed.items():
        setattr(slot, name, value)
    return slot


def _worker_bindings(record: ExecutionContext | None = _WORKER_RECORD) -> ResolvedBindings:
    return _bindings(
        record,
        kiro_agent=mate_worker.MATE_WORKER_AGENT,
        resolved_alias=mate_worker.MATE_WORKER_AGENT,
        selection_kind="template",
    )


@pytest.fixture
def vouched(monkeypatch):
    """This process's own word on each session, as the create wrote it."""
    words = {_WORKER_SK: _WORKER_RECORD}
    monkeypatch.setattr("kiro_crew.execution_context.read_vouched_session_execution", words.get)
    return words


def test_a_bots_spare_worker_starts_on_the_record_its_create_vouched(vouched):
    started = bot_thread_start.settled_worker_execution(
        _spare(), _thread(), _WORKER_SK, _config(), _worker_bindings()
    )
    assert started is _WORKER_RECORD


@pytest.mark.parametrize(
    "case",
    [
        "no vouch",
        "vouched another store",
        "vouched another bot",
        "creator is another bot",
        "creator is no bot thread",
        "creator gone",
        "creator is not its creator",
        "not the worker template",
        "no record",
        "incognito",
        "store moved in config",
        "an app's session",
    ],
)
def test_a_bots_worker_with_anything_left_to_settle_waits_for_its_turn(vouched, case):
    slot, creator, cfg, bindings = _spare(), _thread(), _config(), _worker_bindings()
    if case == "no vouch":
        vouched.clear()
    elif case == "vouched another store":
        vouched[_WORKER_SK] = replace(_WORKER_RECORD, store=MemoryStoreRef("member-old", "ada"))
    elif case == "vouched another bot":
        vouched[_WORKER_SK] = ExecutionContext(
            "bob",
            MemoryStoreRef("member-bob-store", "bob"),
            "template",
            mate_worker.MATE_WORKER_AGENT,
        )
    elif case == "creator is another bot":
        creator = _thread("member-bob")
        slot._created_by = creator.key
    elif case == "creator is no bot thread":
        creator = _thread("chat-7")
        slot._created_by = creator.key
    elif case == "creator gone":
        creator = None
    elif case == "creator is not its creator":
        slot._created_by = "chat-7"
    elif case == "not the worker template":
        bindings = _worker_bindings(replace(_WORKER_RECORD, template_id="kirocrew-conductor"))
    elif case == "no record":
        bindings = _worker_bindings(None)
    elif case == "incognito":
        slot.memory_mode = "incognito"
    elif case == "store moved in config":
        cfg.agents["Ada"].memory_store = "member-other"
    else:
        slot._app = "notes"
    assert (
        bot_thread_start.settled_worker_execution(slot, creator, _WORKER_SK, cfg, bindings) is None
    )


def test_a_paused_bots_spare_worker_waits(vouched, monkeypatch):
    creator = _thread()
    monkeypatch.setattr(crew_pause, "holds_slot", lambda asked: asked is creator)
    assert (
        bot_thread_start.settled_worker_execution(
            _spare(), creator, _WORKER_SK, _config(), _worker_bindings()
        )
        is None
    )


@pytest.mark.asyncio
async def test_a_bots_spare_worker_starts_before_its_seed(start, vouched, monkeypatch):
    monkeypatch.setattr("kiro_crew.dashboard.crewmate_approval.seed_for_turn", lambda *_a: None)
    slot = _spare()
    state, recorded = await start(slot, _worker_bindings(), bot_worker=True, creator=_thread())
    claim = state.sessions.get_or_create.await_args.kwargs
    assert claim["speculative"] is True
    assert recorded == [], "it starts on the record it has and writes none"


@pytest.mark.asyncio
async def test_any_other_start_of_a_bots_worker_waits_for_its_turn(start, vouched):
    # The same worker, by any signal but its thread's spare.
    state, _recorded = await start(
        _spare(), _worker_bindings(), focus_resume=False, creator=_thread()
    )
    state.sessions.get_or_create.assert_not_called()
