"""The credential pass over text the gateway hands to an app's own code.

An app is never the owner alone, so what an app seam returns to it as text it did not
write itself (a ``gh`` command's output, an agent turn's reply) runs through the active
credential policy in full, whatever the owner's redaction setting. One function, so
every such seam masks the same way.
"""

from __future__ import annotations

import asyncio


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
