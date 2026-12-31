"""Whether a session may use the gateway's shared MCP backends.

A shared backend runs in the global ``standard`` sandbox
(``backend._sandboxed_backend_argv``). A session confined beyond that tier, or
whose harness runs under Kiro Crew's credential mask, would reach a process
fenced less than itself. The provider factory puts :data:`PER_CHAT_ENV` in such a
session's environment, and each of its stubs then takes its local per-chat
fallback (``stub_fallback.fallback_exec``) without contacting the gateway: the
server runs inside the session's own sandbox, and a ``secret://`` value, which
only the gateway resolves, refuses the launch instead of reaching it.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

#: Set to ``"1"`` in a confined session's environment; read by the stub. The
#: session's own process environment is outside the agent's reach.
PER_CHAT_ENV = "KIROCREW_MCP_PER_CHAT"


def is_per_chat_env(env: object) -> bool:
    """Whether a session's extra environment *env* carries the per-chat mark."""
    return isinstance(env, dict) and env.get(PER_CHAT_ENV) == "1"


def uses_shared_backends(backend: str, tier: str) -> bool:
    """Whether a session of *backend* at sandbox *tier* may attach to shared backends.

    *tier* is the tier the session starts at (``harness_sandbox_mode``). False when
    the tier the wrap applies (the governed ``sandbox.min_level`` floor included) is
    stricter than ``standard``, or when *backend* is an enforced harness whose
    credential mask applies at that tier: through a sandbox backend, or on native
    Windows through the harness mask, whose Low-integrity child could not open the
    gateway's pipe in any case.
    """
    from kiro_crew.agent_sdk.tool_gate import is_enforced, windows_mask_state
    from kiro_crew.sandbox_spawn import credential_mask_applies
    from kiro_crew.sandbox_tiers import _TIER_ORDINALS, _mode_to_level, effective_sandbox_mode

    level = _mode_to_level(effective_sandbox_mode(tier))
    if _TIER_ORDINALS[level] > _TIER_ORDINALS["standard"]:
        return False
    if not is_enforced(backend):
        return True
    return not (credential_mask_applies(tier) or windows_mask_state(backend, tier) is not None)


def session_uses_shared_backends(backend: str, tier: str, session_key: str) -> bool:
    """:func:`uses_shared_backends` for *session_key*'s session.

    Also False for a session that runs an app's own agent whose app hides home paths
    from it (``apps.agent_home_masks``): a shared backend runs without those masks. Read
    while the provider is built, on the event loop, so it reads no file: the answer is the
    one the allocation read off the loop (:func:`read_app_masks`, :func:`app_masks_held`),
    and a session bound to an app's agent with none held runs its servers per chat.
    """
    if not uses_shared_backends(backend, tier):
        return False
    held = _HELD_APP_MASKS.get()
    if held is not None and held[0] == session_key:
        return not held[1]
    from kiro_crew.apps.agent_launch import bound_app

    return not bound_app(session_key)


#: ``(session key, whether its app masks it)`` for the provider being built now.
_HELD_APP_MASKS: ContextVar[tuple[str, bool] | None] = ContextVar(
    "session_app_masks_held", default=None
)


async def read_app_masks(session_key: str) -> bool:
    """Whether *session_key*'s app hides home paths from its agent, read off the loop.

    A session bound to no app's agent is answered from memory.
    """
    from kiro_crew.apps.agent_home_masks import session_declares_masks
    from kiro_crew.apps.agent_launch import bound_app

    if not bound_app(session_key):
        return False
    return await asyncio.to_thread(session_declares_masks, session_key)


@contextmanager
def app_masks_held(session_key: str, masked: bool) -> Iterator[None]:
    """Hold :func:`read_app_masks`'s answer for the provider built inside the block."""
    token = _HELD_APP_MASKS.set((session_key, masked))
    try:
        yield
    finally:
        _HELD_APP_MASKS.reset(token)
