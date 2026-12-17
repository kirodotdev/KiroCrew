"""The code-channel dispatch exemption: a Slack code channel's own session may conduct.

A Slack code channel runs in ONE dashboard slot -- the one the code-channel runtime
created for it and recorded in ``slack-code-channels.json`` -- whose turns are
mirrored into the channel. Every channel containment gate refuses such a slot:
``session_create`` (``mirrored_caller``), the session-control caller half
(``mirrored_caller``) and the work ledger (``channel_session``). The containment
protects against two things: words from a room other people are in driving
dispatch, and private dispatch data (briefs, worker reports, other sessions'
transcripts) being published into that room. The default code-channel agent is a
conductor, which writes nothing itself, so under that containment it can do
nothing at all.

This module is the ONE predicate (:func:`judge_code_channel`) those three gates
consult, beside the owner-DM exemption, to let that slot -- and only that slot --
conduct, bounded so neither protection is given up:

* **Identity, server-side.** The slot is the channel's session only when the
  code-channel store (in memory once loaded; write-protected on disk) holds a
  binding naming THIS slot key, the binding's anchor resolves to THIS slot object
  through the live Slack-link index, and the slot's own Slack link names the
  binding's channel. A title, key prefix or agent name is never read.
* **Who drives the turn.** Slack is owner-only on this gateway: the inbound paths
  drop every message whose author fails ``access.is_allowed_user`` before it is
  routed. A channel-origin turn is admitted only when every Slack author whose
  message was ROUTED into this slot -- as a turn or as a steer -- IS the owner
  (``is_owner``, by identity, so the clause does not widen with the allow-list), or
  the shared user who opened that very channel, or any shared user in a Conductor
  thread, and is one still (``opener_admitted``),
  NOW (:func:`note_channel_sender` records them at routing); a
  dashboard turn and the slot's own patrol wake carry no routed channel text and
  pass. This clause is about who DRIVES the conversation, not about what it reads:
  third-party text the session reads as content -- the origin thread the first
  turn carries as fenced untrusted context, a pasted log, an issue body, a file in
  the worktree -- is content-borne injection, which no author check can close
  (the same text is readable from the worktree on any later turn). That class is
  bounded by reach instead, below.
* **Audience.** ONE read of the slot's outbound binding must name exactly the
  channel's own room and nothing else, and the channel must be confirmed as not
  shared with another organisation (:mod:`kiro_crew.slack.code_channels.audience`);
  the admission recorded for the publisher is built from that read.
* **Reach.** The slot is creator-fenced (:func:`is_code_channel_slot` feeds
  ``_caller_is_ownership_fenced``), only the verbs in
  :data:`EXEMPT_TARGET_OPERATIONS` are admitted -- worker transcripts are never
  read into the channel -- and nothing it creates may create in turn
  (:func:`code_channel_root`).

**Conductor threads.** A binding with ``thread`` set (one thread of an ordinary
channel or DM, kept in the store's ``thread_bindings``) is judged by the same
clauses, with three differences: its switch is ``slack.thread_conductor``
(:func:`~kiro_crew.slack.code_channels.binding.thread_conductor_on`, which needs no
code-channel scope and reads off unless the thread runtime is built), not
the code-channel pair; an ended thread refuses; and its ROOM must be admitted --
the owner's DM with the app, a private channel Slack confirms is still private,
or a public channel only while ``slack.thread_conductor_public_channels`` is on
(:func:`_thread_room_refusal`).

Fails CLOSED throughout: an unloaded store, an unreadable mirror, an unknown share
state or an unrecorded sender all refuse. One switch turns it all on:
``slack.code_channel_dispatch``, OFF when unset and saved on by the Slack Code card's
first enable of code channels (a stored value, an explicit off included, is kept),
with ``slack.code_channels`` on and capable beneath it. A missing, malformed or
unreadable value -- or any config file or ``slack`` section this process failed
to read whole -- reads as off.
"""

from __future__ import annotations

import logging
import re
import threading
import weakref
from collections import OrderedDict
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.dashboard.session_control_parts.caller_access import (
    _SLACK,
    _bare_channel,
    _sel_off_loop,
    code_channel_binding_of,
)
from kiro_crew.dashboard.session_control_parts.delivery_containment import (
    _meta_from_probe,
    _mirror_identity_of,
    _read_mirror_binding,
)
from kiro_crew.sel import sel

if TYPE_CHECKING:  # pragma: no cover - typing only
    from kiro_crew.dashboard.state import DashboardState

# The session-control family's logger name, which log filters key on.
logger = logging.getLogger("kiro_crew.dashboard.session_control")

#: Session-control verbs the exemption admits, by the ``operation`` name the gate
#: audits under. Each acts on a worker the conductor created (the creator fence
#: bounds them) and returns nothing of the worker's transcript: its state, a
#: delivery receipt, a close or a stop. ``read`` and ``summary`` are absent on
#: purpose -- they put a worker's transcript, with its tool output, into a reply
#: the channel's members read -- as are ``broadcast`` (fan-out of channel words),
#: ``fork`` (a copy of the channel's own transcript) and every verb that spends
#: another session's model unasked (retry, continue, reload, set_model).
EXEMPT_TARGET_OPERATIONS: frozenset[str] = frozenset(
    {"status", "send", "close", "stop", "end_wait"}
)

#: The operation name for a creation and for every work-ledger route.
CREATE_OPERATION = "create"
LEDGER_OPERATION = "work_ledger"


@dataclass(frozen=True)
class CodeChannelVerdict:
    """One judgement of a slot against the exemption, on ONE read of its binding.

    ``applies`` is whether the slot is a code channel's session at all (identity
    alone) -- a gate consults the rest only when it does, so every other slot keeps
    exactly the containment it had. ``refusal`` is ``""`` when the exemption
    admits, else the first clause that failed (generic: never an id). ``admission``
    is the audience to record, built from the row the clauses judged.
    """

    applies: bool
    refusal: str
    channel_id: str = ""
    admission: dict[str, Any] | None = None


_NOT_A_CODE_CHANNEL = CodeChannelVerdict(
    applies=False, refusal="the session is not a code channel's session"
)


# ── Who wrote what this slot received ──────────────────────────────────────

#: Most slots tracked; the oldest drop first and then read as "no author on
#: record", which refuses a channel-origin turn rather than admitting one.
_MAX_SLOTS = 512

_senders_lock = threading.Lock()
#: ``key -> (weak ref to the slot, authors, overflowed)``. Weak, so a closed slot
#: (and its message window) is freed; a dead referent reads as "no record".
#: ``overflowed`` means a received author could not be named.
_senders: OrderedDict[str, tuple[weakref.ref[Any], set[str], bool]] = OrderedDict()


def note_channel_sender(slot: Any, user_id: str) -> None:
    """Record that *slot* received Slack text authored by *user_id*.

    Called at the one place a Slack message is routed into a dashboard slot
    (``maybe_route_linked_thread``), after its own authorization check. Kept per
    slot OBJECT (a re-minted key is a new record), never reset by a turn: the
    exemption asks whether everyone who has driven this conversation from Slack
    is someone allowed to drive it, and a turn boundary does not take an earlier
    instruction out of the model's context. Every named author is retained; an
    unnamed author sets the sticky ``overflowed`` flag.
    """
    key = str(getattr(slot, "key", "") or "")
    if not key:
        return
    try:
        ref = weakref.ref(slot)
    except TypeError:  # not a dashboard slot: no record, so its turns refuse
        return
    with _senders_lock:
        fenced = _stop_fenced.get(key)
        if user_id and fenced is not None and (fenced[1] == user_id or _is_owner(user_id)):
            _stop_fenced.pop(key, None)  # the stopper or the owner wrote: a new turn may dispatch
        entry = _senders.get(key)
        if entry is None or entry[0]() is not slot:
            entry = (ref, set(), False)
        ref, authors, overflowed = entry
        if user_id:
            authors.add(user_id)
        else:
            overflowed = True  # an author we cannot name cannot be vouched for
        _senders[key] = (ref, authors, overflowed)
        _senders.move_to_end(key)
        while len(_senders) > _MAX_SLOTS:
            _senders.popitem(last=False)


#: Slots whose turn a Conductor thread's Stop fenced: ``key -> (slot, who stopped it)``.
#: A fenced slot's channel-origin turns refuse (:func:`_sender_refusal`) until the
#: owner or the person on record writes again (:func:`note_channel_sender`). A Stop
#: only removes work: the author record is left as it is, because the conversation a
#: non-owner drove stays in the model's context.
_stop_fenced: dict[str, tuple[weakref.ref[Any], str]] = {}


def _is_owner(user_id: str) -> bool:
    try:
        from kiro_crew.slack.handler import is_owner

        return bool(is_owner(user_id))
    except Exception:
        logger.debug("Conductor thread owner check failed", exc_info=True)
        return False


def fence_stopped_turn(slot: Any, stopper: str) -> None:
    """Refuse *slot*'s channel-origin dispatch until the owner or *stopper* writes in the
    thread again.

    The thread's opener is put on record only where no owner's Stop of this same
    slot is, so their write never lifts a fence the owner set.
    """
    key = str(getattr(slot, "key", "") or "")
    try:
        ref = weakref.ref(slot)
    except TypeError:
        return
    owner = _is_owner(stopper)
    with _senders_lock:
        fenced = _stop_fenced.get(key)
        if owner or fenced is None or fenced[0]() is not slot or not _is_owner(fenced[1]):
            _stop_fenced[key] = (ref, stopper)


def _is_stop_fenced(slot: Any) -> bool:
    with _senders_lock:
        fenced = _stop_fenced.get(str(getattr(slot, "key", "") or ""))
    return fenced is not None and fenced[0]() is slot


def note_thread_conductor_start(slot: Any, user_id: str, binding: Any = None) -> bool:
    """Record the owner, or *binding*'s opener, as the author of a Conductor thread's
    first turn.

    The start command opens that turn itself, so it is never routed and
    :func:`note_channel_sender` would not see its author; without this the
    conductor's first ``session_create`` is refused as "not on record". Records
    *user_id* only when it IS the Slack owner (``is_owner``, by identity) or the
    thread's opener (``opener_admitted``), and answers whether it did; anyone else
    records nothing, so their turn refuses.
    """
    try:
        from kiro_crew.slack.code_channels.shared_refusal import opener_admitted
        from kiro_crew.slack.handler import is_owner

        owner = bool(user_id) and (
            is_owner(user_id) or (binding is not None and opener_admitted(binding, user_id))
        )
    except Exception:
        logger.debug("Conductor thread owner check failed", exc_info=True)
        return False
    if not owner:
        return False
    note_channel_sender(slot, user_id)
    return True


def _recorded_senders(slot: Any) -> tuple[frozenset[str], bool]:
    """Named authors and whether an unnamed author was received (empty when none)."""
    with _senders_lock:
        entry = _senders.get(str(getattr(slot, "key", "") or ""))
    if entry is None or entry[0]() is not slot:
        return frozenset(), False
    return frozenset(entry[1]), entry[2]


def others_wrote(slot: Any) -> bool:
    """Whether Slack text from anyone but the owner, or from an unnamed author, reached *slot*."""
    authors, unnamed = _recorded_senders(slot)
    return unnamed or any(not _is_owner(author) for author in authors)


def forget_senders() -> None:
    """Drop every record (tests)."""
    with _senders_lock:
        _senders.clear()
        _stop_fenced.clear()


def _turn_carries_channel_text(slot: Any) -> bool:
    """The running turn was opened by, or steered with, a channel human's text."""
    return (
        getattr(slot, "_turn_channel_origin", False) is True
        or getattr(slot, "_turn_channel_narrowed", False) is True
    )


def _sender_refusal(slot: Any, binding: Any = None) -> str:
    """Why the running turn is not one the owner (or *binding*'s opener) alone drove;
    ``""`` when it is.

    A code channel a shared user opened admits its opener as an author too, and a
    Conductor thread every shared user
    (:func:`kiro_crew.slack.code_channels.shared_refusal.opener_admitted`, asked of
    the person now), so their turns follow the owner's helper-agent switch like the
    owner's own. Any other shared user's text still refuses.
    """
    if not _turn_carries_channel_text(slot):
        # A dashboard turn (the owner typed it), the slot's own patrol or monitor
        # wake, or a worker's report. None carries channel text. Another session
        # cannot inject into this slot at all: a mirrored target is refused.
        return ""
    if _is_stop_fenced(slot):
        return (
            "the thread was stopped: the person who stopped it, or its owner, must write "
            "in it again before it dispatches"
        )
    authors, overflowed = _recorded_senders(slot)
    if overflowed:
        return "the channel's session has been driven by a Slack author who could not be named"
    if not authors:
        return (
            "the author of this turn's channel message is not on record -- it is not "
            "kept across a gateway restart, so send a message in the channel and retry"
        )
    try:
        from kiro_crew.slack.code_channels.shared_refusal import opener_admitted
        from kiro_crew.slack.handler import is_owner
    except Exception:  # pragma: no cover - import failure fails closed
        return "the Slack owner check is unavailable"
    try:
        # The OWNER, by identity: the clause is "only the owner's Slack text drove
        # this conversation", which must not widen if the Slack allow-list ever
        # admits other people again. The one other author is the channel's opener.
        if all(is_owner(author) or opener_admitted(binding, author) for author in authors):
            return ""
    except Exception:
        logger.debug("code-channel sender check failed", exc_info=True)
        return "the Slack owner check could not be completed"
    return "the channel's session has been driven from Slack by someone other than the owner"


# ── The switch ─────────────────────────────────────────────────────────────


def _live_config() -> Any | None:
    from kiro_crew.slack.code_channels.binding import live_config

    return live_config()


def _torn_config_file() -> str:
    """The config file the live watcher has found torn since start, ``""`` when none.

    Read ONLY by this switch, so nothing else in the gateway changes. While a tear
    is unresolved the watcher keeps the snapshot from before it, and a later whole
    read is not proof that snapshot was replaced, so an opt-out written during the
    tear may never have been adopted -- and the loader records no degradation for
    it (:func:`kiro_crew.config.live.torn_config_files`, sticky until restart;
    pinned by ``test_a_torn_read_under_the_live_watcher_refuses``). No disk access.
    """
    from kiro_crew.config.live import torn_config_files
    from kiro_crew.config.loader import config_local_path, config_path

    torn = torn_config_files()
    for path in (config_path(), config_local_path()):
        if str(path) in torn:
            return path.name
    return ""


#: The session map was busy with a write when the exemption read the slot's
#: outbound binding; nothing is wrong, so the conductor may simply try again.
SESSION_MAP_BUSY_REFUSAL = "the session store is busy saving; try again in a moment"

#: A Conductor thread's switch is off (or its runtime is not built yet).
THREAD_SWITCH_OFF_REFUSAL = "Conductor threads are off (slack.thread_conductor)"
#: A Conductor thread whose binding was stamped ended.
THREAD_ENDED_REFUSAL = "the Conductor thread has ended"
#: Whether a private channel is still private is not freshly on record.
THREAD_PRIVACY_UNREAD_REFUSAL = (
    "whether the Conductor thread's channel is still private is not freshly on "
    "record -- it is being checked now, so retry in a moment"
)

#: Whether the channel is shared is not freshly on record (no reading, or one older
#: than ``audience.READING_TTL_SECS``); a read was just started, so it passes.
AUDIENCE_UNREAD_REFUSAL = (
    "whether the code channel is shared with another organisation is not "
    "freshly on record -- it is being checked now, so retry in a moment"
)

#: The refusal while the owner has not turned helper agents on. It names the control
#: a person uses -- the Settings path and the toggle's own label -- and the config key
#: only in parentheses, because an agent relays this text to the person as is.
#: Must stay in step with the card's label (``code_channel_dispatch`` in the
#: locale catalog) and the Slack notice (:mod:`kiro_crew.slack.code_channels.handoff`).
DISPATCH_OFF_REFUSAL = (
    "helper agents are turned off for code channels. The owner can turn them on in "
    'Settings → Channels → Slack → Code channels → "Let code channels start helper agents" '
    '(slack.code_channel_dispatch), or with the "Turn on helper agents for all code '
    'channels" button posted in this channel; then ask again'
)


def _switch_refusal(*, thread: bool = False) -> str:
    """Why the exemption is switched off; ``""`` when it is on.

    *thread*: judge a Conductor thread's switch (``slack.thread_conductor``)
    instead of the code-channel pair. The degraded and torn-file readings apply
    to both: an opt-in switch whose file could not be read whole is unknown.
    """
    try:
        cfg = _live_config()
    except Exception:
        cfg = None
    if cfg is None:
        return "the Slack configuration is unreadable"
    # The switch is opt-in (default off), so a LOST value reads off by itself. A
    # config FILE that could not be read whole (``config.local.json`` corrupt or
    # unreadable) or a malformed ``slack`` section can still have held an opt-OUT
    # shadowing an opt-in in the other file. The loader reports exactly that -- on
    # this snapshot's ``degraded_sections`` and in the process-wide record every
    # read writes (the loader's own, sticky until restart; nothing here adds to
    # it). Both are read: the live Slack config is a cached object a reload copies
    # fields onto, and it does not carry the degradation. A file torn under the
    # live watcher is this switch's own check (:func:`_torn_config_file`), so no
    # other gate moves.
    from kiro_crew.config.resolution import DEGRADED_WHOLE_CONFIG, observed_degraded_sections

    degraded = frozenset(getattr(cfg, "degraded_sections", None) or ()) | (
        observed_degraded_sections()
    )
    if DEGRADED_WHOLE_CONFIG in degraded or "slack" in degraded:
        return (
            "a config file or the slack section could not be read whole, so whether "
            "code-channel dispatch is turned off is unknown; fix the file and restart "
            "the gateway"
        )
    from kiro_crew.slack.code_channels.binding import code_channels_on, thread_conductor_on

    if thread:
        if not thread_conductor_on(cfg):
            return THREAD_SWITCH_OFF_REFUSAL
    elif not code_channels_on(cfg):
        return "Slack code channels are off"
    elif getattr(getattr(cfg, "slack", None), "code_channel_dispatch", False) is not True:
        return DISPATCH_OFF_REFUSAL
    if torn := _torn_config_file():
        return (
            f"{torn} could not be read whole (it was read mid-write, or is not a regular "
            "file), so whether code-channel dispatch is turned off is unknown; fix the "
            "file and restart the gateway"
        )
    return ""


# ── The judgement ──────────────────────────────────────────────────────────


def _audience_refusal(binding: Any, read: tuple[Any, str, str] | None) -> str:
    """Why the slot's outbound binding is not exactly the channel's own room."""
    if read is None:
        return "the session store is unreadable"
    mirror, slack_thread, slack_channel = read
    want = (binding.channel_id, binding.anchor_ts)
    rooms: list[tuple[str, str, str]] = []
    if mirror is not None:
        rooms.append(
            (
                str(getattr(mirror, "channel_type", "") or ""),
                _bare_channel(getattr(mirror, "channel_id", "")),
                str(getattr(mirror, "thread_id", "") or ""),
            )
        )
    if slack_thread:
        rooms.append((_SLACK, _bare_channel(slack_channel), slack_thread))
    if not rooms:
        return "the session is not linked to its code channel"
    if any(room != (_SLACK, *want) for room in rooms):
        return "the session also publishes somewhere other than its code channel"
    return ""


def _channel_state_refusal(binding: Any) -> str:
    """Archived (stamped, fenced or in Slack's fresh reading), Stop-fenced, workspace not admitted, or shared with another organisation."""
    try:
        from kiro_crew.slack.code_channels import audience, surface
        from kiro_crew.slack.code_channels.store import ROOM_IM
    except Exception:  # pragma: no cover
        return "the code-channel surface is unavailable"
    thread = getattr(binding, "thread", False) is True
    if thread and binding.ended_at:
        return THREAD_ENDED_REFUSAL
    if binding.archived_at or binding.channel_id in getattr(surface, "_archived_here", ()):
        return "the code channel is archived"
    if surface.channel_stopped(binding.channel_id):
        return "someone pressed Stop in the code channel"
    if not surface.workspace_admitted(binding.team_id):
        return "the code channel's Slack workspace is not admitted"
    # The judgement's own audit row (written off the loop) records this refusal.
    if surface.channel_policy_refusal(
        binding.channel_id,
        operation="slack.code_channel.dispatch",
        caller=binding.session_key,
        audit=False,
    ):
        return "the security policy does not admit the code channel"
    if thread:
        why = _thread_room_refusal(binding)
        if why or binding.room == ROOM_IM:
            # A DM is not a channel Slack can share out or archive: its room
            # clause is the whole of its audience check.
            return why
    shared = audience.channel_shared(binding.channel_id)
    archived = audience.channel_archived(binding.channel_id)
    if shared is None or archived is None:
        audience.refresh_soon(binding.channel_id)
        return AUDIENCE_UNREAD_REFUSAL
    if archived:
        # The same fresh reading: Slack archived it, possibly while the gateway
        # was offline, when no event reached this process to stamp it.
        return "the code channel is archived"
    if shared:
        return "the code channel is shared with another organisation (Slack Connect)"
    return ""


def _thread_room_refusal(binding: Any) -> str:
    """Why a Conductor thread's room is not admitted; ``""`` when it is.

    The room is the one the start recorded. A DM must be a DM id (Slack's ``D``
    prefix). A private channel must still read as private in Slack's fresh
    answer (a channel made public since the start is refused); an unknown
    reading starts a refresh and refuses. A public channel -- one recorded
    public, or a private one that now reads public -- is admitted only while
    ``slack.thread_conductor_public_channels`` is on, because every member of it
    reads what the thread shows.
    """
    from kiro_crew.slack.code_channels import audience
    from kiro_crew.slack.code_channels.binding import thread_public_rooms_on
    from kiro_crew.slack.code_channels.store import ROOM_IM, ROOM_PRIVATE, ROOM_PUBLIC

    room = str(getattr(binding, "room", "") or "")
    channel = str(binding.channel_id or "")
    if room == ROOM_IM:
        return "" if channel.startswith("D") else "the Conductor thread's DM is not a DM"
    try:
        public_ok = thread_public_rooms_on(_live_config())
    except Exception:
        public_ok = False
    if room == ROOM_PRIVATE:
        private = audience.channel_private(channel)
        if private is None:
            audience.refresh_soon(channel)
            return THREAD_PRIVACY_UNREAD_REFUSAL
        if private or public_ok:
            return ""
    elif room == ROOM_PUBLIC and public_ok:
        return ""
    elif room != ROOM_PUBLIC:
        return "the Conductor thread's room is not on record"
    return (
        "Conductor threads in public channels are off " "(slack.thread_conductor_public_channels)"
    )


def _publish_clauses(
    state: "DashboardState | Any", slot: Any, binding: Any
) -> tuple[str, dict[str, Any] | None]:
    """``(refusal, admission)``: may the channel receive what this slot reads, now?

    The switch, the channel's own state (archived, stopped, workspace, shared) and
    ONE read of the slot's outbound binding, which must name the channel's room
    and nothing else. The admission is built from that same read.
    """
    why = _switch_refusal(thread=getattr(binding, "thread", False) is True)
    why = why or _channel_state_refusal(binding)
    if why:
        return why, None
    sessions = getattr(state, "sessions", None)
    if getattr(sessions, "get_mirror_link", None) is None:
        return "the session store is unavailable", None
    try:
        key = slot_history_key(slot)
    except Exception:
        key = None
    if key is None:
        read = None
    else:
        # This runs on the event loop, and an off-loop writer can hold the session
        # map's lock through a disk write: only TRY it, and refuse while it is taken
        # rather than stall every task. Re-entrant, so the guarded reads inside
        # take the lock held here.
        from kiro_crew.session_map_store import _MAP_LOCK

        if not _MAP_LOCK.acquire(blocking=False):
            return SESSION_MAP_BUSY_REFUSAL, None
        try:
            read = _read_mirror_binding(sessions, key)
        finally:
            _MAP_LOCK.release()
    why = _audience_refusal(binding, read)
    if why or read is None:
        return why or "the session store is unreadable", None
    return "", _meta_from_probe(state, slot, _mirror_identity_of(read))


def _note_handoff_state(channel_id: str) -> None:
    """Show the owner the Turn-on-hand-off notice once per switch-off; no disk access.

    Off: one notice in the channel (deduplicated per channel until the switch is
    next seen on). On: forget, so a later switch-off notices afresh. Any other
    switch answer (config unreadable, code channels off, paths unchecked) leaves
    the record as it is.
    """
    try:
        from kiro_crew.slack.code_channels import handoff
    except Exception:  # pragma: no cover
        return
    switch = _switch_refusal()
    if switch == DISPATCH_OFF_REFUSAL:
        handoff.notice_soon(channel_id)
    elif not switch:
        handoff.forget(channel_id)


def judge_code_channel(
    state: "DashboardState | Any", slot: Any, *, operation: str
) -> CodeChannelVerdict:
    """Judge *slot* for *operation* against the exemption (see the module docstring).

    Every clause is a positive fact and the first that cannot be established is the
    refusal. The admission is built from the ONE read the audience clause judged,
    so the audience a gate records and the audience it validated are one row.
    Writes one SEL row per judgement of a code channel's session.
    """
    binding = code_channel_binding_of(state, slot)
    if binding is None:
        return _NOT_A_CODE_CHANNEL
    admission: dict[str, Any] | None = None
    if operation not in EXEMPT_TARGET_OPERATIONS | {CREATE_OPERATION, LEDGER_OPERATION}:
        why = f"a code channel's session may not use {operation or 'this verb'} on other sessions"
    else:
        why, admission = _publish_clauses(state, slot, binding)
        if getattr(binding, "thread", False) is not True:
            # The "Turn on helper agents" notice is a code channel's; a thread's
            # start already refused while its own switch was off.
            _note_handoff_state(binding.channel_id)
    if not why:
        why = _sender_refusal(slot, binding)
    verdict = CodeChannelVerdict(
        applies=True,
        refusal=why,
        channel_id=binding.channel_id,
        admission=admission if not why else None,
    )
    _audit_judgement(slot, operation, verdict)
    return verdict


# ── What may be published ──────────────────────────────────────────────────

#: Longest report-summary line a code channel may be shown.
PUBLISHED_SUMMARY_MAX = 140
#: Longest conductor-goal line a code channel may be shown.
PUBLISHED_GOAL_MAX = 200

#: Slack mention markup needs an angle bracket (``<@U..>``, ``<!here>``,
#: ``<!subteam^..>``, ``<#C..>``), so removing EVERY bracket defuses all of it --
#: including markup a deletion would reassemble from nested pieces
#: (``<<@U0X>!here>``), which removing whole matches cannot promise.
_ANGLE_BRACKETS = str.maketrans("", "", "<>\uff1c\uff1e\u2039\u203a")
#: The bare broadcast words, removed until none is left.
_BARE_PINGS = re.compile(r"@(?:channel|here|everyone)", re.IGNORECASE)


def _defuse(text: str) -> str:
    """*text* with no Slack mention markup left and no bare broadcast word, then
    redacted (credentials, exfiltration URLs) and whitespace-collapsed.

    Redaction runs LAST, on the final normalized text, so a credential or a
    credential-bearing URL that the defusing reassembled is still caught.
    """
    from kiro_crew.dashboard.chat_delivery import sanitize_outbound

    text = str(text or "").translate(_ANGLE_BRACKETS)
    while True:
        cleaned = _BARE_PINGS.sub("", text)
        if cleaned == text:
            break
        text = cleaned
    return " ".join(sanitize_outbound(" ".join(text.split())).split())


def _first_line(text: Any, limit: int) -> str:
    """*text*'s FIRST line only, defused and redacted (:func:`_defuse`), at most
    *limit* characters."""
    first = str(text or "").strip().splitlines()[0:1]
    line = _defuse(first[0] if first else "")
    if len(line) > limit:
        line = line[: limit - 1].rstrip() + "\u2026"
    return line


def published_summary(summary: Any) -> str:
    """A worker report summary as a code channel may show it: its first line,
    defused and redacted, at most :data:`PUBLISHED_SUMMARY_MAX` characters."""
    return _first_line(summary, PUBLISHED_SUMMARY_MAX)


def published_goal(goal: Any) -> str:
    """The conductor ledger's goal as a code channel may show it: its first line,
    defused and redacted, at most :data:`PUBLISHED_GOAL_MAX` characters. The goal
    restates the owner's own channel request, so it adds no audience."""
    return _first_line(goal, PUBLISHED_GOAL_MAX)


def published_state(item: Any, *, stale: bool = False) -> str:
    """One word for where an item stands, derived from its state and last report."""
    state = str(getattr(item, "state", "") or "open")
    if state != "open":
        return state
    if stale:
        return "stale"
    status = str(getattr(item, "status", "") or "")
    if status:
        return status
    return "dispatched" if getattr(item, "worker_session_key", None) else "unassigned"


def published_item_fields(item: Any, *, stale: bool = False) -> dict[str, Any]:
    """The ONLY item fields that may be published into a code channel.

    With :func:`published_goal` for the conductor's goal, this is the whole of
    the ledger-derived data a code channel may be shown. Per item: its title; a derived state word (:func:`published_state`); the
    worker's report summary, first line only (:func:`published_summary`); the
    ``branch`` artifact; the PR number and the CI state (the item's acceptance
    verdict). Plus the two handles the conductor needs to act on the item at all
    -- its id and its worker's session key, which names a session the conductor
    created. NEVER the acceptance bar, decision text, event tails, any other
    artifact, or transcript text.
    """
    artifacts = getattr(item, "artifacts", None) or {}
    branch = artifacts.get("branch") if isinstance(artifacts, dict) else None
    title = _defuse(str(getattr(item, "title", "") or ""))
    return {
        "item_id": str(getattr(item, "item_id", "") or ""),
        "title": title,
        "state": published_state(item, stale=stale),
        "summary": published_summary(getattr(item, "summary", "")),
        "branch": _defuse(branch) if isinstance(branch, str) and branch else None,
        "pr": getattr(item, "pr", None),
        "ci": getattr(item, "verdict", None),
        "worker_session_key": getattr(item, "worker_session_key", None),
    }


def _audit_judgement(slot: Any, operation: str, verdict: CodeChannelVerdict) -> None:
    """One SEL row per judgement, naming the code channel; never changes the answer."""
    slot_key = str(getattr(slot, "key", "") or "")

    def _write() -> None:
        sel().log_api_access(
            caller=slot_key or "unknown",
            operation="code_channel_dispatch_exemption",
            outcome="allowed" if not verdict.refusal else "denied",
            source="dashboard",
            resources=f"channel={verdict.channel_id} slot={slot_key} verb={operation}",
            error=verdict.refusal,
        )

    _sel_off_loop(_write, "code-channel exemption audit")


def admits(verdict: CodeChannelVerdict) -> bool:
    """The verdict applies to a code channel and admits."""
    return verdict.applies and not verdict.refusal


def withheld_clause(verdict: CodeChannelVerdict) -> str:
    """The text a refusal appends for a code channel's session (``""`` otherwise)."""
    if not verdict.applies or not verdict.refusal:
        return ""
    return f"; the code-channel exemption is withheld because {verdict.refusal}"


# ── A worker's state and its dashboard link ────────────────────────────────

#: What a code channel's conductor is told about handing off work and reporting on
#: it, seeded into the channel's session (``routing._seed_framing``) and repeated
#: on each ``session_create`` reply it gets. It answers "is it still running?" from
#: the state read, never by hedging about transcripts it cannot read. A stall wake
#: is checked the same way, from what IS readable here -- the worker's state, its
#: PR and CI on the forge, the ledger -- because a quiet worker may have finished
#: and only failed to report; the transcript verbs stay refused.
CONDUCTOR_GUIDANCE = (
    "Handing off work from this channel: create workers with session_create and "
    "leave the folder out -- they are filed beside you and nest under this session. "
    'To answer "is it still running?" or "how far along is it?", call '
    "session_status and answer from each worker's state and since_activity_s, e.g. "
    '"Fix #21964: working, last activity 40s ago", or "waiting on you: approve '
    'shell" when it shows pending_approval. Use its dashboard_link when you name a '
    "worker. A worker's transcript is not readable from a code channel, and you "
    "need not say so: its state is the answer. "
    "On a work-ledger wake with reason=stall, check before you nudge: session_status "
    "for the worker, work_ledger_read for its item, and on the forge gh pr list --head "
    "<branch> (the branch you gave it, or the one its report names; if you know none, "
    'gh pr list --state all --search "<issue number or item title>") and gh pr checks '
    "for any PR found. last_status=(none yet) and an empty pr or branch on the item "
    "only mean no report arrived, not that no PR exists: a quiet worker may have "
    "finished and failed to report. Then tell the person what you found, e.g. "
    "\"Fix #22452 (GitLab): PR #22488 is open, CI 62/85 passing; it couldn't send "
    'its report". Nudge it only if that leaves work undone. Never say '
    '"stopped without telling me why", and never write "PR: none yet" unless gh '
    "found none."
)

#: The verbs that would put another session's transcript into the channel. Never
#: admitted (:data:`EXEMPT_TARGET_OPERATIONS`); their refusal points at the state
#: the conductor MAY read instead, and at the worker's dashboard tab.
TRANSCRIPT_OPERATIONS: frozenset[str] = frozenset({"read", "summary"})

#: Text that must never appear in a link bound for a channel: a sign-in credential.
_CREDENTIAL_MARKERS = ("token=", "access_token", "auth=", "key=", "@")


def worker_dashboard_link(slot_key: str) -> str:
    """A link to *slot_key*'s dashboard tab for a code channel, or ``""``.

    Built server-side from the gateway's own origin (the configured dashboard URL,
    or the live tunnel when ``slack.use_tunnel_url`` opts in), the same shape and
    origin choice the Slack mirror uses for links that can reach a shared channel:
    a PATH link only, with no sign-in token, so opening it still meets the
    dashboard's own sign-in. Passed through the outbound credential/exfiltration
    filter like every other text bound for a channel, and dropped whole if that
    filter changes it or anything credential-shaped remains. No disk access.
    """
    if not slot_key:
        return ""
    try:
        from kiro_crew.dashboard.chat_backfill import session_deep_link
        from kiro_crew.dashboard.chat_delivery import sanitize_outbound
        from kiro_crew.dashboard.urls import tunnel_origin_if_opted_in

        cfg = _live_config()
        dashboard_url = str(getattr(getattr(cfg, "dashboard", None), "url", "") or "")
        use_tunnel = getattr(getattr(cfg, "slack", None), "use_tunnel_url", False) is True
        link = session_deep_link(
            dashboard_url, slot_key, tunnel_url=tunnel_origin_if_opted_in(use_tunnel)
        )
        if not link or sanitize_outbound(link) != link:
            return ""
    except Exception:  # pragma: no cover - no link rather than a broken one
        logger.debug("code-channel worker link unavailable", exc_info=True)
        return ""
    lowered = link.lower()
    if any(marker in lowered for marker in _CREDENTIAL_MARKERS):
        return ""
    return link


def transcript_read_hint(state: "DashboardState | Any", caller_slot: Any, target: str) -> str:
    """What a code channel's conductor may do instead of reading *target*'s transcript.

    Appended to the transcript-verb refusal. Names ``session_status`` (state only)
    and, when *target* is a session this conductor created, a dashboard link to it.
    A target that is not its own gets the same sentence with no link, so the
    refusal tells it nothing about other sessions.
    """
    hint = (
        "; a code channel may not read another session's transcript, so check the "
        "worker with session_status (working, idle, queued, waiting on an approval, "
        "closed or lost, and how long since its last activity)"
    )
    get_slot = getattr(state, "get_slot", None)
    worker = get_slot(target) if target and callable(get_slot) else None
    caller_key = str(getattr(caller_slot, "key", "") or "")
    own = (
        worker is not None
        and bool(caller_key)
        and str(getattr(worker, "_created_by", "") or "") == caller_key
    )
    link = worker_dashboard_link(str(worker.key)) if own and worker is not None else ""
    if link:
        return f"{hint}, or open it in the dashboard: {link}"
    return f"{hint}, or open it in the dashboard"
