"""What a dashboard send settles before its turn: the harness command it opens with.
Whether it binds an agent is
:mod:`kiro_crew.dashboard.chat_api.send_binding`; its send id and claim are settled in
:mod:`kiro_crew.dashboard.chat_api.send_gates`.

An owner composed by :mod:`kiro_crew.dashboard.chat_handlers`: its functions run on the
handlers module's globals, so a test patches them, and every name they read, there.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_handlers import (
        DashboardState,
        KiroCrewConfig,
        _ChatSlot,
        _forwards_harness_command,
        effective_session_key,
        is_claude_code,
    )


async def _send_harness_command(message: str, state: DashboardState, slot: _ChatSlot) -> str:
    """The harness slash command *message* opens with, or ``""`` for plain text.

    The same predicate the runner forwards on (``_forwards_harness_command``), so
    what this refuses is exactly what would reach the harness as a command. The
    config is read only for a first word that starts with ``/``.
    """
    first_word = message.split()[0] if message.strip() else ""
    if not first_word.startswith("/"):
        return ""
    cfg = await asyncio.to_thread(KiroCrewConfig.load)
    cc_provider = is_claude_code(cfg.agent.provider)
    forwarded = await _forwards_harness_command(
        state, effective_session_key(slot), first_word, cc_provider=cc_provider, message=message
    )
    return first_word if forwarded else ""
