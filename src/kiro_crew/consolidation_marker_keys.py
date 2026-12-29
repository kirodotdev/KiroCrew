"""What a transcript's metadata line records about consolidation progress.

The retry metadata keys ``ConversationLog`` stores a billed attempt under, and
:class:`AttemptedSpan`, the identity of the span that attempt covered. A leaf, so the
conversation store (``kiro_crew.history``, ``kiro_crew.history_marker``) reads them
without loading the consolidator: ``kiro_crew.history_consolidation_span`` re-exports
them into the consolidation family, whose import path and patch surface stay
``kiro_crew.history_consolidation``.
"""

from __future__ import annotations

from typing import NamedTuple

_CONSOLIDATION_META_KEYS: frozenset[str] = frozenset(
    {
        "consolidation_attempts",
        "consolidation_retry_at",
        "consolidation_env_failures",
        "consolidation_env_released",
        "consolidation_attempts_generation",
        "consolidation_attempts_offset",
        "consolidation_attempts_count",
        "consolidation_attempts_prompted",
        "consolidation_attempts_sub_offset",
        "consolidation_attempts_sub_bounded",
    }
)


#: The durable sub-message extraction offset and the rotation generation it is
#: tied to. ``consolidation_sub_offset`` records how far into an over-budget
#: first message (see :func:`_slice_head_for_budget`) extraction has reached. It
#: is honoured only while ``consolidation_sub_offset_generation`` equals the live
#: ``rotation_generation``, so a rotation or rewrite re-slices from the start.
#: Separate from :data:`_CONSOLIDATION_META_KEYS`: retry accounting is cleared
#: when a span is marked, but a non-final slice's sub-offset must survive.
_CONSOLIDATION_SUBOFFSET_META_KEYS: frozenset[str] = frozenset(
    {
        "consolidation_sub_offset",
        "consolidation_sub_offset_generation",
    }
)


class AttemptedSpan(NamedTuple):
    """Identity of the transcript span a billed consolidation turn covered.

    ``total`` is how far the TRANSCRIPT reached when the turn was charged;
    ``prompted`` is how far the PROMPT reached, and is the only offset the
    abandon path may write to the marker, since the tail past it was never sent.
    Retry accounting stamps both: ``total`` tells new content from the same, and
    ``prompted`` says whether that comparison means anything (a prefix does not
    change when messages are appended; see
    :meth:`ConversationLog._attempts_describe_current_span`).

    ``sub_offset`` and ``sub_prompted`` extend the identity inside one sliced
    over-budget head (see :func:`_slice_head_for_budget`). A failed slice is
    charged against ``(offset, sub_offset)``, so the cap abandons at most one
    slice, and growth behind the head cannot release it. Both are ``0`` for the
    ordinary message-aligned case.
    """

    total: int
    generation: int
    offset: int
    prompted: int
    sub_offset: int = 0
    sub_prompted: int = 0
