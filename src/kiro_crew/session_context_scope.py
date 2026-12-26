"""``session_create(include_memory=..., include_lessons=...)``: one session's context scope.

The caller of ``session_create`` may leave stored memory, lessons or both out of the
session it opens, under the names ``spawn_run`` gives the same two switches
(``mcp_tools/spawn_parts/schemas.py``). The groups left out are kept on the slot
(``slot.context_withheld``) and on its metadata line (:data:`META_KEY`), set once at
birth and never cleared, so every build of that session leaves them out: the session
start, each follow-up message, the turn after a compaction and the first turn after a
restart.

It can only remove. The operator's ``memory.inject_memory`` / ``memory.inject_lessons``
and the agent spec's ``includeCrossSessionContext`` are applied to the same groups by
the builder, so a block is sent only when none of the three removed it.

One difference from ``spawn_run``: a switch that is left out keeps its group, as every
session got it before the switches existed. ``spawn_run`` hands an unset
``include_memory`` to ``agent.subagent_memory``, which is a setting about sub-agent
runs and does not decide what a session in the sidebar is given.
"""

from __future__ import annotations

from typing import Any

from kiro_crew.context_assembly.inclusion import (
    CONTEXT_GROUP_LESSONS,
    CONTEXT_GROUP_MEMORY,
    SWITCHABLE_CONTEXT_GROUPS,
)

#: The slot metadata key that carries the withheld groups, sorted.
META_KEY = "context_withheld"
#: Each switch and the group its ``False`` leaves out.
SWITCHES = (
    ("include_memory", CONTEXT_GROUP_MEMORY),
    ("include_lessons", CONTEXT_GROUP_LESSONS),
)
_WITHHOLDABLE = frozenset(group for _, group in SWITCHES)
NOTHING_WITHHELD: frozenset[str] = frozenset()


class ContextScopeRefused(ValueError):
    """A switch was given a value that is not a boolean; the message names the switch."""


def withheld_from(body: dict[str, Any]) -> frozenset[str]:
    """The groups *body*'s switches leave out; only a literal ``False`` leaves one out.

    An absent switch, ``None`` and ``True`` keep the group. Anything else is refused
    (:class:`ContextScopeRefused`): the string ``"false"`` is truthy, and a caller that
    asked for less must never be given everything without being told.
    """
    withheld = set()
    for name, group in SWITCHES:
        value = body.get(name)
        if value is None:
            continue
        if not isinstance(value, bool):
            raise ContextScopeRefused(f"{name} must be a boolean")
        if value is False:
            withheld.add(group)
    return frozenset(withheld)


def restored(value: object) -> frozenset[str]:
    """The withheld groups a metadata line carries; a malformed value withholds nothing."""
    if not isinstance(value, list) or not all(isinstance(group, str) for group in value):
        return NOTHING_WITHHELD
    return frozenset(value) & _WITHHOLDABLE


def _withheld_of(slot: Any) -> frozenset[str]:
    """*slot*'s withheld groups; a slot without the field, or a stand-in, withholds none."""
    withheld = getattr(slot, "context_withheld", NOTHING_WITHHELD)
    return withheld if isinstance(withheld, frozenset) else NOTHING_WITHHELD


def build_kwargs(slot: Any) -> dict[str, Any]:
    """``{"context_groups": <groups kept>}`` for a slot that withholds one, else ``{}``.

    Empty for every other slot, so its ``build_message`` call is the one it always made.
    """
    withheld = _withheld_of(slot)
    if not withheld:
        return {}
    return {"context_groups": frozenset(SWITCHABLE_CONTEXT_GROUPS) - withheld}


def allocation_kwargs(slot: Any) -> dict[str, Any]:
    """``{"include_memory": False}`` for a slot that withholds memory, else ``{}``.

    Handed to ``get_or_create`` as ``spawn_run(include_memory=false)`` hands it: on the
    claude backend it keeps Claude Code's own auto-memory out of the session too.
    """
    return {"include_memory": False} if withholds_memory(slot) else {}


def withholds_memory(slot: Any) -> bool:
    """Whether *slot*'s creator left stored memory out, so no build of it reads any."""
    return CONTEXT_GROUP_MEMORY in _withheld_of(slot)
