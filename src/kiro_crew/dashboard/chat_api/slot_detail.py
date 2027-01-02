"""The slot list and the slot detail read: the bounded transcript page, its
durable-prefix and live-window merge, and the context meter fields.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
from typing import TYPE_CHECKING, Any

from aiohttp import web

if TYPE_CHECKING:
    from kiro_crew.dashboard import display_verdicts
    from kiro_crew.dashboard.chat_handlers import (
        _FLUSH_SNAPSHOT_RETRIES,
        _TRANSIENT_ROLES,
        _UNOWED_WINDOW_ROLES,
        SLOT_DETAIL_MAX_LIMIT,
        DashboardState,
        OversizedRecord,
        SplitlinesBoundaryRecord,
        TranscriptRevisionChanged,
        _attach_variants,
        _ChatSlot,
        _collapse_wire_rows,
        _live_child_instance,
        _prepare_messages,
        _redact_for_display,
        _redact_meta_for_role,
        _slots_serialization_note,
        carry_provenance,
        chunk_generation,
        default_row_cls,
        deny_app_slot_access,
        durable_row_count,
        effective_session_key,
        folder_principal,
        history_corpus_unreadable,
        logger,
        parse_cls_meta,
        queue_view,
        redact_credentials,
        redact_exfiltration_urls,
        refused_durable_ids,
        remember_unknown_row_fields,
        require_owner_for_dashboard_caller,
        slot_history_key,
        slot_not_found,
        stop_declined_armed,
    )
    from kiro_crew.dashboard.full_chat_waits import waits_on_question_only


async def api_chat_slots(request: web.Request) -> web.Response:
    """GET /api/chat/slots — list all chat slots."""
    # A dashboard session that is neither the owner nor a teammate is refused
    # here as the WebSocket refuses it, so every dashboard user past this point
    # gets the check status. App-token callers receive source links but
    # neither cached status nor provider work.
    denied = await require_owner_for_dashboard_caller(request, "chat.slots_list")
    if denied is not None:
        return denied
    state: DashboardState = request.app["state"]
    from kiro_crew.dashboard.handlers.source_providers import (
        ensure_gitlab_hosts_loaded,
        is_owner_dashboard_request,
        schedule_visibility_refresh,
    )
    from kiro_crew.dashboard.owner_identity import owner_view_for_request
    from kiro_crew.dashboard.run_yourself_fence import without_field
    from kiro_crew.dashboard.slot_list_pass import shared_slot_list
    from kiro_crew.dashboard.source_providers.chip_refresh import schedule_tiered_check_refresh

    # Same warm-up as the WebSocket connect path: slot source-link extraction is
    # synchronous and cannot load the self-managed GitLab allowlist itself, so a
    # cold direct GET would omit every configured self-hosted MR link.
    try:
        await ensure_gitlab_hosts_loaded()
    except Exception:
        logger.debug("GitLab allowlist warm-up failed; chips may lag one round", exc_info=True)

    include_check_status = is_owner_dashboard_request(request)
    is_dashboard_user = bool(request.get("is_dashboard_user"))
    # Shared with the connects and GETs of a reconnect storm (see slot_list_pass);
    # the list may be shared, so everything below builds new lists and rows.
    payloads = await shared_slot_list(
        state, include_check_status=include_check_status, dashboard_user=is_dashboard_user
    )
    if not owner_view_for_request(request):
        # A teammate reads the owner's list, without the commands its chats hand to the owner.
        payloads = without_field(payloads)
    # A crew-member caller admitted here (the chat gate stamped its verified
    # principal) sees ONLY the sessions it owns or created -- the same set the
    # folder tree read shows it -- so admitting the session list for its folder
    # tools to resolve its own slot does not turn the list into an enumeration
    # of the person's and other agents' sessions. An app token's list is the
    # slots its ``/api/ws`` snapshot shows it (below); the person and an
    # internal-secret caller get the full, unchanged response.
    from kiro_crew.dashboard.token_auth import MEMBER_CHAT_PRINCIPAL_KEY

    if folder_principal(state, request):
        # ``pin_rank`` is a place in the person's whole pinned order; an app or
        # member caller gets none of it, so a filtered list's rank gaps cannot
        # count the pinned sessions it is not shown.
        from kiro_crew.dashboard.pinned_session_order import PIN_ORDER_FIELDS

        payloads = [{k: v for k, v in p.items() if k not in PIN_ORDER_FIELDS} for p in payloads]
    if str(request.get(MEMBER_CHAT_PRINCIPAL_KEY) or "").startswith("member:"):
        from kiro_crew.dashboard.session_control import member_owns_slot

        caller_key = request.headers.get("X-Session-Key", "").strip()
        payloads = [
            p
            for p in payloads
            if member_owns_slot(state, state._slots.get(str(p.get("key") or "")), caller_key)
        ]
    request_app = str(request.get("app") or "")
    if request_app and not is_dashboard_user and request.get("internal_auth") is not True:
        # A ``permissions.api`` grant on ``/api/chat`` is a prefix, so it admits
        # this list too. Without this an app token would read every session's
        # title, path and last message, which its own socket and the per-slot
        # routes (``slot_ownership``) both withhold. Same filter, same declared
        # ``slots:*`` scopes, as the WebSocket connect snapshot: a disabled app
        # sees no slot, and an unreadable manifest grants no declared scope.
        from kiro_crew.dashboard.ws_event_scope import (
            filter_slots_for_app,
            load_declared_events_for_connect,
        )

        try:
            enabled, events = await asyncio.to_thread(load_declared_events_for_connect, request_app)
        except Exception:
            logger.debug("slot list: no scope for app %r", request_app, exc_info=True)
            enabled, events = True, frozenset()
        payloads = filter_slots_for_app(payloads, request_app, events, state) if enabled else []
    # A person's list leaves Crew Mode workers out; an agent's read keeps them
    # (``crew_mode.list_view``). Imported here: this body is re-bound into the
    # ``chat_handlers`` facade's namespace, so it may name only what it imports.
    from kiro_crew import crew_mode

    payloads = crew_mode.list_view(
        payloads, request.query.get("crew", ""), agent=request.get("internal_auth") is True
    )
    if include_check_status:
        # Only the owner's or a teammate's GET drives provider work. Both the
        # visibility probe and the status refresh run the operator's `gh`/`glab`
        # credentials, so an app-token or internal caller must trigger NEITHER;
        # it gets the bare source links. Issue links carry no check status, so
        # skip them (the fetch is pull-request-only).
        urls = [
            link["url"]
            for payload in payloads
            for link in payload.get("source_links", [])
            if link.get("kind", "change") == "change"
        ]
        if urls:
            schedule_visibility_refresh(urls, state.push_slots_update)
            # Same two tiers as the owner WebSocket driver: a sidebar fetch must
            # not re-read every restored tab's chips at the fast cadence.
            schedule_tiered_check_refresh(
                urls, state.idle_source_link_urls(), state.push_slots_update
            )
    # Read live per request, never pushed: an open draft lapses with no event, so
    # a broadcast frame would go stale. The rows may be shared, so each is copied.
    from kiro_crew.dashboard.draft_hold import owner_drafting

    payloads = [
        {**p, "owner_drafting": owner_drafting(state, str(p.get("key") or ""))} for p in payloads
    ]
    # Same offender diagnostic as the slots broadcast, on the same
    # projection: ``web.json_response`` would run this exact dump internally and
    # raise a bare TypeError naming neither slot nor field. Dump here so the
    # failure carries the note; the exception still propagates unchanged.
    # ``json_response`` is ``Response(text=dumps(data), content_type=...)``, so
    # the healthy path is byte-identical.
    try:
        body = json.dumps(payloads)
    except (TypeError, ValueError) as exc:
        exc.add_note(_slots_serialization_note(payloads, path="GET /api/chat/slots"))
        raise
    return web.Response(text=body, content_type="application/json")


async def api_chat_slots_unrestored(request: web.Request) -> web.Response:
    """GET /api/chat/slots/unrestored — the tabs this boot's restore could not show.

    A PULL rather than a broadcast, because the fact is settled during startup and
    the browser that needs to hear it usually connects minutes later: a WebSocket
    frame sent while no client is attached is a notice nobody ever sees.

    ``reported`` separates "no tabs were dropped" from "the restore has not reported
    yet", which a bare ``count: 0`` cannot. A client rendering an unreported read as
    "nothing was lost" would state as fact something nobody has measured.

    ``unknowable`` is the third answer, and it is why two booleans are needed rather
    than one. A restore whose registry no generation of which could be read FINISHES
    -- so it is reported -- and has no count to offer: tabs may be missing and this
    boot cannot say which or how many. Collapsed into ``reported: false`` it reads as
    "still restoring", so the client hides the notice and re-asks forever, which is
    the silence this whole route exists to end. Collapsed into ``count: 0`` it reads
    as "nothing was dropped", which is the claim nobody measured.

    The count only. The keys are recorded on the session logs and in the gateway log,
    where a reader can act on them; putting them on the wire with nothing reading
    them would ship a list of session keys to every caller of this route for no
    purpose, and a field with no consumer is a field nothing keeps honest.
    """
    denied = await require_owner_for_dashboard_caller(request, "chat.slots_unrestored")
    if denied is not None:
        return denied
    state: DashboardState = request.app["state"]
    notice = getattr(state, "unrestored_slot_notice", None)
    if not isinstance(notice, dict):
        return web.json_response({"reported": False, "count": 0, "unknowable": False})
    count = notice.get("count")
    keys = [key for key in notice.get("keys", []) if isinstance(key, str)]
    return web.json_response(
        {
            "reported": True,
            # The recorded count, not ``len(keys)``: they are the same number today and
            # a reader must not silently repair a disagreement into a smaller loss.
            "count": count if isinstance(count, int) and not isinstance(count, bool) else len(keys),
            # Absent on a report written before this field existed, which is a
            # knowable restore by construction: the one that is not now says so.
            "unknowable": notice.get("unknowable") is True,
        }
    )


def _finite_number(value: Any) -> float | None:
    """Return *value* as a float when it is a real, finite number, else None.

    The context fields are cosmetic, but they ride on the response that carries
    the whole conversation, so anything unserializable reaching `json_response`
    would turn a display nicety into a 500 that blanks the transcript. A
    provider is free to return whatever its accessors return; this is the gate
    that keeps a non-numeric one from ever being emitted.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


def _context_reading(pct: Any, used: Any, window: Any, *, stale: bool) -> dict[str, Any]:
    """Assemble the context fields from a (pct, used, window) triple.

    ``pct`` is the PRIMARY signal and the only one the bar needs: kiro-cli
    commonly reports ``contextUsagePercentage`` with no ``usage_update``, so a
    resident session routinely knows it is 11% full while knowing neither token
    count. Gating on the window would no-op the whole feature in that case.
    Token counts are optional enrichment for the tooltip's absolute numbers,
    and the frontend already falls back to a model-derived window without them.

    A ``stale`` reading omits ``used`` entirely rather than shipping a count no
    process measured. The tooltip renders an absent ``used`` as a ``~``
    approximation derived from pct, so honesty costs nothing — and leaving the
    count on the wire would make every other consumer of this endpoint render a
    never-measured figure as measured unless it knew to drop it.

    Returns ``{}`` when there is nothing worth showing — no usable pct, and no
    window either. A 0% reading with no tokens is indistinguishable from a
    fresh session that has never had a turn, and both render an empty bar
    anyway, so it is reported as "no reading" rather than as a measurement.
    """
    pct_num = _finite_number(pct)
    window_num = _finite_number(window)
    used_num = _finite_number(used)
    if pct_num is None:
        return {}
    fields: dict[str, Any] = {"context_pct": pct_num, "context_stale": stale}
    if window_num:
        fields["context_window_tokens"] = int(window_num)
        if used_num and not stale:
            fields["context_used_tokens"] = int(used_num)
    if not pct_num and "context_window_tokens" not in fields:
        return {}
    return fields


async def _context_snapshot_fields(state: "DashboardState", slot: "_ChatSlot") -> dict[str, Any]:
    """Context-meter fields for a slot-detail response, or ``{}`` when unknown.

    The meter is fed by turn-scoped ``context_usage`` WS frames, so opening a
    session that has not had a turn *in this tab's lifetime* renders an empty
    bar. This is the open-path source that seeds it.

    Two tiers, in order:

    1. **Live session** — the provider is still resident in the pool, so its
       ``last_prompt_stats`` are authoritative.
    2. **Cold session** — the ACP process expired (idle timeout) or the gateway
       restarted, so the stats are gone. Falls back to the snapshot recorded by
       ``DashboardState.broadcast_context_usage`` and marks it
       ``context_stale``. Resume replays the same transcript via ACP
       ``session/load``, so the pre-shutdown reading approximates the next
       turn's — and that turn overwrites it with measured truth.

    A snapshot taken under a DIFFERENT model is discarded rather than shown:
    its pct and counts are denominated in the old model's window, so rendering
    them against the new one would misreport usage. Dropping them lets the
    frontend fall back to its model-derived window at 0%.

    Never raises: every failure degrades to ``{}`` (an empty bar) rather than
    failing the request the transcript arrives on.
    """
    try:
        return await _context_snapshot_fields_inner(state, slot)
    except Exception:
        logger.debug("context snapshot fields failed for slot %s", slot.key, exc_info=True)
        return {}


async def _context_snapshot_fields_inner(
    state: "DashboardState", slot: "_ChatSlot"
) -> dict[str, Any]:
    provider = state.sessions.get_provider(effective_session_key(slot))
    if provider is not None:
        return _context_reading(
            provider.context_usage_pct(),
            (provider.context_used_tokens() if hasattr(provider, "context_used_tokens") else 0),
            (provider.context_window_tokens() if hasattr(provider, "context_window_tokens") else 0),
            stale=False,
        )
    # Readings from a previous process live in a file, so the first read is
    # disk IO — off the event loop, since this handler serves every chat open.
    await asyncio.to_thread(state.ensure_context_snapshots_loaded)
    snapshot = state.context_snapshot_for(slot.key)
    if snapshot is None:
        return {}
    if snapshot.get("model", "") != slot.model:
        return {}
    return _context_reading(
        snapshot.get("pct"),
        snapshot.get("used_tokens"),
        snapshot.get("window_tokens"),
        stale=True,
    )


def _load_redacted(body: str) -> str:
    """Apply the transcript redaction pair, in the one order the repo uses."""
    redacted, _ = redact_exfiltration_urls(body)
    redacted, _ = redact_credentials(redacted)
    return redacted


def _same_persisted_body(
    disk_body: str, window_body: str, role: str, disk_ts: str = "", window_ts: str = ""
) -> bool:
    """True when *disk_body* is the persisted form of *window_body*.

    The redaction transform is applied to BOTH sides because either can be the
    redacted one: a restore redacts the window copy on load, while a save redacts
    the disk copy of every non-user role. Redacting one side only reads a
    persisted row as un-flushed and appends it twice.

    The redaction-equivalent branch also requires equal ``ts``: two different
    messages can redact to the same text, and save and load both copy ``ts``
    verbatim. A durable injection is byte-identical to its window row and returns
    at the plain-equality check, so its independently minted stamp never matters.
    """
    if disk_body == window_body:
        return True
    if role == "user":
        return False
    if disk_ts != window_ts:
        return False
    return _load_redacted(disk_body) == _load_redacted(window_body)


def _is_answered_permission(m: dict) -> bool:
    """True for a ``permission`` or ``elicitation`` row that has already been answered.

    A permission row is never persisted, so it is always owed and therefore always
    lands in the tail — i.e. after every row that DID reach disk. For a pending
    approval that is the right place: it is the newest row, and nothing can follow
    it because the agent is blocked waiting on it. An answered one is history, and
    the agent has since produced turns that ARE on disk, so putting it in the tail
    moves it after them and the rendered order does not match what happened.

    The decision is written into the row's ``cls`` JSON in place
    (``state_parts/transcript_rows.py`` ``_mark_permission_resolved``), which is also the only place the
    stale-sweep and the slot resolver read it, so ``cls`` is the single source of
    truth here. Truthiness rather than key presence mirrors the client's own
    ``!meta.resolved`` test (``store/chat/selectors.ts`` ``selectSlotPendingApproval``), so an
    empty decision still counts as pending and an actionable approval is never lost.
    """
    if m.get("role") not in ("permission", "elicitation"):
        return False
    meta = parse_cls_meta(m.get("cls", "")) or {}
    return bool(meta.get("resolved"))


def _snapshot_slot_window(slot: "_ChatSlot") -> tuple[int, list[dict]]:
    """Capture ``(_disk_older_count, window)`` as one internally consistent pair.

    Call this on the EVENT LOOP where possible. The two reads have no ``await``
    between them, so no loop-scheduled writer can land in the middle — and the
    finalization that motivates this, ``chat_runner._flush_segment``, is a plain
    ``def`` that is never handed to ``to_thread``, so it cannot interleave with a
    loop capture. It assigns ``slot.messages = head`` and only then appends the
    finalized assistant row, so a reader that lands between those two statements
    sees a transient chunk-free window missing that row. A worker thread CAN land
    there, which is why capturing inside the threaded scan is the weaker option.

    From a thread the pair can still tear, so retry: a front trim bumps
    ``_disk_older_count`` (``state_parts/slot_transcript.py`` ``append``) between the reads, and a
    PRE-trim window paired with a POST-trim count shortens ``window_disk``, hides the
    trimmed rows' ids and re-appends rows the disk read already returned. A trim
    is the only mutation that changes the window/count relationship, so read the
    count, copy the window, then confirm the count is unchanged. ``slot._lock``
    is an ``asyncio.Lock`` and cannot be acquired from a thread, so this mirrors
    the bounded re-read ``_save_slot_to_history`` uses for the same race
    (chat_persistence.py:1711-1722).
    """
    for _ in range(_FLUSH_SNAPSHOT_RETRIES):
        disk_older_count = slot._disk_older_count
        window = list(slot.messages)
        if slot._disk_older_count == disk_older_count:
            break
    else:
        disk_older_count = slot._disk_older_count
        window = list(slot.messages)
    return disk_older_count, window


def _append_unflushed_tail_from_offset(
    slot: "_ChatSlot",
    all_msgs: list[dict],
    *,
    disk_offset: int,
    snapshot: tuple[int, list[dict]] | None = None,
) -> list[dict]:
    """Append window messages that are not yet on disk to a chained disk read.

    Never size the tail by length subtraction: ``all_msgs`` omits transient roles
    and spans older chained sessions, so the units differ and a foreign writer's
    row can consume a turn that is still owed. Pass ``snapshot`` from
    ``_snapshot_slot_window`` captured on the event loop AFTER the disk read; a
    count captured before an ``await`` goes stale while the threaded read runs.

    Only the on-disk window region ``all_msgs[slot._disk_older_count:]`` is
    matched; the frozen prefix before it would fund false matches.

    When EVERY row in that region carries a string ``meta.mid``, the owed rows are
    the window rows whose id is not on disk, matched as a MULTISET (a caller can
    post one id twice) and selected by membership, not a prefix boundary, so an
    out-of-order flush never drops a row. ``_UNOWED_WINDOW_ROLES`` are skipped; a
    pending ``permission`` row is still owed. A matched row whose id disk holds
    once in that region is served as the window's copy; a disk row no window row
    matches (another writer's append) stays.

    Otherwise (a mixed or id-less region) walk window and disk forward together as
    an ordered SUBSEQUENCE: the save merges foreign rows back in time order
    (``_interleave_foreign_lines``), so an unmatched disk row means "not mine",
    not "end of window". Rows match on role plus ``_same_persisted_body``; a shared
    ``ts`` alone is never enough, since coarse clocks give two writers the same stamp.
    """
    if snapshot is None:
        snapshot = _snapshot_slot_window(slot)
    disk_older_count, window = snapshot
    local_older_count = max(0, disk_older_count - disk_offset)
    window_disk = all_msgs[local_older_count:]
    disk_mid_positions: dict[str, list[int]] = {}
    every_row_has_an_id = bool(window_disk)
    for i, m in enumerate(window_disk):
        meta = m.get("meta")
        mid = meta.get("mid") if isinstance(meta, dict) else None
        if isinstance(mid, str) and mid:
            disk_mid_positions.setdefault(mid, []).append(i)
        else:
            every_row_has_an_id = False
    tail: list[dict]
    if every_row_has_an_id:
        # Membership, not a prefix boundary: see the docstring for why neither a
        # boundary nor a break-on-miss is correct here.
        #
        # Owed rows are MERGED at their window position, not concatenated after the
        # whole disk slice. Window order is authoritative and a persisted row can
        # sit LATER in it than an owed one: _flush_segment pulls a stop_event out of
        # the trailing chunk run and re-appends it AFTER the finalized assistant row
        # (chat_runner.py:2686-2687), so a stop that reached disk during streaming
        # follows a reply that is still owed. Appending owed rows last renders that
        # pair inverted -- stop before the reply it belongs to.
        #
        # Every row here carries an id, so the position is derivable without the
        # body matching the other arm needs. Persisted rows keep their disk order
        # and none is dropped; each owed row is only INSERTED before the disk row of
        # the next window row that reached disk, so this is additive.
        owed_before: dict[int, list[dict]] = {}
        # A repeated id would make the pairing a guess, so only a once-held id
        # serves the window's copy (an unflushed variant switch must not repaint).
        once_on_disk = {mid for mid, at in disk_mid_positions.items() if len(at) == 1}
        pending: list[dict] = []
        for m in window:
            if m.get("role", "assistant") in _UNOWED_WINDOW_ROLES:
                continue
            if _is_answered_permission(m):
                continue
            meta = m.get("meta")
            mid = meta.get("mid") if isinstance(meta, dict) else None
            positions = disk_mid_positions.get(mid) if isinstance(mid, str) else None
            if positions:
                at = positions.pop(0)
                if mid in once_on_disk:
                    window_disk[at] = m
                if pending:
                    owed_before.setdefault(at, []).extend(pending)
                    pending = []
                continue
            pending.append(m)
        merged: list[dict] = list(all_msgs[:local_older_count])
        for i, m in enumerate(window_disk):
            merged.extend(owed_before.get(i, ()))
            merged.append(m)
        merged.extend(pending)
        return merged
    else:
        start = 0
        d = min(local_older_count, len(all_msgs))
        # An owed row is one the disk slice does not already carry, and this arm walks
        # the WHOLE window so that a single owed row cannot strand the rows behind it.
        # There are two ways to be owed, and both route to ``owed_rows``:
        #
        #   1. A TRANSIENT role. A disk read omits transient roles entirely, so such a
        #      row can NEVER be matched and is ALWAYS owed. Only ``_UNOWED_WINDOW_ROLES``
        #      (``done``/``queued``) and an already-answered ``permission`` are genuinely
        #      not owed.
        #   2. A non-transient row the forward scan does not find on disk. Breaking the
        #      loop outright on such a row is wrong: it leaves ``start`` pointing AT the
        #      unmatched row, so ``window[start:]`` re-emits every LATER window row --
        #      including rows already on disk. With a stop_event flushed before reply
        #      finalization (``_flush_segment`` re-appends the stop AFTER the finalized
        #      assistant row, see the note at the top of this function) the window reads
        #      ``[... unflushed reply, flushed stop]``: the reply misses, the loop breaks,
        #      and the persisted stop comes back a second time and out of order -- the
        #      very duplication this function exists to remove.
        #
        # The sibling id-carrying arm above already has the right rule, so mirror it
        # rather than inventing a second one: an unmatched row is held, a later match
        # flushes what is held at ITS disk position, and leftovers stay in the tail.
        # That keeps owed rows in window order instead of after the whole disk slice.
        #
        # Nothing is emitted twice: ``start`` only advances on a match, and a match flushes
        # ``owed_rows`` first, so every flushed row had an index below ``start``. Whatever
        # is left over sits at or after ``start`` and is carried by the trailing slice --
        # but that slice needs the unowed/answered exclusions applied to it as well, for
        # the reason recorded at the slice itself.
        owed_at: dict[int, list[dict]] = {}
        owed_rows: list[dict] = []
        for i, m in enumerate(window):
            role = m.get("role", "assistant")
            if role in _TRANSIENT_ROLES:
                if role not in _UNOWED_WINDOW_ROLES and not _is_answered_permission(m):
                    owed_rows.append(m)
                continue
            body = m.get("content", "")
            probe = d
            while probe < len(all_msgs):
                row = all_msgs[probe]
                if row.get("role", "assistant") == role and _same_persisted_body(
                    row.get("content", ""),
                    body,
                    role,
                    row.get("ts", ""),
                    m.get("ts", ""),
                ):
                    break
                probe += 1
            if probe >= len(all_msgs):
                owed_rows.append(m)
                continue
            if owed_rows:
                owed_at.setdefault(probe, []).extend(owed_rows)
                owed_rows = []
            d = probe + 1
            start = i + 1
        # ``start`` does NOT advance past an unowed row: such a row takes the
        # ``_TRANSIENT_ROLES`` branch above, is correctly kept out of ``owed_rows`` by the
        # guard there, and then ``continue``s -- skipping ``start = i + 1``. So a raw
        # ``window[start:]`` re-admits any unowed row that TRAILS the last match, and the
        # exclusion the guard performed is undone. The sibling arm does not have this hole
        # because it applies both exclusions at the TOP of its loop, so its leftovers can
        # never hold one. Apply the same two exclusions here, which is what actually
        # mirrors it.
        #
        # Two symptoms, one cause. A trailing ``done`` reaches the bounded response and
        # ``_prepare_messages`` then drops it while rendering (``chat_utils_display.py``), so a
        # page whose only row is that ``done`` renders EMPTY and replaces the transcript.
        # A trailing answered ``permission`` is instead re-ordered after every persisted
        # row -- the misordering ``_is_answered_permission`` exists to prevent.
        #
        # ``chunk``/``streaming`` and a still-PENDING ``permission`` are genuinely owed and
        # MUST survive this filter; narrowing it further would be the opposite defect.
        tail = [
            m
            for m in window[start:]
            if m.get("role", "assistant") not in _UNOWED_WINDOW_ROLES
            and not _is_answered_permission(m)
        ]
        if not owed_at and not tail:
            return all_msgs
        merged_idless: list[dict] = []
        for idx, row in enumerate(all_msgs):
            merged_idless.extend(owed_at.get(idx, ()))
            merged_idless.append(row)
        merged_idless.extend(tail)
        return merged_idless


def _append_unflushed_tail(
    slot: "_ChatSlot",
    all_msgs: list[dict],
    *,
    snapshot: tuple[int, list[dict]] | None = None,
) -> list[dict]:
    """Compatibility wrapper for reconciliation against a complete disk read."""
    return _append_unflushed_tail_from_offset(
        slot,
        all_msgs,
        disk_offset=0,
        snapshot=snapshot,
    )


class _DurablePrefixMismatch(Exception):
    """The slot's raw and durable prefix counters disagree for this snapshot.

    Deterministic for the snapshot, so the bounded path hands the request to
    the full reader instead of retrying.
    """


def _durable_prefix_counter(slot: "_ChatSlot") -> int:
    """The slot's durable-prefix counter, or a value the raw counter can never equal.

    ``_ChatSlot`` always carries the counter. A stand-in that does not gets ``-1``,
    which fails the prefix guard and routes the request to the full reader —
    never a default equal to the raw counter, which would pass the guard vacuously.
    """
    value = getattr(slot, "_disk_older_durable_count", None)
    return -1 if value is None else int(value)


def _bounded_page_suffix(
    conversation_log: Any,
    slot: "_ChatSlot",
    history_key: str,
    *,
    snapshot: tuple[int, list[dict]],
    durable_prefix_count: int,
    rotated: bool = False,
) -> tuple[Any, int, list[dict]]:
    """The disk half of a bounded page: its revision, prefix length and disk suffix.

    ``_bounded_slot_page`` composes the page from this and a window captured AFTER
    it, the order the full reader reads in, so rows a turn adds meanwhile land in
    the page instead of spending it.

    The suffix is the window's own rows while an unrotated file is the slot's last
    save and each of those rows has its own id (``slot_saved_suffix``). Else it is
    the on-disk suffix, a pending rewrite included: the full
    reader keeps the pre-rewind rows until the rewrite flushes, and the same
    reconciliation walk resolves them here, so both paths index one corpus and a
    ``before`` cursor from either response addresses the same rows.
    """
    disk_older_count, _window = snapshot
    # The base also counts the rows size rotation moved out of the live files.
    rotated_rows = int(getattr(slot, "_disk_older_rotated_rows", 0) or 0)
    if disk_older_count + rotated_rows != durable_prefix_count:
        # Deterministic for this snapshot (both counters are slot state, not file
        # state), so retrying re-reads nothing new: hand over to the full reader.
        raise _DurablePrefixMismatch("raw and durable history prefix counters differ")

    # ``limit=0`` is the projection's total/revision probe: it stats and indexes
    # the chain but decodes no rows.
    total_probe = conversation_log.read_messages_chained_page(history_key, limit=0)
    prefix_total = min(disk_older_count, total_probe.total)

    # Imported here, not at module scope: this function runs on the handlers
    # module's globals.
    from kiro_crew.dashboard.slot_saved_suffix import suffix_rows

    disk_suffix = suffix_rows(
        conversation_log, slot, history_key, snapshot, total_probe, prefix_total, rotated=rotated
    )
    return total_probe.revision, prefix_total, disk_suffix


def _bounded_slot_page(
    conversation_log: Any,
    slot: "_ChatSlot",
    history_key: str,
    *,
    limit: int,
    before: int | None,
    snapshot: tuple[int, list[dict]],
    durable_prefix_count: int,
    disk: tuple[Any, int, list[dict]] | None = None,
    prompt_above: bool = False,
    rotated: bool = False,
) -> tuple[list[dict], int, bool, int, Any]:
    """Compose one display page from an indexed durable prefix and live suffix.

    The sparse history projection owns durable row ranges. This helper reads at
    most the resident disk/window suffix, applies the established reconciliation
    oracle there, and fetches only the older range intersecting the requested
    page. Unlimited callers keep using the complete-reader path.

    *disk* is ``_bounded_page_suffix``'s read when *snapshot* is the window captured
    after it, over the same frozen prefix; without it the read is made here.

    With *prompt_above*, the fifth value is the scan plan for the newest prompt
    above the page (``kiro_crew.dashboard.prompt_above.composed_scan_plan``):
    the window rows are scanned here, the durable rows after the read. Else None.
    With *rotated* (the transcript has archived rows), the page is composed only
    when the window starts on disk where its row count says (``archived_prefix``).
    """
    _disk_older_count, _window = snapshot
    revision, prefix_total, disk_suffix = disk or _bounded_page_suffix(
        conversation_log,
        slot,
        history_key,
        snapshot=snapshot,
        durable_prefix_count=durable_prefix_count,
        rotated=rotated,
    )
    if rotated:
        from kiro_crew.dashboard.archived_prefix import window_starts_on_disk

        if not window_starts_on_disk(_window, disk_suffix, _same_persisted_body):
            raise _DurablePrefixMismatch("the window does not start where its row count says")

    merged_suffix = _append_unflushed_tail_from_offset(
        slot,
        disk_suffix,
        disk_offset=prefix_total,
        snapshot=snapshot,
    )
    collapsed_suffix = _collapse_wire_rows(merged_suffix)
    total = prefix_total + len(collapsed_suffix)
    end = total if before is None else max(0, min(before, total))
    start = max(0, end - limit)

    messages: list[dict] = []
    prefix_end = min(end, prefix_total)
    if start < prefix_end:
        messages.extend(
            conversation_log.read_messages_chained_page(
                history_key,
                limit=prefix_end - start,
                before=prefix_end,
                expected_revision=revision,
            ).messages
        )
    suffix_start = max(start, prefix_total) - prefix_total
    suffix_end = max(0, end - prefix_total)
    if suffix_start < suffix_end:
        messages.extend(collapsed_suffix[suffix_start:suffix_end])
    plan = None
    if prompt_above and start > 0:
        # Imported here, not at module scope: this function runs on the handlers
        # module's globals.
        from kiro_crew.dashboard.prompt_above import composed_scan_plan

        plan = composed_scan_plan(suffix=collapsed_suffix, prefix_total=prefix_total, before=start)
    return messages, total, start > 0, start, plan


#: Largest page, in serialized bytes, one slot-detail read sends (about 400 KB gzipped on
#: real transcripts). Rows are cut from the OLD end; the newest row is always sent, so a
#: single row over the budget goes alone and is never dropped.
SLOT_DETAIL_PAGE_BYTE_BUDGET = 1_500_000


def _oldest_over_byte_budget(fragments: list[str | None]) -> int:
    """How many of the OLDEST positions to leave for an older-page read.

    Walks newest to oldest, one step per row of the page (the handler caps a page at
    ``SLOT_DETAIL_MAX_LIMIT`` rows), and stops before the row that would pass the byte
    budget. The newest rendered row is always kept. A ``None`` fragment renders as nothing
    but still holds a position, so the count is in positions and ``next_before`` stays exact.
    """
    used = 0
    kept_rendered = False
    keep_from = len(fragments)
    for i in range(len(fragments) - 1, -1, -1):
        fragment = fragments[i]
        if fragment is not None:
            used += len(fragment) + 2
            if kept_rendered and used > SLOT_DETAIL_PAGE_BYTE_BUDGET:
                break
            kept_rendered = True
        keep_from = i
    return keep_from


def _note_owner_focus(request: web.Request, state: "DashboardState", key: str) -> None:
    """The owner opened this session: keep its chips fresh, starting now.

    The slot's PR/MR chips move to the fast tier of the periodic driver for a
    while, and any of them older than the chip TTL is re-read now -- a restored
    tab otherwise sits on the idle tier's slow clock while the owner looks at it.
    Owner only, like every path that drives a credentialed provider read, and
    best-effort: it must never fail the transcript read it rides on.
    """
    from kiro_crew.dashboard.handlers.source_providers import (
        is_owner_dashboard_request,
        schedule_check_refresh,
        schedule_visibility_refresh,
    )

    try:
        if not is_owner_dashboard_request(request):
            return
        state.note_source_activity(key)
        urls = state.source_link_urls_for_slot(key)
        if urls:
            schedule_visibility_refresh(urls, state.push_slots_update)
            schedule_check_refresh(urls, state.push_slots_update)
    except Exception:
        logger.debug("focus chip refresh failed for %s", key, exc_info=True)


async def api_chat_slot_detail(request: web.Request) -> web.Response:
    """GET /api/chat/slots/{slot} — message history for a slot.

    Query params:
      - ``limit``: max messages to return (optional; if omitted, returns ALL messages from disk).
        Clamped to 1..SLOT_DETAIL_MAX_LIMIT (500). A value below 1 is rejected rather than clamped up, because
        no caller asking for 0 wanted exactly one message.
      - ``before``: return messages before this index (legacy pagination, still supported).
        ``before=0`` is valid and yields an empty page.
      - ``cursor=1``: the response also carries ``cursor`` for an incremental
        read. ``from`` + ``since`` + ``digest`` echo that cursor back, and the
        response then holds only the rows from ``since`` on (marked ``delta``)
        when the reader's copy of the earlier rows is still current, or the full
        page when it is not. See ``kiro_crew.dashboard.slot_detail_delta``.
        Either form routes to the paged read and cannot be combined with
        ``before``.
      - ``page_bytes=1`` (with a cursor read): cut the page by the same byte
        budget as a plain page, oldest rows first, with ``next_before`` and
        ``cursor.from`` naming the first row sent. Only a reader that pages
        older with ``before=next_before`` sends it (the dashboard store); the
        app-sdk embed does not, so its window is not cut.
      - ``identity``: 404 unless the slot shows this conversation
        (``desktop_agent_sessions.slot_identity``), for a link that names one.

    Either param being a non-integer is a 400, not an uncaught 500 out of the
    handler.

    By default (no limit), reads the full chained history from disk across
    gateway restarts. Pagination params are retained for backwards compatibility.
    """
    return await _slot_detail(request, request.app["state"])


async def _slot_detail(request: web.Request, state: DashboardState) -> web.Response:
    """:func:`api_chat_slot_detail` on *state*. ``first_stage_chat`` calls it too, while the
    application that serves *request* has not got its state yet."""
    name = request.match_info["slot"]
    slot = state._slots.get(name)
    if not slot:
        return slot_not_found()
    denied = deny_app_slot_access(request.get("app", ""), slot, name, "slot_detail")
    if denied is not None:
        return denied
    identity = request.query.get("identity", "")
    if not identity:
        _note_owner_focus(request, state, name)

    limit_raw = request.query.get("limit")
    before_raw = request.query.get("before")

    # Both params arrive as strings and were converted at their point of use, so a
    # non-integer escaped as a ValueError and the client saw a 500 for what is
    # plainly a bad request. The branch below still keys off the RAW values, so
    # routing is unchanged.
    try:
        limit = min(int(limit_raw or "200"), SLOT_DETAIL_MAX_LIMIT)
        before = int(before_raw) if before_raw is not None else None
    except ValueError:
        return web.json_response(
            {"error": "limit and before must be integers", "code": "invalid_query_params"},
            status=400,
        )
    # Clamped above but not below, limit=0 made `start == end`: an empty page
    # reporting has_more true, which paginates forever.
    if limit < 1:
        return web.json_response(
            {"error": "limit must be >= 1", "code": "limit_out_of_range"}, status=400
        )
    # The incremental-read cursor (``slot_detail_delta``). Imported here, not at
    # module scope: this function runs on the handlers module's globals.
    from kiro_crew.dashboard import slot_detail_delta

    try:
        delta_cursor, cursor_mode = slot_detail_delta.parse_delta_query(request.query)
    except slot_detail_delta.DeltaQueryError as exc:
        return web.json_response({"error": str(exc), "code": "invalid_query_params"}, status=400)
    if cursor_mode and before_raw is not None:
        # A cursor addresses the newest page; an older page has its own cursor.
        return web.json_response(
            {"error": "a cursor read cannot also pass before", "code": "invalid_query_params"},
            status=400,
        )
    # The rows composed: the reader's page, reaching back to its cursor's span.
    read_limit = slot_detail_delta.read_limit(limit, delta_cursor)
    # ``prompt_above=1``: the newest prompt above a paged read's page rides
    # beside it, for the pinned-prompt banner (``kiro_crew.dashboard.prompt_above``).
    # Opt-in, so a reader that does not ask (the app-sdk embed) pays nothing.
    want_prompt_above = request.query.get("prompt_above") == "1"
    # The scan plan the read leaves (``prompt_above.ScanPlan``), finished below.
    prompt_plan: Any = None
    prompt_found: tuple[int, dict] | None = None
    # Rows at or before the transcript's display floor are not this tab's to show
    # (``display_floor``); read before the rows, so a floor written meanwhile
    # applies to the next read instead of to half of this one. Only a ``cron:`` line
    # carries one. Imported here like ``slot_detail_delta`` above.
    from kiro_crew.dashboard.display_floor import clip_to_floor, read_display_floor
    from kiro_crew.dashboard.restored_rows import chained_older, read_noted

    floor_key = slot_history_key(slot)
    floor = (
        await asyncio.to_thread(read_display_floor, state.conversation_log, floor_key)
        if state.conversation_log and floor_key.startswith("cron:")
        else ""
    )

    # No limit → load ALL messages (chained across gateway restarts).
    # In-memory slot.messages is authoritative for the current session.
    # _disk_older_count gates whether to read disk AND provides the stable
    # slice boundary (set at restore/resume, never drifts with new messages).
    if limit_raw is None and before_raw is None and not cursor_mode:
        mem_msgs = list(slot.messages)
        # What a rotation moves, noted before the reads below: the older rows it took
        # off the slot's count, and the file's generation.
        older_state: tuple[int, int] | None = None

        def rotation_state(of: "_ChatSlot") -> tuple[int, int]:
            log = state.conversation_log
            generation = log.rotation_generation(slot_history_key(of)) if log else 0
            return of._disk_older_rotated_rows, generation

        if chained_older(slot) > 0 and state.conversation_log:
            history_key = slot_history_key(slot)
            try:
                older_state = await asyncio.to_thread(rotation_state, slot)
                disk_msgs = await asyncio.to_thread(
                    state.conversation_log.read_messages_chained, history_key
                )
            except Exception:
                logger.warning("read_messages_chained failed for %s", history_key, exc_info=True)
                disk_msgs = []
            older = disk_msgs[: chained_older(slot)] if disk_msgs else []
            # Re-read the tail after the await: that suspension point lets a message
            # land mid-read, and the client replaces its list with this response.
            messages = older + list(slot.messages)
        elif state.conversation_log:
            # No older rows: the window is supposed to be the whole
            # session. But disk can grow beyond the window (a concurrent writer,
            # a foreign append, or a persistence race). Detect and include any
            # rows the in-memory window is missing.
            # Safety: skip while a turn runs, and when the slot has unflushed rows or
            # pending rewrites. A turn saves its rows before it appends the turn-end
            # ``done`` row, and no save writes a transient row, so only durable rows
            # past the saved window count as unsaved.
            _slot_idle = (
                not durable_row_count(mem_msgs[getattr(slot, "_disk_window_len", 0) :])
                and not getattr(slot, "turn_running", False)
                and not getattr(slot, "_pending_rewrite", False)
                and not getattr(slot, "_dirty_flag", False)
            )
            if _slot_idle:
                history_key = slot_history_key(slot)
                try:
                    disk_msgs = await asyncio.to_thread(
                        read_noted, slot, state.conversation_log, history_key
                    )
                except Exception:
                    logger.warning(
                        "read_messages_chained failed for %s", history_key, exc_info=True
                    )
                    disk_msgs = []
                # Re-read after the await to capture anything that arrived mid-read.
                current_mem = list(slot.messages)
                # Post-await re-check: slot may have gained unflushed rows.
                _slot_idle = (
                    not durable_row_count(current_mem[getattr(slot, "_disk_window_len", 0) :])
                    and not getattr(slot, "turn_running", False)
                    and not getattr(slot, "_pending_rewrite", False)
                    and not getattr(slot, "_dirty_flag", False)
                )
                # The transcript holds the window's durable rows, one line each.
                durable = [m for m in current_mem if m.get("role") not in _TRANSIENT_ROLES]
                if _slot_idle and len(disk_msgs) > len(durable):
                    # Validate alignment: if rotation shifted offsets, the disk
                    # prefix does not match memory — skip reconciliation to
                    # avoid appending the wrong slice.
                    _aligned = True
                    if durable and disk_msgs:
                        # Spot-check the last durable row against its expected disk position.
                        last_mem = durable[-1]
                        disk_at = (
                            disk_msgs[len(durable) - 1] if len(durable) <= len(disk_msgs) else None
                        )
                        if disk_at and (
                            last_mem.get("ts", "") != disk_at.get("ts", "")
                            or last_mem.get("role") != disk_at.get("role")
                        ):
                            _aligned = False
                    if not _aligned:
                        messages = current_mem
                    else:
                        # Disk has rows the window does not — reconcile by appending
                        # the missing tail to the slot and returning the union.
                        fresh = disk_msgs[len(durable) :]
                        for msg in fresh:
                            role = msg.get("role", "assistant")
                            cls = msg.get("cls") or default_row_cls(role)
                            content = msg.get("content", "")
                            if role != "user":
                                content, _ = redact_exfiltration_urls(content)
                                content, _ = redact_credentials(content)
                            slot.append(
                                role,
                                content,
                                cls,
                                ts=msg.get("ts", ""),
                                broadcast=False,
                                meta=(
                                    _redact_meta_for_role(role, msg["meta"])
                                    if isinstance(msg.get("meta"), dict)
                                    else None
                                ),
                                mint_mid=False,
                            )
                            carry_provenance(slot.messages[-1], msg)
                            remember_unknown_row_fields(slot, msg)
                            _attach_variants(slot, msg)
                        # Replayed rows came from disk — drain the replay
                        # frames and mark the window persisted (not dirty) so a
                        # fork/SSE drain or the next save does not duplicate them.
                        slot.drain()
                        slot._resumed_count = len(slot.messages)
                        slot._disk_window_len = len(slot.messages)
                        slot._dirty = False
                        # The last save may have kept these rows as another writer's
                        # lines and cached them; drop that cache so the next save
                        # matches them against the window instead of writing them twice.
                        slot._frozen_prefix_cache = None
                        # Use the full disk corpus (which includes the prefix
                        # plus the reconciled tail) rather than slot.messages,
                        # because slot.append may have trimmed the head under
                        # _MAX_SLOT_MESSAGES — returning slot.messages alone
                        # would lose older rows without signaling has_more.
                        messages = disk_msgs
                else:
                    messages = current_mem
            else:
                messages = mem_msgs
        else:
            messages = mem_msgs
        total = len(messages)
        has_more = False
        # This branch returns the whole UN-ARCHIVED corpus. Rows a size
        # rotation moved into archive/ are NOT in it — so when such rows
        # exist, advertise them: `next_before` is their collapsed row count,
        # i.e. the boundary index (in the paginated corpus, which prepends the
        # archived head) of this response's first row. The client's next
        # "load earlier" then pages straight into the archived head instead of
        # this response permanently retiring the affordance. Collapsed in the
        # same units the paginated path slices in; a chunk run split by the
        # rotation cut can make this off by one, which the client's mid-dedupe
        # absorbs.
        #
        # The cursor is exact ONLY while the archived rows are a contiguous
        # PREFIX of the chained corpus (rotation on the first chain member).
        # A LATER member's archive is sandwiched between rows this response
        # already carries: no single cursor can reach it, and paging from the
        # head count would walk past it forever — those rows would simply be
        # unreachable, and a fork index computed against the true corpus
        # would name a different row than the one rendered. That shape is
        # served from the true chained corpus below instead, and so is a chat
        # that rotated during the reads above: its rows, their count and the
        # archive would each describe another state of the file.
        next_before = 0
        if state.conversation_log:
            try:
                rotated = await asyncio.to_thread(
                    state.conversation_log.read_rotated_messages_chained,
                    slot_history_key(slot),
                )
            except Exception:
                # NOT `rotated = []`. An empty list is this handler's encoding of
                # "this session has no archive", so swallowing the failure into it
                # skips the whole block below and serves the live-only corpus with
                # `next_before = 0` and no archive advertised — the same silent
                # truncation, reached by a different route. The read is the only
                # thing that knows the difference, so it has to answer here.
                logger.warning("rotated-archive read failed", exc_info=True)
                return history_corpus_unreadable()
            if rotated:
                rotated_count = len(_collapse_wire_rows(rotated))
                mid_rotation = False
                if rotated_count > 0:
                    try:
                        mid_rotation = await asyncio.to_thread(
                            state.conversation_log.chain_mid_rotation,
                            slot_history_key(slot),
                        )
                        if older_state is not None and not mid_rotation:
                            now_state = await asyncio.to_thread(rotation_state, slot)
                            mid_rotation = older_state != now_state
                    except Exception:
                        # A failed probe leaves `mid_rotation` False, which sends
                        # the request down the prefix-cursor path -- correct ONLY
                        # when the rotation is on the first chain member. If it is
                        # not, that cursor addresses the wrong span and the
                        # sandwiched archived rows become unreachable, which is
                        # exactly the defect the mid-rotation branch exists to
                        # avoid. Not knowing which case this is means not serving.
                        logger.warning("mid-rotation probe failed", exc_info=True)
                        return history_corpus_unreadable()
                if rotated_count > 0 and mid_rotation:
                    # Serve every row at its true position; no cursor needed.
                    try:
                        full_msgs = await asyncio.to_thread(
                            state.conversation_log.read_messages_chained_full,
                            slot_history_key(slot),
                        )
                        tail_snapshot = _snapshot_slot_window(slot)
                        full_msgs = await asyncio.to_thread(
                            _append_unflushed_tail, slot, full_msgs, snapshot=tail_snapshot
                        )
                        messages = full_msgs
                        total = len(messages)
                    except Exception:
                        # FAIL CLOSED. This branch runs when the chat rotated
                        # during the read, so no cursor is known, or when
                        # `chain_mid_rotation` is true, and that predicate means
                        # a chain member AFTER the first has archive segments --
                        # so the archived block is SANDWICHED, not the corpus's
                        # first `rotated_count` rows. A prefix cursor of
                        # `rotated_count` therefore addresses the wrong span: the
                        # page it returns does not advance past the sandwiched
                        # rows, `has_more` then goes false, and those rows become
                        # unreachable with no error the reader can see or retry.
                        #
                        # The sibling `elif` below uses the same value legitimately
                        # because it runs when the rotation IS on the first member,
                        # where `rotated_count` is exactly the boundary.
                        #
                        # Same retryable shape the fork handler returns for this
                        # identical corpus and identical reason.
                        logger.warning("chained-full mid-rotation read failed", exc_info=True)
                        return history_corpus_unreadable()
                elif rotated_count > 0:
                    has_more = True
                    next_before = rotated_count
                    total += rotated_count
    else:
        history_key = slot_history_key(slot)
        bounded_page: tuple[list[dict], int, bool, int, Any] | None = None
        # A page in the live rows needs the COUNT of the archived rows before
        # them, not the rows (``archived_prefix``); ``None`` means the full reader.
        from kiro_crew.dashboard import archived_prefix

        try:
            archived = await asyncio.to_thread(
                archived_prefix.count, state.conversation_log, history_key
            )
        except Exception:
            logger.warning("rotated-archive read failed for %s", history_key, exc_info=True)
            return history_corpus_unreadable()
        # A page wholly in the archived rows reads only its own rows from the archive;
        # the live chain is then read for its newest row only, to place the total.
        in_archive = archived_prefix.in_archive(archived, before)
        page_limit, page_prompt = (1, False) if in_archive else (read_limit, want_prompt_above)
        requires_full_reader = not in_archive and archived_prefix.reaches(
            archived, before, read_limit
        )
        live_before = (
            None if in_archive else before - archived if before is not None and archived else before
        )

        # A sidebar row whose window has not loaded holds no rows in memory, so
        # its page is read straight from disk and the window stays unloaded:
        # opening a restored tab reads the page it shows, not its whole window.
        # A chat that owes the "not saved" row gets it with its window, so it loads.
        from kiro_crew.dashboard import unsaved_notice

        if (
            state.conversation_log
            and not requires_full_reader
            and getattr(slot, "window_pending", False) is True
            and not unsaved_notice.waits_for_rows(slot)
        ):
            from kiro_crew.dashboard import slot_window_tail as _window_tail

            row_page = await asyncio.to_thread(
                _window_tail.read_row_page,
                state.conversation_log,
                history_key,
                limit=page_limit,
                before=live_before,
            )
            # A load that landed during the read may have appended rows the
            # page does not hold; the usual path below reconciles them.
            if row_page is not None and getattr(slot, "window_pending", False) is True:
                # A raw disk row equals its display row here (read_row_page), so
                # the durable scan reads the page's own index space.
                from kiro_crew.dashboard import prompt_above as _prompt_above

                row_plan = (
                    (None, row_page[3], _prompt_above.PROMPT_ABOVE_SCAN_ROWS)
                    if page_prompt and row_page[2]
                    else None
                )
                bounded_page = (*row_page, row_plan)

        # A memory-only gateway (no conversation log) has no durable rows to
        # index; the fallback below already serves it from the resident window.
        if bounded_page is None and state.conversation_log and not requires_full_reader:
            # Imported here, not at module scope: this function runs on the
            # handlers module's globals (``_facade_compose.compose``).
            from kiro_crew.dashboard.transcript_snapshot import (
                PAGE,
                SNAPSHOT_ATTEMPTS,
                RetryRead,
                SlotView,
                SnapshotUnstable,
                read_consistent_transcript,
                window_dropped_rows,
            )

            # A local the closure can close over as non-optional: mypy does not
            # carry the ``if not slot`` narrowing above into a nested function.
            paged_slot = slot

            async def _read_page(
                view: SlotView,
            ) -> tuple[list[dict], int, bool, int, Any]:
                try:
                    first_snapshot = _snapshot_slot_window(paged_slot)
                    disk = await asyncio.to_thread(
                        _bounded_page_suffix,
                        state.conversation_log,
                        paged_slot,
                        history_key,
                        snapshot=first_snapshot,
                        # The count the PAGE witness holds, so the read is measured
                        # against the observation it is checked against.
                        durable_prefix_count=view.durable_older,
                        rotated=bool(archived),
                    )
                    # Captured after the disk read, on the loop: a row added during it
                    # is in this window. A trim moved the prefix the read was cut at, and
                    # a row removed since is still in the read: both go again.
                    tail_snapshot = _snapshot_slot_window(paged_slot)
                    if tail_snapshot[0] != view.older or window_dropped_rows(
                        first_snapshot[1], tail_snapshot[1]
                    ):
                        raise RetryRead
                    return await asyncio.to_thread(
                        _bounded_slot_page,
                        state.conversation_log,
                        paged_slot,
                        history_key,
                        limit=page_limit,
                        before=live_before,
                        snapshot=tail_snapshot,
                        durable_prefix_count=view.durable_older,
                        disk=disk,
                        prompt_above=page_prompt,
                        rotated=bool(archived),
                    )
                except (
                    ValueError,
                    RecursionError,
                    OversizedRecord,
                    SplitlinesBoundaryRecord,
                    _DurablePrefixMismatch,
                ):
                    # The caller's to answer, below -- and checked first, so an
                    # exception that is also an OSError (``io.UnsupportedOperation``)
                    # meets the arm it would meet in one ordered chain.
                    raise
                except (TranscriptRevisionChanged, OSError) as exc:
                    # Retryable: a concurrent write moved the revision or a
                    # transient read failure. A bug propagates.
                    last = view.attempt == SNAPSHOT_ATTEMPTS
                    logger.log(
                        logging.WARNING if last else logging.DEBUG,
                        "bounded slot history read failed for %s (attempt %d/%d)%s",
                        history_key,
                        view.attempt,
                        SNAPSHOT_ATTEMPTS,
                        "; falling back to the full reader" if last else "; retrying",
                        exc_info=True,
                    )
                    raise RetryRead from exc

            try:
                bounded_page = (
                    await read_consistent_transcript(state, slot, PAGE, _read_page)
                ).result
            except SnapshotUnstable:
                # The slot kept moving inside every attempt: the full reader below
                # serves the request instead.
                pass
            except UnicodeDecodeError:
                # Same posture as the full reader's strict text-mode read:
                # undecodable transcript bytes are not a page to serve.
                logger.warning(
                    "bounded slot history is not valid UTF-8 for %s", history_key, exc_info=True
                )
                return history_corpus_unreadable()
            except RecursionError:
                # A row nested past the parser's depth is a corrupt corpus,
                # not a page: the unlimited path answers the same 503 for it.
                logger.warning(
                    "bounded slot history row exceeds JSON depth for %s",
                    history_key,
                    exc_info=True,
                )
                return history_corpus_unreadable()
            except ValueError:
                # ``json.loads`` refusing a row for a reason other than
                # malformed JSON (an integer literal past the interpreter's
                # digit limit). Deterministic for the revision, and the full
                # reader raises the same error, so answer the 503 it would
                # answer instead of retrying toward it.
                logger.warning(
                    "bounded slot history row is not decodable for %s",
                    history_key,
                    exc_info=True,
                )
                return history_corpus_unreadable()
            except (OversizedRecord, SplitlinesBoundaryRecord):
                # Deterministic: the same row is over the cap, or holds a
                # boundary only the full reader's splitlines() honours, on
                # every attempt. Go straight to the authoritative full reader.
                logger.debug("bounded slot history hit an unframeable row for %s", history_key)
            except _DurablePrefixMismatch:
                # Deterministic for this snapshot: the raw and durable prefix
                # counters disagree (mid-flush bookkeeping). The full reader
                # below reconciles against the complete corpus.
                logger.debug("bounded slot history prefix counters differ for %s", history_key)

        if bounded_page is not None and state.conversation_log:
            # A size rotation landing between the count above and the range reads
            # moves rows into archive/ that the page then lacks. ``settle`` counts
            # again and places a page that still stands after the archived rows;
            # ``None`` sends the request to the archive-including full reader.
            try:
                bounded_page = await archived_prefix.settle(
                    state.conversation_log,
                    history_key,
                    bounded_page,
                    archived,
                    total_only=in_archive,
                )
            except Exception:
                logger.warning("rotated-archive re-probe failed for %s", history_key, exc_info=True)
                return history_corpus_unreadable()
            if bounded_page is not None and in_archive and before is not None:
                # The settled newest page places the total; the page itself is
                # read by row offset from the archive. ``None`` (the archive
                # moved, or an index disagrees with its record) is the full reader's.
                try:
                    bounded_page = await archived_prefix.archive_page(
                        state.conversation_log,
                        history_key,
                        bounded_page,
                        archived,
                        before=before,
                        limit=read_limit,
                        with_prompt=want_prompt_above,
                    )
                except (OSError, ValueError, RecursionError):
                    logger.debug("archive page read fell back for %s", history_key, exc_info=True)
                    bounded_page = None
            elif bounded_page is not None and archived and before is None:
                await asyncio.to_thread(archived_prefix.warm, state.conversation_log, history_key)

        if bounded_page is not None:
            messages, total, has_more, next_before, prompt_plan = bounded_page
        else:
            # The full reader reconciles against the resident window, so a row
            # that has not loaded it loads it here, with the read off the loop.
            from kiro_crew.dashboard.state import load_window_off_loop

            await load_window_off_loop(slot)
            try:
                all_msgs = (
                    await asyncio.to_thread(
                        state.conversation_log.read_messages_chained_full,
                        history_key,
                    )
                    if state.conversation_log
                    else []
                )
            except Exception:
                logger.warning(
                    "read_messages_chained_full failed for %s", history_key, exc_info=True
                )
                return history_corpus_unreadable()
            tail_snapshot = _snapshot_slot_window(slot)
            all_msgs = await asyncio.to_thread(
                _append_unflushed_tail, slot, all_msgs, snapshot=tail_snapshot
            )
            # CLIENT DEPENDENCY on this collapse shape: while a slot streams, the
            # in-flight chunk run folds into ONE trailing row that carries no durable
            # `meta.mid`, and the bounded window ends in it. The dashboard's
            # `warmSlotCache` (website/src/store/chat/slotRefresh.ts) sizes its count-matched
            # request to the durable rows a pane holds and asks for ONE EXTRA row on a
            # running slot so the folded row does not displace a durable one out of
            # the window. A change here that folds the run into more than one row, or
            # stops folding, moves that `+1` out of step with the response.
            all_msgs = await asyncio.to_thread(_collapse_wire_rows, all_msgs)
            total = len(all_msgs)
            end = max(0, min(before, total)) if before is not None else total
            start = max(0, end - read_limit)
            messages = all_msgs[start:end]
            has_more = start > 0
            next_before = start
            if want_prompt_above and start > 0:
                from kiro_crew.dashboard import prompt_above as _prompt_above

                lookback = max(0, start - _prompt_above.PROMPT_ABOVE_SCAN_ROWS)
                found = _prompt_above.newest_prompt_in(
                    all_msgs[lookback:start],
                    lookback,
                    budget=_prompt_above.PROMPT_ABOVE_SCAN_ROWS,
                )
                prompt_plan = (found, 0, 0)

    floor_reached = False
    if floor:
        messages, next_before, floor_reached = await asyncio.to_thread(
            clip_to_floor, messages, next_before, floor
        )
        if floor_reached:
            has_more = False
        # Rows behind a display floor are not this tab's to show, and the scan
        # does not read timestamps against it: a floored line carries no prompt.
        prompt_plan = None
    if prompt_plan is not None:
        from kiro_crew.dashboard import prompt_above as _prompt_above

        # The durable rows are read after the page's consistent read, off the loop.
        prompt_found = (
            await asyncio.to_thread(
                _prompt_above.finish_scan,
                state.conversation_log,
                slot_history_key(slot),
                prompt_plan,
            )
            if state.conversation_log and _prompt_above.needs_disk(prompt_plan)
            else prompt_plan[0]
        )

    if slot._queue:
        # The queue's written marks below (``written_queue_ids``) read the
        # window's rows, which a bounded page left unloaded on a restored row:
        # load it here, with its reads off the loop, before the snapshot tick.
        from kiro_crew.dashboard.state import load_window_off_loop

        await load_window_off_loop(slot)

    # Snapshot every slot field the response needs BEFORE leaving the event
    # loop: the render below runs in a worker thread, and it must not read
    # attributes the loop keeps mutating mid-turn. `messages` is already a
    # fresh top-level list in both branches above; the message dicts inside it
    # are shared with live mutation, which _prepare_messages tolerates by the
    # same snapshot discipline the flush-thread save path relies on.
    key = slot.key
    workspace = slot.workspace
    turn_running = slot.turn_running
    # ``turn_running``, not ``running``: a turn still waiting for admission has none.
    live_thinking = ""
    if turn_running:
        live_thinking = slot._live_thinking.text
    verdict_key = slot_history_key(slot)
    running = slot.running
    from kiro_crew.shared_crew.admission_entry import admission_pending

    admission_queued = admission_pending(key)
    background_queued = bool(slot._background_waits)
    # A turn another path runs on this slot's linked session (the Slack thread a
    # channel-born tab is bound to) has no task here but IS in flight: the same
    # read the slots summary makes, so the open pane and the sidebar agree and
    # the pane does not offer Resume on a turn that is still answering.
    if not running and slot.linked_turn_running:
        running = True
    # Admission-only running has no numbered turn yet. Omitting the pair keeps
    # this response from naming the preceding turn as the one currently running.
    turn_identity: dict[str, object] = (
        {}
        if running and not turn_running
        else {"turn": slot._turn_generation, "turn_gen": chunk_generation()}
    )
    stopping = slot._stopping
    # The stop machine's phase ('idle' | 'soft_pending' | 'killing'). A poll-only
    # reader (the app SDK's ChatEmbed) has no WS frame to learn it from, and
    # without it a pending soft cancel looks exactly like an unpressed Stop.
    stop_state = slot._stop_state
    # Whether a recent declined Stop (the session was compacting) makes the next
    # press the session reset: the same read the slots frame and the stop route
    # use, so a reader that opens or returns mid-window is warned as well.
    stop_declined = stop_declined_armed(slot)
    # The slot list's flag, from the same source, so ChatEmbed can say the
    # session waits on something only the full chat shows.
    full_chat_waits = slot._full_chat_waits
    needs_full_chat = full_chat_waits(key) is True if full_chat_waits is not None else False
    # Whether that wait is only an MCP question, which ChatEmbed draws read-only and
    # names in its own words.
    question_only = needs_full_chat and waits_on_question_only(state, slot)
    # The work the session still owns, the closed list ``session_status`` reports:
    # a turn can end while its sub-agents run, so ``running`` alone reads idle for
    # a session that will still report back. An in-memory read, on the loop like
    # every field above. Imported here: this body runs on the ``chat_handlers``
    # facade's globals.
    from kiro_crew.dashboard.session_activity import session_activity

    activity = list(session_activity(state, slot))
    display_title = slot.display_title
    # Shallow copies, so the off-loop render below reads a frozen entry while
    # the loop keeps editing the live one; the view helper does the redaction.
    # The two origin stamps ride along because the view reads them to decide
    # whether an entry is shown as typed (`queue_entry_is_user_origin`), and the
    # three restore marks because it reads them for `restored` and `held`
    # (`is_held_queue_entry`).
    from kiro_crew.dashboard.slot_queue_repository import (
        PUT_BACK_KEY,
        RESTORED_BOOT_ACCEPTED_KEY,
        RESTORED_QUEUE_KEY,
        RESTORED_SEND_CHOSEN_KEY,
    )

    queue_snapshot = [
        {
            "id": q["id"],
            "content": q["content"],
            "kind": q.get("kind", ""),
            "meta": dict(q.get("meta") or {}),
            "_directive_user_origin": q.get("_directive_user_origin", False),
            "_directive_channel_origin": q.get("_directive_channel_origin", False),
            RESTORED_QUEUE_KEY: q.get(RESTORED_QUEUE_KEY, False),
            RESTORED_SEND_CHOSEN_KEY: q.get(RESTORED_SEND_CHOSEN_KEY, False),
            RESTORED_BOOT_ACCEPTED_KEY: q.get(RESTORED_BOOT_ACCEPTED_KEY, False),
            PUT_BACK_KEY: q.get(PUT_BACK_KEY),
            **({"edit_rev": q["edit_rev"]} if isinstance(q.get("edit_rev"), int) else {}),
        }
        for q in slot._queue
    ]
    # Judged on the live entries, in the same tick as the copy: the copy drops
    # fields the durable writer weighs, so its verdict would differ from the write's.
    # The held steers the writer saves ahead of the queue count too.
    queue_refused = refused_durable_ids(slot.durable_source())
    from kiro_crew.dashboard.responsive_chat import written_queue_ids

    queue_written = written_queue_ids(slot)
    context_fields = await _context_snapshot_fields(state, slot)
    # Imported here, not at module scope: this function runs on the handlers
    # module's globals (``_facade_compose.compose``).
    from kiro_crew.dashboard import wire_render

    # One read shape of this session: the newest page (whatever its size),
    # an older page by its cursor, or the whole history. Until its row memo
    # has been filled in the background, it is rendered without the memo.
    memo_scope = (slot_history_key(slot), before, limit_raw is None and before_raw is None)
    # A page (a limit or a cursor position) is also bounded by bytes; the whole-history
    # read is not. A cursor read is cut only on ``page_bytes=1`` (a reader that pages
    # older), inside the planner (``byte_floor``), which keeps its row-position contract.
    cursor_bytes = cursor_mode and request.query.get("page_bytes") == "1"
    paged = not cursor_mode and (limit_raw is not None or before_raw is not None)
    use_memo, fill = wire_render.plan_read(memo_scope)
    # ``crew_chat_id=1``: the slot's Crew API chat id, for the machine owner alone.
    from kiro_crew.dashboard.crew_api_slot_chat_id import slot_detail_field

    crew_chat_field = await slot_detail_field(request, state, name)

    def _render(live_child: str) -> str:
        # Off-loop on purpose. Rendering applies a regex-heavy redaction
        # battery to every row; on a multi-MB session that blocked the event
        # loop past the loop-stall watchdog's exit budget and hard-exited the
        # gateway. Serializing the payload is a second loop-blocking cost, so
        # it lives in the thread too.
        #
        # The messages array is serialized on its own, reusing each unchanged
        # row's rendered text once the page's memo is filled (``wire_render``),
        # and spliced between the fields before and after it. The result is
        # byte-for-byte the ``json.dumps`` of the single dict these two halves
        # are cut from.
        #
        # The session's stored display verdicts (display_verdicts) let a cold
        # render skip the scan for every string a save already judged.
        page_has_more, page_next_before = has_more, next_before
        # Rows this read holds but the page does not send (a byte-budget cut, a
        # cursor read reaching back to its span): they sit above the page, so
        # the prompt above it is the newest among them before ``prompt_found``.
        above_rows: list[dict] = []
        prompt_field: dict[str, Any] | None = None
        with display_verdicts.session(verdict_key):
            plan: slot_detail_delta.PagePlan | None = None
            if cursor_mode:
                # Row by row, so a position in the page can be checked against
                # the reader's cursor and only the rows after it sent.
                first = slot_detail_delta.render_from(next_before, total, limit, delta_cursor)
                fragments, identities = wire_render.prepare_message_rows(
                    messages[first - next_before :],
                    running,
                    live_child=live_child,
                    workspace=workspace,
                    use_memo=use_memo,
                    scope=memo_scope,
                )
                plan = slot_detail_delta.plan_page(
                    fragments,
                    identities,
                    page_start=first,
                    total=total,
                    window=limit,
                    cursor=delta_cursor,
                    byte_floor=(first + _oldest_over_byte_budget(fragments) if cursor_bytes else 0),
                )
                messages_json = "[" + ", ".join(plan.fragments) + "]"
                above_rows = messages[: max(0, plan.next_before - next_before)]
            elif use_memo or paged:
                fragments, _identities = wire_render.prepare_message_rows(
                    messages,
                    running,
                    live_child=live_child,
                    workspace=workspace,
                    use_memo=use_memo,
                    scope=memo_scope,
                )
                if paged:
                    dropped = _oldest_over_byte_budget(fragments)
                    if dropped:
                        fragments = fragments[dropped:]
                        page_next_before += dropped
                        page_has_more = True
                        above_rows = messages[:dropped]
                messages_json = "[" + ", ".join(f for f in fragments if f is not None) + "]"
            else:
                messages_json = json.dumps(
                    _prepare_messages(messages, running, live_child=live_child, workspace=workspace)
                )
            if want_prompt_above and (cursor_mode or paged):
                from kiro_crew.dashboard import prompt_above as _prompt_above

                found = (
                    _prompt_above.newest_prompt_in(above_rows, next_before, budget=len(above_rows))
                    if not floor
                    else None
                ) or prompt_found
                prompt_field = _prompt_above.render_prompt_above(
                    found, running, live_child=live_child, workspace=workspace
                )
        page_fields: dict[str, Any] = {"has_more": page_has_more, "next_before": page_next_before}
        if plan is not None:
            # A page that met the display floor offers only the rows between the
            # floor and the first row it sends (cut by the window or the byte budget).
            page_fields = {
                "has_more": plan.next_before > next_before if floor_reached else plan.has_more,
                "next_before": plan.next_before,
            }
            if plan.cursor is not None:
                page_fields["cursor"] = plan.cursor
            if plan.delta is not None:
                page_fields["delta"] = plan.delta
        if want_prompt_above and (cursor_mode or paged):
            # Null when nothing is older than the page or no prompt was found.
            page_fields["prompt_above"] = prompt_field if page_fields["has_more"] else None
        head = json.dumps(
            {
                "key": key,
                # Redacted at emit like every sibling path (_ChatSlot.to_dict
                # does the same for the sidebar payload). Titles can be
                # LLM-generated or set by a rename, so they are content, not
                # configuration.
                "title": _redact_for_display(display_title),
                # A turn waiting in fair admission is still the accepted,
                # in-flight turn: ``running`` stays true so the composer keeps
                # its Stop control, and ``admission_queued`` says it has not
                # started yet (``shared_crew.admission_entry.admission_pending``).
                "running": running,
                "admission_queued": admission_queued,
                "background_queued": background_queued,
                **turn_identity,
                "stopping": stopping,
                "stop_state": stop_state,
                "stop_declined": stop_declined,
                "needs_full_chat": needs_full_chat,
                **({"full_chat_question_only": True} if question_only else {}),
                "activity": activity,
                **({"thinking": _redact_for_display(live_thinking)} if live_thinking else {}),
                **crew_chat_field,
            }
        )
        tail = json.dumps(
            {
                "queue": queue_view(queue_snapshot, queue_refused, queue_written),
                "total": total,
                **page_fields,
                # Seeds the context meter on open. Turn-scoped WS frames alone
                # leave it empty for a session reopened in a new tab; omitted
                # entirely (not zeroed) when genuinely unknown, so the frontend
                # can tell "no reading" from "0% used".
                **context_fields,
            }
        )
        return "".join((head[:-1], ', "messages": ', messages_json, ", ", tail[1:]))

    # Per-slot single-flight: concurrent refetches of the same slot (WS
    # reconnect + switchSlot + chat_done all refetch) queue here instead of
    # each burning a worker thread on the same multi-MB redaction pass.
    async with slot._detail_render_lock:
        # Resolved INSIDE the lock, immediately before the render: the wait
        # behind another render can outlive a child, and a verdict sampled
        # before it would serve the dead child's link one more time. On the
        # event loop on purpose — the session pool is loop-owned and the probe
        # is two dict lookups plus a returncode read.
        live_child = _live_child_instance(state, slot)
        # The render and its UTF-8 encode fail closed like every read stage
        # above. Unguarded, a raise here escapes as aiohttp's bare text/plain 500
        # ("Internal Server Error"), which the client shows as a blank
        # transcript. Log the traceback under this handler's logger, naming the
        # slot, and answer the retryable 503 (``history_corpus_unreadable()``)
        # the read stages answer.
        try:
            body = await asyncio.to_thread(_render, live_child)
            encoded = body.encode()
        except Exception:
            logger.warning("slot-detail render/encode failed for %s", slot.key, exc_info=True)
            return history_corpus_unreadable()
    if identity:
        from kiro_crew.dashboard.desktop_agent_sessions import slot_identity

        # Asked once all is read: the session can close, or its key show another
        # conversation, meanwhile.
        if state._slots.get(name) is not slot or slot_identity(slot) != identity:
            return slot_not_found()
        _note_owner_focus(request, state, name)
    if fill:
        wire_render.schedule_fill(
            memo_scope, messages, running, live_child=live_child, workspace=workspace
        )
    # Access was decided above, so a 304 here is never an access shortcut.
    from kiro_crew.dashboard.conditional_get import conditional_json_response

    return await conditional_json_response(request, encoded)
