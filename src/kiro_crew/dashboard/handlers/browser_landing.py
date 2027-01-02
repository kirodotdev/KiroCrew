"""Document questions for the relay that holds the caller's tab."""

from collections.abc import Awaitable, Callable
from typing import Any

from kiro_crew.browser_harness.frames import Source


def document_questions(
    relay_of: Callable[[], Any],
    helper: Callable[..., Awaitable[Any]],
    listed: Callable[[str], Awaitable[bool]],
) -> tuple[Callable[..., Awaitable[int]], Callable[..., Awaitable[str]]]:
    """``OpContext.landing_inward``'s and ``shown_document``'s question to the relay that
    *relay_of* names. *listed* says whether the operator listed an address."""

    async def bound(target: str) -> str:
        if not target and isinstance(tab := await helper("current_tab"), dict):
            target = str(tab.get("targetId") or tab.get("target_id") or "")
        return target

    async def inward(url: str, target: str, frame: str, loader: str = "") -> int:
        relay = relay_of()
        if relay is None or (not loader and not getattr(relay, "inward_documents", None)):
            return Source.UNKNOWN if loader else Source.OPEN
        target = await bound(target)
        judged = url if loader else ""
        result: int = await relay.came_from_inward(target, frame, loader, listed, judged)
        return result

    async def shown(target: str = "") -> str:
        relay = relay_of()
        if relay is None or not getattr(relay, "inward_documents", None):
            return ""
        return str(await relay.shown_document(await bound(target)))

    return inward, shown
