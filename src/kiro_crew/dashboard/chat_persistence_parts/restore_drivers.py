"""The restart restore drivers.

The open-tab restore (its plan, the restore budget, the bounded tail of a tab
built as a row and the reports of the tabs left unrestored) and the
recent-session restore, each with its async twin, and the MCP-app claim recovery
a restored slot awaits. Composed onto :mod:`kiro_crew.dashboard.chat_persistence`;
see this package's ``__init__``. New restore driver steps go here.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Collection, Iterable, Iterator, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from kiro_crew.dashboard.state import SlotOrigin

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_persistence import (
        RESTORE_SLOT_BUDGET,
        ConversationLog,
        DashboardState,
        FolderNotAnswering,
        NoAnswer,
        RestoreFiles,
        RestoreReads,
        _apply_recent_session,
        _apply_restored_open_slot,
        _ChatSlot,
        _commit_tab_id_backfills,
        _deletion_during_read,
        _has_validated_effort_marker,
        _local_turn_generation,
        _member_restore_identity,
        _prefetch_recent_session,
        _prefetch_rehydrate_inputs,
        _read_mcp_app_claims,
        _read_open_slot_focus,
        _read_open_slots_snapshot,
        _recent_session_slot_name,
        _reconcile_mcp_app_claims,
        _recover_mcp_app_claims,
        _restored_agent_name,
        _sanitize_open_slot_key,
        _sync_dashboard_slots,
        _transcripts_may_be_remote_only,
        _unsaved_notice,
        _window_tail,
        crew_bound_on_disk,
        effective_session_key,
        first_row_time,
        foreground_slot_keys,
        kept_like_pinned,
        kept_only_by_snooze,
        live_loop_slot_keys,
        logger,
        notify_left_in_history,
        recent_candidates,
        recent_enough,
        redact_display_content,
        slot_closed_since,
        slot_transcript_key,
        snooze_room,
        stored_loop_slot_keys,
    )


#: How many open tabs the startup restore builds with their window loaded,
#: newest first. Every tab after these comes back as a sidebar row whose window
#: loads when the tab is first opened (or anything else first reads its rows),
#: so boot cost stops scaling with the size of every transcript ever left open.
EAGER_WINDOW_RESTORES = 8

#: Rows of a sidebar row's newest tail read at restore. The sidebar summary
#: (last message, its options, the unread watermark, the interrupted flag)
#: projects from these until the window loads.
LAZY_TAIL_ROWS = 100


#: The origins of a tab a person opened: the dashboard's own, and an untagged
#: tab from a build that did not record one.
_PERSON_ORIGINS = frozenset({"", SlotOrigin.USER})


def _window_can_wait(meta: dict) -> bool:
    """Whether a tab's window may load after startup instead of during it.

    Only a person's own dashboard tab waits. Something other than the person
    drives every other kind -- a linked channel, cron or workflow session, an
    app, a remote binding -- and its next delivery would arrive on a path that
    reads the window before anyone opens the tab. A session another session
    created waits too: its deliveries (session_send, retry, read) load the
    window off the loop before they read it. Not either when the line carries a local turn the previous process
    never tore down, nor held notes: settling those reconciles rows into the
    window, and the sidebar would show the tab as it was before that settles.
    The two kinds only the slot key can tell (a crew member's tab, a crew worker
    bound to an open work item) are asked by :func:`_prefetch_open_slot_inputs`.
    """
    return (
        str(meta.get("origin") or "") in _PERSON_ORIGINS
        and not meta.get("linked_session_key")
        and not meta.get("app")
        and not meta.get("remote_slot")
        and not _local_turn_generation(meta)
        and not meta.get("deferred_notes")
    )


def _may_restore_as_row(restored: int, key: str, looped: "AbstractSet[str] | None") -> bool:
    """Whether the open-tab restore may build *key* as a sidebar row.

    Past the newest :data:`EAGER_WINDOW_RESTORES` tabs only, and never a tab an
    armed auto-nudge loop drives (its next fire reads the window), nor any tab
    while which tabs a loop drives is unknown.
    """
    return restored >= EAGER_WINDOW_RESTORES and looped is not None and key not in looped


#: The longest text a sidebar row's tail keeps of one row. A longer message keeps
#: its start (the sidebar preview) and its end (where a closing options line
#: sits), joined by an ellipsis line.
TAIL_TEXT_BOUND = 4096
#: The longest presentation class a tail row keeps; a longer one is dropped. The
#: summary reads a class only for a stop or permission marker, both short.
_TAIL_CLS_BOUND = 1024
#: The one-word markers the summary reads off a tail row's ``meta``: a notice's
#: ``kind`` and ``notice`` (``is_system_notice``), a dispatching inject's
#: ``injectKind`` (``_is_turn_inject``), and the applied quiet end's trusted tool
#: identity and flag (``is_quiet_end_row``), without which a turn that ended
#: through ``nothing_to_do`` reads as interrupted until the window loads, and a
#: boot's Trust row's ``approval_mode``, by which ``is_restart_notice`` knows a kept
#: row an earlier release wrote with no ``kind``, and a note chip's
#: ``optionAction`` (``is_option_note_row``), without which the ask the chip
#: answered reads as waiting on the person, and the mark of a row the person wrote
#: (``human``), by which the notification inbox names what they asked, and of one that
#: joined a running turn (``steer``), by which it finds where the turn began, and the ids of
#: the deliveries a row took (``inboxDeliveryId``), by which ``cut_turn`` tells a wake-up, with the marks of an
#: automatic retry (``recoveryTurnId``, ``cutTurn``).
#: Each is kept only as a short scalar, or a short list of them for the ids; a posted note's ``noteSession`` stamp
#: (``is_posted_note_row``) is kept as ``True``, since the summary reads it as a flag
#: and a session key can run past the bound. Every other key (tool payloads,
#: variants, records) is left out of the tail.
_TAIL_META_KEYS = (
    "kind",
    "injectKind",
    "notice",
    "tool_name",
    "mcp_server",
    "ends_turn",
    "approval_mode",
    "optionAction",
    "human",
    "steer",
    "inboxDeliveryId",
    "recoveryTurnId",
    "cutTurn",
)
_TAIL_SCALAR_BOUND = 128
_TAIL_LIST_BOUND = 32


def _bounded_text(text: str) -> str:
    if len(text) <= TAIL_TEXT_BOUND:
        return text
    half = TAIL_TEXT_BOUND // 2
    return f"{text[:half]}\n…\n{text[-half:]}"


def _short_scalar(value: object) -> object | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and len(value) <= _TAIL_SCALAR_BOUND:
        return value
    return None


def _tail_meta_value(value: object) -> object | None:
    """*value* when a tail row keeps it: a short scalar, or a short list of them."""
    if isinstance(value, list):
        short = 0 < len(value) <= _TAIL_LIST_BOUND
        return value if short and all(_short_scalar(one) is not None for one in value) else None
    return _short_scalar(value)


def _display_tail(rows: list[dict], *, raw: bool = False) -> list[dict]:
    """A sidebar row's tail: a bounded projection of what the summary reads.

    The tail stands in for the window in every summary read (the newest row's
    time, the last message and its options, the interrupted flag, the source-link
    chips), and it lives as long as the row stays unopened, so it keeps only
    those fields and bounds each one. Non-user content is redacted exactly as the
    window replay redacts it, before it is bounded, so a credential a legacy or
    agent-written row carries never reaches the sidebar raw. *raw* leaves each text as
    it is stored, for a caller that keeps no row and shows only what a summary made of
    it, which redacts that itself.
    """
    shown: list[dict] = []
    for m in rows:
        if not isinstance(m, dict):
            continue
        role = m.get("role", "assistant")
        role = role if isinstance(role, str) and len(role) <= _TAIL_SCALAR_BOUND else ""
        content = m.get("content", "")
        content = content if isinstance(content, str) else ""
        if not raw:
            content = _bounded_text(content if role == "user" else redact_display_content(content))
        row: dict = {"role": role, "content": content}
        if isinstance(ts := m.get("ts"), str) and len(ts) <= _TAIL_SCALAR_BOUND:
            row["ts"] = ts
        if isinstance(cls := m.get("cls"), str) and len(cls) <= _TAIL_CLS_BOUND:
            row["cls"] = cls
        meta = m.get("meta")
        if isinstance(meta, dict):
            kept = {
                key: value
                for key in _TAIL_META_KEYS
                if (value := _tail_meta_value(meta.get(key))) is not None
            }
            if meta.get("noteSession"):
                kept["noteSession"] = True
            if kept:
                row["meta"] = kept
        shown.append(row)
    return shown


def _prefetch_open_slot_inputs(
    conv_log: ConversationLog,
    history_key: str,
    *,
    reads: RestoreReads,
    lazy: bool,
) -> tuple[
    dict,
    bool,
    list[dict] | None,
    dict[str, str] | None,
    tuple[str, str] | None,
    str | None,
    bool,
    list[dict] | None,
]:
    """The open-tab restore's read for one tab, off the loop. BLOCKING.

    :func:`_prefetch_rehydrate_inputs`, plus an eighth value: the tail rows of a
    tab built as a sidebar row, else ``None``. With *lazy* and a person's own tab
    whose window can wait, the transcript is read only as far as that bounded
    tail; the messages value is then ``None`` and the tail is not. A tab whose
    tail holds no row at all takes the full read, so a fork whose rows all live
    in its ancestors still shows what it says. *reads* holds what every tab reads alike;
    the config is loaded here, so the apply half finds it loaded.

    Raises ``NoAnswer`` when the tab's file is silent: the restore counts such files.
    """
    if lazy:
        slot_name = history_key.removeprefix("dashboard:")
        meta, readable = conv_log.get_metadata_status(history_key)
        if (
            readable
            and meta
            and not meta.get("closed")
            and _window_can_wait(meta)
            and _member_restore_identity(slot_name) is None
            and not crew_bound_on_disk(slot_name)
        ):
            tail = _display_tail(conv_log.read_messages_chained_tail(history_key, LAZY_TAIL_ROWS))
            if tail:
                reads.config()
                return (
                    meta,
                    readable,
                    None,
                    reads.model_map(meta),
                    None,
                    _restored_agent_name(history_key, meta, line_of=(conv_log, history_key)),
                    _has_validated_effort_marker(meta.get("reasoning_effort")),
                    tail,
                )
    inputs = _prefetch_rehydrate_inputs(
        conv_log,
        history_key,
        with_status=True,
        tail_window_above=_window_tail.TAIL_WINDOW_THRESHOLD_BYTES,
        reads=reads,
    )
    if not inputs[1]:
        from kiro_crew import history_patience

        history_patience.refuse_silent(conv_log._path(history_key))
    return (*inputs, None)


def _recent_row_tail(
    conv_log: ConversationLog,
    history_key: str,
    meta: dict,
    slot_name: str,
    member_identity: tuple[str, str] | None,
) -> list[dict] | None:
    """The tail a recent session is built from as a sidebar row, or ``None``. BLOCKING.

    The open-tab restore's row test (:func:`_prefetch_open_slot_inputs`) applied
    to a recent session: only a person's own tab whose window can wait, never a
    crew member's tab or a crew worker bound to an open work item. A tail with no
    row at all returns ``None``, so the caller takes the full read.
    """
    if (
        not slot_name
        or not _window_can_wait(meta)
        or member_identity is not None
        or crew_bound_on_disk(slot_name)
    ):
        return None
    return _display_tail(conv_log.read_messages_chained_tail(history_key, LAZY_TAIL_ROWS)) or None


def _loop_slot_keys() -> set[str] | None:
    """The slot keys an armed auto-nudge loop drives, or ``None`` if unknown. BLOCKING."""
    looped = live_loop_slot_keys()
    return stored_loop_slot_keys() if looped is None else looped


def _open_slot_transcript_key(transcripts: "dict[str, str] | None", key: str) -> str:
    """The transcript of open tab *key*: the one the snapshot recorded, else by name."""
    return (transcripts or {}).get(key) or slot_transcript_key(key)


def _open_slot_restore_plan(
    conv_log: ConversationLog,
    keys: list[object],
    transcripts: "dict[str, str] | None" = None,
    *,
    budget_room: int,
    stamps: "Mapping[str, tuple[int, ...] | None] | None" = None,
    focus: "tuple[str, list[str]] | None" = None,
) -> tuple[list[object], set[str] | None]:
    """Order the open-tab keys focus first and read which tabs a loop drives. BLOCKING.

    The tab focused at the last shutdown comes first, then the tabs that were
    visible beside it, then the rest newest first. When the keys outnumber *budget_room*,
    the tabs the restore budget still admits, newest is the later of the transcript mtime
    and a validated wake time that is not in the future. Thus the budget keeps a recently
    woken tab as recently used without rewriting its message time or mtime. When every
    key fits, the order picks no tab for History, so newest is the mtime alone and the
    plan reads no metadata line. The second value is the set of slot keys an armed
    auto-nudge loop drives, a restart record names or an interrupted job's turn waits
    for (always restored), or ``None`` when the loop store cannot be read; the restore
    then applies no budget rather than leave a loop's tab unbuilt, which ends the loop.

    *stamps* is each tab's ``ConversationLog.file_identity`` and *focus* what
    ``_read_open_slot_focus`` answers, for a caller that has them; without them each
    transcript is stat'd and the registry read here.
    """
    # Imported here: this function runs in the chat_persistence namespace (see
    # this package's __init__), and that module does not import wake_activity.
    from kiro_crew import history_patience
    from kiro_crew.dashboard.snooze_values import wake_activity

    def _woke(key: str) -> float:
        try:
            meta, ok = conv_log.get_metadata_status(_open_slot_transcript_key(transcripts, key))
        except Exception:  # noqa: BLE001 -- an unreadable line ranks by its file time
            return 0.0
        return wake_activity(meta) if ok else 0.0

    def _mtime(raw: object) -> float:
        key = _sanitize_open_slot_key(raw)
        if key is None:
            return 0.0
        woken = woke.get(key, 0.0)
        if stamps is not None:
            # A stamp's first field is the mtime in nanoseconds.
            stamp = stamps.get(key)
            return max(stamp[0] if stamp is not None else 0.0, woken * 1e9)
        mtime = conv_log.session_mtime(_open_slot_transcript_key(transcripts, key))
        return max(float(mtime) if isinstance(mtime, (int, float)) else 0.0, woken)

    focused, visible = _read_open_slot_focus() if focus is None else focus
    rank: dict[str, int] = {}
    for position, raw in enumerate([focused, *visible]):
        name = _sanitize_open_slot_key(raw)
        if name is not None:
            rank.setdefault(name, position)

    woke: dict[str, float] = {}
    if len(keys) > budget_room:
        # Through read_each, as the budget's own line reads, so a transcript that gives
        # no answer holds no start: it ranks by its file time.
        ranked = dict.fromkeys(k for k in map(_sanitize_open_slot_key, keys) if k and k not in rank)
        try:
            woke = dict(history_patience.read_each(_woke, list(ranked)))
        except FolderNotAnswering:
            logger.debug("restore plan: no wake time read; the folder gives no answer")

    def _order(raw: object) -> tuple[int, float]:
        name = _sanitize_open_slot_key(raw)
        if name in rank:
            return (0, float(rank[name]))
        return (1, -_mtime(raw))

    looped = _loop_slot_keys()
    if looped is not None:
        # A chat a restart record names is built like a looped one: the resume
        # acts only on built tabs, so one left in History would never resume. So is
        # one the last stop left a turn to: an interrupted job's, or one about an approval
        # card it closed.
        from kiro_crew.dashboard.approval_news import owed_worker_names
        from kiro_crew.dashboard.interrupted_job_turns import pending_wake_names
        from kiro_crew.dashboard.restart_resume import recorded_slot_names

        looped = looped | recorded_slot_names() | pending_wake_names() | owed_worker_names()
    return sorted(keys, key=_order), looped


def _restore_queue(
    state: DashboardState, keys: list[object], passed_over: set[str]
) -> "Iterator[tuple[int, object]]":
    """Yield ``(index, key)`` in restore order, pulling forward tabs someone asked for.

    A tab asked for (:func:`owed_tabs.ask`: a client focused it, or a request names it)
    while the restore still owes it moves to the front of what is left. *keys* is
    reordered in place, so ``keys[index:]`` is always the unread remainder, which the
    abort path carries. *passed_over* is the tabs the caller left to the restore budget
    when their turn came: one asked for after that is taken out of it and queued again.
    A filed or pinned chat the registry does not list joins the queue when it is asked for.
    """
    from kiro_crew.dashboard import owed_tabs

    # A focus reported before the owed keys were published (while the snapshot was
    # still being read) was not enqueued by the report; the live foreground is the
    # newer answer, so it goes ahead of the saved focus.
    live = foreground_slot_keys(state)
    for name in sorted(live, key=lambda k: k == state.last_focused_slot):
        owed_tabs.ask(state, name)
    index = 0
    while True:
        asked = state.restore_front_keys
        moved = 0
        while asked:
            wanted = asked.pop(0)
            if wanted in passed_over:
                passed_over.discard(wanted)
                keys.insert(index + moved, wanted)
                moved += 1
                continue
            for at in range(index + moved, len(keys)):
                if _sanitize_open_slot_key(keys[at]) == wanted:
                    keys.insert(index + moved, keys.pop(at))
                    moved += 1
                    break
            else:
                if owed_tabs.owes(state, wanted):
                    keys.insert(index + moved, wanted)
                    moved += 1
        if index >= len(keys):
            return
        yield index, keys[index]
        index += 1


def _over_restore_budget(state: DashboardState, key: str, looped: set[str] | None) -> bool:
    """Whether *key* is past the restore budget and not driven by a loop."""
    if looped is None or key in looped:
        return False
    return state.live_slot_count() >= RESTORE_SLOT_BUDGET


def _kept_past_budget(
    conv_log: ConversationLog,
    key: str,
    transcripts: "dict[str, str] | None" = None,
    *,
    room: bool = True,
) -> bool:
    """Whether slot *key* takes the normal path past the budget. BLOCKING.

    True for a pinned tab, for a snoozed tab while *room*
    (``channel_slots.snooze_room``; this read only filters, and the async restore
    reads the room again right before it builds such a tab), for a tab in a folder (the recent-sessions restore
    and the channel reconciler rebuild every foldered tab whatever its age, so
    leaving one out here would neither hold the budget nor keep it in History),
    for a crew worker tab bound to an open work item (the wake gate reads a
    worker with no slot as closed), and for one with no
    readable local metadata: an unreadable read or an absent transcript costs
    the normal path no transcript read, and that path's own guards decide
    whether the key stays in the reopen seed (unreadable, or remote-only after a
    remote authority restore) or goes.
    """
    meta, readable = conv_log.get_metadata_status(_open_slot_transcript_key(transcripts, key))
    if not readable or not meta or bool(meta.get("folder_id")):
        return True
    if kept_like_pinned(meta.get("pinned"), meta.get("snoozed_until"), snooze_room=room):
        return True
    return crew_bound_on_disk(key)


def _report_restore_budget(state: DashboardState, skipped: int) -> None:
    if not skipped:
        return
    logger.info(
        "restore_open_slots: left %d older tab(s) in history; the restore budget "
        "is %d open sessions",
        skipped,
        RESTORE_SLOT_BUDGET,
    )
    notify_left_in_history(state, "moved_to_history_startup", skipped, limit=RESTORE_SLOT_BUDGET)


def _restore_open_slots_steps(state: DashboardState) -> "Iterator[int]":
    """Drive the open-tab restore one tab at a time, yielding the running count.

    Exposed as a generator so a plain synchronous caller
    (:func:`restore_open_slots`) can spin through it. The event-loop path does
    NOT drive this generator: it needs each per-tab disk read hoisted into a
    worker thread, which a synchronous generator cannot express, so
    :func:`restore_open_slots_async` runs its own prefetch-then-apply loop over
    the same shared helpers (:func:`_read_open_slots_keys`,
    :func:`_sanitize_open_slot_key`, :func:`_prefetch_rehydrate_inputs`). See
    :func:`restore_open_slots` for the behavioural contract.
    """
    if not state.conversation_log:
        # Persistence is a no-op this process, so no listed tab went unshown: a real
        # zero, and one the dashboard must hear (see _report_restore_with_no_seed).
        _report_restore_with_no_seed(state)
        return
    keys, transcripts, known = _read_open_slots_snapshot()
    # An unknown set must not license the latch its caller flips, so say so before
    # returning: an unreadable registry is not an empty one. Published BEFORE the
    # report below, which reads it to decide which answer it is publishing.
    state.open_slots_knowable = known
    if not keys:
        # Both ways: a readable registry holding no keys reports a measured zero, and
        # an unreadable one reports that the set could not be learned. The second is
        # the state the user most needs to hear -- tabs may be missing and this boot
        # cannot say -- and reporting neither leaves the dashboard polling in silence.
        _report_restore_with_no_seed(state)
        return
    restored = 0
    # Rebound each pass so it reflects only THIS restore: a key that becomes
    # readable later must stop being carried, and a fresh set() keeps mutation
    # off the class-level frozenset baseline.
    unrestored: set[str] = set()
    state.unrestored_slot_keys = unrestored
    # The subset a reader is told about -- see _apply_restored_open_slot.
    dropped: set[str] = set()
    # Read once per restore: whether this boot's authority pair came from a
    # remote snapshot whose transcripts are fetched lazily (see
    # _transcripts_may_be_remote_only).
    preserve_remote_only = _transcripts_may_be_remote_only()
    # What every tab reads alike, read once.
    reads = RestoreReads()
    # Past the budget only a pinned or crew-bound tab is still built. The rest
    # stay in history, out of the reopen seed.
    budget_room = RESTORE_SLOT_BUDGET - state.live_slot_count()
    keys, looped = _open_slot_restore_plan(
        state.conversation_log, keys, transcripts, budget_room=budget_room
    )
    skipped = 0
    # Which key the loop is on, so an abort can name the ones it never read. A
    # generator is ABANDONED by a GeneratorExit thrown AT its yield rather than by
    # returning, so this driver reaches the same half-done state the async one does
    # on cancellation, and owes the same tail-carry.
    reached = 0
    try:
        for reached, raw in enumerate(keys):
            key = _sanitize_open_slot_key(raw)
            if key is None or key in state._slots:
                continue
            # Past the budget only a pinned or crew-bound tab is still built. The
            # rest stay in history, out of the reopen seed: they were not shown to
            # be unreadable.
            if _over_restore_budget(state, key, looped):
                try:
                    pinned = _kept_past_budget(
                        state.conversation_log, key, transcripts, room=snooze_room(state)
                    )
                except Exception:
                    logger.debug("restore_open_slots: pin read failed for %s", key, exc_info=True)
                    pinned = True
                if not pinned:
                    skipped += 1
                    yield restored
                    continue
            try:
                # Ask whether the metadata READ succeeded, not just whether it came
                # back empty (``with_status``) — see _prefetch_rehydrate_inputs.
                #
                # These reads MUST stay inside the per-tab guard. The async driver
                # has no except at its call site either, so anything escaping here
                # aborts dashboard startup and costs every LATER tab too.
                meta, readable, messages, model_map, member_identity, agent, effort_marker, tail = (
                    _prefetch_open_slot_inputs(
                        state.conversation_log,
                        _open_slot_transcript_key(transcripts, key),
                        reads=reads,
                        lazy=_may_restore_as_row(restored, key, looped),
                    )
                )
                restored += _apply_restored_open_slot(
                    state,
                    key,
                    meta=meta,
                    readable=readable,
                    messages=messages,
                    model_map=model_map,
                    member_identity=member_identity,
                    agent=agent,
                    effort_marker=effort_marker,
                    unrestored=unrestored,
                    preserve_remote_only=preserve_remote_only,
                    tail=tail,
                    dropped=dropped,
                    history_key=_open_slot_transcript_key(transcripts, key),
                    reads=reads,
                )
            except Exception:
                logger.debug("restore_open_slots: rehydrate failed for %s", key, exc_info=True)
                # Same epistemic position as an unreadable read: the session was not
                # shown to be gone, so keep its key rather than erasing the seed.
                unrestored.add(key)
                dropped.add(key)
                # No rollback here: _rehydrate_slot_from_history undoes its own
                # partial slot and restricted key, so every caller gets it rather
                # than only the ones that remembered to compensate.
            # Restore-time recovery of an app flag whose claim outlived it, after the
            # handler above rather than inside it: a failure here must not mark the
            # tab unrestored over a display flag. This driver's reads are inline by
            # construction, so the spool read is too.
            _recovered_slot = state._slots.get(key)
            # A sidebar row recovers its claims when its window loads.
            if _recovered_slot is not None and not _recovered_slot.window_pending:
                _recover_mcp_app_claims(_recovered_slot)
            # One yield point per tab, reached on EVERY outcome. A failing tab still
            # costs real I/O, so a run of failing tabs that skipped the yield would
            # monopolise the loop and feed the stall watchdog. The sync driver just
            # spins through it; the async driver has its own per-tab yield.
            yield restored
    except BaseException:
        # Every key from the one in hand onward is UNREAD, so it goes back into the
        # reopen seed -- see _carry_unread_slot_keys for why the latch flipping in the
        # caller's finally makes that the difference between a stale tab and a lost
        # one. ``BaseException`` because the throw that ends a generator is
        # GeneratorExit, which is not an Exception. Carrying the key in hand too even
        # when it restored is harmless: _persist_open_slots dedups the union.
        _carry_unread_slot_keys(keys[reached:], unrestored)
        raise
    if restored:
        logger.info("Restored %d open tab(s) from open_slots.json", restored)
    _report_restore_budget(state, skipped)
    # After the loop, so the counts are final. Not in a finally: on the abort path the
    # keys were just carried back into the seed, and this restore has no final answer
    # about them to record.
    _record_unrestored_open_tabs(
        state,
        listed=len(keys),
        restored=restored,
        kept=dropped,
        deferred=frozenset(state.deferred_member_slot_keys),
    )


def _carry_unread_slot_keys(raw_keys: "Sequence[object]", unrestored: set[str]) -> int:
    """Keep every key in *raw_keys* in the reopen seed; return how many were added.

    ``open_slots_restored`` stays down for a restore that did not run to the end,
    so a flush merges instead of pruning the file. This carry is the independent
    second half: unread keys join ``unrestored_slot_keys``, which
    ``_persist_open_slots`` folds into every snapshot. Either alone keeps the file
    whole, which matters on teardown, when later code may never run.
    """
    carried = 0
    for raw in raw_keys:
        key = _sanitize_open_slot_key(raw)
        if key is None or key in unrestored:
            continue
        unrestored.add(key)
        carried += 1
    return carried


def _record_unrestored_open_tabs(
    state: DashboardState,
    *,
    listed: int,
    restored: int,
    kept: "Iterable[str]",
    deferred: "Iterable[str]" = (),
) -> None:
    """Leave a durable account of the listed tabs that should be here and are not.

    *kept* is the DROPPED subset, not the whole reopen seed: a remote-only seed
    stays in the seed across boots (see :func:`_apply_restored_open_slot`) and
    would raise this notice on every healthy restart. *deferred* names the crewmate
    threads waiting for their retry: held like a dropped tab, but not counted.

    Blocking (one store read and one queued append per kept key); called from a
    worker thread, and only when a key was kept.

    Also publishes the dashboard's notice count here, so the number shown and the
    number logged are one count. ``unknowable`` rides on the same report: a
    registry that could not be read has no count, and a reader checking two
    fields eventually checks only the first.
    """
    keys = sorted(kept)
    # Before the notice: until it is published every seed key is held anyway.
    state.restore_deferred_slot_keys = frozenset(deferred)
    state.unrestored_slot_notice = {
        "count": len(keys),
        "keys": keys,
        "unknowable": not bool(getattr(state, "open_slots_knowable", True)),
    }
    if not keys:
        return
    try:
        from kiro_crew.crew_log import emit as crew_log_emit
    except Exception:  # pragma: no cover - crew log unavailable
        return
    if not crew_log_emit.enabled():
        return
    for key in keys:
        try:
            sid, _decided, _complete = crew_log_emit.slot_previous_store(key)
            if not sid:
                # No store under this slot to append to. The notice still carries the
                # key, which is the half the user acts on.
                continue
            crew_log_emit.on_open_tab_unrestored(
                sid, listed=listed, restored=restored, kept=len(keys)
            )
        except Exception:
            logger.debug("restore_open_slots: could not record the drop of %s", key, exc_info=True)


def _report_restore_with_no_seed(state: DashboardState) -> None:
    """Publish the settled report of a restore that had no keys to enumerate.

    An empty registry is an answer (a fresh install, every tab closed). Left
    unpublished, ``GET /api/chat/slots/unrestored`` says ``reported: false``
    forever, ``useUnrestoredTabs`` polls every 5s, and a failed poll after a
    gateway restart shows a "could not check restored tabs" error to a user who
    lost nothing. The publisher takes the measured-zero vs. unknowable answer from
    ``open_slots_knowable``. Only for an exit that FINISHED: a cancelled pass keeps
    ``None``.
    """
    _record_unrestored_open_tabs(state, listed=0, restored=0, kept=())


def restore_open_slots(state: DashboardState) -> int:
    """Restore the tabs the user had open at the previous shutdown.

    Reads ``<config_dir>/open_slots.json`` (written by
    ``DashboardState._persist_open_slots`` on every flush) and rehydrates
    each listed key from on-disk session metadata so it shows up in the
    Sessions sidebar exactly as it did before the restart — independent of
    the ``restore_window_minutes`` mtime cutoff used by
    ``restore_recent_sessions``.

    Path resolves through ``config_dir()`` (honors ``KIROCREW_HOME``) so
    dev/test instances with non-default homes don't read the production
    ``~/.kiro/crew`` snapshot.

    Returns the number of slots restored. Missing / malformed file is a
    no-op (returns 0). Sessions that have been explicitly closed
    (``meta.closed``) are skipped via _rehydrate_slot_from_history's own
    guard, so closing a tab and then restarting still loses the tab.

    Tabs are built newest first. Once ``live_slot_count()`` reaches
    ``RESTORE_SLOT_BUDGET`` only pinned tabs, tabs an armed auto-nudge loop
    drives and crew worker tabs bound to an open work item are still built; the
    rest stay in history, unrestored and undeleted, and one notification says so.

    Blocking: restores every tab without yielding. Startup on the event loop must
    use :func:`restore_open_slots_async` instead — see the note there.
    """
    restored = 0
    # Same condition the async driver spells out, read off the generator's own
    # lifecycle: a ``for`` over a generator only falls through when the generator
    # RETURNS, so reaching this line means every key was looked at (or there were
    # none). Anything that propagates -- including a raise from the snapshot read
    # itself -- skips it and leaves the latch down.
    enumerated = False
    try:
        for restored in _restore_open_slots_steps(state):
            pass
        enumerated = True
    finally:
        # The open-tab restore has run this boot (even for a missing/empty file),
        # so an empty ``_slots`` is authoritative and the flush may snapshot
        # open_slots.json again (see DashboardState._persist_open_slots).
        #
        # Unless the set was never KNOWABLE or this pass never reached its end:
        # then the latch stays down and the writers merge for the rest of the
        # process, deliberately failing closed. A process that never learned the
        # set must never prune it. The cost: a closed tab returns on next boot,
        # and with a REFUSED registry a newly opened tab is not saved at all.
        state.open_slots_restored = enumerated and bool(getattr(state, "open_slots_knowable", True))
    return restored


class _BeingDeleted(Exception):
    """A chat's permanent delete is under way: nothing builds it now."""


@dataclass
class _TabRun:
    """What the restore carries from one chat to the next, over both of its passes."""

    state: DashboardState
    conv_log: ConversationLog
    reads: RestoreReads
    files: RestoreFiles
    on_restored: "Callable[[str], Awaitable[None]] | None"
    #: The tabs kept in the reopen seed: not shown to be gone.
    unrestored: set[str]
    #: Of those, the ones a reader is told about -- see _apply_restored_open_slot.
    dropped: set[str]
    #: Tab-id backfills minted so far, for ``_commit_tab_id_backfills``.
    pending_backfills: list[tuple[str, dict]] = field(default_factory=list)
    #: Read once per restore (see _transcripts_may_be_remote_only).
    preserve_remote_only: bool = False
    #: How many tabs are back.
    restored: int = 0
    #: How many chats are back that no registry lists.
    unlisted: int = 0
    #: A close at or after this time stands, whatever the tab's line says yet. The screen
    #: pass and a try that failed can have built the tab since; one opened again has its slot.
    closed_since: float = field(default_factory=time.time)
    #: The tabs whose permanent delete was under way when their turn came.
    being_deleted: set[str] = field(default_factory=set)
    #: ``BootTabs.past_budget``. One only its snooze keeps reads the room before its build.
    past_budget: frozenset[str] = frozenset()
    #: The tabs past the budget nobody asked for: left in history, out of the reopen seed.
    passed_over: set[str] = field(default_factory=set)
    #: Whether the open-tab queue still runs. Until it ends, a tab in ``passed_over`` that
    #: someone asks for goes back into it, and the queue's end answers who waits for the rest.
    queue_open: bool = False
    #: The merges a channel's chat waits for (``late_merges.into``). The first stage builds none.
    late_merges_into: "Callable[[DashboardState, str], Collection[asyncio.Task[bool]]]" = (
        lambda _state, _history_key: ()
    )

    async def merged(self, history_key: str) -> None:
        """Return once nothing is merged into the transcript of *history_key* any more. The
        next chat does not wait for it."""
        if merges := self.late_merges_into(self.state, history_key):
            self.files.next_may_begin()
            await asyncio.wait(merges)


async def _restore_one_tab(
    run: _TabRun,
    key: str,
    history_key: str,
    *,
    lazy: bool,
    final: bool = True,
    progress: tuple[int, int] | None = None,
) -> None:
    """Read open tab *key* off the loop, build it on the loop, and answer who waits for it.

    With *final* off a later pass tries again what this one could not read, so nobody is told
    about that tab yet. *progress* is what ``restore_progress`` says once the tab is back.
    A tab that is being deleted is not built: that delete has already looked for the slot it
    must remove, and would leave this one behind. It is noted in ``being_deleted``.
    Raises only ``FolderNotAnswering`` and what ends the restore.
    """
    from kiro_crew.dashboard import owed_tabs

    state, conv_log, files = run.state, run.conv_log, run.files
    await run.merged(history_key)
    try:
        (
            meta,
            readable,
            messages,
            model_map,
            member_identity,
            agent,
            effort_marker,
            tail,
        ) = await files.read(
            _prefetch_open_slot_inputs, conv_log, history_key, reads=run.reads, lazy=lazy
        )
        first_row_at = (
            await files.read(first_row_time, conv_log, history_key, meta)
            if meta and not meta.get("created_at")
            else ""
        )
        # Past the budget a tab only its snooze keeps needs a place left after these reads,
        # which a new chat may take. A work-bound worker and an asked-for tab are built.
        snoozed_only = key in run.past_budget and kept_only_by_snooze(meta or {}, recent=False)
        if snoozed_only and await files.read(crew_bound_on_disk, key):
            snoozed_only = False
        # No await from here to the build.
        if conv_log.delete_in_flight(history_key):
            run.being_deleted.add(key)
            return
        if snoozed_only and not owed_tabs.asked_for(state, key) and not snooze_room(state):
            run.passed_over.add(key)
            if not (run.queue_open and files.holds_up_the_next()):
                # No queue takes the tab back: a later pass, or a build beside the others,
                # which the queue skips while it still lists it. Answer its waiters now.
                owed_tabs.settle(state, key)
            return
        with state.drop_slots_push():
            run.restored += _apply_restored_open_slot(
                state,
                key,
                meta=meta,
                readable=readable,
                messages=messages,
                model_map=model_map,
                member_identity=member_identity,
                agent=agent,
                effort_marker=effort_marker,
                first_row_at=first_row_at,
                unrestored=run.unrestored,
                # Opts into the post-hop re-checks (close tombstone + deletion): the
                # read ran in a worker thread, so its answers can have gone stale.
                conv_log=conv_log,
                started=run.closed_since,
                preserve_remote_only=run.preserve_remote_only,
                tail=tail,
                dropped=run.dropped,
                # Collect the tab-id backfill this slot mints instead of firing it
                # off the loop; the pass drains them before it returns.
                pending_backfills=run.pending_backfills,
                history_key=history_key,
                reads=run.reads,
            )
    except FolderNotAnswering:
        raise
    except Exception as error:
        _note_unread(key, error, files)
        run.unrestored.add(key)
        run.dropped.add(key)
    slot = state._slots.get(key)
    # Same recovery as the inline driver, with the spool read awaited: this runs on the
    # loop, where a scan would stall the gateway. A sidebar row recovers its claims when
    # its window loads.
    if slot is not None and not slot.window_pending:
        await _recover_mcp_app_claims_async(slot, files)
    if run.on_restored is not None and slot is not None:
        held = state.restore_progress
        if progress is not None and held is not None and held > (0, 0):
            # One that went on beside the others is counted with them already, and after
            # the last turn there is no count.
            state.restore_progress = max(progress, held)
        await run.on_restored(key)
    # Last, so whoever waited finds the chat as the restore leaves it, its approval mode
    # included. A key kept in the reopen seed was not shown to be gone.
    unread = key in run.unrestored
    if slot is not None or final or not unread:
        owed_tabs.settle(state, key, owed_tabs.LOADING if unread else owed_tabs.ABSENT)


async def _until_the_slow_ones_are_back(run: _TabRun) -> None:
    """Return once each chat that goes on beside the others is back or given up.

    The paced list goes out when a chat comes back, and none may for a minute here. So the
    chats that are back are sent before the wait, and again after each of these. So is the
    open-slot set, whose full sync came before them."""
    while run.files.beside:
        run.state.publish_restored_slots()
        await run.files.one_ends()
        _sync_dashboard_slots(run.state)


async def _tell_what_is_missing(run: _TabRun, *, listed: int, restored: int) -> None:
    """:func:`_record_unrestored_open_tabs` for what neither pass could read.

    Off the loop: the per-key store read that resolves which log to append to
    lists a directory per key (see emit.slot_previous_store), which is exactly
    the blocking work the async drivers exist to hoist.
    """
    await asyncio.to_thread(
        _record_unrestored_open_tabs,
        run.state,
        listed=listed,
        restored=restored,
        kept=frozenset(run.dropped),
        # Copied here, on the loop: the report runs in a worker thread.
        deferred=frozenset(run.state.deferred_member_slot_keys),
    )


async def _judge_deleted_tabs(run: _TabRun, transcript_key: "Callable[[str], str]") -> None:
    """Judge once more each tab whose delete was under way when its turn came.

    A delete that was refused must not cost the tab. One still under way leaves the tab
    "loading": in the reopen seed, and read again when somebody names it.
    """
    from kiro_crew.dashboard import owed_tabs

    waiting, run.being_deleted = run.being_deleted, set()
    for key in waiting:
        await _restore_one_tab(run, key, transcript_key(key), lazy=True)
        if key in run.being_deleted:
            run.unrestored.add(key)
            owed_tabs.settle(run.state, key, owed_tabs.LOADING)
    if waiting:
        _sync_dashboard_slots(run.state)


async def restore_open_slots_async(
    state: DashboardState,
    on_restored: "Callable[[str], Awaitable[None]] | None" = None,
    *,
    reads: "RestoreReads | None" = None,
    files: "RestoreFiles | None" = None,
    then: "Callable[[_TabRun], Awaitable[object]] | None" = None,
) -> int:
    """:func:`restore_open_slots`, with the disk reads off the loop.

    A blocked loop cannot pet the ``LoopStallWatchdog`` (``_loop_heartbeat`` is a
    coroutine), whose 25s ``exit_after`` then kills the gateway at boot. So
    ``open_slots.json``, the config, the agent->model map and each tab's metadata and
    chained transcript walk run in worker threads, with a ``sleep(0)`` between
    tabs. *reads* carries the config and the map over to the recent-session restore.
    *files* bounds the reads of each tab: one whose file does not answer in time is left
    out, kept in the reopen seed and told, and the restore goes on (:mod:`restore_files`).

    The slot mutation stays on the loop: its broadcast uses
    ``asyncio.Queue.put_nowait`` / ``asyncio.Event.set``, which are not
    thread-safe, and ``_spawn_ws_send`` off-loop drops every dashboard client
    without a close frame, so browsers never reconnect. Hence this prefetch-then-
    apply loop instead of :func:`_restore_open_slots_steps`.

    ``restoring_open_slots`` is held throughout, so the 5s periodic flush adds to
    open_slots.json and takes nothing out of it.

    *on_restored* is awaited with the key of each tab that has its slot, on the loop.
    After it, whoever waits for the tab is told how it ended (:mod:`owed_tabs`). The tabs
    built are ``BootTabs.kept`` and those someone asked for.

    *then* is awaited once every tab has had its turn, with what this restore carries: the
    recent-session restore, whose chats do not wait for a tab with a slow file either. Then
    this waits for the chats of both that go on beside the others, and reports for both.

    Inside the startup restore (``restore_progress`` set by
    ``begin_slot_list_rebuild``) the loop counts ``(tabs done, tabs to do)`` there,
    and after it stands ``(0, 0)``: what follows still adds chats. Any other call
    leaves it alone.
    """
    counting = getattr(state, "restore_progress", None) is not None
    state.restoring_open_slots = True
    # Whether this restore reached the END of the seed, which is the only thing that
    # makes ``_slots`` the authoritative open-tab set. Set at each exit that really
    # is a completion -- including the "nothing to restore" return below -- and
    # left False by every other exit, so a cancellation anywhere leaves the writers
    # in merge mode instead of licensing a prune. It starts False BEFORE the first
    # await for the reason the finally gives: the awaits ahead of the per-tab loop
    # are suspension points too, and at the first of them not even the seed is read.
    enumerated = False
    own_files: "RestoreFiles | None" = None
    try:
        # No conversation log means persistence is a no-op this process, but the
        # restore has still "run": fall through to the finally so the latch
        # flips and the persist writers resume pruning instead of staying in the
        # permanent pre-restore merge mode.
        if not state.conversation_log:
            enumerated = True
            # A zero the dashboard must hear, like the generator's copy of this exit.
            _report_restore_with_no_seed(state)
            return 0
        from kiro_crew.dashboard import boot_tabs, late_merges, owed_tabs

        # Read right after the listener accepted, or here when nothing kicked it. The
        # tabs are owed from that read on (``restoring_open_slot_keys``), so a send
        # naming one is told the session is loading instead of minting a fresh slot
        # under its key (``session_still_loading``).
        tabs = await boot_tabs.tabs_for_restore(state)
        # The latch in the finally reads it, and so does the report, which is a measured
        # zero or an unknowable set depending on it.
        state.open_slots_knowable = tabs.known
        # Emptied only once there is a snapshot to restore FROM, matching the
        # generator: a missing/malformed file must not clear a carried set.
        unrestored: set[str] = set() if tabs.raw_keys else set(state.unrestored_slot_keys)
        state.unrestored_slot_keys = unrestored
        conv_log = state.conversation_log
        # A copy: a tab someone asks for moves forward in it (``_restore_queue``).
        keys: list[object] = list(tabs.keys)
        kept = frozenset(tabs.kept)
        reads = reads if reads is not None else RestoreReads()
        if files is None:
            files = own_files = RestoreFiles()
        # Which key the loop is on, so a cancellation can name the ones it never
        # read. This driver awaits once per tab, so a shutdown landing in the middle
        # of a 16-tab restore is the ordinary case rather than an exotic one. Zero
        # means none.
        reached = 0
        # The tabs past the budget nobody asked for: left in history, out of the
        # reopen seed.
        passed_over: set[str] = set()
        run = _TabRun(
            state,
            conv_log,
            reads,
            files,
            on_restored,
            unrestored,
            set(),
            preserve_remote_only=_transcripts_may_be_remote_only(),
            # The ones on screen are back by now (``screen_restore``): they are among the
            # newest whose windows are read here.
            restored=len(owed_tabs.restored(state).intersection(tabs.keys)),
            closed_since=boot_tabs.accepted_at(state),
            late_merges_into=late_merges.into,
            past_budget=tabs.past_budget,
            passed_over=passed_over,
        )
        try:
            run.queue_open = True
            for reached, raw in _restore_queue(state, keys, passed_over):
                key = _sanitize_open_slot_key(raw)
                if counting:
                    state.restore_progress = (reached, len(keys))
                if key is None:
                    continue
                if key in files.beside:
                    continue
                if key in state._slots:
                    if on_restored is not None and owed_tabs.unsettled(state, key):
                        # Built by a try that failed before the chat was whole.
                        await on_restored(key)
                    owed_tabs.settle(state, key)
                    continue
                if owed_tabs.was_built(state, key):
                    # Built before this pass, and closed or deleted since.
                    continue
                if key not in kept and not owed_tabs.asked_for(state, key):
                    passed_over.add(key)
                    await asyncio.sleep(0)
                    continue
                await files.in_turn(
                    key,
                    _restore_one_tab(
                        run,
                        key,
                        tabs.transcript_key(key),
                        lazy=_may_restore_as_row(run.restored, key, tabs.looped),
                        progress=(reached + 1, len(keys)) if counting else None,
                    ),
                )
                # sleep(0) yields to the ready queue without adding wall-clock delay.
                # Reached on EVERY outcome, including a failing tab (see the
                # generator's note) — and still needed with the reads offloaded,
                # because the apply half above runs here.
                await asyncio.sleep(0)
            reached = len(keys)
            # Nothing after this builds a tab the budget left out: it is an older session.
            run.queue_open = False
            for key in passed_over:
                owed_tabs.settle(state, key)
            _report_restore_budget(state, len(passed_over))
            if counting:
                # What follows adds chats too, so there is no number to count up to.
                state.restore_progress = (0, 0)
            if then is not None:
                await then(run)
            await _until_the_slow_ones_are_back(run)
            await _judge_deleted_tabs(run, tabs.transcript_key)
        except BaseException:
            # Cancelled (or aborted) mid-restore: every key from the one in hand
            # onward is UNREAD. ``BaseException`` because asyncio.CancelledError is
            # not an Exception, and cancellation is precisely the case the latch in
            # the finally below gets wrong -- it tells the persist writers ``_slots``
            # is authoritative when this loop never looked at most of the file.
            _carry_unread_slot_keys([*keys[reached:], *files.beside], unrestored)
            await files.stop()
            raise
        # Every key in the seed has now been looked at.
        enumerated = True
        if run.restored:
            logger.info("Restored %d open tab(s) from open_slots.json", run.restored)
        if run.unlisted:
            logger.info("Restored %d session(s)", run.unlisted)
        await _tell_what_is_missing(run, listed=len(tabs.raw_keys), restored=run.restored)
        # Committed BEFORE returning, so a caller's immediate on-loop transcript read cannot
        # race a backfill still in flight on Windows; see _commit_tab_id_backfills.
        await _commit_tab_id_backfills(state, run.pending_backfills, driver="restore_open_slots")
    finally:
        if own_files is not None:
            own_files.close()
        # Always clear, even if a rehydrate raises — a stuck flag would keep every closed
        # tab in the registry for the rest of the process's life.
        state.restoring_open_slots = False
        if counting:
            state.restore_progress = (0, 0)
        # ``_slots`` is the authoritative open-tab set only once this restore has
        # ENUMERATED the whole seed and the seed was knowable in the first place.
        # Both halves are necessary and neither implies the other: a cancellation
        # during the snapshot await leaves a knowable-by-default state with nothing
        # read, and an unreadable registry leaves a loop that enumerated an empty
        # list. Either way the writers stay in merge mode, where they cannot prune --
        # see DashboardState._persist_open_slots.
        state.open_slots_restored = enumerated and bool(getattr(state, "open_slots_knowable", True))
    return run.restored


def _note_unread(key: str, error: Exception, files: RestoreFiles) -> None:
    """Note that the restore goes on without chat *key*. A file that does not answer is named
    at the default level: the person sees a chat missing, and only the log says which file."""
    if isinstance(error, NoAnswer):
        files.unanswered.add(key)
        logger.warning(
            "The start goes on without saved chat %s: %s (%s)", key, error, error.path or "no file"
        )
    else:
        logger.debug("Startup restore failed for %s", key, exc_info=error)


def _listed_sessions(conv_log: ConversationLog) -> tuple[list[dict], bool]:
    """Every session's row, and whether none is missing because its file could not be read.
    BLOCKING. Raises when the folder could not be listed, which reads as no session at all."""
    rows, whole = conv_log.list_sessions_status()
    if not rows and conv_log.listing_identities() is None:
        raise FolderNotAnswering("the saved chats could not be listed")
    return rows, whole


async def _recover_mcp_app_claims_async(slot: _ChatSlot, files: RestoreFiles) -> None:
    """:func:`_recover_mcp_app_claims`, with the spool read off the event loop.

    Same prefetch-then-apply split the async restore drivers already use for
    their transcript reads: the scan runs on a worker thread, the flagging is
    pure memory and stays here. A spool that does not answer in time recovers nothing:
    the flags are for display, and the chat is back.
    """
    try:
        claims = await files.read(_read_mcp_app_claims, effective_session_key(slot))
    except NoAnswer as error:
        logger.warning("The app panels of %s are not recovered: %s", slot.key, error)
        return
    _reconcile_mcp_app_claims(slot, claims)


def _restore_recent_sessions_steps(
    state: DashboardState, window_minutes: int = 30, *, folders_only: bool = False
) -> "Iterator[int]":
    """Drive :func:`restore_recent_sessions` one session at a time.

    Generator so a plain synchronous caller can spin through it. The event-loop
    path does NOT drive this one either: it needs ``list_sessions()`` and each
    per-session read hoisted into a worker thread, which a synchronous generator
    cannot express, so :func:`restore_recent_sessions_async` runs its own
    prefetch-then-apply loop over the same shared helpers. This path restores
    every folder'd/pinned session regardless of the mtime window, so it can be
    just as slow as the open-tab restore — measured at 13.6s for 76 sessions.
    """
    if not state.conversation_log:
        return
    conv_log = state.conversation_log
    cutoff = time.time() - (window_minutes * 60) if window_minutes > 0 else None
    restored = 0

    reads = RestoreReads()
    for s in conv_log.list_sessions_indexed():
        key = s.get("key", "")
        slot_name = _recent_session_slot_name(key)
        if slot_name is None or slot_name in state._slots:
            continue
        try:
            try:
                meta, messages, _member_id, agent, effort_marker, _tail = _prefetch_recent_session(
                    conv_log,
                    key,
                    s,
                    folders_only=folders_only,
                    cutoff=cutoff,
                    snooze_room=snooze_room(state),
                )
            except Exception as error:
                # Named at the default level: the person sees a chat missing, and only the
                # log says which file. No path, no error text: either may quote a row.
                from kiro_crew.history import transcript_stem

                logger.warning(
                    "The start goes on without saved chat %s: its file %s could not be read (%s)",
                    slot_name,
                    f"{transcript_stem(key)}.jsonl",
                    type(error).__name__,
                )
                raise
            if meta is None or messages is None:
                continue
            _apply_recent_session(
                state,
                key,
                slot_name,
                s,
                meta,
                messages,
                conv_log=conv_log,
                kiro_model_map=reads.model_map(meta),
                restore_cfg=reads.config(),
                member_identity=_member_id,
                agent=agent,
                effort_marker=effort_marker,
            )
        except Exception:
            # One bad session must not stop the rest; the build undid its own slot.
            logger.debug("restore_recent_sessions: restore failed for %s", key, exc_info=True)
            continue
        restored += 1
        # Recover an app flag whose claim outlived its row, as the open-slots
        # driver does. This driver's reads are inline by construction.
        _recovered_slot = state._slots.get(slot_name)
        if _recovered_slot is not None:
            _recover_mcp_app_claims(_recovered_slot)
        # One yield point per restored session (see _restore_open_slots_steps).
        yield restored
    _sync_dashboard_slots(state)


def restore_recent_sessions(
    state: DashboardState, window_minutes: int = 30, *, folders_only: bool = False
) -> int:
    """Restore sessions as chat slots.

    Blocking: see :func:`restore_recent_sessions_async` for the startup path.
    """
    restored = 0
    for restored in _restore_recent_sessions_steps(
        state, window_minutes, folders_only=folders_only
    ):
        pass
    return restored


async def restore_recent_sessions_async(
    state: DashboardState,
    window_minutes: int = 30,
    *,
    folders_only: bool = False,
    reads: "RestoreReads | None" = None,
    within: "_TabRun | None" = None,
) -> int:
    """:func:`restore_recent_sessions`, with the disk reads off the loop.

    Same rationale as :func:`restore_open_slots_async` — keeps the stall-watchdog
    heartbeat alive while a large restore proceeds, and holds
    ``restoring_open_slots`` so an interleaved flush takes no tab out of the registry
    (this path adds slots to the same sidebar).

    Everything blocking is hoisted into a worker thread: the listing
    (``list_sessions_status``, which reads the first line of every session file only
    when nothing has built the index yet, and leaves it built), the
    agent→model map and the config load (*reads*), the
    choice of candidates (``recent_candidates``, one worker call for the whole listing),
    and each candidate's metadata + chained transcript walk.
    Every one of them is bounded (:mod:`restore_files`): the listing and the choice go on
    without a file that does not answer, and so does the restore. A folder that cannot be
    listed is an error: the filed chats in it are not closed. Only
    :func:`_apply_recent_session` stays on the loop, because slot construction is
    loop-affine for the reasons
    :func:`rehydrate_slot_from_history_async` documents.

    The start runs it *within* its open-tab restore, once every open tab has had its turn.
    That one then waits for the chats of both that go on beside the others, tells what
    neither could read and commits the backfills. Run alone, this does so itself.

    The candidates are owed from the moment they are chosen (``owed_tabs.name_unlisted``),
    and one somebody asks for is built next. Each is settled when its turn is over.

    Yielding per session is kept alongside the offload: the apply half still runs
    here, so the loop must get a turn between sessions.
    """
    if not state.conversation_log:
        return 0
    from kiro_crew.dashboard import boot_tabs, owed_tabs

    run = within
    if run is None:
        state.unrestored_slot_keys = set(state.unrestored_slot_keys)
        run = _TabRun(
            state,
            state.conversation_log,
            reads if reads is not None else RestoreReads(),
            RestoreFiles(),
            None,
            state.unrestored_slot_keys,
            set(),
            closed_since=boot_tabs.accepted_at(state),
        )
    conv_log, files = run.conv_log, run.files
    state.restoring_open_slots = True
    try:
        cutoff = time.time() - (window_minutes * 60) if window_minutes > 0 else None
        sessions, whole = await files.read(_listed_sessions, conv_log)
        looped = await files.read(_loop_slot_keys)
        # The open tabs that are still being read are none of this pass's.
        coming = files.beside | run.being_deleted
        waiting = await _recent_by_name(run, sessions, folders_only=folders_only, cutoff=cutoff)
        listed = len(waiting)
        # A chat with a slot is owed to nobody. It keeps its turn: a reopen that fails takes
        # its slot back.
        to_build = {name for name in waiting if name not in state._slots}
        # One that was asked for before and is still being read must not read as closed.
        owed_tabs.name_unlisted(state, to_build | (coming & owed_tabs.unlisted(state)))
        while waiting:
            slot_name = owed_tabs.take_asked(state, waiting.__contains__) or next(iter(waiting))
            session = waiting.pop(slot_name)
            if slot_name in state._slots:
                if owed_tabs.unsettled(state, slot_name):
                    owed_tabs.settle(state, slot_name)
                continue
            await files.in_turn(
                slot_name,
                _restore_recent_session(
                    run,
                    slot_name,
                    session,
                    folders_only=folders_only,
                    cutoff=cutoff,
                    looped=looped,
                ),
            )
            await asyncio.sleep(0)
        if not whole:
            await files.in_turn(
                "",
                _restore_late_sessions(
                    run,
                    {session.get("key") for session in sessions},
                    folders_only=folders_only,
                    cutoff=cutoff,
                    looped=looped,
                ),
            )
        # The ones still being read are synced as they come back.
        _sync_dashboard_slots(state)
        if within is None:
            await _until_the_slow_ones_are_back(run)
            await _tell_what_is_missing(run, listed=listed, restored=run.unlisted)
            await _commit_tab_id_backfills(
                state, run.pending_backfills, driver="restore_recent_sessions"
            )
    finally:
        if within is None:
            await files.stop()
            files.close()
            state.restoring_open_slots = False
    return run.unlisted


async def _recent_by_name(
    run: _TabRun, sessions: list[dict], *, folders_only: bool, cutoff: float | None
) -> dict[str, dict]:
    """The rows of *sessions* the recent-session restore builds (``recent_candidates``), in
    order, by the name of their slot. None of a chat the open-tab restore still reads, nor of
    one that gave it no answer: that one is told and kept already. Of two such rows that
    open as one slot, the one whose file the slot saves to wins."""
    candidates = await run.files.read(
        recent_candidates,
        run.conv_log,
        sessions,
        folders_only=folders_only,
        cutoff=cutoff,
        skip=frozenset(run.files.unanswered | run.files.beside | run.being_deleted),
        snooze_room=snooze_room(run.state),
    )
    from kiro_crew.history import transcript_stem

    found: dict[str, dict] = {}
    for candidate in candidates:
        key = candidate.get("key", "")
        name = _recent_session_slot_name(key)
        if name is None:
            continue
        if name not in found or transcript_stem(slot_transcript_key(name)) == transcript_stem(key):
            found[name] = candidate
    return found


async def _restore_late_sessions(
    run: _TabRun,
    listed: set[object],
    *,
    folders_only: bool,
    cutoff: float | None,
    looped: set[str] | None,
) -> None:
    """Restore the chats that are not among *listed* because their file had not answered yet.

    No registry names them and no saved head did, so nobody knew they are open. No chat waits
    for this. One whose file does not answer in time is not told as missing: it may well be an
    older session, and the pass has logged the file.
    """
    from kiro_crew import history_patience

    run.files.next_may_begin()
    await asyncio.to_thread(history_patience.until_all_answered)
    sessions, _whole = await run.files.read(_listed_sessions, run.conv_log)
    late = [session for session in sessions if session.get("key") not in listed]
    found = await _recent_by_name(run, late, folders_only=folders_only, cutoff=cutoff)
    for slot_name, session in found.items():
        await _restore_recent_session(
            run, slot_name, session, folders_only=folders_only, cutoff=cutoff, looped=looped
        )


async def _restore_recent_session(
    run: _TabRun,
    slot_name: str,
    session: dict,
    *,
    folders_only: bool,
    cutoff: float | None,
    looped: set[str] | None,
) -> None:
    """:func:`_restore_one_tab` for a candidate of the recent-session restore."""
    from kiro_crew.dashboard import owed_tabs

    state, files = run.state, run.files
    # A leftover copy that is being merged is no chat of its own.
    await run.merged(slot_transcript_key(slot_name))
    built = False
    try:
        built = await _build_recent_session(
            run, slot_name, session, folders_only=folders_only, cutoff=cutoff, looped=looped
        )
    except FolderNotAnswering:
        raise
    except _BeingDeleted:
        run.unrestored.add(slot_name)
    except Exception as error:
        # Skip this session, restore the rest.
        _note_unread(slot_name, error, files)
        run.dropped.add(slot_name)
        run.unrestored.add(slot_name)
    run.unlisted += built
    slot = state._slots.get(slot_name)
    # The spool read is awaited: this driver is loop-affine, so a scan here
    # would stall the gateway. A sidebar row recovers its claims when its
    # window loads.
    if built and slot is not None and not slot.window_pending:
        await _recover_mcp_app_claims_async(slot, files)
    if run.on_restored is not None and slot is not None:
        await run.on_restored(slot_name)
    # Last, as in the open-tab pass: whoever waited finds the chat whole. A key kept in
    # the reopen seed, by that pass or by this one, was not shown to be gone.
    unread = slot_name in run.unrestored
    owed_tabs.settle(state, slot_name, owed_tabs.LOADING if unread else owed_tabs.ABSENT)


async def _build_recent_session(
    run: _TabRun,
    slot_name: str,
    session: dict,
    *,
    folders_only: bool,
    cutoff: float | None,
    looped: set[str] | None,
) -> bool:
    """Read and build one candidate of the recent-session restore. Whether it was built.

    Raises what the read or the build raises, and
    :class:`_BeingDeleted`; a session that is to be left alone (closed, deleted or already
    open by now) is ``False``.
    """
    state, conv_log, reads, files = run.state, run.conv_log, run.reads, run.files
    key = session.get("key", "")
    try:
        meta, messages, _member_id, agent, effort_marker, tail = await files.read(
            _prefetch_recent_session,
            conv_log,
            key,
            session,
            folders_only=folders_only,
            cutoff=cutoff,
            # A tab a loop drives keeps its window (the next fire reads it),
            # and so does every tab while which ones a loop drives is unknown.
            row_tail=None if looped is None or slot_name in looped else _recent_row_tail,
            reads=reads,
            snooze_room=snooze_room(state),
        )
        if meta is None or (messages is None and tail is None):
            return False
        first_row_at = (
            await files.read(first_row_time, conv_log, key, meta)
            if not meta.get("created_at")
            else ""
        )
    except (NoAnswer, FolderNotAnswering):
        raise  # a file that does not answer is named by ``_note_unread``
    except Exception as error:
        # As in the inline driver: named at the default level, with no path and no error text.
        # Once a start: one the open-tab pass could not read is told of already.
        if slot_name not in run.dropped:
            from kiro_crew.history import transcript_stem

            logger.warning(
                "The start goes on without saved chat %s: its file %s could not be read (%s)",
                slot_name,
                f"{transcript_stem(key)}.jsonl",
                type(error).__name__,
            )
        raise
    # POST-HOP REVALIDATION: the off-loop read left the pre-hop answers
    # seconds stale, so ask both again on the loop before mutating:
    #
    #   * the slot may now EXIST (resume, nudge, user opened it), and
    #     replaying onto it would duplicate 500 on-disk messages.
    #   * the tab may have been CLOSED with ✕: the tombstone is recorded at
    #     once but ``closed`` persists later, so rebuilding from this
    #     metadata would resurrect the tab and nudge into it.
    if slot_name in state._slots:
        logger.debug(
            "Restore skipped: session %s was published while its transcript loaded", slot_name
        )
        return False
    if slot_closed_since(state, slot_name, run.closed_since):
        logger.info("Restore abandoned: session %s was closed since the start", slot_name)
        return False
    #   * a session created during the read may hold the last place, and
    #     a tab only its snooze keeps is built only while one is left.
    recent = recent_enough(session, meta, cutoff, folders_only=folders_only)
    if kept_only_by_snooze(meta, recent=recent) and not snooze_room(state):
        logger.info(
            "Restore skipped: no room left for snoozed session %s while its transcript loaded",
            slot_name,
        )
        return False
    if conv_log.delete_in_flight(key):
        # As in the open-tab pass: that delete has looked for the slot it must remove.
        raise _BeingDeleted(slot_name)
    # Third window: the session may have been permanently DELETED (or
    # deleted and recreated) during the read. Synchronous and last, so no
    # await separates it from the build it gates.
    gone = _deletion_during_read(conv_log, key, meta, messages if tail is None else tail)
    if gone is not None:
        logger.info(
            "Restore abandoned: session %s was %s while its transcript "
            "loaded; refusing to restore a slot whose flush would "
            "rewrite it",
            slot_name,
            gone,
        )
        return False
    with state.drop_slots_push():
        _apply_recent_session(
            state,
            key,
            slot_name,
            session,
            meta,
            messages if messages is not None else [],
            conv_log=conv_log,
            kiro_model_map=reads.model_map(meta),
            restore_cfg=reads.config(),
            member_identity=_member_id,
            agent=agent,
            effort_marker=effort_marker,
            first_row_at=first_row_at,
            pending_backfills=run.pending_backfills,
            lazy_tail=tail,
        )
    await _unsaved_notice.note(state, state._slots.get(slot_name), key, read=files.read)
    return slot_name in state._slots
