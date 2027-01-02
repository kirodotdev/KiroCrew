"""``kirocrew chat`` opens each new session with Kiro Crew's session context.

A harness other than Kiro's reads a custom agent's ``prompt`` and its ``skill://``
skills only from the message ``ContextBuilder.build_message`` assembles: every
mirror rules both WITHHELD on that premise. A CLI session that sent the typed text
bare therefore ran the harness's own default persona with none of the agent's
skills. These drive ``cli_chat._chat`` end to end against a recording provider.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import logging
import sqlite3
import types
from pathlib import Path

import pytest

from kiro_crew import cli_chat, memory_startup, recall_pool
from kiro_crew.acp import kas_hung_start
from kiro_crew.acp.mcp_session_report import McpSessionReport
from kiro_crew.acp.session_handle_mcp import turn_is_told
from kiro_crew.acp.types import (
    ACP_BACKEND_CLAUDE,
    METHOD_KAS_MCP_STATUS,
    PROVIDER_LABEL_CLAUDE,
    PROVIDER_LABEL_CODEX,
    JsonRpcMessage,
)
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS, ACP_BACKEND_KIRO
from kiro_crew.agent_sdk.capabilities import SessionCapabilities, capabilities_for
from kiro_crew.agent_sdk.mcp_problems import session_mcp_states
from kiro_crew.config import KiroCrewConfig
from kiro_crew.config.loader import KiroCrewAgentConfig
from kiro_crew.config.paths import kiro_agents_dir
from kiro_crew.config.sections import MemoryStoreConfig
from kiro_crew.context import ContextBuilder
from kiro_crew.learn import Lesson, LessonStore
from kiro_crew.memory import MemoryStore
from kiro_crew.memory_stores import DEFAULT_MEMORY_STORE, resolve_store_path
from kiro_crew.providers.base import EVENT_COMPLETE, LLMEvent, LLMProvider
from kiro_crew.skills_discovery import skills_dir
from kiro_crew.terminal_safe import safe_terminal_line
from kiro_crew.vector_memory import VectorMemoryStore

#: ``_chat`` builds a ``SkillsLoader``, whose index and catalog worker outlive the test.
pytestmark = pytest.mark.usefixtures("close_skills_loaders")

PERSONA = "Start every reply with ARRR-77."
SKILL = "plank-walk"
BLOCK = "[AGENT SYSTEM PROMPT]"
GLOBAL_PREFERENCE = "Global-only preference QX-41"


class _RecordingSession(LLMProvider):
    """A session on the harness *label* that records each message it is sent.

    No process runs. ``usage`` is the context percentage reported after each
    turn, in order, so a test decides exactly when the REPL compacts.
    """

    def __init__(self, label: str, usage: tuple[float, ...] = ()) -> None:
        self._label = label
        self._usage = usage
        self.sent: list[str] = []
        self.starts = 0
        #: Whether the backend process runs. A send respawns a dead one.
        self.alive = True
        #: Processes spawned so far, part of ``context_incarnation`` as on ACP.
        self.spawns = 1
        #: The conversation the session serves, part of ``context_incarnation``.
        self.conversation = "first"

    @property
    def context_provider_type(self) -> str:
        return self._label

    @property
    def session_id(self) -> str:
        return self.conversation

    @property
    def context_incarnation(self) -> object:
        return (id(self), self.conversation, self.spawns)

    async def start(self) -> None:
        self.starts += 1

    async def shutdown(self) -> None:
        return None

    async def stream(self, message, timeout=None, *, allow_image=True):
        if not self.alive:
            self.spawns += 1
            self.alive = True
        self.sent.append(message)
        yield LLMEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")

    async def approve_tool(self, request_id, *, always=False, deadline=None) -> bool:
        return True

    async def reject_tool(self, request_id) -> None:
        return None

    def context_usage_pct(self) -> float:
        return self._usage[len(self.sent) - 1] if self._usage else 0.0


def _pirate_agent(root: Path) -> None:
    """Install the ``pirate`` agent: a persona prompt and one ``skill://`` skill.

    The skill lives under *root*, outside the global skills directory, so its name
    can reach the message only through this agent's own ``skill://`` mapping and
    never through the global skill listing.
    """
    skill_md = root / SKILL / "SKILL.md"
    assert not skill_md.is_relative_to(skills_dir())
    skill_md.parent.mkdir(parents=True)
    skill_md.write_text(
        f"---\nname: {SKILL}\ndescription: How a pirate leaves the ship\n---\n\nWalk it.\n",
        encoding="utf-8",
    )
    agents = kiro_agents_dir()
    agents.mkdir(parents=True, exist_ok=True)
    (agents / "pirate.json").write_text(
        json.dumps(
            {
                "name": "pirate",
                "prompt": PERSONA,
                "resources": [f"skill://{skill_md.as_posix()}"],
            }
        ),
        encoding="utf-8",
    )


def _run_on(monkeypatch, provider: _RecordingSession) -> KiroCrewConfig:
    cfg = KiroCrewConfig()
    cfg.agent.acp_backend = ACP_BACKEND_CLAUDE
    monkeypatch.setattr(cli_chat.KiroCrewConfig, "load", classmethod(lambda cls: cfg))
    monkeypatch.setattr(cli_chat, "build_provider_factory", lambda config: lambda *a, **k: provider)
    return cfg


def _type(monkeypatch, *lines: str, between=lambda line: None) -> None:
    """Feed *lines* to the REPL, calling *between* with each before it is read."""
    feed = iter(lines)

    def _input(_prompt: str = "") -> str:
        try:
            line = next(feed)
        except StopIteration:
            raise EOFError from None
        between(line)
        return line

    monkeypatch.setattr("builtins.input", _input)


def _carries_the_agent(message: str, typed: str) -> bool:
    return (
        f"{BLOCK}\n{PERSONA}\n" in message and SKILL in message and message.rstrip().endswith(typed)
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("label", [PROVIDER_LABEL_CLAUDE, PROVIDER_LABEL_CODEX])
async def test_a_single_message_carries_the_agents_prompt_and_skills(
    monkeypatch, label, tmp_path
) -> None:
    _pirate_agent(tmp_path / "agent-skills")
    provider = _RecordingSession(label)
    _run_on(monkeypatch, provider)

    await cli_chat._chat("say hello", None, agent="pirate")

    assert len(provider.sent) == 1, provider.sent
    assert _carries_the_agent(provider.sent[0], "say hello"), provider.sent[0]


@pytest.mark.asyncio
async def test_the_prompt_comes_once_an_engine_given_up_is_gone(monkeypatch, tmp_path) -> None:
    """The prompt blocks the loop, so the kill beside the start would stand still behind it."""
    _pirate_agent(tmp_path / "agent-skills")
    provider = _RecordingSession(PROVIDER_LABEL_CLAUDE)
    _run_on(monkeypatch, provider)
    order: list[str] = []

    async def end() -> None:
        for _ in range(5):
            await asyncio.sleep(0)
        order.append("ended")

    async def start(*_a: object) -> None:
        kas_hung_start.end_given_up(types.SimpleNamespace(), end)

    monkeypatch.setattr(cli_chat, "start_run", start)
    _type(monkeypatch, "one", between=lambda _line: order.append("prompt"))
    await cli_chat._chat(None, None, agent="pirate")
    assert order[:2] == ["ended", "prompt"]


@pytest.mark.asyncio
async def test_the_repl_sends_context_once_per_session(monkeypatch, capsys, tmp_path) -> None:
    """The first turn and the first turn after a compaction restart carry it; the
    turn between them goes to a session that already holds it, so it is sent bare."""
    _pirate_agent(tmp_path / "agent-skills")
    # Turn two crosses the compaction threshold, so the REPL restarts the session.
    provider = _RecordingSession(PROVIDER_LABEL_CLAUDE, usage=(10.0, 99.0, 10.0))
    _run_on(monkeypatch, provider)
    _type(monkeypatch, "one", "two", "three")

    await cli_chat._chat(None, None, agent="pirate")

    assert provider.starts == 2
    first, second, third = provider.sent
    assert _carries_the_agent(first, "one"), first
    assert second == "two"
    assert _carries_the_agent(third, "three"), third


@pytest.mark.asyncio
async def test_a_harness_command_goes_as_typed_and_leaves_the_context_owed(
    monkeypatch, tmp_path
) -> None:
    """A harness runs a command only when it opens the prompt, so a command is sent
    bare and the next ordinary turn carries the context. A quick prompt is a macro,
    not a command, and a command that clears the history owes the context again."""
    _pirate_agent(tmp_path / "agent-skills")
    provider = _RecordingSession(PROVIDER_LABEL_CLAUDE)
    _run_on(monkeypatch, provider)
    _type(monkeypatch, "/context", "/plain one", "/clear", "two", "three")

    await cli_chat._chat(None, None, agent="pirate")

    command, quick, clear, second, third = provider.sent
    assert command == "/context"
    assert f"{BLOCK}\n{PERSONA}\n" in quick, quick
    assert clear == "/clear"
    assert _carries_the_agent(second, "two"), second
    assert third == "three"


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["process exited", "conversation replaced"])
async def test_a_session_the_backend_replaced_gets_the_context_again(
    monkeypatch, tmp_path, change
) -> None:
    """A replaced conversation gets the context on its first turn. A backend process
    that exits between turns is respawned by the next send, which goes as typed
    because only that send shows the new process; the turn after it carries it."""
    _pirate_agent(tmp_path / "agent-skills")
    provider = _RecordingSession(PROVIDER_LABEL_CLAUDE)
    _run_on(monkeypatch, provider)

    def _between(line: str) -> None:
        if line != "two":
            return
        if change == "process exited":
            provider.alive = False
        else:
            provider.conversation = "second"

    _type(monkeypatch, "one", "two", "three", between=_between)

    await cli_chat._chat(None, None, agent="pirate")

    first, second, third = provider.sent
    assert _carries_the_agent(first, "one"), first
    if change == "process exited":
        assert second == "two"
        assert _carries_the_agent(third, "three"), third
    else:
        assert _carries_the_agent(second, "two"), second
        assert third == "three"


class _KiroHarnessSession(_RecordingSession):
    """A session on kiro-cli or KAS, named by the provider capability *flag*."""

    def __init__(self, flag: str) -> None:
        super().__init__(PROVIDER_LABEL_CLAUDE)
        self._flag = flag

    @property
    def is_kiro_backend(self) -> bool:
        return self._flag == "is_kiro_backend"

    @property
    def is_kas_backend(self) -> bool:
        return self._flag == "is_kas_backend"

    @property
    def capabilities(self) -> SessionCapabilities:
        return capabilities_for(
            ACP_BACKEND_KAS if self._flag == "is_kas_backend" else ACP_BACKEND_KIRO
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("flag", ["is_kiro_backend", "is_kas_backend"])
async def test_a_kiro_harness_gets_the_typed_text_as_before(monkeypatch, tmp_path, flag) -> None:
    """kiro-cli and KAS load the agent themselves, so the CLI adds no session context."""
    _pirate_agent(tmp_path / "agent-skills")
    provider = _KiroHarnessSession(flag)
    _run_on(monkeypatch, provider)

    await cli_chat._chat("say hello", None, agent="pirate")
    _type(monkeypatch, "one", "two")
    await cli_chat._chat(None, None, agent="pirate")

    assert provider.sent == ["say hello", "one", "two"]


class _CapabilitySession(_RecordingSession):
    """A session on no Kiro harness by name whose record says *loads* the agent."""

    def __init__(self, loads: bool) -> None:
        super().__init__(PROVIDER_LABEL_CLAUDE)
        self._caps = dataclasses.replace(
            capabilities_for(ACP_BACKEND_CLAUDE), harness_loads_agent_context=loads
        )

    @property
    def capabilities(self) -> SessionCapabilities:
        return self._caps


@pytest.mark.asyncio
@pytest.mark.parametrize("loads", [True, False])
async def test_the_typed_text_follows_the_capability_not_the_backend_name(
    monkeypatch, tmp_path, loads
) -> None:
    """``harness_loads_agent_context``, not kiro's or KAS's name, sends the text as typed."""
    _pirate_agent(tmp_path / "agent-skills")
    provider = _CapabilitySession(loads)
    _run_on(monkeypatch, provider)

    await cli_chat._chat("say hello", None, agent="pirate")

    if loads:
        assert provider.sent == ["say hello"]
    else:
        assert _carries_the_agent(provider.sent[0], "say hello"), provider.sent


class _KasSessionStillStartingAServer(_KiroHarnessSession):
    """A KAS session whose start left the user's ``github`` server to its first turn."""

    def __init__(self) -> None:
        super().__init__("is_kas_backend")
        self.report = McpSessionReport()
        self.report.begin_session([])
        self.report.fold_frame(
            JsonRpcMessage(
                method=METHOD_KAS_MCP_STATUS,
                params={"sessionId": "s", "servers": [{"name": "github", "status": "connecting"}]},
            )
        )
        self.report.left_to_turn = ("github",)

    def mcp_session_report(self) -> McpSessionReport:
        return self.report


@pytest.mark.asyncio
@pytest.mark.parametrize("message", ["say hello", None], ids=["one-message", "interactive"])
async def test_a_cli_turn_is_not_told_of_a_server_still_starting_so_its_prompt_holds(
    monkeypatch, tmp_path, message
) -> None:
    """``kirocrew chat`` and ``kirocrew chat -m`` send the typed text on KAS: no build
    reads the session's servers and no ``[MCP SERVERS]`` block is sent. The report
    therefore stays untold, which is what makes the session hold that first prompt
    for the servers its start skipped (``session_handle_mcp.hold_untold_first_turn``)."""
    _pirate_agent(tmp_path / "agent-skills")
    provider = _KasSessionStillStartingAServer()
    _run_on(monkeypatch, provider)
    if message is None:
        _type(monkeypatch, "say hello")

    await cli_chat._chat(message, None, agent="pirate")

    assert provider.sent == ["say hello"]
    assert provider.report.left_to_turn == ("github",)
    assert provider.report.turn_told == ("", frozenset())
    assert not turn_is_told(provider.report, "say hello")
    assert session_mcp_states(provider) == {"connecting": ("github",)}


@pytest.mark.asyncio
async def test_a_failed_build_sends_the_typed_text_and_retries_next_turn(
    monkeypatch, capsys, tmp_path
) -> None:
    _pirate_agent(tmp_path / "agent-skills")
    provider = _RecordingSession(PROVIDER_LABEL_CLAUDE)
    _run_on(monkeypatch, provider)
    real_build = ContextBuilder.build_message
    builds: list[str] = []

    def _fails_once(self, text, *args, **kwargs):
        builds.append(text)
        if len(builds) == 1:
            raise OSError("memory file unreadable")
        return real_build(self, text, *args, **kwargs)

    monkeypatch.setattr(ContextBuilder, "build_message", _fails_once)
    _type(monkeypatch, "one", "two", "three")

    await cli_chat._chat(None, None, agent="pirate")

    first, second, third = provider.sent
    assert first == "one"
    assert _carries_the_agent(second, "two"), second
    assert third == "three"
    assert "Session context not built (memory file unreadable)" in capsys.readouterr().err


@pytest.mark.asyncio
@pytest.mark.parametrize(("agent", "reads_global"), [("pirate", True), ("acme", False)])
async def test_only_a_session_on_the_default_store_reads_global_memory(
    monkeypatch, tmp_path, agent, reads_global
) -> None:
    """A member bound to a named store reads that store or nothing, never Global: the
    CLI does not bind the store, so its session context withholds memory and lessons."""
    _pirate_agent(tmp_path / "agent-skills")
    MemoryStore().add_preference(GLOBAL_PREFERENCE)
    provider = _RecordingSession(PROVIDER_LABEL_CLAUDE)
    cfg = _run_on(monkeypatch, provider)
    cfg.agents["acme"] = KiroCrewAgentConfig(kiro_agent="pirate", memory_store="acme")
    cfg.memory_stores["acme"] = MemoryStoreConfig()

    await cli_chat._chat("say hello", None, agent=agent)

    (message,) = provider.sent
    assert _carries_the_agent(message, "say hello"), message
    assert (GLOBAL_PREFERENCE in message) is reads_global, message
    assert ("[CONTEXT SCOPE]" in message) is not reads_global, message


TYPED = "please water the cactus today"
#: What the default store's database holds below: a saved lesson, a preference record,
#: a task fact whose words cover ``TYPED`` and a past episode that shares a word with it.
STORED = {
    "lesson": "Always water the cactus on Tuesdays (STORE-LESSON-ZETA).",
    "preference": "viridian ink (STORE-PREF-THETA)",
    "fact": "water the cactus today with rain water (STORE-FACT-IOTA)",
    "episode": "The user repotted the cactus in March (STORE-EPISODE-KAPPA).",
}
#: A lesson in the lessons file, where an install from before the database keeps them.
FILE_LESSON = "Always feed the goldfish at dawn (FILE-LESSON-OMEGA)"
#: How the one-line notice of an unread database ends.
NOTICE_END = "); this session's context is built without its lessons and memories."


def _fill_default_store() -> Path:
    """Write :data:`STORED` into the default store's database and return its path."""
    store = VectorMemoryStore()
    try:
        store.init()
        assert store.write_lesson(STORED["lesson"])
        store.set_semantic(
            "pref.ledger_ink", STORED["preference"], source="user_explicit", confidence=1.0
        )
        store.set_semantic(
            "project.cactus_water", STORED["fact"], source="user_explicit", confidence=1.0
        )
        assert store.write_episodic(STORED["episode"], source="test", importance=0.8)
    finally:
        store.close()
    return resolve_store_path(DEFAULT_MEMORY_STORE)


def _stores_opened_from_here(monkeypatch) -> list[VectorMemoryStore]:
    """Every store opened after this call, in order."""
    stores: list[VectorMemoryStore] = []
    real_init = VectorMemoryStore.init

    def _init(self: VectorMemoryStore) -> None:
        stores.append(self)
        real_init(self)

    monkeypatch.setattr(VectorMemoryStore, "init", _init)
    return stores


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", sorted(STORED))
async def test_a_chat_on_the_default_store_reads_what_its_database_holds(
    monkeypatch, tmp_path, kind
) -> None:
    """A ``kirocrew learn add`` lesson is saved in the database, never in the lessons file."""
    _pirate_agent(tmp_path / "agent-skills")
    _fill_default_store()
    provider = _RecordingSession(PROVIDER_LABEL_CLAUDE)
    _run_on(monkeypatch, provider)

    await cli_chat._chat(TYPED, None, agent="pirate")

    (message,) = provider.sent
    assert _carries_the_agent(message, TYPED), message
    assert STORED[kind] in message, message


@pytest.mark.asyncio
async def test_a_chat_that_has_lessons_in_the_lessons_file_reads_as_before(
    monkeypatch, tmp_path
) -> None:
    """The builder reads lessons from a populated database alone: attaching drops the file's."""
    _pirate_agent(tmp_path / "agent-skills")
    LessonStore().save(Lesson(ts="2026-01-01T00:00:00Z", rule=FILE_LESSON, category="knowledge"))
    _fill_default_store()
    opened = _stores_opened_from_here(monkeypatch)
    provider = _RecordingSession(PROVIDER_LABEL_CLAUDE)
    _run_on(monkeypatch, provider)

    await cli_chat._chat(TYPED, None, agent="pirate")

    (message,) = provider.sent
    assert _carries_the_agent(message, TYPED) and FILE_LESSON in message, message
    assert not [kind for kind, text in STORED.items() if text in message], message
    assert opened == []


@pytest.mark.asyncio
async def test_memory_off_builds_despite_a_failed_memory_recovery(monkeypatch, tmp_path) -> None:
    """Deciding on the database reads the lessons file: a read that raises attaches nothing."""
    _pirate_agent(tmp_path / "agent-skills")
    _fill_default_store()
    opened = _stores_opened_from_here(monkeypatch)
    provider = _RecordingSession(PROVIDER_LABEL_CLAUDE)
    _run_on(monkeypatch, provider).memory.persistence_enabled = False
    monkeypatch.setattr(memory_startup, "memory_store_startup_error", lambda store: "failed")

    await cli_chat._chat(TYPED, None, agent="pirate")

    assert _carries_the_agent(provider.sent[0], TYPED) and opened == [], provider.sent


@pytest.mark.asyncio
async def test_the_database_is_open_for_the_build_alone(monkeypatch, tmp_path) -> None:
    """A chat holds no handle between turns and opens with the install's memory settings."""
    _pirate_agent(tmp_path / "agent-skills")
    _fill_default_store()
    opened = _stores_opened_from_here(monkeypatch)
    provider = _RecordingSession(PROVIDER_LABEL_CLAUDE)
    cfg = _run_on(monkeypatch, provider)
    cfg.memory.embedding_dim, cfg.memory.episodic_max_results = 384, 3
    real_build = ContextBuilder.build_message
    built_with: list[tuple[MemoryStore, object, tuple, object]] = []

    def _build(self, *args, **kwargs):
        built_with.append(
            (self.memory, self.memory.vector_store, args[1:3], kwargs["memory_store"])
        )
        return real_build(self, *args, **kwargs)

    monkeypatch.setattr(ContextBuilder, "build_message", _build)
    _type(monkeypatch, "one", "two", "three")

    await cli_chat._chat(None, None, agent="pirate")

    ((memory, attached, told, store_name),) = built_with
    assert opened == [attached], opened
    assert (*told, store_name) == (True, cli_chat._CLI_SESSION_KEY, DEFAULT_MEMORY_STORE), told
    assert memory.vector_store is None
    assert attached._db is None
    assert (attached._embedding_dim, attached._episodic_limit) == (384, 3)


@pytest.mark.asyncio
async def test_a_read_that_fails_is_a_failed_build_and_the_next_turn_opens_again(
    monkeypatch, capsys, tmp_path
) -> None:
    _pirate_agent(tmp_path / "agent-skills")
    _fill_default_store()
    opened = _stores_opened_from_here(monkeypatch)
    provider = _RecordingSession(PROVIDER_LABEL_CLAUDE)
    _run_on(monkeypatch, provider)
    real_read, offload = VectorMemoryStore.get_lessons_context, recall_pool.offload
    reads: list[str] = []

    def _fails_once(self, *args, **kwargs):
        reads.append("read")
        if len(reads) == 1:
            raise sqlite3.OperationalError("disk I/O error")
        return real_read(self, *args, **kwargs)

    monkeypatch.setattr(VectorMemoryStore, "get_lessons_context", _fails_once)
    _type(monkeypatch, "one", "two")

    await cli_chat._chat(None, None, agent="pirate")

    first, second = provider.sent
    assert first == "one"
    assert _carries_the_agent(second, "two") and STORED["lesson"] in second, second
    assert [store._db for store in opened] == [None, None]
    assert recall_pool.offload is offload
    assert "Session context not built (disk I/O error)" in capsys.readouterr().err


@pytest.mark.asyncio
async def test_a_chat_creates_no_database(monkeypatch, tmp_path) -> None:
    _pirate_agent(tmp_path / "agent-skills")
    opened = _stores_opened_from_here(monkeypatch)
    provider = _RecordingSession(PROVIDER_LABEL_CLAUDE)
    _run_on(monkeypatch, provider)

    await cli_chat._chat("say hello", None, agent="pirate")

    (message,) = provider.sent
    assert _carries_the_agent(message, "say hello"), message
    assert opened == []
    assert not resolve_store_path(DEFAULT_MEMORY_STORE).exists()


@pytest.mark.asyncio
async def test_a_database_that_cannot_be_opened_costs_only_its_part_of_the_context(
    monkeypatch, capsys, tmp_path
) -> None:
    _pirate_agent(tmp_path / "agent-skills")
    MemoryStore().add_preference(GLOBAL_PREFERENCE)
    db_path = resolve_store_path(DEFAULT_MEMORY_STORE)
    db_path.write_bytes(b"not a database " * 300)
    provider = _RecordingSession(PROVIDER_LABEL_CLAUDE)
    _run_on(monkeypatch, provider)

    await cli_chat._chat("say hello", None, agent="pirate")

    (message,) = provider.sent
    assert _carries_the_agent(message, "say hello"), message
    assert GLOBAL_PREFERENCE in message, message
    err = capsys.readouterr().err
    notices = [line for line in err.splitlines() if "Memory database not read" in line]
    assert len(notices) == 1, err
    assert notices[0].startswith("⚠  Memory database not read ("), err
    assert notices[0].endswith(NOTICE_END), err
    assert "Session context not built" not in err, err
    assert db_path.read_bytes() == b"not a database " * 300


@pytest.mark.asyncio
async def test_the_notice_of_an_unread_database_is_safe_to_print(
    monkeypatch, capsys, caplog, tmp_path
) -> None:
    _pirate_agent(tmp_path / "agent-skills")
    _fill_default_store()
    provider = _RecordingSession(PROVIDER_LABEL_CLAUDE)
    _run_on(monkeypatch, provider)

    refusal = "disk \x1b[2J gone"

    def _refuses(self: VectorMemoryStore) -> None:
        raise OSError(refusal)

    monkeypatch.setattr(VectorMemoryStore, "init", _refuses)
    caplog.set_level(logging.DEBUG, logger="kiro_crew.cli_chat_context")

    await cli_chat._chat("say hello", None, agent="pirate")

    (message,) = provider.sent
    assert _carries_the_agent(message, "say hello"), message
    err = capsys.readouterr().err
    assert "\x1b" not in err, repr(err)
    assert [line for line in err.splitlines() if "Memory database not read" in line] == [
        f"⚠  Memory database not read ({safe_terminal_line(refusal)}{NOTICE_END}"
    ], repr(err)
    (record,) = [r for r in caplog.records if r.name == "kiro_crew.cli_chat_context"]
    assert record.getMessage() == "The default memory store was not opened for a chat"
    assert record.exc_info and record.exc_info[0] is OSError


@pytest.mark.asyncio
async def test_a_member_on_a_named_store_reads_nothing_from_the_default_database(
    monkeypatch, tmp_path
) -> None:
    _pirate_agent(tmp_path / "agent-skills")
    db_path = _fill_default_store()
    opened = _stores_opened_from_here(monkeypatch)
    provider = _RecordingSession(PROVIDER_LABEL_CLAUDE)
    cfg = _run_on(monkeypatch, provider)
    cfg.agents["acme"] = KiroCrewAgentConfig(kiro_agent="pirate", memory_store="acme")
    cfg.memory_stores["acme"] = MemoryStoreConfig()

    await cli_chat._chat(TYPED, None, agent="acme")

    (message,) = provider.sent
    assert _carries_the_agent(message, TYPED), message
    assert not [kind for kind, text in STORED.items() if text in message], message
    assert db_path not in [store._db_path for store in opened]


@pytest.mark.asyncio
async def test_a_kiro_harness_session_opens_no_database(monkeypatch, tmp_path) -> None:
    _pirate_agent(tmp_path / "agent-skills")
    _fill_default_store()
    opened = _stores_opened_from_here(monkeypatch)
    provider = _KiroHarnessSession("is_kas_backend")
    _run_on(monkeypatch, provider)

    await cli_chat._chat(TYPED, None, agent="pirate")

    assert provider.sent == [TYPED]
    assert opened == []


@pytest.mark.asyncio
async def test_the_build_reads_in_this_process_and_records_no_use(monkeypatch, tmp_path) -> None:
    """No pool child (it would outlive the handle), no use stamp, all undone before the close."""
    _pirate_agent(tmp_path / "agent-skills")
    db_path = _fill_default_store()
    provider = _RecordingSession(PROVIDER_LABEL_CLAUDE)
    _run_on(monkeypatch, provider)
    handed: list[object] = []
    real_close = VectorMemoryStore.close

    def _offload(store, kind, args):
        handed.append(kind)
        return None

    def _close(self: VectorMemoryStore) -> None:
        handed.append((ContextBuilder.get_memory_for().vector_store, recall_pool.offload))
        real_close(self)

    monkeypatch.setattr(recall_pool, "pool_enabled", lambda: True)
    monkeypatch.setattr(recall_pool, "offload", _offload)
    monkeypatch.setattr(VectorMemoryStore, "close", _close)

    await cli_chat._chat(TYPED, None, agent="pirate")

    (message,) = provider.sent
    assert STORED["lesson"] in message and STORED["episode"] in message, message
    assert handed == [(None, _offload)]
    assert recall_pool.offload is _offload
    with contextlib.closing(sqlite3.connect(db_path)) as db:
        stamps = db.execute("SELECT last_accessed_at FROM episodic_memories").fetchall()
    assert stamps == [(None,)]
