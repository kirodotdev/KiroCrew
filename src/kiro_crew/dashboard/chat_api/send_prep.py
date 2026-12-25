"""What a dashboard send settles around its turn: the permissions earlier turns left
unresolved and the harness command it opens with. Whether it binds an agent is
:mod:`kiro_crew.dashboard.chat_api.send_binding`; its send id and claim are settled in
:mod:`kiro_crew.dashboard.chat_api.send_gates`.

An owner composed by :mod:`kiro_crew.dashboard.chat_handlers`: its functions run on the
handlers module's globals, so a test patches them, and every name they read, there.
"""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_handlers import (
        DashboardState,
        KiroCrewConfig,
        _ChatSlot,
        _forwards_harness_command,
        effective_session_key,
        is_claude_code,
        sel,
    )


def _sweep_stale_permissions(slot: "_ChatSlot") -> None:
    """Mark unresolved permissions from prior turns as stale.

    Called once at turn-start, before the new user message is appended.
    Safe: if we're starting a new turn, any prior unresolved permission
    is definitionally orphaned — the LLM that requested it is gone.

    Note: if the same slot is open in multiple tabs, an in-flight pending
    approval in tab A may be marked stale by a turn-start in tab B. The
    failure mode is benign (user re-clicks approve); single-tab use is
    unaffected.
    """
    for msg in slot.messages:
        if msg.get("role") != "permission":
            continue
        try:
            cls = json.loads(msg.get("cls", "{}"))
        except (json.JSONDecodeError, TypeError):
            continue
        if not isinstance(cls, dict):
            # Valid JSON but not an object (e.g. [], "x", 123, null) — cannot
            # carry a "resolved" key; skip rather than raise TypeError and
            # abort the whole sweep. Mirrors parse_cls_meta() in state_parts/transcript_rows.py.
            continue
        if "resolved" in cls:
            continue
        if slot.approval_instance(str(cls.get("request_id") or ""), msg):
            # Still open: its turn went on without the answer (``deferred_approvals``).
            continue
        cls["resolved"] = "stale"
        msg["cls"] = json.dumps(cls)
        slot._dirty = True
        sel().log_api_access(
            caller="gateway",
            operation="permission.resolve_stale",
            outcome="allowed",
            source="turn_start_sweep",
            resources=cls.get("request_id", ""),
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
