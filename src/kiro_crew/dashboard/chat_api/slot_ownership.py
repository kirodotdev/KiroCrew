"""Whether a closing slot still owns its key and whether a session is still live: the
two read-only checks a slot close asks before a key-scoped teardown step."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_handlers import DashboardState, _ChatSlot


def _slot_still_ours(state: DashboardState, name: str, slot: _ChatSlot) -> bool:
    """Return True iff no OTHER slot object has taken over ``name`` in ``_slots``.

    A close pops the slot, then awaits (task cancel, ``save_slot_off_loop``,
    ``sessions.remove``). A concurrent same-key recreate (POST /api/chat, or the
    session_close MCP verb) can mint a REPLACEMENT slot for the same key inside
    that window, and only THAT is what the destructive teardown steps must yield
    to. So the discriminator is "a DIFFERENT object owns the key", not "our object
    owns the key": an absent key is the ORDINARY post-pop state of every close, so
    ``None`` counts as still ours. Reading it the other way would make the guard
    fire on every close and skip the teardown it guards.

    Synchronous and purely read-only: no side effects, and it touches neither the
    loop, the session map, nor history. Callers use it to decide whether the
    KEY-SCOPED steps (``sessions.remove`` on ``dashboard:{name}``, the failure-arm
    ``_slots`` restore) would clobber a live replacement, and skip them if so. The
    archival history write is NOT key-scoped — see
    :func:`_replacement_shares_transcript`.
    """
    current = state._slots.get(name)
    return current is None or current is slot


def _session_still_live(state: DashboardState, session_key: str, context: str) -> bool:
    """Return whether a slot or runtime still owns *session_key*."""
    from kiro_crew.dashboard.session_owners import runtime_owns_session

    return runtime_owns_session(state, session_key, context)
