"""Whether the shared background runtime has stood empty long enough to be retired.

``session_background`` asks here. With the Runtime Fabric off nothing is tracked and the
answer is always ``None``, so its staleness ceilings decide alone.
"""

from __future__ import annotations

from typing import Any

from kiro_crew.edition_locks import runtime_fabric_on


def note_in_use(background: Any) -> None:
    """*background*'s runtime holds a session, or is about to: its empty time starts over."""
    if runtime_fabric_on():
        background._bg_empty_since = None


def empty_reason(background: Any, runtime: Any) -> str | None:
    """The reason to retire *runtime* for being empty (``session_background_fabric``), or ``None``."""
    if not runtime_fabric_on():
        return None
    from kiro_crew.session_background_fabric import empty_long_enough  # noqa: PLC0415 -- on only

    return empty_long_enough(background, runtime)
