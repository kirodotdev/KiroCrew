"""The background-task records by the chat they are bound to, with the Runtime Fabric on.

A look over a conductor's board asks for each worker's running jobs, one chat at a time.
Here every record is kept under its chat's folded key, so one answer reads that chat's own
records and nobody else's.

A record moves only where its key is set (``BackgroundTaskStore.bind``) and leaves only where
the store drops it (``_drop``). Whether a job runs is read from the record at the moment of
the question, never counted here, so a job's start, end or loss leaves nothing to correct.

The patrol asks on a thread of its own while the loop binds: a chat's records are a tuple
that is replaced, never changed, so a reader has the one before or the one after. There are
as many entries as the store has bound records (``MAX_SESSIONS``).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from kiro_crew.agent_sdk.background_tasks import BACKEND_KAS
from kiro_crew.session_ledger_layout import ledger_key

if TYPE_CHECKING:
    from kiro_crew.agent_sdk.background_tasks import _Session

ByChat = dict[str, tuple["_Session", ...]]


def move(by_chat: ByChat, sess: _Session, session_key: str) -> None:
    """Keep *sess* under *session_key*'s chat and no other; under none when it names none.

    Called before the record's own key changes: that one says where it is kept now.
    """
    was, now = ledger_key(sess.session_key), ledger_key(session_key)
    if was == now:
        # A turn, and a read of the chat's job list, binds the chat again. Taken out and put
        # back, the record would be missing for a moment, and the patrol's thread would see a
        # worker that waits for its job as a stalled one.
        return
    if was:
        rest = tuple(s for s in by_chat.get(was, ()) if s is not sess)
        if rest:
            by_chat[was] = rest
        else:
            by_chat.pop(was, None)
    if now:
        by_chat[now] = (*by_chat.get(now, ()), sess)


def running(by_chat: ByChat, chat: str) -> int:
    """Running KAS jobs of the folded key *chat*."""
    return sum(1 for s in by_chat.get(chat, ()) for t in s.running() if t.backend == BACKEND_KAS)
