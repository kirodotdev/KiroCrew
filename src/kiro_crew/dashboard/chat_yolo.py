"""Per-chat YOLO, and the YOLO scope that Settings > Security picks.

YOLO lives at the bottom of Settings > Security, off by default. Turning it on
asks where it applies:

* **Whole gateway** (``SCOPE_GATEWAY``): the process-wide grant
  (``safety_override``), as before. The chat picker is locked while it is on.
* **Per chat** (``SCOPE_CHAT``): nothing is armed yet. YOLO becomes a fourth item
  in each local chat's picker, and picking it there arms a grant for that chat's
  session only (:func:`arm`). Each chat's grant has its own timer, read from the
  same ``agent.yolo_duration`` and capped by the same policy
  (``yolo_max_seconds``, ``until_shutdown`` governance) as the gateway grant.

A per-chat grant reaches the chat's own turns, its sub-agents' calls and its
background turns (a loop, a nudge, a sub-agent completion, a cron delivery): every
turn that follows the chat's mode (``deny_override.turn_follows_chat_mode``), in any
person's chat (``deny_override.slot_takes_chat_mode``: a conductor's, a worker's, a
Bot's and one mirrored to Slack included). It never reaches a cron's own session or an
app's or channel-bound slot, and a turn a messaging channel opened or steered keeps
asking.

It also answers the chats that chat had its agent create, and theirs
(``yolo_lineage``). Nothing is copied and nothing about the link is saved: a created
chat with no grant of its own reads its creator's live one on every check, so an
end, an expiry or a policy deny reaches it at once, and a restart drops the link.

The state (per-chat available, and each live grant with its wall-clock expiry)
is kept across every exit the user did not choose in the signed
``kept_grants.CHAT_YOLO_RECORD``; a stop the user chose clears it, as it clears
the gateway grant. The ``approval_modes`` policy masks every grant on read
while a ceiling resolves, and a resolved deny of ``yolo`` ends all of them, so a
later lift brings none back.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Callable, Iterator

from kiro_crew import kept_grants, platform_compat
from kiro_crew.safety_override import add_policy_deny_listener

logger = logging.getLogger(__name__)

SCOPE_OFF = "off"
SCOPE_GATEWAY = "gateway"
SCOPE_CHAT = "chat"
SCOPES = (SCOPE_OFF, SCOPE_GATEWAY, SCOPE_CHAT)

_RECORD_KIND = "chat_yolo"
#: A session key longer than this is not one Crew mints; a record row past it is dropped.
_MAX_KEY_LEN = 512
#: Most per-chat grants a record may carry. Far above any real dashboard.
_MAX_GRANTS = 1000


@dataclass(frozen=True)
class ChatGrant:
    """One chat's YOLO. *expires_at* is a wall-clock time, 0 for until shutdown.

    The wall-clock times are what the kept record carries. While the process
    runs, time is read from the deadline clock instead (:func:`_now_for`), as
    the gateway grant reads it: *mono_at* is ``platform_compat.deadline_now()``
    at *activated_at*, so a wall clock moved back never extends a grant and a
    host suspend still counts toward it.
    """

    session: str
    slot: str
    activated_at: float
    expires_at: float
    mono_at: float = 0.0
    #: The generation of the chat pick that armed it (``mode_scope.begin_pick``);
    #: 0 for a grant a boot restored. Not kept in the record.
    pick: int = 0

    @property
    def permanent(self) -> bool:
        return self.expires_at <= 0


class _Store:
    def __init__(self) -> None:
        # Re-entrant: the change callback pushes the slot list, which reads back here.
        self.lock = threading.RLock()
        self.available = False
        self.grants: dict[str, ChatGrant] = {}
        #: False until this boot read the previous record: no write before.
        self.armed = False
        #: Bumped on every change.
        self.gen = 0
        #: Per session, bumped by every end of it: an arm that audited before an
        #: end of its chat commits nothing (:func:`arm`), and a boot restore keeps
        #: out a chat whose YOLO ended since this process started (:func:`restore_at_boot`).
        self.ends: dict[str, int] = {}
        #: Bumped by every Settings off and every end of all chats: a boot restore
        #: after one puts nothing back (:func:`restore_at_boot`).
        self.offs = 0
        self.on_change: Callable[[], None] | None = None
        #: Whether a chat's own Trust also writes its stored ``"auto"`` (the dashboard's
        #: read, :func:`set_trust_reader`); with none installed, no Trust is counted.
        self.trust_of: Callable[[str], bool] | None = None
        #: Whether the last record write kept what memory holds.
        self.saved = True
        #: :attr:`gen` as the last write that kept memory read it: a change since
        #: (:attr:`gen` moved on) is not on disk yet. -1 until the first such write
        #: after the boot armed the store, so no generation reads as saved before it.
        self.saved_gen = -1
        #: Serialises the record writes, which run outside :attr:`lock` so a slow
        #: disk never holds the lock the tool gate and the watch take on the loop.
        self.write_lock = threading.Lock()
        #: The thread holding :attr:`write_lock` (:func:`_writing`), or ``None``.
        self.write_owner: int | None = None
        #: Sessions whose grant ended since the stored session policies were last
        #: re-derived: their stored ``"auto"`` is stale (:func:`ended_unsynced`).
        self.unsynced: set[str] = set()
        #: The session that created a chat, while that chat may take its creator's
        #: grant (:func:`set_creator_reader`); with none installed, no chat does.
        self.creator_of: Callable[[str], str | None] | None = None
        #: ``{created session: the session whose grant answered it}``. Its stored
        #: ``"auto"`` holds only while one still does (:func:`refuses_auto`).
        self.borrowed: dict[str, str] = {}
        #: The policy verdict :func:`sweep` last saw.
        self.permits_seen = True


_store = _Store()


class Saved:
    """Whether one request's own record writes kept its change (``saved=``).

    The caller that answers the request passes one and reads :attr:`ok` for the
    not-saved notice, so the notice names this request's writes, not whichever
    change wrote last (:func:`last_write_saved`). A request that wrote nothing
    stays ``ok``.
    """

    __slots__ = ("ok",)

    def __init__(self) -> None:
        self.ok = True


def _note(saved: Saved | None, ok: bool) -> None:
    if saved is not None and not ok:
        saved.ok = False


@contextmanager
def _writing() -> Iterator[None]:
    """Hold :attr:`_Store.write_lock`; on the thread that already holds it, go on.

    The restore holds the lock from its read until it armed the store, and a change
    the restore's own thread makes meanwhile (a callback it runs) must not wait on
    itself: it lands inside the restore, which its fences already account for.
    """
    store, me = _store, threading.get_ident()
    if store.write_owner == me:
        yield
        return
    with store.write_lock:
        store.write_owner = me
        try:
            yield
        finally:
            store.write_owner = None


_AUDIT_CALLER = "dashboard:chat_yolo"


def _audit(
    operation: str,
    outcome: str,
    resources: str,
    *,
    critical: bool = False,
    caller: str = _AUDIT_CALLER,
) -> None:
    from kiro_crew.safety_override import sel

    try:
        sel().log_api_access(
            caller=caller,
            operation=operation,
            outcome=outcome,
            resources=resources,
            critical=critical,
        )
    except Exception:
        if critical:
            raise
        logger.warning("SEL audit failed for %s", operation, exc_info=True)


def _policy_permits() -> bool:
    from kiro_crew.safety_override import yolo_policy_permits

    return yolo_policy_permits()


def _gateway_live() -> bool:
    from kiro_crew.safety_override import safety_override

    try:
        return safety_override().is_active() is True
    except Exception:
        return False


def scope() -> str:
    """Where YOLO applies now: the gateway, per chat, or off.

    A live gateway grant (declared or picked) is ``SCOPE_GATEWAY`` whatever else
    holds; otherwise per-chat availability is ``SCOPE_CHAT``. A policy deny of
    ``yolo`` reads as ``SCOPE_OFF``.
    """
    if _gateway_live():
        return SCOPE_GATEWAY
    if _store.available and _policy_permits():
        return SCOPE_CHAT
    return SCOPE_OFF


#: The code a YOLO pick gets while YOLO is off in Settings (:func:`pick_refused_off`).
YOLO_OFF_CODE = "yolo_off"
#: A chat app's reply to ``/yolo on`` (Slack's ``!yolo on`` too) while YOLO is off in Settings.
YOLO_OFF_REPLY = "🔒 YOLO is off. Turn it on in the dashboard: Settings > Security."


def pick_refused_off(current: str | None = None) -> bool:
    """Whether a dashboard or chat app YOLO pick is refused: YOLO is off in Settings.

    YOLO turns on only from Settings > Security, after its typed confirm. A pick
    on the dashboard or in a chat app while the scope is Off (a stale picker in a
    second tab, an approval card's YOLO, a chat app's ``/yolo on``) must not arm the
    gateway grant. A policy deny of ``yolo`` also reads as Off; it keeps its own
    refusal. *current* is a :func:`scope` the caller already read, so one
    decision covers both the refusal and the route the pick takes.
    """
    return (scope() if current is None else current) == SCOPE_OFF and _policy_permits()


def settings_served() -> bool:
    """Whether this gateway serves Settings > Security, where YOLO turns on.

    The dashboard's boot installs the change callback (``set_change_callback``);
    a ``--slack-only`` gateway has no Settings and never does, so there a chat app's
    ``/yolo on`` and Slack's ``!yolo on`` still arm the gateway grant.
    """
    return _store.on_change is not None


def audit_off_refusal(
    caller: str, operation: str, resource: str, *, source: str = "dashboard"
) -> None:
    """Record a YOLO pick refused because YOLO is off in Settings. Never raises.

    Best effort, as every refusal audit is: a failed write must not turn the
    refusal into a grant. Does file I/O: call it off the event loop.
    """
    _audit_refusal(caller, operation, resource, source, "denied", YOLO_OFF_CODE)


def off_reply() -> str:
    """:data:`YOLO_OFF_REPLY` while only Settings can turn YOLO on here, else "".

    What a renewal with nothing to renew answers, as ``on`` would be refused too.
    """
    return YOLO_OFF_REPLY if settings_served() and pick_refused_off() else ""


def chat_app_refusal(caller: str, source: str, resource: str = "yolo_on") -> str:
    """The reply to a chat app's ``/yolo on`` that YOLO off in Settings refuses, else "".

    What Telegram, Teams and Webex pass to ``messaging.commands.run_yolo_command``, which
    also asks it about a renewal (*resource* ``yolo_renew``) that found no grant. The
    refusal is on record. Does file I/O: call it off the event loop.
    """
    reply = off_reply()
    if reply:
        audit_off_refusal(caller, f"{source}.yolo_mode", resource, source=source)
    return reply


def audit_policy_refusal(
    caller: str, operation: str, resource: str, *, source: str = "dashboard"
) -> None:
    """Record a YOLO pick refused because the policy masks ``yolo``. Never raises.

    The row a refused ``activate`` leads to, for the paths that do not call it
    while the scope reads Off. Does file I/O: call it off the event loop.
    """
    _audit_refusal(
        caller,
        operation,
        resource,
        source,
        "approval_mode_denied_by_policy",
        "mode_disabled_by_policy",
    )


def _audit_refusal(
    caller: str, operation: str, resource: str, source: str, outcome: str, error: str
) -> None:
    from kiro_crew.safety_override import sel

    try:
        sel().log_api_access(
            caller=caller,
            operation=operation,
            outcome=outcome,
            source=source,
            resources=resource,
            error=error,
        )
    except Exception:
        logger.warning("SEL audit failed for a refused YOLO pick (%s)", operation, exc_info=True)


def per_chat_available() -> bool:
    """Whether per-chat YOLO is turned on in Settings (the picker offers it)."""
    return _store.available and _policy_permits() and not _gateway_live()


def per_chat_selected() -> bool:
    """Whether Settings put YOLO per chat and no gateway grant holds, policy aside.

    The selection a policy deny masks: an explicit ``off`` routes by it, so it
    can still end a grant the mask is hiding.
    """
    from kiro_crew.safety_override import safety_override

    try:
        gateway_held = safety_override().has_grant() is True
    except Exception:
        gateway_held = False
    return _store.available and not gateway_held


def _changed(*, off_thread: bool = False) -> None:
    """Note a change, with the lock held. The caller runs :func:`_flush` once it lets go.

    *off_thread*: an expiry seen on a read (the tool gate, on the loop) or a change
    made on the loop; the rewrite runs on a worker so the caller does no file I/O. A
    crash before it lands restores a grant whose expiry the next boot drops anyway.
    """
    _store.gen += 1
    if off_thread:
        threading.Thread(target=_flush, name="chat-yolo-record", daemon=True).start()
    _notify()


def _notify() -> None:
    for callback in (_store.on_change, *_listeners):
        if callback is not None:
            try:
                callback()
            except Exception:
                logger.debug("per-chat YOLO change callback failed", exc_info=True)


def _deadline(grant: ChatGrant) -> float:
    """When *grant* ends now: its own expiry, held to the policy's cap (0: never).

    Read on every check, so a ``yolo_max_seconds`` tightened after the arm ends
    a grant that already ran past it.
    """
    from kiro_crew.safety_override import yolo_ttl_cap

    cap = yolo_ttl_cap()
    if not cap:
        return grant.expires_at
    limit = grant.activated_at + cap
    return limit if grant.permanent else min(grant.expires_at, limit)


def _now_for(grant: ChatGrant) -> float:
    """The wall-clock time now, as *grant*'s deadline clock counts it."""
    return grant.activated_at + (platform_compat.deadline_now() - grant.mono_at)


def _live_grant(session: str) -> ChatGrant | None:
    """The live grant for *session*, expiring a lapsed one. Call with the lock held."""
    grant = _store.grants.get(session)
    if grant is None:
        return None
    deadline = _deadline(grant)
    if deadline <= 0 or _now_for(grant) < deadline:
        return grant
    del _store.grants[session]
    _ended(session)
    _changed(off_thread=True)
    threading.Thread(
        target=_audit,
        args=("mode_change:yolo", "expired", f"{grant.slot}, scope:chat"),
        daemon=True,
    ).start()
    return None


def _ended(session: str) -> None:
    """*session*'s grant is gone: its stored ``"auto"``, and its borrowers', are stale. Lock held."""
    _store.unsynced.add(session)
    for borrower, source in list(_store.borrowed.items()):
        if source == session or borrower == session:
            del _store.borrowed[borrower]
            _store.unsynced.add(borrower)


def linked() -> None:
    """A chat was linked to its creator: re-derive the stored policy if YOLO may answer it."""
    if _store.available:
        _notify()


def unlinked(session: str) -> None:
    """A mode picked in *session* is its own: its creator's grant stops answering it."""
    with _store.lock:
        took = _store.borrowed.pop(session, None) is not None
        if took:
            _store.unsynced.add(session)
    if took:
        _notify()


def _covering_grant(session: str) -> ChatGrant | None:
    """The grant answering *session*: its own, else its nearest creator's. Lock held.

    The walk up stops at the first chat that may not take its creator's
    (:func:`set_creator_reader`), so nothing below that chat takes it either.
    """
    grant = _live_grant(session)
    reader = _store.creator_of
    if grant is not None or reader is None:
        return grant
    child, seen = session, {session}
    while True:
        try:
            creator = reader(child)
        except Exception:  # an unreadable chat takes nothing (fail closed)
            logger.debug("Could not read who created a chat", exc_info=True)
            return None
        if not creator or creator in seen:
            return None
        grant = _live_grant(creator)
        if grant is not None:
            _store.borrowed[session] = creator
            return grant
        seen.add(creator)
        child = creator


def borrowed_or_unsynced(session: str) -> bool:
    """Whether *session*'s stored ``"auto"`` may be one its creator's grant wrote, or one
    an ended grant left that is not re-derived yet. A memory read."""
    with _store.lock:
        return session in _store.borrowed or session in _store.unsynced


def borrows_from(session: str, creator: str) -> bool:
    """Whether *session* takes its YOLO from *creator*'s own grant now."""
    if not live(session):
        return False
    with _store.lock:
        grant = _covering_grant(session)
        return grant is not None and grant.session == creator != session


def live(session: str) -> bool:
    """Whether a live per-chat YOLO answers *session*: its own, or its creator's.

    A memory read; safe on the loop.
    """
    if not session or not _store.available or not _policy_permits():
        return False
    with _store.lock:
        return _covering_grant(session) is not None


def any_live() -> bool:
    """Whether any chat holds a live per-chat YOLO."""
    if not _store.available or not _policy_permits():
        return False
    with _store.lock:
        return any(_live_grant(s) is not None for s in list(_store.grants))


def remaining_secs(session: str) -> int:
    """Seconds left on *session*'s grant: -1 until shutdown, 0 when it has none."""
    if not live(session):
        return 0
    with _store.lock:
        grant = _covering_grant(session)
    if grant is None:
        return 0
    deadline = _deadline(grant)
    if deadline <= 0:
        return -1
    return max(1, int(deadline - _now_for(grant)))


def _ttl() -> tuple[int, bool]:
    """``(seconds, until_shutdown)`` for a new grant: the gateway grant's own duration."""
    from kiro_crew.safety_override import resolve_configured_duration, safety_override, yolo_ttl_cap

    ttl, until_shutdown = resolve_configured_duration()
    max_ttl = int(getattr(safety_override(), "_MAX_TTL", 24 * 3600))
    cap = yolo_ttl_cap()
    if cap:
        return max(1, min(ttl if not until_shutdown else cap, cap, max_ttl)), False
    if until_shutdown:
        return 0, True
    return max(1, min(ttl, max_ttl)), False


def arm(
    session: str,
    slot: str,
    *,
    pick: int = 0,
    current: Callable[[], bool] | None = None,
    saved: Saved | None = None,
    caller: str = _AUDIT_CALLER,
) -> bool:
    """Turn on YOLO for *session* only. Returns whether it is on.

    *caller* is who the arm is audited under: the chat's own label, or a teammate's.

    Refused unless per-chat YOLO is available and the policy permits ``yolo``.
    The arm is audited fail-closed before it commits: no grant without a trace.
    It is saved before it is published: the grant goes into memory only once the
    record holding it is on disk (:func:`_commit_then_publish`), so a write the disk
    refused turns nothing on and answers False, which the caller reports as a
    refusal to retry. *pick* is the generation of the chat pick that asks;
    *current*, read under the lock just before the grant goes in, refuses a pick a
    newer one replaced. *saved* learns whether this arm's own writes kept what it
    left (a refused audit writes nothing). MAY BLOCK (the audit and the record
    write): call it off the event loop.
    """
    if not session or not per_chat_available():
        return False
    ttl, until_shutdown = _ttl()
    with _store.lock:
        fence = (_store.offs, _store.ends.get(session, 0))
    try:
        _audit(
            "mode_change:yolo",
            "enabled",
            f"{slot}, scope:chat, ttl:{'until_shutdown' if until_shutdown else f'{ttl}s'}",
            critical=True,
            caller=caller,
        )
    except Exception:
        logger.error("SEL audit failed; refusing per-chat YOLO", exc_info=True)
        return False
    now = time.time()

    def _still() -> bool:
        # A newer pick ended this chat's YOLO, or began, while this arm audited or wrote.
        return (
            per_chat_available()
            and (_store.offs, _store.ends.get(session, 0)) == fence
            and (current is None or current())
        )

    with _store.lock:
        if not _still():
            return False
        held = _live_grant(session)
        if held is not None:
            # On already (a renewal): extended from now, and still held to the
            # policy's cap counted from when it was first turned on (``_deadline``).
            start, mono, now = held.activated_at, held.mono_at, _now_for(held)
        else:
            start, mono = now, platform_compat.deadline_now()
        grant = ChatGrant(session, slot, start, 0.0 if until_shutdown else now + ttl, mono, pick)

    def _publish() -> None:
        _store.grants[session] = grant
        _changed()

    return _commit_then_publish(
        lambda: {**_store.grants, session: grant}, _still, _publish, saved=saved
    )


def end(
    session: str,
    *,
    reason: str = "picked",
    unless: Callable[[], bool] | None = None,
    after_pick: int | None = None,
    saved: Saved | None = None,
) -> bool:
    """End *session*'s per-chat YOLO. Returns whether one was live. Never raises.

    Read under the lock, both keep the grant: *unless* when it answers True, and
    *after_pick* (the ending pick's generation) when a newer pick armed the grant.
    *saved* learns whether this end's own write is on disk.
    """
    with _store.lock:
        if unless is not None and unless():
            return False
        held = _store.grants.get(session)
        if after_pick is not None and held is not None and held.pick > after_pick:
            return False
        _store.ends[session] = _store.ends.get(session, 0) + 1
        grant = _store.grants.pop(session, None)
        armed = _store.armed
        if grant is not None:
            _ended(session)
            _changed()
    if grant is None:
        if not armed and session:
            # Before the boot read the previous record: the ``ends`` bump fences the
            # restore in this process, and the chat's row leaves the record too, so a
            # crash before the restore runs does not bring this chat's YOLO back.
            _note(saved, _drop_unread_record(reason=reason, session=session))
        elif armed:
            _note_unsettled(saved)
        return False
    _note(saved, _flush())
    _audit("mode_change:yolo", "disabled", f"{grant.slot}, scope:chat, reason:{reason}")
    return True


def end_all(*, reason: str, off_thread: bool = False, saved: Saved | None = None) -> int:
    """End every chat's own YOLO and keep YOLO per chat on. Returns how many ended.

    A mode picked for every chat (``/api/chat/mode`` with no chat) ends them, as it
    ends the gateway grant, and a resolved policy deny of ``yolo`` ends them for
    good (:func:`_on_policy_deny`). Each end is audited, and an arm or a boot
    restore read before it commits nothing. A grant a newer pick in one chat armed
    while an older pick for every chat was still running is ended too: the revoke
    wins (fewer grants, never more). *off_thread* moves the record write to a
    worker, for a caller on the event loop. *saved* learns whether the writes made
    here, not on a worker, are on disk. Never raises.
    """
    with _store.lock:
        ended = _clear_all_locked()
        armed = _store.armed
        if ended:
            _changed(off_thread=off_thread)
    if not armed:
        # Before the boot read the previous record: the ``offs`` bump fences the
        # restore in this process, and the record goes too, so a crash before the
        # restore runs brings no ended grant back (as a Settings off does).
        if off_thread:
            threading.Thread(
                target=_drop_unread_record, kwargs={"reason": reason}, daemon=True
            ).start()
        else:
            _note(saved, _drop_unread_record(reason=reason))
    if not ended:
        if armed and not off_thread:
            _note_unsettled(saved)
        return 0
    if not off_thread:
        _note(saved, _flush())
    for grant in ended:
        _audit("mode_change:yolo", "disabled", f"{grant.slot}, scope:chat, reason:{reason}")
    return len(ended)


def _note_unsettled(saved: Saved | None) -> None:
    """A revoke that changed nothing: answer by whether the record holds memory now.

    An earlier change (often this same revoke, sent again, or one still writing) may
    be in memory but not on disk, so the repeat is not answered as saved on the
    strength of having written nothing. It only reads: the change that is still
    unsaved is the one that writes, so no second write of the same state can fail and
    remove a record the first one saved. Read under the writer lock, so a write still
    running settles first. Called with the lock NOT held.
    """
    with _writing():
        with _store.lock:
            settled = not _store.armed or (_store.saved and _store.saved_gen == _store.gen)
    _note(saved, settled)


def _clear_all_locked() -> list[ChatGrant]:
    """Drop every grant from memory and fence what read before. Call with the lock held."""
    ended = list(_store.grants.values())
    _store.offs += 1
    for grant in ended:
        _store.ends[grant.session] = _store.ends.get(grant.session, 0) + 1
        _ended(grant.session)
    _store.grants.clear()
    return ended


def _on_policy_deny() -> None:
    """A ceiling that denies ``yolo`` was resolved: end every chat's own YOLO.

    Called by ``safety_override_grant`` once per resolved deny, never for the mask
    an install holds while it resolves, so a ceiling that still permits ``yolo``
    ends nothing and a lifted deny brings nothing back. The grants leave memory
    before this returns, so no later permit can find them; it may run on the
    event loop or the policy refresh thread, so the record write (which writes
    whatever memory holds then) and the audits run on a worker. Never raises.
    """
    try:
        with _store.lock:
            ended = _clear_all_locked()
            if not ended:
                return
            _changed()
        # The kept record goes before this returns (one unlink, off the lock), so a
        # crash before the rewrite cannot bring a revoked grant back at the next boot;
        # the rewrite then runs on a worker, after the unlink.
        kept_grants.remove_record(kept_grants.CHAT_YOLO_RECORD)
        threading.Thread(target=_flush, name="chat-yolo-record", daemon=True).start()
    except Exception:
        logger.warning("Could not end the per-chat YOLO grants on a policy deny", exc_info=True)
        return
    for grant in ended:
        threading.Thread(
            target=_audit,
            args=("mode_change:yolo", "disabled", f"{grant.slot}, scope:chat, reason:policy"),
            daemon=True,
        ).start()


def set_available(on: bool, *, reason: str = "settings", saved: Saved | None = None) -> bool:
    """Turn per-chat YOLO on or off in Settings. Returns whether it is now as asked.

    Off ends every chat's grant, takes effect at once and is then written. On is
    saved before it is published (:func:`_commit_then_publish`): a write the disk
    refused, or an off that came while it wrote (the ``offs`` fence, as an arm
    reads it), leaves it off and answers False. *saved* learns whether this
    change's own writes are on disk.
    """
    if on:
        with _store.lock:
            if _store.available:
                return True
            fence = _store.offs

        def _publish() -> None:
            _store.available = True
            _changed()

        if not _commit_then_publish(
            lambda: dict(_store.grants),
            lambda: _store.offs == fence,
            _publish,
            available=True,
            saved=saved,
        ):
            return False
        _audit("yolo_scope:chat", "enabled", f"reason:{reason}")
        return True
    with _store.lock:
        ended = list(_store.grants.values())
        _store.offs += 1
        for gone in ended:
            _ended(gone.session)
        _store.grants.clear()
        armed = _store.armed
        changed = _store.available or bool(ended)
        if changed:
            _store.available = False
            _changed()
    if not armed:
        # Before the boot read the previous record: the restore is fenced by the
        # ``offs`` bump above, and the record goes too, so a crash before the
        # restore runs brings nothing back either.
        _note(saved, _drop_unread_record())
    elif not changed:
        _note_unsettled(saved)
        return True
    else:
        _note(saved, _flush())
    if not changed:
        return True
    _audit("yolo_scope:chat", "disabled", f"reason:{reason}")
    for grant in ended:
        _audit("mode_change:yolo", "disabled", f"{grant.slot}, scope:chat, reason:{reason}")
    return True


def _drop_unread_record(*, reason: str = "", session: str = "") -> bool:
    """Take an end's grants out of the record the boot has not read yet, durably.

    Returns whether this call's change is on disk. Without *session* the whole
    record goes. With it, that chat's rows leave the record and the rest is
    rewritten; a record it cannot read goes whole (a removal whose directory sync
    holds, also when the failed read already deleted the file), and only one that
    reads without such a row is left as it is. A rewrite the disk refused removes the
    whole record instead, and so does every later call while an earlier one left
    :func:`last_write_saved` False (the record may still hold what that earlier
    change ended, a Settings off's included): fewer grants after a restart, never
    more. A removal it refused leaves that False.
    With *reason*, each kept grant it removes is audited as ended, as the restore
    would have audited it. It runs under the writer lock, which the restore holds
    until it armed the store (:func:`restore_at_boot`), and after the boot verdict, so
    a record a stop the user chose cleared is never written back. Once the boot armed
    the store, memory (which the fence already kept the ended grants out of) is
    written instead (:func:`_flush`), so the change is on disk before the caller
    answers either way. Never raises.
    """
    kept_grants.boot_verdict()
    removed: list[ChatGrant] = []
    with _writing():
        with _store.lock:
            armed = _store.armed
            # An earlier change to the unread record that was not saved may have left
            # what it ended there, so the whole record goes then.
            failed = not _store.saved
        if not armed:
            body = (
                kept_grants.read_record(kept_grants.CHAT_YOLO_RECORD, _RECORD_KIND)
                if reason or session
                else None
            )
            available, rows = _parse(body) if body else (False, [])
            rewrite = bool(session) and not failed
            left = {g.session: g for g in rows if g.session != session} if rewrite else {}
            removed = [g for g in rows if g.session not in left]
            if rewrite and not removed:
                if body is not None:
                    return True  # this chat holds no kept grant
                # Unread: a read that failed may have deleted the file without a
                # directory sync, so the removal below runs, and syncs, either way.
            saved = rewrite and (
                kept_grants.commit_then_publish(
                    kept_grants.CHAT_YOLO_RECORD,
                    _RECORD_KIND,
                    lambda: _body(left, available) if available or left else None,
                    lock=_store.lock,
                    still=lambda: True,
                )
                is True
            )
            if not saved:
                removed, saved = rows, _remove_record_durably()
            with _store.lock:
                _store.saved = saved
            if not saved:
                removed = []  # not cleared on disk: the not-saved notice says so, not an audit
    if armed:
        return _flush()
    _audit_kept_ended(removed, reason)
    return saved


def _remove_record_durably() -> bool:
    """Remove the record and sync its directory. Returns whether both held.

    Call with :attr:`_Store.write_lock` held. Never raises.
    """
    saved = kept_grants.remove_record(kept_grants.CHAT_YOLO_RECORD)
    try:
        kept_grants._sync_dir(kept_grants.kept_dir(), best_effort=False)
    except Exception:
        logger.warning("Could not sync the per-chat YOLO record removal", exc_info=True)
        saved = False
    return saved


def _audit_kept_ended(ended: list[ChatGrant], reason: str) -> None:
    for grant in ended:
        _audit(
            "mode_change:yolo",
            "disabled",
            f"{grant.slot}, scope:chat, kept_after_restart, reason:{reason}",
        )


def grants() -> list[ChatGrant]:
    """The live per-chat grants."""
    if not _store.available or not _policy_permits():
        return []
    with _store.lock:
        return [g for s in list(_store.grants) if (g := _live_grant(s)) is not None]


# ── Kept across an exit the user did not choose ────────────────────────────


def _body(
    held: dict[str, ChatGrant] | None = None, available: bool | None = None
) -> dict[str, Any]:
    """The record body for *held* grants (memory's by default) and *available*."""
    grants_now = _store.grants if held is None else held
    return {
        "available": _store.available if available is None else available,
        "chats": [
            {
                "session": g.session,
                "slot": g.slot,
                "activated_at": g.activated_at,
                "expires_at": g.expires_at,
            }
            for g in sorted(grants_now.values(), key=lambda g: g.session)
        ],
    }


def _commit_then_publish(
    held: Callable[[], dict[str, ChatGrant]],
    still: Callable[[], bool],
    publish: Callable[[], None],
    *,
    available: bool | None = None,
    saved: Saved | None = None,
) -> bool:
    """Write the record a widening change leaves, then make the change. Returns whether it ran.

    For a change that turns something on (an arm, per-chat YOLO offered in
    Settings), through ``kept_grants.commit_then_publish``: the record holding it
    is on disk and its directory synced before *publish* runs, under
    :attr:`_Store.lock`, only while *still* holds and no other change came since the
    body was read. Before the boot read the previous record (:attr:`_Store.armed`),
    with no signing key, or with a write or sync the disk refused, nothing is
    published and the answer is False, so the caller reports a refusal the owner can
    retry. *saved* learns whether the record then matches memory. Called with the
    store lock NOT held. MAY BLOCK (one write and two syncs).
    """
    # One writer-lock hold for every try and the rollback after a refusal, so no
    # reader of the record's state (:func:`_note_unsettled`) sees a refused change's
    # body on disk while the lock is free.
    with _writing():
        for _attempt in range(_COMMIT_ATTEMPTS):
            outcome = _commit_once(held, still, publish, available, saved)
            if outcome is not None:
                return outcome
        _note(saved, _flush())  # given up: the record follows memory, not the last try's body
    return False


#: Tries of :func:`_commit_then_publish` and :func:`_flush` while other changes keep
#: landing in between.
_COMMIT_ATTEMPTS = 3


def _commit_once(
    held: Callable[[], dict[str, ChatGrant]],
    still: Callable[[], bool],
    publish: Callable[[], None],
    available: bool | None,
    saved: Saved | None = None,
) -> bool | None:
    """One try of :func:`_commit_then_publish`; ``None`` when another change came in between."""
    with _writing():
        with _store.lock:
            if not _store.armed:
                return False
            gen = _store.gen
        outcome = kept_grants.commit_then_publish(
            kept_grants.CHAT_YOLO_RECORD,
            _RECORD_KIND,
            lambda: _body(held(), available),
            lock=_store.lock,
            still=lambda: _store.gen == gen and still(),
            publish=publish,
        )
        with _store.lock:
            if outcome is True:
                _store.saved = True
                _store.saved_gen = gen + 1  # the one change *publish* made
                return True
            refused = outcome is not kept_grants.STALE or not still()
        if not refused:
            return None  # another change landed while this wrote: read again
    # Refused (an end or an off since, or the disk said no) after the record may
    # already hold this change: write memory's state back, so no restart restores
    # a change that never went live.
    _note(saved, _flush())
    return False


def _flush() -> bool:
    """Make the record match memory, durably, before the change is reported. Never raises.

    For a change already in force (an end, an off, an expiry), through the same
    ``kept_grants.commit_then_publish`` with nothing left to publish: the body is
    read under :attr:`_Store.lock`, written and synced outside it, and put in place
    only while no later change came; when one came, memory (which holds this change
    too) is read and written again, up to :data:`_COMMIT_ATTEMPTS` tries. A change
    that leaves nothing to keep removes the record. A write or a sync the disk
    refused drops the record (an old one left in place could bring back a grant this
    change ended). Either, or every try finding a later change, leaves
    :func:`last_write_saved` False and returns False, which the caller reports as the
    not-saved notice. Called with :attr:`_Store.lock` NOT held.
    """
    with _writing():
        outcome: bool | None = kept_grants.STALE
        for _attempt in range(_COMMIT_ATTEMPTS):
            with _store.lock:
                if not _store.armed:
                    return True
                gen = _store.gen
            outcome = kept_grants.commit_then_publish(
                kept_grants.CHAT_YOLO_RECORD,
                _RECORD_KIND,
                lambda: _body() if (_store.available or _store.grants) else None,
                lock=_store.lock,
                still=lambda: _store.gen == gen,
            )
            if outcome is not kept_grants.STALE:
                break
        if outcome is False:
            logger.warning("Could not record per-chat YOLO; dropping the kept record")
            _remove_record_durably()  # an unlink alone could come back after a power loss
        with _store.lock:
            _store.saved = outcome is True
            if outcome is True:
                _store.saved_gen = gen
        return outcome is True


def ended_unsynced(session: str) -> bool:
    """Whether *session*'s own YOLO ended and its stored ``"auto"`` is not re-derived yet.

    Read on every inherited approval (``ParentPolicyAuto``), so a sub-agent stops
    taking the ``"auto"`` the grant wrote the moment the grant ends, not at the
    next re-derive. A lapsed grant is ended by this read.
    """
    if not session:
        return False
    live_now = live(session)
    with _store.lock:
        if session in _store.unsynced:
            return True
        lapsed = session in _store.borrowed and not live_now
    return lapsed and not _trust_writes_auto(session)


def _trust_writes_auto(session: str) -> bool:
    """Whether the chat's own Trust, permitted now, also writes *session*'s ``"auto"``."""
    trust_of = _store.trust_of
    if trust_of is None:
        return False
    from kiro_crew.approval_mode_policy import session_mode_permitted

    try:
        return bool(session_mode_permitted("trust") and trust_of(session))
    except Exception:  # a reader that fails keeps the refusal (fail closed)
        logger.debug("Could not read the chat's own Trust", exc_info=True)
        return False


def refuses_auto(session: str) -> bool:
    """Whether a stored ``"auto"`` on *session* is one its own YOLO wrote and is not live now.

    True while the chat holds a grant that does not read live (a ceiling install
    masks it while it resolves, or the policy denies ``yolo``) and after its grant
    ended until the stored policy is re-derived. Read by every honour of a stored
    ``"auto"`` (``approval_mode_policy.stored_auto_permitted``), so a spawn inside
    an install's resolve is not auto-approved on it even when the incoming ceiling
    still permits ``trust``; a resolved deny ends the grant, which keeps it refused.
    False while the chat's own Trust, which the policy permits now, also writes that
    ``"auto"`` (:func:`set_trust_reader`): masking the YOLO does not hide the Trust.
    A memory read; safe on the loop.
    """
    if not session:
        return False
    with _store.lock:
        # Read before ``live``: a lapse it finds runs the change callback, whose
        # re-derive may clear ``unsynced`` before the check below.
        held = any(session in kept for kept in (_store.grants, _store.unsynced, _store.borrowed))
        if live(session):
            return False
        refused = held or session in _store.grants or session in _store.unsynced
    return refused and not _trust_writes_auto(session)


def held(session: str) -> bool:
    """:func:`live` without the policy check: the grant answering *session*, live or masked.

    The stored-policy re-derive's read (``effective_mode.chat_yolo_reaches``): a
    ceiling install's mask is not a withdrawal, so the ``"auto"`` such a grant wrote
    stays, and :func:`refuses_auto` refuses it until the grant reads live again. A
    resolved deny reads held too until its end runs, whose re-derive then writes
    ``""``. A lapsed grant is ended by this read.
    """
    if not session or not _store.available:
        return False
    with _store.lock:
        return _covering_grant(session) is not None


def take_unsynced() -> set[str]:
    """The sessions :func:`ended_unsynced` names now (``sync_session_policies`` reads it)."""
    with _store.lock:
        return set(_store.unsynced)


def mark_synced(sessions: set[str]) -> None:
    """*sessions*' stored policies were re-derived after their grant ended."""
    with _store.lock:
        _store.unsynced -= sessions


def last_write_saved() -> bool:
    """Whether the last record write kept what memory holds (True before boot armed it).

    The record's state, never a request's answer: a caller deciding the not-saved
    notice for its own change reads the :class:`Saved` it passed in, since another
    change can write between its change and this read.
    """
    with _store.lock:
        return _store.saved


def _parse(body: dict[str, Any]) -> tuple[bool, list[ChatGrant]]:
    available = body.get("available") is True
    rows = body.get("chats")
    out: list[ChatGrant] = []
    if not isinstance(rows, list):
        return available, out
    for row in rows[:_MAX_GRANTS]:
        if not isinstance(row, dict):
            continue
        session, slot = row.get("session"), row.get("slot")
        activated, expires = row.get("activated_at"), row.get("expires_at")
        if not (isinstance(session, str) and session and len(session) <= _MAX_KEY_LEN):
            continue
        if not isinstance(slot, str) or len(slot) > _MAX_KEY_LEN:
            continue
        if not all(
            isinstance(v, (int, float)) and not isinstance(v, bool) for v in (activated, expires)
        ):
            continue
        out.append(ChatGrant(session, slot, float(activated), float(expires)))  # type: ignore[arg-type]
    return available, out


def _restored(grant: ChatGrant, now: float, mono_now: float) -> ChatGrant | None:
    """*grant* as this boot may keep it, or ``None``: never longer than it had."""
    from kiro_crew.safety_override import safety_override, yolo_ttl_cap

    if now < grant.activated_at:
        return None  # the clock moved back: no remaining time read from it is safe
    expires = grant.expires_at
    if not grant.permanent and expires <= now:
        return None
    cap = yolo_ttl_cap()
    if cap:
        cap = min(cap, int(getattr(safety_override(), "_MAX_TTL", 24 * 3600)))
        limit = grant.activated_at + cap
        if limit <= now:
            return None
        expires = limit if grant.permanent else min(expires, limit)
    elif grant.permanent and not safety_override().current_adhoc_duration()[1]:
        # ``until_shutdown`` is not allowed at this boot: the duration that applies now.
        expires = now + safety_override().current_adhoc_duration()[0]
    # The time already used, as the wall clock saw it across the exit, counts.
    return ChatGrant(
        grant.session,
        grant.slot,
        grant.activated_at,
        expires,
        mono_now - (now - grant.activated_at),
    )


def restore_at_boot() -> int:
    """Put back the previous process's per-chat YOLO, then start recording.

    Nothing comes back after a stop the user chose, or when the policy denies
    ``yolo`` now. Returns how many chat grants came back. The writer lock is held
    until the store is armed, so an end before the restore (which changes the unread
    record under that lock, :func:`_drop_unread_record`) lands wholly before the
    read or wholly after the arm; one the restore's own thread makes meanwhile goes
    on under the lock that thread holds (:func:`_writing`). Never raises.
    """
    with _writing():
        restored = _restore_and_arm()
    _flush()
    return restored


def _restore_and_arm() -> int:
    """:func:`restore_at_boot`'s read and publish, with :attr:`_Store.write_lock` held."""
    restored = 0
    try:
        if kept_grants.boot_verdict() != kept_grants.VERDICT_KEPT:
            cleared = kept_grants.cleared_record(kept_grants.CHAT_YOLO_RECORD)
            if cleared:
                _audit("yolo_scope:chat", "disabled", "cleared_by_user_stop")
            return 0
        body = kept_grants.read_record(kept_grants.CHAT_YOLO_RECORD, _RECORD_KIND)
        if not body:
            return 0
        available, rows = _parse(body)
        if not _policy_permits():
            if available or rows:
                _audit("yolo_scope:chat", "denied", "kept_after_restart, reason:policy")
            return 0
        # One deadline-clock and wall-clock pair for the whole restore, so time an
        # earlier row's audit takes counts toward every later row's expiry. The deadline
        # clock first: a suspend between the two reads only shortens what comes back.
        mono_now, now = platform_compat.deadline_now(), time.time()
        kept_rows: list[ChatGrant] = []
        for row in rows if available else []:
            kept = _restored(row, now, mono_now)
            if kept is None:
                _audit("mode_change:yolo", "expired", f"{row.slot}, scope:chat, kept_after_restart")
                continue
            try:
                # Fail closed, as an arm is: no grant comes back without a trace.
                _audit(
                    "mode_change:yolo",
                    "enabled",
                    f"{kept.slot}, scope:chat, kept_after_restart",
                    critical=True,
                )
            except Exception:
                logger.error("SEL audit failed; not restoring per-chat YOLO", exc_info=True)
                continue
            kept_rows.append(kept)
        with _store.lock:
            # Fenced against this process's start, not against when this read began:
            # a Settings off since the start (the dashboard serves before the restore
            # runs) keeps the whole record out, and an end of one chat's YOLO keeps
            # that chat's row out.
            if _store.offs:
                revoked_during_read = True
            else:
                revoked_during_read = False
                _store.available = available or _store.available
                for kept in kept_rows:
                    if _store.ends.get(kept.session, 0):
                        revoked_during_read = True
                        continue
                    _store.grants[kept.session] = kept
                    restored += 1
        if revoked_during_read and (available or kept_rows):
            _audit("yolo_scope:chat", "disabled", "kept_after_restart, reason:ended_by_owner")
    except Exception:
        logger.warning("Could not restore per-chat YOLO", exc_info=True)
    finally:
        with _store.lock:
            _store.armed = True
    return restored


def slack_channel_key(channel: str) -> str:
    """The grant key of one Slack channel's chat: ``/yolo on`` there while YOLO is per chat."""
    return f"slack-channel:{channel}" if channel else ""


def slack_channel_live(sessions: Any, session_key: str) -> bool:
    """Whether the Slack channel that *session_key* runs in holds its own YOLO. Never raises."""
    try:
        if sessions is None or not session_key:
            return False
        return live(slack_channel_key(sessions.get_channel(session_key) or ""))
    except Exception:
        return False


#: How often :func:`watch` checks the grants: the most an ended grant's stored
#: ``"auto"`` outlives it (a tool call reads :func:`live` itself, at once).
WATCH_SECS = 2.0


def sweep() -> None:
    """End every lapsed grant, and re-derive the stored policy when the policy moves.

    The stored ``"auto"`` a chat's sub-agents inherit is not read through
    :func:`live`, so an expiry, a tightened cap, or a policy mask (an install
    resolving; a resolved deny ends the grants, :func:`_on_policy_deny`) must reach
    the change callback, which re-derives it. Never raises.
    """
    try:
        with _store.lock:
            if not _store.grants:
                return
            permits = _policy_permits()
            moved = permits != _store.permits_seen
            _store.permits_seen = permits
            if permits:
                for session in list(_store.grants):
                    _live_grant(session)
        if moved:
            _notify()
    except Exception:
        logger.debug("per-chat YOLO sweep failed", exc_info=True)


async def watch() -> None:
    """Run :func:`sweep` every :data:`WATCH_SECS` until cancelled (the dashboard's task)."""
    from kiro_crew.edition_locks import runtime_fabric_on

    while True:
        if runtime_fabric_on() and not _store.grants:
            from kiro_crew.poll_clock_fabric import next_look  # noqa: PLC0415 -- on only

            await asyncio.sleep(next_look(WATCH_SECS))  # no grant that could end
        else:
            await asyncio.sleep(WATCH_SECS)
        sweep()


def set_change_callback(callback: Callable[[], None] | None) -> None:
    """Call *callback* after every change (the dashboard pushes its slot list)."""
    _store.on_change = callback


def set_creator_reader(reader: Callable[[str], str | None] | None) -> None:
    """Install *reader*: the session whose chat created this one, while it may take its grant.

    ``yolo_lineage`` installs it with the first link. Called under the store lock,
    so it reads memory only.
    """
    _store.creator_of = reader


def set_trust_reader(reader: Callable[[str], bool] | None) -> None:
    """Install *reader*: whether a chat's own Trust writes its stored ``"auto"`` now.

    The dashboard installs it at boot (``approval_posture.session_trust_writes_auto``)
    for :func:`refuses_auto`. Called outside the store lock.
    """
    _store.trust_of = reader


#: Also called after every change, from any thread and maybe under the lock
#: (``background_tasks`` stops the jobs a chat's ended YOLO approved).
_listeners: list[Callable[[], None]] = []


def add_change_listener(callback: Callable[[], None]) -> Callable[[], None]:
    """Also call *callback* after every change. Returns the call that removes it."""
    _listeners.append(callback)
    return lambda: _listeners.remove(callback) if callback in _listeners else None


def _reset_for_tests() -> None:
    global _store
    _store = _Store()
    _listeners.clear()


add_policy_deny_listener(_on_policy_deny)
