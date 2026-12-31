"""Regenerate, variant switch, and edit-resend endpoints."""

from __future__ import annotations

import asyncio
import copy
import logging

from aiohttp import web

from kiro_crew.context_assembly.replay import _opens_wake_turn
from kiro_crew.dashboard.body_numbers import body_int
from kiro_crew.dashboard.chat_delivery import (
    COMMANDS_OFF_META_KEY,
    EXPANSIONS_OFF_META_KEY,
    TURN_ACTOR_META_KEY,
    is_retracted_steer_row,
    queued_text_for_display,
)
from kiro_crew.dashboard.chat_persistence import save_slot_off_loop
from kiro_crew.dashboard.chat_runner import (
    RegenerateTarget,
    _run_chat,
    _start_next_queued_turn,
    is_agent_started_row,
    release_regenerate_on_done,
)
from kiro_crew.dashboard.chat_utils import (
    CARRIED_USER_SEGMENT_META_KEY,
    GATEWAY_PROMPT_INJECT_KINDS,
    TEXT_INJECTED_META_KEY,
    adopt_variant_text,
    effective_session_key,
    reject_if_slot_under_construction,
    slot_history_key,
    variant_from_row,
)
from kiro_crew.dashboard.chat_utils_injected_rows import card_answer_rewrite_refusal
from kiro_crew.dashboard.crew_api_app_turn import app_row_replay_refusal
from kiro_crew.dashboard.deferred_approvals import retire_cut_cards
from kiro_crew.dashboard.deny_override import is_teammate_session
from kiro_crew.dashboard.engine_subagent_record import RECORD_META_KEY
from kiro_crew.dashboard.handlers import source_providers
from kiro_crew.dashboard.hidden_reply import (
    is_hidden_reply_at,
    reply_turn_stats,
    turn_stats_row,
)
from kiro_crew.dashboard.kiro_readiness import (
    refuse_rerun_after_signed_out_turn,
    reject_if_kiro_unverified,
    rerun_signs_in_via_kiro_cli,
    turn_gate_target,
)
from kiro_crew.dashboard.outside_text import row_is_outside
from kiro_crew.dashboard.relay_archive import relay_archive_refusal
from kiro_crew.dashboard.responsive_chat import withdraw_put_backs
from kiro_crew.dashboard.slot_buffers import flush_restored_hold
from kiro_crew.dashboard.slot_ownership import (
    checkpoint_slot_replaced,
    deny_app_slot_session_access,
    slot_not_found,
)
from kiro_crew.dashboard.state import (
    TURN_OPENING_INJECT_KINDS,
    DashboardState,
    _ChatSlot,
    row_mid,
)
from kiro_crew.dashboard.system_notices import is_system_notice
from kiro_crew.dashboard.wire_rows import WireRows
from kiro_crew.history_schema import (
    CHANNEL_ORIGIN_META_KEY,
    HUMAN_TURN_META_KEY,
    PERSON_AUTHORITY_WITHHELD_META_KEY,
)
from kiro_crew.kas_workflows import chat as kas_chat
from kiro_crew.messaging.alternation_echo import is_stored_echo_row
from kiro_crew.security import redact_credentials, redact_exfiltration_urls
from kiro_crew.sel import sel
from kiro_crew.shared_crew import turn_sender
from kiro_crew.shared_crew.teammate_access import teammate_passes_owner_gate
from kiro_crew.shared_crew.turn_sender import sender_of

logger = logging.getLogger(__name__)

_MAX_VARIANTS = 20


def _cap_keeping_shown(
    variants: list[dict], shown: str, shown_idx: object, pressed_idx: int | None = None
) -> list[dict]:
    """The newest ``_MAX_VARIANTS`` versions, keeping the one on screen.

    The version on screen when Regenerate is pressed is the reply being
    replaced. A user who switched back to an old version and regenerated it
    must still find it among the versions afterwards, so the cap drops the
    oldest OTHER versions. *shown_idx* is the row's ``variant_idx``; when it
    does not point at the shown text, the newest entry holding it is kept.
    *pressed_idx* is the version the pressing page showed, kept as well: another
    tab can have switched the row since that page drew it.
    """
    if isinstance(shown_idx, int) and 0 <= shown_idx < len(variants):
        keep = shown_idx if variants[shown_idx].get("content") == shown else None
    else:
        keep = None
    if keep is None:
        keep = next(
            (i for i in range(len(variants) - 1, -1, -1) if variants[i].get("content") == shown),
            None,
        )
    excess = len(variants) - _MAX_VARIANTS
    kept: list[dict] = []
    for i, entry in enumerate(variants):
        if excess > 0 and i not in (keep, pressed_idx):
            excess -= 1
            continue
        kept.append(entry)
    return kept


# Longest replacement prompt edit-resend accepts, in characters. Named here
# rather than inlined so the endpoint's cap is greppable; the value matches the
# sibling boundaries (``chat_rewind``'s ``content`` and ``chat_fork``'s
# ``prompt``), which is the point -- one edit of the same message must not be
# accepted by one endpoint and refused by another.
_MAX_EDIT_CONTENT_CHARS = 32_768

# How many times the edit-resend cancellation path re-shields the in-flight
# history rewrite before giving up on learning its outcome. Each retry absorbs
# ONE further cancellation (a gateway shutdown landing on a handler already
# unwinding from a client disconnect), so this bounds a cancel storm rather than
# a duration -- the worker thread itself cannot be interrupted and always
# finishes. Giving up leaves the live slot untouched, which is the safe half of
# the desync: a stale-but-complete window rather than a committed edit nothing
# persisted.
_SAVE_DRAIN_ATTEMPTS = 8


def _crew_paused(slot: "_ChatSlot") -> bool:
    """Whether a conductor mode "Pause all" holds *slot*: its history is not rewritten.

    Asked before anything is truncated, so a refused edit leaves the chat as it
    was instead of a rewritten history with no turn behind it.
    """
    from kiro_crew import crew_pause

    return crew_pause.holds_slot(slot)


def _crew_paused_response(slot: "_ChatSlot") -> web.Response:
    from kiro_crew import bot_pause

    text = bot_pause.paused_text(slot, "turn")
    return web.json_response({"error": text, "code": "crew_paused"}, status=409)


def _destructive_history_busy(slot: "_ChatSlot") -> web.Response | None:
    """Refuse history mutation while a turn, admission reservation, or teardown owns
    the slot.

    The teardown arm is what keeps a truncating save from being ADMITTED into a
    close that is already running. A close fences the slot synchronously before
    its first await and then waits for a guarded history write to leave its commit
    window; without this arm a regenerate arriving during that wait would dispatch
    a fresh truncating write which the close has already stopped waiting for, and
    it could commit onto the transcript after the replacement has adopted the key.
    ``cancel_close`` releases the fence on every path that leaves the slot live, so
    an aborted close re-admits the mutation instead of wedging the tab.
    """
    if slot.turn_running:
        return web.json_response({"error": "slot is running", "code": "slot_running"}, status=409)
    if slot.running:
        return web.json_response({"error": "slot is busy", "code": "slot_busy"}, status=409)
    if slot.is_closing:
        return web.json_response({"error": "slot is closing", "code": "slot_closing"}, status=409)
    return None


#: Row meta key: a person, not an app, sent the request this row holds, though the
#: row is marked as context (``TEXT_INJECTED_META_KEY``). ``POST /v1/chat/completions``
#: writes both on a request that carried earlier messages, whose first run had the
#: person's authority over session directives, so a regenerate of it has it too. It
#: does not say the person wrote the words, which is ``HUMAN_TURN_META_KEY``'s claim.
#: A send cannot supply it (``RESERVED_ROW_META_KEYS``).
PERSON_REQUEST_META_KEY = "personRequest"


#: The turn-opening kinds whose row is the gateway's own fixed text (a workflow
#: follow-up, a heartbeat prompt, the sub-agent synthesis kick-off), so re-running
#: it repeats the turn's first run. Regenerate refuses the other openers: their row
#: does not keep the delivery context the turn first ran with. A health notice is
#: one of them: it states a fact true when it was sent (the gateway checks that at
#: dispatch), and a rerun would dispatch the stored text with no such check. A
#: terminal run's row is another: what the command printed is not in it. So is the
#: answer to an approval card: the approval was for one call, which may have run. And
#: a change card's outcome: the results it answered were told once, and are not in it
#: (a restart card's note was for the moment the restart ended).
_RERUN_INJECT_KINDS = frozenset({*GATEWAY_PROMPT_INJECT_KINDS.values(), "synthesis"}) - {
    "subagent_health",
    "terminal_run",
    "card_result",
    "approval_answered",
}


def _no_assistant_message() -> web.Response:
    return web.json_response(
        {"error": "no assistant message to regenerate", "code": "no_assistant_message"},
        status=400,
    )


def _turn_opening_inject_kind(row: dict) -> str | None:
    """The ``injectKind`` of an ``inject`` row that opened a turn of its own
    (``TURN_OPENING_INJECT_KINDS``: a cron notification, an app message, an
    automation notice, the sub-agent synthesis, a workflow follow-up, a heartbeat
    prompt), else ``None``.

    Regenerate treats such a row as the request its reply answers, as at a user
    row. Mirrored in ``turnActions.ts`` by ``injectOpensTurn`` (``RecoveryCard.tsx``)
    and ``RERUN_INJECT_KINDS``.
    """
    meta = row.get("meta")
    if row.get("role") != "inject" or not isinstance(meta, dict):
        return None
    kind = meta.get("injectKind")
    return kind if isinstance(kind, str) and kind in TURN_OPENING_INJECT_KINDS else None


def opens_turn_without_person(row: object) -> bool:
    """Whether *row* opened a turn without the person: a wake, a report or a turn ``inject``."""
    return isinstance(row, dict) and (
        _opens_wake_turn(row) or _turn_opening_inject_kind(row) is not None
    )


async def api_chat_slot_regenerate(request: web.Request) -> web.Response:
    """POST /api/chat/slots/{slot}/regenerate — regenerate the last assistant reply.

    The previous reply is replaced only when the new turn produced one; see
    ``chat_turn.regenerate_swap``.
    """
    state: DashboardState = request.app["state"]
    name = request.match_info["slot"]
    # The readiness latch is honored before the turn is dispatched, as for the
    # other history actions, when that turn signs in via kiro-cli.
    if await rerun_signs_in_via_kiro_cli(state.sessions, state._slots.get(name)):
        # The session the rerun's turn will run on names its harness; the slot
        # is looked up again after the await, so this read only feeds the gate.
        harness_turn, turn_session = turn_gate_target(state, name)
        # The previous reply stays until a replacement succeeds, so this rerun cuts
        # no history: a missing engine is installed by its spawn, not refused here.
        blocked = await reject_if_kiro_unverified(
            request,
            harness_turn=harness_turn,
            session_key=turn_session,
            rewrites_history=False,
        )
        if blocked is not None:
            return blocked
    # Read the optional pressed row's id and version before the slot is looked up
    # (the gate above only looks at the slot's session). A slow body then cannot let
    # a same-name replacement be selected before the request is known.
    pressed_mid, pressed_idx = "", None
    if request.can_read_body:
        try:
            payload = await request.json()
        except Exception:
            return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)
        if not isinstance(payload, dict):
            return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)
        candidate = payload.get("mid")
        if isinstance(candidate, str):
            pressed_mid = candidate
        version = payload.get("variant_idx")
        if isinstance(version, int) and not isinstance(version, bool):
            pressed_idx = version
    slot = state._slots.get(name)
    # The app claim, recorded on the audit row below. Ownership itself is decided
    # before this handler runs, by the per-slot checkpoint (slot_ownership.py),
    # on the slot that was live then. The awaits above can outlast a
    # close and a same-name create, so the slot looked up now must be that one.
    request_app = request.get("app", "")
    if not slot or checkpoint_slot_replaced(request, slot):
        return slot_not_found()
    under_construction = reject_if_slot_under_construction(state, slot)
    if under_construction is not None:
        return under_construction

    # A relay archive is read-only: regenerate would truncate its history and
    # re-run the turn on this machine.
    refusal = relay_archive_refusal(slot)
    if refusal is not None:
        return refusal

    # The stored conductor mode pause is read (off the loop) before the pause
    # check under the lock, so a paused crew's history is not rewritten
    # right after a restart.
    from kiro_crew import crew_pause as _crew_pause

    await _crew_pause.ensure_loaded()
    async with slot._lock:
        if request_app and state._slots.get(name) is not slot:
            return slot_not_found()
        busy = _destructive_history_busy(slot)
        if busy is not None:
            return busy
        if _crew_paused(slot):
            return _crew_paused_response(slot)

        msgs = slot.messages
        # Rows as the dashboard receives them, projected only where the scan reads.
        wire = WireRows(msgs)
        ai_idx = -1
        echo_idx = -1
        # The newest reply the dashboard draws as nothing. With no drawn reply in
        # the turn it stands in for the target until the refusals below have run,
        # so each answers exactly as it did before this skip existed.
        hidden_idx = -1
        for i in range(len(msgs) - 1, -1, -1):
            role = msgs[i].get("role")
            # A taken-back steer keeps its row, text cleared, inside the turn it
            # was sent into. The turn never read it, so it is not a user turn.
            if is_retracted_steer_row(msgs[i]):
                continue
            # Never cross a real user turn: the replace step removes everything
            # after the target reply's user row, so a reply found PAST a newer
            # user row (e.g. a /compact row awaiting only its notice) would take
            # that newer turn with it. A turn-opening inject row opens a turn too.
            if role == "user" or _turn_opening_inject_kind(msgs[i]):
                break
            if role != "assistant":
                continue
            # A system notice (compaction / session reload) is a status row,
            # not the reply being regenerated: capturing it as the variant
            # would silently drop the real reply from variant history. The
            # frontend's Regenerate scan runs the same skip.
            if is_system_notice("assistant", msgs[i].get("meta")):
                continue
            # A stored alternation placeholder is the target only when its turn has
            # no other reply, so that turn re-runs (the dashboard offers no press there).
            # Checked before the hidden skip: the wire sends it as the say-nothing reply.
            if is_stored_echo_row(msgs[i]):
                echo_idx = i if echo_idx < 0 else echo_idx
                continue
            # A row the dashboard draws as nothing (``isHiddenReplyAt``: an
            # invisible-only reply, or a [STEERING …] note in a policy-block turn)
            # does not carry the Regenerate button; the row above it does. Taking
            # it as the target would keep it as the variant and drop the reply on
            # screen.
            if is_hidden_reply_at(wire, i):
                if hidden_idx < 0:
                    hidden_idx = i
                continue
            ai_idx = i
            break
        if ai_idx < 0:
            ai_idx = echo_idx
        anchor = ai_idx if ai_idx >= 0 else hidden_idx
        if anchor < 0:
            return _no_assistant_message()
        u_idx = -1
        for i in range(anchor - 1, -1, -1):
            if (
                msgs[i].get("role") == "user" and not is_retracted_steer_row(msgs[i])
            ) or _turn_opening_inject_kind(msgs[i]):
                u_idx = i
                break
        if u_idx < 0:
            return web.json_response(
                {"error": "no preceding user message", "code": "no_user_message"}, status=400
            )

        # A reply to an automated message (a cron notification, an app message, an
        # automation notice) would re-run without the delivery context its turn
        # first ran with, so nothing re-runs and nothing is removed. A wake or a
        # sub-agent result after the request opened a turn of its own, so re-running
        # the request would retire that row and every reply after it.
        opener_kind = _turn_opening_inject_kind(msgs[u_idx])
        if (opener_kind and opener_kind not in _RERUN_INJECT_KINDS) or any(
            _opens_wake_turn(m) for m in msgs[u_idx + 1 :]
        ):
            return web.json_response(
                {
                    "error": "a reply to an automated message cannot be regenerated",
                    "code": "automated_turn_reply",
                },
                status=400,
            )

        # The second attempt of a ``json_schema`` turn only asks for a call of a tool the
        # re-run is not given. Deferred: that module's imports read this one.
        from kiro_crew.dashboard import crew_api_structured_output as structured

        _row_injected = (msgs[u_idx].get("meta") or {}).get(TEXT_INJECTED_META_KEY) is True
        if _row_injected and msgs[u_idx].get("content") == structured.NUDGE:
            return web.json_response(
                {
                    "error": "a reply to an automated message cannot be regenerated",
                    "code": "automated_turn_reply",
                },
                status=400,
            )

        # A reply the agent started answers no prompt, so re-running the prompt
        # before it would retire that reply, and any reply between them, for a
        # variant of only the newest one.
        if any(is_agent_started_row(m) for m in msgs[u_idx + 1 :]):
            return web.json_response(
                {
                    "error": "a reply the agent started cannot be regenerated",
                    "code": "agent_started_reply",
                },
                status=400,
            )

        refusal = app_row_replay_refusal(slot, msgs[u_idx])
        if refusal is not None:
            return refusal

        user_msg = msgs[u_idx].get("content", "")
        if _row_injected and isinstance(user_msg, str):
            user_msg = structured.without_instruction(user_msg)
        if not user_msg:
            return web.json_response(
                {"error": "empty user message", "code": "empty_user_message"}, status=400
            )
        # The rewind route's Kiro Workflows guard, on this sibling door: the re-run
        # retires every row after the request, and the request can start a second
        # run, so a live run launched from it on is refused. After the refusals
        # that hold on every press, so stopping the run is the last thing asked.
        kas_refusal = kas_chat.rewind_refusal(slot.key, msgs[u_idx].get("ts"))
        if kas_refusal is not None:
            return web.json_response(
                {
                    "error": kas_refusal["error"],
                    "code": kas_chat.REWIND_REFUSED_CODE,
                    "runs": kas_refusal["runs"],
                },
                status=409,
            )
        if ai_idx < 0:
            # The turn holds replies, but none the dashboard shows.
            return _no_assistant_message()
        # A paged dashboard can put its button on a different row from the one
        # this full window finds. Refuse before arming or changing anything.
        if pressed_mid and row_mid(msgs[ai_idx]) != pressed_mid:
            return web.json_response(
                {
                    "error": (
                        "The chat and this page disagree about which reply is the newest. "
                        "Check for a new reply or load earlier messages, then press "
                        "Regenerate again."
                    ),
                    "code": "reply_moved",
                },
                status=409,
            )

        ai_msg = msgs[ai_idx]
        _rv = ai_msg.get("variants")
        variants: list[dict] = list(_rv) if isinstance(_rv, list) else []  # type: ignore[arg-type]
        # The kept version carries the stats the page showed under it: its own, or
        # those of the hidden steering note after it, which the swap removes. That
        # note's engine sub-agent record goes with its stats.
        stats_idx = turn_stats_row(wire, ai_idx)
        shown_meta = msgs[stats_idx].get("meta") if stats_idx is not None else None
        current_entry = variant_from_row(
            ai_msg,
            shown_turn_stats=reply_turn_stats(wire, ai_idx),
            shown_subagents=(
                shown_meta.get(RECORD_META_KEY) if isinstance(shown_meta, dict) else None
            ),
        )
        # The placeholder is not a reply, so it is not kept as a variant.
        if not is_stored_echo_row(ai_msg) and not any(
            v.get("content") == current_entry["content"] for v in variants
        ):
            variants.append(current_entry)
        # Stats the page drew from a later row (the hidden note a re-run blocked
        # again stamps) belong to the newest run, and the swap retires that row.
        # So a newest version with no stats of its own takes them, and that
        # row's sub-agent record with them, whichever version is shown. A
        # version that has its own stats is another run's: it takes neither,
        # so its stats and record never come from two runs. A copy: the stored
        # row is untouched until the pinned rewrite.
        if variants and stats_idx is not None and stats_idx != ai_idx:
            newest = variants[-1]
            stats = current_entry.get("turn_stats")
            if (
                isinstance(newest, dict)
                and not isinstance(newest.get("turn_stats"), dict)
                and isinstance(stats, dict)
            ):
                filled = dict(newest)
                filled["turn_stats"] = stats
                record = shown_meta.get(RECORD_META_KEY) if isinstance(shown_meta, dict) else None
                if not isinstance(newest.get(RECORD_META_KEY), dict) and isinstance(record, dict):
                    filled[RECORD_META_KEY] = record
                variants[-1] = filled
        if len(variants) > _MAX_VARIANTS:
            variants = _cap_keeping_shown(
                variants, current_entry["content"], ai_msg.get("variant_idx"), pressed_idx
            )

        # Nothing is deleted or written here. The previous reply stays in the
        # window and on disk while the new turn runs; the turn's end replaces it
        # only if the turn produced a reply the page draws
        # (``regenerate_swap.settle_regenerate``).
        # A turn that ends empty -- refused, cancelled before output, failed --
        # leaves it where it is.
        slot._pending_variants = variants
        replacing = list(slot.messages[u_idx + 1 :])
        # Pin the replace write to the transcript and slot object authorized
        # here. A same-name close-and-recreate or a rebind during the turn then
        # refuses it, so it cannot rewrite the replacement's transcript.
        expected_history_key = slot_history_key(slot)

        sel().log_api_access(
            caller=request_app or "dashboard",
            operation="chat.regenerate",
            outcome="allowed",
            source="dashboard",
            resources=slot.key,
        )

        hint = (
            "The user regenerated the previous response. Produce a fresh answer — "
            "vary phrasing, structure, or angle. Do not say you already answered or "
            "reference the prior reply."
        )
        # The regenerated turn's owner mark is THIS request's (see ``api_chat``); and the
        # row being regenerated may be a Dashboard card's, so its re-run stays a card turn
        # with the same limits as the first run (no auto-approval, no person's authority
        # over session directives).
        from kiro_crew.dashboard.card_send import CARD_ORIGIN_META_KEY

        _card_row = (msgs[u_idx].get("meta") or {}).get(CARD_ORIGIN_META_KEY) is True
        _regen_kwargs: dict = {}
        if _card_row:
            _regen_kwargs["_card_origin"] = True
        # A gateway prompt or the synthesis kick-off is the gateway's text: it re-runs
        # as the synthetic payload it first ran as, never as words the person typed,
        # and as injected context, so a picture it names stays a path.
        _gateway_prompt = opener_kind is not None
        # A gateway prompt a restart handed back drained as a user row, which keeps the
        # mark, so it re-runs as the gateway's text, the way its first run did. A card's
        # row is a page's text whatever else its meta holds.
        _text_injected = (
            _gateway_prompt
            or _card_row
            or (msgs[u_idx].get("meta") or {}).get(TEXT_INJECTED_META_KEY) is True
        )
        # The person can send that kept card again with its words unchanged: the row
        # keeps the mark and its first run was theirs, so the regenerate is theirs too.
        # The same holds for an API request they sent with earlier messages.
        _person_sent = any(
            (msgs[u_idx].get("meta") or {}).get(key) is True
            for key in (HUMAN_TURN_META_KEY, PERSON_REQUEST_META_KEY)
        )
        # A row that names an agent, a cron or an app as its actor reruns without the
        # person's authority over session directives unless it carries the person's
        # turn mark (an edit of that queued card, an app relaying what they typed):
        # pressing Regenerate does not lend it theirs. Only a row that names its actor
        # is told apart here.
        _request_meta = msgs[u_idx].get("meta") or {}
        _sent_by_another_actor = (
            _request_meta.get(TURN_ACTOR_META_KEY, "") not in ("", "user")
            and _request_meta.get(HUMAN_TURN_META_KEY) is not True
        )
        # The row's first run recorded that it had no such authority, whatever its
        # other marks say (``turn_entry._record_withheld_person_authority``). A row
        # written before that record existed is told apart by its marks alone.
        _first_run_withheld = _request_meta.get(PERSON_AUTHORITY_WITHHELD_META_KEY) is True
        # A row whose text came through a messaging channel re-runs as that channel's
        # turn, so every check that reads channel origin holds on the Regenerate too.
        if _request_meta.get(CHANNEL_ORIGIN_META_KEY) is True:
            _regen_kwargs["_directive_channel_origin"] = True
        # A row whose first run had commands or mentions off reruns the same way: the
        # mark is what a session reopened from History still holds (a local grant's).
        for _off, _kwarg in (
            (COMMANDS_OFF_META_KEY, "_commands_off"),
            (EXPANSIONS_OFF_META_KEY, "_expansions_off"),
        ):
            if (msgs[u_idx].get("meta") or {}).get(_off) is True:
                _regen_kwargs[_kwarg] = True
        _persons_row = (
            not _card_row
            and not _sent_by_another_actor
            and not _first_run_withheld
            and (not _text_injected or _person_sent)
        )
        # Whoever wrote the row, a Regenerate another person pressed takes no chat mode.
        # The owner's takes it, unless the row is still not theirs: an app's text, or a
        # queued card a restart handed back.
        _owner_sent = source_providers.is_host_owner_dashboard_request(request)
        # In a session a teammate's Regenerate is the owner's (``is_teammate_session``).
        _rights_sent = _owner_sent or (
            teammate_passes_owner_gate(request) and is_teammate_session(slot)
        )
        # Whoever's words the row's turn ran, its rerun runs again; a row whose
        # teammates this process cannot name (a restart) takes no chat mode.
        _reached = turn_sender.of_row(slot, msgs[u_idx])
        if (
            not _rights_sent
            or _reached is None
            or (not _persons_row and row_is_outside(msgs[u_idx]))
        ):
            _regen_kwargs["_outside_text"] = True
        if _reached is None:
            # Nor the owner's turn rights: whose words these are is not known here.
            _owner_sent = False
        # An API request's row keeps its last user message, the only part read for
        # skills: the plain text re-run here does not say where it starts.
        _carried = _request_meta.get(CARRIED_USER_SEGMENT_META_KEY)
        if _text_injected and isinstance(_carried, str):
            _regen_kwargs["_carried_user_segment"] = _carried
        # A hold a restart restored into this idle slot is owed to this turn.
        # Regenerate writes no row of its own, so the notes land after the reply it
        # replaces, above the new one, and stay when the swap retires that reply:
        # ``replacing`` was captured above, before these rows existed.
        request_row = msgs[u_idx]
        # The new turn asks for its own approvals, before the swap retires those rows.
        retire_cut_cards(slot, slot.messages[: u_idx + 1])
        flush_restored_hold(slot, logger=logger)
        task = asyncio.create_task(
            _run_chat(
                state,
                slot,
                user_msg,
                regenerate_hint=hint,
                _synthetic_payload=_gateway_prompt,
                _text_injected=_text_injected,
                _directive_user_origin=not bool(request_app) and _persons_row,
                # A regenerated row is not new typed text (it may be an API
                # request's flattened prompt), so it never starts an MCP sign-in.
                _message_is_typed=False,
                _directive_owner_origin=_owner_sent,
                # Their rights only with the presser's: a caller with no turn rights
                # reruns the row's words as senders the turn rests on, as a Continue
                # does (``continue_turn``).
                _directive_teammate_origin=(
                    (
                        turn_sender.UNNAMED
                        if _reached is None
                        else turn_sender.merge(sender_of(request), _reached)
                    )
                    if _rights_sent
                    else ()
                ),
                _directive_rests_on=(
                    () if _rights_sent else turn_sender.UNNAMED if _reached is None else _reached
                ),
                # See ``api_chat``: an observed app must be NAMED, because the
                # actor resolver's fallback is ``user``. ``""`` is the parameter's
                # own default and reads as "not named".
                _turn_actor="app" if request.get("app", "") else "",
                # The request row itself, not the turn's newest-row guess: the
                # previous reply now stays in the window, so a later steer,
                # inject or subagent row can sit after the request, and a cold
                # start would replay the request as an unanswered turn.
                _current_message=request_row,
                **_regen_kwargs,
            )
        )
        slot.task = task
        # Armed AFTER ``slot.task``: that assignment moved ``_turn_generation`` to
        # this turn's own value, and only a turn of that generation may settle it.
        slot._regenerate_target = RegenerateTarget(
            generation=slot._turn_generation,
            rows=replacing,
            history_key=expected_history_key,
            slot_name=name,
        )
        state._background_tasks.add(task)
        task.add_done_callback(state._background_tasks.discard)

        # The turn's end settles the target; one that exited without reaching
        # it leaves the previous reply as it was, unless it handed the target
        # to a recovery replay of its own message.
        task.add_done_callback(release_regenerate_on_done(slot, slot._regenerate_target))
    state.push_slots_update()
    return web.json_response({"ok": True})


async def api_chat_slot_switch_variant(request: web.Request) -> web.Response:
    """POST /api/chat/slots/{slot}/switch-variant — switch which regenerated variant is active."""

    state: DashboardState = request.app["state"]
    name = request.match_info["slot"]
    slot = state._slots.get(name)
    # The app claim, recorded on the audit row below. Ownership itself is decided
    # before this handler runs, by the per-slot checkpoint (slot_ownership.py).
    request_app = request.get("app", "")
    if not slot:
        return slot_not_found()
    under_construction = reject_if_slot_under_construction(state, slot)
    if under_construction is not None:
        return under_construction

    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)
    if not isinstance(body, dict):
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)
    try:
        idx = body_int(body.get("index"))
    except (TypeError, ValueError):
        return web.json_response({"error": "invalid index", "code": "index_invalid"}, status=400)

    async with slot._lock:
        if request_app and state._slots.get(name) is not slot:
            return slot_not_found()
        busy = _destructive_history_busy(slot)
        if busy is not None:
            return busy

        target = None
        for m in reversed(slot.messages):
            if m.get("role") == "assistant" and m.get("variants"):
                target = m
                break
        if target is None:
            return web.json_response({"error": "no variants", "code": "no_variants"}, status=400)
        raw_target_variants = target.get("variants")
        variants: list[dict] = (
            list(raw_target_variants)  # type: ignore[arg-type]
            if isinstance(raw_target_variants, list)
            else []
        )
        if idx < 0 or idx >= len(variants):
            return web.json_response(
                {"error": "index out of range", "code": "index_out_of_range"}, status=400
            )

        chosen = variants[idx]
        if not isinstance(chosen, dict):
            return web.json_response(
                {"error": "corrupt variant entry", "code": "variant_corrupt"}, status=400
            )
        target_dict: dict = target
        # The switch mutates the LIVE row before its durable write, unlike
        # rewind, which prepares on a copy. The pre-switch fields are captured
        # so a refused save can put them back: a refusal leaves this window
        # unpersisted, and the row must not sit mutated in it — the teardown
        # drain of a popped slot re-serializes the window onto the transcript
        # a takeover now holds, which would land the refused variant after the
        # 409 already reported it withdrawn. Every field ``adopt_variant_text``
        # touches is captured (``meta`` carries the redaction records that
        # travel with the text), and ``variant_idx`` may be absent before the
        # first switch, so absence is restored as absence.
        _prior_fields = {
            key: copy.deepcopy(target_dict[key])
            for key in ("content", "ts", "meta", "variant_idx")
            if key in target_dict
        }
        adopt_variant_text(target_dict, chosen)
        slot.invalidate_source_links()
        target_dict["variant_idx"] = idx
        slot._dirty = True
        slot._resumed_count = 0
        # Same two-axis pin as regenerate above, matching the pair edit-resend
        # carries: routing (save_slot_off_loop refuses when the slot resolves to
        # a different transcript at write time -- a renamed replacement) and
        # object identity (expected_slot_name carries this slot's map key into
        # the save, where state._slots[name] is re-read at the locked commit
        # boundary with no await before the write -- a same-name recreate that
        # resumes the same transcript keeps the key identical, so only the
        # identity check catches it, and it must run at the write not before it
        # because the recreate can land inside the executor wait). best_effort
        # re-arms _dirty on a transient failure so the periodic flush retries.
        expected_history_key = slot_history_key(slot)
        try:
            msgs_snapshot = list(slot.messages)
            committed = await save_slot_off_loop(
                state,
                slot,
                msgs_snapshot,
                expected_history_key=expected_history_key,
                expected_slot_name=name,
            )
        except Exception:
            logger.warning("switch-variant: failed to persist", exc_info=True)
            committed = True
        if not committed:
            # The save's guards refused: the slot was rebound, or a same-name
            # takeover won the ordering, while the write awaited its lock. The
            # chosen variant exists only in this slot's in-memory window, and
            # that window is not inert — a popped slot's teardown drain
            # re-serializes it onto the transcript the takeover holds, and a
            # still-live slot's periodic flush persists it with no guard at
            # all. Put the pre-switch row back so nothing later writes a
            # variant this response reports withdrawn -- BEFORE any answer
            # goes out, the app's anti-enumeration 404 included: the takeover
            # that popped the slot is exactly the case whose drain would
            # persist the switched row the caller was told failed.
            for key in ("content", "ts", "meta", "variant_idx"):
                if key in _prior_fields:
                    target_dict[key] = _prior_fields[key]
                else:
                    target_dict.pop(key, None)
            slot.invalidate_source_links()
        if request_app and state._slots.get(name) is not slot:
            return slot_not_found()
        if not committed:
            logger.warning(
                "switch-variant: history save refused for %s (concurrent delete or recreate); "
                "restored the pre-switch row",
                slot.key,
            )
            return web.json_response(
                {
                    "error": "the conversation changed while saving; retry",
                    "code": "switch_variant_save_refused",
                },
                status=409,
            )
        sel().log_api_access(
            caller=request_app or "dashboard",
            operation="chat.switch_variant",
            outcome="allowed",
            source="dashboard",
            resources=slot.key,
        )
        _bc, _ = redact_exfiltration_urls(target_dict["content"])
        _bc, _ = redact_credentials(_bc)
        state.broadcast_ws(
            "chat_variant_switch",
            {"slot": slot.key, "index": idx, "content": _bc},
        )
        return web.json_response({"ok": True, "index": idx})


async def api_chat_slot_edit_resend(request: web.Request) -> web.Response:
    """POST /api/chat/slots/{slot}/edit-resend — edit a user message and resend.

    Body: ``{index?: int, ts?: str, at_message_id?: str, content: str}``. A chat with
    archived rows is edited by ``at_message_id`` (the row's ``meta.mid``) alone.
    """
    # Local import, and it must STAY local: ``chat_handlers`` cannot be the first
    # module of the package to import (its own transitive
    # ``validation`` <-> ``artifacts`` cycle resolves only once something else
    # has pulled those in), so hoisting these two to module scope makes
    # ``import kiro_crew.dashboard.chat_regenerate`` fail on its own. Same reason
    # ``session_control`` and ``dashboard/core_config_models`` reach it this way.
    from kiro_crew.dashboard.chat_handlers import (
        _background_jobs_response,
        _reauthorize_after_await,
        _subagents_attached_response,
    )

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
        # An edit-resend discards the live conversation before its turn, so the turn
        # cold-starts and the gate judges the configured route, not the live
        # process.
        harness_turn, turn_session = turn_gate_target(state, name)
        blocked = await reject_if_kiro_unverified(
            request,
            harness_turn=harness_turn,
            session_key=turn_session,
            turn_reuses_session=False,
        )
        if blocked is not None:
            return blocked
    slot = state._slots.get(name)
    request_app = request.get("app", "")
    if not slot:
        return slot_not_found()
    under_construction = reject_if_slot_under_construction(state, slot)
    if under_construction is not None:
        return under_construction

    # App-ownership gate (App Kit §5.2). This endpoint discards the slot's
    # NATIVE ACP conversation below, so an app token reaching a slot it does not
    # own destroys a resume identity it has no claim on -- the same capability
    # every other app-reachable write authorizes first (slot_ownership_middleware
    # makes that slot-ownership decision for every per-slot route; this gate adds
    # the session and transcript halves). Reuse the shared gate
    # rather than a second spelling of it: it authorizes all four keys
    # (``_app`` presence, ``_app`` match, the effective SESSION key, and the
    # TRANSCRIPT key), so a channel-linked slot -- whose effective session is a
    # conversation the app does not own -- and an UNBOUND channel-origin slot
    # are both already covered, with no separate link check to keep in sync.
    # Denials are 404, not 403: indistinguishable from a missing slot
    # (anti-enumeration, CWE-204); the true reason is logged via SEL inside.
    denied = deny_app_slot_session_access(request_app, slot, name, "chat.slot_edit_resend")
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
    # A valid-JSON but non-object body (array/scalar) has no .get(), so
    # body.get("index") would raise AttributeError -> 500. Reject it as a 400,
    # matching the guard in api_chat_slot_switch_variant above.
    if not isinstance(body, dict):
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)

    index = body.get("index")
    ts = body.get("ts")
    # A PRESENT non-string ``content`` (``{"content": 123}``) has no ``.strip()``,
    # so it reached ``AttributeError`` -> 500 rather than a 400 the caller can
    # read. Missing/null stays ``content_required`` below, which is what an empty
    # composer sends. Both checks mirror the sibling ``rewind`` boundary, which
    # already type-checks and length-caps its own ``content``.
    raw_content = body.get("content")
    if raw_content is not None and not isinstance(raw_content, str):
        return web.json_response(
            {"error": "content must be a string", "code": "invalid_content"}, status=400
        )
    content = (raw_content or "").strip()
    if not content:
        return web.json_response(
            {"error": "content is required", "code": "content_required"}, status=400
        )
    if len(content) > _MAX_EDIT_CONTENT_CHARS:
        return web.json_response(
            {
                "error": f"content too long (max {_MAX_EDIT_CONTENT_CHARS} chars)",
                "code": "content_too_long",
            },
            status=400,
        )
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
        # The rewind route's rotated-chat guard, on this sibling door: a rotated
        # chat's row is placed by its id, against the live file and the
        # archive, or the edit is refused. It awaits a store read, so
        # it runs BEFORE the re-authorization and the busy check: a send that
        # starts during the read is then refused below instead of having its
        # task handle replaced. Its answer is acted on only once those pass.
        from kiro_crew.dashboard import rotated_edit
        from kiro_crew.dashboard.chat_rewind import (
            _live_tail,
            _rotated_chat_refusal,
            _rotated_since,
            _rotation_probe,
            _slot_rebound_refusal,
            refused_save_answer,
        )

        # The generation is read first: a rotation between the two reads then
        # shows in one of them, and the truncating save refuses on a newer one.
        rotation_key = slot_history_key(slot)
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

        # Reading the body above was an await, and ``linked_session_key`` can
        # be rebound on an already-live slot by a cron or workflow injection, so
        # a slow caller can be authorized against its own session and land on
        # somebody else's conversation. Re-authorize before checking admission
        # on whichever conversation the slot now routes to.
        stale = _reauthorize_after_await(state, slot, name, request_app, "chat.slot_edit_resend")
        if stale is not None:
            return stale

        busy = _destructive_history_busy(slot)
        if busy is not None:
            return busy
        if rotated and rotated_edit.window_index(slot.messages, live_tail) is None:
            return _rotated_chat_refusal()
        if _crew_paused(slot):
            return _crew_paused_response(slot)

        # The session whose native resume identity the discard below clears.
        # Resolved here because the two guards that follow are about THAT
        # session, not about this slot's own task.
        session_key = effective_session_key(slot)

        # The slot admission reservation is not the whole "is this session
        # busy" question, and ``discard_conversation`` is a full teardown. The guard below is the
        # one the sibling teardown route (``reset-conversation``) already
        # applies before the SAME call, with the same code -- reused rather
        # than respelled, so the two cannot drift.
        # The discard also releases the shared sub-agent runtime the parent's
        # children run on. ``slot.running`` can be False while they keep going
        # (the parent turn ends first), so nothing above catches it and a child's
        # work would be destroyed by an edit it has no part in.
        attached = await _subagents_attached_response(
            state, slot, session_key, "chat.slot_edit_resend"
        )
        if attached is not None:
            return attached
        # A background job of this conversation ends with it too. Only a turn starts one,
        # and none runs here.
        if state.sessions is not None:
            jobs_409 = _background_jobs_response(
                state.sessions.get_provider(session_key), "edit the message"
            )
            if jobs_409 is not None:
                return jobs_409
        # The probes awaited store reads: a Pause all that landed meanwhile would
        # drop the edited turn at dispatch after the history was already cut.
        if _crew_paused(slot):
            return _crew_paused_response(slot)
        if not kiro_turn:
            signed_out = refuse_rerun_after_signed_out_turn(slot)
            if signed_out is not None:
                return signed_out

        msgs = slot.messages

        if live_tail is not None:
            # Placed again: the probes above awaited store reads.
            index = rotated_edit.window_index(msgs, live_tail)
            if index is None:
                return _rotated_chat_refusal()
        elif ts:
            index = next(
                (i for i, m in enumerate(msgs) if m.get("ts") == ts and m.get("role") == "user"),
                -1,
            )
            if not isinstance(index, int) or index < 0:
                return web.json_response(
                    {"error": "user message not found for ts", "code": "user_message_not_found"},
                    status=400,
                )
        elif isinstance(index, int) and not isinstance(index, bool) and 0 <= index < len(msgs):
            if msgs[index].get("role") != "user":
                return web.json_response(
                    {"error": "index is not a user message", "code": "index_not_user_message"},
                    status=400,
                )
        else:
            return web.json_response(
                {"error": "index or ts required", "code": "index_or_ts_required"}, status=400
            )

        # The rewind route's Kiro Workflows guard, on this sibling door: this
        # edit discards the same native conversation (``discard_conversation``
        # below), so a live run launched from this message on is refused here
        # too, before any mutation.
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

        # Only the message's author may rewrite it for everyone in the session
        # (``shared_crew.edit_rule``). Before any mutation, under the lock.
        from kiro_crew.shared_crew.edit_rule import refuse_unless_author

        not_author = refuse_unless_author(request, msgs[index])
        if not_author is not None:
            return not_author
        card_answer = card_answer_rewrite_refusal(msgs[index])
        if card_answer is not None:
            return card_answer

        # A hold a restart restored into this idle slot is owed to this turn, above
        # its user row. Flushed on the LIVE slot, not the scratch copy below: the
        # copy shares the hold and its note dicts, so a flush there would retire
        # notes from the live hold for rows a refused edit then throws away. A
        # refused edit leaves the notes delivered here, as the next seam would.
        edited_row = msgs[index]
        refusal = app_row_replay_refusal(slot, edited_row)
        if refusal is not None:
            return refusal
        pre_flush_rows = list(slot.messages)
        pre_flush_ids = {id(row) for row in pre_flush_rows}
        flush_restored_hold(slot, logger=logger)
        restored_rows = [row for row in slot.messages if id(row) not in pre_flush_ids]
        # The flush's append can trim the window's front, which moves the index.
        edited_at = next((i for i, row in enumerate(slot.messages) if row is edited_row), -1)
        if edited_at < 0:
            return web.json_response(
                {"error": "user message not found", "code": "user_message_not_found"},
                status=400,
            )
        index = edited_at
        gone = {id(row) for row in slot.messages[index:]}

        # Capture routing state BEFORE any live mutation, exactly like rewind:
        # the truncation is a real conversation boundary, so the native ACP
        # conversation must be discarded and the truncated history durably saved
        # before the live slot adopts the edit or any replacement turn is
        # dispatched. ``expected_history_key`` is the transcript this edit was
        # authorized against (``session_key``, the session whose native resume
        # identity is cleared, was resolved with the busy guards above).
        expected_history_key = slot_history_key(slot)
        if expected_history_key != rotation_key:
            # Rebound after the rotation read: that answer is about another transcript.
            return _slot_rebound_refusal()

        # Prepare the truncated+edited window on a COPY. The dirty-slot flush
        # can run while either durable boundary below is pending, so exposing a
        # truncated live window here could make a rejected edit permanent.
        # This edited value is BOTH the persisted user row (``append`` below)
        # and the turn's input (``_run_chat`` runs the same ``_bc``), so the
        # session's own human's edit is delivered AS TYPED -- the rule an
        # ordinary send follows -- and redacting it would strip a link the human
        # kept in the message from the model. An app-driven edit-resend
        # (``request_app`` set) is not the reader's own words and stays
        # display-redacted, matching ``queue_entry_is_user_origin``'s boundary
        # and the ``_directive_user_origin=not bool(request_app)`` stamp below.
        # ``not request_app`` is the whole owner test here, not a narrowing of
        # that discriminator: this HTTP endpoint carries only the dashboard
        # composer or an app, so a channel or producer ``kind`` stamp cannot
        # reach it -- the sole question left is whether an app drives the edit.
        _bc = queued_text_for_display(content, user_origin=not bool(request_app))
        prospective_slot = copy.copy(slot)
        # The restored notes' rows follow the kept prefix, above the edited row.
        prospective_slot.messages = list(slot.messages[:index]) + restored_rows
        # ``copy.copy`` is SHALLOW, so every mutable attribute still IS the live
        # slot's object. Reassigning ``messages`` alone is not enough, because
        # ``_ChatSlot.append`` below writes through four more of them: it
        # appends to ``_pending``, ``set()``s ``event``, filters
        # ``_question_pending``, and fires ``_on_question_retired``. On an
        # un-severed copy that publishes the edited row into the LIVE stream
        # reader's queue and announces the live question cards as retired
        # BEFORE any of the five rejection points below (failed discard, busy
        # session, failed flush, refused save, rebound slot) can refuse the edit
        # -- so a refused edit leaves a phantom row and card-less "needs input"
        # behind.
        # Sever all five; the commit re-adopts them, and only then. ``_queue``
        # is copied rather than emptied because, unlike rewind, edit-resend does
        # not discard queued sends -- the copy exists so no mutation on this
        # scratch slot can ever reach the live queue.
        prospective_slot._queue = list(slot._queue)
        prospective_slot._pending = list(slot._pending)
        prospective_slot._question_pending = dict(slot._question_pending)
        prospective_slot._on_question_retired = None
        prospective_slot.event = asyncio.Event()
        if prospective_slot._pending:
            prospective_slot.event.set()
        prospective_slot._dirty = True
        prospective_slot._resumed_count = 0
        prospective_slot.append("user", _bc, "msg msg-u")
        msgs_snapshot = list(prospective_slot.messages)
        # Paired with the snapshot, so a rotation or a trim of the live window
        # before the write refuses the save instead of cutting against rows
        # that moved (``_save_slot_to_history``'s ``expected_disk_older_count``).
        pre_await_disk_older_count = slot._disk_older_count
        # Which question cards the prospective append retired. Announced at
        # commit time instead, through the LIVE callback the copy was denied.
        retired_question_ids = [
            question_id
            for question_id in slot._question_pending
            if question_id not in prospective_slot._question_pending
        ]

        # The backing queue as it stood BEFORE the reservation below. An entry
        # arriving after it was diverted there by the reservation and has no
        # drain trigger of its own, so an abort must hand it off.
        pre_await_queue_ids = {item["id"] for item in slot._queue}

        # The live window and pending queue as they stand BEFORE the awaits. A
        # row absent from these arrived DURING them and belongs to the NEW
        # timeline, so the commit must carry it rather than replace it away --
        # the same rule rewind states for an entry queued during its own
        # boundary. Identity is the row OBJECT: a positional cut breaks the
        # moment ``append``'s own trim drops leading rows, and a restore-path row
        # carries no ``meta.mid`` to key on. An id cannot be recycled before the
        # commit because every pre-await row stays referenced throughout -- the
        # prefix by ``prospective_slot.messages``, the discarded suffix by the
        # live ``slot.messages``.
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

        # Reserve the slot BEFORE the awaits below. ``slot.turn_running`` derives
        # from ``slot.task``, and the send path is not serialized on
        # ``slot._lock``: without a live task, a send arriving while any of the
        # three durable boundaries below is pending observes an IDLE slot,
        # appends its row to ``slot.messages`` and dispatches a competing turn
        # -- which the commit below would then erase. Publishing the dispatch
        # task here (no await between the idle check above and this assignment)
        # makes such a send take the queue path instead; the entry is not in
        # ``pre_await_queue_ids``, so on abort the task hands it to the
        # canonical successor dispatch and it is never stranded. The turn itself
        # runs only once ``dispatch_commit`` is set, so the reservation never
        # dispatches an edit the boundaries refused.
        dispatch_ready = asyncio.Event()
        dispatch_commit = False

        # Decided at request time, carried by the dispatch: see ``api_chat``.
        # The edited words are whoever sent THIS request's, so the turn's owner
        # mark is this request's, not the original row's.
        _owner_sent = source_providers.is_host_owner_dashboard_request(request)
        _teammate_sent = sender_of(request)

        async def _edit_resend_dispatch() -> None:
            await dispatch_ready.wait()
            if dispatch_commit:
                await _run_chat(
                    state,
                    slot,
                    _bc,
                    _directive_user_origin=not bool(request_app),
                    _directive_owner_origin=_owner_sent,
                    _directive_teammate_origin=_teammate_sent,
                    # See ``api_chat``: an observed app must be NAMED, because the
                    # actor resolver's fallback is ``user``. ``""`` is the
                    # parameter's own default and reads as "not named".
                    _turn_actor="app" if request_app else "",
                )
                return
            # Edit rejected. A send diverted to the queue by this reservation
            # has no drain trigger of its own (no turn ran), so hand it to the
            # canonical successor dispatch, which re-validates holds before
            # starting anything. Entries queued BEFORE the reservation keep
            # waiting for their own trigger.
            if any(entry["id"] not in pre_await_queue_ids for entry in slot._queue):
                if await _start_next_queued_turn(state, slot):
                    return
            state.push_slots_update()

        task = asyncio.create_task(_edit_resend_dispatch())
        slot.task = task
        state._background_tasks.add(task)
        task.add_done_callback(state._background_tasks.discard)

        def _on_done(t: asyncio.Task) -> None:
            if not t.cancelled() and t.exception() is not None:
                logger.error(
                    "edit-resend _run_chat failed for %s", slot.key, exc_info=t.exception()
                )

        task.add_done_callback(_on_done)

        try:
            # Durably clear the native conversation BEFORE the history rewrite,
            # mirroring rewind. A failure here leaves the original branch intact
            # and dispatches no replacement turn.
            def _sel_native_destroyed(reason: str, *, native_cleared: str = "1") -> None:
                """Record a destroyed native context that never reached a commit.

                ``discard_conversation`` plus ``aflush`` are irreversible: past
                that point the provider-side conversation is gone whether or not
                this request goes on to succeed. SEL already carries this
                endpoint's denials and its successful commits, so without this
                record the ONE outcome that destroyed context WITHOUT committing
                anything is the only one missing from the audit trail -- and it
                is the only one that cannot be reconstructed from the others,
                because in the trail it is indistinguishable from a denial that
                touched nothing.

                ``native_cleared`` is a THREE-valued field, not a flag, because
                the teardown has three outcomes and only two of them are facts:
                it happened, it did not, or the check that would have told us
                raised. ``"unknown"`` is what the third writes. A boolean here
                forced the one case the audit exists for to be spelled as one of
                the other two, and an audit that goes quiet on the outcome it
                could not determine is worse than none: its silence reads as
                nothing to report.
                """
                sel().log_api_access(
                    caller=request_app or "dashboard",
                    operation="chat.edit_resend",
                    outcome="error",
                    source="dashboard",
                    resources=f"slot={slot.key},native_cleared={native_cleared}",
                    error=reason,
                )

            # The resume pointer the discard clears, and whether it did. A save
            # that then refuses the edit puts it back: the kiro-cli session file
            # is only deleted after a commit, so the next turn resumes the
            # original conversation.
            prior_pointer: dict | None = None
            native_dropped = False

            async def _restore_native_pointer() -> str:
                """Restore the cleared resume pointer; answers the SEL ``native_cleared``."""
                if not native_dropped or prior_pointer is None:
                    return "1"
                try:
                    if not state.sessions._session_map.restore_cleared_sid(
                        session_key, prior_pointer
                    ):
                        return "1"
                    await state.sessions.aflush()
                except Exception:
                    logger.warning(
                        "edit-resend: failed to restore the resume sid for %s",
                        session_key,
                        exc_info=True,
                    )
                    return "unknown"
                return "restored"

            # A rotation since the probe refuses here, before the teardown, so
            # the refused edit leaves the native conversation resumable.
            if await asyncio.to_thread(
                _rotated_since, state.conversation_log, rotation_key, rotation_basis, live_tail
            ):
                state.push_slots_update()
                return _rotated_chat_refusal()
            if state.sessions is not None:
                prior_pointer = state.sessions._session_map.pointer_snapshot(session_key)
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
                discard_task = asyncio.ensure_future(
                    # ``skip_if_busy``: an inbound channel turn holds the session
                    # semaphore while ``slot.turn_running`` reads False, so the idle
                    # check above cannot see it -- an unconditional discard would
                    # tear down its provider mid-reply.
                    #
                    # ``refuse_if``: a start still loading the saved conversation
                    # (the tab's resume prefetch after a focus) has registered
                    # nothing to pop, so the discard would only clear the pointer,
                    # and the start would then register the old conversation and
                    # map it again under the edited transcript. Read in the
                    # discard's lock hold, where starts reserve the key.
                    state.sessions.discard_conversation(
                        session_key,
                        skip_if_busy=True,
                        refuse_if=lambda: state.sessions.restoring_start_in_flight(session_key),
                    )
                )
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
                    # Bounded re-shield rather than a single ``await``, exactly as
                    # the history-rewrite drain below does: this await is itself a
                    # cancellation point, so one further cancel -- a gateway
                    # shutdown reaching a handler already unwinding from a client
                    # disconnect -- would abandon the drain and lose the record.
                    for _ in range(_SAVE_DRAIN_ATTEMPTS):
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
                                "edit-resend: the discard for %s raised while draining "
                                "a cancellation, so whether the native context was "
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
                            "edit-resend: the discard for %s did not settle within %d "
                            "cancellation(s), so whether the native context was torn "
                            "down is undetermined",
                            session_key,
                            _SAVE_DRAIN_ATTEMPTS,
                        )
                        _sel_native_destroyed(
                            "discard_cancelled_outcome_unknown", native_cleared="unknown"
                        )
                    raise
                except Exception:
                    logger.warning(
                        "edit-resend: failed to discard ACP conversation for %s",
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
                            "code": "edit_resend_prepare_failed",
                        },
                        status=503,
                    )
                if not discarded:
                    state.push_slots_update()
                    return web.json_response(
                        {
                            "error": "the session is busy with another reply; retry the edit",
                            "code": "edit_resend_session_busy",
                        },
                        status=409,
                    )
                try:
                    # Force the durability point endpoint-side: the sid clear
                    # lands in the session map's debounced writer, and a gateway
                    # exit before that write would resurrect the discarded
                    # conversation on restart.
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
                        "edit-resend: failed to flush the cleared resume sid for %s",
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
                            "code": "edit_resend_prepare_failed",
                        },
                        status=503,
                    )
                native_dropped = True

            def _commit_target_intact() -> bool:
                """Whether the slot is still the one this edit was authorized against.

                Three axes can move across the boundary awaits, and each makes a
                commit land somewhere it was never authorized to. ONE predicate
                so the success path and the cancellation path cannot check
                different subsets -- the asymmetry that let a rebind through
                before.
                """
                if slot_history_key(slot) != expected_history_key:
                    # A cron or workflow injection re-linked the slot, hydrating
                    # it with ANOTHER conversation's state. The prospective copy
                    # froze the old routing, so the save-side
                    # ``expected_history_key`` guard cannot see the LIVE slot
                    # move -- this loop-side check is the one that can.
                    logger.warning(
                        "edit-resend: slot %s was rebound to another transcript during "
                        "persistence; refusing the commit",
                        slot.key,
                    )
                    return False
                if state._slots.get(name) is not slot:
                    # A close-and-recreate under the same name is a DIFFERENT
                    # conversation that a name-based check would wave through.
                    # Requires the same OBJECT, the same discipline
                    # ``_reauthorize_after_await`` applies to the body-read await.
                    logger.warning(
                        "edit-resend: slot %s was replaced during persistence; "
                        "refusing the commit",
                        slot.key,
                    )
                    return False
                if slot.task is not task:
                    # The reservation was displaced (a close cancelled it, or
                    # another dispatcher took the slot). Committing would leave
                    # this handler's turn running ALONGSIDE whatever now owns
                    # ``slot.task`` -- two concurrent turns writing one window.
                    logger.warning(
                        "edit-resend: the dispatch reservation for %s was displaced during "
                        "persistence; refusing the commit",
                        slot.key,
                    )
                    return False
                return True

            def _commit_live_state() -> None:
                """Adopt the prepared state on the live slot (synchronous).

                Shared by the normal success path and the cancellation path
                below: once the destructive rewrite has landed on disk, this is
                the only thing that keeps the live slot matching it. No await
                inside, so it is atomic on the event loop. Dispatching is the
                caller's separate ``dispatch_commit`` step, so a cancellation
                landing between the two cannot commit without dispatching.
                """
                # Carry the rows that landed on the LIVE slot while the
                # boundaries were pending. A workflow or cron completion appends
                # WITHOUT taking ``slot._lock`` (``workflow_inject`` calls
                # ``append_and_surface`` straight on the event loop), so a
                # wholesale replace drops the injected row -- and the rewrite
                # above cannot put it back, because a rewrite deliberately skips
                # the cross-process-append scan (``collect_foreign=not rewrite``
                # in ``chat_persistence``). Keeping it in the window is what
                # makes the next ORDINARY flush re-persist it. Appending them
                # AFTER the prospective window is the correct order and not just
                # a convenient one: ``monotonic_transcript_ts`` only ever moves a
                # row forward, so an arrived row can never be stamped EARLIER
                # than the edited one. It can be stamped IDENTICALLY -- on a
                # coarse clock (Windows ticks in ~15.6 ms steps) both appends read
                # the same instant -- and list order is what separates that tie,
                # which is why the merge order matters rather than a re-sort.
                arrived_rows = [row for row in slot.messages if id(row) not in pre_await_row_ids]
                arrived_pending = [
                    row for row in slot._pending if id(row) not in pre_await_pending_ids
                ]
                # Both containers are edited IN PLACE rather than replaced, and
                # the reason is one rule: a copy frozen before the awaits cannot
                # carry any write that landed during them. Answering a card pops
                # the id from the LIVE dict (``clear_pending``), and ``drain()``
                # does ``slot._pending.clear()`` on the LIVE list, so assigning
                # either frozen copy back resurrects an answered card or requeues
                # an already-delivered row. Deleting exactly what the edit
                # retired, and dropping only rows the edit's own snapshot has
                # since lost, leaves every concurrent write standing --
                # ``mark_pending`` is the only writer that ADDS a card, so a card
                # that arrived mid-boundary survives too. Announce only the ids
                # actually removed.
                announce_retired = [
                    question_id
                    for question_id in retired_question_ids
                    if slot._question_pending.pop(question_id, None) is not None
                ]
                slot.messages = prospective_slot.messages + arrived_rows
                retire_cut_cards(slot, slot.messages)
                withdraw_put_backs(state, slot, gone)
                delivered_pending_ids = pre_await_pending_ids - {id(row) for row in slot._pending}
                slot._pending[:] = [
                    row
                    for row in prospective_slot._pending + arrived_pending
                    if id(row) not in delivered_pending_ids
                ]
                slot.invalidate_source_links()
                slot._dirty = True
                slot._resumed_count = 0
                # ``total_messages`` is a LIFETIME counter that survives
                # trimming, and the prospective ``append`` bumped only the COPY's
                # int -- so without this the edited row is invisible to every
                # reader of it: the Slack mirror compares the counter against
                # its own start value
                # to decide whether anything happened. Incremented by ONE here
                # rather than adopted from the copy, whose value predates the
                # arrived rows above (which bumped the live counter themselves).
                # Truncation deliberately does not decrement it.
                slot.total_messages += 1
                # Deliberately NOT copied from ``prospective_slot``: the
                # persistence witnesses (``_pending_rewrite``, ``_disk_*``,
                # ``_frozen_prefix_cache``). The save above ran on the LIVE slot
                # and stamped them with the post-rewrite truth; the prospective
                # copies are the PRE-save values, and restoring those would
                # re-arm a destructive rewrite on the next flush and move the
                # monotone ``_disk_tail_ts`` floor backwards.
                if slot._pending:
                    slot.event.set()
                else:
                    slot.event.clear()
                if announce_retired and callable(slot._on_question_retired):
                    try:
                        slot._on_question_retired(slot.key, announce_retired)  # type: ignore[operator]
                    except Exception:
                        logger.debug(
                            "edit-resend: question-retirement announcement failed for slot %s",
                            slot.key,
                            exc_info=True,
                        )

                sel().log_api_access(
                    caller=request_app or "dashboard",
                    operation="chat.edit_resend",
                    outcome="allowed",
                    source="dashboard",
                    resources=slot.key,
                )

            # Persist the truncated+edited history via the explicit-snapshot
            # rewrite path. Nothing was mutated on the live slot yet, so a
            # failure (exception OR a save refused by its own guards) means
            # nothing persisted: no live mutation and no dispatch.
            #
            # The worker thread cannot be interrupted: once the rewrite starts it WILL
            # finish, whether or not this handler is still alive. A client disconnect
            # cancels the handler task, and a bare await here would then abandon a
            # completed destructive rewrite -- persisted history truncated, the live
            # slot still holding the full original window, and the next periodic
            # dirty-slot flush re-serializing that stale window back over the truncated
            # file: the "live window desynchronized from disk" failure. So shield the
            # save; on cancellation, wait for the worker's real outcome and, if the
            # rewrite landed on the transcript we authorized, commit the live slot to
            # match disk and let the reserved dispatch run the edited prompt before
            # propagating the cancellation.
            # Through ``save_slot_off_loop``, not a bare ``to_thread``, and the
            # difference is load-bearing rather than stylistic. Because the live
            # slot keeps the FULL window until the commit, the periodic
            # dirty-slot flush can snapshot that stale window, block behind this
            # rewrite on the per-session history lock, and then write the
            # snapshot back on top -- restoring every message the rewrite just
            # discarded. The helper bumps ``slot._metadata_persist_inflight``
            # around the write, which is exactly the flag ``flush_slot_now``
            # already honours to keep "this unpinned periodic writer" off a slot
            # with a guarded write pending, and it decrements in a ``finally``.
            # Shielding the wrapper (rather than the inner future) is what keeps
            # that exclusion held for the whole write: a cancellation reaching
            # the shield leaves the coroutine running, so its ``finally`` does
            # not release the flag early. ``best_effort=False`` so a failure
            # propagates to the 503 below instead of being swallowed and
            # re-armed as a dirty retry.
            #
            # Both axes are pinned INTO the write, because the commit boundary is
            # the only place either can be decided. ``expected_history_key``
            # catches a RENAMED replacement; it cannot see a same-name
            # close-and-recreate, which resumes the same transcript and so keeps
            # the key identical. ``expected_slot_name`` carries this slot's map
            # key in, where ``state._slots[name]`` is re-read inside the
            # transcript lock with no await before the write: a map holding a
            # different slot object refuses the save, nothing written. The
            # loop-side identity check above cannot stand in for it -- the
            # recreate can land during the executor wait, after that check and
            # before the write -- and the loop-side check is still needed for the
            # reservation axis (``slot.task``), which the persistence layer
            # cannot see. A refusal returns ``False`` and reaches the 503 below
            # with the live slot untouched.
            save_task = asyncio.ensure_future(
                save_slot_off_loop(
                    state,
                    slot,
                    msgs_snapshot,
                    best_effort=False,
                    expected_history_key=expected_history_key,
                    expected_disk_older_count=pre_await_disk_older_count,
                    expected_rotation_generation=rotation_basis,
                    expected_live_tail=live_tail,
                    # The map-key pin closes both halves of the same-name
                    # recreate race for this edit: the helper's dispatch verify
                    # refuses when the key already changed owner during the
                    # awaits above (a takeover whose note fired before this
                    # save had a watch to observe it), and the commit-boundary
                    # recheck plus the takeover watch the helper opens cover
                    # everything that lands after dispatch.
                    expected_slot_name=name,
                )
            )
            try:
                saved = await asyncio.shield(save_task)
            except asyncio.CancelledError:
                # Drain the worker's real outcome, shielded and RETRIED. A
                # SECOND cancellation -- a gateway shutdown arriving while this
                # handler is already unwinding from a client disconnect -- lands
                # on whatever await sits here, and ``CancelledError`` is a
                # BaseException, so an ``except Exception`` cannot absorb it. A
                # bare ``await save_task`` therefore abandons a rewrite the
                # worker thread finishes anyway: disk truncated, live slot still
                # holding the discarded suffix, the next dirty-slot flush pushing
                # that stale window back over the truncated file -- exactly the
                # desync this boundary exists to close. Shielding each attempt
                # keeps the worker's future alive across those cancellations, and
                # the outcome is read off the settled task rather than awaited,
                # so it cannot be lost to a cancel landing between the two.
                # Bounded: a cancel storm must not spin here.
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
                        "edit-resend: the history rewrite for %s did not settle within "
                        "%d cancellation(s); leaving the live slot untouched",
                        slot.key,
                        _SAVE_DRAIN_ATTEMPTS,
                    )
                if landed and _commit_target_intact():
                    _commit_live_state()
                    dispatch_commit = True
                    logger.info(
                        "edit-resend: request cancelled after the rewrite landed for %s; "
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
                logger.warning("edit-resend: failed to persist", exc_info=True)
                # The save raised before it committed: the original
                # conversation is still the transcript's.
                _sel_native_destroyed(
                    "history_save_exception", native_cleared=await _restore_native_pointer()
                )
                state.push_slots_update()
                return web.json_response(
                    {
                        "error": "could not save edited conversation; retry the edit",
                        "code": "edit_resend_save_failed",
                    },
                    status=503,
                )
            if not saved:
                # The save's own guards refused the write (the session was
                # permanently deleted, or the slot was rebound to another
                # transcript, while the write awaited its lock). Nothing was
                # persisted, so dispatching a turn now would run from state that
                # exists only in memory.
                logger.warning(
                    "edit-resend: history save refused for %s (concurrent delete or rebind)",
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
                    "edit_resend_slot_rebound",
                    rotation_basis,
                    live_tail,
                )
                if answer is not None:
                    # The tab was rebound, or a rotation won the race with this edit.
                    return answer
                return web.json_response(
                    {
                        "error": "could not save edited conversation; retry the edit",
                        "code": "edit_resend_save_failed",
                    },
                    status=503,
                )

            # Both irreversible boundaries succeeded. Before adopting the
            # prepared state, confirm the slot is still the one this edit was
            # authorized against, on all three axes that can move across the
            # awaits above. No await between these checks and the mutations
            # below, so the decision cannot go stale.
            if not _commit_target_intact():
                _sel_native_destroyed("commit_target_moved")
                state.push_slots_update()
                return web.json_response(
                    {
                        "error": "the conversation changed while saving; retry the edit",
                        "code": "edit_resend_slot_rebound",
                    },
                    status=503,
                )

            # Both boundaries committed. Adopt the prepared state on the LIVE
            # slot, then release the reserved dispatch. No await between the save
            # above and these mutations, so they are atomic on the event loop.
            #
            # And NOTHING may await between here and ``dispatch_ready.set()`` in
            # the ``finally`` below, because ``dispatch_commit`` is already True by
            # then: an await there lets a cron completion rebind the slot, and the
            # released dispatch would run this handler's prompt against ANOTHER
            # conversation. That rules out a second guarded save for a row the
            # commit carried -- the commit sets ``_dirty``, so the merged window
            # reaches disk on the next periodic flush like any ordinary append,
            # and re-checking the commit target after such an await could not
            # rescue it either: refusing once the live slot has adopted the
            # truncated window would leave a truncation with no turn.
            _commit_live_state()
            dispatch_commit = True
        finally:
            # Wake the reserved dispatch task on every exit: it runs the
            # replacement turn on commit and the queue handoff on abort.
            dispatch_ready.set()

    state.push_slots_update()
    return web.json_response({"ok": True})
