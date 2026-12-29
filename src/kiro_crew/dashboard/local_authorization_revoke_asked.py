"""The revokes the owner asked for that no write of the grant record has stored yet.

The owner's revoke takes effect when it is asked for, not when the disk has answered:
:func:`ask` names the grant here before anything is waited for, a free thread included, and
local authorization refuses a grant named here without its record. Its name goes once the
record says it is revoked (:func:`until_stored`). A revoke that fails, or whose write hangs,
leaves the name: the owner is told it failed and asks again, and the grant stays refused
meanwhile.

Kept in memory only. A gateway that restarts before the revoke is stored lets the grant work
again, because its record still says so.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from kiro_crew.dashboard import local_authorization_streams as streams
from kiro_crew.dashboard import remote_credential_stops
from kiro_crew.dashboard.crew_api_instance_events import OWNER_STREAM, InstanceLog, is_stream_key


class Attempt:
    """One call of the owner's revoke. Two for the same grant can overlap, because the owner
    asks again while a write hangs, so each settles only itself."""

    def over(self) -> None:
        """It was stored, or there was nothing to revoke. Does nothing once it settled."""
        _UNSETTLED.discard(self)

    def failed(self) -> None:
        """It failed: the grant stays refused. It may have been a remote credential whose
        record could not even be read, so it counts as one that stopped, once. Does nothing
        once it settled."""
        if self in _UNSETTLED:
            remote_credential_stops.note()
            _UNSETTLED.discard(self)


#: The ids of those grants, which are random. One step adds or takes out an id, so no lock.
_ASKED: set[str] = set()
#: The calls that have neither been stored nor failed yet. One thread at a time has a call.
_UNSETTLED: set[Attempt] = set()


def ask(grant_id: str) -> Attempt:
    """The owner asks to revoke *grant_id*: it is refused from here on. Reads no file and
    waits for nothing, so the event loop may call it. The caller settles what this returns,
    or hands it to :func:`until_stored`."""
    attempt = Attempt()
    _UNSETTLED.add(attempt)
    _ASKED.add(grant_id)
    return attempt


def asked(grant_id: str) -> bool:
    """Whether the owner's revoke of *grant_id* is not stored yet. Reads no file and waits
    for no lock."""
    return grant_id in _ASKED


def unsettled() -> bool:
    """Whether a revoke still waits for a thread, the record's lock or the disk. Which kind of
    grant it ends may not have been read yet, so any one counts as a remote credential's. Read
    it before ``remote_credential_stops.count``, which is raised before a revoke settles."""
    return bool(_UNSETTLED)


@contextmanager
def until_stored(
    grant_id: str, events: InstanceLog | None, attempt: Attempt | None = None
) -> Iterator[None]:
    """Around the owner's revoke of *grant_id*, everything it waits for included. Settles
    *attempt*, the :func:`ask` that came before this call, or one of its own.

    When the revoke raises, the grant's own stream is marked lost too: nothing is written to
    it while it is refused, and after a restart the grant may work again."""
    if attempt is None:
        attempt = ask(grant_id)
    try:
        yield
    except BaseException:
        attempt.failed()
        if events is not None and grant_id != OWNER_STREAM and is_stream_key(grant_id):
            streams.later(events, lambda: events.lost(grant_id))
        raise
    _ASKED.discard(grant_id)
    attempt.over()


__all__ = ["Attempt", "ask", "asked", "unsettled", "until_stored"]
