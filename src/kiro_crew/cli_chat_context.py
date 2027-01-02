"""The session context a ``kirocrew chat`` session opens with.

Every other surface (the dashboard, a channel, cron, ``kirocrew run``) opens a
session with the message ``ContextBuilder.build_message`` assembles: the agent's
``[AGENT SYSTEM PROMPT]``, the session context with its memory, lessons, critical
rules and skill directory, and ``file://`` steering on Claude Code. A harness
other than Kiro's reads a custom agent's ``prompt`` and its ``skill://`` skills
from that message alone; every mirror rules both withheld on that premise. The
CLI therefore builds the same message for those harnesses.

kiro-cli and KAS load the agent's prompt and skills themselves, so a CLI session
on either keeps sending the typed text as it did before: no session context is
added there.

Only a session's FIRST message carries it, as on those surfaces: the session holds
it from then on. ``build_message`` decides per harness what that message holds.
"""

from __future__ import annotations

import asyncio
import logging
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Protocol

from kiro_crew.agent_discovery import served_provider_label
from kiro_crew.agent_sdk.capabilities import capabilities_of
from kiro_crew.config import KiroCrewConfig
from kiro_crew.context import ContextBuilder
from kiro_crew.context_assembly.budget import window_for_provider_client
from kiro_crew.context_assembly.inclusion import CONTEXT_GROUP_PROJECT
from kiro_crew.essential_delivery import RECEIPT_RESETTING_COMMANDS
from kiro_crew.executors import run_in_embed_pool
from kiro_crew.hooks import HookManager
from kiro_crew.learn import LessonStore
from kiro_crew.memory import MemoryStore
from kiro_crew.memory_stores import DEFAULT_MEMORY_STORE, named_store_or_empty, resolve_store_path
from kiro_crew.quick_prompts import QUICK_PROMPTS, user_quick_prompt
from kiro_crew.skills import SkillsLoader
from kiro_crew.terminal_safe import safe_terminal_line

logger = logging.getLogger(__name__)


class _LiveSession(Protocol):
    """What :meth:`CliSessionContext.owed` reads off the chat's live provider."""

    @property
    def context_incarnation(self) -> object: ...


#: The provider flags naming the harnesses whose saved session ``kirocrew chat
#: --continue`` restores (``cli_chat_runs.start_run``).
_KIRO_HARNESS_FLAGS = ("is_kiro_backend", "is_kas_backend")


@contextmanager
def _default_store_attached(
    memory: MemoryStore, lessons: LessonStore, memory_store: str
) -> Iterator[None]:
    """Attach the default store's database to *memory* for one build.

    Kiro Crew's own memory keeps a lesson saved with ``kirocrew learn add`` in that database,
    never in the lessons file, and the gateway and ``kirocrew run`` build their first message
    with it attached. Here it is opened for the build, after a check that it exists, and closed
    after it, so a chat holds no handle between turns. It is not attached while the lessons file
    holds a lesson or cannot be read: the builder reads lessons from a populated database alone,
    so such a chat builds as it did before. Every read stays in this process, because a recall
    pool child would outlive the handle it read for. No embedding model is bound, so facts and
    episodes are matched by keyword, a search that records no use of a row. A database that
    cannot be opened costs its part of the context, never the rest. A member bound to a named
    store is left as it is: its context withholds memory and lessons.
    """
    db_path = resolve_store_path(DEFAULT_MEMORY_STORE)
    try:
        skip = named_store_or_empty(memory_store) or not db_path.exists() or lessons.load_all()
    except Exception:  # noqa: BLE001 - what cannot be read is the build's to report
        skip = True
    if skip:
        yield
        return
    # Imported here: a chat that attaches no database must not pay for the store's numpy.
    from kiro_crew import recall_pool
    from kiro_crew.vector_memory import VectorMemoryStore

    try:
        cfg = KiroCrewConfig.load()
        store = VectorMemoryStore(db_path, embedding_dim=cfg.memory.embedding_dim, config=cfg)
        store.init()
    except Exception as exc:
        logger.debug("The default memory store was not opened for a chat", exc_info=True)
        print(
            f"⚠  Memory database not read ({safe_terminal_line(str(exc))}); "
            "this session's context is built without its lessons and memories.",
            file=sys.stderr,
        )
        yield
        return
    offload = recall_pool.offload
    recall_pool.offload = lambda *_args, **_kwargs: None
    memory.vector_store = store
    try:
        yield
    finally:
        memory.vector_store = None
        recall_pool.offload = offload
        store.close()


def _on_kiro_harness(provider: object) -> bool:
    return any(getattr(provider, flag, None) is True for flag in _KIRO_HARNESS_FLAGS)


def _first_word(text: str) -> str:
    words = text.split(maxsplit=1)
    return words[0] if words else ""


async def _is_harness_command(text: str) -> bool:
    """Whether *text* opens with a slash command, which a harness runs only bare.

    A harness runs a command only when the command opens the prompt text, so
    behind the session context it would reach the model as words. A quick prompt
    is a macro ``build_message`` expands, not a command, so it keeps the context.
    A user prompt is a file, so its lookup runs off the loop.
    """
    word = _first_word(text)
    if not word.startswith("/") or word.lower() in QUICK_PROMPTS:
        return False
    return await asyncio.to_thread(user_quick_prompt, word) is None


@dataclass(frozen=True)
class CliSessionContext:
    """Builds the first message of each session a CLI chat opens."""

    builder: ContextBuilder
    session_key: str
    #: The kiro agent the session runs: the execution template ``build_message``
    #: reads the prompt and the ``skill://`` mapping from.
    agent: str
    #: The store ``resolve_agent_bindings`` resolved for the session.
    memory_store: str
    #: ``None`` for every group. A member bound to a named store gets neither
    #: memory nor lessons injected here: its tools use the store its run is bound
    #: to (``cli_chat_run_session.bind_run_session``), and Global memory is not the
    #: member's to read.
    context_groups: frozenset[str] | None

    @staticmethod
    def clears_history(text: str) -> bool:
        """Whether *text* is a harness command that discards the session's history."""
        return _first_word(text) in RECEIPT_RESETTING_COMMANDS

    def owed(self, provider: _LiveSession, delivered_to: object | None) -> bool:
        """Whether the next turn goes to a session the context has not reached.

        *delivered_to* is ``provider.context_incarnation`` read after the last turn
        that carried the context, ``None`` before any did. A changed incarnation is
        another conversation or a respawned process, so it owes the context again.

        shortcut: a backend process that exits between turns is seen only once the
        send that respawned it changed the incarnation, so that one turn goes as
        typed and the next carries the context. Asking the process itself would
        attribute a shared runtime's liveness to this session; upgrade when a
        provider exposes a per-session liveness answer.
        """
        return delivered_to is None or provider.context_incarnation != delivered_to

    def _build_message(self, text: str, **kwargs: Any) -> Any:
        """``build_message`` for *text* as a new session's first message, the database attached."""
        builder = self.builder
        with _default_store_attached(builder.memory, builder.lessons, self.memory_store):
            return self.builder.build_message(
                text, True, self.session_key, memory_store=self.memory_store, **kwargs
            )

    async def first_message(self, provider: object, text: str) -> str | None:
        """*text* as the first message of the session *provider* serves.

        ``None`` means *text* goes as typed: the provider's harness loads the agent
        itself (``SessionCapabilities.harness_loads_agent_context``, kiro-cli and
        KAS), or, with the context still owed, *text* is a harness command or the
        build failed, which a one-line notice reports.
        *provider* is the live provider; ``build_message`` admits it as the
        session's context provider through ``context_provider_of``.
        """
        if capabilities_of(provider).harness_loads_agent_context or await _is_harness_command(text):
            return None
        try:
            # Off-loop: the build reads memory and may embed the recall query.
            # The hook result is not acted on, as on the dashboard and the task
            # runner: a transform or injected context is already in the message.
            message, _hook = await run_in_embed_pool(
                self._build_message,
                text,
                # A terminal renders neither the dashboard's [OPTIONS:] chips nor
                # its widgets, so their guidance is left out.
                interactive=False,
                agent=self.agent,
                context_groups=self.context_groups,
                provider_type=served_provider_label(provider),
                model_window=window_for_provider_client(provider),
                context_provider=provider,
            )
        except Exception as exc:
            # A failed build costs the context, never the turn: the typed text goes.
            logger.debug("The kirocrew chat session context was not built", exc_info=True)
            print(
                f"⚠️  Session context not built ({safe_terminal_line(str(exc))}); "
                "sending your message without it.",
                file=sys.stderr,
            )
            return None
        return message


async def build_cli_session_context(
    *, hooks: HookManager, bot_name: str, session_key: str, agent: str, memory_store: str
) -> CliSessionContext:
    """The context builder for one CLI chat.

    *hooks* is the CLI's own gate manager, so the message hooks are the ones its
    tool gate runs. The builtin skills are not synced here: the gateway owns that
    sync, and the loader reads the tree already on disk.
    """

    def _stores() -> tuple[MemoryStore, SkillsLoader, LessonStore]:
        return MemoryStore(), SkillsLoader(install_builtins=False), LessonStore()

    memory, skills, lessons = await asyncio.to_thread(_stores)
    builder = ContextBuilder(
        memory=memory, skills=skills, hooks=hooks, lessons=lessons, bot_name=bot_name
    )
    return CliSessionContext(
        builder=builder,
        session_key=session_key,
        agent=agent,
        memory_store=memory_store,
        context_groups=(
            frozenset({CONTEXT_GROUP_PROJECT}) if named_store_or_empty(memory_store) else None
        ),
    )
