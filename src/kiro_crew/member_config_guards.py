"""The refusals :func:`kiro_crew.memory_stores.persist_member_config` applies to a Bot update.

Each is judged on the record on disk under the cross-process config lock. The
``check_*`` functions run the same refusal without writing, for a caller with side
effects before the write. :mod:`kiro_crew.memory_stores` re-exports every name
here, and callers import them from there.
"""

from __future__ import annotations

from collections.abc import Callable


class MemberApprovalConflict(Exception):
    """The stored ``approval_mode`` is not the one the writer read."""

    def __init__(self, current: str) -> None:
        super().__init__("the permission changed since it was read")
        self.current = current


def _refuse_moved_approval_mode(current: object, expected_approval_mode: str) -> None:
    """Raise :class:`MemberApprovalConflict` when the stored record's mode is not the expected one."""
    from kiro_crew.config.sections import coerce_member_approval_mode

    stored_mode = coerce_member_approval_mode(
        current.get("approval_mode") if isinstance(current, dict) else None
    )
    if stored_mode != expected_approval_mode:
        raise MemberApprovalConflict(stored_mode)


def check_member_approval_mode(member: str, expected_approval_mode: str | None) -> None:
    """Run :func:`persist_member_config`'s permission compare-and-set without writing.

    Reads the record on disk under the cross-process config lock and raises
    :class:`MemberApprovalConflict` exactly when that write would, so a caller
    with side effects before the write (a chat reload) can refuse first. The
    write itself still checks again and stays authoritative. A missing record
    is left to the write, which refuses it with its own error. Blocks on the
    file lock: call it from a worker thread.
    """
    if expected_approval_mode is None:
        return
    from kiro_crew.config.loader import update_config_locked

    def check(data: dict) -> None:
        agents = data.get("agents")
        current = agents.get(member) if isinstance(agents, dict) else None
        if isinstance(current, dict):
            _refuse_moved_approval_mode(current, expected_approval_mode)
        return None

    update_config_locked(mutate=check)


class MemberFieldConflict(Exception):
    """A stored field is not the value the writer expected to find (compare-and-set)."""

    def __init__(self, field: str) -> None:
        super().__init__(f"the Bot's {field} changed since it was read")
        self.field = field


class MemberStartersMasked(Exception):
    """The stored starters hold one the writer's caller could not see, so its list would delete it."""


def check_member_starters(
    member: str, refuse_stored_starters: Callable[[object], bool] | None
) -> None:
    """Run :func:`persist_member_config`'s starters refusal without writing.

    The starters twin of :func:`check_member_approval_mode`, for the same caller
    with side effects before the write; the write still checks again. Blocks on
    the file lock: call it from a worker thread.
    """
    if refuse_stored_starters is None:
        return
    from kiro_crew.config.loader import update_config_locked

    def check(data: dict) -> None:
        agents = data.get("agents")
        current = agents.get(member) if isinstance(agents, dict) else None
        if isinstance(current, dict) and refuse_stored_starters(current.get("starters")):
            raise MemberStartersMasked()
        return None

    update_config_locked(mutate=check)
