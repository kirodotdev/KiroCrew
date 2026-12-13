"""The credential pass over text the gateway hands to an app's own code.

An app is never the owner alone, so what an app seam returns to it as text it did not
write itself (a ``gh`` command's output, an agent turn's reply, a pull request it reads
through ``ctx.source``) runs through the active credential policy in full, whatever the
owner's redaction setting. One pass, so every such seam masks the same way;
:func:`redacted_value_for_app` walks a structure with it.
"""

from __future__ import annotations

import asyncio
from typing import Any


def redacted_for_app(text: str) -> str:
    """*text*, on its way to an app's own code, with credentials masked. Blocking.

    The whole text runs through the active credential policy
    (``platform.redact_via_context``: exfiltration URLs and credentials, a loaded
    companion's patterns too) under ``always_scan``, so no owner view or output seam
    stands the pass down. A host that cannot compose its policy raises, so the caller
    fails rather than hand the text over unredacted.
    """
    if not text:
        return text
    from kiro_crew.platform import redact_via_context
    from kiro_crew.security.redaction_switch import always_scan

    # An app is never the owner alone, so no owner view may stand the pass down.
    with always_scan():
        return redact_via_context(text)


async def redacted_for_app_off_loop(text: str) -> str:
    """:func:`redacted_for_app` in a worker thread, for text of unbounded length.

    A reply can be long and the pass reads all of it, so a caller on the event loop
    awaits this rather than scanning there.
    """
    return await asyncio.to_thread(redacted_for_app, text)


def redacted_value_for_app(value: Any) -> Any:
    """*value*, a JSON-shaped structure, with every string through :func:`redacted_for_app`.

    Dicts, lists and tuples are rebuilt with each member walked, so the caller gets a new
    structure and changing it changes nothing the gateway holds (a shared cache entry, for
    one). Keys are kept as written: the gateway's own code writes them, the same rule
    ``source_providers.sanitize._redact_provider_data`` follows. Other scalars pass
    through. Blocking, and raises as :func:`redacted_for_app` does, so a caller hands over
    nothing when the pass cannot run.
    """
    if isinstance(value, str):
        return redacted_for_app(value)
    if isinstance(value, dict):
        return {key: redacted_value_for_app(item) for key, item in value.items()}
    if isinstance(value, list):
        return [redacted_value_for_app(item) for item in value]
    if isinstance(value, tuple):
        return tuple(redacted_value_for_app(item) for item in value)
    return value


async def redacted_value_for_app_off_loop(value: Any) -> Any:
    """:func:`redacted_value_for_app` in a worker thread, for a structure of any size.

    A pull request with its comments can be megabytes of text, so a caller on the event
    loop awaits this rather than walking it there.
    """
    return await asyncio.to_thread(redacted_value_for_app, value)
