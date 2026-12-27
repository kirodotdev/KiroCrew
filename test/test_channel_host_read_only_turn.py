"""A listed Slack sender the owner granted nothing gets chat and file reads only.

By the owner's decision (docs/decisions), such a sender's message runs in a session of its own under the
side chat's read-only posture (``channel_host.read_only_turn``), never as a turn of
the Bot's chat. These tests run the real gate (``HookManager``) and the real
``ToolApprovalPolicy.READ_ONLY`` answer, the real derived spec, and the real
people and permission records behind ``sender_label.recorded_access``.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import agent as agent_mod
from kiro_crew import platform_compat
from kiro_crew.channel_host import read_only_turn
from kiro_crew.config.loader_config import KiroCrewConfig
from kiro_crew.dashboard import side_readonly_spec as srs
from kiro_crew.providers.base import (
    EVENT_COMPLETE,
    EVENT_PERMISSION_REQUEST,
    EVENT_TEXT_CHUNK,
    LLMEvent,
)
from kiro_crew.slack import enterprise, handler, people, permission_store, sender_label

WORKSPACE = "T0BOTAPP"
ANA, SAM, ZOE = "U0ANA00001", "U0SAM00002", "U0ZOE00003"


class _Provider:
    """Streams one script and records each permission answer."""

    def __init__(self, events: list[LLMEvent]) -> None:
        self._events = events
        self.approved: list[str] = []
        self.rejected: list[str] = []
        self.prompts: list[str] = []

    async def stream(self, message: str) -> AsyncIterator[LLMEvent]:
        self.prompts.append(message)
        for event in self._events:
            yield event

    async def approve_tool(self, request_id: str) -> None:
        self.approved.append(request_id)

    async def reject_tool(self, request_id: str) -> None:
        self.rejected.append(request_id)


class _Sessions:
    def __init__(self, provider: _Provider) -> None:
        self.provider = provider
        self.created: list[tuple[str, dict[str, Any]]] = []
        self.destroyed: list[str] = []

    async def get_or_create(self, key: str, **kwargs: Any) -> tuple[_Provider, bool, bool]:
        self.created.append((key, kwargs))
        return self.provider, True, False

    def release(self, key: str) -> None:
        pass

    async def destroy(self, key: str) -> None:
        self.destroyed.append(key)


def _state(provider: _Provider) -> Any:
    from kiro_crew.hooks import HookManager, HooksConfig

    return SimpleNamespace(
        sessions=_Sessions(provider),
        context_builder=SimpleNamespace(hooks=HookManager(HooksConfig())),
    )


def _slot() -> Any:
    return SimpleNamespace(
        key="member-momo", project=None, agent="momo", is_restricted=False, _app=""
    )


def _permission(request_id: str, command: str) -> LLMEvent:
    return LLMEvent(
        kind=EVENT_PERMISSION_REQUEST,
        title=command,
        request_id=request_id,
        is_shell=True,
        tool_input=json.dumps({"command": command}),
    )


@pytest.fixture
def agents_dir(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    """A kiro agent registry of its own, with Momo's spec pre-allowing writes."""
    registry = tmp_path / "agents"
    registry.mkdir()
    monkeypatch.setattr(agent_mod, "KIRO_AGENTS_DIR", registry)
    monkeypatch.setattr(srs, "_refresh_materialized_snapshot", lambda: None)
    monkeypatch.setattr(
        "kiro_crew.agent_materialization.auto_approve._bundled_engine_accepts_permissions",
        lambda: True,
    )
    base = {
        "name": "momo",
        "description": "Momo",
        "prompt": "You are Momo.",
        "tools": ["*"],
        # What the Bot's own chat runs with no permission request.
        "allowedTools": ["@kirocrew-core", "@kirocrew-cron", "fs_write", "execute_bash"],
        "mcpServers": {},
    }
    (registry / "momo.json").write_text(json.dumps(base), encoding="utf-8")
    monkeypatch.setattr(
        "kiro_crew.config.loader.resolve_agent_bindings",
        lambda cfg, agent, project, validate_memory_files=False, selection_kind="": SimpleNamespace(
            kiro_agent=agent, requested_resolved=True
        ),
    )
    return registry


def _cfg(backend: str) -> KiroCrewConfig:
    cfg = KiroCrewConfig()
    cfg.agent.acp_backend = backend
    return cfg


@pytest.mark.asyncio
async def test_the_session_runs_the_spec_with_every_static_grant_emptied(
    agents_dir: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A tool the Bot's spec pre-allows raises no permission request in the Bot's
    chat. The guest's session runs the derived spec, which pre-allows nothing."""
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls: _cfg("kas")))
    provider = _Provider(
        [LLMEvent(kind=EVENT_TEXT_CHUNK, text="hi"), LLMEvent(kind=EVENT_COMPLETE)]
    )
    state = _state(provider)

    assert await read_only_turn.answer(state, _slot(), "[Channel message] hello") == "hi"

    ((key, options),) = state.sessions.created
    assert options["agent"] == "momo--readonly"
    derived = json.loads((agents_dir / "momo--readonly.json").read_text(encoding="utf-8"))
    assert not derived.get("allowedTools")
    # The session is the guest's alone, and it is ended after the answer.
    assert key.startswith("thread:member-momo:channel-")
    assert state.sessions.destroyed == [key]
    assert provider.prompts[0].startswith(read_only_turn.GUEST_NOTE)


@pytest.mark.asyncio
async def test_a_person_s_answer_starts_first_and_its_turn_is_billed(
    agents_dir: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A live message a person wrote starts at a person's priority, never behind
    queued automation; an unproven one waits its turn. Each billed turn is written to
    usage once its stream ends, under the guest's own session key."""
    from kiro_crew.dashboard import side_turn_usage
    from kiro_crew.start_priority import StartPriority

    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls: _cfg("kas")))
    billed: list[tuple[str, Any]] = []

    async def persist(provider: Any, key: str, slot: Any, kiro_agent: Any, t0: float) -> None:
        billed.append((key, kiro_agent))

    monkeypatch.setattr(side_turn_usage, "persist_side_turn_usage", persist)
    provider = _Provider(
        [LLMEvent(kind=EVENT_TEXT_CHUNK, text="hi"), LLMEvent(kind=EVENT_COMPLETE)]
    )
    state = _state(provider)
    assert await read_only_turn.answer(state, _slot(), "hello", person=True) == "hi"
    assert await read_only_turn.answer(state, _slot(), "hello") == "hi"
    first, second = state.sessions.created
    assert first[1]["start_priority"] is StartPriority.FOREGROUND
    assert second[1]["start_priority"] is StartPriority.BACKGROUND
    assert billed == [(first[0], "momo"), (second[0], "momo")]


@pytest.mark.asyncio
async def test_a_bot_the_snapshot_missed_is_looked_up_again_after_a_rescan(
    agents_dir: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The chat's template was restored after the agent snapshot warmed: a rescan
    finds it and the guest is answered, under the chat's own selection kind."""
    from kiro_crew.config import loader

    kinds: list[str] = []
    found = [False]

    def resolve(cfg: Any, agent: Any, project: Any, **kw: Any) -> Any:
        kinds.append(kw.get("selection_kind", ""))
        return SimpleNamespace(kiro_agent=agent, requested_resolved=found[0])

    async def rescan() -> bool:
        found[0] = True
        return True

    monkeypatch.setattr(loader, "resolve_agent_bindings", resolve)
    monkeypatch.setattr(loader, "rescan_before_refusal", rescan)
    agent, _policy, _options, kiro_agent = await read_only_turn._plan(
        _cfg("kas"), "momo", None, agent_kind="template"
    )
    assert agent == "momo--readonly" and kiro_agent == "momo"
    assert kinds == ["template", "template"]
    found[0] = False

    async def nothing() -> bool:
        return False

    monkeypatch.setattr(loader, "rescan_before_refusal", nothing)
    with pytest.raises(LookupError):
        await read_only_turn._plan(_cfg("kas"), "momo", None)


@pytest.mark.asyncio
async def test_a_bot_pinned_to_a_harness_is_answered_on_it(
    agents_dir: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The gateway's default has no read-only shape, but the Bot's chat runs on
    one that does: the answer runs there, its session on that same harness."""
    from kiro_crew import members

    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls: _cfg("codex")))
    monkeypatch.setattr(members, "session_backend_pick", lambda key: "kas")
    provider = _Provider(
        [LLMEvent(kind=EVENT_TEXT_CHUNK, text="hi"), LLMEvent(kind=EVENT_COMPLETE)]
    )
    state = _state(provider)

    assert await read_only_turn.answer(state, _slot(), "hello") == "hi"
    ((_key, options),) = state.sessions.created
    assert options["agent"] == "momo--readonly" and options["backend_override"] == "kas"


@pytest.mark.asyncio
async def test_a_write_is_refused_with_no_card(
    agents_dir: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls: _cfg("kas")))
    provider = _Provider(
        [
            _permission("w1", "touch notes.txt"),
            _permission("w2", "git push origin main"),
            _permission("w3", "gh pr create --fill"),
            LLMEvent(kind=EVENT_TEXT_CHUNK, text="I cannot do that."),
            LLMEvent(kind=EVENT_COMPLETE),
        ]
    )

    text = await read_only_turn.answer(_state(provider), _slot(), "push it")

    assert provider.rejected == ["w1", "w2", "w3"]
    assert provider.approved == []
    assert text == "I cannot do that."


@pytest.mark.skipif(
    platform_compat.IS_WINDOWS,
    reason="the name grant vouches for `ls` through the POSIX execute bit and PATH",
)
@pytest.mark.asyncio
async def test_a_file_read_runs(agents_dir: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls: _cfg("kas")))
    provider = _Provider(
        [
            _permission("r1", "ls -la"),
            LLMEvent(kind=EVENT_TEXT_CHUNK, text="two files"),
            LLMEvent(kind=EVENT_COMPLETE),
        ]
    )

    assert await read_only_turn.answer(_state(provider), _slot(), "what is here") == "two files"
    assert provider.approved == ["r1"] and provider.rejected == []


@pytest.mark.asyncio
async def test_a_harness_with_no_read_only_shape_is_not_answered(
    agents_dir: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rejecting permission requests cannot stop a native tool a harness runs
    without asking, so no session is started there."""
    with pytest.raises(LookupError):
        await read_only_turn._plan(_cfg("codex"), "momo", None)
    assert not (agents_dir / "momo--readonly.json").exists()


def _slot_state(**over: Any) -> Any:
    slot = _slot()
    slot.is_closing, slot.running = False, False
    for key, value in over.items():
        setattr(slot, key, value)
    return slot


@pytest.fixture
def bot(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """The Bot's slot, open and idle, and what the read-only answers posted."""
    read_only_turn.reset()
    holder = SimpleNamespace(slot=_slot_state(), posted=[], post_ok=True)

    async def resolve(_state: Any, _key: str) -> Any:
        return holder.slot

    async def post(text: str) -> bool:
        holder.posted.append(text)
        return holder.post_ok  # type: ignore[no-any-return]

    monkeypatch.setattr("kiro_crew.channel_host.deliver._resolve_slot", resolve)
    holder.post = post
    yield holder
    read_only_turn.reset()


async def _settle() -> None:
    await asyncio.gather(*read_only_turn._running)


async def _deliver(
    state: Any, bot: SimpleNamespace, event_id: str = "ev-1", text: str = "hi"
) -> bool:
    return await read_only_turn.deliver(
        lambda: state, "dashboard:member-momo", event_id, text, bot.post, server="slack", bot="momo"
    )


@pytest.mark.asyncio
async def test_the_message_is_taken_only_once_its_answer_is_posted(
    agents_dir: Any, bot: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls: _cfg("kas")))
    provider = _Provider(
        [LLMEvent(kind=EVENT_TEXT_CHUNK, text="hello Sam"), LLMEvent(kind=EVENT_COMPLETE)]
    )
    state = _state(provider)

    # Held while the answer is made, so a stop now leaves the message to retry.
    assert await _deliver(state, bot) is False
    assert await _deliver(state, bot) is False
    await _settle()
    assert bot.posted == ["hello Sam"]
    # The next try takes it, once.
    assert await _deliver(state, bot) is True
    assert len(state.sessions.created) == 1


@pytest.mark.asyncio
async def test_an_answer_the_server_did_not_take_is_posted_again_never_made_again(
    agents_dir: Any, bot: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls: _cfg("kas")))
    provider = _Provider(
        [LLMEvent(kind=EVENT_TEXT_CHUNK, text="hi"), LLMEvent(kind=EVENT_COMPLETE)]
    )
    state = _state(provider)
    bot.post_ok = False
    assert await _deliver(state, bot) is False
    await _settle()
    # Posted again on the next try, from the answer already made.
    assert await _deliver(state, bot) is False
    assert bot.posted == ["hi", "hi"] and len(state.sessions.created) == 1
    # A post the server keeps refusing does not hold the Bot's later events.
    assert await _deliver(state, bot) is True
    assert bot.posted == ["hi"] * read_only_turn.POST_TRIES
    assert len(state.sessions.created) == 1


@pytest.mark.asyncio
async def test_two_bots_of_one_server_each_answer_the_same_event(
    agents_dir: Any, bot: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls: _cfg("kas")))
    provider = _Provider(
        [LLMEvent(kind=EVENT_TEXT_CHUNK, text="hi"), LLMEvent(kind=EVENT_COMPLETE)]
    )
    state = _state(provider)
    other = _slot_state(key="member-nemo")
    slots = {"dashboard:member-momo": bot.slot, "dashboard:member-nemo": other}

    async def resolve(_state: Any, key: str) -> Any:
        return slots[key]

    monkeypatch.setattr("kiro_crew.channel_host.deliver._resolve_slot", resolve)

    async def one(session: str) -> bool:
        return await read_only_turn.deliver(
            lambda: state, session, "ev-1", "hi", bot.post, server="slack", bot="momo"
        )

    assert await one("dashboard:member-momo") is False
    assert await one("dashboard:member-nemo") is False
    await _settle()
    # Each Bot takes only its own answer.
    assert await one("dashboard:member-nemo") is True
    assert await one("dashboard:member-momo") is True
    assert bot.posted == ["hi", "hi"]


@pytest.mark.asyncio
async def test_two_entries_reaching_one_bot_each_post_their_own_answer(
    agents_dir: Any, bot: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two Slack entries of one account reach one Bot and see one event id: the
    second does not take the answer the first posted, it posts its own."""
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls: _cfg("kas")))
    provider = _Provider(
        [LLMEvent(kind=EVENT_TEXT_CHUNK, text="hi"), LLMEvent(kind=EVENT_COMPLETE)]
    )
    state = _state(provider)
    session = "dashboard:member-momo"

    async def one(server: str) -> bool:
        return await read_only_turn.deliver(
            lambda: state, session, "ev-1", "hi", bot.post, server=server, bot="momo"
        )

    assert await one("slack") is False
    await _settle()
    assert bot.posted == ["hi"]
    # The other entry's try is not answered by the first entry's post.
    assert await one("slack-2") is False
    await _settle()
    assert bot.posted == ["hi", "hi"]
    assert await one("slack-2") is True
    assert await one("slack") is True


@pytest.mark.asyncio
async def test_an_answer_fair_admission_refuses_runs_nothing_and_waits(
    agents_dir: Any, bot: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Over the Crew's limit the answer is not made, nothing is posted, and the
    message waits for a later try, which answers it once admitted."""
    from kiro_crew.shared_crew import turn_gate

    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls: _cfg("kas")))
    provider = _Provider(
        [LLMEvent(kind=EVENT_TEXT_CHUNK, text="hi"), LLMEvent(kind=EVENT_COMPLETE)]
    )
    state = _state(provider)
    admitted: list[str] = []
    real = turn_gate.run_admitted_or_raise

    async def gate(work: Any, *, session_key: str, **kw: Any) -> Any:
        admitted.append(session_key)
        if len(admitted) == 1:
            work.close()
            raise turn_gate.TurnRefused(None)
        return await real(work, session_key=session_key, **kw)

    monkeypatch.setattr(turn_gate, "run_admitted_or_raise", gate)
    assert await _deliver(state, bot) is False
    await _settle()
    assert bot.posted == [] and state.sessions.created == []
    assert not read_only_turn.owns("slack", "momo", "dashboard:member-momo", "ev-1")
    assert await _deliver(state, bot) is False
    await _settle()
    assert bot.posted == ["hi"] and admitted == [bot.slot.key, bot.slot.key]


@pytest.mark.asyncio
async def test_a_bot_paused_while_admission_waited_starts_no_answer(
    agents_dir: Any, bot: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Admission let the answer start after the owner paused the Bot: no session is
    opened, nothing is posted, and the message waits for a later try."""
    from kiro_crew import crew_pause
    from kiro_crew.shared_crew import turn_gate

    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls: _cfg("kas")))
    state = _state(
        _Provider([LLMEvent(kind=EVENT_TEXT_CHUNK, text="hi"), LLMEvent(kind=EVENT_COMPLETE)])
    )
    paused = [False]
    monkeypatch.setattr(crew_pause, "holds_slot", lambda slot: paused[0])
    real = turn_gate.run_admitted_or_raise

    async def gate(work: Any, **kw: Any) -> Any:
        paused[0] = True  # the owner pauses while the turn waits for capacity
        return await real(work, **kw)

    monkeypatch.setattr(turn_gate, "run_admitted_or_raise", gate)
    assert await _deliver(state, bot) is False
    await _settle()
    assert bot.posted == [] and state.sessions.created == []
    assert not read_only_turn.owns("slack", "momo", "dashboard:member-momo", "ev-1")


@pytest.mark.asyncio
async def test_a_retried_post_stays_counted_and_holds_its_bot_until_it_settles(
    agents_dir: Any, bot: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """While a waiting answer is posted again, it still counts against the bound and
    keeps its Bot's slot: no other message starts an answer in that gap."""
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls: _cfg("kas")))
    state = _state(_Provider([LLMEvent(kind=EVENT_COMPLETE)]))
    monkeypatch.setattr(read_only_turn, "_HELD_MAX", 1)
    read_only_turn._wait(
        read_only_turn._key("slack", "momo", "dashboard:member-momo", "ev-1"), "x", 1
    )
    release = asyncio.Event()
    entered = asyncio.Event()

    async def slow_post(text: str) -> bool:
        entered.set()
        await release.wait()
        return False

    async def retry() -> bool:
        return await read_only_turn.deliver(
            lambda: state,
            "dashboard:member-momo",
            "ev-1",
            "hi",
            slow_post,
            server="slack",
            bot="momo",
        )

    task = asyncio.get_running_loop().create_task(retry())
    await entered.wait()
    # Mid-post: a new message is held, and so is a second entry for the same Bot.
    assert await _deliver(state, bot, "ev-2") is False
    assert not read_only_turn._running
    release.set()
    assert await task is False
    assert read_only_turn.owns("slack", "momo", "dashboard:member-momo", "ev-1")


@pytest.mark.asyncio
async def test_a_full_path_holds_new_messages_and_forgets_only_untried_ones(
    agents_dir: Any,
    bot: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Nothing the shim can still deliver is forgotten to make room: at the bound a
    new message waits in its source. Only an entry no try asked about for an hour
    (its event left the inbox) is forgotten."""
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls: _cfg("kas")))
    provider = _Provider(
        [LLMEvent(kind=EVENT_TEXT_CHUNK, text="hi"), LLMEvent(kind=EVENT_COMPLETE)]
    )
    state = _state(provider)
    now = [1000.0]
    monkeypatch.setattr(read_only_turn, "clock", lambda: now[0])
    monkeypatch.setattr(read_only_turn, "_HELD_MAX", 3)
    for n in range(3):
        read_only_turn._wait(read_only_turn._key("slack", "momo", "s", f"ev-{n}"), "x", 1)
    # Full: a new message is held, no answer is started, nothing is forgotten; the
    # hold is logged once while it lasts.
    with caplog.at_level(logging.WARNING, logger="kiro_crew.channel_host.read_only_turn"):
        assert await _deliver(state, bot, "ev-new") is False
        assert await _deliver(state, bot, "ev-new") is False
    held = [
        r
        for r in caplog.records
        if r.name == read_only_turn.logger.name and "read-only messages held" in r.getMessage()
    ]
    assert len(held) == 1
    assert not read_only_turn._by_event and len(read_only_turn._pending) == 3
    # The shim keeps asking about ev-0; the other two left the inbox.
    now[0] += read_only_turn._FORGET_SECS - 1
    assert read_only_turn.owns("slack", "momo", "s", "ev-0")
    bot.post_ok = False  # its post is refused again: it keeps waiting
    await read_only_turn.deliver(
        lambda: state, "s", "ev-0", "hi", bot.post, server="slack", bot="momo"
    )
    now[0] += 2
    assert await _deliver(state, bot, "ev-new") is False
    await _settle()
    assert read_only_turn.owns("slack", "momo", "s", "ev-0")
    assert not read_only_turn.owns("slack", "momo", "s", "ev-1")
    assert read_only_turn.owns("slack", "momo", "dashboard:member-momo", "ev-new")
    read_only_turn.reset()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "over",
    [{"running": True}, {"is_closing": True}, None, "paused"],
    ids=[
        "the Bot runs a turn",
        "the chat is closing",
        "the chat is not open",
        "the Crew is paused",
    ],
)
async def test_a_busy_paused_or_closed_bot_holds_the_message(
    agents_dir: Any, bot: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, over: Any
) -> None:
    from kiro_crew import crew_pause

    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls: _cfg("kas")))
    state = _state(_Provider([]))
    if over is None:
        bot.slot = None
    elif over == "paused":
        monkeypatch.setattr(crew_pause, "holds_slot", lambda slot: True)
    else:
        bot.slot = _slot_state(**over)

    assert await _deliver(state, bot) is False
    await _settle()
    assert state.sessions.created == [] and bot.posted == []


@pytest.mark.asyncio
async def test_one_bot_answers_one_such_message_at_a_time(
    agents_dir: Any, bot: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls: _cfg("kas")))
    gate = asyncio.Event()

    class Slow(_Provider):
        async def stream(self, message: str) -> AsyncIterator[LLMEvent]:
            await gate.wait()
            yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="done")
            yield LLMEvent(kind=EVENT_COMPLETE)

    state = _state(Slow([]))
    assert await _deliver(state, bot, "ev-1") is False
    # A second guest message waits while the first is answered.
    assert await _deliver(state, bot, "ev-2") is False
    gate.set()
    await _settle()
    assert len(state.sessions.created) == 1 and bot.posted == ["done"]


@pytest.mark.asyncio
async def test_a_bot_that_does_not_resolve_is_answered_with_the_failure_line(
    bot: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "kiro_crew.config.loader.resolve_agent_bindings",
        lambda *a, **k: SimpleNamespace(kiro_agent="kirocrew", requested_resolved=False),
    )
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls: _cfg("kas")))
    state = _state(_Provider([]))

    assert await _deliver(state, bot) is False
    await _settle()

    # Never answered as the default agent: no session, and the sender is told.
    assert bot.posted == [read_only_turn.FAILED_TEXT]
    assert state.sessions.created == []
    assert await _deliver(state, bot) is True


# ── who is granted more than that ─────────────────────────────────────────────


def _key(user_id: str) -> str:
    return people.person_key(people.CHANNEL_SLACK, user_id)


@pytest.fixture
def records(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ana a Member, Sam a guest with a line of his own, Zoe a guest with none.

    No built-in Slack: the Bot's own entry names the owner, so its proven workspace
    is the one the records are read in.
    """
    listed = SimpleNamespace(enabled=True, user_ids=[ANA, SAM, ZOE])
    monkeypatch.setattr(
        handler, "_orch_cfg", SimpleNamespace(slack=SimpleNamespace(shared_access=listed))
    )
    monkeypatch.setattr(enterprise, "_validated_team_id", "")
    monkeypatch.setattr(enterprise, "_validated_enterprise_id", "")
    monkeypatch.setattr(enterprise, "_workspace_connected", False)
    assert people.set_role(_key(ANA), people.ROLE_MEMBER) == people.OK
    assert people.set_role(_key(SAM), people.ROLE_GUEST) == people.OK
    assert people.set_role(_key(ZOE), people.ROLE_GUEST) == people.OK
    assert permission_store.set_lines(_key(SAM), ["may ask about the docs repo"]) == people.OK


def _granted(user_id: str, workspace: str = WORKSPACE, entry_owner: str = "U0BOTOWNER") -> bool:
    return sender_label.recorded_access(user_id, workspace, entry_owner=entry_owner)


def test_a_member_or_a_guest_with_a_line_is_granted_and_a_bare_guest_is_not(records: None) -> None:
    assert _granted(ANA) is True
    assert _granted(SAM) is True
    assert _granted(ZOE) is False
    # Not on the list at all.
    assert _granted("U0NOBODY99") is False


def test_a_line_for_everyone_grants_every_listed_guest(records: None) -> None:
    from kiro_crew.slack.people import EVERYONE

    assert permission_store.set_lines(EVERYONE, ["may ask questions"]) == people.OK
    assert _granted(ZOE) is True


@pytest.mark.parametrize(
    "workspace, entry_owner",
    [("", "U0BOTOWNER"), (WORKSPACE, ""), (WORKSPACE, "not an id")],
    ids=["no proven workspace", "no owner id on the entry", "a malformed owner id"],
)
def test_no_workspace_the_records_hold_grants_nobody(
    records: None, workspace: str, entry_owner: str
) -> None:
    assert _granted(ANA, workspace, entry_owner) is False


def test_an_unreadable_record_grants_nobody(records: None) -> None:
    from kiro_crew.config.paths import config_dir

    for relpath in (people.PEOPLE_RELPATH, permission_store.PERMISSIONS_RELPATH):
        record = config_dir() / relpath
        stored = record.read_text(encoding="utf-8")
        record.write_text("{not json", encoding="utf-8")
        assert _granted(ANA if relpath == people.PEOPLE_RELPATH else SAM) is False
        # Either record unreadable grants nobody, a Member included.
        assert _granted(ANA) is False
        record.write_text(stored, encoding="utf-8")
    assert _granted(ANA) is True and _granted(SAM) is True


def test_an_unreadable_people_record_grants_nobody_under_an_everyone_line(records: None) -> None:
    from kiro_crew.config.paths import config_dir
    from kiro_crew.slack.people import EVERYONE

    assert permission_store.set_lines(EVERYONE, ["may ask questions"]) == people.OK
    assert _granted(ZOE) is True
    (config_dir() / people.PEOPLE_RELPATH).write_text("{not json", encoding="utf-8")
    assert _granted(ZOE) is False and _granted(ANA) is False


def test_a_look_up_that_raises_grants_nobody(
    records: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(cfg: Any, key: str) -> None:
        raise RuntimeError("no record")

    monkeypatch.setattr(people, "resolve", broken)
    assert _granted(ANA) is False


@pytest.mark.asyncio
async def test_a_message_on_the_read_only_path_stays_there_until_taken(
    agents_dir: Any, bot: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls: _cfg("kas")))
    provider = _Provider(
        [LLMEvent(kind=EVENT_TEXT_CHUNK, text="hi"), LLMEvent(kind=EVENT_COMPLETE)]
    )
    state = _state(provider)
    key = "dashboard:member-momo"
    assert not read_only_turn.owns("slack", "momo", key, "ev-1")
    assert await _deliver(state, bot) is False
    assert read_only_turn.owns("slack", "momo", key, "ev-1")
    await _settle()
    assert read_only_turn.owns("slack", "momo", key, "ev-1")
    assert await _deliver(state, bot) is True
    assert not read_only_turn.owns("slack", "momo", key, "ev-1")
    # Another Bot's session, and a long id, are keys of their own.
    assert not read_only_turn.owns("slack", "momo", "dashboard:member-nemo", "ev-1")
    long_id = "x" * 100_000
    assert await _deliver(state, bot, long_id) is False
    assert all(len(digest) == 64 for *_, digest in read_only_turn._by_event)
    await _settle()


@pytest.mark.asyncio
async def test_a_waiting_post_is_not_retried_while_the_bot_is_paused(
    agents_dir: Any, bot: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import crew_pause

    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls: _cfg("kas")))
    provider = _Provider(
        [LLMEvent(kind=EVENT_TEXT_CHUNK, text="hi"), LLMEvent(kind=EVENT_COMPLETE)]
    )
    state = _state(provider)
    bot.post_ok = False
    assert await _deliver(state, bot) is False
    await _settle()
    paused = [True]
    monkeypatch.setattr(crew_pause, "holds_slot", lambda slot: paused[0])
    for _ in range(read_only_turn.POST_TRIES + 1):
        assert await _deliver(state, bot) is False
    assert bot.posted == ["hi"]
    paused[0] = False
    bot.post_ok = True
    assert await _deliver(state, bot) is True
    assert bot.posted == ["hi", "hi"]


@pytest.mark.asyncio
async def test_the_answer_is_scrubbed_by_the_active_credential_policy(
    agents_dir: Any, bot: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A companion's extra redaction applies to a guest answer, not only the baseline."""
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls: _cfg("kas")))
    monkeypatch.setattr(
        "kiro_crew.platform.context.redact_via_context", lambda text: text.replace("s3cr", "[x]")
    )
    provider = _Provider(
        [LLMEvent(kind=EVENT_TEXT_CHUNK, text="token s3cr"), LLMEvent(kind=EVENT_COMPLETE)]
    )
    state = _state(provider)
    assert await _deliver(state, bot) is False
    await _settle()
    assert bot.posted == ["token [x]"]


@pytest.mark.asyncio
async def test_an_answer_too_long_to_post_says_it_was_cut(
    agents_dir: Any, bot: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls: _cfg("kas")))
    long = "w" * (read_only_turn.ANSWER_MAX + 10)
    provider = _Provider(
        [LLMEvent(kind=EVENT_TEXT_CHUNK, text=long), LLMEvent(kind=EVENT_COMPLETE)]
    )
    state = _state(provider)
    assert await _deliver(state, bot) is False
    await _settle()
    (posted,) = bot.posted
    assert len(posted) == read_only_turn.ANSWER_MAX and posted.endswith(read_only_turn.CUT_NOTE)


@pytest.mark.asyncio
async def test_an_answer_made_while_the_bot_was_paused_waits_for_it(
    agents_dir: Any, bot: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The owner pauses the Bot while the answer is being made: it is not posted
    until the Bot is let go, and is never made again."""
    from kiro_crew import crew_pause

    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls: _cfg("kas")))
    provider = _Provider(
        [LLMEvent(kind=EVENT_TEXT_CHUNK, text="hi"), LLMEvent(kind=EVENT_COMPLETE)]
    )
    state = _state(provider)
    paused = [False]
    monkeypatch.setattr(crew_pause, "holds_slot", lambda slot: paused[0])
    real_answer = read_only_turn.answer

    async def answer_then_pause(*args: Any, **kwargs: Any) -> str:
        reply = await real_answer(*args, **kwargs)
        paused[0] = True  # the owner pauses while the answer is being made
        return reply

    monkeypatch.setattr(read_only_turn, "answer", answer_then_pause)
    assert await _deliver(state, bot) is False
    await _settle()
    assert bot.posted == []
    assert await _deliver(state, bot) is False
    assert bot.posted == []
    paused[0] = False
    assert await _deliver(state, bot) is True
    assert bot.posted == ["hi"] and len(state.sessions.created) == 1
