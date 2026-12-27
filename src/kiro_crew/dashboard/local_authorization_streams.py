"""What a change of the local authorization record does to the instance streams.

A write to an instance stream holds ``RETENTION_LOCK`` until the disk answers, and a disk
can stop answering. A revoke must take effect all the same, so a change of the record
(:func:`around_change`) never waits for that lock in its own thread. Whatever it owes the
streams runs on the small pool for work under that lock
(:func:`kiro_crew.executors.crew_stream_executor`), and the change waits for it at most
:data:`WAIT_SECS`:

* before the record is written, the owner's stream needs its open marker. The gateway
  puts it there when it starts, so there is normally nothing to do;
* after it is written, ``grant.revoked`` is announced, and then the stream of each grant
  that ended is removed. With a disk that answers this takes milliseconds, so the event is
  there when the change returns. While a write hangs it stays queued and runs after it.

The record is written before the event in every case. A gateway that dies with work still
queued leaves the owner's open marker, so the owner's next read is a resync, and the
startup sweep removes the ended grants' streams. When a write that hangs keeps the stream's
lock, the marker is written without it (``InstanceLog.mark_open_now``). The limit: a marker
that cannot be written, or whose own write hangs too, or a change made on the event loop,
which waits for no disk. A gateway that dies then, before the event is written, forgets it.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import Future, wait
from contextlib import contextmanager
from typing import TYPE_CHECKING, Final

from kiro_crew.atomic_write import on_event_loop
from kiro_crew.dashboard.crew_api_instance_events import GRANT_REVOKED, OWNER_STREAM, InstanceLog
from kiro_crew.executors import crew_stream_executor

if TYPE_CHECKING:
    from kiro_crew.dashboard.local_authorization import LocalAuthorization

logger = logging.getLogger(__name__)

#: How long a change of the record waits for its work on the streams. A chosen number, not
#: a measured one: long enough for a disk that answers, short for a person who revokes.
WAIT_SECS: Final = 0.5
#: The marker writes that run now, by their log's id, and when each has ended.
_marking: dict[int, threading.Event] = {}
_marking_lock = threading.Lock()


def later(events: InstanceLog, work: Callable[[], None]) -> Future[None] | None:
    """Run *work*, which takes ``RETENTION_LOCK``, on the streams' pool, and wait for it at
    most :data:`WAIT_SECS`; on the event loop, not at all. Never raises.

    It counts as a change in flight until it ends, so a shutdown before that keeps the open
    markers (``InstanceLog.closed_cleanly``), also when it is dropped and never runs."""
    events.change_began()

    def run() -> None:
        try:
            work()
        except Exception as exc:  # noqa: BLE001 - the change itself is written
            logger.warning("Crew API instance stream work failed: %s", type(exc).__name__)
        finally:
            events.change_ended()

    try:
        future = crew_stream_executor().submit(run)
    except RuntimeError:
        logger.warning("Crew API instance stream work dropped: the gateway is stopping")
        return None
    if not on_event_loop():
        wait((future,), timeout=WAIT_SECS)
    return future


def _open_owner_stream(events: InstanceLog) -> None:
    """Have the owner's open marker on disk before the record is written, if it can be."""
    if events.holds_marker(OWNER_STREAM):
        return
    future = later(events, events.prepare)
    # Not started in time: the announcement tries again, so do not leave one queued per change.
    if future is not None and not on_event_loop() and future.cancel():
        events.change_ended()
    if on_event_loop() or events.holds_marker(OWNER_STREAM):
        return
    # A write that hangs holds the lock. Without a marker, a gateway that dies before the
    # event is written would forget it.
    _mark_open_without_the_lock(events)


def _mark_open_without_the_lock(events: InstanceLog) -> None:
    """``InstanceLog.mark_open_now`` for the owner's stream, waited for at most
    :data:`WAIT_SECS`, because this write can hang too. It runs on a thread of its own: the
    pool's can all be waiting for the lock. Changes that come while it runs share it, so a
    disk that hangs keeps one such thread. Never raises."""
    with _marking_lock:
        done = _marking.get(id(events))
        if done is None:
            done = threading.Event()
            thread = threading.Thread(
                target=_mark_open, args=(events, done), name="crew-owner-marker", daemon=True
            )
            events.change_began()
            try:
                thread.start()
            except RuntimeError:
                events.change_ended()
                logger.warning("Crew API owner stream has no open marker: no thread")
                return
            _marking[id(events)] = done
    done.wait(WAIT_SECS)


def _mark_open(events: InstanceLog, done: threading.Event) -> None:
    try:
        events.mark_open_now(OWNER_STREAM)
    except Exception as exc:  # noqa: BLE001 - the change goes on without the marker
        logger.warning("Crew API owner stream has no open marker: %s", type(exc).__name__)
    finally:
        with _marking_lock:
            _marking.pop(id(events), None)
        done.set()
        events.change_ended()


def _remove_streams(store: LocalAuthorization, events: InstanceLog, revoked: list[str]) -> None:
    """Remove the stream of each grant in *revoked* and of each a successful write of the
    record dropped. A file that cannot be removed stays for the startup sweep
    (``InstanceLog.remove_ended``)."""
    for grant_id in dict.fromkeys([*revoked, *store.take_gone()]):
        try:
            events.remove(grant_id)
        except (OSError, ValueError) as exc:
            logger.warning(
                "Crew API instance stream of an ended grant was not removed: %s",
                type(exc).__name__,
            )


@contextmanager
def around_change(
    store: LocalAuthorization, events: InstanceLog, announce: bool
) -> Iterator[list[str]]:
    """Around a change of *store*'s record; ``LocalAuthorization._revocations`` says what the
    caller does with the list this yields. An escaping ``OSError`` may follow a write that
    reached the disk, so the owner's stream is then marked lost, as
    ``InstanceLog.change`` does."""
    revoked: list[str] = []
    lost = False
    events.change_began()
    try:
        if announce:
            _open_owner_stream(events)
        yield revoked
    except OSError:
        lost = announce
        raise
    finally:
        if revoked or lost or store.has_gone():

            def settle() -> None:
                for grant_id in revoked:
                    events.announce(GRANT_REVOKED, None, grant_id=grant_id)
                if lost:
                    events.lost(OWNER_STREAM)
                _remove_streams(store, events, revoked)

            later(events, settle)
        events.change_ended()


__all__ = ["WAIT_SECS", "around_change", "later"]
