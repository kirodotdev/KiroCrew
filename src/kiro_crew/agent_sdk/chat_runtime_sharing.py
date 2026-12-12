"""Chat runtime sharing (it follows ``runtime_fabric``), through the agent-backend boundary.

The readers are in :mod:`kiro_crew.acp.chat_runtime_sharing`. Application code (the
dashboard's live-config applier, the inventory gauges, the gateway's principal and
tree-root wiring, a task run's session placement, the scratch resume's tree check)
reaches them here, so the boundary gate sees one surface and there is no second
spelling of the preview id, the edition lock or the engine floor. The ACP module is
imported on first call, so importing this one costs nothing. The names in ``_OWNED``
(the harness rule, its default set, the last KAS start's answer, the placement's
refusal and share principal, and the key's per-session fields, which the limit
switches and the lean worker claim read) are the ACP module's own objects, read from
it on every import (:pep:`562`), so a patch on the owner reaches them too.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:
    from kiro_crew.acp.chat_runtime_sharing import KAS_PER_SESSION_FIELDS as KAS_PER_SESSION_FIELDS
    from kiro_crew.acp.chat_runtime_sharing import (
        SHAREABLE_ORIGINS_POOLED as SHAREABLE_ORIGINS_POOLED,
    )
    from kiro_crew.acp.chat_runtime_sharing import SHARING_ON_BY_DEFAULT as SHARING_ON_BY_DEFAULT
    from kiro_crew.acp.chat_runtime_sharing import (
        chat_runtime_sharing_harness_enabled as chat_runtime_sharing_harness_enabled,
    )
    from kiro_crew.acp.chat_runtime_sharing import (
        chat_sharing_ineligible_reason as chat_sharing_ineligible_reason,
    )
    from kiro_crew.acp.chat_runtime_sharing import last_kas_ready as last_kas_ready
    from kiro_crew.acp.chat_runtime_sharing import share_principal_of as share_principal_of

_OWNED = {
    "SHARING_ON_BY_DEFAULT": "kiro_crew.acp.chat_runtime_sharing",
    "chat_runtime_sharing_harness_enabled": "kiro_crew.acp.chat_runtime_sharing",
    "last_kas_ready": "kiro_crew.acp.chat_runtime_sharing",
    "chat_sharing_ineligible_reason": "kiro_crew.acp.chat_runtime_sharing",
    "KAS_PER_SESSION_FIELDS": "kiro_crew.acp.chat_runtime_sharing",
    "share_principal_of": "kiro_crew.acp.chat_runtime_sharing",
    "SHAREABLE_ORIGINS_POOLED": "kiro_crew.acp.chat_runtime_sharing",
}


def chat_runtime_sharing_enabled(cfg: Any) -> bool:
    """Whether the preview is on in *cfg*; an LTS build reads it as off."""
    from kiro_crew.acp.chat_runtime_sharing import chat_runtime_sharing_enabled as enabled

    return enabled(cfg)


def engine_shares_chats(version: str | None) -> bool:
    """Whether a KAS engine at *version* may host several sessions on one process."""
    from kiro_crew.acp.chat_runtime_sharing import engine_shares_chats as shares

    return shares(version)


def set_share_principal_reader(reader: Callable[[str], Any] | None) -> None:
    """Install the gateway's session-key -> creator-principal reader (``None`` removes it)."""
    from kiro_crew.acp.chat_runtime_sharing import set_share_principal_reader as install

    install(reader)


def set_share_tree_placement_reader(reader: Callable[[str], tuple[str, bool]] | None) -> None:
    """Install the gateway's session-key -> (root, verified) reader (``None`` removes it)."""
    from kiro_crew.acp.chat_runtime_sharing import set_share_tree_placement_reader as install

    install(reader)


def share_tree_placement_of(session_key: str) -> tuple[str, bool]:
    """``(root, verified)`` for *session_key*'s session tree."""
    from kiro_crew.acp.chat_runtime_sharing import share_tree_placement_of as placement_of

    return placement_of(session_key)


def __getattr__(name: str) -> Any:
    """Read *name* from the ACP module that owns it."""
    if name not in _OWNED:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(importlib.import_module(_OWNED[name]), name)


__all__ = [
    "chat_runtime_sharing_enabled",
    "engine_shares_chats",
    "set_share_principal_reader",
    "set_share_tree_placement_reader",
    "share_tree_placement_of",
    "SHARING_ON_BY_DEFAULT",
    "chat_runtime_sharing_harness_enabled",
    "last_kas_ready",
    "chat_sharing_ineligible_reason",
    "KAS_PER_SESSION_FIELDS",
    "share_principal_of",
    "SHAREABLE_ORIGINS_POOLED",
]
