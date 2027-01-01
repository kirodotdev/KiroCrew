"""Remove a saved workflow only while it still reads as a caller saw it.

A change card's Undo of ``workflow.save`` tombstones the workflow the card saved, but
only while the library still holds that card's revision: a revision saved since is
somebody's newer work, and removing it would take that away too. The check and the
tombstone share the service's definition lock (re-entrant), so no save lands between
them.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Optional

if TYPE_CHECKING:
    from kiro_crew.workflows.service import WorkflowService


def remove_if_unchanged(
    service: "WorkflowService",
    workflow_ref: str,
    *,
    expected_id: Optional[str],
    still: Callable[[dict[str, Any]], bool],
) -> dict[str, Any]:
    """``remove_definition`` while ``still(definition)``; ``{"changed": True}`` otherwise.

    A ref that reaches no live workflow is answered by ``remove_definition`` itself.
    """
    with service._definition_lock:
        current = service._definition_library.get(workflow_ref)
        if current is not None and not still(current):
            return {"ok": False, "changed": True}
        return service.remove_definition(workflow_ref, expected_id=expected_id)
