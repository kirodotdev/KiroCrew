"""One open dashboard chat on a real session manager and the packaged scripted engine.

Everything from the message to its prompt is the product's own: the chat state, the
session manager, the agent files, the login, the identity files. The engine alone is
scripted (``model_logging_engine.py``). ``OpenChat.say`` runs one turn and gives back the
prompt the engine got and the hand-offs to a worker thread that the turn waited for before
that prompt left, its own and those of the tasks it started.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import json
import sys
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from chat_test_helpers import _make_state, run_as_slot_task
from real_data_home import refuse_real_home

from kiro_crew.hooks import HOOK_EVENT_USER_PROMPT_SUBMIT, ScriptHookStore
from kiro_crew.testing.wait import finished, until_parked

ENGINE = Path(__file__).with_name("model_logging_engine.py")
#: Modules that only carry a hand-off: the code above them is what waits.
_CARRIERS = ("executors", "executors_fabric", "loop_thread_answers", "enqueue_only_pool")
#: Functions that do. A step that reads for itself asks through the first two.
_CARRYING = (
    "turn_facts_fabric:ask",
    "turn_facts_fabric:as_admitted",
    "dashboard.chat_persistence:_dispatch_to_worker",
)
#: Handed off beside the turn. Each is answered only once the prompt has left, so a turn that
#: waited for one would never send it.
_BESIDE = ("milestones:_submit", "mcp_gateway.claim:_send_claim_inner")


@dataclass
class Turn:
    """What one message led to."""

    prompt: str = ""
    model: str = ""
    #: The engine's session and process the prompt went to.
    sid: str = ""
    pid: int = 0
    #: ``module:function`` of each hand-off the turn waited for before its prompt left.
    trips: list[str] = field(default_factory=list)
    #: The commands the turn's own hooks run on the message.
    hooks: list[str] = field(default_factory=list)
    #: Its prompt left, or the turn ended without one.
    left: asyncio.Event = field(default_factory=asyncio.Event)


#: The turn whose code runs: a task a turn starts carries the turn's context.
_TURN: contextvars.ContextVar[Turn | None] = contextvars.ContextVar("turn", default=None)


class _NotedHooks(ScriptHookStore):
    """The gateway's hook store, which starts no process: it notes what would run."""

    def __init__(self, home: Path) -> None:
        super().__init__(home, load=False)
        self.ran: list[str] = []

    async def fire(self, event: str, *args: Any, **kwargs: Any) -> list:
        if event == HOOK_EVENT_USER_PROMPT_SUBMIT:
            self.ran += [h.command for h in kwargs.get("extra_hooks", ()) if h.event == event]
        return []


class OpenChat:
    """One chat of the dashboard: ``say`` a message, read what the engine was sent."""

    def __init__(self, state: Any, slot: Any, log: Path) -> None:
        self.state, self.slot, self.sessions = state, slot, state.sessions
        self._log = log

    @classmethod
    def of(cls, state: Any, name: str, log: Path, agent: str = "") -> OpenChat:
        """The chat *name* of the gateway whose engine writes its prompts to *log*."""
        slot = state.get_or_create_slot(name, agent=agent)
        # Named by hand, so no session of its own is asked for a title.
        slot.title, slot._titled = "A chat", True
        return cls(state, slot, log)

    def beside(self, name: str) -> OpenChat:
        """Another chat of the same gateway."""
        return self.of(self.state, name, self._log)

    @property
    def provider(self) -> Any:
        from kiro_crew.dashboard.chat_utils_slots import effective_session_key

        return self.sessions.get_provider(effective_session_key(self.slot))

    def prompts(self) -> list[dict]:
        if not self._log.exists():
            return []
        return [json.loads(line) for line in self._log.read_text(encoding="utf-8").splitlines()]

    async def say(self, text: str, **kwargs: Any) -> Turn:
        from kiro_crew.dashboard import chat_runner

        before = len(self.prompts())
        hooks = self.state._hook_store = _NotedHooks(self._log.parent)
        turn = Turn(hooks=hooks.ran)
        row = self.slot.append("user", text)
        # What the send route says of a message the owner typed in the composer.
        sent_by_owner = dict.fromkeys(
            ("_directive_user_origin", "_directive_owner_origin", "_from_composer"), True
        )
        kwargs = {**sent_by_owner, "_current_message": row, **kwargs}

        async def run() -> None:
            _TURN.set(turn)
            try:
                await chat_runner._run_chat(self.state, self.slot, text, **kwargs)
            finally:
                turn.left.set()

        await run_as_slot_task(self.slot, run())
        sent = self.prompts()[before:]
        if sent:
            turn.prompt, turn.model = sent[0]["text"], sent[0]["model"]
            turn.sid, turn.pid = sent[0]["sid"], sent[0]["pid"]
        return turn


@contextlib.asynccontextmanager
async def another_turn(chat: OpenChat) -> AsyncIterator[Any]:
    """Another turn has the chat's session. Yields what a message waits for then."""
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    key = effective_session_key(chat.slot)
    await chat.sessions.get_or_create(key, agent=chat.slot.agent or None)
    try:
        yield chat.sessions._sessions[chat.sessions._fold_key(key)].semaphore
    finally:
        chat.sessions.release(key)


@contextlib.asynccontextmanager
async def a_replay(chat: OpenChat) -> AsyncIterator[Any]:
    """The chat's messages are replayed into a new session of its."""
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key
    from kiro_crew.messaging.link import canonical_key

    key = effective_session_key(chat.slot)
    chat.sessions.open_replay_gap(key)
    try:
        yield chat.sessions._lifecycle_boundary().state.replay_gaps[canonical_key(key)].closed
    finally:
        chat.sessions.close_replay_gap(key)


async def say_behind(
    behind: Callable[..., Any], chat: OpenChat, text: str, change: Callable[[], Any]
) -> Turn:
    """Say *text* while *behind* has the session, and make *change* while it waits for it."""
    async with behind(chat) as held:
        message = asyncio.create_task(chat.say(text))
        await until_parked(held)
        change()
    return await finished(message, "the message that waited")


def _handed_over(answer: asyncio.Future) -> asyncio.Future:
    """A worker's *answer* was made for a waiter: note it when that is a turn on its way."""
    turn = _TURN.get()
    if turn is None or turn.left.is_set():
        return answer
    trip = _step_that_waits()
    if trip not in _BESIDE:
        turn.trips.append(trip)
        return answer

    async def once_it_left() -> Any:
        await turn.left.wait()
        return await answer

    return asyncio.ensure_future(once_it_left())


def _step_that_waits() -> str:
    """``module:function`` of the product's code that made the hand-off."""
    frame = sys._getframe(2)
    while frame is not None:
        module = frame.f_globals.get("__name__", "")
        name = module.removeprefix("kiro_crew.")
        trip = f"{name}:{frame.f_code.co_name}"
        if name != module and name.rpartition(".")[2] not in _CARRIERS and trip not in _CARRYING:
            return trip
        frame = frame.f_back
    return "a step of no module of ours"


def write_config(**parts: Any) -> None:
    """``config.json`` of the test home: an unsandboxed engine, plus *parts*."""
    from kiro_crew.config.loader import config_path

    refuse_real_home()
    path = config_path()
    refuse_real_home(path)  # what is written, when a test patched the resolver
    path.parent.mkdir(parents=True, exist_ok=True)
    agent = {"sandbox": "off", **parts.pop("agent", {})}
    path.write_text(json.dumps({"agent": agent, **parts}), encoding="utf-8")


def engine_home_in(folder: Path, monkeypatch: Any) -> None:
    """Keep the engine's own answers in *folder*: the home they are in otherwise is the
    user's, and the next test with a project of the same path would find them there."""
    from kiro_crew import kiro_cli_workspace_trust as trust

    monkeypatch.setattr(trust, "_kiro_home", lambda: str(folder / "engine-home"))


def trust_as_the_engine_does(folder: Path, name: str = "permissions.yaml") -> Path:
    """The engine's own "Trust this workspace?" answered with yes for *folder*, after
    :func:`engine_home_in`."""
    from kiro_crew import kiro_cli_workspace_trust as trust

    assert Path(trust._kiro_home()).name == "engine-home"
    identity = trust._identity(str(folder))
    assert identity is not None
    path = Path(trust._kiro_home(), trust._WORKSPACE_ROOTS_DIRNAME, trust._bucket(*identity), name)
    path.parent.mkdir(parents=True, exist_ok=True)
    yes = {"rules": [], "workspaceTrusted": True}
    text = json.dumps(yes) if name.endswith(".json") else "rules: []\nworkspaceTrusted: true\n"
    path.write_text(text, encoding="utf-8")
    return path


def _a_bot(cfg: Any, name: str) -> None:
    """The Bot *name*, as its page saves it: the packaged agent with a memory of its own."""
    from kiro_crew.config.loader import KiroCrewAgentConfig
    from kiro_crew.memory_stores import persist_member_config, provision_member_memory

    refuse_real_home()
    cfg.agents[name] = KiroCrewAgentConfig(kiro_agent="kirocrew")
    provision_member_memory(cfg, name)
    persist_member_config(cfg, name, create=True)


@contextlib.asynccontextmanager
async def open_chat(
    tmp_path: Path,
    monkeypatch: Any,
    *,
    agent: str = "",
    bot: str = "",
    project: Path | None = None,
    model: str = "auto",
) -> AsyncIterator[OpenChat]:
    """A chat of this test's own home, ready for its first message. *bot* is made for it."""
    from kiro_crew.acp import batch_guard, session_handle
    from kiro_crew.agent import rebuild_agent_config_reporting
    from kiro_crew.config import KiroCrewConfig, live
    from kiro_crew.config.loader import build_provider_factory
    from kiro_crew.config.paths import config_dir
    from kiro_crew.context import ContextBuilder
    from kiro_crew.history import ConversationLog
    from kiro_crew.hooks import HookManager
    from kiro_crew.kiro_prerequisite import KiroPrerequisiteService
    from kiro_crew.learn import LessonStore
    from kiro_crew.memory import MemoryStore
    from kiro_crew.session import SessionManager
    from kiro_crew.skills import SkillsLoader
    from kiro_crew.testing.fake_kas_engine import fake_kas_engine_env, seed_placeholder_sign_in

    # The scripted engine reports no server of its own.
    monkeypatch.setattr(session_handle, "_MCP_DRAIN_NO_REPORT_CEILING", 0.05)
    log = tmp_path / "engine.jsonl"
    monkeypatch.setenv("MODEL_LOG", str(log))
    for name, value in fake_kas_engine_env(tmp_path / "engine", ENGINE).items():
        monkeypatch.setenv(name, value)
    write_config(agent={"model": model})
    seed_placeholder_sign_in(config_dir())
    cfg = KiroCrewConfig.load()
    if bot:
        _a_bot(cfg, bot)
        cfg = KiroCrewConfig.load()
    rebuild_agent_config_reporting()
    sessions = SessionManager(cfg, provider_factory=build_provider_factory(cfg))
    live.watch().prime(cfg)
    state = _make_state(tmp_path)
    state.sessions = sessions
    state.conversation_log = ConversationLog()
    state.context_builder = ContextBuilder(
        memory=MemoryStore(),
        skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
        hooks=HookManager(),
        lessons=LessonStore(),
    )
    state.context_builder.conversation_log = state.conversation_log
    service = KiroPrerequisiteService()
    state.kiro_prerequisite_service = service
    await service.seed_sessions_baseline()
    sessions.spawn_identity_reader = service.read_spawn_identity
    chat = OpenChat.of(state, "chat-1", log, bot or agent)
    if project is not None:
        chat.slot.project = str(project)

    wrap, note = asyncio.futures.wrap_future, batch_guard.note_prompt

    def wrap_future(future: Any, *, loop: Any = None) -> Any:
        return _handed_over(wrap(future, loop=loop))

    def note_prompt(*args: Any, **kwargs: Any) -> None:
        turn = _TURN.get()
        if turn is not None:
            turn.left.set()
        note(*args, **kwargs)

    monkeypatch.setattr(asyncio.futures, "wrap_future", wrap_future)
    monkeypatch.setattr(asyncio, "wrap_future", wrap_future)
    monkeypatch.setattr(batch_guard, "note_prompt", note_prompt)
    try:
        yield chat
    finally:
        await sessions.close_all()
