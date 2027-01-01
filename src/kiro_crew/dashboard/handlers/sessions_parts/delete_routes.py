"""The history delete routes: one session, the bulk clear, and the clearable count.

``DELETE /api/sessions/{key}`` and ``DELETE /api/sessions`` (closed sessions only) claim
their rows through :mod:`.delete_claim`, unlink, then tear the live slot down through
:mod:`.slot_teardown`; ``GET /api/sessions/clearable/count`` deletes nothing and resolves the
same set of rows the bulk clear removes. New delete routes go here.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Iterable
from dataclasses import replace
from typing import Any

from aiohttp import web

from kiro_crew.cron import CronStoreBusy, CronStoreUnreadable
from kiro_crew.dashboard import decision_cards_kept
from kiro_crew.dashboard.handlers._shared import guard_owner_surface_routes
from kiro_crew.dashboard.handlers.sessions_parts.app_scope import (
    _NOT_TRANSCRIPT_OWNER,
    _app_bulk_history_refusal,
    _app_not_found,
    _app_transcript_refusal,
    _audit_app_allow,
)
from kiro_crew.dashboard.handlers.sessions_parts.delete_claim import (
    CRON_OWNERSHIP_UNKNOWN_CODE,
    LEDGER_EXCLUSION_UNWRITABLE_CODE,
    _AppOwnershipLost,
    _capture_history_delete_claim,
    _claim_channel_links,
    _cron_ownership_unknown_refusal,
    _cron_store_refusal,
    _delete_history_session,
    _exclude_slot_units,
    _history_delete_candidate_keys,
    _HistoryDeleteClaim,
    _ledger_rollback_refusal,
    _owner_keys_after_unlink,
    _owner_keys_bound_to_transcript,
    _OwnerKeyUnreadable,
    _resolve_history_delete_claim,
    _rollback_ledger_exclusion,
    _unstrand_shared_ledger_unit,
)
from kiro_crew.dashboard.handlers.sessions_parts.history_reads import (
    _is_user_listed_row,
    _open_row_test,
    user_hidden_modes,
)
from kiro_crew.dashboard.handlers.sessions_parts.slot_teardown import _remove_slot_for_history_key
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.history import transcript_stems

# The family logs under the facade's name, which log filters and caplog assertions key on.
logger = logging.getLogger("kiro_crew.dashboard.handlers.sessions")


async def _forget_saved_copies(state: DashboardState, keys: Iterable[str]) -> None:
    """Take deleted sessions out of every file the gateway keeps about them for its next start.

    The transcript is gone already; what is left is a copy of the title and last line.
    """
    from kiro_crew.dashboard import short_list

    names = {name for key in keys for name in _history_delete_candidate_keys(key)}
    await asyncio.to_thread(short_list.forget, state, names)


async def api_session_delete(request: web.Request) -> web.Response:
    """DELETE /api/sessions/{key} — permanently delete a history session.

    ``app_launch=<app>`` says an app's page asked the person for it, and holds it to the
    chats that app declares (``app_chat_launch.app_delete_refusal``).
    """
    from kiro_crew.dashboard.app_chat_launch import app_delete_refusal

    state: DashboardState = request.app["state"]
    key = request.match_info["key"]
    refusal = await _app_transcript_refusal(request, state, key, "session_delete")
    if refusal is None:
        refusal = await app_delete_refusal(request, state, key)
    if refusal is not None:
        return refusal
    if not state.conversation_log:
        return web.json_response({"error": "no conversation log"}, status=400)
    # Freeze the slot/transcript/manager route before the first await. The strict
    # cron-store scan establishes exact owner keys independently of that route.
    request_app = str(request.get("app") or "")
    with contextlib.ExitStack() as delete_window:
        delete_claim = _claim_history_delete(delete_window, state, key)
        if (
            request_app
            and delete_claim.slot is not None
            and getattr(delete_claim.slot, "_app", "") != request_app
        ):
            # The transcript records this app, but the live slot the cleanup would
            # pop is not the app's: the slot is the server-side record, the metadata
            # line is not, so the slot decides. Same 404 as any other refusal.
            return _app_not_found(
                request_app, "session_delete", f"session={key}", "app does not own the live slot"
            )
        return await _delete_claimed_session(state, key, delete_claim, request_app)


def _claim_history_delete(
    windows: contextlib.ExitStack, state: DashboardState, key: str
) -> _HistoryDeleteClaim:
    """Open *key*'s delete-in-flight window on *windows*, then capture its claim.

    The one way a delete handler takes a slot claim. The claim names the slot the
    delete will remove afterwards, so the window has to be open from that instant
    until the cleanup ran: a resume that published before it is in the claim, and
    one that re-checks after it sees the window and refuses with a retryable
    ``resume_conflict``. Both steps are synchronous, so nothing can land
    between them. The caller closes *windows* after its slot cleanup.
    """
    assert state.conversation_log is not None
    windows.enter_context(state.conversation_log.delete_in_flight_window(key))
    return _capture_history_delete_claim(state, key)


async def _delete_claimed_session(
    state: DashboardState, key: str, delete_claim: _HistoryDeleteClaim, request_app: str
) -> web.Response:
    """The body of :func:`api_session_delete`, run inside its in-flight window."""
    assert state.conversation_log is not None
    crons = getattr(state, "crons", None)
    try:
        swept = await _owner_keys_bound_to_transcript(crons, (key,))
    except (CronStoreBusy, CronStoreUnreadable) as exc:
        return _cron_store_refusal(exc)

    try:
        delete_claim = await _claim_channel_links(state, key, delete_claim)
    except OSError:
        return web.json_response(
            {
                "ok": False,
                "error": "Could not read the session map. The chat was kept.",
                "code": _SESSION_MAP_UNREADABLE,
            },
            status=503,
        )

    # A worker chat's open work-board item is released BEFORE the unlink, as a
    # recorded entry, and a release that cannot be recorded refuses the delete with
    # the row intact (``work_ledger_conductor.release_deleted_worker``).
    released = await _release_work_binding(state, key, delete_claim)
    if released is not None:
        return released

    # The ledger exclusion is written BEFORE the unlink, and a failure REFUSES the
    # delete with the row intact. It has to be this side of the unlink to be a
    # precondition at all: the crew-log removal below runs after the transcript is
    # already gone, so a failure there has nothing left to refuse, and the
    # surviving units of this slot would stay foldable by the next session on the
    # same recycled slot key. The claim's candidate slot is tied to this transcript
    # by its filename stems; if the delete then does not proceed, the exclusion is
    # rolled back, because those units belong to a session that still exists.
    from kiro_crew import session_ledger

    # Resolve ambiguous slot ownership and read linked_session_key inside the
    # same canonical-plus-legacy lock set, before the unlink destroys either
    # piece of evidence. An unreadable owner claim refuses with the row intact.
    try:
        ok, delete_claim = await asyncio.to_thread(
            _delete_history_session,
            state.conversation_log,
            key,
            delete_claim,
            exact_owner_keys=swept.get(key, ()),
            exclude=lambda _slot: _exclude_slot_units(state, session_ledger, delete_claim),
            owner_app=request_app,
        )
    except _AppOwnershipLost:
        return _app_not_found(
            request_app, "session_delete", f"session={key}", _NOT_TRANSCRIPT_OWNER
        )
    except _OwnerKeyUnreadable:
        return _cron_ownership_unknown_refusal(crons, swept.get(key, ()))
    except session_ledger.LedgerExclusionError:
        # Nothing was unlinked: the exclusion is written inside the same hold, before the
        # delete, so a refusal leaves the row intact.
        return web.json_response(
            {
                "error": ("This session's ledger exclusions could not be recorded. Try again."),
                "code": LEDGER_EXCLUSION_UNWRITABLE_CODE,
            },
            status=409,
        )

    if not ok:
        # Nothing was destroyed, so nothing may stay excluded: those units are a live
        # session's own record. A rollback that cannot be written answers retryable
        # rather than reporting a clean refusal over a record that now reads empty.
        try:
            await _rollback_ledger_exclusion(session_ledger, delete_claim, restore_carry=True)
        except session_ledger.LedgerExclusionError:
            return _ledger_rollback_refusal()
        # A transcript that was never there is a finished delete. One that still is (its
        # lock stayed held, or a file that goes with it could not) is a refusal, so no
        # caller takes the 200 for a deleted chat.
        if await asyncio.to_thread(state.conversation_log.has_log, key):
            return web.json_response(
                {
                    "ok": False,
                    "error": "This session's files are in use or could not be removed, so it "
                    "was not deleted. Try again.",
                    "code": "session_files_not_removed",
                },
                status=409,
            )

    if ok:
        if request_app:
            # Only a completed delete proves the in-hold ownership check ran.
            _audit_app_allow(request_app, "session_delete", f"session={key}")
        try:
            await _unstrand_shared_ledger_unit(state, session_ledger, delete_claim)
        except session_ledger.LedgerExclusionError:
            # The row IS gone: this runs after the unlink, so the answer must not say the
            # delete was refused. What is left is a surviving session whose record reads
            # empty, which is reported for what it is.
            logger.error(
                "History delete: %s was deleted, but a session sharing its crew log unit "
                "still has that unit excluded from its ledger record; restore it by hand "
                "in the slot's control directory",
                key,
            )
        # Catch a job created after the strict pre-scan but before the unlink.
        # The row is already gone, so a failed second scan is loud but cannot
        # refuse; the pre-unlink owner claim still proceeds to cleanup.
        after = await _owner_keys_after_unlink(crons, (key,))
        delete_claim = replace(
            delete_claim,
            cron_owner_keys=(delete_claim.cron_owner_keys | frozenset(after.get(key, ()))),
        )
        try:
            await _remove_slot_for_history_key(state, key, delete_claim=delete_claim)
        except Exception:
            logger.warning("cleanup failed for session %s", key, exc_info=True)
        state.release_deleted_slot_keys(_history_delete_candidate_keys(key))
        await _forget_saved_copies(state, (key,))
        await decision_cards_kept.chat_deleted(state, _history_delete_candidate_keys(key))
    # Also for a row that is already gone: that is the retry of a delete whose save failed.
    saved = await _session_map_saved(state, (key, delete_claim))
    if ok:
        # Also unsaved: it reports the removed slot, which the session map does not hold.
        state.push_slots_update()
        state.push_refresh("history")
    if not saved:
        return web.json_response(
            {
                "ok": False,
                "error": _LINK_RELEASE_UNSAVED,
                "code": "channel_link_release_unsaved",
                "deleted": ok,
            },
            status=503,
        )
    return web.json_response({"ok": ok})


_SESSION_MAP_UNREADABLE = "session_map_unreadable"


#: The transcript is already gone, but a restart could restore the link.
_LINK_RELEASE_UNSAVED = (
    "The session map could not be saved, so a channel link of the deleted chat may come "
    "back after a restart. The next session map save will retry the change."
)


async def _session_map_saved(
    state: DashboardState, *deletes: tuple[str, _HistoryDeleteClaim]
) -> bool:
    """Land the session map's deferred save; False when a removal of *deletes* is still owed.

    A delete drops the chat's row or its channel link in memory, and the write is
    debounced. Reported before it lands, a restart would bring the link back and refuse
    the conversation to every other chat. A failed write stays owed (``SessionMap.aflush``),
    so the next delete, or any other change to the map, retries it. A removal another
    delete left owed is retried too, but only that delete reports it, also when repeated:
    a removed row is its own by the transcript's name, or as the session its claim closed.
    An unbound channel tab runs under ``dashboard:telegram_…``, which is not its
    transcript's name, and a repeat finds no tab: the removal itself keeps the name.
    """
    if state.sessions is None or not state.sessions.pending_history_deletes():
        return True
    for key, claim in deletes:
        if claim.session_key:
            state.sessions.own_history_delete(claim.session_key, key)
    try:
        await state.sessions.aflush()
    except Exception:
        logger.warning("History delete: the session map was not saved", exc_info=True)
        stems = {stem for key, _claim in deletes for stem in transcript_stems(key)}
        return all(
            stems.isdisjoint(transcript_stems(name))
            for name in state.sessions.pending_history_deletes()
        )
    return True


async def api_sessions_clear(request: web.Request) -> web.Response:
    """DELETE /api/sessions — permanently delete closed history sessions only.

    ``user_only=1`` narrows the clear to the rows ``GET /api/sessions?user_only=1``
    lists, which is what the Older Sessions "Delete all" sends. Without
    it every closed session is cleared, as before.
    """
    refusal = _app_bulk_history_refusal(request, "sessions_clear")
    if refusal is not None:
        return refusal
    state: DashboardState = request.app["state"]
    if not state.conversation_log:
        return web.json_response({"error": "no conversation log"}, status=400)

    log = state.conversation_log
    clearable, skipped, unreadable = await asyncio.to_thread(
        _clearable_history_keys, state, log, user_only=_user_only_query(request)
    )

    # One strict owner scan covers the whole selection. A known cron-store
    # failure refuses before any transcript is unlinked.
    crons = getattr(state, "crons", None)
    try:
        swept = await _owner_keys_bound_to_transcript(crons, clearable)
    except (CronStoreBusy, CronStoreUnreadable) as exc:
        return _cron_store_refusal(exc, cleared=0, skipped=skipped, failed=0)

    # Every row's window stays open until the batch's slot cleanup below has run,
    # because that is when the claim it took is acted on.
    with contextlib.ExitStack() as delete_windows:
        return await _clear_history_rows(
            state, log, clearable, skipped, unreadable, swept, crons, delete_windows
        )


async def _clear_history_rows(
    state: DashboardState,
    log: Any,
    clearable: list[str],
    skipped: int,
    unreadable: list[str],
    swept: dict[str, set[str]],
    crons: Any,
    delete_windows: contextlib.ExitStack,
) -> web.Response:
    """The per-row body of :func:`api_sessions_clear`, inside the rows' windows."""
    from kiro_crew import history_listing_store, session_ledger

    if clearable:
        await asyncio.to_thread(history_listing_store.drop, log._dir)
    count = 0
    failed = 0
    cleanup_claims: list[tuple[str, _HistoryDeleteClaim]] = []
    undeletable: list[dict[str, str]] = [
        {"id": key, "code": CRON_OWNERSHIP_UNKNOWN_CODE} for key in unreadable
    ]
    for key in clearable:
        # Re-check per iteration so a tab opened during an earlier await wins.
        if _open_row_test(state, unread=True)(key):
            skipped += 1
            continue

        delete_claim = _claim_history_delete(delete_windows, state, key)
        try:
            delete_claim = await _claim_channel_links(state, key, delete_claim)
        except OSError:
            undeletable.append({"id": key, "code": _SESSION_MAP_UNREADABLE})
            continue
        # As in the single delete, keep a row whose open item cannot be released.
        # A release that raises is this row's refusal, not the batch's: the rows already
        # unlinked still reach the cleanup below.
        try:
            refused = await _release_work_binding(state, key, delete_claim) is not None
        except Exception:  # noqa: BLE001 - nothing of this row is unlinked yet
            logger.warning("Bulk clear: releasing %s's work binding raised", key, exc_info=True)
            refused = True
        if refused:
            undeletable.append({"id": key, "code": WORKER_RELEASE_UNRECORDED_CODE})
            continue
        # Per ROW, the same precondition the single delete applies: the ledger
        # exclusion is written before this row's transcript is unlinked, because a
        # failure after the unlink has nothing left to refuse and would leave this
        # slot's surviving units foldable by the next session on the recycled key. A
        # row whose exclusion cannot be written is reported undeletable and its
        # transcript is left alone; a row that then does not delete is rolled back.
        try:
            result, delete_claim = await asyncio.to_thread(
                _delete_history_session,
                log,
                key,
                delete_claim,
                skip_pinned=True,
                exact_owner_keys=swept.get(key, ()),
                exclude=lambda _slot: _exclude_slot_units(state, session_ledger, delete_claim),
            )
            if result is None:
                skipped += 1
                await _rollback_ledger_exclusion(session_ledger, delete_claim, restore_carry=True)
            elif result:
                # Counted as CLEARED whatever the unstrand does: the transcript is gone,
                # so calling the row undeletable would be false. A failure there leaves a
                # sharing session's record excluded, which is logged for what it is.
                try:
                    await _unstrand_shared_ledger_unit(state, session_ledger, delete_claim)
                except session_ledger.LedgerExclusionError:
                    logger.error(
                        "Bulk clear: %s was deleted, but a session sharing its crew log "
                        "unit still has that unit excluded from its ledger record; restore "
                        "it by hand in the slot's control directory",
                        key,
                    )
                cleanup_claims.append((key, delete_claim))
                count += 1
            else:
                failed += 1
                await _rollback_ledger_exclusion(session_ledger, delete_claim, restore_carry=True)
        except _OwnerKeyUnreadable:
            undeletable.append({"id": key, "code": CRON_OWNERSHIP_UNKNOWN_CODE})
        except session_ledger.LedgerExclusionError:
            # The exclusion or its rollback could not be written, so this row's transcript
            # is left alone and the row says why. Nothing was unlinked: the exclusion runs
            # inside the same hold, before the delete.
            undeletable.append({"id": key, "code": LEDGER_EXCLUSION_UNWRITABLE_CODE})
        except Exception:
            failed += 1
            # The rollback can fail too, and it must not turn one row's failure into the
            # whole batch's: the remaining rows are still deletable.
            try:
                await _rollback_ledger_exclusion(session_ledger, delete_claim, restore_carry=True)
            except session_ledger.LedgerExclusionError:
                logger.error(
                    "Bulk clear: %s was not deleted and its ledger exclusion could not be "
                    "rolled back; that session's record reads empty until it is restored "
                    "by hand in the slot's control directory",
                    key,
                )
            logger.warning("api_sessions_clear: delete raised for %s", key, exc_info=True)

    if cleanup_claims:
        # One post-unlink scan catches owners created anywhere in the batch
        # window. Extend each immutable claim before its fenced cleanup runs.
        after = await _owner_keys_after_unlink(
            crons, [cleanup_key for cleanup_key, _claim in cleanup_claims]
        )
        cleanup_tasks = [
            _remove_slot_for_history_key(
                state,
                cleanup_key,
                delete_claim=replace(
                    delete_claim,
                    cron_owner_keys=(
                        delete_claim.cron_owner_keys | frozenset(after.get(cleanup_key, ()))
                    ),
                ),
            )
            for cleanup_key, delete_claim in cleanup_claims
        ]
        await asyncio.gather(*cleanup_tasks, return_exceptions=True)
        gone = [
            candidate
            for cleanup_key, _claim in cleanup_claims
            for candidate in _history_delete_candidate_keys(cleanup_key)
        ]
        state.release_deleted_slot_keys(gone)
        await _forget_saved_copies(state, [cleanup_key for cleanup_key, _claim in cleanup_claims])
        await decision_cards_kept.chat_deleted(state, gone)
    saved = await _session_map_saved(state, *cleanup_claims)
    if count:
        # Also unsaved, as in the single delete.
        state.push_slots_update()
        state.push_refresh("history")
    logger.info(
        "api_sessions_clear: cleared=%d skipped=%d failed=%d undeletable=%d",
        count,
        skipped,
        failed,
        len(undeletable),
    )
    if saved and any(row["code"] == _SESSION_MAP_UNREADABLE for row in undeletable):
        return web.json_response(
            {
                "ok": False,
                "error": "Could not read the session map. Chats with unknown channel links were kept.",
                "code": _SESSION_MAP_UNREADABLE,
                "cleared": count,
                "skipped": skipped,
                "failed": failed,
                "undeletable": undeletable,
            },
            status=503,
        )
    # ``ok`` means nothing clearable was left behind: an undeletable row stays on
    # disk exactly as a failed one does, so either one makes the clear partial.
    if not saved:
        return web.json_response(
            {
                "ok": False,
                "error": _LINK_RELEASE_UNSAVED,
                "code": "channel_link_release_unsaved",
                "cleared": count,
                "skipped": skipped,
                "failed": failed,
                "undeletable": undeletable,
            },
            status=503,
        )
    return web.json_response(
        {
            "ok": failed == 0 and not undeletable,
            "cleared": count,
            "skipped": skipped,
            "failed": failed,
            "undeletable": undeletable,
        }
    )


#: ``work_ledger_conductor.CODE_WORKER_RELEASE_UNRECORDED``, spelled here so the handlers
#: package loads no member of the work-ledger family at import (pinned equal in tests).
WORKER_RELEASE_UNRECORDED_CODE = "worker_release_unrecorded"


async def _release_work_binding(
    state: DashboardState, key: str, claim: _HistoryDeleteClaim
) -> web.Response | None:
    """Release *key*'s worker binding before the unlink; the refusal, or ``None``.

    Inside the row's delete-in-flight window, so no resume can take the key between
    the release and the unlink. The binding is the live slot's, so it is released only
    when the transcript being deleted is the one that slot owns: when canonical and
    stacked transcripts coexist and the slot resolves to the OTHER file, nothing is
    released. Ownership that cannot be resolved refuses, with the row intact.
    shortcut: a delete that then does not proceed (a lock timeout, a pin, an
    unreadable owner) leaves the item open and unbound, which the conductor sees and
    can rebind; restore the binding if that proves common.
    """
    # Call-time, through the routes' facade: the handlers package loads no member of
    # the work-ledger family at import.
    from kiro_crew.dashboard.handlers import work_ledger as work_ledger_routes

    if claim.slot is None and state.conversation_log is not None:
        # No live slot to say which transcript owns the binding. A canonical and a
        # stacked transcript fold to one worker key, so while the other one survives the
        # binding is its own, and releasing it would leave that chat unable to report.
        shared = await asyncio.to_thread(
            _another_transcript_shares_worker, state.conversation_log, key
        )
        if shared is None:
            return web.json_response(
                {
                    "error": (
                        "Could not read whether another chat shares this chat's work-board "
                        "binding. Try again."
                    ),
                    "code": WORKER_RELEASE_UNRECORDED_CODE,
                },
                status=409,
            )
        if shared:
            return None
    if claim.slot is not None and not claim.path_match_verified:
        assert state.conversation_log is not None
        resolved = await asyncio.to_thread(
            _resolve_history_delete_claim, state.conversation_log, key, claim
        )
        if resolved.slot is None:
            if resolved.complete:
                return None
            return web.json_response(
                {
                    "error": "Could not find which transcript owns this chat. Try again.",
                    "code": WORKER_RELEASE_UNRECORDED_CODE,
                },
                status=409,
            )
    return await work_ledger_routes.release_deleted_worker(state, key)


#: How many ``dashboard_`` prefixes a stacked transcript of one worker key is looked for under.
_STACKED_PREFIX_DEPTH = 3


def _another_transcript_shares_worker(log: Any, key: str) -> bool | None:
    """Whether a transcript other than *key*'s folds to *key*'s worker key; ``None`` unread.

    The worker key is ``session_ledger.ledger_key``, which strips every leading
    ``dashboard_`` / ``dashboard:``, so ``chat-X``, ``dashboard_chat-X`` and
    ``dashboard_dashboard_chat-X`` share one binding.
    shortcut: a transcript stacked deeper than :data:`_STACKED_PREFIX_DEPTH` prefixes is
    not looked for; list the history folder instead if one is ever seen.
    """
    from kiro_crew import session_ledger
    from kiro_crew.history_files import transcript_stem

    worker = session_ledger.ledger_key(key)
    if not worker:
        return False
    deleted = transcript_stem(key)
    try:
        for depth in range(_STACKED_PREFIX_DEPTH + 1):
            other = "dashboard_" * depth + worker
            if transcript_stem(other) != deleted and log.has_log(other):
                return True
    except Exception:  # noqa: BLE001 - an unread answer refuses the release
        logger.warning("History delete: could not look for chats sharing %s", key, exc_info=True)
        return None
    return False


def _user_only_query(request: web.Request) -> bool:
    """The ``user_only`` flag, parsed exactly as ``GET /api/sessions`` parses it."""
    return (request.query.get("user_only") or "").lower() in ("1", "true", "yes")


def _clearable_history_keys(
    state: DashboardState,
    log: Any,
    *,
    user_only: bool = False,
) -> tuple[list[str], int, list[str]]:
    """The history sessions a bulk clear would remove.

    With *user_only*, a row the ``user_only`` listing hides (a machine
    namespace, a stateless cron job's finished run, or a never-used session) is
    left out entirely: it is neither cleared nor counted as skipped, because the
    reader never saw it.

    ONE implementation, shared by ``api_sessions_clear`` and the clearable-count
    endpoint, so the number a confirmation displays cannot drift from the set the
    delete takes. Two implementations would let the dialog
    promise a number the delete does not honour, which is the whole reason a
    count exists.

    Takes NO age cutoff, deliberately. ``DELETE /api/sessions`` accepts none and
    removes every clearable session, so a count filtered by age would report a
    SUBSET of what the delete then permanently unlinks — a confirmation showing a
    smaller number than the delete honours. There is no cutoff to offer until the
    delete itself grows one, and then both sides grow it together through this
    function.

    Returns ``(clearable, skipped, unreadable)``. A session is skipped when it is
    reachable as an open tab, when it is an open chat this start could not read (the
    next start brings it back), or when its metadata says ``pinned``. A session whose
    metadata could not be read is excluded and listed in ``unreadable`` by key,
    rather than folded into a count the caller cannot act on. Present but
    unparseable metadata is unreadable: ``get_metadata_status`` returns
    ``({}, False)``, so both the preview and delete exclude it rather than treating
    missing identity as permission. The bulk clear reports those rows by id and
    code; the single delete refuses them with 409 ``cron_ownership_unknown``.

    Reads the rows from the listing index, the listing ``GET /api/sessions`` serves
    the dashboard, so a row the pane hides is hidden here too, even after another
    process wrote to it and before the index reconciles. It may read files (a
    build, a re-read), so callers offload it off the event loop.
    """
    # The same "open" the Older-sessions list hides and the search marks, and the open
    # chats this start could not read, which that list shows.
    is_open = _open_row_test(state, unread=True)

    clearable: list[str] = []
    skipped = 0
    unreadable: list[str] = []
    rows = log.list_sessions_indexed()
    hidden = user_hidden_modes(rows) if user_only else frozenset()
    for row in rows:
        key = row.get("key", "")
        if not key:
            continue
        if user_only and not _is_user_listed_row(log, row, indexed=True, hidden=hidden):
            continue
        if is_open(key):
            skipped += 1
            continue
        # Mirror delete_session(skip_pinned=True): pinned and unreadable metadata
        # both mean "leave it alone". This read is unlocked, so what comes back is
        # a SNAPSHOT the delete may narrow: it re-checks pinned under its lock and
        # re-checks open tabs per iteration, so a session pinned or reopened after
        # this pass is skipped there. The count can therefore over-report a
        # concurrent change, but nothing here can make the delete take a session
        # its own locked check refuses.
        try:
            meta, readable = log.get_metadata_status(key)
        except Exception:
            # Not reachable through get_metadata_status's documented returns; a
            # genuinely unexpected failure must not read as permission to delete.
            unreadable.append(key)
            continue
        if not readable or not isinstance(meta, dict):
            # Reported by key rather than folded into ``skipped``: the single
            # delete refuses this row with 409 cron_ownership_unknown, and a
            # clear that only said "skipped: N" hid which rows can never be
            # cleared and why (the by-id remedy needs the id).
            unreadable.append(key)
            continue
        if meta.get("pinned"):
            skipped += 1
            continue
        clearable.append(key)
    return clearable, skipped, unreadable


async def api_sessions_clearable_count(request: web.Request) -> web.Response:
    """GET /api/sessions/clearable/count — how many sessions a bulk clear removes.

    The confirmation for a bulk delete has to state how many sessions it will
    remove, and ``DELETE /api/sessions`` offers no way to learn that before
    committing. This answers the question and nothing else — it
    is a GET, so no code path here can delete anything.

    A GET rather than a ``dry_run`` flag on the DELETE, deliberately departing
    from ``POST /api/system/session-storage/cleanup``'s pattern: a flag on the
    destructive verb means a caller that drops the flag deletes instead of
    counting, while a GET cannot delete however it is called.

    Takes one parameter, ``user_only``, read the same way the DELETE reads it.
    The count is of exactly the set ``DELETE /api/sessions`` removes for the same
    flag, because that delete accepts no cutoff — see
    :func:`_clearable_history_keys` for why offering one here would report a
    subset of what the delete actually takes.
    """
    refusal = _app_bulk_history_refusal(request, "sessions_clearable_count")
    if refusal is not None:
        return refusal
    state: DashboardState = request.app["state"]
    if not state.conversation_log:
        return web.json_response(
            {"error": "no conversation log", "code": "count_unavailable"}, status=400
        )

    clearable, _skipped, _unreadable = await asyncio.to_thread(
        _clearable_history_keys,
        state,
        state.conversation_log,
        user_only=_user_only_query(request),
    )
    return web.json_response({"sessions": len(clearable)})


# Every ``api_session*`` handler is an owner surface, so a private member's
# internal call is refused before it runs (audit label = handler name). Deleting
# the owner's history is the owner's call, so a non-owner dashboard session is
# refused too.
guard_owner_surface_routes(
    globals(),
    prefix="api_session",
    member_scoped=frozenset(),
    dashboard_owner_only=True,
)
