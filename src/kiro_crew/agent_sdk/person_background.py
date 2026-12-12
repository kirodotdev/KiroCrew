"""A background task's session on its person's own KAS process, for application code.

Hands out ``open_person_background`` (``acp.person_background``) and the
``AcpSessionProvider`` class (``acp.session_provider``) that wraps that session as a
provider; the only importers are ``llm_helpers_parts.background_turns`` and
``llm_helpers_parts.person_background_turns``. Each name is the ACP module's own
object, read from it on every import (:pep:`562`), so a patch on the owner reaches
it and importing this module loads no ACP module.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from kiro_crew.acp.person_background import open_person_background as open_person_background
    from kiro_crew.acp.session_provider import AcpSessionProvider as AcpSessionProvider

_OWNED = {
    "AcpSessionProvider": "kiro_crew.acp.session_provider",
    "open_person_background": "kiro_crew.acp.person_background",
}

__all__ = ["AcpSessionProvider", "open_person_background"]


def __getattr__(name: str) -> Any:
    """Read *name* from the ACP module that owns it."""
    if name not in _OWNED:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(importlib.import_module(_OWNED[name]), name)
