"""Keep a shared chat's name the same on every computer it is open on.

A folder session on the server has one title, and each chat linked to it
(:mod:`.shares`) has its own. :meth:`.incoming.IncomingTurns.pull` hands each
linked chat the title the server lists, and :func:`sync` settles the two: a name
given or generated here since the last look is sent, and one the server got since
is taken. When both changed, the server's stands, so every computer ends on one.

A chat is often linked before it has a name, so a stand-in for "no name yet" is
never sent or taken (:func:`real_title`).
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

from kiro_crew.connected_servers import folder_client, shares
from kiro_crew.connected_servers.client import ServerRefused

logger = logging.getLogger(__name__)

#: The longest title the server keeps: a folder's session, and a chat shared on its
#: own, whose title is the shared record's name (``kirocrew_server.folders``).
MAX_SESSION_TITLE = 120
MAX_SHARED_NAME = 64
_BLANKS_RE = re.compile(r"[\s\x00-\x1f\x7f]+")
#: Refusals that asking again does not change: not yours to rename, gone, or a
#: chat shared on its own by someone else.
_FINAL = (400, 403, 404, 409)


def real_title(title: object) -> str:
    """``title`` on one line, or ``""`` when it only stands in for a missing name."""
    from kiro_crew.dashboard.state import NEW_SESSION_TITLE

    text = _BLANKS_RE.sub(" ", title).strip() if isinstance(title, str) else ""
    return "" if text == NEW_SESSION_TITLE else text


def session_title(title: object) -> str:
    """What a new folder session is titled for a chat named ``title``."""
    return real_title(title)[:MAX_SESSION_TITLE].strip()


async def sync(
    state: Any, slot: Any, link: dict[str, Any], listed: object, reach: tuple[str, str]
) -> None:
    """Settle the chat's name with ``listed``, the title its session has on the server.

    The link remembers both as they were last settled: ``title``, the server's, and
    ``named``, the chat's. A :class:`ServerRefused` worth asking again is raised.
    """
    key, session = str(slot.key), str(link["session"])
    limit = MAX_SHARED_NAME if link.get("own") else MAX_SESSION_TITLE
    theirs, ours = real_title(listed), real_title(slot.display_title)
    sent = ours[:limit].strip()
    if "title" in link:
        theirs_is_newer = theirs != link["title"]
    else:
        # Never settled: a chat opened on what others had said took its name from there.
        theirs_is_newer = shares.mark_of(link, "joined") > 0
    if theirs and theirs != sent and (theirs_is_newer or not ours):
        ours = await _take(state, slot, theirs)
    elif sent and theirs != sent and ours != link.get("named"):
        try:
            if link.get("own"):
                await folder_client.rename_folder(reach[0], reach[1], link["folder"], sent)
            else:
                await folder_client.rename_session(
                    reach[0], reach[1], link["folder"], session, sent
                )
            theirs = sent
        except ServerRefused as exc:
            if exc.status not in _FINAL:
                raise
            logger.info("shared chat %s: its new name stays here: %s", key, exc)
    if (theirs or ours) and (link.get("title"), link.get("named")) != (theirs, ours):
        await asyncio.to_thread(shares.note_title, key, session, theirs, ours)


async def _take(state: Any, slot: Any, title: str) -> str:
    """Name the chat as its session is named; the name it now has."""
    from kiro_crew.dashboard.chat_title import apply_manual_title
    from kiro_crew.security import redact_credentials, redact_exfiltration_urls

    title, _ = redact_exfiltration_urls(title)
    title, _ = redact_credentials(title)
    if title != slot.title:
        await apply_manual_title(
            state, slot, title, route="shared_chat", caller="dashboard", source="dashboard"
        )
    return title


__all__ = ["real_title", "session_title", "sync"]
