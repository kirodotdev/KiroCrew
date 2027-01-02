"""The Runtime Fabric's chat-sharing names, through the agent-backend boundary.

Read only with the fabric on. Each name is read from its owner on every import
(:pep:`562`), so a patch on the owner reaches it, and the ACP module loads on that first
read, not with this one. What main's preview has too stays in
:mod:`kiro_crew.agent_sdk.chat_runtime_sharing`.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from kiro_crew.acp.chat_runtime_sharing import (
        chat_runtime_sharing_harness_enabled as chat_runtime_sharing_harness_enabled,
    )
    from kiro_crew.acp.chat_runtime_sharing_fabric import (
        KAS_PER_SESSION_FIELDS as KAS_PER_SESSION_FIELDS,
    )
    from kiro_crew.acp.chat_runtime_sharing_fabric import SHAREABLE_ORIGINS as SHAREABLE_ORIGINS
    from kiro_crew.acp.chat_runtime_sharing_fabric import (
        SHARING_ON_BY_DEFAULT as SHARING_ON_BY_DEFAULT,
    )
    from kiro_crew.acp.chat_runtime_sharing_fabric import (
        chat_sharing_ineligible_reason as chat_sharing_ineligible_reason,
    )
    from kiro_crew.acp.chat_runtime_sharing_fabric import last_kas_ready as last_kas_ready
    from kiro_crew.acp.kas_deferral_share_fabric import same_but_the_list as same_but_the_list

_FABRIC = "kiro_crew.acp.chat_runtime_sharing_fabric"
#: Each name read on each import, and the dotted name of the module it is read from.
_OWNED = {
    "KAS_PER_SESSION_FIELDS": _FABRIC,
    "SHAREABLE_ORIGINS": _FABRIC,
    "SHARING_ON_BY_DEFAULT": _FABRIC,
    "chat_runtime_sharing_harness_enabled": "kiro_crew.acp.chat_runtime_sharing",
    "chat_sharing_ineligible_reason": _FABRIC,
    "last_kas_ready": _FABRIC,
    "same_but_the_list": "kiro_crew.acp.kas_deferral_share_fabric",
}


def __getattr__(name: str) -> Any:
    """Read *name* from the module that owns it."""
    if name not in _OWNED:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(importlib.import_module(_OWNED[name]), name)


def engine_starts_in_line() -> int:
    """How many engine processes wait their turn in the gateway's spawn admission."""
    from kiro_crew.acp.runtime_start import _cold_start_counts

    return _cold_start_counts()[1]


__all__ = [
    "KAS_PER_SESSION_FIELDS",
    "SHAREABLE_ORIGINS",
    "SHARING_ON_BY_DEFAULT",
    "chat_runtime_sharing_harness_enabled",
    "chat_sharing_ineligible_reason",
    "engine_starts_in_line",
    "last_kas_ready",
    "same_but_the_list",
]
