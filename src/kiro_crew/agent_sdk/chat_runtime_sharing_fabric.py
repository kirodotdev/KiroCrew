"""The Runtime Fabric's chat-sharing check, through the agent-backend boundary.

``chat_sharing_ineligible_reason`` is the object
:mod:`kiro_crew.acp.chat_runtime_sharing_fabric` binds, whatever the switch: the
worker placement asks it with the fabric's own inputs (``member_scope_known``),
which main's reader does not take, so it cannot go through
:mod:`kiro_crew.agent_sdk.chat_runtime_sharing`, whose owner follows the switch.
It is read from the owner on every import (:pep:`562`), so a patch on the owner
reaches it, and the ACP module loads on that first read, not with this one.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from kiro_crew.acp.chat_runtime_sharing_fabric import (
        chat_sharing_ineligible_reason as chat_sharing_ineligible_reason,
    )

#: The name read on each import, and the dotted name of the module it is read from.
_OWNED = {"chat_sharing_ineligible_reason": "kiro_crew.acp.chat_runtime_sharing_fabric"}


def __getattr__(name: str) -> Any:
    """Read *name* from :mod:`kiro_crew.acp.chat_runtime_sharing_fabric`."""
    if name not in _OWNED:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(importlib.import_module(_OWNED[name]), name)


__all__ = ["chat_sharing_ineligible_reason"]
