"""The ``chat_runtime_sharing`` feature preview, through the agent-backend boundary.

The readers are in :mod:`kiro_crew.acp.chat_runtime_sharing`. Application code (the
dashboard's live-config applier, the inventory gauges, the gateway's tree-root
wiring, a task run's session placement, the scratch resume's tree check) reaches
them here, so the boundary gate sees one surface and there is no second spelling of
the preview id, the edition lock or the engine floor. The ACP module is imported on
first call, so importing this one costs nothing.

The names in ``_OWNED`` are read from their owner on every import (:pep:`562`), so
a patch on the owner reaches them too. With the runtime fabric on, the owner of a
name the fabric module defines is :mod:`kiro_crew.acp.chat_runtime_sharing_fabric`.
``__all__`` is read the same way: main's four names with the fabric off, and those
plus the names above with it on, so ``import *`` gets only names that resolve.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any, Callable

from kiro_crew.edition_locks import runtime_fabric_on

if TYPE_CHECKING:
    from kiro_crew.acp.chat_runtime_sharing import (  # noqa: F401 - served by __getattr__
        KAS_PER_SESSION_FIELDS as KAS_PER_SESSION_FIELDS,
    )
    from kiro_crew.acp.chat_runtime_sharing import (  # noqa: F401 - served by __getattr__
        SHARING_ON_BY_DEFAULT as SHARING_ON_BY_DEFAULT,
    )
    from kiro_crew.acp.chat_runtime_sharing import (  # noqa: F401 - served by __getattr__
        chat_runtime_sharing_harness_enabled as chat_runtime_sharing_harness_enabled,
    )
    from kiro_crew.acp.chat_runtime_sharing import (  # noqa: F401 - served by __getattr__
        chat_sharing_ineligible_reason as chat_sharing_ineligible_reason,
    )
    from kiro_crew.acp.chat_runtime_sharing import (  # noqa: F401 - served by __getattr__
        last_kas_ready as last_kas_ready,
    )
    from kiro_crew.acp.chat_runtime_sharing import (  # noqa: F401 - served by __getattr__
        share_principal_of as share_principal_of,
    )
    from kiro_crew.acp.chat_runtime_sharing_fabric import (  # noqa: F401 - served by __getattr__
        SHAREABLE_ORIGINS_POOLED as SHAREABLE_ORIGINS_POOLED,
    )

#: Each name read on each import, and the dotted name of the module it is read from.
_OWNED = dict.fromkeys(
    (
        "SHARING_ON_BY_DEFAULT",
        "chat_runtime_sharing_harness_enabled",
        "last_kas_ready",
        "chat_sharing_ineligible_reason",
        "KAS_PER_SESSION_FIELDS",
        "share_principal_of",
        "SHAREABLE_ORIGINS_POOLED",
    ),
    "kiro_crew.acp.chat_runtime_sharing",
)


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


#: ``__all__`` with the runtime fabric off: main's names.
_MAIN_ALL = (
    "chat_runtime_sharing_enabled",
    "engine_shares_chats",
    "set_share_tree_placement_reader",
    "share_tree_placement_of",
)

#: What ``__all__`` adds with the runtime fabric on.
_FABRIC_ALL = ("set_share_principal_reader", *_OWNED)


def __getattr__(name: str) -> Any:
    """Read *name* from the ACP module that owns it (the fabric's own, with it on), and
    ``__all__`` for the switch as it is now."""
    if name == "__all__":
        return [*_MAIN_ALL, *(_FABRIC_ALL if runtime_fabric_on() else ())]
    if name not in _OWNED:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    owner = importlib.import_module(_OWNED[name])
    if runtime_fabric_on():
        from kiro_crew.acp import chat_runtime_sharing_fabric as fabric  # noqa: PLC0415

        owner = fabric if hasattr(fabric, name) else owner
    if not hasattr(owner, name):  # a fabric-only name, off: main's module has no such name
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(owner, name)
