"""The slot builders the restores and a targeted rehydrate share.

The prefetch reads, the open-tab slot build, the deferred window load of a tab
built as a row (``_PendingWindow``), ``_rehydrate_slot_from_history`` and its async
twin, and the recent-session slot build. Composed onto
:mod:`kiro_crew.dashboard.chat_persistence`; see this package's ``__init__``. New
slot construction steps go here.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_persistence import (
        _DEFER_MEMBER_RESTORE,
        _FLOCK_ACQUIRE_TIMEOUT_S,
        _SKIP_MEMBER_RESTORE,
        ClearedName,
        ConversationLog,
        DashboardState,
        HistoryLockTimeout,
        KiroCrewConfig,
        RestoreReads,
        SlotRegistry,
        TakeoverNote,
        _attach_variants,
        _build_kiro_model_map,
        _ChatSlot,
        _deletion_during_read,
        _has_validated_effort_marker,
        _is_app_owned_channel_row,
        _load_restore_cfg,
        _local_turn_generation,
        _member_restore_identity,
        _metadata_codec,
        _normalize_slot_key,
        _read_mcp_app_claims,
        _recent_session_slot_name,
        _reconcile_mcp_app_claims,
        _restored_agent_name,
        _restored_rows,
        _takeover_ordering,
        _window_tail,
        _write_guards,
        carry_provenance,
        default_row_cls,
        effective_session_key,
        logger,
        read_session_birth,
        recent_session_wanted,
        redact_display_content,
        remember_unknown_row_fields,
        session_key_for,
        slot_closed_since,
        slot_transcript_key,
        update_metadata_off_loop,
        with_bounded_redaction_records,
    )


#: Sentinel default for the ``member_identity`` parameters below: the caller
#: did not prefetch, resolve inline. Distinct from ``None`` (an ordinary,
#: non-member key) — defaulting to ``None`` would silently unpin every member
#: slot restored by a caller that forgot to prefetch.
_IDENTITY_UNRESOLVED: tuple[str, str] = ("", "__unresolved__")


async def _commit_tab_id_backfills(
    state: DashboardState,
    pending_backfills: list[tuple[str, dict]],
    *,
    driver: str,
    limit_s: float | None = None,
) -> None:
    """Commit the tab-id backfills a restore driver collected, before it returns.

    Each backfill is an ``os.replace`` of the whole transcript. Left in flight,
    it overlaps whatever the caller does next with the slot: an on-loop read
    of a file still mid-replace raises ``PermissionError`` on Windows, and a
    turn's admission reads the session's execution carrier outside the
    transcript lock while that replace holds it. So every async driver that
    can mint one awaits it here, one at a time and off the loop. It waits for *limit_s* at
    most, by default as long as a late merge gets: a backfill behind the lock of its chat,
    which such a merge holds while its write is stuck, then goes on by itself.

    ``update_metadata_if(require_existing=True)``, not ``update_metadata``: a
    ``DELETE /api/sessions/{key}`` during the restore must not be undone by
    recreating a metadata-only transcript that reopens as an empty tab.
    Best-effort: the slot already holds this metadata, so a failure is logged.
    """
    from kiro_crew.dashboard import late_merges

    if state.conversation_log is None or not pending_backfills:
        return
    update = state.conversation_log.update_metadata_if

    async def _commit() -> None:
        for key, fields in pending_backfills:
            try:
                await asyncio.to_thread(
                    update, key, fields, lambda _meta: True, require_existing=True
                )
            except Exception:  # noqa: BLE001 - best-effort metadata backfill
                logger.warning("%s: tab-id backfill failed for %s", driver, key, exc_info=True)

    limit_s = late_merges.READ_LIMIT_S if limit_s is None else limit_s
    commit = asyncio.create_task(_commit(), name="tab-id-backfills")
    state._background_tasks.add(commit)
    commit.add_done_callback(state._background_tasks.discard)
    await asyncio.wait({commit}, timeout=limit_s)


def _prefetch_rehydrate_inputs(
    conv_log: ConversationLog,
    history_key: str,
    *,
    adopt_closed: bool = False,
    kiro_model_map: dict[str, str] | None = None,
    with_status: bool = False,
    tail_window_above: int | None = None,
    reads: RestoreReads | None = None,
) -> tuple[
    dict, bool, list[dict] | None, dict[str, str] | None, tuple[str, str] | None, str | None, bool
]:
    """Read everything :func:`_rehydrate_slot_from_history` needs, off the loop.

    The one prefetch seam shared by every async restore path — the metadata line,
    the chained message walk and the two files every chat reads alike, the config and
    (when the line has no ``model`` and the caller no map of its own) the agent→model
    map. *reads* holds those two for the apply half, and for the next chat of a caller
    that shares it. All of it is blocking disk work; none of it touches slot
    state, so the whole function is safe to hand to ``asyncio.to_thread`` while
    the loop-affine slot mutation stays on the event loop. See
    :func:`rehydrate_slot_from_history_async` for why that split is mandatory
    rather than merely nice.

    *with_status* selects ``get_metadata_status`` over ``get_metadata`` so the
    open-tab restore keeps the readability signal it needs: ``get_metadata``
    reports ``{}`` for both "never persisted" and "could not be read after
    retries", and treating the second as the first is what silently discards a
    live tab.

    Returns ``(meta, readable, messages, model_map, member_identity, agent,
    effort_marker)``. The marker check is filesystem work too, so it belongs
    in this prefetch rather than the loop-affine apply phase.
    *messages* and *model_map* are ``None`` when there is nothing to build — no
    metadata, an unreadable read, or a session closed with ✕ that the caller did
    not opt to adopt — so a caller can decide without a second disk round trip.
    *tail_window_above*, when set, reads only the newest window of a transcript
    chain larger than that many bytes (:func:`slot_window_tail.read_window_tail`);
    the older rows stay on disk and page in on scroll, except for a tab whose
    metadata carries a local-turn marker or deferred notes, which reads in full.
    The messages value is then
    a ``WindowTail``, which the window load accepts. A chain the page read
    refuses takes the full read.
    *member_identity* is the prefetched ``_member_restore_identity`` answer
    (dm.json is file IO too, and the apply half is loop-affine); it is resolved
    only when there is something to build.
    """
    if with_status:
        meta, readable = conv_log.get_metadata_status(history_key)
    else:
        meta, readable = conv_log.get_metadata(history_key), True
    if not readable or not meta or (meta.get("closed") and not adopt_closed):
        return meta or {}, readable, None, None, None, None, False
    reads = reads if reads is not None else RestoreReads()
    reads.session_tree(meta)
    reads.config()
    messages: Any = None
    # A local-turn marker or held notes are settled against the loaded rows, so a
    # window that omits the rows they refer to would duplicate or re-deliver them.
    if (
        tail_window_above is not None
        and not _local_turn_generation(meta)
        and not meta.get("deferred_notes")
        and _window_tail.chain_bytes(conv_log, history_key) > tail_window_above
    ):
        messages = _window_tail.read_window_tail(conv_log, history_key, _WINDOW_ROWS)
    if messages is None:
        messages = _restored_rows.read(conv_log, history_key)
    return (
        meta,
        readable,
        messages,
        kiro_model_map if kiro_model_map is not None else reads.model_map(meta),
        # The transcript key is "dashboard:" + slot name; identity is a
        # property of the slot name.
        _member_restore_identity(history_key.removeprefix("dashboard:")),
        _restored_agent_name(
            _metadata_codec.own_linked_session_key(meta, history_key) or history_key,
            meta,
            line_of=(conv_log, history_key),
        ),
        _has_validated_effort_marker(meta.get("reasoning_effort")),
    )


def _apply_restored_open_slot(
    state: DashboardState,
    key: str,
    *,
    meta: dict,
    readable: bool,
    messages: list[dict] | None,
    model_map: dict[str, str] | None,
    unrestored: set[str],
    member_identity: tuple[str, str] | None = _IDENTITY_UNRESOLVED,
    agent: str | None = None,
    effort_marker: bool = False,
    first_row_at: str | None = None,
    background_verified: bool = False,
    conv_log: ConversationLog | None = None,
    started: float | None = None,
    preserve_remote_only: bool = False,
    tail: list[dict] | None = None,
    dropped: set[str] | None = None,
    pending_backfills: list[tuple[str, dict]] | None = None,
    history_key: str | None = None,
    reads: RestoreReads | None = None,
) -> int:
    """Turn one prefetched open-tab read into a slot; return 1 if it restored.

    *history_key* is the transcript the read came from, when the snapshot recorded
    one (a Task Runner result tab); otherwise the tab's name leads to it.

    *tail* (with *messages* ``None``) builds the tab as a sidebar row whose
    window loads on first read; see :func:`_prefetch_open_slot_inputs`.

    LOOP-AFFINE — slot construction broadcasts through
    ``asyncio.Queue.put_nowait`` / ``Event.set``, so this half must run on the
    event loop even when the read that fed it did not. Shared by both drivers so
    the "unreadable metadata keeps its reopen seed" rule has one definition.

    *pending_backfills*, when supplied by the async driver, is threaded into
    :func:`_rehydrate_slot_from_history` so the tab-id backfill this slot mints
    is collected and DRAINED (its ``os.replace`` committed) before the driver
    returns, instead of firing off the loop here — see that function's note.

    *conv_log* and *started* together opt into the POST-HOP re-checks and are
    passed only by the async driver, whose read happened in a worker thread. The
    synchronous generator reads inline with no suspension point, so its pre-read
    answers cannot have gone stale and it would only pay for redundant work.

    *reads* is the config the prefetch half loaded; without it the build loads one here.

    *preserve_remote_only* carries :func:`_transcripts_may_be_remote_only`: when
    the authority pair was restored from a remote snapshot without the
    transcripts, a listed slot with no local transcript is a remote-only reopen
    seed to keep, not a dead tab to prune.

    *dropped* collects the keys a reader should be TOLD about, which is a narrower
    set than *unrestored*. Both keep the key in the reopen seed, but they answer
    different questions: ``unrestored`` is "do not prune this", while ``dropped`` is
    "this tab should be here and is not". A remote-only seed is in the first and not
    the second -- its transcript arrives lazily by design, and it stays in the seed
    across every boot, so counting it would raise the same warning on every restart
    for a system working as intended. A warning that repeats forever is one the user
    learns to ignore, which costs the real loss its only visible signal.
    """
    if not readable:
        unrestored.add(key)
        if dropped is not None:
            dropped.add(key)
        logger.warning(
            "restore_open_slots: metadata unreadable for %s; keeping it "
            "in the reopen seed for the next restore instead of dropping it",
            key,
        )
        return 0
    if messages is None and tail is None:
        if preserve_remote_only and not meta.get("closed"):
            # The authority pair was restored from a remote snapshot without the
            # transcripts (they arrive lazily, per turn), so an absent LOCAL
            # transcript does not mean the slot is gone — its transcript lives in
            # a remote this task has not fetched yet. Keep the key as a reopen
            # seed. Dropping it lets the next 5s flush write an empty
            # open_slots.json that the sidecar commits, silently losing the
            # restored slot table on an ordinary task replacement. A tab the user
            # closed with ✕ still carries ``meta.closed`` and is NOT kept.
            unrestored.add(key)
            logger.info(
                "restore_open_slots: %s has no local transcript yet after a "
                "remote authority restore; keeping it in the reopen seed until "
                "lazy retrieval completes",
                key,
            )
            return 0
        # No metadata (never persisted) or the user closed the tab with ✕. Both
        # are confident answers, so the key is NOT carried as unrestored — the
        # synchronous helper's own guards reached the same verdict before.
        return 0
    if started is not None and slot_closed_since(state, key, started):
        # TAB-CLOSE RACE, same window ``rehydrate_slot_from_history_async`` and
        # the recent-sessions driver already guard. The user can click ✕ while
        # the transcript is in flight: the close pops the slot and records the
        # tombstone synchronously on the loop, but persists the ``closed`` flag
        # only after its own awaits — so the metadata read above still says open.
        # Rebuilding from it re-creates a tab the user dismissed, and the restored
        # slot's next flush writes metadata WITHOUT ``closed``, erasing the close
        # itself. The tombstone is the authoritative signal in this window.
        logger.info(
            "restore_open_slots: session %s was closed while its transcript "
            "loaded; not restoring a tab the user dismissed",
            key,
        )
        # A confident answer, like closed-on-disk — do NOT carry the key.
        return 0
    if conv_log is not None:
        # Synchronous and immediately before the build: no await may separate the
        # two (see _deletion_during_read).
        gone = _deletion_during_read(
            conv_log,
            history_key or slot_transcript_key(key),
            meta,
            messages if tail is None else tail,
        )
        if gone is not None:
            logger.info(
                "restore_open_slots: session %s was %s while its transcript "
                "loaded; refusing to restore a tab whose flush would rewrite it",
                key,
                gone,
            )
            # A confident answer, like closed/absent — do NOT carry the key.
            return 0
    slot = _rehydrate_slot_from_history(
        state,
        key,
        kiro_model_map=model_map,
        _prefetched_meta=meta,
        _prefetched_messages=messages,
        _prefetched_member_identity=member_identity,
        _prefetched_agent=agent,
        _prefetched_effort_marker=effort_marker,
        _prefetched_first_row_at=first_row_at,
        _prefetched_background_verified=background_verified,
        _lazy_tail=tail if messages is None else None,
        pending_backfills=pending_backfills,
        _history_key=history_key,
        _reads=reads,
    )
    if slot is None and member_identity is _DEFER_MEMBER_RESTORE:
        # A crewmate thread whose binding waits on the Crew config: kept in the
        # reopen seed and named as deferred, which is the set the later pass
        # (dashboard.member_slot_retry) retries.
        unrestored.add(key)
        deferred = getattr(state, "deferred_member_slot_keys", None)
        if isinstance(deferred, set):
            deferred.add(key)
        else:
            state.deferred_member_slot_keys = {key}
    return 1 if slot is not None else 0


#: Rows a restored slot holds in memory: its newest window. The rows before it
#: are the frozen prefix, on disk only.
_WINDOW_ROWS = 500


class _PendingWindow:
    """The deferred window load of a tab the open-tab restore built as a row.

    Installed as ``slot._lazy_window`` and run once, by the slot's first read of
    ``messages`` (or by ``state.load_window_off_loop``, which does :meth:`read`
    on a worker thread first). Holds the ``metadata_codec.apply`` result so the load
    settles the turn marker, held notes and title mark exactly as an eager
    restore does, only later. ``after_load``, when set, runs once the rows are in.
    """

    __slots__ = ("_applied", "_history_key", "_state", "after_load")

    def __init__(self, state: DashboardState, history_key: str, applied: Any) -> None:
        self._state = state
        self._history_key = history_key
        self._applied = applied
        self.after_load: Callable[[_ChatSlot], object] | None = None

    def read(self, slot: _ChatSlot) -> tuple[list[dict] | Any, list[set[str]]]:
        """Every disk read the load needs. BLOCKING; touches no slot state.

        The newest window through the page index when it can be read that way
        (:mod:`~kiro_crew.dashboard.slot_window_tail`), else the
        whole chained transcript. The older rows stay on disk either way.
        """
        conv_log = self._state.conversation_log
        claims = _read_mcp_app_claims(effective_session_key(slot))
        if not conv_log:
            return [], claims
        tail = _window_tail.read_window_tail(conv_log, self._history_key, _WINDOW_ROWS)
        if tail is not None:
            return tail, claims
        return _restored_rows.read(conv_log, self._history_key), claims

    def __call__(
        self,
        slot: _ChatSlot,
        messages: list[dict] | Any | None = None,
        claims: list[set[str]] | None = None,
    ) -> None:
        if messages is None or claims is None:
            messages, claims = self.read(slot)
        # A pending row can still owe a metadata edit (a rename, a pin) that the
        # window replay's clean mark would otherwise forget.
        was_dirty = slot._dirty
        _load_rehydrated_window(self._state, slot, messages, self._applied)
        if was_dirty:
            slot._dirty = True
        _reconcile_mcp_app_claims(slot, claims)
        if self.after_load is not None:
            self.after_load(slot)


def _load_rehydrated_window(
    state: DashboardState, slot: _ChatSlot, messages: list[dict] | Any, applied: Any
) -> None:
    """Replay *messages* into *slot* as its window and settle what needs it.

    The window half of :func:`_rehydrate_slot_from_history`, shared with the
    deferred load of a sidebar row (:class:`_PendingWindow`). LOOP-AFFINE like
    the rest of slot construction. *applied* is the ``metadata_codec.apply``
    result for this slot, whose ``settle`` needs the loaded rows. *messages* is
    every on-disk row, or a ``slot_window_tail.WindowTail`` carrying only the newest
    ones plus the counts of the rows before them.
    """
    if isinstance(messages, _window_tail.WindowTail):
        # Read through the page index: the older rows were counted, not loaded.
        slot._disk_older_count = messages.total - len(messages.rows)
        _restored_rows.set_position_base(slot, messages.older_durable, messages.archived)
        _restored_rows.note_files(slot, messages.files)
        messages, older = messages.rows, 0
    else:
        # Only the recent window is loaded into memory; older on-disk lines become
        # the FROZEN PREFIX that saves never rewrite. _disk_older_count must
        # therefore count those older lines so the save model preserves them.
        # The base absolute message positions are built over is recounted from the
        # same rows on every load. See ``init_transcript_fields`` in
        # dashboard/state_parts/slot_transcript.py.
        older = _restored_rows.window_start(messages, _WINDOW_ROWS)
        _restored_rows.set_frozen_prefix(slot, messages, older)
    for m in messages[older:]:
        role = m.get("role", "assistant")
        cls = m.get("cls") or default_row_cls(role)
        content = m.get("content", "")
        # ``meta`` is redacted where it is EMITTED (chat_utils._prepare_messages,
        # _ChatSlot.to_dict, _build_history_prefix): it holds ~79% of the load
        # cost (``meta.tool_input``) and its few other readers read only control
        # fields (``done``, ``tool_call_id``).
        #
        # ``content`` is redacted right here, on load: it is cheap and has ~200
        # readers, three of them egress paths (side-chat prompt, orchestrator
        # stage-result file, title-model prompt), so one chokepoint is the only
        # invariant that holds for future readers too.
        # ``role != "user"``, never ``not in ("user", "system")``: user text stays
        # raw for its only reader, but ``system`` reaches disk raw and MUST be
        # redacted.
        if role != "user":
            content = redact_display_content(content)
        slot.append(
            role,
            content,
            cls,
            ts=m.get("ts", ""),
            # broadcast=False: replaying history must not emit N `chat_message`
            # events. _broadcast_chat_message redacts non-user content (parity
            # with _prepare_messages) but deliberately not meta, and this
            # helper also runs for on-demand cold-slot rehydrates while clients
            # ARE connected, so broadcasting here would push unredacted meta
            # straight to them. Clients get the transcript from the slot detail
            # endpoint (redacted) and the sidebar from the coalesced slots push.
            broadcast=False,
            # meta is NOT redacted here — same reasoning as content, and
            # it is where the cost actually was: tool `meta.tool_input` carries
            # the large payloads, so meta redaction was ~5.5s of a ~7s restore
            # while content redaction was only ~0.4s. Redacted at emit instead
            # (chat_utils._prepare_messages), which is the only path that returns
            # meta to a client. Blocked-link records are the exception: they are
            # BOUNDED here because this is where the slot retains them, and the
            # bound is a no-op for a row that carries none.
            meta=(
                with_bounded_redaction_records(m["meta"])
                if isinstance(m.get("meta"), dict)
                else None
            ),
            mint_mid=False,
        )
        # Provenance is not a slot.append() argument, so carry it onto the
        # message the append just created. Without this the window loses where
        # each turn came from and the next flush restamps it "dashboard".
        carry_provenance(slot.messages[-1], m)
        remember_unknown_row_fields(slot, m)
        _attach_variants(slot, m)
    slot.drain()
    slot._resumed_count = len(slot.messages)
    # The whole in-memory window is already on disk → it is the on-disk window
    # region. Saves re-serialize the window in place; the frozen prefix (older
    # turns counted above) is never rewritten.
    slot._disk_window_len = len(slot.messages)
    slot._dirty = False
    # A local turn admitted by the previous process and never torn down, the
    # held notes the window already delivered, and the title refresh mark
    # re-based against the rows the window holds -- the fields whose read
    # needs the window.
    applied.settle(messages)


def _rehydrate_slot_from_history(
    state: DashboardState,
    slot_name: str,
    *,
    kiro_model_map: dict[str, str] | None = None,
    adopt_closed: bool = False,
    _prefetched_meta: dict | None = None,
    _prefetched_messages: list[dict] | None = None,
    _prefetched_member_identity: tuple[str, str] | None = _IDENTITY_UNRESOLVED,
    _prefetched_agent: str | None = None,
    _prefetched_effort_marker: bool = False,
    _prefetched_first_row_at: str | None = None,
    _prefetched_background_verified: bool = False,
    _lazy_tail: list[dict] | None = None,
    pending_backfills: list[tuple[str, dict]] | None = None,
    _history_key: str | None = None,
    _reads: RestoreReads | None = None,
) -> _ChatSlot | None:
    """Rehydrate a single dashboard slot from persisted history.

    *_history_key* names the transcript when the slot's name does not lead to it
    (see :func:`_apply_restored_open_slot`).

    *_lazy_tail* builds the slot as a sidebar row instead: every metadata field
    is applied as usual, but the transcript window is left to load on the
    slot's first read of ``messages`` (:class:`_PendingWindow`), and the tail
    rows the caller already read stand in for the sidebar summary until then.

    *kiro_model_map* lets a bulk caller build the agent→model map once and share
    it across every slot instead of paying a fresh directory glob + JSON parse
    per tab; omit it and one is built on demand for single-slot callers. *_reads* does
    the same for the config, which an async caller's prefetch half loaded off the loop.

    *pending_backfills* collects the ``(key, fields)`` of any tab-id metadata
    backfill this slot mints, instead of firing it off the loop here. Every async
    driver (the open-slot and recent-session restores, and
    :func:`rehydrate_slot_from_history_async`) passes a list and commits it with
    :func:`_commit_tab_id_backfills` before it returns, so what the caller does
    next with the slot -- an on-loop transcript read, or a turn whose admission
    reads the execution carrier -- cannot land inside that replace window. When
    ``None`` (every synchronous caller) the backfill fires off the loop.

    Unlike ``state.get_or_create_slot`` (which creates a fresh, empty slot with
    default ``memory_mode='persistent'``), this helper reads the session's
    metadata and messages from ``conversation_log`` so the restored slot has
    the original title/agent/model/memory_mode and its message history
    populated. Returns ``None`` if the session does not exist on disk (so
    callers can fall through to other delivery paths without creating a
    phantom empty tab).

    Intended for targeted resume paths (e.g. cron→origin injection after
    gateway restart). Bulk startup restore still uses ``restore_recent_sessions``.
    """
    if not state.conversation_log:
        return None
    # Canonicalize to the filename-charset key (idempotent) so callers holding
    # a stale raw display-style key (e.g. a cron's caller_session recorded
    # before slot-key normalization) resolve to the same slot the restore
    # paths create — get_or_create_slot() below applies the same fold.
    slot_name = ClearedName(_normalize_slot_key(slot_name))
    if slot_name in state._slots:
        return state._slots[slot_name]
    history_key = _history_key or slot_transcript_key(slot_name)
    # ``_prefetched_*`` let an async caller hoist the two disk reads (this
    # metadata line and the chained message walk further down) into a worker
    # thread and then run the REST of this function on the event loop — see
    # ``rehydrate_slot_from_history_async``. Slot construction below must stay
    # loop-affine: it broadcasts through ``asyncio.Queue.put_nowait`` and
    # ``Event.set``, neither of which is thread-safe. Omit them and the reads
    # happen inline, which is what the synchronous callers want.
    if _prefetched_meta is None:
        meta = state.conversation_log.get_metadata(history_key)
        _prefetched_first_row_at, _prefetched_background_verified = read_session_birth(
            state.conversation_log, history_key, meta
        )
    else:
        meta = _prefetched_meta
    # No metadata → session was never persisted. Don't create a phantom slot.
    if not meta:
        return None
    if _is_app_owned_channel_row(meta, history_key):
        return None
    # ``adopt_closed`` restores a session that was archived with ``closed``.
    # Off by default so a session the user closed stays closed; app-owned worker
    # slots pass it, because their lifecycle belongs to the app (their own delete
    # path ends them) and idle-slot cleanup marks them closed without the user
    # ever asking for that.
    if meta.get("closed") and not adopt_closed:
        return None
    _restore_cfg = _load_restore_cfg() if _reads is None else _reads.config()
    # Same kiro-agent model map as restore_recent_sessions so legacy sessions
    # without a persisted `model` still resolve correctly. Reuse the caller's
    # when bulk-restoring — it is identical for every slot.
    if kiro_model_map is None:
        kiro_model_map = _build_kiro_model_map()
    # Captured BEFORE the slot is created so the rollback below can tell what
    # this call actually added from what was already there. Only the restricted
    # key needs the test: the early return above means the slot itself is always
    # this call's own creation.
    restricted_key = f"dashboard:{slot_name}"
    preexisting_restricted = restricted_key in state._restricted_keys
    # Member keys resolve their pin from dm.json BEFORE construction (the
    # constructor's member-* reservation refuses a bare member key); a member
    # key without a binding is skipped, not published — the member-thread
    # endpoint re-creates and re-binds it on the next open. Async callers
    # prefetch the binding read in their worker-thread step (dm.json is file
    # IO and this half is loop-affine); the inline resolve serves the
    # synchronous callers, whose reads already happen inline.
    _member_identity = (
        _member_restore_identity(slot_name)
        if _prefetched_member_identity is _IDENTITY_UNRESOLVED
        else _prefetched_member_identity
    )
    if _member_identity is _SKIP_MEMBER_RESTORE or _member_identity is _DEFER_MEMBER_RESTORE:
        return None
    from kiro_crew.dashboard import owed_tabs
    from kiro_crew.dashboard.chat_utils_slots import _publish_saved_link

    purpose = _metadata_codec.Restore(
        name=slot_name,
        member=_member_identity,
        agent=_prefetched_agent,
        cfg=_restore_cfg,
        model_map=kiro_model_map,
        effort_marker=_prefetched_effort_marker,
        first_row_at=_prefetched_first_row_at,
        background_verified=_prefetched_background_verified,
        transcript_key=_history_key or "",
    )
    try:
        with owed_tabs.building(state, slot_name):
            slot = state.get_or_create_slot(slot_name, **_metadata_codec.slot_args(meta, purpose))
        # Every field the line carries is applied through the one field table
        # (``slot_persistence.metadata_codec``), from the metadata line already
        # read above. The title deliberately does not come from
        # ``list_sessions()``: that globs, stats and reads the first line of EVERY
        # session file, once per restored slot -- a boot with many open tabs then
        # blocks the event loop long enough to trip the LoopStallWatchdog.
        applied = _metadata_codec.apply(state, slot, meta, purpose)
        _publish_saved_link(state, slot)
        # The generation of the line read above, before the rows the count is taken from.
        slot._disk_older_generation = _write_guards.rotation_generation(meta)
        # A chained read (not read_messages) so the loaded window walks
        # the tab_id ancestry across forks, matching restore_recent_sessions.
        # read_messages alone caps visible history at 200 lines from THIS file and
        # drops the ancestor chain — long-running forked sessions would lose 200+
        # messages of context on every gateway restart.
        # A sidebar row (``_lazy_tail``) reads no transcript here at all.
        messages: list[dict]
        if _prefetched_messages is not None:
            messages = _prefetched_messages
        elif _lazy_tail is not None:
            messages = []
        else:
            messages = _restored_rows.read(state.conversation_log, history_key)
        if applied.minted_tab_id is not None:
            # The rows were read under no tab id, so the read watched no tab.
            slot._disk_tab_files.deletes = state.conversation_log.watch_tab(applied.minted_tab_id)
            # Persist the freshly-minted tab_id AFTER the transcript read, never
            # before: on Windows the backfill's os.replace makes a concurrent open()
            # of the same file fail (PermissionError), the on-loop read cannot wait
            # it out, and the tab is rolled back. The new id has no on-disk
            # siblings, so the read returns the same window either way. Off the
            # loop because update_metadata takes a flock.
            #
            # With a driver drain list the backfill is committed before the driver
            # returns, so a caller's read right after restore cannot hit the
            # replace window; otherwise it fires off the loop.
            if pending_backfills is not None:
                pending_backfills.append((history_key, {"tab_id": applied.minted_tab_id}))
            else:
                update_metadata_off_loop(
                    state.conversation_log, history_key, {"tab_id": applied.minted_tab_id}
                )
        if _lazy_tail is not None:
            # A sidebar row: the window waits for its first reader. The tail
            # stands in for the summary, and nothing here read the transcript,
            # so the tab_id backfill above has no read left to race.
            slot._lazy_tail = _lazy_tail
            # The loader keeps the parsed fields its settle needs, never the raw
            # line: that line still carries whatever the restore bounds refused
            # (an oversized queue, say), and the row may stay unopened for the
            # life of the process. A row that can wait carries no local-turn
            # marker, so settle reads the same answer from an empty line.
            applied.meta = {}
            slot._lazy_window = _PendingWindow(state, history_key, applied)
            slot._dirty = False
            logger.info("Restored session %s (%s) as a sidebar row", slot_name, slot.title)
            return slot
        _load_rehydrated_window(state, slot, messages, applied)
        logger.info("Rehydrated session %s (%s) from history", slot_name, slot.title)
        return slot
    except BaseException:
        # Undo what THIS call added: get_or_create_slot ran before the fallible
        # work, and an empty slot left in state._slots would make
        # restore_recent_sessions' dedup guard skip the real restore. The pop is
        # unconditional because an existing slot returns early above.
        state._slots.pop(slot_name, None)
        if not preexisting_restricted:
            # Otherwise a later get_or_create_slot (default memory_mode
            # 'persistent') silently inherits restricted status, blocking
            # consolidation and lessons for what should be a normal session.
            state._restricted_keys.discard(restricted_key)
        raise


async def rehydrate_slot_from_history_async(
    state: DashboardState,
    slot_name: str,
    *,
    kiro_model_map: dict[str, str] | None = None,
    adopt_closed: bool = False,
) -> _ChatSlot | None:
    """:func:`_rehydrate_slot_from_history_noted`, retracting its note when it publishes nothing.

    A chat the startup restore still owes is that restore's to build: this waits for it
    first and returns the restore's slot. ``owed_tabs.ChatStillLoading`` when it does not
    come in time, or the restore stopped or could not read it.

    The body notes its takeover before its own refusal checks (a deletion
    landing during the read, the ``messages is None`` read), so a rehydrate
    refused after noting has moved the key's teardown watch and stands behind
    nothing. Retracting here on every exit that published no slot is what lets
    a teardown holding a basis on the key restore its original instead of
    yielding the key to a taker that gave up. Same contract and return
    values as the body, with one more ``None``: the settlement below awaits
    worker-thread writes after the body returned, and a permanent deletion
    landing in that window retires the slot the body published. Returning
    it would hand the caller a slot without a key -- an append to it reaches
    no flush and is lost -- so the wrapper re-reads the key after its own exit
    work and answers ``None`` when a slot that WAS under the key as the body
    returned is not there afterwards. The evidence is that first reading: a
    body double that builds a slot without registering it (the slot was never
    under the key) is handed back as built. Nothing is retracted for the
    retired case: the publication did happen and settled what the key owed;
    the deletion that followed is the user's.
    """
    slot_name = _normalize_slot_key(slot_name)
    from kiro_crew.dashboard import owed_tabs

    await owed_tabs.until_not_owed(state, slot_name)
    noted: dict[str, TakeoverNote | None] = {"note": None}

    def _noted(note: TakeoverNote) -> None:
        noted["note"] = note

    published = None
    registered = False
    pending_backfills: list[tuple[str, dict]] = []
    try:
        published = await _rehydrate_slot_from_history_noted(
            state,
            slot_name,
            kiro_model_map=kiro_model_map,
            adopt_closed=adopt_closed,
            on_noted=_noted,
            pending_backfills=pending_backfills,
        )
        # Read before the exit work's first await: whether the body's slot
        # holds the key right now is the evidence the recheck below needs.
        registered = published is not None and state._slots.get(slot_name) is published
    finally:
        if noted["note"] is not None and published is not None:
            # The publication is final here, after the last refusal point: a
            # dismissal the key's close left owed is settled by it.
            SlotRegistry.settle_dismissal_on_publish(state, slot_name)
        if noted["note"] is not None and published is None:
            owed = SlotRegistry.retract_same_key_takeover(state, slot_name, noted["note"])
            if owed is None:
                # An earlier taker's write may have failed and left the
                # dismissal owed; this exit retries it when nobody stands.
                owed = SlotRegistry.owed_dismissal(state, slot_name)
            if owed is not None:
                # This was the last taker standing on a key a close handed
                # over with its marker unwritten; record the dismissal it owes.
                await asyncio.shield(
                    asyncio.to_thread(_takeover_ordering.record_deferred_dismissal, state, owed)
                )
        # A stamp an earlier publication won against and could not clear yet
        # is retried by every exit on the key.
        await asyncio.shield(
            asyncio.to_thread(_takeover_ordering.retry_owed_unstamp, state, slot_name)
        )
    # Exit work too, so a deletion during it is the retired case below.
    if state.conversation_log is not None:
        await _commit_tab_id_backfills(
            state, pending_backfills, driver="rehydrate_slot_from_history_async"
        )
    if registered:
        # A chat the startup restore could not read still waits for its approval mode.
        from kiro_crew.dashboard import chat_trust_restart

        await chat_trust_restart.chat_opened_late(state, slot_name)
    # Synchronous, after the last await: a slot that held the key as the body
    # returned and does not hold it now was retired meanwhile.
    if registered and state._slots.get(slot_name) is not published:
        return None
    if registered:
        from kiro_crew.dashboard import mate_thread_wakes

        if mate_thread_wakes.has_pending_report(state, slot_name):
            mate_thread_wakes.schedule_flush(state, slot_name)
    return published


async def _rehydrate_slot_from_history_noted(
    state: DashboardState,
    slot_name: str,
    *,
    kiro_model_map: dict[str, str] | None = None,
    adopt_closed: bool = False,
    on_noted: Callable[[TakeoverNote], None] | None = None,
    pending_backfills: list[tuple[str, dict]] | None = None,
) -> _ChatSlot | None:
    """:func:`_rehydrate_slot_from_history` with the disk reads off the loop.

    Same contract and return values as the synchronous form, including
    returning ``None`` for a session the user closed with ✕.

    Why split rather than simply wrapping the whole thing in
    ``asyncio.to_thread``: slot construction is loop-affine. It reaches
    ``get_or_create_slot`` → ``push_slots_update`` → ``_broadcast``, which uses
    ``asyncio.Queue.put_nowait`` and ``Event.set`` — neither thread-safe — and
    ``_spawn_ws_send``'s ``ensure_future`` raises off-loop. That raise lands in
    a broad ``except`` that marks every connected dashboard client dead and
    drops it *without a close frame*, so browsers never reconnect and stop
    receiving frames until a manual reload. ``restore_open_slots_async``
    documents the same invariant.

    So only the reads move: the metadata line, the chained message walk (tens of
    MB of read plus JSON parse on a large session) and the agent→model map.
    Everything that touches slot state runs on the loop, as the synchronous
    callers do. The reads are shared with the two bulk restore drivers via
    :func:`_prefetch_rehydrate_inputs`, so all three prefetch identically.

    Because the read is offloaded, the state it observed can be stale by the time
    the build runs. Both post-hop windows are re-checked below, synchronously and
    immediately before the build so no await can reopen them: the close tombstone
    (a ✕ during the read) and :func:`_deletion_during_read` (the session deleted,
    or deleted and recreated, during the read). Returning ``None`` for either is
    part of the contract — the callers already handle a ``None`` result. A delete still
    under way raises ``HistoryLockTimeout``, as a save in flight does.

    A rebuilt slot also gets its MCP-app claim recovery here, so every caller has
    it without asking; see the comment at that call for why it is not each
    caller's job.
    """
    if not state.conversation_log:
        return None
    slot_name = _normalize_slot_key(slot_name)
    if slot_name in state._slots:
        return state._slots[slot_name]
    history_key = slot_transcript_key(slot_name)
    conv_log = state.conversation_log

    # Same-key takeover note, BEFORE the read is dispatched. A truncating save
    # for this key can be mid-flight on a worker thread, and the prefetch below
    # serializes behind the per-session lock it holds — so an unannounced
    # resume would block through the save's file replace and then adopt the
    # truncated window as its live transcript. Marking the claim first makes
    # the save's commit gate refuse instead, and the read (however the lock is
    # granted) finds the transcript the truncation never changed. A claim that
    # already committed stays committed: this resume then knowingly reads the
    # post-rewrite transcript, the sequential "rewrite, then reopen" order.
    # Fire-and-forget — no branch on the outcome, the ordering does the work.
    # The transcript this resume is about to hydrate rides along: a teardown
    # whose own write routes to a LINKED transcript cannot see this resume in
    # the map while the read below is pending, and the declared target is what
    # lets it keep its ordering claim exactly when this resume reads its file.
    # The instant this rehydrate begins, read BEFORE the note and the wait:
    # the tombstone check further down compares against it, and so does the
    # note gate here. Taken after the wait it would postdate a close that
    # landed its tombstone inside the wait, and the tab the user dismissed
    # would be rebuilt as if it had still been open.
    started = time.time()
    # A rehydrate that begins AFTER the user closed this tab is reopening a
    # closed tab, not taking it over: the close's own tombstone already stands
    # (``note_slot_closed`` records it at the pop, before any of the close's
    # awaits), so the close must commit its archive and this read must find the
    # closed transcript -- the sequential history "close, then reopen". Marking
    # the close's claim here would make its archive lose to a reopen the user
    # issued after closing, and the close would then yield the key to a
    # rehydrate that the tombstone is about to refuse, or report a success it
    # never committed. So the note is skipped; the ORDERING WAIT below is not:
    # the read must still land after the close's write.
    # The tombstone gate and the takeover note, as one sync rule: a rehydrate
    # that began after the user's close is a reopen and notes nothing; one that
    # began before it records its takeover (and is refused at admission when the
    # key's watch cannot retain its declared target).
    note = _takeover_ordering.admit_rehydrate_takeover_note(
        state, slot_name, history_key, started=started, adopt_closed=adopt_closed
    )
    if note is not None and on_noted is not None:
        on_noted(note)
    # The note decides the ordering; this wait makes the read HONOR it. A save
    # the note just overtook still holds the per-session lock, and its refusal
    # lands the popped slot's unsaved rows append-safely under that lock before
    # releasing (the commit gate's fallback) — rows this resume's window must
    # carry, or the replacement publishes without them and its own later
    # truncating rewrite drops them from the transcript for good. The lock
    # cannot order the read by itself (the projection serves cached and
    # best-effort-locked reads), so the read waits for the claim table instead:
    # an overtaken claim retires only after its save exits the lock, appends
    # included. Off the loop, bounded — and fail-CLOSED on expiry: reading
    # anyway would hydrate exactly the unsettled window the wait exists to
    # prevent, so an expired wait raises the retryable lock-contention error
    # the read layer already speaks rather than serving that window.
    if SlotRegistry.takeover_ordering_pending(state, slot_name):
        if not await _await_takeover_ordering_settled(state, slot_name):
            raise HistoryLockTimeout(
                f"resume of {slot_name!r} would hydrate an unsettled transcript: "
                "a takeover-losing save is still in flight for its key"
            )

    reads = RestoreReads()
    _meta, _readable, messages, model_map, _member_id, agent, effort_marker = (
        await asyncio.to_thread(
            _prefetch_rehydrate_inputs,
            conv_log,
            history_key,
            adopt_closed=adopt_closed,
            kiro_model_map=kiro_model_map,
            reads=reads,
        )
    )
    # ``messages is None`` covers both "never persisted" and "closed with ✕"
    # — the prefetch already applied the same guards the synchronous form does.
    if messages is None:
        return None
    meta = _meta
    first_row_at, background_verified = await asyncio.to_thread(
        read_session_birth, conv_log, history_key, meta
    )
    # Read the spool HERE, before the build: an await after it would let a
    # deletion land while the published slot is held. Filesystem work stays in
    # the prefetch phase, the apply stays synchronous.
    #
    # The key is derived with ``session_key_for`` (no slot exists yet), the rule
    # ``effective_session_key`` applies. Not ``history_key``: that names the
    # transcript FILE, and a channel-born slot would be addressed as a
    # ``dashboard:`` session that does not exist.
    _claims = await asyncio.to_thread(
        _read_mcp_app_claims,
        session_key_for(slot_name, _metadata_codec.own_linked_session_key(meta, history_key)),
    )
    # Tab-close race: the close records its tombstone at once but persists
    # ``closed`` after its own awaits, so this metadata may still say open and a
    # rebuild would resurrect the tab and nudge into it. ``adopt_closed`` callers
    # (app-owned worker slots) opted into restoring a closed session.
    if not adopt_closed and slot_closed_since(state, slot_name, started):
        logger.info(
            "Rehydration abandoned: session %s was closed while its transcript loaded",
            slot_name,
        )
        return None
    # DELETION race, the same window and the same remedy the two bulk restore
    # drivers apply. This wrapper's read is offloaded too, so it carries the same
    # window — the guard is folded in here rather than left as the one uncovered
    # instance, because a class of defect handled at two of three call sites
    # simply returns through the third.
    #
    # NOT gated on ``adopt_closed``: that opt-in is about the ``closed`` FLAG (an
    # app-owned worker slot whose lifecycle belongs to the app), not about the
    # session having been permanently deleted. Nothing wants to resurrect a
    # deleted transcript.
    #
    # Synchronous and immediately before the build, so no await can reopen the
    # window it closes.
    if conv_log.delete_in_flight(history_key):
        # That delete has already looked for the slot it must remove, and can still be
        # refused: neither "gone" nor a chat to build. The caller asks again.
        raise HistoryLockTimeout(f"{slot_name!r} is being deleted")
    gone = _deletion_during_read(conv_log, history_key, meta, messages)
    if gone is not None:
        logger.info(
            "Rehydration abandoned: session %s was %s while its transcript "
            "loaded; refusing to rebuild a slot whose flush would rewrite it",
            slot_name,
            gone,
        )
        return None
    _restored = _rehydrate_slot_from_history(
        state,
        slot_name,
        kiro_model_map=model_map,
        adopt_closed=adopt_closed,
        _prefetched_meta=meta,
        _prefetched_messages=messages,
        _prefetched_member_identity=_member_id,
        _prefetched_agent=agent,
        _prefetched_effort_marker=effort_marker,
        _prefetched_first_row_at=first_row_at,
        _prefetched_background_verified=background_verified,
        pending_backfills=pending_backfills,
        _reads=reads,
    )
    if _restored is not None:
        # Claim recovery belongs HERE, not in each caller: this function is how
        # anything outside this module rebuilds one slot from disk by TARGETED
        # history rehydration -- `channel_slots.surface_channel_session` reaches a
        # slot by its own route, so "the only way" would overstate it -- and it has
        # eight such callers (members, messaging, files, two in the Slack
        # gateway, Issue Radar, the app SDK's `restore`). Hooking them one at a time is how
        # the bulk drivers were first wired and two of four were missed; a caller
        # added later would silently restore a row whose flag the crash lost.
        #
        # SYNCHRONOUS, and after the build so the slot the recovery may mark dirty
        # is the one the caller receives. No await may separate the deletion
        # re-check above from this line, which is why the spool read happened back
        # in the prefetch phase -- the apply itself only touches memory.
        #
        # The live-slot early return above is deliberately NOT covered: nothing was
        # read from disk there, its flags are already in memory, and messaging's
        # cache hit would pay a spool scan per lookup.
        _reconcile_mcp_app_claims(_restored, _claims)
    return _restored


async def _await_takeover_ordering_settled(state: DashboardState, slot_name: str) -> bool:
    """Wait, on the event loop, for a takeover-losing save on *slot_name* to settle.

    The read half of the takeover-ordering contract. A claim the takeover note
    marked overtaken belongs to a save the commit gate refuses — and, for a
    hand-over write (``_pending_rewrite``, no snapshot), one that lands the
    popped slot's unsaved rows append-safely under its per-session lock before
    releasing. The claim is retired only after that lock exits, so its absence
    is one half of the signal that the rows a takeover's read must observe are
    on disk. The other half is the key's takeover WATCH: a truncating save
    still in dispatch has no claim to wait on, but the takeover note that
    preceded this wait bumped the open watch, so that save's claim is born
    overtaken at registration and the same refused-save append follows —
    waiting through the watch's truncating holders covers the dispatch gap a
    claims-only wait leaves open (a resume could otherwise outrun the save it
    overtook and hydrate a window the fallback appends behind). The lock
    itself cannot give this ordering: the transcript projection serves
    mtime-cached reads and takes its fill lock best-effort, so a read can
    return pre-append bytes while the refused save is still inside its region.

    Waits ON THE LOOP (:meth:`SlotRegistry.await_takeover_ordering_settled`):
    the saves it waits for run on the default executor, and a waiter parked
    there would hold the very thread one of them needs, so a burst of resumes
    could starve the saves into this wait's own timeout. Bounded by the same
    deadline the save's own cross-process acquire polls to (an overtaken save
    can sit queued behind another writer for that long before it appends),
    plus write headroom. Returns ``True`` once settled and ``False`` on expiry
    — and expiry must fail CLOSED at the caller: a resume that reads anyway
    hydrates a window whose missing tail a later truncating rewrite by the
    hydrated replacement silently deletes, so the callers refuse with a
    retryable error instead of serving unsettled history.
    """
    budget = _FLOCK_ACQUIRE_TIMEOUT_S + 2.0
    if await SlotRegistry.await_takeover_ordering_settled(state, slot_name, budget):
        return True
    logger.warning(
        "Resume of %s refused: a takeover-losing save is still in flight "
        "after %.1fs, and reading now would hydrate a window the refused "
        "save appends behind",
        slot_name,
        budget,
    )
    return False


def _prefetch_recent_session(
    conv_log: ConversationLog,
    key: str,
    session: dict,
    *,
    folders_only: bool,
    cutoff: float | None,
    row_tail: (
        Callable[[ConversationLog, str, dict, str, tuple[str, str] | None], list[dict] | None]
        | None
    ) = None,
    reads: RestoreReads | None = None,
) -> tuple[
    dict | None, list[dict] | None, tuple[str, str] | None, str | None, bool, list[dict] | None
]:
    """Read one candidate session's metadata + transcript, off the loop.

    Applies the selection filters BETWEEN the two reads so a session that is
    going to be skipped never pays for its transcript walk — the metadata read is
    what the filters need, and it is the cheap one.

    *row_tail* lets the caller build the session as a sidebar row: given the
    log, the key, the metadata, the slot name and the member identity, it returns the bounded tail
    rows to stand in for the window (the transcript is then not read, and the
    messages value is ``None``), or ``None`` to read the window as usual. The
    sixth value is that tail.

    *reads* is filled here with what the build of this session takes from it, the config
    and the agent→model map, so the build reads no file.

    Raises ``OSError`` for a session whose line cannot be read, whatever the read raised,
    while its row says this pass builds it: it was not shown to be closed. Returns
    ``(None, None, None, None, False, None)``
    for a session this pass must skip (not folder'd / pinned under ``folders_only``, closed
    with ✕, or outside the mtime window). The third element is the prefetched
    ``_member_restore_identity`` answer — dm.json is file IO too, and the apply
    half is loop-affine. Pure disk work: no slot state is touched, so the whole
    function is safe in ``asyncio.to_thread`` while the loop-affine apply half
    stays on the loop.
    """
    failed: Exception | None = None
    try:
        meta, readable = conv_log.get_metadata_status(key)
    except Exception as error:  # noqa: BLE001 -- one more way a line cannot be read
        meta, readable, failed = {}, False, error
    if not readable:
        if not recent_session_wanted(session, session, folders_only=folders_only, cutoff=cutoff):
            return None, None, None, None, False, None
        from kiro_crew import history_patience

        history_patience.refuse_silent(conv_log._path(key))
        raise OSError("its first line cannot be read") from failed
    if not meta:
        # No metadata line at all. ``list_sessions()`` is a SNAPSHOT taken one
        # thread hop before this read, so a session can be
        # deleted in between and still appear in the list. There is nothing to build
        # from, and
        # building anyway is destructive rather than merely useless: an empty
        # ``meta`` sails past the folder/pin/closed/cutoff filters below (all of
        # which read falsy), reaches ``get_or_create_slot``, and registers a
        # PHANTOM slot whose next flush RECREATES the transcript the user
        # deleted. ``_rehydrate_slot_from_history`` already refuses on empty
        # metadata for exactly this reason ("don't create a phantom slot"); this
        # makes the recent-sessions path agree with it.
        return None, None, None, None, False, None
    if not recent_session_wanted(meta, session, folders_only=folders_only, cutoff=cutoff):
        return None, None, None, None, False, None
    (reads if reads is not None else RestoreReads()).session_tree(meta)
    if reads is not None:
        reads.config()
        reads.model_map(meta)
    slot_name = _recent_session_slot_name(key) or ""
    member_identity = _member_restore_identity(slot_name)
    agent = _restored_agent_name(
        _metadata_codec.own_linked_session_key(meta, key) or slot_transcript_key(slot_name or key),
        meta,
        line_of=(conv_log, key),
    )
    effort_marker = _has_validated_effort_marker(meta.get("reasoning_effort"))
    tail = (
        row_tail(conv_log, key, meta, slot_name, member_identity) if row_tail is not None else None
    )
    if tail:
        return meta, None, member_identity, agent, effort_marker, tail
    return (
        meta,
        _restored_rows.read(conv_log, key),
        member_identity,
        agent,
        effort_marker,
        None,
    )


def _apply_recent_session(
    state: DashboardState,
    key: str,
    slot_name: str,
    session: dict,
    meta: dict,
    messages: list[dict],
    *,
    conv_log: "ConversationLog",
    kiro_model_map: dict[str, str],
    restore_cfg: "KiroCrewConfig | None",
    member_identity: tuple[str, str] | None = _IDENTITY_UNRESOLVED,
    agent: str | None = None,
    effort_marker: bool = False,
    first_row_at: str | None = None,
    background_verified: bool = False,
    pending_backfills: list[tuple[str, dict]] | None = None,
    lazy_tail: list[dict] | None = None,
) -> None:
    """Build the slot for one prefetched recent session.

    *lazy_tail* builds it as a sidebar row, as the open-tab restore does past
    its eager budget: every metadata field is applied, the bounded tail stands in
    for the sidebar summary, and the window loads on the slot's first read of
    ``messages`` (:class:`_PendingWindow`). *messages* is then ignored. Only the
    in-memory window waits; the transcript on disk is untouched, and the window
    that loads is the one an eager restore builds.

    LOOP-AFFINE — everything here mutates slot state, and slot creation
    broadcasts through ``asyncio.Queue.put_nowait`` / ``Event.set`` (neither
    thread-safe). Split out of :func:`_restore_recent_sessions_steps` so the
    synchronous generator and :func:`restore_recent_sessions_async` share one
    definition of the build while differing only in where the reads that feed it
    happen.

    *pending_backfills* collects the ``(key, fields)`` of any tab-id metadata
    backfill this slot mints, instead of firing it off the loop here. The async
    driver passes a list and DRAINS it (its ``os.replace`` committed) before it
    returns, so a caller's immediate on-loop transcript read right after restore
    cannot land inside that replace window and trip a Windows sharing violation.
    When ``None`` (the synchronous :func:`restore_recent_sessions` driver) the
    backfill fires off the loop as before. Mirrors the drain
    :func:`_rehydrate_slot_from_history` performs for the open-slot driver.
    """
    _restore_cfg = restore_cfg
    # Member keys resolve their pin from dm.json BEFORE construction (the
    # constructor's member-* reservation refuses a bare member key); a member
    # key without a binding is skipped, not published. Async callers prefetch
    # the binding read in their worker-thread step (this half is loop-affine);
    # the inline resolve serves synchronous callers.
    _member_identity = (
        _member_restore_identity(slot_name)
        if member_identity is _IDENTITY_UNRESOLVED
        else member_identity
    )
    if _member_identity is _SKIP_MEMBER_RESTORE or _member_identity is _DEFER_MEMBER_RESTORE:
        return
    if _is_app_owned_channel_row(meta, key):
        return
    from kiro_crew.dashboard import owed_tabs
    from kiro_crew.dashboard.chat_utils_slots import _publish_saved_link

    purpose = _metadata_codec.Recent(
        name=slot_name,
        member=_member_identity,
        agent=agent,
        cfg=_restore_cfg,
        model_map=kiro_model_map,
        effort_marker=effort_marker,
        first_row_at=first_row_at,
        background_verified=background_verified,
        listing=session,
        history_key=key,
    )
    # Captured before the slot is created, as in _rehydrate_slot_from_history, so
    # the rollback below drops only a restricted marker this call added.
    restricted_key = f"dashboard:{slot_name}"
    preexisting_restricted = restricted_key in state._restricted_keys
    slot_name = ClearedName(slot_name)
    # No channel origin here: the caller skips every non-dashboard key, so a
    # channel-born session never reaches this — ``channel_slot_reconciler`` owns
    # surfacing those.
    try:
        with owed_tabs.building(state, slot_name):
            slot = state.get_or_create_slot(slot_name, **_metadata_codec.slot_args(meta, purpose))
        # The title is the session list's (it names an untitled session after its
        # first message); every other field comes from the line, through the one
        # field table (``slot_persistence.metadata_codec``).
        applied = _metadata_codec.apply(state, slot, meta, purpose)
        _publish_saved_link(state, slot)
        slot._disk_older_generation = _write_guards.rotation_generation(meta)
        if applied.minted_tab_id is not None:
            slot._disk_tab_files.deletes = conv_log.watch_tab(applied.minted_tab_id)
            # restore_recent_sessions runs during on_startup (event loop live) — keep
            # the _locked flock/os.close off the loop via the off-loop backfill
            # helper. Dispatched AFTER the transcript read (the caller prefetches
            # messages first) so its os.replace() cannot race the read of the same
            # file — see the equivalent note in _rehydrate_slot_from_history.
            #
            # Reading first makes THIS slot's own read quiescent, but firing the
            # backfill off the loop here still leaves its os.replace in flight when
            # the restore driver returns. A caller that reads this transcript on the
            # loop right after restore (a sidebar read, a resume) can then land inside
            # the replace window — the same Windows sharing violation. When the driver
            # supplies a drain list we hand the backfill to it so the replace is
            # committed before the driver returns; otherwise it fires off the loop.
            if pending_backfills is not None:
                pending_backfills.append((key, {"tab_id": applied.minted_tab_id}))
            else:
                update_metadata_off_loop(conv_log, key, {"tab_id": applied.minted_tab_id})
        if lazy_tail is not None:
            # Same as the open-tab row in _rehydrate_slot_from_history: the loader
            # keeps the parsed fields its settle needs, never the raw line, and a
            # row that can wait carries no local-turn marker.
            slot._lazy_tail = lazy_tail
            applied.meta = {}
            slot._lazy_window = _PendingWindow(state, key, applied)
            slot._dirty = False
            logger.info("Restored session %s (%s) as a sidebar row", slot_name, slot.title)
            return
        # See the equivalent line in _load_rehydrated_window.
        older = _restored_rows.window_start(messages, _WINDOW_ROWS)
        _restored_rows.set_frozen_prefix(slot, messages, older)
        for m in messages[older:]:
            role = m.get("role", "assistant")
            cls = m.get("cls") or default_row_cls(role)
            content = m.get("content", "")
            # CONTENT is redacted on load; META is deferred to the emit sites.
            # See the equivalent loop in _rehydrate_slot_from_history for the
            # measured rationale (content ~0.4s / ~204 readers, meta ~5.5s /
            # 31 readers that touch only control fields outside the emit sites).
            if role != "user":
                content = redact_display_content(content)
            slot.append(
                role,
                content,
                cls,
                ts=m.get("ts", ""),
                broadcast=False,
                # Blocked-link records bounded where the slot retains them; see the
                # equivalent append in _rehydrate_slot_from_history.
                meta=(
                    with_bounded_redaction_records(m["meta"])
                    if isinstance(m.get("meta"), dict)
                    else None
                ),
                mint_mid=False,
            )
            # See the equivalent call in _rehydrate_slot_from_history.
            carry_provenance(slot.messages[-1], m)
            remember_unknown_row_fields(slot, m)
            _attach_variants(slot, m)
        slot.drain()
        slot._resumed_count = len(slot.messages)
        # Loaded window is the on-disk window region; older lines (counted in
        # _disk_older_count above) are the frozen prefix saves never rewrite.
        slot._disk_window_len = len(slot.messages)
        slot._dirty = False
        # The held notes the window already delivered, the local-turn marker and
        # the title refresh mark: the fields whose read needs the loaded window.
        applied.settle(messages)
        logger.info("Restored session %s (%s)", slot_name, slot.title)
    except BaseException:
        # Undo the half-built slot: left in state._slots, the drivers' dedup guard
        # would skip this session's real restore for the process lifetime.
        state._slots.pop(slot_name, None)
        if not preexisting_restricted:
            state._restricted_keys.discard(restricted_key)
        raise
