"""Rewind — edit a past user message and re-run from that point in place.

Unlike ``edit_resend`` (which truncates ``slot.messages`` in memory but
leaves the backing kiro-cli session file with stale forward turns),
``rewind`` swaps the underlying ACP session for a fresh one. This mirrors
kiro-cli's native ``/rewind`` slash command, which "rewinds the conversation
to a previous turn, forks into a new session" — except the *user-visible*
slot identity (key, title, folder, sidebar position) is preserved. The
orphaned kiro-cli session file is deleted so it does not pollute
``kiro-cli chat -l`` / the resume picker.

Contract:
- ``POST /api/chat/slots/{slot}/rewind``
- Body: ``{at_message_index: int, content: str}`` (or ``{ts, content}``), plus an
  optional ``at_message_id``: the row's ``meta.mid``. A chat with archived rows is
  edited by that id alone (``rotated_edit``); without it such a chat refuses.
- Prepares and persists the truncated history before replacing the live slot,
  discards the current ACP conversation, deletes the orphaned kiro-cli session
  file (best-effort), and re-runs from the edited prompt against a fresh ACP
  session.
"""

from __future__ import annotations

import asyncio
import copy
import logging

from aiohttp import web

from kiro_crew.dashboard import rotated_edit
from kiro_crew.dashboard.chat_delivery import queued_text_for_display
from kiro_crew.dashboard.chat_persistence import (
    _save_slot_to_history,
    _transfer_basis_to_worker,
    register_guarded_history_write,
)
from kiro_crew.dashboard.chat_runner import (
    _REPLAYS_COMPLETION_KEY,
    _run_chat,
    _start_next_queued_turn,
    settle_drained_subagent_notices,
)
from kiro_crew.dashboard.chat_utils import (
    SUBAGENT_COMPLETION_KIND,
    effective_session_key,
    reject_if_slot_under_construction,
    slot_history_key,
)
from kiro_crew.dashboard.chat_utils_injected_rows import card_answer_rewrite_refusal
from kiro_crew.dashboard.crew_api_app_turn import app_row_replay_refusal
from kiro_crew.dashboard.deferred_approvals import retire_cut_cards
from kiro_crew.dashboard.handlers import source_providers
from kiro_crew.dashboard.kiro_readiness import (
    refuse_rerun_after_signed_out_turn,
    reject_if_kiro_unverified,
    rerun_signs_in_via_kiro_cli,
    turn_gate_target,
)
from kiro_crew.dashboard.queue_removal import save_removal, unsaved_removal_warning
from kiro_crew.dashboard.relay_archive import relay_archive_refusal
from kiro_crew.dashboard.restored_rows import chained_older
from kiro_crew.dashboard.slot_buffers import flush_restored_hold
from kiro_crew.dashboard.slot_ownership import (
    audit_app_slot_denial,
    checkpoint_slot_replaced,
    deny_app_slot_access,
    slot_not_found,
)
from kiro_crew.dashboard.slot_persistence.write_guards import (
    finish_window_replace,
    publish_window_replace,
)
from kiro_crew.dashboard.slot_registry import SlotRegistry
from kiro_crew.dashboard.state import _TRANSIENT_ROLES, DashboardState
from kiro_crew.dashboard.system_notices import is_system_notice
from kiro_crew.kas_workflows import chat as kas_chat
from kiro_crew.sel import sel
from kiro_crew.session_map import _kiro_sessions_dir
from kiro_crew.shared_crew.turn_sender import sender_of

logger = logging.getLogger(__name__)

# How many times the cancellation path re-shields the in-flight native discard
# before giving up on learning its outcome. Each retry absorbs ONE further
# cancellation (a gateway shutdown landing on a handler already unwinding from a
# client disconnect), so this bounds a cancel storm rather than a duration -- the
# teardown itself always runs to completion. A single ``await`` on the task is
# defeated by exactly one more cancellation, which would leave an irreversible
# teardown unrecorded; giving up after the bound records the outcome as
# undetermined rather than assuming one. ``chat_regenerate`` carries the same
# reasoning for its history-rewrite drain (``_SAVE_DRAIN_ATTEMPTS``).
_DISCARD_DRAIN_ATTEMPTS = 8

# The same bound for the history rewrite's own drain, named the way
# ``chat_regenerate`` names it for the identical drain. A cancelled rewrite task
# loses both its outcome and its place in the slot's guarded-write registry, and
# the registry is what a close waits on before it retracts the slot's name, so
# abandoning the drain can cost the conversation rather than just the answer.
_SAVE_DRAIN_ATTEMPTS = 8


async def _delete_orphan_kiro_session(session_id: str) -> None:
    """Delete the orphaned kiro-cli session JSONL file, best-effort.

    The file lives at ``~/.kiro/sessions/cli/<session_id>.json`` (or
    ``.jsonl`` depending on kiro-cli version). Failures are logged at
    debug only — kiro-cli's own GC will eventually reclaim it.
    """
    if not session_id:
        return
    for suffix in (".json", ".jsonl"):
        candidate = _kiro_sessions_dir() / f"{session_id}{suffix}"
        try:
            await asyncio.to_thread(candidate.unlink, missing_ok=True)
        except OSError as exc:
            logger.debug("rewind: could not delete %s: %s", candidate, exc)


def _rotated(conv_log, key: str) -> bool:
    """Whether rotation archived some of this chat's rows. BLOCKING.

    A chat that rotated keeps its oldest rows in the archive, and slot detail
    counts them in the positions a rewind is sent in. Neither an index nor a
    ``ts`` places a row against the archive safely (rows can be redacted, and
    stamps follow the clock that wrote them, not the row order), so a rewind of
    a rotated chat goes by the row's id (:mod:`rotated_edit`) or refuses. Any
    error reading that state counts as rotated: the guard fails closed, never a
    500 and never a rewind it cannot vouch for.
    """
    from kiro_crew.dashboard.archived_prefix import count

    if conv_log is None:
        return False
    try:
        return count(conv_log, key) != 0
    except Exception:  # noqa: BLE001 - unreadable rotation state refuses the rewind
        logger.warning("rewind: rotation state of %s unreadable", key, exc_info=True)
        return True


def _rotation_probe(conv_log, key: str) -> tuple[int | None, bool]:
    """The transcript's ``rotation_generation``, read first, and :func:`_rotated`.

    A truncating save that finds another generation refuses, so a rotation
    that lands after this read cannot slip in under the cut. An unreadable
    generation refuses like :func:`_rotated`.
    """
    if conv_log is None:
        return None, False
    try:
        generation = conv_log.rotation_generation(key)
    except Exception:  # noqa: BLE001 - unreadable rotation state refuses the rewind
        logger.warning("rewind: rotation generation of %s unreadable", key, exc_info=True)
        return None, True
    return generation, _rotated(conv_log, key)


def _live_tail(
    conv_log, key: str, mid: str | None, window: list[dict], slot_generation: int, basis: int | None
) -> rotated_edit.LiveTail | None:
    """What a rotated chat's edit of the row *mid* drops, or ``None`` to refuse. BLOCKING.

    The window must have been loaded at *basis*: an older one can hold rows the
    rotation moved, and its count of older rows then names other rows. Generation 0
    with archived rows is a rotation the file has no record of, so nothing says
    which side of it the window was loaded on.
    """
    if not basis or slot_generation != basis:
        return None
    return rotated_edit.read(conv_log, key, mid, window)


def _rotated_since(
    conv_log, key: str, basis: int | None, tail: rotated_edit.LiveTail | None = None
) -> bool:
    """Whether *key*'s ``rotation_generation`` moved past *basis*; unreadable counts.

    With *tail*, whether the rows an edit of a rotated chat was allowed on changed too.
    """
    if conv_log is None or basis is None:
        return False
    try:
        if conv_log.rotation_generation(key) != basis:
            return True
    except Exception:  # noqa: BLE001 - unreadable rotation state refuses the rewind
        logger.warning("rewind: rotation generation of %s unreadable", key, exc_info=True)
        return True
    return tail is not None and not rotated_edit.holds(conv_log, key, tail)


def _near_rotation(conv_log, key: str) -> bool:
    """Whether *key*'s transcript is at or past half its rotation budget; unreadable counts.

    shortcut: a size bound, not a guarantee -- one append larger than half the
    budget could still rotate it; replace once the swap can be undone.
    """
    if conv_log is None:
        return False
    from kiro_crew import history

    try:
        size = conv_log._path(key).stat().st_size
    except FileNotFoundError:
        return False
    except Exception:  # noqa: BLE001 - unreadable size refuses the swap
        logger.warning("rewind: transcript size of %s unreadable", key, exc_info=True)
        return True
    return size * 2 >= history._SESSION_MAX_BYTES


def _headerless(conv_log, key: str) -> bool:
    """Whether *key*'s transcript file has no metadata line; an unreadable one counts.

    No file yet is not headerless: nothing on disk can rotate, and the save
    writes a new file with its metadata line.
    """
    if conv_log is None:
        return False
    try:
        return conv_log._path(key).exists() and not conv_log.get_metadata(key)
    except Exception:  # noqa: BLE001 - unreadable metadata refuses the swap
        logger.warning("rewind: metadata of %s unreadable", key, exc_info=True)
        return True


def _save_refused_by_rotation(
    conv_log, key: str, basis: int | None = None, tail: rotated_edit.LiveTail | None = None
) -> bool:
    """Whether a refused truncating save was the rotation guard's; unreadable counts.

    An edit allowed on a rotated chat (*tail*) is the guard's only when the files
    moved. Otherwise the chat had no archived rows when the edit read it, and every
    rotation leaves some.
    """
    if tail is not None:
        return _rotated_since(conv_log, key, basis, tail)
    return _rotated(conv_log, key)


async def refused_save_answer(
    conv_log,
    slot,
    expected_history_key: str,
    rebound_code: str,
    basis: int | None,
    tail: rotated_edit.LiveTail | None,
) -> web.Response | None:
    """The answer to a refused truncating save, or ``None`` for the caller's generic 503.

    A tab that now points at another transcript was rebound while saving, whatever
    that file holds: the route's *rebound_code*, as its commit-side check answers.
    Otherwise the rotation is read on the transcript the edit pinned.
    """
    if slot_history_key(slot) != expected_history_key:
        return web.json_response(
            {
                "error": "the conversation changed while saving; retry the edit",
                "code": rebound_code,
            },
            status=503,
        )
    if await asyncio.to_thread(
        _save_refused_by_rotation, conv_log, expected_history_key, basis, tail
    ):
        return _rotated_chat_refusal()
    return None


def _slot_rebound_refusal() -> web.Response:
    """The tab moved to another transcript after its rotation read: nothing is cut."""
    return web.json_response(
        {
            "error": "the conversation changed while the edit was read; retry the edit",
            "code": "rewind_slot_rebound",
        },
        status=409,
    )


def _rotated_chat_refusal(
    error: str = "this chat moved its older messages to an archive, and this message "
    "can't be edited safely; fork the chat to edit it",
) -> web.Response:
    return web.json_response({"error": error, "code": "rewind_rotated_chat"}, status=409)


def _native_fork_point(prefix: list[dict]) -> str:
    """The native message id the retained *prefix* ends on, or ``""``.

    Runtime notices and wire-only rows (the ``done`` every finished turn leaves
    in the live window) are not part of the native conversation and are skipped.
    Any other last row -- a tool call cut off mid-turn, a user row -- marks no
    finished assistant message to fork at, so the rewind starts fresh instead.
    """
    for row in reversed(prefix):
        role, meta = row.get("role"), row.get("meta")
        if role == "system" or role in _TRANSIENT_ROLES or is_system_notice(role, meta):
            continue
        message_id = meta.get("native_message_id") if isinstance(meta, dict) else None
        if role != "assistant" or not isinstance(message_id, str):
            return ""
        return message_id
    return ""


async def api_chat_slot_rewind(request: web.Request) -> web.Response:
    """POST /api/chat/slots/{slot}/rewind — edit a past message and re-run in place.

    Body: ``{at_message_index?: int, ts?: str, at_message_id?: str, content: str}``

    Effect: replaces the slot's ACP session with a fresh one primed only with
    messages up to (but not including) ``at_message_index``, then runs the
    edited prompt against it. On the claude backend the fresh session is a fork
    of the native one cut at the retained prefix's last assistant message, so it
    keeps that history whole; elsewhere, or when the fork cannot run, it is
    primed with the text replay. Slot key, title, folder, sidebar position, and
    color are unchanged.
    """
    # Destructive: this truncates and PERSISTS history before the background
    # turn runs, so a failed turn cannot undo it. Unlike an ordinary send, the
    # readiness latch must be honored BEFORE the mutation, when that turn signs
    # in via kiro-cli.
    state: DashboardState = request.app["state"]
    name = request.match_info["slot"]
    kiro_turn = await rerun_signs_in_via_kiro_cli(state.sessions, state._slots.get(name))
    if kiro_turn:
        # The session the rerun's turn will run on names its harness; the slot
        # is looked up again after the await, so this read only feeds the gate.
        # A rewind either discards the live conversation (the turn cold-starts on
        # the configured route) or, with sub-agents attached, swaps it on the live
        # process, so the gate judges both.
        harness_turn, turn_session = turn_gate_target(state, name)
        blocked = await reject_if_kiro_unverified(
            request,
            harness_turn=harness_turn,
            session_key=turn_session,
            turn_reuses_session=False,
            may_keep_live_process=True,
        )
        if blocked is not None:
            return blocked
    slot = state._slots.get(name)
    request_app = request.get("app", "")
    # The readiness await above can outlast a close and a same-name create; the
    # slot the per-slot checkpoint judged is the only one this may act on.
    if not slot or checkpoint_slot_replaced(request, slot):
        return slot_not_found()
    under_construction = reject_if_slot_under_construction(state, slot)
    if under_construction is not None:
        return under_construction

    # App ownership check -- the shared decision fork uses too, so apps can't
    # rewind slots they don't own. 404 (not 403): indistinguishable from a
    # missing slot (CWE-204); the true reason is logged via SEL.
    denied = deny_app_slot_access(request_app, slot, name, "chat.slot_rewind")
    if denied is not None:
        return denied

    # A relay archive is read-only. AFTER the app-ownership 404 above so a
    # foreign app cannot tell an archive apart from a missing slot via the 409.
    refusal = relay_archive_refusal(slot)
    if refusal is not None:
        return refusal

    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)
    if not isinstance(body, dict):
        return web.json_response(
            {"error": "body must be a JSON object", "code": "body_not_object"}, status=400
        )

    raw_index = body.get("at_message_index", body.get("index"))
    ts = body.get("ts")
    raw_content = body.get("content")
    if not isinstance(raw_content, str):
        return web.json_response({"error": "content must be a string"}, status=400)
    content = raw_content.strip()
    if not content:
        return web.json_response({"error": "content is required"}, status=400)
    if len(content) > 32_768:
        return web.json_response({"error": "content too long (max 32768 chars)"}, status=400)
    from kiro_crew.dashboard.chat_fork import message_id_refusal

    at_message_id = body.get("at_message_id")
    bad_message_id = message_id_refusal(at_message_id)
    if bad_message_id is not None:
        return bad_message_id

    # The stored conductor mode pause is read (off the loop) before the pause
    # check under the lock, so a paused crew's history is not rewritten
    # right after a restart.
    from kiro_crew import crew_pause as _crew_pause

    await _crew_pause.ensure_loaded()
    async with slot._lock:
        if request_app and state._slots.get(name) is not slot:
            return slot_not_found()
        # Whether this chat has sub-agent work that a discard would end. With none,
        # the rewind discards exactly as it always has; with some, it first tries to
        # swap the conversation on the live process (``swap_conversation``), which
        # keeps them running and reporting to this chat. The same predicate the
        # reset route and the deferred discard read, failing toward "attached".
        # It awaits a store read, and a send, a pause or a cron append can land
        # meanwhile without this lock, so it runs BEFORE every check and every
        # read of the window below.
        from kiro_crew.dashboard.chat_utils_completion import subagents_attached_async

        probed_session_key = effective_session_key(slot)
        keep_children = state.sessions is not None and await subagents_attached_async(
            state, slot, probed_session_key, "chat.rewind"
        )
        # Also before the checks below: no await may sit between them and the
        # dispatch reservation. Its answer is acted on only once they pass.
        # The generation is read first: a rotation between the two reads then
        # shows in one of them, and the truncating save refuses on a newer one.
        rotation_key = slot_history_key(slot)
        # A swap cannot be undone if the save then refuses, so a file with no
        # metadata line keeps its refusal until the swap can wait for the save:
        # read that before anything else.
        swap_headerless = keep_children and await asyncio.to_thread(
            _headerless, state.conversation_log, rotation_key
        )
        rotation_basis, rotated = await asyncio.to_thread(
            _rotation_probe, state.conversation_log, rotation_key
        )
        live_tail = (
            await asyncio.to_thread(
                _live_tail,
                state.conversation_log,
                rotation_key,
                at_message_id,
                list(slot.messages),
                slot._disk_older_generation,
                rotation_basis,
            )
            if rotated
            else None
        )
        # A swap cannot be undone if the save then refuses, so the swap path
        # refuses where a rotation could land during it.
        near_rotation = keep_children and await asyncio.to_thread(
            _near_rotation, state.conversation_log, rotation_key
        )
        if slot.running:
            return web.json_response({"error": "slot is running"}, status=409)
        if slot.is_closing:
            # A close that is already running has fenced the slot and waits for
            # the truncating writes registered against it. Admitting a rewind
            # into that wait dispatches a write the close has stopped waiting
            # for. ``cancel_close`` releases the fence on every path that leaves
            # the slot live, so an aborted close re-admits the edit.
            return web.json_response(
                {"error": "slot is closing", "code": "slot_closing"}, status=409
            )
        if state._slots.get(name) is not slot:
            # Closed or replaced during the reads above.
            return slot_not_found()
        live_index = rotated_edit.window_index(slot.messages, live_tail)
        if rotated and live_index is None:
            return _rotated_chat_refusal()
        if swap_headerless or (rotated and keep_children):
            # A rotated chat's save also refuses when a row lands in its files
            # after the read above, and a finished sub-agent run can add one.
            return _rotated_chat_refusal(
                "this chat can't be edited while its sub-agents are running; "
                "fork the chat to edit it"
            )
        if near_rotation:
            return _rotated_chat_refusal(
                "this chat is too long to edit while its sub-agents are running; "
                "fork the chat to edit it"
            )
        from kiro_crew import bot_pause, crew_pause

        if crew_pause.holds_slot(slot):
            # Nothing is truncated: a rewind whose replacement turn cannot run
            # while the crew is paused would leave a rewritten chat unanswered.
            text = bot_pause.paused_text(slot, "turn")
            return web.json_response({"error": text, "code": "crew_paused"}, status=409)
        if not kiro_turn:
            signed_out = refuse_rerun_after_signed_out_turn(slot)
            if signed_out is not None:
                return signed_out

        msgs = slot.messages

        # The frontend builds its index against read_messages_chained() — see
        # chat_fork.py and chat_handlers.api_chat_slot_detail. slot.messages
        # holds at most the last 500 messages of that chained view; older
        # messages live in archived sibling session files and are summarised
        # by slot._disk_older_count. Validate inputs against the chained
        # length so error messages match what the user sees, and translate
        # back to a slot.messages-relative index for the truncation below.
        # Deliberately the all-rows counter: the frontend's index space is the
        # chained DISK read plus the raw window, so on-disk-line units are the
        # ones that line up (the durable-only counter measures a different,
        # role-filtered space).
        disk_older = chained_older(slot)
        chained_len = disk_older + len(msgs)

        # Resolve the index. ``ts`` takes precedence over ``at_message_index``
        # so frontends can route around message-list reordering. A rotated chat's
        # row was placed by its id above, and by nothing else.
        if live_index is not None:
            index = live_index
        elif ts:
            if not isinstance(ts, str):
                return web.json_response({"error": "ts must be a string"}, status=400)
            index = next(
                (i for i, m in enumerate(msgs) if m.get("ts") == ts and m.get("role") == "user"),
                -1,
            )
            if index < 0:
                # Fall back to scanning the archived chained portion so we
                # can return a clear refusal instead of "user message not
                # found for ts" — the message exists but is out of reach.
                if disk_older > 0 and state.conversation_log is not None:
                    try:
                        chained = await asyncio.to_thread(
                            state.conversation_log.read_messages_chained,
                            slot_history_key(slot),
                        )
                    except Exception:
                        logger.debug("rewind: chained scan for ts failed", exc_info=True)
                        chained = []
                    if any(
                        m.get("ts") == ts and m.get("role") == "user" for m in chained[:disk_older]
                    ):
                        return web.json_response(
                            {
                                "error": "cannot rewind into archived history; "
                                "reload the slot or use fork instead"
                            },
                            status=400,
                        )
                return web.json_response({"error": "user message not found for ts"}, status=400)
        elif isinstance(raw_index, bool) or not isinstance(raw_index, int):
            return web.json_response(
                {"error": "at_message_index must be a non-negative integer"},
                status=400,
            )
        elif raw_index < 0 or raw_index >= chained_len:
            return web.json_response(
                {
                    "error": f"at_message_index {raw_index} out of range "
                    f"(have {chained_len} messages)"
                },
                status=400,
            )
        elif raw_index < disk_older:
            return web.json_response(
                {
                    "error": f"cannot rewind to index {raw_index}: in archived history "
                    f"(older than offset {disk_older}); "
                    f"reload the slot or use fork instead"
                },
                status=400,
            )
        elif msgs[raw_index - disk_older].get("role") != "user":
            return web.json_response({"error": "index is not a user message"}, status=400)
        else:
            index = raw_index - disk_older

        # A Kiro Workflows run launched from this message or after it may be
        # driven by the very conversation this rewind discards: refused while
        # one is still live (paused included), like the Kiro IDE's checkpoint
        # guard. Before any mutation, so a refusal changes nothing. The same
        # guard runs on edit-resend and regenerate (``kas_chat.rewind_refusal``).
        kas_refusal = kas_chat.rewind_refusal(slot.key, msgs[index].get("ts"))
        if kas_refusal is not None:
            return web.json_response(
                {
                    "error": kas_refusal["error"],
                    "code": kas_chat.REWIND_REFUSED_CODE,
                    "runs": kas_refusal["runs"],
                },
                status=409,
            )

        # Capture orphan info before any mutation, so we can clean up the
        # kiro-cli session file even if the swap path errors out partway.
        session_key = effective_session_key(slot)
        if session_key != probed_session_key:
            # A cron injection re-linked the slot during the probe, so its answer
            # is about another session.
            return web.json_response(
                {
                    "error": "the conversation changed while saving; retry the edit",
                    "code": "rewind_slot_rebound",
                },
                status=409,
            )

        # An app may rewind only the slot's OWN dashboard session. An
        # app-owned slot can carry a channel link (``linked_session_key``),
        # and ``session_key`` then addresses a foreign channel conversation
        # -- rewinding through it would clear the native identity of a
        # session the app does not own. Same 404-not-403 shape as the
        # ownership check above (anti-enumeration); SEL records the truth.
        if request_app and getattr(slot, "linked_session_key", ""):
            audit_app_slot_denial(
                request_app, "chat.slot_rewind", name, "app cannot rewind a channel-linked slot"
            )
            return slot_not_found()

        # Only the message's author may rewrite it for everyone in the session
        # (``shared_crew.edit_rule``). After the app 404s, before any mutation.
        from kiro_crew.shared_crew.edit_rule import refuse_unless_author

        not_author = refuse_unless_author(request, msgs[index])
        if not_author is not None:
            return not_author
        card_answer = card_answer_rewrite_refusal(msgs[index])
        if card_answer is not None:
            return card_answer

        # A background job of this conversation ends with it, on the swap path too. Only a
        # turn starts one, and none runs here.
        if state.sessions is not None:
            from kiro_crew.dashboard.chat_handlers import _background_jobs_response

            jobs_409 = _background_jobs_response(
                state.sessions.get_provider(session_key), "edit the message"
            )
            if jobs_409 is not None:
                return jobs_409

        # A hold a restart restored into this idle slot is owed to this turn, above
        # its user row. Flushed on the LIVE slot, not the scratch copy below: the
        # copy shares the hold and its note dicts, so a flush there would retire
        # notes from the live hold for rows a refused rewind then throws away. A
        # refused rewind leaves the notes delivered here, as the next seam would.
        rewound_row = msgs[index]
        refusal = app_row_replay_refusal(slot, rewound_row)
        if refusal is not None:
            return refusal
        pre_flush_rows = list(slot.messages)
        pre_flush_ids = {id(row) for row in pre_flush_rows}
        flush_restored_hold(slot, logger=logger)
        restored_rows = [row for row in slot.messages if id(row) not in pre_flush_ids]
        # The flush's append can trim the window's front, which moves the index
        # and the archived count it is offset by.
        index = next((i for i, row in enumerate(slot.messages) if row is rewound_row), -1)
        disk_older = chained_older(slot)
        if index < 0:
            return web.json_response(
                {"error": "user message not found", "code": "user_message_not_found"},
                status=400,
            )

        # The transcript this rewind was authorized against. A concurrent
        # rebinding (a cron injection re-linking the slot) moves the slot to
        # another transcript while the boundaries below are pending; the
        # commit re-checks this key so the edit can never land on state it
        # never read.
        expected_history_key = slot_history_key(slot)
        if expected_history_key != rotation_key:
            # Rebound after the rotation read: that answer is about another transcript.
            return _slot_rebound_refusal()
        orphan_kiro_session_id = ""
        if state.sessions is not None:
            try:
                orphan_kiro_session_id = state.sessions._session_map.get(session_key) or ""
            except Exception:
                logger.debug("rewind: failed to read session_map", exc_info=True)
        native_fork_point = _native_fork_point(slot.messages[:index])

        # Prepare the prospective state on a copy. The dirty-slot flush can run
        # while either durable boundary below is pending, so exposing a truncated
        # live window here could make a rejected edit permanent.
        prospective_slot = copy.copy(slot)
        # The restored notes' rows follow the kept prefix, above the rewound row.
        prospective_slot.messages = list(slot.messages[:index]) + restored_rows
        prospective_slot._queue = []
        prospective_slot._pending = list(slot._pending)
        prospective_slot._question_pending = dict(slot._question_pending)
        prospective_slot._on_question_retired = None
        prospective_slot.event = asyncio.Event()
        if prospective_slot._pending:
            prospective_slot.event.set()
        prospective_slot._dirty = True
        prospective_slot._resumed_count = 0
        prospective_slot._pending_rewrite = True

        # The backing queue belongs to the discarded suffix too. Entries that
        # arrive AFTER this snapshot (a send diverted to the queue by the
        # reservation below) are not part of it and must survive the commit.
        discarded_queue = list(slot._queue)
        discarded_queue_ids = {item["id"] for item in discarded_queue}
        # So are the sub-agent reports a Stop held for that suffix, wherever they are
        # by the commit: a Stop during the awaits moves queued ones aside.
        discarded_queue_ids |= {item["id"] for item in slot._held_reports}

        # Build the user row through the slot's normal append path without
        # publishing it to the live slot before persistence succeeds. This row
        # is ALSO the turn's input (``_run_chat`` below runs the same value), so
        # the session's own human's edit is delivered AS TYPED -- the rule an
        # ordinary send follows -- and redacting it would strip a link the human
        # kept in the message from the model. An app-driven rewind
        # (``request_app`` set) is not the reader's own words, so it stays
        # display-redacted, matching ``queue_entry_is_user_origin``'s boundary.
        # ``not request_app`` is the whole owner test here, not a narrowing of
        # that discriminator: this HTTP endpoint carries only the dashboard
        # composer or an app, so a channel or producer ``kind`` stamp (the other
        # two legs ``queue_entry_is_user_origin`` checks on the drain) cannot
        # reach it -- the sole question left is whether an app drives the edit.
        _user_origin = not bool(request_app)
        redacted_content = queued_text_for_display(content, user_origin=_user_origin)
        prospective_slot.append("user", redacted_content, "msg msg-u")
        msgs_snapshot = list(prospective_slot.messages)
        # The frozen-prefix boundary this snapshot must be written against. An
        # ``append`` at the window cap credits trimmed rows to this counter, so a
        # save that read it AFTER such a trim would emit the trimmed rows twice --
        # once in the frozen prefix, once at the head of the snapshot. Captured
        # here, with no await between it and the snapshot above, so the pair is
        # exact; the save refuses on drift and this endpoint answers its retryable
        # 503.
        pre_await_disk_older_count = slot._disk_older_count
        # The trim advances the durable POSITION base beside the disk boundary,
        # and the two must move together or absolute positions
        # (``session_control.read_messages``) disagree with the window: a row
        # counted as having left the front while it is still IN the window either
        # refuses a valid cursor (``since < base``) or repeats rows. The save has
        # no contract on this one, so it travels only to the commit.
        pre_await_disk_older_durable_count = slot._disk_older_durable_count
        pre_await_disk_older_rotated_rows = slot._disk_older_rotated_rows
        # Row identities on the LIVE slot at the boundary. A workflow or cron
        # completion appends WITHOUT taking ``slot._lock`` (``workflow_inject``
        # calls ``append_and_surface`` straight on the event loop), so a
        # wholesale replace at the commit drops the injected row -- and the
        # rewrite cannot put it back, because a rewrite deliberately skips the
        # cross-process-append scan (``collect_foreign=not rewrite`` in
        # ``chat_persistence``). Keeping it in the window is what makes the next
        # ORDINARY flush re-persist it. Identity rather than a length: an
        # ``append`` at the window cap trims the front, so a positional slice
        # would either re-adopt trimmed rows or miss the arrived one.
        # RETAINED lists, not just the id sets. An ``id()`` is an integer that
        # says nothing about the object's lifetime, and nothing else here keeps
        # the pre-await rows alive: the window trims at the cap
        # (``_MAX_SLOT_MESSAGES``) and a low-index edit pins nothing ahead of
        # ``index`` (at index 0 the prospective copy is empty), so a leading row
        # can be freed while the awaits below run and CPython can hand its id to a
        # newly appended arrival. The commit would then read that arrival as "not
        # new" and drop it -- the exact loss this snapshot exists to prevent.
        # Holding the rows keeps every id unique to the object that minted it.
        # ``meta.mid`` is not an alternative identity: ``append`` skips it for
        # restored rows (``mint_mid=False``) and for the wire-only roles.
        pre_await_rows = list(slot.messages)
        pre_await_row_ids = {id(row) for row in pre_await_rows}
        pre_await_pending = list(slot._pending)
        pre_await_pending_ids = {id(row) for row in pre_await_pending}
        retired_question_ids = [
            question_id
            for question_id in slot._question_pending
            if question_id not in prospective_slot._question_pending
        ]

        # Reserve the slot BEFORE the awaits below. ``slot.running`` derives
        # from ``slot.task``, and the send path is not serialized on
        # ``slot._lock``: without a live task, a send arriving while either
        # durable boundary is pending observes an idle slot, appends its row
        # to ``slot.messages`` and dispatches a competing turn -- which the
        # commit below would then erase. Publishing the dispatch task here
        # (no await between the idle check above and this assignment) makes
        # such a send take the queue path instead; the entry is not in
        # ``discarded_queue``, so the commit preserves it and the replacement
        # turn's own teardown drain delivers it. On abort the task starts the
        # next queued turn itself, so a diverted send is never stranded.
        dispatch_ready = asyncio.Event()
        dispatch_commit = False

        # Decided at request time, carried by the dispatch: see ``api_chat``.
        _owner_sent = source_providers.is_host_owner_dashboard_request(request)
        _teammate_sent = sender_of(request)

        async def _rewind_dispatch() -> None:
            await dispatch_ready.wait()
            if request_app and state._slots.get(name) is not slot:
                return
            if dispatch_commit:
                await _run_chat(
                    state,
                    slot,
                    redacted_content,
                    _directive_user_origin=not bool(request_app),
                    _directive_owner_origin=_owner_sent,
                    _directive_teammate_origin=_teammate_sent,
                    # See ``api_chat``: an observed app must be NAMED, because the
                    # actor resolver's fallback is ``user``. ``""`` is the
                    # parameter's own default and reads as "not named".
                    _turn_actor="app" if request_app else "",
                )
                return
            # Rewind rejected. A send diverted to the queue by this
            # reservation has no drain trigger of its own (no turn ran), so
            # hand it to the canonical successor dispatch, which re-validates
            # holds before starting anything. Entries that were already
            # queued before the rewind keep waiting for their own trigger.
            if any(entry["id"] not in discarded_queue_ids for entry in slot._queue):
                if await _start_next_queued_turn(state, slot):
                    return
            state.push_slots_update()

        task = asyncio.create_task(_rewind_dispatch())
        slot.task = task
        state._background_tasks.add(task)
        task.add_done_callback(state._background_tasks.discard)

        def _on_done(t: asyncio.Task) -> None:
            if not t.cancelled() and t.exception() is not None:
                logger.error("rewind _run_chat failed for %s", slot.key, exc_info=t.exception())

        task.add_done_callback(_on_done)

        def _sel_native_destroyed(reason: str, *, native_cleared: str = "1") -> None:
            """Record a destroyed native context that never reached a commit.

            ``discard_conversation`` plus ``aflush`` are irreversible: past that
            point the provider-side conversation is gone whether or not this
            request goes on to succeed. SEL already carries this endpoint's
            denials and its successful commits, so without this record the ONE
            outcome that destroyed context WITHOUT committing anything is the
            only one missing from the audit trail -- and it is the only one that
            cannot be reconstructed from the others, because in the trail it is
            indistinguishable from a denial that touched nothing.

            ``native_cleared`` is a THREE-valued field, not a flag, because the
            teardown has three outcomes and only two of them are facts: it
            happened, it did not, or the check that would have told us raised.
            ``"unknown"`` is what the third writes. A boolean here forced the one
            case the audit exists for to be spelled as one of the other two, and
            an audit that goes quiet on the outcome it could not determine is
            worse than none: its silence reads as nothing to report.
            """
            sel().log_api_access(
                caller=request_app or "dashboard",
                operation="chat.rewind",
                outcome="error",
                source="dashboard",
                resources=f"slot={slot.key},native_cleared={native_cleared}",
                error=reason,
            )

        # Durably clear the native resume sid before committing the edited
        # history. A failure leaves the original branch intact and dispatches
        # no replacement turn.
        # True once the conversation was swapped on the live process, which has
        # then already started the fresh one: there is no cold start to fork.
        swapped = False
        # The resume pointer the discard clears, and whether it did. A save that
        # then refuses the edit puts it back: the kiro-cli session file is only
        # deleted after the commit, so the next turn resumes the original
        # conversation. A swap moved the live process on and has nothing to restore.
        prior_pointer: dict | None = None
        native_dropped = False

        async def _restore_native_pointer() -> str:
            """Restore the cleared resume pointer; answers the SEL ``native_cleared``."""
            if not native_dropped or prior_pointer is None:
                return "1"
            try:
                if not state.sessions._session_map.restore_cleared_sid(session_key, prior_pointer):
                    return "1"
                await state.sessions.aflush()
            except Exception:
                logger.warning(
                    "rewind: failed to restore the resume sid for %s", session_key, exc_info=True
                )
                return "unknown"
            return "restored"

        try:
            # A rotation since the probe refuses here, before the teardown, so
            # the refused edit leaves the native conversation resumable.
            if await asyncio.to_thread(
                _rotated_since, state.conversation_log, rotation_key, rotation_basis, live_tail
            ):
                state.push_slots_update()
                return _rotated_chat_refusal()
            if state.sessions is not None:
                # Shielded and drained for the same reason the history save below
                # is: ``discard_conversation`` pops the session and calls
                # ``clear_sid`` BEFORE its own remaining awaits
                # (``to_thread(unlink)``, ``provider.shutdown()``,
                # ``release_subagent_runtime``), so the destruction is already
                # true while those run. A client disconnect landing there would
                # otherwise propagate past every handler below with the context
                # gone and nothing recorded. The shield does not make the teardown
                # slower -- it was always going to run to completion -- it only
                # keeps this handler alive long enough to learn the outcome.
                sessions = state.sessions

                async def _drop_native_conversation() -> bool:
                    # ``skip_if_busy``: an inbound channel turn (a Slack reply
                    # on the linked session) holds the session semaphore while
                    # ``slot.running`` reads False, so the idle check above
                    # cannot see it -- an unconditional discard would tear
                    # down its provider mid-reply. The refusal is atomic with
                    # the busy probe inside the lifecycle service; the swap
                    # refuses on the same probe.
                    #
                    # ``refuse_if``: a start still loading the saved conversation
                    # (the tab's resume prefetch after a focus) has registered
                    # nothing to pop, so the discard would only clear the pointer,
                    # and the start would then register the old conversation and
                    # map it again under the edited transcript. Read in the
                    # discard's lock hold, where starts reserve the key.
                    nonlocal swapped

                    def _restoring() -> bool:
                        return sessions.restoring_start_in_flight(session_key)

                    if not keep_children:
                        return await sessions.discard_conversation(
                            session_key, skip_if_busy=True, refuse_if=_restoring
                        )
                    outcome = await sessions.swap_conversation(session_key)
                    if outcome == "swapped":
                        swapped = True
                        return True
                    if outcome == "busy":
                        return False
                    return await sessions.discard_conversation(
                        session_key,
                        skip_if_busy=True,
                        refuse_if=_restoring,
                        teardown_reason="the edit could not reuse the chat's process",
                    )

                prior_pointer = sessions._session_map.pointer_snapshot(session_key)
                discard_task = asyncio.ensure_future(_drop_native_conversation())
                try:
                    discarded = await asyncio.shield(discard_task)
                except asyncio.CancelledError:
                    # Drain to learn whether the teardown actually happened. The
                    # outcome is THREE-valued and the code says so: it destroyed
                    # (record it), it refused because the session was busy and
                    # destroyed nothing (record nothing), or we could not find out
                    # (record the unknown). Collapsing the third into
                    # ``destroyed = False`` asserted a fact this branch does not
                    # have, and suppressed the audit event on the one path most
                    # likely to need it.
                    #
                    # Bounded re-shield rather than a single ``await``: this await
                    # is itself a cancellation point, so one further cancel -- a
                    # gateway shutdown reaching a handler already unwinding from a
                    # client disconnect -- would abandon the drain and lose the
                    # record. Each pass absorbs one more.
                    for _ in range(_DISCARD_DRAIN_ATTEMPTS):
                        if discard_task.done():
                            break
                        try:
                            await asyncio.shield(discard_task)
                        except asyncio.CancelledError:
                            continue
                        except Exception:
                            break
                    if discard_task.done() and not discard_task.cancelled():
                        discard_exc = discard_task.exception()
                        if discard_exc is not None:
                            # Recorded, not swallowed: the trail gets the
                            # undetermined outcome and the log gets the cause. The
                            # catch above stays broad on purpose --
                            # ``provider.shutdown()`` is provider transport and its
                            # failure modes are not enumerable from here, and
                            # letting an arbitrary error out of a
                            # ``CancelledError`` handler would REPLACE the client's
                            # cancellation with an unrelated exception. It narrows
                            # where it matters: ``Exception`` leaves
                            # ``CancelledError``, ``KeyboardInterrupt`` and
                            # ``SystemExit`` free to surface.
                            logger.warning(
                                "rewind: the discard for %s raised while draining a "
                                "cancellation, so whether the native context was "
                                "torn down is undetermined",
                                session_key,
                                exc_info=discard_exc,
                            )
                            _sel_native_destroyed(
                                "discard_cancelled_outcome_unknown", native_cleared="unknown"
                            )
                        elif discard_task.result():
                            _sel_native_destroyed("discard_cancelled")
                    else:
                        logger.warning(
                            "rewind: the discard for %s did not settle within %d "
                            "cancellation(s), so whether the native context was torn "
                            "down is undetermined",
                            session_key,
                            _DISCARD_DRAIN_ATTEMPTS,
                        )
                        _sel_native_destroyed(
                            "discard_cancelled_outcome_unknown", native_cleared="unknown"
                        )
                    raise
                except Exception:
                    logger.warning(
                        "rewind: failed to discard ACP conversation for %s",
                        session_key,
                        exc_info=True,
                    )
                    # The raise can land on either side of this teardown's own
                    # destruction point: ``discard_conversation`` pops the session
                    # and calls ``clear_sid`` before its remaining awaits, so a
                    # failure inside it proves nothing either way. Record the
                    # undetermined outcome rather than nothing -- a silent exit
                    # here is indistinguishable in the trail from a refusal that
                    # touched no state, which is exactly the confusion the audit
                    # exists to remove.
                    _sel_native_destroyed(
                        "discard_failed_outcome_unknown", native_cleared="unknown"
                    )
                    state.push_slots_update()
                    return web.json_response(
                        {
                            "error": "could not prepare edited conversation; retry the edit",
                            "code": "rewind_prepare_failed",
                        },
                        status=503,
                    )
                if request_app and state._slots.get(name) is not slot:
                    if discarded:
                        _sel_native_destroyed("commit_target_moved")
                    return slot_not_found()
                if not discarded:
                    state.push_slots_update()
                    return web.json_response(
                        {
                            "error": "the session is busy with another reply; retry the edit",
                            "code": "rewind_session_busy",
                        },
                        status=409,
                    )
                try:
                    # The sid clear lands in the session map's debounced
                    # writer; a gateway exit before that write would reload
                    # the old sid on restart and resurrect the discarded
                    # conversation. Force the durability point HERE,
                    # endpoint-side, so the shared discard keeps its existing
                    # semantics for its other callers (chat_runner, channel
                    # handlers), which tolerate the debounce.
                    await state.sessions.aflush()
                except asyncio.CancelledError:
                    # ``discarded`` is already True here, so the native context
                    # IS gone -- and ``CancelledError`` derives from
                    # BaseException, so the handler below cannot absorb it. A
                    # client disconnect landing on this await would otherwise
                    # leave the destruction with no record at all, which is the
                    # one outcome this audit exists for. Record, then let the
                    # cancellation propagate untouched.
                    _sel_native_destroyed("sid_flush_cancelled")
                    raise
                except Exception:
                    logger.warning(
                        "rewind: failed to flush the cleared resume sid for %s",
                        session_key,
                        exc_info=True,
                    )
                    # The in-memory discard already happened, so the native
                    # context is gone even though its sid clear is not durable.
                    _sel_native_destroyed("sid_flush_failed")
                    state.push_slots_update()
                    return web.json_response(
                        {
                            "error": "could not prepare edited conversation; retry the edit",
                            "code": "rewind_prepare_failed",
                        },
                        status=503,
                    )
                native_dropped = not swapped

            if request_app and state._slots.get(name) is not slot:
                _sel_native_destroyed(
                    "commit_target_moved", native_cleared=await _restore_native_pointer()
                )
                return slot_not_found()

            removal: asyncio.Task[bool] | None = None

            def _commit_live_state() -> None:
                """Adopt the prepared state on the live slot (synchronous).

                Shared by the normal success path and the cancellation path
                below: once the destructive rewrite has landed on disk, this
                is the only thing that keeps live state matching it. No await
                inside, so it is atomic on the event loop.
                """
                # Carry the rows that landed on the LIVE slot while the
                # boundaries were pending -- see ``pre_await_row_ids``. Appending
                # them AFTER the prospective window is the correct order and not
                # merely a convenient one: ``monotonic_transcript_ts`` only ever
                # moves a row forward, so an arrived row can never be stamped
                # EARLIER than the edited one. It can be stamped IDENTICALLY --
                # on a coarse clock (Windows ticks in ~15.6 ms steps) both
                # appends read the same instant -- and list order is what
                # separates that tie, which is why the merge order matters rather
                # than a re-sort.
                arrived_rows = [row for row in slot.messages if id(row) not in pre_await_row_ids]
                arrived_pending = [
                    row for row in slot._pending if id(row) not in pre_await_pending_ids
                ]
                # The question set is RETIRED IN PLACE rather than replaced with
                # the frozen copy, and the difference is the whole fix. Answering
                # a card mutates the live dict -- ``clear_pending`` pops the id
                # from ``slot._question_pending`` on the slot it resolved from
                # ``state._slots``. Assigning the prospective copy here would
                # swap out the very dict that pop wrote to, so a BLOCKING card
                # answered inside the awaits above came back with its answer
                # channel already gone: a card rendered as awaiting input against
                # a round-trip that has completed. Deleting exactly the ids the
                # edit retired leaves every other in-place write standing, which
                # makes the answer authoritative by construction -- nothing here
                # carries a competing copy of the container, so no later edit to
                # this commit can forget to reconcile it. ``mark_pending`` is the
                # only writer that adds an id, so a card that ARRIVED during the
                # boundary survives too. Announce only the ids actually removed.
                announce_retired = [
                    question_id
                    for question_id in retired_question_ids
                    if slot._question_pending.pop(question_id, None) is not None
                ]
                slot.messages = prospective_slot.messages + arrived_rows
                finish_window_replace(slot)
                retire_cut_cards(slot, slot.messages)
                # Remove only the entries captured in the pre-await snapshot:
                # an entry queued while the boundaries were pending belongs to
                # the NEW timeline and must survive for the teardown drain.
                removed_queue = [e for e in slot._queue if e["id"] in discarded_queue_ids]
                slot._queue[:] = [
                    entry for entry in slot._queue if entry["id"] not in discarded_queue_ids
                ]
                nonlocal removal
                removal = save_removal(state, slot, removed_queue)
                # A discarded webhook message the webhook inbox keeps never runs again from
                # this process, and the drop is written to disk at once (``webhook_inbox``).
                from sys import modules as _loaded

                for _webhook_inbox in (
                    _loaded.get("kiro_crew.dashboard.webhook_inbox"),
                    _loaded.get("kiro_crew.dashboard.webhook_wake_inbox"),
                ):
                    if _webhook_inbox is not None:
                        _webhook_inbox.note_dropped(slot.key, removed_queue)
                from kiro_crew.dashboard import stop_report_hold

                stop_report_hold.drop(state, slot, discarded_queue_ids)
                # A report still queued for the cut suffix is settled as a held one is: a
                # completion, or a recovery that replays one (its debt is keyed by its text).
                settle_drained_subagent_notices(
                    state,
                    slot,
                    [
                        entry["content"]
                        for entry in removed_queue
                        if entry.get("kind") == SUBAGENT_COMPLETION_KIND
                        or entry.get(_REPLAYS_COMPLETION_KEY) is True
                    ],
                )
                # ``_pending`` is edited in place for the same reason the question
                # set is: ``drain()`` does ``slot._pending.clear()``, so a client
                # that drains mid-boundary has already DELIVERED those rows.
                # ``prospective_slot._pending`` was frozen before the awaits and
                # still holds them, so replacing the list would queue delivered
                # rows for re-delivery. A pre-await row therefore survives only
                # if it is still live; the edit's own row and anything that
                # arrived are kept unconditionally. Order is unchanged --
                # pre-await rows, then the edit, then arrivals -- which is the
                # same monotonic argument as the window above.
                delivered_pending_ids = pre_await_pending_ids - {id(row) for row in slot._pending}
                slot._pending[:] = [
                    row
                    for row in prospective_slot._pending + arrived_pending
                    if id(row) not in delivered_pending_ids
                ]
                slot.invalidate_source_links()
                slot._dirty = True
                slot._resumed_count = 0
                # The frozen-prefix boundary the file was just written against.
                # A cap-trim landing after the save read this counter credits
                # rows to the prefix that the line above puts BACK in the live
                # window (the prospective list was frozen pre-trim), leaving the
                # slot claiming one row in two places -- the next default save
                # would then emit it twice. The save wrote
                # ``prefix(pre_await) + snapshot`` and stamped
                # ``_disk_window_len`` to match, so adopting the same boundary is
                # what makes the three agree. The durable position base moves with
                # it, for the same reason and on the same rows -- leaving it
                # advanced would count a row as having left the front while it is
                # back in the window, and the base's rotated part goes back
                # with it. All three are no-ops when nothing trimmed.
                slot._disk_older_count = pre_await_disk_older_count
                slot._disk_older_durable_count = pre_await_disk_older_durable_count
                slot._disk_older_rotated_rows = pre_await_disk_older_rotated_rows
                # ``_disk_window_len`` is deliberately NOT corrected here, and the
                # direction is the whole argument. The save stamps it absolutely, so a
                # trim BEFORE the stamp has its decrement erased and a trim AFTER it
                # does not -- the commit cannot tell the two apart without the count
                # the save actually wrote (which is not ``len(msgs_snapshot)``: a note
                # row authorized elsewhere is filtered out of the write). Guessing
                # risks over-claiming, which makes a later trim credit rows to the
                # frozen prefix that are not in it -- the duplication this transaction
                # exists to prevent. Leaving it possibly SHORT is the safe direction and
                # costs no rows: a short count under-credits the prefix, and the
                # foreign-append merge preserves an on-disk window line the memory
                # window has dropped. Making it exact wants the save to publish its
                # whole witness set as one routing-keyed record; see history.md.
                # ``_frozen_prefix_cache``, the trim's last casualty, needs nothing --
                # the trim sets it to None, which only costs the next save a re-read.
                #
                # Deliberately NOT copied from ``prospective_slot``: the remaining
                # persistence witnesses (``_pending_rewrite``, ``_disk_meta_*``,
                # ``_frozen_prefix_cache``). The save above ran on the LIVE slot
                # and stamped them with the post-rewrite truth
                # (``_pending_rewrite`` cleared, disk meta/mtime cache matching the
                # truncated file); the prospective copies are the PRE-save values.
                # Restoring those would re-arm ``_pending_rewrite`` -- making the
                # next flush repeat the destructive rewrite and discard any
                # cross-process append (workflow/cron) that landed in between --
                # and would move the monotone ``_disk_tail_ts`` floor backwards.
                if slot._pending:
                    slot.event.set()
                else:
                    slot.event.clear()
                if announce_retired and callable(slot._on_question_retired):
                    try:
                        slot._on_question_retired(slot.key, announce_retired)  # type: ignore[operator]
                    except Exception:
                        logger.debug(
                            "rewind: question-retirement announcement failed for slot %s",
                            slot.key,
                            exc_info=True,
                        )
                # Other open clients render queue cards from WebSocket events
                # rather than this slot's optimistic edit.
                for item in discarded_queue:
                    state.broadcast_ws("queue_cancel", {"slot": slot.key, "queue_id": item["id"]})
                # A queued session_send's sender holds a "will run later" receipt
                # and does not read this chat: tell it, as the card's Cancel does.
                # Imported here, not at module level: session_control loads the crew
                # log's storage, which a flag-off gateway boot must not import.
                from kiro_crew.dashboard.session_control import (
                    SEND_DISCARD_QUEUE_CANCEL,
                    notify_send_origin_discarded,
                )

                for item in removed_queue:
                    notify_send_origin_discarded(
                        state,
                        entry_meta=item.get("meta"),
                        target_slot=slot,
                        text=item["content"],
                        cause=SEND_DISCARD_QUEUE_CANCEL,
                    )
                from kiro_crew.dashboard import decision_cards_busy

                decision_cards_busy.reopen_discarded(
                    state, [item.get("meta") for item in removed_queue]
                )
                sel().log_api_access(
                    caller=request_app or "dashboard",
                    operation="chat.rewind",
                    outcome="allowed",
                    source="dashboard",
                    resources=(
                        f"slot={slot.key},at_index={index},"
                        f"orphan_kiro_session={orphan_kiro_session_id or 'none'}"
                    ),
                )

            # The worker thread cannot be interrupted: once the rewrite starts
            # it WILL finish, whether or not this handler is still alive. A
            # client disconnect cancels the handler task, and a bare await
            # here would then abandon a completed destructive rewrite --
            # persisted history rewound, live state stale, edited prompt never
            # dispatched. Shield the save; on cancellation, wait for the
            # worker's real outcome and complete the matching commit (and let
            # the reserved dispatch task run the edited prompt) before
            # propagating the cancellation.
            # ── Dispatch verify + takeover watch ────────────────────────
            # The awaits above (nudge retirement, turn cancellation) free the
            # event loop between this rewind's authorization and its durable
            # write, so a same-key close-and-recreate can fully land in the
            # gap — including a resume whose takeover note fires before this
            # save has any claim or watch to observe it. Its pop IS
            # observable: the slot not being the live occupant of its key at
            # dispatch means the key changed hands, and the truncation has no
            # future — the same recreate-won refusal the commit-boundary
            # recheck delivers, one hop earlier. The watch opens first, so a
            # takeover arriving after this verify moves the count past the
            # basis and the claim is born overtaken; the map recheck inside
            # the save (``expected_slot_name``) covers replacements published
            # while the write waits on the lock. The fence read below sits
            # inside the same scope: nothing suspends between it, the verify
            # and the registration, so the three decide together.
            #
            # A dispatch-verify refusal dispatches nothing and settles
            # ``saved`` directly: it is a refusal of the save, not a save that
            # raised, and it reaches the refusal exit below as one.
            takeover_basis = SlotRegistry.open_takeover_basis(state, name)
            try:
                if slot.is_closing:
                    # The admission arm above is read once, and this handler
                    # suspends several times between it and here. By now a close can
                    # already have finished waiting for the registry below and be on
                    # its way to popping the name, so dispatching would put a worker
                    # thread on its way to the rename with nothing left to order
                    # against it, and whatever adopts the name next inherits the
                    # truncated transcript.
                    #
                    # Reading the fence HERE is what makes the pair decidable:
                    # nothing suspends between this read and the registration two
                    # lines below, so there are exactly two interleavings -- the
                    # fence is up and this write refuses, or the write is registered
                    # and the close waits for it.
                    #
                    # The native context is already gone at this point, which is the
                    # same destroyed-without-a-commit outcome as the refusals below.
                    logger.warning(
                        "rewind: refusing the truncating save for %s; the conversation is closing",
                        slot.key,
                    )
                    _sel_native_destroyed("slot_closing")
                    state.push_slots_update()
                    return web.json_response(
                        {
                            "error": "the conversation is closing; the edit was not saved",
                            "code": "slot_closing",
                        },
                        status=409,
                    )
                if state._slots.get(name) is not slot:
                    saved = False
                else:
                    # Both axes are pinned INTO the write, because the commit boundary is
                    # the only place either can be decided. ``expected_history_key``
                    # catches a RENAMED replacement; a same-name close-and-recreate
                    # resumes the same transcript and keeps that key identical, so it
                    # slips past. ``expected_slot_name`` carries this slot's map key in,
                    # where ``state._slots[name]`` is re-read inside the transcript lock
                    # with no await before the write: a map holding a different slot
                    # object refuses the save, nothing written. The fence read above is
                    # not a substitute -- it answers whether a retraction has STARTED,
                    # while this answers whether one has already completed and republished
                    # the name. A refusal returns ``False`` and reaches the 503 below with
                    # the prepared state never committed.
                    save_task = asyncio.ensure_future(
                        asyncio.to_thread(
                            _save_slot_to_history,
                            state,
                            slot,
                            msgs_snapshot,
                            expected_history_key=expected_history_key,
                            expected_disk_older_count=pre_await_disk_older_count,
                            expected_rotation_generation=rotation_basis,
                            expected_live_tail=live_tail,
                            expected_slot_name=name,
                            takeover_basis=takeover_basis,
                            # Memory keeps the old window until the commit below:
                            # a save re-copying it meanwhile must refuse instead.
                            after_commit_under_lock=lambda: publish_window_replace(slot),
                        )
                    )
                    # This is the one truncating write that does not go through
                    # ``save_slot_off_loop``, so it registers itself. Without this the
                    # close's wait sees an empty registry and pops the name while the
                    # rewrite is in flight. The task is shielded below and nothing else
                    # holds it, so it resolves when the worker thread returns.
                    register_guarded_history_write(slot, save_task)
                    try:
                        saved = await asyncio.shield(save_task)
                    except asyncio.CancelledError:
                        # Bounded re-shield rather than a bare ``await save_task``. This
                        # await is itself a cancellation point, and ``CancelledError`` is
                        # a BaseException that no ``except Exception`` absorbs, so one
                        # further cancel -- a gateway shutdown reaching a handler already
                        # unwinding from a client disconnect -- would cancel the task
                        # while its worker thread runs on to the rename. That matters
                        # twice over: the rewrite's outcome would be lost, AND the done
                        # callback would drop the task from
                        # ``slot._guarded_history_writes``, so a close would drain an
                        # empty registry and retract the name with the thread still
                        # writing. Shielding each attempt keeps the task alive across
                        # those cancellations and the outcome is read off the settled
                        # task rather than awaited, so it cannot be lost to a cancel
                        # landing between the two. A task that never settles stays
                        # pending and stays registered, which is what the close needs.
                        landed = False
                        for _ in range(_SAVE_DRAIN_ATTEMPTS):
                            if save_task.done():
                                break
                            try:
                                await asyncio.shield(save_task)
                            except asyncio.CancelledError:
                                continue
                            except Exception:
                                break
                        if save_task.done() and not save_task.cancelled():
                            save_exc = save_task.exception()
                            landed = save_exc is None and bool(save_task.result())
                        elif not save_task.done():
                            logger.warning(
                                "rewind: the history rewrite for %s did not settle within "
                                "%d cancellation(s); leaving the live slot untouched",
                                slot.key,
                                _SAVE_DRAIN_ATTEMPTS,
                            )
                            # The worker runs on under the watch this handler
                            # opened, and the ``finally`` below is about to close
                            # it: hand the watch to the task's settlement instead,
                            # as ``save_slot_off_loop`` does for its own callers,
                            # so a takeover landing before the worker registers
                            # its claim is still observed rather than orphaning
                            # the truncation over the takeover's transcript.
                            _transfer_basis_to_worker(state, takeover_basis, save_task)
                        if (
                            landed
                            and slot_history_key(slot) == expected_history_key
                            and (not request_app or state._slots.get(name) is slot)
                        ):
                            _commit_live_state()
                            dispatch_commit = True
                            logger.info(
                                "rewind: request cancelled after the rewrite landed for %s; "
                                "committed live state and dispatching the edited prompt",
                                slot.key,
                            )
                        else:
                            # The native context is already gone and nothing was
                            # committed against it: either the rewrite did not land, or
                            # it landed on a slot that moved. This is the same
                            # destroyed-without-a-commit outcome as the 503 paths below,
                            # and it is the one exit where the client is not even told --
                            # the cancellation propagates instead of a response, so the
                            # SEL record is the ONLY place it can be attributed from.
                            _sel_native_destroyed("request_cancelled")
                        raise
                    except Exception:
                        logger.warning("rewind: failed to persist truncated history", exc_info=True)
                        # The save raised before it committed: the original
                        # conversation is still the transcript's.
                        _sel_native_destroyed(
                            "history_save_exception", native_cleared=await _restore_native_pointer()
                        )
                        state.push_slots_update()
                        return web.json_response(
                            {
                                "error": "could not save edited conversation; retry the edit",
                                "code": "rewind_save_failed",
                            },
                            status=503,
                        )
            finally:
                SlotRegistry.close_takeover_basis(state, takeover_basis)
            if request_app and state._slots.get(name) is not slot:
                restored = await _restore_native_pointer() if not saved else "1"
                _sel_native_destroyed("commit_target_moved", native_cleared=restored)
                return slot_not_found()
            if not saved:
                # The save's own guards refused the write (the session was
                # permanently deleted, the slot was rebound to another
                # transcript, or a same-name replacement took over the key).
                # Nothing was persisted, so reporting success here would
                # dispatch a turn from state that exists only in memory.
                logger.warning(
                    "rewind: history save refused for %s (concurrent delete, rebind, or recreate)",
                    slot.key,
                )
                # Nothing was written, so the original conversation is still the
                # transcript's: point the next turn back at it.
                _sel_native_destroyed(
                    "history_save_refused", native_cleared=await _restore_native_pointer()
                )
                state.push_slots_update()
                answer = await refused_save_answer(
                    state.conversation_log,
                    slot,
                    expected_history_key,
                    "rewind_slot_rebound",
                    rotation_basis,
                    live_tail,
                )
                if answer is not None:
                    # The tab was rebound, or a rotation won the race with this rewind.
                    return answer
                return web.json_response(
                    {
                        "error": "could not save edited conversation; retry the edit",
                        "code": "rewind_save_failed",
                    },
                    status=503,
                )

            # Both irreversible boundaries succeeded. Before adopting the
            # prepared state, confirm the slot still routes to the transcript
            # this rewind was authorized against: a concurrent rebinding (a
            # cron injection re-linking the slot mid-persistence) hydrates the
            # slot with ANOTHER conversation's state, and a late commit here
            # would silently replace it. The prospective copy froze the old
            # routing, so the save-side ``expected_history_key`` guard cannot
            # see the live slot move -- this loop-side check is the one that
            # can. No await between this check and the mutations below.
            if slot_history_key(slot) != expected_history_key:
                logger.warning(
                    "rewind: slot %s was rebound to another transcript during "
                    "persistence; refusing the commit",
                    slot.key,
                )
                _sel_native_destroyed("commit_target_moved")
                state.push_slots_update()
                return web.json_response(
                    {
                        "error": "the conversation changed while saving; retry the edit",
                        "code": "rewind_slot_rebound",
                    },
                    status=503,
                )

            # The prepared state is now the live slot state. Keep the queue
            # cancellation and source-link invalidation with this commit
            # rather than leaking them during either await above.
            _commit_live_state()
            # BEFORE the await below: a cancellation landing during the
            # best-effort cleanup would otherwise abort the reserved dispatch
            # after the commit already happened, stranding a persisted edited
            # prompt that never runs.
            dispatch_commit = True

            # Read by the replacement turn's cold start, which the reserved
            # dispatch only begins once ``dispatch_ready`` is set below.
            # Best-effort: a fork that is never armed falls back to the replay.
            if orphan_kiro_session_id and native_fork_point and not swapped:
                try:
                    state.sessions._session_map.set_native_fork(
                        session_key, orphan_kiro_session_id, native_fork_point
                    )
                except Exception:
                    logger.debug("rewind: failed to arm the native fork", exc_info=True)

            # Best-effort cleanup of the orphaned kiro-cli session JSONL so it
            # does not show up in ``kiro-cli chat -l`` or the resume picker.
            # After the commit (and skipped on the cancellation path): purely
            # cosmetic, kiro-cli's own GC reclaims the file eventually.
            if orphan_kiro_session_id:
                await _delete_orphan_kiro_session(orphan_kiro_session_id)
                if request_app and state._slots.get(name) is not slot:
                    return slot_not_found()
        finally:
            # Wake the reserved dispatch task on every exit: it runs the
            # replacement turn on commit and the queue handoff on abort.
            dispatch_ready.set()

    state.push_slots_update()
    unsaved = await unsaved_removal_warning(state, slot, removal)
    # The discarded webhook messages the chat's wake inbox keeps are dropped on disk before
    # the answer (``channel_servers.webhook_wake_inbox``); one that is not says so.
    from sys import modules as _loaded

    _wake_webhooks = _loaded.get("kiro_crew.dashboard.webhook_wake_inbox")
    if _wake_webhooks is not None and not await _wake_webhooks.drops_written(slot.key):
        warning = "the waiting webhook messages could not be cleared: they may run after a restart"
        if unsaved.get("warning"):
            warning = f"{warning}. {unsaved['warning']}"
        unsaved = {"warning": warning, "code": "webhook_messages_not_cleared"}
    return web.json_response({"ok": True, "at_message_index": index + disk_older, **unsaved})
