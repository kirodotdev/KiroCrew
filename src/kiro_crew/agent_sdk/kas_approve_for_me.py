"""The application's seam to KAS "approve for me" (:mod:`kiro_crew.acp.kas_approve_for_me`).

The dashboard and the session allocator reach the ACP layer only through
:mod:`kiro_crew.agent_sdk`; these are the few names they use, each a thin call.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any


def register_owner_check(check: Callable[[str], bool], at_start: Callable[[str], bool]) -> None:
    """Install the dashboard's answers to "may this session keep approve-for-me on?" and
    "may its engine start with it?"."""
    from kiro_crew.acp import kas_approve_for_me

    kas_approve_for_me.register_owner_check(check, at_start)


def engine_supported() -> bool:
    """Whether the engine is known to send its approve-for-me verdict to Crew. Memory only."""
    from kiro_crew.acp import kas_approve_for_me

    return kas_approve_for_me.engine_supported()


def cli_writes(words: list[str]) -> bool:
    """Whether *words*, a ``gh`` or an ``aws`` command line, may do more than read."""
    from kiro_crew.acp import batch_guard

    return (batch_guard._gh_is_write if words[0] == "gh" else batch_guard._aws_is_write)(words)


def may_stay_on(session_key: str) -> bool:
    """Whether *session_key* may hold approve-for-me on now. Memory only; fails closed."""
    from kiro_crew.acp import kas_approve_for_me

    return kas_approve_for_me.may_stay_on(session_key)


def refresh_engine_support() -> bool:
    """Re-read whether the engine sends its verdict to Crew. Blocking."""
    from kiro_crew.acp import kas_approve_for_me

    return kas_approve_for_me.refresh_engine_support()


def refresh_engine_support_soon() -> Any:
    """:func:`refresh_engine_support` on a worker thread, from a running loop; else now."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return refresh_engine_support()
    return loop.create_task(asyncio.to_thread(refresh_engine_support))


def session_env(session_key: str, extra_env: dict[str, str] | None) -> dict[str, str] | None:
    """*extra_env* for a session about to start, with the engine switch set for it."""
    from kiro_crew.acp import kas_approve_for_me

    return kas_approve_for_me.session_env(session_key, extra_env)


def check_reads_whole(text: str) -> bool:
    """Whether the engine's check reads a user message of *text* to its end."""
    from kiro_crew.acp import kas_approve_for_me

    return kas_approve_for_me.check_reads_whole(text)
