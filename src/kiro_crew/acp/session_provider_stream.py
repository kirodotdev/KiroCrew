"""The provider's turn stream, its steers, and the usage it reads back.

Each function here is an ``AcpSessionProvider`` method: the class binds it by name,
so it reads and writes the provider's own state on the instance, and a patch of the
method on the class or on an instance reaches every caller. It logs under
``kiro_crew.acp.session_provider``.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Callable
from contextlib import aclosing

from kiro_crew.acp.client import resolve_prompt_timeout_for_deadline
from kiro_crew.agent_sdk.steer_origin import STEER_ORIGIN_USER
from kiro_crew.providers.base import LLMEvent

logger = logging.getLogger("kiro_crew.acp.session_provider")


def set_keep_transcript(self, value: bool) -> None:
    """Mark the underlying session handle to keep (or delete) its
    transcript files at destroy(). Set True by SubagentManager before
    teardown so the transcript survives as spawn_continue's resume
    material; the tombstone pruner / conversation TTL sweep owns its
    eventual deletion."""
    try:
        self._handle.keep_transcript = value and self.memory_mode == "persistent"
    except Exception:  # pragma: no cover - handle types without the attr
        logger.debug("set_keep_transcript: handle rejected attribute", exc_info=True)


def flush_native_child_text(self) -> list:
    """See AcpSessionHandle.flush_native_child_text (a turn cut short)."""
    flush = getattr(self._handle, "flush_native_child_text", None)
    return list(flush()) if callable(flush) else []


def prompt_timeout_for_deadline(self, deadline: float) -> float:
    """Resolve the immutable transport budget this ACP session supports."""
    return resolve_prompt_timeout_for_deadline(deadline)


async def stream(
    self,
    message: str,
    timeout: float | None = None,
    *,
    allow_image: bool = True,
    sign_in_ask: str = "",
    prompt_gate: Callable[[], None] | None = None,
) -> AsyncIterator[LLMEvent]:
    """Send a prompt and yield LLMEvent objects until the turn completes."""
    async with aclosing(
        self._stream_turn(
            message,
            timeout,
            allow_image=allow_image,
            sign_in_ask=sign_in_ask,
            prompt_gate=prompt_gate,
        )
    ) as events:
        async for event in events:
            yield event


async def steer(self, message: str, *, origin: str = STEER_ORIGIN_USER) -> bool:
    """Forward a mid-turn steer, and who wrote it, to the session handle (kiro _session/steer).

    A failed steer is ambiguous only when its OWN frame was left buffered:
    the session's outstanding prompt says nothing about a steer that was
    refused before its first byte, and marking that steer possibly
    delivered would make the next turn skip an instruction that never
    reached the backend.
    """
    return await self._guarded(self._handle.steer(message, origin=origin), own_write_only=True)


async def clear_pending_steers(self) -> bool | None:
    """Forward a steer clear to the session handle (kiro ``_session/steer/clear``)."""
    return await self._guarded(self._handle.clear_pending_steers(), own_write_only=True)


def context_usage_pct(self) -> float:
    """Return last known context usage percentage."""
    return self._handle.last_prompt_stats.context_pct


def context_usage_unknown(self) -> bool:
    """True when the 0% reading is a post-compaction unknown, not an empty
    transcript."""
    return self._handle.last_prompt_stats.context_pct_unknown


def context_window_tokens(self) -> int:
    """Return the context window size in tokens."""
    return self._handle.last_prompt_stats.context_window_tokens


def context_used_tokens(self) -> int:
    """Return tokens used in the current context."""
    return self._handle.last_prompt_stats.context_used_tokens


def billing_stats(self) -> object | None:
    """Live per-turn billing stats (public — see LLMProvider).

    The same object ``last_prompt_stats`` exposes and the context accessors
    above read; declaring it here is what makes the accounting path's read a
    stated capability instead of a search for that attribute name. The handle
    installs a fresh object as each turn begins, which is the identity the
    accounting path compares against.
    """
    return self._handle.last_prompt_stats


def stream_events(
    self, message: str, timeout: float | None = None, *, allow_image: bool = True
) -> AsyncIterator[LLMEvent]:
    """Send a prompt and yield events. AcpClient-compatible name for stream().

    Delegates to stream() (NOT self._handle.prompt() directly) so it
    inherits the AcpRuntimeDead -> AcpProcessDied / AcpAuthRequired
    translation. Returning the raw handle iterator let AcpRuntimeDead (an
    AcpRuntimeError, not an AcpError) escape chat_runner's handlers on a
    runtime death at prompt start -> unhandled crash instead of retry/login.
    """
    if timeout is None:
        return self.stream(message, allow_image=allow_image)
    return self.stream(message, timeout=timeout, allow_image=allow_image)


def set_resume_session_id(self, sid: str) -> None:
    """Store a session ID for future resume via session/load."""
    self._resume_session_id = sid
