"""Persistent session-to-kiro-cli mapping.

Stores ``session_map.json`` mapping session keys to kiro-cli session IDs,
with channel thread linkage (Slack legacy fields; other channels use the
generic ChannelLink mirror map) for bidirectional sync.
"""

from __future__ import annotations

import asyncio
import copy
import logging
import os  # noqa: F401
import threading
from collections import deque
from collections.abc import Callable
from pathlib import Path

from kiro_crew import session_map_links as _links
from kiro_crew import session_map_selection as _selection
from kiro_crew import session_map_sids as _sids
from kiro_crew import session_map_store as _store
from kiro_crew._facade_bindings import own_methods as _own_methods
from kiro_crew.acp.types import PROVIDER_LABEL_DEFAULT
from kiro_crew.atomic_write import replace_with_retry  # noqa: F401
from kiro_crew.config.paths import config_dir, kiro_sessions_dir
from kiro_crew.history_files import path_present
from kiro_crew.messaging.link import (  # noqa: F401
    SLACK_NAMESPACE,
    UNBIND_REASON_ENTRY_DELETED,
    UNBIND_REASON_PRUNED_STALE,
    UNBIND_REASON_SESSION_DESTROYED,
    UNBIND_REASON_UNSPECIFIED,
    UNBIND_REASONS,
    ChannelLink,
    binding_token,
    canonical_key,
    is_channel_session_key,
    legacy_dashboard_mirror_key,
    split_dm_session_key,
)
from kiro_crew.messaging.privacy_mode import PRIVACY_LRU_MAX, needs_tightening
from kiro_crew.sel import _infer_source, sel
from kiro_crew.session_map_links import ConversationOwnershipConflict  # noqa: F401
from kiro_crew.session_map_selection import AppConversationRefused  # noqa: F401
from kiro_crew.session_map_store import (  # noqa: F401
    _MAP_LOCK,
    _P,
    _R,
    GENERATION_FLOOR_FIELD,
    _guarded,
)
from kiro_crew.validation import bounded_session_id

logger = logging.getLogger(__name__)

# Public because another instance's map is read by file path, not through this
# class: :func:`kiro_crew.session_storage.cotenant_sids` opens the map belonging
# to a pod that shares the replay store. A second literal there would be a silent
# hazard rather than a duplicate — a rename would turn that read into "no file",
# which reads as "that instance owns nothing" and withdraws the protection.
SESSION_MAP_FILENAME = "session_map.json"

# Resolved per call, never captured at import: an import-time binding freezes
# the data home and defeats pod isolation, the lazy legacy-home migration and
# test isolation. The name below is an opt-in override (None = live home) so
# existing monkeypatch call sites keep working. See config.md "Data Home";
# dashboard/handlers/usage_store.py is the reference implementation.
_KIRO_SESSIONS_DIR: Path | None = None


def _kiro_sessions_dir() -> Path:
    """kiro-cli sessions directory, resolved against the live data home."""
    return _KIRO_SESSIONS_DIR if _KIRO_SESSIONS_DIR is not None else kiro_sessions_dir()


#: Below this many bytes a kiro-cli session's ``.jsonl`` holds no turn: the
#: conversation exists on disk but ``session/load`` has nothing to restore, so
#: :meth:`SessionMap.get` prunes the mapping rather than resume it. The ONE
#: definition of that bar, read only through :func:`_jsonl_holds_a_turn` -- by
#: :meth:`SessionMap.get`, which prunes on it, and by
#: :func:`session_files_resumable`, the whole-rule predicate a reader outside
#: this module asks -- so the two cannot drift.
_RESUMABLE_JSONL_MIN_BYTES = 10


def _jsonl_holds_a_turn(sessions_dir: Path, sid: str) -> bool:
    try:
        size = (sessions_dir / f"{sid}.jsonl").stat().st_size
    except FileNotFoundError:
        size = 0
    return size >= _RESUMABLE_JSONL_MIN_BYTES


def resume_decided_by_load(provider: str = "") -> bool:
    """Whether a sid mapped under *provider* is validated by ``session/load`` alone.

    True for a backend that records its own provider label: its transcripts are
    not at a path this process can stat, so :meth:`SessionMap.get` honours the
    unlanded marker for it and nothing else. The kiro-cli label (or no label)
    answers False: its ``.jsonl`` already shows whether a turn landed.
    """
    return (provider or PROVIDER_LABEL_DEFAULT) != PROVIDER_LABEL_DEFAULT


def session_files_resumable(sid: str, provider: str = "") -> bool:
    """Whether *sid*'s on-disk files still let ``session/load`` resume it.

    The same rule :meth:`SessionMap.get` applies before it hands a sid out, in
    one place so a second reader cannot drift from it. Only kiro-cli keeps
    transcripts at a flat path this process can stat -- the ``{sid}.json``
    present and the ``{sid}.jsonl`` holding at least one turn. For every other
    backend the sid's validity is decided by ``session/load`` itself, so this
    answers True and leaves the typed refusal to the resume. An absent
    provider label means kiro-cli.
    """
    if (provider or PROVIDER_LABEL_DEFAULT) != PROVIDER_LABEL_DEFAULT:
        return True
    if not sid:
        return False
    sessions_dir = _kiro_sessions_dir()
    return (sessions_dir / f"{sid}.json").exists() and _jsonl_holds_a_turn(sessions_dir, sid)


# Per-conversation flag recording a refusal of automatic origin mirroring. Named
# here rather than at the caller because it is an ON-DISK contract: the map
# persists it, so renaming the literal would silently re-enable mirroring for
# every conversation that had already turned it off.
MIRROR_OPT_OUT_FLAG = "mirror_opt_out"

#: Set on a conversation whose owning app was uninstalled: its next cold start must
#: start EMPTY. Clearing the sid alone stops the native resume and not the replay —
#: the transcript stays on disk by design, so ``build_session_replay`` would inject
#: the removed app's history into the first turn of the next installation under the
#: same slot key, which is the bug the pointer drop exists to prevent. Persisted
#: rather than in-memory because the two writers are different processes (the
#: gateway-less CLI has no live manager) and because a gateway restart between the
#: uninstall and the reinstall must not lose it. One-shot: consumed, and cleared as
#: it is consumed, by the first cold start that honours it.
SUPPRESS_REPLAY_FLAG = "suppress_replay"

#: Set on a conversation whose session started from a reset that replayed nothing:
#: its transcript still holds the rows the reset dropped, so background compaction
#: must not summarize them back in. Persisted so a gateway restart and a native
#: resume keep it; cleared by the next cold start that replays the transcript.
BG_COMPACTION_AFTER_RESET_FLAG = "bg_compaction_after_reset"

#: The on-disk copy of a session's post-compaction re-injection flag: a restart
#: drops the in-memory flag, and the resume that follows still owes the context
#: the compaction took. Cleared once the turn that consumed it lands, and when a
#: claim starts fresh.
COMPACTED_FLAG = "compacted_since_reinjection"

#: A context-cap trim made while the chat was idle still owes its seed to the next
#: cold start (``dashboard/chat_turn/context_cap.py``), which a restart can come
#: before. Written before the trim's teardown clears the session, so a restart keeps
#: it; cleared once a turn's provider keeps the seed, or a reset that replays nothing
#: drops it.
CONTEXT_CAP_SEED_FLAG = "context_cap_seed_owed"

#: The sid of a fresh native session that still owes its Kiro Crew history: the
#: session was mapped at creation, but no turn has delivered the history to it yet
#: (``SessionManager.mark_first_turn_history_owed`` writes it, the settle in
#: ``consume_first_turn_history_owed`` clears it). It is the on-disk copy of that
#: in-memory debt, because the debt itself is gone after a restart. kiro-cli needs
#: no copy: :meth:`SessionMap.get` already prunes a sid whose ``.jsonl`` holds no
#: turn. A backend whose transcript this process cannot stat would instead be
#: resumed, and a ``session/load`` that succeeds on the unused session hands the
#: next turn no history at all. So ``get`` refuses a sid named here, without
#: touching the entry. Scoped to the sid rather than a bare flag, so a
#: later mapping of a different sid can never inherit the verdict.
UNLANDED_SID_FIELD = "unlanded_sid"

#: The sid of a native session whose first turn left ``[AGENT SYSTEM PROMPT]`` to
#: its session head, the agent prompt the engine keeps in its first message
#: (``kiro_crew.session_head``). A resume that cannot re-apply
#: that head gets a first message rebuilt without the block, so the resumed turn
#: re-sends it while this names the mapped sid. Scoped to the sid, as
#: :data:`UNLANDED_SID_FIELD` is, so a later mapping never inherits it.
HEAD_SID_FIELD = "head_sid"

# Highest explicit DM generation acknowledged before its first provider turn:
# ``kiro_crew.session_map_store.GENERATION_FLOOR_FIELD``, which reads it too.

# A rewind's request that the key's next cold start fork the native session it
# discarded: ``{"sid": <source sid>, "message_id": <fork point>}``. It stands in
# for an empty ``sid``, so every write or clear of ``sid`` drops it.
NATIVE_FORK_FIELD = "native_fork"

#: The KAS local-memory mode the mapped sid's session was created under
#: (:mod:`kiro_crew.acp.kas_memory`). Carried beside ``provider`` and read for
#: the same kind of decision: KAS honours a session's stored memory record over
#: anything a ``session/load`` names, so a chat whose recorded mode reads the
#: host's memories its chat is not granted must stop resuming that session.
KAS_MEMORY_FIELD = "kas_memory"

# Flags that are durable SETTINGS rather than session-scoped state, and so keep
# their entry alive through :meth:`SessionMap.prune`. Membership is opt-in
# BECAUSE immortality has a cost: an entry that prune can never collect is a row
# the map carries forever, and every mutation rewrites the whole map.
# ``SUPPRESS_REPLAY_FLAG`` is durable for the reason the paragraph above gives, not
# as an exception to it: it is a decision about the key's NEXT cold start, written at
# a moment when there is no session at all, and ``prune`` deletes a sid-less entry
# that nothing holds back. Losing it there would lose it in precisely the case it
# exists for — clear the pointer, restart the gateway, reinstall — so the flag would
# be decorative. The forever-row cost does not apply to it either: the flag is
# ONE-SHOT, so the row it keeps alive is collectable again as soon as the first
# cold start consumes it. (The privacy flags below are retained on separate
# grounds and bounded by a count; their own comment says why.)
_DURABLE_FLAGS = frozenset({MIRROR_OPT_OUT_FLAG, SUPPRESS_REPLAY_FLAG})

# The ``!temporary`` / ``!incognito`` privacy modes, spelled exactly as
# ``messaging.privacy_mode`` names them (MODE_TEMPORARY / MODE_INCOGNITO; a test
# pins the two spellings together), strictest first (the ranking
# ``privacy_mode.strictest`` uses; pinned by the same test). A privacy flag
# keeps its entry through BOTH stale paths (``prune`` and the per-read repair
# clear only a dead ``sid``), and no collection step removes such a row
# either. The flag is a record the channel gates read: the sync gates restore
# the trackers from this map alone (``privacy_mode.hydrate``), the async
# inbound gates from this map AND the transcript header together
# (``privacy_mode.hydrate_inbound``, the stricter of the two standing). The
# header alone is not enough to retire a row on: a transcript can be deleted
# or recreated apart from its row, and the sync gates never read it -- so a
# row removed for any reason, however complete the header, can leave a gate
# reading the thread as persistent after the next restart: its turns persisted
# and agent memory writes admitted again.
# The transcript header (``memory_mode``, the field every memory reader refuses
# on) is still ENSURED for every flagged row whose transcript exists, off the
# event loop and off the map lock, by :meth:`SessionMap.stamp_privacy_headers`,
# which the startup path runs after ``prune`` (awaited in place by a blocking
# start, inside its scheduled task by a non-blocking one, so the callers that
# restart the pool live never wait on the sweep) -- a transcript read is disk
# I/O the loop must not pay and the lock must not be held across (see the class
# docstring). The retained rows are bounded by a COUNT, and the bound is held
# by refusing, never by evicting: a NEW privacy flag past ``PRIVACY_ROW_CAP``
# is refused fail-closed (``set_flag`` raises :class:`PrivacyRowRefused`; the
# modifier tells the user the message was not processed), while every row
# already retained stays -- evicting one would run that thread as persistent,
# the leak the flag closes. A row's removal is a privacy leak, not
# housekeeping, and nothing here performs one.
_PRIVACY_STRICTNESS = ("temporary", "incognito")

#: How many privacy-flagged rows the map RETAINS -- the same bound the
#: process-local trackers already hold (``privacy_mode.PRIVACY_LRU_MAX``,
#: least-recently-marked eviction there), because the trackers hydrate from
#: these rows: a row past their bound would be one no tracker could carry
#: anyway. Reached, the bound REFUSES the next new flag rather than evicting a
#: row (see the module comment above). One small row each, so the cap is a
#: few megabytes of map at most, not a constraint an install meets in use.
PRIVACY_ROW_CAP = PRIVACY_LRU_MAX
#: The longest session key a privacy row is retained for. The map had no key
#: bound; this one is enforced at the same gate as the cap, and it is generous:
#: every channel key is under a hundred characters, and the transcript's
#: filename (``history._safe_key(key) + ".jsonl"``, plus its ``.lock`` sidecar)
#: has to fit the 255-byte name limit every filesystem shares, so a key past this
#: has no transcript to protect.
PRIVACY_ROW_KEY_MAX = 200


class PrivacyRowRefused(ValueError):
    """The map refused to retain a privacy row for *key* -- fail-closed.

    ``reason`` is ``"limit"`` (``PRIVACY_ROW_CAP`` rows already retained) or
    ``"key_too_long"`` (over ``PRIVACY_ROW_KEY_MAX``). Raised by :meth:`SessionMap.set_flag`
    before anything is written; ``privacy_mode.apply_mode`` turns it into the
    user-facing refusal and its audit record.
    """

    def __init__(self, key: str, reason: str) -> None:
        super().__init__(f"privacy row refused for {key[:80]!r}: {reason}")
        self.key = key
        self.reason = reason


# How long a deferred flush waits before serializing, so a burst of mutations
# (a subagent wave calling ``set`` once per spawn) collapses into one write
# instead of one write per mutation. Small on purpose: the window is also how
# much recent state a crash can lose (the file stays a well-formed OLDER map —
# see ``_write_payload``'s tmp+rename), and durability-critical points force
# the write through :meth:`SessionMap.flush` rather than waiting it out.
_FLUSH_DEBOUNCE_SECS = 0.05


def _has_durable_flag(entry: dict) -> bool:
    """True iff *entry* carries a durable SETTING (:data:`_DURABLE_FLAGS`)."""
    flags = entry.get("flags")
    if not isinstance(flags, dict):
        return False
    return any(flags.get(name) for name in _DURABLE_FLAGS)


def _privacy_flags_on(entry: dict) -> list[str]:
    """The privacy flags *entry* carries, strictest first (``[]`` for none)."""
    flags = entry.get("flags")
    if not isinstance(flags, dict):
        return []
    return [name for name in _PRIVACY_STRICTNESS if flags.get(name)]


def _header_records_privacy_mode(key: str, flagged: list[str]) -> bool:
    """True iff *key*'s transcript header carries a mode at least as strict as *flagged*.

    The header (``memory_mode``, the field every memory reader refuses on, and
    the durable record the channel gate will read once it stops hydrating from
    the map alone) is ENSURED here, not merely read: a thread flagged before the
    modifier stamped headers has the mode in its map row alone, so the mode is
    copied into an EXISTING transcript's header first (``update_metadata_if``,
    tighten-only, ``require_existing`` -- this must never create a transcript),
    and only then is the header consulted. A transcript that does not exist, or
    a legacy message-first one (a first line that is valid JSON but not a header,
    which no writer can stamp), answers False. An EXISTING transcript whose
    header is still weaker than the flag after the write -- the write raised (an
    I/O error, a lock timeout), was deferred on a read that failed and then
    recovered, or did not land -- RAISES instead: it is a repair still owed, and
    a ``False`` would read as "nothing to repair", letting the sweep report the
    header recorded with an unrestricted header left behind. The answer
    decides nothing about the map row -- no privacy row is removed on it (see
    :func:`_keeps_entry`) -- it is the count :meth:`SessionMap.stamp_privacy_headers`
    reports.

    Disk I/O on purpose kept out of every guarded method: call it from a worker
    thread with no map lock held (:meth:`SessionMap.stamp_privacy_headers`).
    """
    if not flagged:
        return False
    # Call-time import, like ``channel_key_for_stem``'s ``_safe_key`` below, and
    # for weight rather than a cycle (there is none: nothing in ``history``'s
    # import graph imports this module). ``kiro_crew.history`` is the memory
    # facade -- the consolidator, skills, the vector-memory constants ride in
    # with it -- and this module is a leaf of the session layer: ``import
    # kiro_crew.session`` loads 519 modules without it and 1006 with it
    # (measured), for every process that needs sessions and no memory.
    from kiro_crew.history import ConversationLog, transcript_privacy_mode

    mode = flagged[0]

    def _tighten_only(metadata: dict) -> bool:
        # Normalized first: a raw ``Temporary`` would compare as unknown, and an
        # incognito stamp would then overwrite the stricter mode. No write at
        # all when the header already records the mode -- this runs for every
        # flagged row on every boot.
        return needs_tightening(transcript_privacy_mode(metadata.get("memory_mode")), mode)

    log = ConversationLog()
    log.update_metadata_if(key, {"memory_mode": mode}, _tighten_only, require_existing=True)
    metadata = log.get_metadata(key)
    header_mode = transcript_privacy_mode(metadata.get("memory_mode"))
    # ``_PRIVACY_STRICTNESS`` is strictest first: the header is enough iff it is
    # at least as strict as the strictest flag the entry carries.
    if header_mode and _PRIVACY_STRICTNESS.index(header_mode) <= _PRIVACY_STRICTNESS.index(mode):
        return True
    if log.mtime_of(key) is None:
        return False  # no transcript: nothing to stamp, and nothing to serve
    metadata, readable = log.get_metadata_status(key)
    if readable and metadata.get("_type") != "metadata":
        # A legacy message-first transcript: its first line is valid JSON but
        # not a header, which every line writer leaves as it is, so no retry
        # can ever stamp it.
        return False
    # An existing transcript whose header is still weaker than its flag after
    # the tighten-only write -- the write was deferred on a read that failed and
    # then recovered, or did not land. A repair still owed, never "done".
    raise OSError(
        f"the transcript header of {key!r} records {header_mode or 'no mode'!r}, "
        f"weaker than its {mode!r} flag"
    )


def _survives_prune(entry: dict) -> bool:
    """True iff *entry* holds state that must outlive its native session.

    Durable settings, an explicit generation floor, and channel bindings all
    outlive a provider session. The generation floor prevents a restart from
    reusing a history key after ``/new`` was acknowledged before the first turn.
    ``OWN_MIRROR_ONLY_FIELD`` replaces a binding that kept the entry just the same.
    Entry-only, no I/O; :func:`_keeps_entry` adds the privacy-flag rule.
    """
    floor = entry.get(GENERATION_FLOOR_FIELD)
    has_generation_floor = isinstance(floor, int) and not isinstance(floor, bool) and floor > 0
    return bool(
        _has_durable_flag(entry)
        or has_generation_floor
        or entry.get("slack_thread_ts")
        or entry.get("mirror")
        or entry.get(_links.OWN_MIRROR_ONLY_FIELD)
    )


def _keeps_entry(entry: dict) -> bool:
    """The one predicate both stale paths ask: keep *entry* (clearing only its ``sid``)?

    :func:`_survives_prune` for the durable reasons, plus a privacy flag, which
    keeps the entry for as long as the flag is on: it is the record the
    channel's inbound gate hydrates from, so no stale path and no startup step
    removes the row (the module comment above ``_PRIVACY_STRICTNESS`` says why,
    and which separate change would let one go: a header-reading gate on the
    inbound path -- kirodotdev/KiroCrew#13218 -- after which a flagged row whose
    transcript header carries the mode can be collected again). Kept rows are
    bounded at ``PRIVACY_ROW_CAP`` by REFUSING the next new flag
    (:meth:`SessionMap.set_flag`), never by evicting one here. No I/O: this runs
    under the map lock, on the event loop.
    """
    return _survives_prune(entry) or bool(_privacy_flags_on(entry))


def _stash_and_clear_sid(entry: dict) -> bool:
    """Drop *entry*'s session pointer and metadata. True if either changed.

    One definition for every path that empties ``sid`` in place, because the
    three that existed disagreed and the disagreement was reachable: a provider
    switch stashed the id it dropped, while both stale paths -- the startup
    prune and the per-read repair -- dropped theirs and left an OLDER id
    standing in ``discarded_sid``. A history reader then answered that older id
    as the key's last store, citing a predecessor two links back and orphaning
    the one between them. Which path emptied the field is not a distinction any
    reader of it can use, so the field cannot be written by only some of them.

    The KAS memory mode describes only the mapped SID, so it is dropped with
    the pointer. A pending native fork is dropped too, even with no ``sid`` to
    stash: it would otherwise restore a conversation the caller has just
    cleared.
    """
    fork_dropped = entry.pop(NATIVE_FORK_FIELD, None) is not None
    mode_dropped = entry.pop(KAS_MEMORY_FIELD, None) is not None
    sid = entry.get("sid")
    if not sid:
        return fork_dropped or mode_dropped
    entry["discarded_sid"] = sid
    entry["sid"] = ""
    return True


# The callable shape a lost-binding announcement is delivered through:
# ``(session_key, link, reason)``.
UnbindListener = Callable[[str, ChannelLink, str], None]

# Announces a lost inbound binding to the channel that lost it. Registered by the
# gateway, because reaching a channel means resolving a transport and SessionMap is
# the synchronous store every surface sits on. MODULE-level for the same reason as
# :data:`_MAP_LOCK`: a clearing call site may hold a throwaway ``SessionMap()``, and
# a per-instance listener would leave those removals unannounced.
_UNBIND_LISTENER: UnbindListener | None = None

# The callable shape a COMMITTED channel binding is announced through: ``(session_key,)``.
# Deliberately carries only the key: the sink resolves the session itself, because what
# it records is a property of that session rather than of the link.
BindListener = Callable[[str], None]

# Announces that a session's conversation is now published to a channel. Registered by
# the gateway, which is the only layer that can see a session's memory mode and owning
# app -- this store sees the binding and nothing else about the session. MODULE-level
# for the same reason as :data:`_UNBIND_LISTENER`: a binding call site may hold a
# throwaway ``SessionMap()``, and a per-instance listener would leave those
# announcements unmade.
#
# It exists because the crew log records a session's CLASS, and a reader deciding
# whether another session may read that log asks about the whole life of the log rather
# than about now. Sampling the class at each turn's start misses a link that commits
# and is removed inside ONE turn, and content authored through it is in the log with no
# record that it was published. Announcing the commit is what closes that: the record
# is written when the fact becomes true, not when someone next looks.
_BIND_LISTENER: BindListener | None = None


def _normalize_unbind_reason(reason: str) -> str:
    """Constrain *reason* to the audited vocabulary.

    The runtime guard behind :data:`~kiro_crew.messaging.link.UNBIND_REASONS`. An
    unexpected value would add an unbounded SEL dimension and reach the notice's
    phrasing map as a miss, so it is recorded as ``unspecified`` and the WARNING
    names the call site that needs threading.
    """
    if reason in UNBIND_REASONS:
        return reason
    logger.warning(
        "unknown inbound-unbind reason %r; recording as %r",
        reason,
        UNBIND_REASON_UNSPECIFIED,
    )
    return UNBIND_REASON_UNSPECIFIED


def set_unbind_listener(callback: UnbindListener | None) -> None:
    """Register (or clear, with None) the sink for inbound-binding removals.

    Invoked as ``callback(session_key, link, reason)`` after the binding is gone
    and persisted, so the callback observes a committed removal. Best-effort by
    contract: it is called inside the map lock on a synchronous path, so it must
    not block, and an exception it raises is swallowed — a broken notifier cannot
    fail the unlink that provoked it. Suppression by reason belongs to the
    callback, since only it knows what the user has already been told.
    """
    global _UNBIND_LISTENER
    _UNBIND_LISTENER = callback


def set_bind_listener(callback: BindListener | None) -> None:
    """Register (or clear, with None) the sink for COMMITTED channel bindings.

    Invoked as ``callback(session_key)`` once the IN-MEMORY binding is committed and
    while the map lock is still held, which is what makes it precede any traffic: routing
    an inbound message reads this map, so no message can be attributed to the session
    before the announcement has been made. The guarantee rests on that in-memory commit
    ALONE, and deliberately so: the ordering that matters is against readers of the map,
    and they read the dict, not the file. Where the file write has reached by then varies
    by context and is not part of the guarantee -- on a thread running an event loop it is
    only queued, while a caller with no running loop (CLI, tests, worker threads) has
    already written it inline. A sink that waited for the disk would hold the lock across
    a write on the one path that must not pay for it, without buying any ordering the
    in-memory commit does not already give.

    Best-effort at the call site, on the same contract as its unbind sibling -- it runs
    on a synchronous path, so it must not block, and an exception it raises is
    swallowed rather than failing the bind. That is safe here only because the thing it
    records is fail-closed at the far end: the record is handed to the crew log's
    writer without waiting, and a write the writer permanently loses is itself recorded,
    which the class fold reads as a hole and a cross-session read refuses on. So a lost
    announcement costs a refusal, never a silent grant.
    """
    global _BIND_LISTENER
    _BIND_LISTENER = callback


class SessionMap:
    """Persistent mapping of session_key → kiro-cli session ID.

    Stored as ``~/.kiro/crew/session_map.json``. Atomic write via tmp+rename.
    Only used for long-lived conversational sessions (channel DMs, dashboard).
    Stateless sessions (cron, subagent, taskrunner) are excluded.

    Each entry is a dict with keys: ``sid``, ``slack_thread_ts``, ``slack_channel_id``.
    A reverse index ``_thread_to_session`` maps Slack thread_ts → session_key
    for bidirectional sync lookups.

    THREADING CONTRACT
    ------------------
    Every mutation rewrites the WHOLE map from ``_data``, so a read-modify-write
    is only atomic if nothing else touches the structure in between. Three rules
    hold that together; the first two are enforced, the third cannot be:

    1. **Any thread may call this class.** :data:`_MAP_LOCK` (module-level,
       reentrant) guards every method that mutates the map, iterates it, or
       reads several fields as one unit. Single-key probes (``get_cwd``,
       ``get_flag``, ``get_session_for_thread``, …) are lock-free on purpose:
       one ``dict.get`` cannot observe a half-applied write, and taking the lock
       for them would put the map's cheapest reads — including the one on every
       inbound Slack reply — behind its most expensive write. What that costs is
       a rule for the WRITERS: a structure a lock-free reader looks at is
       replaced by rebinding a finished copy, never cleared and refilled in
       place (see :meth:`_rebuild_thread_index`). The binding reads
       ``get_mirror_link`` and ``get_slack_link`` are lock-free too, because the
       containment probe runs them on the event loop for every queued delivery:
       each reads one copy of a row, and the writers change those rows in an
       order that never shows half of one binding and half of another (see
       ``session_map_links._mirror_row`` and ``get_slack_link``). A lock-free
       read, on any thread, can land in the middle of a ``batched_save`` and see
       a state the batch passes through (one key changed and another not yet, or
       a row cleared before it is set again); a caller that needs a batch's keys
       as one state holds :data:`_MAP_LOCK` itself.

       Because a caller can now WAIT, what may be held under the lock is
       bounded: **no guarded method reads or parses the map file.** The longest
       hold is one whole-map write (0.77 ms at today's size) plus, in ``get`` and
       ``prune``, a session-file stat per entry — costs the event loop already
       paid inline before this lock existed. Loading a file into a fresh
       instance is the one unbounded step, and :meth:`_load` is deliberately
       unguarded so a worker-thread construction cannot stall the loop behind
       its disk read.

    2. **A multi-mutation sequence must say so.** Two locked calls are two
       critical sections, and another thread's write can land between them and
       be lost by the second one's whole-map rewrite. :meth:`batched_save` holds
       the lock across the block, making the sequence one critical section AND
       one write. Related mutations belong inside it — never merely adjacent.
       It MUST NOT be held across an ``await``: the lock is per-thread
       reentrant, so an await inside a batch lets another coroutine on the same
       loop walk straight into the block, while a worker thread waiting on the
       lock stalls until the await returns. ``test_session_map_locking.py``
       ratchets this against the whole tree.

    3. **Writes go through the LIVE map.** The lock orders access to the
       structure; it cannot reconcile two instances that loaded ``_data``
       independently, because the loser's rewrite is a whole-file write of a
       stale snapshot. A throwaway ``SessionMap()`` is therefore READ-ONLY —
       see ``session_transfer._join_layer_b`` for what a detached write costs.

    On the event loop, a mutation does not pay the disk write inline: it marks
    the map dirty and a debounced flush task serializes UNDER the lock into an
    immutable payload, then writes tmp+rename in a worker thread — ``_data``
    never crosses the thread boundary, and the lock is never held across the
    await (the ratchet in ``test_session_map_locking.py`` checks that). Off the
    loop (CLI, tests, worker threads) writes stay inline and synchronous.
    :meth:`flush` (sync) and :meth:`aflush` (awaited) are the deterministic
    durability points; losing a pending flush leaves a well-formed OLDER file,
    never a truncated one. The lock is what
    makes the offload safe at all — before it, offloading a single write made
    the map racy instead of non-blocking.

    SCOPE: the lock is in-PROCESS. Two gateways writing one map file would still
    lose updates, and nothing here changes that — the data-home singleton is what
    keeps that from happening. ``history.ConversationLog._locked`` is the
    cross-process, off-loop-enforcing primitive; this is deliberately not it.
    """

    def __init__(self) -> None:
        self._path = config_dir() / SESSION_MAP_FILENAME
        self._data: dict[str, dict] = {}  # key → {"sid", "slack_thread_ts", "slack_channel_id"}
        self._thread_to_session: dict[str, str] = {}  # slack_thread_ts → session_key
        self._batch_depth = 0
        self._batch_dirty = False
        # Strong references to in-flight audit writes, so an executor Future is not
        # collected before its result is consumed. Discarded on completion.
        self._audit_futures: set["asyncio.Future[None]"] = set()
        # Deferred-flush state (all mutated under _MAP_LOCK). ``_dirty`` records
        # that in-memory state is ahead of the file; ``_flush_task`` is the one
        # loop task owed for it. ``_snapshot_seq`` tickets each serialized
        # snapshot and ``_written_seq`` (guarded by ``_io_lock``, not _MAP_LOCK)
        # refuses a STALE payload: an in-flight thread write racing a forced
        # inline write must not land an older map over a newer one. Keeping the
        # worker's write off _MAP_LOCK is what keeps loop-side MUTATIONS from
        # waiting on its disk I/O; the inline write paths (batch exit, flush,
        # load-time migration) do queue behind it on _io_lock — they already
        # paid an inline write before deferral existed, so that wait replaces
        # like with like.
        self._dirty = False
        self._flush_task: asyncio.Task[None] | None = None
        self._snapshot_seq = 0
        self._written_seq = 0
        # Producers append under _MAP_LOCK before saving. The writer drains
        # under _io_lock, so neither side needs to take the other lock.
        # The last field names the transcripts a removal is for (``own_history_delete``).
        self._pending_deletes: deque[tuple[int, str, ChannelLink | None, str, set[str]]] = deque()
        # The newest ticket whose bytes were synced; behind _written_seq after an inline write.
        self._synced_seq = 0
        # The ticket of the last write made under _MAP_LOCK, which skips the disk sync.
        self._inline_seq = 0
        self._io_lock = threading.Lock()
        # Set by ``_load`` when the file exists but could not be read; while set
        # ``_write_payload`` raises, so the unread map on disk is never replaced.
        # ``_reread_after_failed_load`` may clear it; its one attempt is this task.
        self._load_failed = False
        self._reread_task: asyncio.Task[None] | None = None
        # Set by ``_load`` when the file exists but is not usable JSON; the first
        # ``_write_payload`` moves it to ``<name>.corrupt-<utc>`` and clears it.
        self._set_aside_owed = False
        # Moved by ``_touch`` after every mutation (see ``mutation_generation``).
        self._mutation_gen = 0
        # Stored keys whose app-owner claim is not on disk yet (``session_map_selection``).
        self._pending_owner_claims: set[str] = set()
        # Slack links written with the next flush and read by no one until then:
        # key -> (thread_ts, channel_id, nonce) (``session_map_links.stage_slack_link``).
        self._staged_slack_links: dict[str, tuple[str, str, str]] = {}
        self._load()

    def pending_history_deletes(self) -> tuple[str, ...]:
        """What still needs a durable write to lose its channel link: each removed row's key,
        and the transcripts it was removed for (:meth:`own_history_delete`)."""
        return tuple(
            name
            for _, key, _, _, transcripts in self._pending_deletes.copy()
            for name in (key, *transcripts)
        )

    def own_history_delete(self, key: str, transcript: str) -> None:
        """Record that the removal owed for row *key* is part of deleting *transcript*.

        For a chat whose row is not spelled like its transcript: a repeat of that delete,
        with the chat gone, can only name the transcript. Lives as long as the removal.
        Takes no lock, like :meth:`pending_history_deletes`: the delete routes call it on
        the event loop, where a writer holding the map would stall every task.
        """
        key = canonical_key(key)
        for _, row_key, _, _, transcripts in self._pending_deletes.copy():
            if row_key == key:
                transcripts.add(transcript)

    def mutation_generation(self) -> int:
        """A counter that moves after every in-memory mutation of this map.

        Every write to ``_data`` or ``_thread_to_session`` is followed by
        ``_save()`` or, for the writes that persist nothing, ``_touch()``; both
        move it (``test_session_map_bindings`` checks every mutator for one of
        the two). So a reader that records the value BEFORE reading the map and
        finds it unchanged later knows nothing it read has changed since. The
        slots projection keys its per-slot channel-link rows on it. Read without
        the lock: an int read is atomic, and a bump racing the read only costs
        that reader one recompute.
        """
        return self._mutation_gen

    def _touch(self) -> None:
        """Move :meth:`mutation_generation` after a write that is not saved."""
        self._mutation_gen += 1

    async def _flush_async(self) -> None:
        """Debounce, serialize under the lock, write off the loop; repeat.

        Loops because coalescing must not lose the last write: a mutation that
        lands while ``to_thread`` is writing re-marks dirty, and the next
        iteration picks it up. Exits only via :meth:`_take_pending_snapshot`
        observing a clean map (which retires the task under the lock).

        The lock is NEVER held across an await — serialization happens inside
        the guarded helpers, the write happens off-lock in a worker thread.
        Cancellation re-owes any claimed-but-unwritten snapshot and does NOT
        write (a cancellation handler that did disk I/O on the loop would hold
        up the very teardown that cancelled it): pending state is landed by the
        shutdown path awaiting :meth:`aflush`, or rescheduled by the next
        mutation. A task cancelled before its first step never runs this body
        at all — the same two nets cover it, because nothing here consumed the
        dirty mark. A write failure restores the mark and retires the task so
        a later mutation retries.
        """
        try:
            while True:
                await asyncio.sleep(_FLUSH_DEBOUNCE_SECS)
                await self._reread_after_failed_load()
                snapshot = await _store.when_map_available(self._take_pending_snapshot)
                if snapshot is None:
                    return
                payload, seq = snapshot
                await asyncio.to_thread(self._write_payload, payload, seq)
        except asyncio.CancelledError:
            await _store.when_map_available(self._restore_dirty)
            raise
        except Exception:
            logger.exception("Deferred session-map flush failed; will retry on next mutation")
            await _store.when_map_available(self._restore_dirty)

    def _resolve_alias(self, key: str) -> "tuple[str, dict | None]":
        """Resolve *key* through the map's alias folds; return (matched_key, entry).

        The ONE place the key-alias rules live, shared by the pruning
        :meth:`get` and the read-only :meth:`has_hint` so they cannot drift:
        1. exact key;
        2. bidirectional bare <-> ``slack:`` shim (a not-yet-updated caller
           may pass a bare thread_ts; resolve to the namespaced entry);
        3. dashboard history round-trip (``dashboard:dashboard_X`` -> the
           original ``dashboard:X`` written via ``_safe_key``).
        Pure lookup: no disk I/O, no pruning, no save.
        """
        entry = self._data.get(key)
        if not entry:
            canon = canonical_key(key)
            if canon != key:
                entry = self._data.get(canon)
                if entry:
                    key = canon
        if not entry and key.startswith("dashboard:dashboard_"):
            canonical = "dashboard:" + key[len("dashboard:dashboard_") :]
            entry = self._data.get(canonical)
            if entry:
                key = canonical
        return key, entry

    @_guarded
    def get(self, key: str) -> str | None:
        """Return kiro-cli session ID if mapping exists and .json file is present.

        Handles the dashboard history key round-trip: the original session key
        ``dashboard:chat-1-xxx`` becomes ``dashboard_chat-1-xxx`` on disk (via
        ``_safe_key``), and when resumed from history the slot name becomes
        ``dashboard_chat-1-xxx``, producing session key
        ``dashboard:dashboard_chat-1-xxx``.  We try the canonical form too.
        """
        matched_key, entry = self._resolve_alias(key)
        if not entry:
            return None
        sid = entry["sid"]
        # Only kiro-cli keeps transcripts at a flat path this process can stat.
        # For every other backend the sid's validity is decided by session/load
        # itself, so skip the file check rather than pruning a live session.
        # An absent label means kiro-cli, so normalize before comparing.
        if resume_decided_by_load(entry.get("provider") or ""):
            # The one thing this process does know about such a sid: whether a
            # turn ever delivered its history (:data:`UNLANDED_SID_FIELD`). One
            # that never did is refused, so the next cold start replays the
            # conversation instead of loading an empty native session. The entry
            # is left as it is: ``get`` also runs while that session is still
            # live (an export resolving the sid mid-turn), and repairing the entry
            # there would drop the marker that ``close_all``'s write-back of the
            # same sid relies on to keep refusing it after a restart.
            if sid and entry.get(UNLANDED_SID_FIELD) == sid:
                logger.info("Session %s never landed its history — not resuming %s", sid, key)
                return None
            return sid
        sessions_dir = _kiro_sessions_dir()
        try:
            present = bool(sid) and path_present(sessions_dir / f"{sid}.json")
            holds_a_turn = present and _jsonl_holds_a_turn(sessions_dir, sid)
        except (OSError, ValueError):
            # Not known to be gone, so the row stays. The sid is handed out, because
            # ``None`` starts a new session whose sid then replaces this one.
            logger.warning("Could not check session %s; keeping it for %s", sid, key, exc_info=True)
            return sid
        if holds_a_turn:
            return sid
        if present:
            logger.info("Session %s has empty JSONL — pruning stale entry for %s", sid, key)
        if sid:
            self._repair_or_remove_stale(matched_key)
        return None

    @_guarded
    def _repair_or_remove_stale(self, key: str) -> None:
        """Drop a stale entry, or clear only its ``sid`` when state must outlive it.

        Asks :func:`_keeps_entry`, the same predicate :meth:`prune` uses, so
        the two stale paths cannot disagree: an entry carrying a channel binding,
        a durable flag or a privacy flag keeps the entry and loses only the dead
        ``sid`` (a privacy-flagged entry is never removed by any path -- see
        :func:`_keeps_entry` -- and this one never reads a transcript). The
        binding is the conversation's identity — deleting it here would strand the
        channel. No inbound-unbind audit or notice fires on the repair branch,
        because no binding was removed; the removal branch reaches an entry that
        holds none.
        """
        entry = self._data.get(key)
        if entry is not None and _keeps_entry(entry):
            if _stash_and_clear_sid(entry):
                self._save()
            return
        self._remove_entry(key, reason=UNBIND_REASON_ENTRY_DELETED)

    def has_hint(self, key: str) -> bool:
        """Read-only, in-memory probe: does an entry exist for *key*?

        Unlike :meth:`get`, this never touches disk and never mutates the map
        (no stale-entry pruning, no ``_save``), so it is safe to call from the
        event loop and carries no cross-thread hazard. It can return a false
        positive for an entry whose session files are gone — callers that act
        on the hint must treat the pruning :meth:`get` inside the actual
        resume path as the authority and tolerate the resume falling back.
        Alias folding is shared with :meth:`get` via ``_resolve_alias``.
        """
        return self._resolve_alias(key)[1] is not None

    def has_sid(self, key: str) -> bool:
        """Read-only, in-memory probe: does *key*'s entry hold a ``sid``?

        Unlike :meth:`has_hint`, an entry alone does not count, and unlike
        :meth:`mapped_sid`, a ``discarded_sid`` does not either: a discarded
        conversation keeps its entry and names the dropped id. No disk and no
        prune, so it is safe inside a lock hold on the event loop.
        """
        entry = self._resolve_alias(key)[1]
        return bool(entry and entry.get("sid"))

    def may_resume(self, key: str) -> bool:
        """Read-only, in-memory: is there a ``sid`` for *key* that :meth:`get` may resume?

        :meth:`get` without its look at the transcript files and without its prune, so it
        is safe on the event loop and can say yes where :meth:`get` then says no. A sid
        that never landed its history (:data:`UNLANDED_SID_FIELD`) is a no.
        """
        entry = self._resolve_alias(key)[1] or {}
        sid = entry.get("sid")
        return bool(sid) and entry.get(UNLANDED_SID_FIELD) != sid

    def mapped_sid(self, key: str) -> str:
        """Read-only, in-memory: the session ID *key* maps to, or ``""``.

        The value half of :meth:`has_hint`, and undecorated for the same reason:
        one dict lookup through the shared alias fold, no disk and no mutation,
        so it is safe on the event loop and carries no cross-thread hazard.

        It answers a question :meth:`get` deliberately does not. ``get`` asks
        "can this ID still be resumed", which is why it stats the transcript and
        PRUNES the entry when that file is gone or empty. A caller recording
        HISTORY wants the opposite: the ID this key was last serving, whether or
        not a resume would now succeed. Routing such a caller through ``get``
        loses the ID exactly when the two stores disagree -- a crew log unit can
        outlive a truncated ACP transcript -- and mutates the map as a side
        effect of being asked to describe it.

        So this is not an alternative spelling of ``get``: a caller deciding
        whether to RESUME must still use ``get``, whose file check is the whole
        point, and must not treat a value from here as a resumable session.

        A sid that was emptied in place still answers, from ``discarded_sid``.
        Three paths empty it and all three record what they dropped, through
        :func:`_stash_and_clear_sid`: the provider switch, the poisoned
        conversation discard, and the two stale paths whose transcript went
        missing. For the resume question an emptied sid IS the answer, which is
        why ``get`` must not see the stash. For the history question it is not:
        the emptied id is exactly "the ID this key was last serving", so reading
        ``sid`` alone would report a key that has served a session all day as
        having served none, and a successor would cite no predecessor at all.
        Recording it on only some of those paths is worse than recording it on
        none, because the field then holds a genuine id that is not the latest
        one, and a successor cites a predecessor two links back.
        """
        entry = self._resolve_alias(key)[1]
        if not entry:
            return ""
        sid = entry.get("sid")
        if isinstance(sid, str) and sid:
            return bounded_session_id(sid) or ""
        # `or ""` rather than a second bounding helper: this reader's callers want
        # "no id" as the empty string, and the shared bound answers None. Spelling
        # the sentinel at the call site keeps one definition of the bound, which is
        # what the two private copies that preceded it could not do -- they had
        # already diverged on exactly this sentinel.
        return bounded_session_id(entry.get("discarded_sid")) or ""

    def _note_bind(self, key: str) -> None:
        """Announce one COMMITTED channel binding. The choke point both bind paths use.

        Called after the binding is persisted and inside the map lock, so it describes
        something that has happened and precedes anything that could route through it.
        Best-effort, matching :meth:`_note_inbound_unbind`: a broken sink must not turn
        a bind into a raise.
        """
        listener = _BIND_LISTENER
        if listener is None:
            return
        try:
            listener(key)
        except Exception:
            logger.warning("channel-bind listener failed for %s", key, exc_info=True)

    def _note_inbound_unbind(self, key: str, link: ChannelLink, reason: str) -> None:
        """Audit and announce the removal of one inbound resume binding.

        The choke point every removal path funnels through, so a binding cannot
        die traceless: the SEL event is the durable record (lifecycle logs are
        INFO and a production gateway logs WARNING and above), and the listener is
        what reaches the channel that just lost its way back. Called after the
        removal is persisted, so the audit describes something that happened, and
        both legs are best-effort — a broken sink or notifier must not turn an
        unlink, or a teardown reaching here from a ``finally``, into a raise.

        The reason is normalized HERE rather than trusted from the caller: this is
        the only place that sees every removal.
        """
        reason = _normalize_unbind_reason(reason)
        target = f"{link.channel_type}:{link.channel_id or ''}"
        if link.thread_id:
            target = f"{target}/{link.thread_id}"
        self._emit_unbind_audit(key, target, reason)
        listener = _UNBIND_LISTENER
        if listener is None:
            return
        try:
            listener(key, link, reason)
        except Exception:
            logger.warning("inbound-unbind listener failed for %s", key, exc_info=True)

    def _emit_unbind_audit(self, key: str, target: str, reason: str) -> None:
        """Write the removal's SEL event without blocking a caller on the loop.

        ``sel()`` does real filesystem work on its first call — it resolves the
        data home, creates the log and mints the HMAC trust root — and every write
        appends. This is reached from synchronous ``SessionMap`` calls a coroutine
        makes inline, so doing it here stalls the gateway for the disk I/O. The
        WHOLE closure, ``sel()`` included, therefore runs in the running loop's
        executor, with the Future retained and its result consumed so a failure
        logs instead of vanishing. Off the loop there is nothing to protect, so it
        runs inline — same single event either way, no thread per event.
        """

        def _emit() -> None:
            sel().log_api_access(
                caller="kirocrew",
                operation="session.inbound_unbind",
                outcome="success",
                # ``_infer_source`` is the canonical key->surface classifier, so
                # this event's surface cannot drift from the rest of the trail.
                source=_infer_source(key),
                resources=f"{key} -> {target} ({reason})",
            )

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            try:
                _emit()
            except Exception:
                logger.warning("inbound-unbind audit failed for %s", key, exc_info=True)
            return
        future = loop.run_in_executor(None, _emit)
        self._audit_futures.add(future)

        def _consume(done: "asyncio.Future[None]") -> None:
            self._audit_futures.discard(done)
            if done.cancelled():
                return
            exc = done.exception()
            if exc is not None:
                logger.warning("inbound-unbind audit failed for %s: %s", key, exc)

        future.add_done_callback(_consume)

    @_guarded
    def _remove_entry(self, key: str, *, reason: str = UNBIND_REASON_UNSPECIFIED) -> None:
        """Remove an entry and update reverse index.

        A dying entry takes any inbound binding it held with it, so the removal
        is announced here rather than at each caller — this is the only path by
        which a whole entry leaves the map. ``row_left_by_removal`` says when a
        bare row has to stay in its place.
        """
        entry = self._data.get(key)
        left = _links.row_left_by_removal(key, entry, reason) if entry else None
        if left:
            # In one step, so no lock-free read finds the key without a row.
            self._data[key] = left
        else:
            self._data.pop(key, None)
        if not entry:
            return
        inbound = self._inbound_binding(entry)
        ts = entry.get("slack_thread_ts")
        if ts and self._thread_to_session.get(ts) == key:
            del self._thread_to_session[ts]
        # A row without a link brings no conversation back if this save fails.
        if reason == UNBIND_REASON_SESSION_DESTROYED and (ts or entry.get("mirror") is not None):
            self._pending_deletes.append((self._snapshot_seq + 1, key, inbound, reason, set()))
        self._save()
        if inbound is not None and reason != UNBIND_REASON_SESSION_DESTROYED:
            self._note_inbound_unbind(key, inbound, reason)

    @_guarded
    def set(
        self,
        key: str,
        sid: str,
        *,
        provider: str = "",
        cwd: str = "",
        kas_memory: str | None = None,
    ) -> None:
        """Save mapping and persist to disk, preserving existing link fields.

        ``kas_memory=None`` preserves the mapped session's mode when its id is
        remapped, as ``seed_conversation`` does. A string replaces the mode;
        ``""`` clears it for a session created without a KAS memory setting.
        """
        key = canonical_key(key)
        existing = self._data.get(key)
        if existing:
            if existing.get(UNLANDED_SID_FIELD) not in (None, sid):
                existing.pop(UNLANDED_SID_FIELD, None)
            if existing.get(HEAD_SID_FIELD) not in (None, sid):
                existing.pop(HEAD_SID_FIELD, None)
            _sids.note_replaced_sid(existing, sid)
            existing["sid"] = sid
            existing.pop(NATIVE_FORK_FIELD, None)
            if provider:
                existing["provider"] = provider
            if not sid or kas_memory == "":
                existing.pop(KAS_MEMORY_FIELD, None)
            elif kas_memory is not None:
                existing[KAS_MEMORY_FIELD] = kas_memory
            if cwd:
                existing["cwd"] = cwd
        else:
            entry: dict = {"sid": sid, "slack_thread_ts": None, "slack_channel_id": None}
            if provider:
                entry["provider"] = provider
            if sid and kas_memory:
                entry[KAS_MEMORY_FIELD] = kas_memory
            if cwd:
                entry["cwd"] = cwd
            self._data[key] = entry
        self._save()

    @_guarded
    def clear_cwd(self, key: str) -> None:
        """Drop *key*'s stored CWD, keeping its resume sid.

        A resume with no requested cwd restores the stored one, so a project the user
        removed would otherwise come back on the next resume.
        """
        entry = self._data.get(canonical_key(key))
        if not entry or "cwd" not in entry:
            return
        del entry["cwd"]
        self._save()

    def get_cwd(self, key: str) -> str:
        """Return the stored CWD for *key*, or '' if not set."""
        entry = self._data.get(canonical_key(key))
        if not entry:
            return ""
        return entry.get("cwd", "")

    def get_provider(self, key: str) -> str:
        """Return the stored provider for *key* (e.g. 'acp', 'claude_code'), or ''."""
        entry = self._data.get(canonical_key(key))
        if not entry:
            return ""
        return entry.get("provider", "")

    def get_kas_memory(self, key: str) -> str:
        """The KAS memory mode *key*'s mapped session was created under, or ''.

        ``''`` for every entry written before the setting existed and for every
        session that stated no mode, which is the same answer: that session
        asked KAS for no memory. See :data:`KAS_MEMORY_FIELD`.
        """
        entry = self._data.get(canonical_key(key))
        if not entry:
            return ""
        recorded = entry.get(KAS_MEMORY_FIELD, "")
        return recorded if isinstance(recorded, str) else ""

    @_guarded
    def clear_sid(self, key: str) -> bool:
        """Clear the stored session ID without removing the entry.

        Used on provider switch (the SID is incompatible with the new
        provider) and by the poisoned-conversation discard. The cleared sid
        is stashed as ``discarded_sid`` so the operation is diagnosable and
        manually reversible — the native conversation still exists on disk;
        only the pointer to it is dropped.

        Returns whether a pointer was actually dropped -- the ``sid`` or a
        pending native fork -- so a caller clearing a SET of keys can report how
        many conversations it orphaned without a second lookup. Dropping only a
        leftover KAS memory mode is saved but answers False: it pointed at no
        conversation. ``get`` is the wrong probe for that: it gates on the
        transcript file existing and prunes stale entries as a side effect, so
        it answers "is this resumable" rather than "is a pointer recorded".
        """
        entry = self._data.get(canonical_key(key))
        if not entry:
            return False
        pointer_dropped = bool(entry.get("sid")) or entry.get(NATIVE_FORK_FIELD) is not None
        if _stash_and_clear_sid(entry):
            self._save()
        return pointer_dropped

    @_guarded
    def mark_sid_unlanded(self, key: str, sid: str) -> bool:
        """Record that *sid*, *key*'s current mapping, has not received its history.

        Written only over the sid the entry already holds: a stale caller naming an
        older or newer sid writes nothing, so the marker can never describe a
        session other than the mapped one. Written only for an entry whose resume
        :meth:`get` gates on it (:func:`resume_decided_by_load`). Returns whether
        it was written. See :data:`UNLANDED_SID_FIELD`.
        """
        entry = self._data.get(canonical_key(key))
        if not sid or not entry or entry.get("sid") != sid:
            return False
        if not resume_decided_by_load(entry.get("provider") or ""):
            return False
        if entry.get(UNLANDED_SID_FIELD) == sid:
            return True
        entry[UNLANDED_SID_FIELD] = sid
        self._save()
        return True

    @_guarded
    def sid_unlanded_pending(self, key: str) -> bool:
        """Whether *key*'s mapped sid carries the unlanded marker right now."""
        entry = self._data.get(canonical_key(key))
        return bool(entry and entry.get("sid") and entry.get(UNLANDED_SID_FIELD) == entry["sid"])

    @_guarded
    def clear_sid_unlanded(self, key: str) -> bool:
        """Drop *key*'s unlanded marker once a turn has delivered the history."""
        entry = self._data.get(canonical_key(key))
        if not entry or UNLANDED_SID_FIELD not in entry:
            return False
        entry.pop(UNLANDED_SID_FIELD, None)
        self._save()
        return True

    @_guarded
    def mark_sid_head(self, key: str, sid: str) -> bool:
        """Record that *sid*, *key*'s current mapping, started with a session head.

        Written only over the sid the entry already holds, so the record never
        describes another session. Returns whether it is recorded. See
        :data:`HEAD_SID_FIELD`.
        """
        entry = self._data.get(canonical_key(key))
        if not sid or not entry or entry.get("sid") != sid:
            return False
        if entry.get(HEAD_SID_FIELD) != sid:
            entry[HEAD_SID_FIELD] = sid
            self._save()
        return True

    @_guarded
    def sid_head_pending(self, key: str) -> bool:
        """Whether *key*'s mapped sid started with a session head."""
        entry = self._data.get(canonical_key(key))
        return bool(entry and entry.get("sid") and entry.get(HEAD_SID_FIELD) == entry["sid"])

    def get_discarded_sid(self, key: str) -> str:
        """Return the last sid dropped from *key* by any path, or ''.

        Written by every path that empties ``sid`` in place -- the provider
        switch, the startup prune and the per-read stale repair -- through
        :func:`_stash_and_clear_sid`. Naming only one of them here once let the
        two stale paths drop a sid without recording it, leaving an older id
        standing as the key's last store.
        """
        entry = self._data.get(canonical_key(key))
        if not entry:
            return ""
        return entry.get("discarded_sid", "")

    @_guarded
    def delete_if_sid(self, key: str, expected_sid: str) -> tuple[bool, str | None]:
        """Delete *key* only when its current SID equals *expected_sid*.

        The comparison and removal share one :data:`_MAP_LOCK` critical section,
        so a successor mapping cannot land between them. The return is
        ``(removed, current_sid)``: ``current_sid`` is ``None`` when no entry
        exists, and otherwise reports the mismatched value without changing it.
        """
        key = canonical_key(key)
        entry = self._data.get(key)
        if entry is None:
            return False, None
        current_sid = entry.get("sid")
        if current_sid != expected_sid:
            return False, current_sid if isinstance(current_sid, str) else ""
        self._remove_entry(key, reason=UNBIND_REASON_ENTRY_DELETED)
        return True, expected_sid

    def pointer_snapshot(self, key: str) -> dict | None:
        """Copy *key*'s resume pointer for :meth:`restore_cleared_sid`, or None."""
        entry = self._data.get(canonical_key(key))
        if not entry or not (entry.get("sid") or entry.get(NATIVE_FORK_FIELD) is not None):
            return None
        fields = ("sid", "discarded_sid", KAS_MEMORY_FIELD, NATIVE_FORK_FIELD)
        return copy.deepcopy({field: entry[field] for field in fields if field in entry})

    @_guarded
    def restore_cleared_sid(self, key: str, snapshot: dict) -> bool:
        """Put back a pointer :func:`_stash_and_clear_sid` dropped, if nothing replaced it.

        For a caller whose discard turned out to have no successor (an edit whose
        save was refused after the native conversation was torn down). Writes only
        while the entry still holds exactly that clear -- no ``sid``, no fork, and
        ``discarded_sid`` naming the snapshot's -- so a sid a later start mapped is
        never overwritten. Returns whether it was restored; the caller flushes.
        """
        entry = self._data.get(canonical_key(key))
        if not entry or entry.get("sid") or entry.get(NATIVE_FORK_FIELD) is not None:
            return False
        if snapshot.get("sid") and entry.get("discarded_sid") != snapshot["sid"]:
            return False
        for field in ("discarded_sid", KAS_MEMORY_FIELD, NATIVE_FORK_FIELD):
            entry.pop(field, None)
        entry.update(copy.deepcopy(snapshot))
        entry.setdefault("sid", "")
        self._save()
        return True

    @_guarded
    def delete(self, key: str, *, reason: str = UNBIND_REASON_ENTRY_DELETED) -> None:
        """Remove mapping and persist.

        The catch-all reason names the shape of the removal rather than its
        motive: a caller that knows why (a session teardown, a recycle) passes
        its own so the audit says which one happened.
        """
        self._remove_entry(canonical_key(key), reason=reason)

    @_guarded
    def prune(self) -> int:
        """Remove entries whose session files no longer exist.

        A file that cannot be checked is not known to be gone, so its entry stays
        as it is.

        An entry carrying a DURABLE flag or a channel binding is never deleted,
        and when its ``sid`` has gone stale the ``sid`` is cleared instead —
        :func:`_keeps_entry` is the single predicate both stale branches ask,
        so neither can start discarding what the other keeps. A durable flag is a
        per-conversation SETTING, not session state: it can be written before the
        conversation has ever run a turn (``/unlink`` as the very first message
        leaves no ``sid``, no thread and no mirror), and it must outlive the
        native session the conversation happened to be using. A channel binding
        (``slack_thread_ts``, ``mirror``) is the conversation's identity: it is
        what routes an inbound channel message back to this session. Deleting the
        entry either way would silently revert user state at the next restart —
        the setting returns to the default they had just turned off, or the next
        message from the channel opens a fresh session instead of resuming the
        one it is bound to.

        A privacy-mode flag (a temporary or incognito thread) keeps its entry here
        too, and nothing else removes it either: the flag is the record the
        channel's inbound gate hydrates from, so the row stays until that gate
        can read the transcript header instead (:func:`_keeps_entry`, and the
        module comment above ``_PRIVACY_STRICTNESS``). What this loop-side,
        lock-held method must NOT do for such a row is read its transcript;
        ensuring the header records the mode is disk I/O, and
        :meth:`stamp_privacy_headers`, awaited right after this on the startup
        path, does it on a worker thread.

        Returns the number of entries removed; a ``sid``-only reset is a repair,
        not a removal, so it is not counted.

        Collection goes through :meth:`_remove_entry` rather than deleting out of
        ``_data``, so it inherits the audit and the announcement every other
        removal path gets. For bound entries that is unreachable --
        :func:`_survives_prune` holds every bound entry back -- and reaching the
        choke point anyway is the point: a future loosening of that predicate then
        lands on an audited path instead of silently collecting a live binding. On
        prune's only production path (``start_pool``, on the startup loop) the
        per-entry saves coalesce through ``_save``'s debounced deferred flush into
        one worker-thread write; off the loop each save writes inline, which no
        production caller does.
        """
        sessions_dir = _kiro_sessions_dir()
        stale: list[str] = []
        repaired = False
        unchecked, first_error = 0, ""
        for key, entry in self._data.items():
            # Only kiro-cli's transcripts are stat-able here; other backends
            # own their own storage. An absent label means kiro-cli.
            if (entry.get("provider") or PROVIDER_LABEL_DEFAULT) != PROVIDER_LABEL_DEFAULT:
                continue
            sid = entry.get("sid")
            survives = _keeps_entry(entry)
            try:
                gone = bool(sid) and not path_present(sessions_dir / f"{sid}.json")
            except (OSError, ValueError) as exc:
                unchecked += 1
                first_error = first_error or str(exc)
                continue
            if gone:
                if survives:
                    _stash_and_clear_sid(entry)
                    repaired = True
                else:
                    stale.append(key)
            elif not sid and not survives:
                stale.append(key)
        if unchecked:
            logger.warning(
                "Kept %d session map entries whose session file could not be checked: %s",
                unchecked,
                first_error,
            )
        if stale:
            for k in stale:
                self._remove_entry(k, reason=UNBIND_REASON_PRUNED_STALE)
            # Still a FULL rebuild, not the per-key index drop
            # ``_remove_entry`` already did: two entries can claim one
            # thread, and only a rebuild re-resolves the thread to the
            # survivor instead of leaving it ownerless.
            self._rebuild_thread_index()
            # One more dirty-mark after the rebuild. ``_save`` is loop-aware:
            # on prune's only production path (``start_pool`` on the startup
            # loop) the saves coalesce into one deferred flush whose disk
            # write runs on a worker thread — the loop still pays the
            # serialize, never the write. A ``batched_save`` here would write
            # inline at batch exit on that same loop.
            self._save()
            logger.info("Pruned %d stale session map entries", len(stale))
        elif repaired:
            # A sid-only reset still has to reach disk, or the next startup sees
            # the same stale sid and repairs it again forever.
            self._save()
        return len(stale)

    @_guarded
    def privacy_flagged_entries(self) -> dict[str, list[str]]:
        """Every entry carrying a privacy flag: key -> its flags, strictest first.

        The cheap, lock-held half of :meth:`stamp_privacy_headers`: it names the
        rows whose transcript header must record the mode and performs NO
        filesystem call. Every flagged row qualifies -- channel-bound or not,
        live ``sid``, cleared ``sid`` or none -- because the header is the record
        for the THREAD, not for the provider session that happened to serve it,
        and ensuring it is idempotent (tighten-only, never creating a
        transcript). Nothing here decides a removal: no privacy row is removed
        (:func:`_keeps_entry`).
        """
        return {
            key: flagged
            for key, entry in self._data.items()
            if (flagged := _privacy_flags_on(entry))
        }

    def privacy_flags(self, key: str) -> list[str]:
        """*key*'s privacy flags as the map holds them NOW, strictest first (``[]`` for none).

        The per-row re-read :meth:`stamp_privacy_headers` makes once it holds
        the row's durable-write lock: the snapshot it walks only names
        candidates, and what the row says under the lock decides whether its
        header is stamped. A single-key probe, undecorated like
        :meth:`get_flag` (the class docstring's threading contract); *key* is a
        canonical map key, as the snapshot names them.
        """
        entry = self._data.get(key)
        return _privacy_flags_on(entry) if isinstance(entry, dict) else []

    async def stamp_privacy_headers(self) -> int:
        """Ensure every privacy-flagged row's EXISTING transcript header records its mode.

        The startup path awaits this right after :meth:`prune`. The locked
        per-row walk lives in :func:`privacy_mode.stamp_flagged_headers`, which
        owns the durable-write lock (``privacy_mode._serialized``) so the lock
        stays module-private and the invariant "every durable privacy write on a
        key runs under its lock" has one owner. This map supplies the two data
        probes it keeps undecorated per the locking ratchet:
        :meth:`privacy_flagged_entries` names the candidate rows under the map
        lock with no filesystem call (the snapshot), and :meth:`privacy_flags`
        re-reads one row. The event loop never pays a transcript read for these
        rows and the map lock is never held across one.

        REMOVES NOTHING. A privacy row is the record the channel's inbound gate
        hydrates from, and removing it -- however complete the header -- leaves
        that gate reading the thread as persistent after the next restart (the
        module comment above ``_PRIVACY_STRICTNESS``). Returns the number of rows
        whose header records the mode afterwards -- housekeeping telemetry,
        nothing acts on it -- and raises ``privacy_mode.PrivacySweepIncomplete``
        when any row's stamp failed, so the failure is logged rather than
        reported as a clean sweep; the next ``start_pool`` sweeps again.
        """
        from kiro_crew.messaging import privacy_mode

        return await privacy_mode.stamp_flagged_headers(self)

    @_guarded
    def mapped_sids_by_key(self) -> dict[str, str]:
        """Session key to kiro-cli session ID, for every entry that has one.

        A session ID present here is one Kiro Crew can still resume. Callers that
        account for or reclaim disk space need both halves of this relation: the
        IDs to exclude from deletion, and the key each ID belongs to so a
        session's transcript can be paired with its replay log. Returning the
        mapping rather than only the ID set is what lets such a caller reclaim a
        session whole instead of leaving one half behind.
        """
        return {
            key: sid
            for key, entry in self._data.items()
            if isinstance(sid := entry.get("sid"), str) and sid
        }

    @_guarded
    def mapped_sid_cwds(self, provider: str) -> frozenset[tuple[str, str]]:
        """``(sid, cwd)`` of every entry mapped under *provider* with both recorded.

        Compared by equality against the label the entry was mapped under, so only
        the named provider's sessions are returned. A sid two keys share appears
        once, under each cwd recorded for it.
        """
        return frozenset(
            (sid, cwd)
            for entry in self._data.values()
            if entry.get("provider") == provider
            and isinstance(sid := entry.get("sid"), str)
            and sid
            and isinstance(cwd := entry.get("cwd"), str)
            and cwd
        )

    @_guarded
    def reserve_generation(self, session_key: str) -> None:
        """Persist the generation in *session_key* before its first provider turn.

        The watermark lives on the stable bucket entry instead of materializing
        one map row per empty generation. It is monotonic: a delayed or repeated
        command can never lower the restart seed and make an older history key
        reusable.
        """
        parsed = split_dm_session_key(canonical_key(session_key))
        if parsed is None:
            raise ValueError(f"not a canonical DM session key: {session_key!r}")
        bucket, generation = parsed
        if generation <= 0:
            return
        entry = self._ensure_entry(bucket)
        current = entry.get(GENERATION_FLOOR_FIELD)
        if isinstance(current, int) and not isinstance(current, bool) and current >= generation:
            return
        entry[GENERATION_FLOOR_FIELD] = generation
        self._save()

    @_guarded
    def max_generation(self, bucket: str) -> int:
        """Return the highest persisted DM generation for a session *bucket*.

        The bucket is the generation-0 key (e.g.
        ``telegram:<agent>:direct:<user>``); generations persist as ``{bucket}``
        (gen 0) and ``{bucket}:gen{N}``. An explicit ``/new`` also records a
        monotonic generation floor on the bucket before the first provider turn.
        Returns the highest of those sources, or -1 when the bucket has none.
        """
        bucket = canonical_key(bucket)
        best = 0 if bucket in self._data else -1
        entry = self._data.get(bucket)
        floor = entry.get(GENERATION_FLOOR_FIELD) if entry else None
        if isinstance(floor, int) and not isinstance(floor, bool):
            best = max(best, floor)
        prefix = f"{bucket}:gen"
        for key in self._data:
            if key.startswith(prefix):
                suffix = key[len(prefix) :]
                if suffix.isdigit():
                    best = max(best, int(suffix))
        return best

    @_guarded
    def find_key_by_sid(self, session_id: str, *, exclude: str = "") -> str | None:
        """Find the session map key for a given kiro-cli session ID.

        *exclude* skips one key, for a caller asking whether ANOTHER key maps the same
        session -- the question "is this session still somebody's" cannot be answered by
        a lookup that can return the very key the caller is retiring.
        """
        for k, entry in self._data.items():
            if exclude and k == exclude:
                continue
            sid = entry.get("sid") if isinstance(entry, dict) else entry
            if sid == session_id:
                return k
        return None

    @_guarded
    def channel_key_for_stem(self, stem: str) -> str:
        """The real channel session key whose transcript filename is *stem*.

        ``history._safe_key`` folds every ``:`` in a session key to ``_`` to
        build the filename, and that fold is NOT reversible: given
        ``discord_kirocrew_direct_123`` there is no way to tell which
        underscores were colons, and an agent name may legitimately contain
        one. This map holds the unfolded keys, so it is the only authority.

        Returns ``""`` when no mapped session matches, which callers must treat
        as "leave it unbound" rather than guessing — binding a tab to a
        wrongly-spelled key would answer the user from a session the channel
        never sees.
        """
        if not stem:
            return ""
        from kiro_crew.history import _safe_key

        for k in self._data:
            if is_channel_session_key(k) and _safe_key(k) == stem:
                return k
        return ""

    # --- v1c-B: per-conversation state on the session entry ---------------
    # Durable backing for per-thread state (``temporary``, ``incognito``; the
    # agent and project overrides are in ``kiro_crew.session_map_selection``,
    # and use ``_ensure_entry`` too). Storing it on the session entry makes it
    # survive gateway restarts and ties its lifetime to the session (pruned
    # with the entry) rather than an ad-hoc bounded LRU in module-global dicts.

    @_guarded
    def _ensure_entry(self, key: str) -> dict:
        """Return the entry for *key*, creating a blank one if absent."""
        entry = self._data.get(key)
        if entry is None:
            entry = {"sid": "", "slack_thread_ts": None, "slack_channel_id": None}
            self._data[key] = entry
            self._touch()
        return entry

    @_guarded
    def set_flag(self, key: str, flag: str, value: bool) -> None:
        """Set or clear a boolean per-conversation flag (e.g. ``temporary``).

        Flags are stored under an ``flags`` sub-dict on the entry. Clearing the
        last flag removes the sub-dict so empty state does not accrete on disk.
        Idempotent: writing an unchanged value still persists (cheap) so callers
        need not pre-check.

        Setting a PRIVACY flag on an entry that carries none yet makes that
        entry a retained row (see the module comment above ``_PRIVACY_STRICTNESS``),
        so it passes the row gate first: for a key over ``PRIVACY_ROW_KEY_MAX``
        (``"key_too_long"``), then past ``PRIVACY_ROW_CAP`` retained rows
        (``"limit"``; the count is one pass over the map, paid only when a new
        row is admitted), :class:`PrivacyRowRefused` carrying that reason is
        raised and nothing is written -- fail-closed, the caller refuses the
        turn. Tightening a row already retained (``incognito`` then
        ``temporary``) is never refused: it adds no row. The gate lives here and
        nowhere else: a caller that must know before an irreversible step
        (``privacy_mode.reserve``) applies the flag ahead of that step and takes
        it back if the step fails, rather than pre-checking a count another
        writer can change under it.
        """
        key = canonical_key(key)
        if (
            value
            and flag in _PRIVACY_STRICTNESS
            and not _privacy_flags_on(self._data.get(key) or {})
        ):
            if len(key) > PRIVACY_ROW_KEY_MAX:
                raise PrivacyRowRefused(key, "key_too_long")
            retained = sum(1 for entry in self._data.values() if _privacy_flags_on(entry))
            if retained >= PRIVACY_ROW_CAP:
                raise PrivacyRowRefused(key, "limit")
        if value:
            entry = self._ensure_entry(key)
        else:
            # Clearing a flag on a key that was never stored is a no-op — don't
            # materialize a blank entry (would accrete empty state on disk).
            existing = self._data.get(key)
            if not existing:
                return
            entry = existing
        flags = entry.get("flags") or {}
        if value:
            flags[flag] = True
        else:
            flags.pop(flag, None)
        if flags:
            entry["flags"] = flags
        else:
            entry.pop("flags", None)
        self._save()

    def get_flag(self, key: str, flag: str) -> bool:
        """Return the value of a per-conversation boolean *flag* (default False)."""
        entry = self._data.get(canonical_key(key))
        if not entry:
            return False
        flags = entry.get("flags")
        return bool(flags and flags.get(flag))

    @_guarded
    def set_native_fork(self, key: str, source_sid: str, message_id: str) -> None:
        """Ask *key*'s next cold start to fork *source_sid* at *message_id*."""
        self._ensure_entry(canonical_key(key))[NATIVE_FORK_FIELD] = {
            "sid": source_sid,
            "message_id": message_id,
        }
        self._save()

    def get_native_fork(self, key: str) -> tuple[str, str] | None:
        """The pending ``(source_sid, message_id)`` fork for *key*, or None."""
        entry = self._data.get(canonical_key(key))
        fork = entry.get(NATIVE_FORK_FIELD) if entry else None
        if not isinstance(fork, dict):
            return None
        source_sid, message_id = fork.get("sid"), fork.get("message_id")
        if not (
            source_sid
            and isinstance(source_sid, str)
            and message_id
            and isinstance(message_id, str)
        ):
            return None
        return source_sid, message_id

    @_guarded
    def clear_native_fork(self, key: str) -> None:
        """Drop *key*'s pending native fork, if any."""
        entry = self._data.get(canonical_key(key))
        if entry and entry.pop(NATIVE_FORK_FIELD, None) is not None:
            self._save()

    # The map's critical section and its file: ``kiro_crew.session_map_store``.
    batched_save = _store.batched_save
    _load = _store._load
    _reread_after_failed_load = _store._reread_after_failed_load
    _save = _store._save
    _take_pending_snapshot = _store._take_pending_snapshot
    _serialize = _store._serialize
    _restore_dirty = _store._restore_dirty
    _claim_for_flush = _store._claim_for_flush
    flush = _store.flush
    aflush = _store.aflush
    aclose = _store.aclose
    _write = _store._write
    _write_payload = _store._write_payload
    writes_refused = _store.writes_refused
    bindings_unknown = _store.bindings_unknown

    # A session's channel links: ``kiro_crew.session_map_links``.
    _rebuild_thread_index = _links._rebuild_thread_index
    _inbound_binding = staticmethod(_links._inbound_binding)
    _new_binding_nonce = staticmethod(_links._new_binding_nonce)
    _is_self_derived = staticmethod(_links._is_self_derived)
    _evict_rival_claimants = _links._evict_rival_claimants
    set_slack_link = _links.set_slack_link
    get_slack_link = _links.get_slack_link
    _slack_thread_taken = _links._slack_thread_taken
    stage_slack_link = _links.stage_slack_link
    commit_slack_link = _links.commit_slack_link
    drop_slack_link_claim = _links.drop_slack_link_claim
    _persisted_entries = _links._persisted_entries
    clear_slack_link = _links.clear_slack_link
    slack_owner_dm_mark = _links.slack_owner_dm_mark
    set_slack_paused = _links.set_slack_paused
    is_slack_paused = _links.is_slack_paused
    get_session_for_thread = _links.get_session_for_thread
    slack_thread_owners = _links.slack_thread_owners
    set_mirror_link = _links.set_mirror_link
    mirror_claim_blockers = _links.mirror_claim_blockers
    _mirror_key = _links._mirror_key
    get_mirror_link = _links.get_mirror_link
    mirror_accepts_inbound = _links.mirror_accepts_inbound
    has_mirror_row = _links.has_mirror_row
    mirror_link_nonce = _links.mirror_link_nonce
    slack_link_nonce = _links.slack_link_nonce
    find_mirror_sessions = _links.find_mirror_sessions
    inbound_mirror_owners = _links.inbound_mirror_owners
    mirror_rows = _links.mirror_rows
    clear_mirror_row_if = _links.clear_mirror_row_if
    clear_mirror_links_at = _links.clear_mirror_links_at
    clear_mirror_link = _links.clear_mirror_link
    clear_older_mirror_spelling = _links.clear_older_mirror_spelling
    clear_mirror_link_if = _links.clear_mirror_link_if
    replace_mirror_link_if = _links.replace_mirror_link_if
    clear_slack_link_if = _links.clear_slack_link_if
    set_mirror_paused = _links.set_mirror_paused
    is_mirror_paused = _links.is_mirror_paused
    get_link = _links.get_link
    set_link = _links.set_link
    sids_by_key = _sids.sids_by_key  # every key's earlier ids too: ``session_map_sids``

    # Whom a conversation belongs to and what it runs as: ``kiro_crew.session_map_selection``.
    app_owner = _selection.app_owner
    stamp_app_owner = _selection.stamp_app_owner
    claim_app_owner = _selection.claim_app_owner
    set_agent_override = _selection.set_agent_override
    get_agent_override = _selection.get_agent_override
    set_project_override = _selection.set_project_override
    get_project_override = _selection.get_project_override


#: The modules whose ``self``-first functions :class:`SessionMap` binds, lowest layer first:
#: each imports only the ones before it, and none imports this module at run time.
#: ``test/test_session_map_bindings.py`` pins the bindings and that direction.
_OWNERS: tuple[str, ...] = (
    "kiro_crew.session_map_store",
    "kiro_crew.session_map_links",
    "kiro_crew.session_map_selection",
    "kiro_crew.session_map_sids",
)


_own_methods(SessionMap, frozenset(_OWNERS), module=__name__)
