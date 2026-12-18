"""Bare resource-holder doubles shared by the holder tests.

``_bare_holder`` builds a :class:`ResourceHolder` for :data:`SESSION` whose store path
is never read, and ``_GapListener`` records the gaps a holder reports and accepts every
pause and refusal. ``test_mcp_resource_subscription_holder.py`` and
``test_mcp_resource_subscription_holder_hang_up.py`` share them.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from kiro_crew.mcp_gateway.resource_holder import HolderSpec, ResourceHolder

SESSION = "dashboard:held-session"
URI = "crux://reviews/CR-1"


class _GapListener:
    def __init__(self) -> None:
        self.gaps: list[list[str]] = []

    def on_update(self, uri: str) -> None:
        del uri

    def on_gap(self, uris: list[str]) -> None:
        self.gaps.append(uris)

    async def on_paused(self, reason: str, uris: list[str]) -> bool:
        del reason, uris
        return True

    async def on_refused(self, uri: str, reason: str) -> bool:
        del uri, reason
        return True


def _bare_holder(listener: Any, **kwargs: Any) -> ResourceHolder:
    spec = HolderSpec(session_key=SESSION, channel_id="", server="fake", register={}, initialize={})
    return ResourceHolder(spec, lambda: Path("unused"), listener, **kwargs)
