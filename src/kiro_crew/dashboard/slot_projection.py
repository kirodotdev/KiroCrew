"""Read-only source-link indexing and wire projection for dashboard chat slots."""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from itertools import chain
from typing import Any

from kiro_crew.apps.hidden_sessions import listed_surface
from kiro_crew.clear_command import CLEAR_COMMAND, is_clear_command_row  # noqa: F401 - re-exported
from kiro_crew.dashboard.agent_welcome import welcome_preview
from kiro_crew.dashboard.cut_turn import cut_turn_end, offered_above_cut
from kiro_crew.dashboard.nest_parent import witnessed_nest_parent
from kiro_crew.dashboard.relay_archive import is_cron_run_read_only
from kiro_crew.dashboard.slot_preparing import is_preparing, preparing_caption
from kiro_crew.dashboard.slot_queue_repository import is_held_queue_entry
from kiro_crew.dashboard.slot_row_memo import memo_redacted, memo_row_summary, summarize_rows
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.history_schema import transcript_sort_key
from kiro_crew.safety_override import safety_override, yolo_policy_permits
from kiro_crew.session_lifecycle import STOP_DECLINED_ESCALATION_SECS
from kiro_crew.shared_crew.attribution import public_attribution_of_slot
from kiro_crew.shared_crew.participants import dropped as participants_dropped
from kiro_crew.shared_crew.participants import ordered as ordered_participants


def _admission_queued(slot_key: str) -> bool:
    """Whether *slot_key*'s dispatched turn still waits in fair admission. In memory."""
    from kiro_crew.shared_crew.admission_entry import admission_pending

    return admission_pending(slot_key)


def _admission_work_id(slot_key: str) -> str:
    """The waiting turn's work id, which Start now names (``admission_entry``)."""
    from kiro_crew.shared_crew.admission_entry import pending_work_id

    return pending_work_id(slot_key)


def _admission_queue_ids(slot_key: str) -> list[str]:
    """The drained sends the waiting turn runs, so the transcript finds their rows."""
    from kiro_crew.shared_crew.admission_entry import pending_queue_ids

    return pending_queue_ids(slot_key)


def _admission_row_mid(slot_key: str) -> str:
    """The ``meta.mid`` of the row the waiting turn runs on, so Start now sits on it."""
    from kiro_crew.shared_crew.admission_entry import pending_row_mid

    return pending_row_mid(slot_key)


#: What a deny-rule override card draws beside its tool: the rule, what it protects, the
#: refused command, and how far a yes reaches.
_OVERRIDE_CARD_FIELDS = (
    "deny_override_rule",
    "deny_override_family",
    "deny_override_detail",
    "deny_override_command",
    "deny_override_irreversible",
    "deny_override_session_only",
    "deny_override_once_only",
)


def _card_marks(marks: Mapping[str, Any], redact: Callable[[str], str]) -> dict[str, str]:
    """What a card that relays a waiting approval must say, beyond the tool and its input.

    *marks* is the request's permission row meta or its coordinator record: both carry
    the same fields.
    """
    out: dict[str, str] = {}
    # A first-use AWS card (``person_ask.aws_card_mark``): a form that relays it shows
    # its text beside the approving choice, or offers none.
    if marks.get("aws_first_use") == "1":
        out["aws_first_use"] = "1"
    # A held irreversible cloud command (``security.soft_confirm``) and its reason.
    if marks.get("soft_confirm"):
        out["soft_confirm"] = redact(str(marks["soft_confirm"]))
        out["soft_confirm_why"] = redact(str(marks.get("soft_confirm_why") or ""))
    # Kiro Agent's own safety check left the call to the person (``person_ask``). Why, in words
    # that quote the call, stays on the chat's own card.
    if marks.get("safety_flagged") == "1":
        out["safety_flagged"] = "1"
    # The card stays open after its turn goes on (``deferred_approvals``).
    if marks.get("outlives_turn") == "1":
        out["outlives_turn"] = "1"
    # A yes covers its kind for the session (``session_approvals``).
    if marks.get("session_allow"):
        out["session_allow"] = redact(str(marks["session_allow"]))
    # Which rule kept the chat's live Trust or YOLO off the call (a job wake's hold).
    if marks.get("mode_set_aside"):
        out["mode_set_aside"] = redact(str(marks["mode_set_aside"]))
    # A deny-rule override (``deny_override``): a plain approve never answers it, so a
    # surface that cannot send its own decisions offers Reject alone.
    if marks.get("deny_override_rule"):
        out["deny_override"] = "1"
        for field in _OVERRIDE_CARD_FIELDS:
            if marks.get(field):
                out[field] = redact(str(marks[field]))
    return out


def turn_in_flight(slot: Any) -> bool:
    """Whether a turn holds *slot*, for the row's ``running`` and ``interrupted``.

    The slot's own rule is ``_ChatSlot.running``: a task executing a turn, or a
    send that has reserved the turn and not yet published its task (the window
    that holds the automatic Slack link). A turn in flight on the LINKED session
    counts too: a channel dispatcher answering in the Slack thread this slot is
    bound to holds that session's turn lease. It is not a dashboard turn, so it
    has no task, no generation and no queue here; it only stops the summary from
    reading its trailing user row as an interruption, and reports the row as
    running like any other turn. ``collect_interrupted_idle`` reads the same
    predicate, so the bulk Resume never counts a row the sidebar reads as running.
    """
    return bool(slot.running) or getattr(slot, "linked_turn_running", False) is True


def _run_started_ts(slot: Any) -> float | None:
    """The epoch second *slot*'s run was stamped at, or None when it has no stamp."""
    if not isinstance(getattr(slot, "_run_started_at", None), (int, float)):
        return None
    started_wall = getattr(slot, "_run_started_wall", None)
    if not isinstance(started_wall, (int, float)):
        return None
    return round(started_wall, 3)


def _turn_started_ts(slot: Any) -> float | None:
    """The epoch second *slot*'s running turn started at, or None when no turn task holds it."""
    read = getattr(slot, "turn_started_wall", None)
    started_wall = read() if callable(read) else None
    if not isinstance(started_wall, (int, float)):
        return None
    return round(started_wall, 3)


def summary_rows(slot: Any) -> list[Any]:
    """The rows a slot's sidebar summary reads, without loading a pending window.

    A restored row whose transcript window is still pending answers with the
    bounded tail read at restore (``_ChatSlot.sidebar_messages``); every other
    slot, including a duck-typed one, answers with its window.
    """
    if getattr(slot, "window_pending", False) is True:
        return slot.sidebar_messages()
    return slot.messages


def stop_declined_armed(slot: Any, now: float | None = None) -> bool:
    """Whether a recent declined Stop makes the next press a force stop.

    The window is ``session_lifecycle.STOP_DECLINED_ESCALATION_SECS``, the same
    one the channels' second-press hatch uses: long enough for a human to read
    the card and decide, short enough that a press an hour later is a fresh
    first press.
    """
    at = float(getattr(slot, "_stop_declined_at", 0.0) or 0.0)
    if at <= 0.0:
        return False
    current = time.monotonic() if now is None else now
    return current - at < STOP_DECLINED_ESCALATION_SECS


OPTIONS_WAITING_MAX_AGE_SECS = 7 * 24 * 3600
"""How long a reply ending in ``[OPTIONS:]`` keeps its session in Waiting."""


def options_ending_is_stale(options_ts: str, now: float) -> bool:
    """Whether an ``[OPTIONS:]`` reply stamped *options_ts* is too old to count as waiting.

    An unreadable stamp is never stale: the session stays in Waiting, as before.
    """
    bucket, at = transcript_sort_key(options_ts)
    if bucket != 0:
        return False
    return now - at > OPTIONS_WAITING_MAX_AGE_SECS


def _history_key(slot: Any) -> str:
    """The transcript key for *slot*, unfolded, as resume accepts it.

    ``slot_history_key`` is the one rule for which transcript a slot writes.
    It is passed through as the session key, NOT folded to a filename stem:
    ``ConversationLog._path`` only finds a pre-migration Slack thread's bare
    ``<ts>.jsonl`` from the ``slack:<ts>`` spelling, so the folded
    ``slack_<ts>`` would resume an empty transcript. ``""`` for a duck-typed
    slot the rule cannot read.
    """
    # Local import: chat_utils_slots imports state, which imports this module.
    # From the owner, not the chat_utils facade: a facade read here would run
    # once per slot on every slots flush (test_facade_read_budget).
    from kiro_crew.dashboard.chat_utils_slots import slot_history_key

    try:
        return str(slot_history_key(slot) or "")
    except (AttributeError, TypeError):
        return ""


def _running_turn_pin(slot: Any) -> tuple[str, bool] | None:
    """The running turn's own project and whether it is a scratch fallback.

    The pin carries the turn generation it was taken in, so one left by an
    earlier turn is never read as the project of the turn running now. The flag
    is true while the chat still stores the hidden scratch folder the turn fell
    back from: then the directory differs from ``project`` with no pick made.
    A pick made over that folder moves ``project``, so the flag drops and the
    chip shows the pick as pending, also after a reload.
    """
    pin = getattr(slot, "_turn_project_pin", None)
    if pin is None or not slot.turn_running or pin[0] != slot._turn_generation:
        return None
    return pin[1], bool(pin[2]) and slot.project == pin[2]


def kas_slot_needs_person(slot_key: str) -> bool:
    """Whether a KAS-native workflow run reporting into *slot_key* waits on a person.

    Gap 8: the sidebar's ``needs_input`` flag only ever read the chat's OWN
    ``ask_question`` hold (``slot._question_pending``), so a chat whose Kiro
    Agent workflow is parked on a step approval, a question or any non-user park
    looked merely busy — its "Needs your answer" line and the needs-you filter
    never fired. This folds the workflow hold into that same flag.

    Read-only and side-effect free, for a hot per-slot poll:

    * it reads the router singleton that is ALREADY running, through the module
      global, and never calls ``get_router()`` — which would construct one, so a
      gateway with KAS off (or no run yet) must pay nothing and build nothing;
    * ``None`` singleton (KAS never used this process) answers ``False`` at once;
    * any error reading the rows answers ``False`` — a sidebar flag must never
      raise on the slots poll.

    A run "needs a person" exactly when its row carries ``controls.needsAttention``
    (the one rule ``wire.run_controls`` already derives: a step approval / question
    wait, or a non-user park) or a ``blocking`` step — the same predicate the
    frontend row uses (``kasModel.needsAttention``).
    """
    if not slot_key:
        return False
    try:
        from kiro_crew.kas_workflows import router as _kas_router

        router = getattr(_kas_router, "_ROUTER", None)
        if router is None:
            return False
        return any(_run_needs_person(row, slot_key) for row in router.rows())
    except Exception:
        return False


def _run_needs_person(row: Any, slot_key: str) -> bool:
    """Whether one run row of *slot_key*'s chat waits on a person (:func:`kas_slot_needs_person`)."""
    if not isinstance(row, dict) or row.get("slotKey") != slot_key:
        return False
    controls = row.get("controls")
    attention = isinstance(controls, dict) and controls.get("needsAttention")
    return bool(attention or row.get("blocking"))


def kas_slots_needing_person() -> frozenset[str]:
    """The slot keys :func:`kas_slot_needs_person` answers True for, from one read of the rows.

    Empty with no router; an error reading the rows raises, for a caller that logs it.
    """
    from kiro_crew.kas_workflows import router as _kas_router

    router = getattr(_kas_router, "_ROUTER", None)
    needing: set[str] = set()
    for row in router.rows() if router is not None else ():
        key = row.get("slotKey") if isinstance(row, dict) else None
        if isinstance(key, str) and key and _run_needs_person(row, key):
            needing.add(key)
    return frozenset(needing)


def resolved_row_identity(slot: Any) -> str:
    """The identity the sidebar renders this slot under: its own local key.

    A relay archive is a local row too, so it never shares an identity with the
    peer crew's own row for the same conversation.
    """
    return str(getattr(slot, "key", "") or "")


def live_trust_scope(slot: Any) -> str:
    """The slot's ``SafetyOverride`` scoped-grant key while that grant is live, else "".

    Display only. It answers whether the scope the slot carries still has time on
    it, through ``scope_remaining_secs`` -- a pure read -- because this runs on
    every slots poll and must never expire a grant or write a SEL record. It
    applies the same policy mask ``is_scope_active`` applies first, so a grant
    the approval ceiling denies never shows as Trust. The approval paths decide
    through ``is_scope_active``; nothing reads this value back into ``_trust`` or
    into a stored approval policy.
    """
    scope = str(getattr(slot, "_trust_scope", "") or "")
    if not scope:
        return ""
    if not yolo_policy_permits():
        return ""
    from kiro_crew.dashboard.approval_posture import remote_scope_denied

    if remote_scope_denied(scope):
        return ""
    return scope if safety_override().scope_remaining_secs(scope) > 0 else ""


class SlotProjection:
    """Build cached source links and the public summary of a slot.

    The component is deliberately stateless.  Every operation receives the slot
    facade and reads its current containers, because replay and cleanup paths may
    replace those containers wholesale.
    """

    @staticmethod
    def source_links(
        slot: Any,
        *,
        max_links: int,
        non_durable_roles: frozenset[str],
    ) -> list[dict]:
        """Return source links ordered by their most recent mention."""
        from kiro_crew.dashboard.handlers.source_providers import (
            gitlab_hosts_generation,
            parse_source_url,
            source_link_path_markers,
            source_ref_label,
        )
        from kiro_crew.dashboard.source_providers import hosts
        from kiro_crew.dashboard.source_providers.contract import (
            canonical_source_identity_key,
            source_ref_identity_key,
        )
        from kiro_crew.dashboard.source_providers.links import iter_source_url_candidates

        # Identities the user has explicitly unlinked from this session. The set
        # is keyed on the serialized identity, so a dismissed change stays gone
        # no matter which URL shape re-mentions it. Each key is folded the way
        # the identity is, so a key stored under a mixed-case GitHub spelling
        # still matches. Snapshotting it as a frozenset
        # keeps the loop's membership test cheap and immune to a concurrent mutate.
        # Read defensively: this scanner is a staticmethod designed to run against
        # a bare ``object.__new__``-built slot that supplies only the fields the
        # walk reaches, so a slot that never ran ``__init__`` (and thus has no
        # dismissed set) must read as "nothing dismissed" rather than raise.
        dismissed = frozenset(
            map(canonical_source_identity_key, getattr(slot, "_dismissed_source_links", ()) or ())
        )
        # Keys added under an in-flight (uncommitted) unlink transaction are NOT
        # yet suppressed: publishing them here would let a concurrent broadcast
        # show a chip removed before its guarded write commits (and possibly
        # rolled back). Subtract them so the chip stays visible until commit.
        # Read defensively for the same bare-slot reason as ``dismissed`` above.
        _txn_pending = frozenset(
            map(canonical_source_identity_key, getattr(slot, "_dismissed_txn_pending", ()) or ())
        )
        if _txn_pending:
            dismissed = dismissed - _txn_pending

        # The allowlist generation belongs in the cache key: a cold self-managed
        # GitLab miss must be retried after the allowlist finishes loading. The
        # dismissed-set revision belongs there too: unlinking a chip bumps it via
        # ``invalidate_source_links``, but a set that gained and then lost the
        # same key across two edits would leave the revision unmoved, so its
        # current contents are folded in directly rather than trusting the count.
        cache_key = (
            slot._source_links_revision,
            gitlab_hosts_generation(),
            hash(dismissed),
        )
        if slot._source_links_cache and slot._source_links_cache[0] == cache_key:
            return slot._source_links_cache[1]

        # Asked of the provider registry rather than hard-coded here, so a
        # registered provider's own path marker is honoured by the pre-parse
        # filter instead of being dropped before ``parse_source_url`` sees it.
        path_markers = source_link_path_markers()
        # Keyed on the ref's identity, not on ``ref.url``: a registered
        # provider whose URL grammar accepts more than one shape for the same
        # change (e.g. an optional revision pin kept in the canonical URL)
        # would otherwise render one chip per shape -- identical label,
        # identical status. Built-in parsers emit exactly one canonical URL
        # per change, so for them the two keys are equivalent. What the
        # identity contains (and Jira's instance-context exception) is
        # ``SourceRef.identity``'s contract.
        found: dict[tuple, dict] = {}
        # Charge every parse attempt, including rejected and duplicate URLs, so
        # one accepted oversized message cannot monopolize the event loop.
        parse_budget = max_links * 64
        for msg in reversed(summary_rows(slot)):
            if len(found) >= max_links or parse_budget <= 0:
                break
            # A ``/clear`` starts the session over: a change or issue named
            # before it belongs to the dropped conversation, so its chip goes
            # with it. The rows stay in the transcript; only the derivation
            # stops at the boundary. Unlike the plan pill, which resets only on
            # a clear that ran, the boundary is the typed ``/clear`` row, so a
            # clear that was queued or refused also drops the earlier chips.
            if is_clear_command_row(msg):
                break
            if not isinstance(msg, dict) or msg.get("role") in non_durable_roles:
                continue
            content = msg.get("content")
            if not isinstance(content, str) or "https://" not in content:
                continue

            # ``iter_source_url_candidates`` is the shared token grammar (the
            # unlink-authorization predicate ``_ChatSlot.mentions_source_identity``
            # walks the same one, so the two cannot drift). It yields front to
            # back; we need newest-first (reversed) to keep this scanner's "newest
            # mention wins" contract -- combined with the outer
            # ``reversed(messages)`` walk, the first writer into ``found`` is the
            # most recent mention, so the chip links to the newest URL. Collect
            # into a ``deque(maxlen=parse_budget)`` rather than an unbounded
            # ``list``: at most ``parse_budget`` candidates are ever resident, so
            # a message dense in marker-carrying URLs cannot allocate an unbounded
            # candidate list before the budget check stops the scan. maxlen keeps
            # the LAST budget candidates (the message tail = its most recent
            # content), and reversing them yields newest-first within the cap.
            recent = deque(iter_source_url_candidates(content, path_markers), maxlen=parse_budget)
            for candidate in reversed(recent):
                if len(found) >= max_links or parse_budget <= 0:
                    break
                parse_budget -= 1
                try:
                    ref = parse_source_url(candidate)
                except ValueError:
                    continue
                identity = ref.identity
                if identity in found:
                    continue
                # Budget is already charged above, so an unlinked chip costs the
                # same parse work it did before dismissal -- cost accounting is
                # unchanged, only the surfaced result set shrinks. Keyed on the
                # serialized identity so the suppression matches the object, not
                # the particular URL that re-mentioned it.
                if source_ref_identity_key(identity) in dismissed:
                    continue
                # First writer wins, and because the walk is backwards the
                # first writer IS the most recent mention -- so the newest
                # mention's URL (and any sub-path pin it carries) is the one
                # the chip links to.
                found[identity] = {
                    "provider": ref.provider,
                    "number": ref.number,
                    "url": ref.url,
                    "kind": ref.kind,
                    "label": source_ref_label(ref),
                    # The serialized identity travels to the client so an unlink
                    # affordance can name this exact object back to the DELETE
                    # endpoint without the client having to re-parse the URL. It
                    # is the SAME key the dismissed-set filter above tests, so a
                    # round-trip through the wire cannot drift from what the
                    # backend suppresses.
                    "identity": source_ref_identity_key(identity),
                }
                # A self-managed GitLab's relative URL root is in ``url`` but not
                # in the project path, so the chip strip is told which part it is.
                url_root = hosts._gitlab_url_root(ref.host) if ref.provider == "gitlab" else ""
                if url_root:
                    found[identity]["urlRoot"] = url_root.strip("/")

        links = list(found.values())
        slot._source_links_cache = (cache_key, links)
        return links

    @staticmethod
    def to_dict(
        slot: Any,
        *,
        include_check_status: bool,
        source_links: list[dict],
        prompt_roles: frozenset[str],
        transient_roles: frozenset[str],
        redact: Callable[[str], str],
        parse_options: Callable[[str], list[str]],
        strip_options: Callable[[str], str],
        parse_cls_meta: Callable[[str], dict | None],
        is_turn_interrupted: Callable[[list[dict]], bool],
        holds_conversation: Callable[..., bool],
        is_interruption_stale: Callable[[list[dict], float], bool],
        newest_error_is_sign_in: Callable[[list[dict]], bool],
        is_system_notice: Callable[[str, dict], bool],
        latest_transcript_ts: Callable[..., str | None],
        last_message_preview: Callable[[str], str],
        resolve_effective_agent: Callable[[str, str | None], str],
        budget_source_links: Callable[[list[dict]], list[dict]],
        project_source_links: Callable[[list[dict], bool], list[dict]],
        # The row's chips already projected for this audience (the bare
        # audience's memo); ``None`` projects ``source_links`` here.
        source_links_projected: list[dict] | None = None,
        coordinator_pending: Sequence[dict] = (),
        needs_full_chat: bool = False,
    ) -> dict:
        """Serialize the ordered public slot summary without owning slot state.

        ``coordinator_pending`` is the list of live ``ApprovalCoordinator``
        records whose ``slot`` is this slot -- a sub-agent spawn gate or a tool
        approval raised inside a running sub-agent. Their futures live on the
        state-level registry, not on ``slot._approval_futures``, so without this
        input the slot reads as idle while its owner is parked on an approval.
        Oldest first.

        ``needs_full_chat`` is the slot's answer from ``full_chat_waits``: a change
        card, guide offer or browser ask waits on the person, read from the stores
        that own them.
        """
        # Local import avoids the state -> slot_projection -> chat_utils -> state
        # cycle at module import time. Module import (not from-import) avoids
        # the _handle_fromlist __path__ probe on the facade per slot.
        import kiro_crew.dashboard.chat_utils as _cu

        chunk_generation = _cu.chunk_generation

        rows = summary_rows(slot)
        summary = memo_row_summary(
            slot,
            rows,
            lambda scanned: summarize_rows(
                scanned,
                transient_roles=transient_roles,
                redact=redact,
                parse_options=parse_options,
                strip_options=strip_options,
                is_system_notice=is_system_notice,
                last_message_preview=last_message_preview,
                retry_kind=_cu.TRANSIENT_RETRY_KIND,
            ),
        )
        last_ts = summary.last_ts
        last_msg = summary.last_msg
        has_options = summary.has_options
        options_ts = summary.options_ts
        prompt_preview = summary.prompt_preview
        last_conv_role = summary.last_conv_role
        last_activity_ts = summary.last_activity_ts
        last_agent_ts = summary.last_agent_ts

        # An options ending older than the cutoff does not count as waiting.
        # `has_options` feeds the Waiting lane and the Needs-you list, and
        # nothing else lets a finished session leave them. `options` and
        # `options_ts` stay, so the reply itself is unchanged.
        if has_options and options_ending_is_stale(options_ts, time.time()):
            has_options = False

        # A send queued behind a busy turn is user input with no transcript row
        # yet. The dashboard bumps `last_activity_ts` on `queue_push`, so the
        # snapshot folds the same instant in, or the next frame would undo it.
        # `latest_transcript_ts` compares instants, not text.
        queued_activity_ts = slot._last_enqueue_ts if slot._queue else ""
        if queued_activity_ts:
            last_activity_ts = (
                latest_transcript_ts(last_activity_ts, queued_activity_ts) or last_activity_ts
            )

        slot_pending = any(not future.done() for future in slot._approval_futures.values())
        pending_approval = slot_pending or bool(coordinator_pending)
        # ``turn_in_flight``: the slot's own ``running`` (a task, or a send's
        # reservation before its task is published) or the linked session's
        # lease. A reserved first turn's trailing user row is therefore a turn
        # on its way, not one a restart cut off.
        in_flight = turn_in_flight(slot)
        # Kept on the slot and never put on this row, which apps and the Crew API read too:
        # the owner's views of the list stamp it (``run_yourself_fence.with_handed_commands``).
        slot._run_yourself_ts = None if in_flight else summary.run_yourself_ts
        # A turn with no task here (running only on the linked session, or
        # reserved and not yet dispatched) has no number: the generation is
        # bumped when the task lands, so the row would name the slot's LAST
        # dashboard turn, as the slot detail does. The open pane already saw
        # that turn end, so naming it would read as a stale running row and
        # the pane would stay idle -- no Stop, and Resume offered on a reply
        # still being written.
        turn_pin = _running_turn_pin(slot)
        turn_identity: dict[str, object] = (
            {}
            if in_flight and not slot.turn_running
            else {"turn": slot._turn_generation, "turn_gen": chunk_generation()}
        )
        # At rest, the newest durable row that is not a boot's Trust row: the list
        # orders the chat by this, and that row is nobody's turn. A chat whose only
        # rows are a boot's (Trust picked before its first message) is ordered by
        # its creation: an empty value would send the dashboard on to ``last_ts``,
        # which is that row. A chat with no row at all stays empty here, as before.
        last_turn_ts = summary.last_written_ts or (slot.created_at if last_ts else "")
        fabric_on = runtime_fabric_on()
        if fabric_on:
            from kiro_crew.dashboard import slot_row_memo_fabric  # noqa: PLC0415 -- on only
        if in_flight:
            if fabric_on:
                prompt_ts = slot_row_memo_fabric.prompt_ts(slot, rows, prompt_roles)
            else:
                prompt_ts = next(
                    (
                        message.get("ts") or ""
                        for message in reversed(rows)
                        if message.get("role") in prompt_roles
                    ),
                    "",
                )
            queued_ts = slot._last_enqueue_ts if slot._queue else ""
            last_turn_ts = prompt_ts
            if queued_ts:
                last_turn_ts = latest_transcript_ts(prompt_ts, queued_ts) or queued_ts

        waiting_for_input = (
            not in_flight
            and not has_options
            and not pending_approval
            and bool(rows)
            and last_conv_role == "assistant"
        )
        # Gap 8: a workflow parked on a person counts as needs-input too, so the
        # chat's sidebar line, status and the needs-you filter fire for it — not
        # only for the chat's own ``ask_question`` hold.
        needs_input = bool(slot._question_pending) or kas_slot_needs_person(
            str(getattr(slot, "key", "") or "")
        )
        if fabric_on:
            cut_end = None if in_flight else slot_row_memo_fabric.cut_turn_end(slot, rows)
        else:
            cut_end = None if in_flight else cut_turn_end(rows)
        interrupted = not in_flight and (cut_end is not None or is_turn_interrupted(rows))
        # Whether the choices are a finished wake-up's, asked after the turn that was cut:
        # they still wait (`_offered`, `offeredReplyOptions`), as `live_choice` says too.
        interrupted_below_wakes = (
            cut_end is not None
            and not is_turn_interrupted(rows)
            and not offered_above_cut(rows, cut_end, options_ts)
        )
        # Still `interrupted` for the row and the composer; only the bulk Resume
        # leaves it out (the sidebar's count and `collect_interrupted_idle`). A wake-up
        # after the cut turn, failed or not, is no use of the chat: the cut turn's age counts.
        interrupted_stale = interrupted and is_interruption_stale(rows[:cut_end], time.time())
        # The row then names the sign-in first, as the composer's hint does.
        interrupted_by_sign_in = interrupted and newest_error_is_sign_in(rows)

        # A slot-registry future's fields come from its transcript row; a coordinator
        # approval writes no row, so its record is read instead. Native cards first, and
        # each kind oldest first: the first one stays the one a single-card surface shows
        # until it is answered, so no later request takes its place under a pointer.
        open_cards = _open_native_cards(slot, rows, redact, parse_cls_meta) if slot_pending else []
        open_cards += [_coordinator_card(record, redact) for record in coordinator_pending]
        pending_approval_info: dict[str, Any] | None = open_cards[0] if open_cards else None
        if pending_approval_info is not None and len(open_cards) > 1:
            # Inside the first one, so a slot frame replaces them together. ``card`` is
            # for the slot's own page, which draws only the first from here.
            pending_approval_info["more"] = [
                {name: value for name, value in card.items() if name != "card"}
                for card in open_cards[1:]
            ]

        if fabric_on:
            durable_rows = slot_row_memo_fabric.durable_rows(slot, rows, transient_roles)
        else:
            durable_rows = sum(1 for message in rows if message.get("role") not in transient_roles)
        title, crew_mode_agent = memo_redacted(
            slot,
            (slot.display_title, getattr(slot, "crew_mode_agent", "") or ""),
            redact,
        )
        return {
            "key": slot.key,
            "title": title,
            "agent": slot.agent,
            "agent_kind": getattr(slot, "agent_kind", ""),
            # The agent Crew Mode turned on with, "" when it never did
            # (``crew_mode.stamp_rows`` and the dashboard's ``runsCrewMode`` read it).
            "crew_mode_agent": crew_mode_agent,
            "effective_agent": resolve_effective_agent(slot.agent, slot.project or None),
            "model": slot.model,
            # Whether this session's turns ask Jev which model tier to run on
            # (the picker's "Auto (decision model)" entry). Shipped on every slot, not only
            # the routed ones, so the picker branches on a field that is always
            # present: an absent key and "the owner picked a model by hand" would
            # otherwise be the same reading, and a stale client would show a
            # routed session as pinned.
            "jev_route": bool(getattr(slot, "jev_route", False)),
            # The backend's own withhold verdict for `model`: true = the account
            # cannot run the pin (this session is on the backend default), false
            # = it can, null = not known yet. Carried so the frontend reads the
            # answer instead of inferring it from whether the pin appears in
            # `GET /api/models` -- a list every unrelated filter (deprecation,
            # curation) narrows, which would silently turn those filters into
            # entitlement signals. DISPLAY only; never a write source.
            "model_withheld": slot.model_withheld,
            # The model the live session actually resolved to, so a slot that
            # inherits (no pin, or a withheld one) can be NAMED rather than
            # shown as "auto". "" = not known. DISPLAY only, like the verdict
            # above: never a write source.
            "served_model": slot.served_model,
            # The model an engine promotion moved this slot's session onto for
            # the rest of it ("" = none, or a reset is armed, so the next turn
            # starts fresh): while `served_model` still equals it, an inheriting
            # slot's chip names it. DISPLAY only.
            "engine_promoted_model": (
                "" if slot._pending_reset_history_key else slot._engine_promoted_model
            ),
            "reasoning_effort": slot.reasoning_effort,
            "mode": slot.mode,
            # An app's mode lists as plain while the app may not hide it.
            "surface": listed_surface(slot.mode),
            "workspace": slot.workspace,
            "project": slot.project,
            # Relay-archive marker. Shipped on every slot so the frontend can
            # branch on a field that is always present: an absent key and "runs
            # locally" would be the same reading. The binding's third field,
            # `remote_slot`, is NOT projected: it is the PEER's slot key, and
            # shipping it to a browser buys nothing.
            "executor": slot.executor,
            "instance_id": slot.instance_id,
            # A cron run's transcript reopened read-only (``relay_archive``):
            # the client hides the reply actions as it does for a relay archive.
            "cron_run_read_only": is_cron_run_read_only(slot),
            "row_identity": resolved_row_identity(slot),
            "artifact": slot._artifact,
            # Durable rows only, like ``last_ts``: the save path keeps no other row.
            "messages": durable_rows,
            # The greeting the welcome page draws while the chat has no row (an
            # unstarted chat writes none, ``agent_welcome``); "" from the first
            # row on, when the transcript's welcome row carries it.
            "welcome_message": "" if durable_rows else redact(welcome_preview(slot)),
            # A turn waiting in fair admission is still in flight, so Stop
            # stays available; ``admission_queued`` says it has not started.
            "running": in_flight,
            "admission_queued": _admission_queued(slot.key),
            "admission_work_id": _admission_work_id(slot.key),
            "admission_queue_ids": _admission_queue_ids(slot.key),
            "admission_row_mid": _admission_row_mid(slot.key),
            # The same for a turn waiting for a background-turn permit
            # (``DashboardState.run_background_turn``).
            "background_queued": bool(getattr(slot, "_background_waits", 0)),
            # Epoch seconds the running run started (the stamp its final
            # ``chat_done`` measures ``run_seconds`` from); null while no turn is
            # in flight or the run has no stamp.
            "run_started_ts": _run_started_ts(slot) if in_flight else None,
            # Epoch seconds the running turn started, for the chat's live clock: a
            # loop's wake turn counts from its own start, not its run's. Null while
            # no turn task runs here: a send's reservation, or a finished task the
            # slot still holds.
            "turn_started_ts": _turn_started_ts(slot) if slot.turn_running else None,
            # A loop wake is opening this running turn and its row is not in the
            # transcript yet: a structured monitor writes that row only once the
            # runner accepts the turn. Rides the same frame as `running`, so a
            # reader can tell the wake from a turn the user started before the
            # row lands.
            "wake_starting": bool(
                slot.turn_running and getattr(slot, "_wake_starting_task", None) is slot.task
            ),
            # The running turn still waits for its agent session, whose start is slow
            # (``slot_preparing.slow_start_shown``). Display only.
            "session_starting": bool(
                slot.turn_running and getattr(slot, "_session_starting", False)
            ),
            **turn_identity,
            # The directory the running turn's process works in, which a
            # mid-reply pick does not move (``project`` follows the pick). Null
            # when no dashboard turn runs or it has not claimed its session yet.
            "turn_project": turn_pin[0] if turn_pin else None,
            "turn_project_fallback": bool(turn_pin and turn_pin[1]),
            # An automatic compaction in flight on this session. Separate from
            # `running` because it is NOT a dashboard turn: the composer reads
            # idle while it holds the session, which without this field looks
            # like a stall worth pressing Stop on.
            "compacting": bool(getattr(slot, "_compacting", False)),
            # A background assistant message is being prepared outside any
            # turn (``slot_preparing``). Separate from `running` for the same
            # reason as `compacting`: it must not make the slot look busy to
            # sends or queueing, only show the chat's working indicator.
            "preparing": is_preparing(slot),
            # What is being prepared, built by the gateway, and the language
            # it is written in. A client whose UI language differs, or a ""
            # caption, shows its own generic caption.
            "preparing_text": preparing_caption(slot)[0],
            "preparing_lang": preparing_caption(slot)[1],
            # A cooperative Stop was declined moments ago (the session was
            # compacting) and the next press escalates to a force stop. Read
            # with the same window the stop route uses, so the button's hint and
            # the backend's answer cannot disagree.
            "stop_declined": stop_declined_armed(slot),
            "queue_depth": slot.queue_depth,
            # Of those, the restored cards no drain starts on its own: they wait
            # for the person, so "is work coming?" readers do not count them.
            "queue_held_depth": sum(1 for item in slot._queue if is_held_queue_entry(item)),
            "stopping": slot._stopping,
            "pending_approval": pending_approval,
            "pending_approval_info": pending_approval_info,
            "last_activity_ts": last_activity_ts,
            "last_agent_ts": last_agent_ts,
            # The newest row that badges this chat when no window saw it, by the live per-mode rule.
            "unread_ts": (
                (last_agent_ts if pending_approval or needs_input else summary.last_reply_ts)
                if slot.mode == "member"
                else summary.last_unread_ts
            ),
            "unread_failed": slot.mode != "member" and summary.unread_failed,
            "waiting_for_input": waiting_for_input,
            # Who wrote the newest message of the chat's conversation: ``user``,
            # ``assistant`` or ``""`` before either did. The Crew API chat list reads it.
            "last_conv_role": last_conv_role,
            "needs_input": needs_input,
            # A change card, guide offer or browser ask: ChatEmbed cannot draw them.
            "needs_full_chat": bool(needs_full_chat),
            "interrupted": interrupted,
            # ``_has_conversation``'s answer on the rows this row reads: the
            # composer offers Continue from it when the rows it loaded hold no floor.
            "has_conversation": holds_conversation(
                rows,
                older_rows=bool(
                    getattr(slot, "_disk_older_count", 0)
                    or getattr(slot, "_disk_older_durable_count", 0)
                ),
            ),
            "interrupted_stale": interrupted_stale,
            "interrupted_by_sign_in": interrupted_by_sign_in,
            "interrupted_below_wakes": interrupted_below_wakes,
            "stop_state": slot._stop_state,
            "wait_state": slot._wait_state,
            "created": slot.created_at,
            # The slot object's never-persisted id: a failed close's restore keeps
            # it, a reopen under the same key builds a new object with a new one.
            "incarnation": slot._dashboard_card_identity,
            "last_ts": last_ts,
            "last_turn_ts": last_turn_ts,
            "last_message": last_msg,
            "source_links": (
                source_links_projected
                if source_links_projected is not None
                else project_source_links(budget_source_links(source_links), include_check_status)
            ),
            "source_links_total": len(source_links),
            "todo": slot.todo_payload(),
            # The session's OWN MCP report, deliberately alongside "todo" rather
            # than merged into any host-level MCP payload: /api/mcp/active and
            # /api/mcp/probe answer questions about the host, this answers one
            # about this session, and conflating them is what let a dashboard
            # look like it had confirmed a server the session never mounted.
            # The panel's copy: a named start failure's row text and detail.
            "mcp_report": slot.mcp_report_panel_payload(),
            "has_options": has_options,
            "options_ts": options_ts,
            "options": list(summary.options),
            "prompt_preview": prompt_preview,
            "trust": slot._trust,
            "trust_scope": live_trust_scope(slot),
            "trust_reads": slot._trust_reads,
            # The chat's own YOLO (``chat_yolo``): -1 until shutdown, 0 when off.
            "chat_yolo_remaining_secs": chat_yolo_remaining(slot),
            "mode_own_pick": slot._mode_own_pick,
            "trusted_patterns_count": len(slot._trusted_patterns),
            "slack_linked": slot._slack_linked,
            "slack_channel": slot._slack_channel,
            "slack_thread_ts": slot._slack_thread_ts,
            "folder_id": slot.folder_id,
            "pinned": slot.pinned,
            "mutes_opened": slot.mutes_opened,
            "muted": slot.muted,
            "source_links_off": slot.source_links_off,
            "tags": list(slot.tags),
            "tags_revision": getattr(slot, "tags_revision", ""),
            "color_index": slot.color_index,
            "color_hex": slot.color_hex,
            "color_theme": slot.color_theme,
            "theme_consent": slot.theme_consent,
            "theme_consent_sha": slot.theme_consent_sha,
            "memory_mode": slot.memory_mode,
            "forked_from": slot.forked_from,
            "fork_point_mid": slot.fork_point_mid,
            "fork_point_ts": slot.fork_point_ts,
            "fork_direction": slot.fork_direction,
            "linked_session_key": slot.linked_session_key,
            # The transcript's session key, the one ``/api/chat/resume`` reads.
            # Derived here, by the one rule (``slot_history_key``), because the
            # client cannot rebuild it: an unbound channel-born slot has no
            # ``linked_session_key`` and no origin link, yet its transcript is
            # the channel's, not ``dashboard:<key>``. Reopen-closed-session
            # resumes by this key.
            "history_key": _history_key(slot),
            "app": slot._app,
            "origin": slot._origin,
            # Creator attribution: the slot key of the session that asked for
            # this one via the session-control create verb ("" for a person's
            # own tab, a fork, a restore). Written at birth and rehydrated, so
            # it is the one durable link from a crew member's DM thread to the
            # workers it drives -- the Crew Members drawer filters the live
            # ``slots`` frames on it. A member caller is ownership-fenced to the
            # slots it created (``authorize_target``), so created == driven.
            "created_by": getattr(slot, "_created_by", ""),
            # Whether THIS gateway process stamped ``created_by`` at mint, as
            # opposed to rehydrating it from the transcript. The field above is
            # restored from a metadata line an agent's file tools can edit, so on
            # its own it is a claim; this says whether it is the gateway's own
            # witness. Carried onto the row because the one reader that DECIDES
            # on it -- the sidebar's lineage join -- gets rows and no slots, and
            # a join that trusted the claim alone would nest a session under
            # whoever a transcript happened to name.
            "lineage_minted": bool(getattr(slot, "_lineage_minted", False)),
            # The open tab the host owner named as this one's parent, only when THIS
            # process set it at mint (``_nest_minted``); "" otherwise, including for a
            # value read back from the metadata line. The lineage join nests the row
            # there for display (``nest_parent``).
            "nest_parent": witnessed_nest_parent(slot),
            # Shared Crew creator (``shared_crew.attribution``), public shape:
            # no issuer or subject. Legacy and unstamped slots read as Unknown.
            "attribution": public_attribution_of_slot(slot),
            # Shared Crew participants (``shared_crew.participants``): the people
            # who have written here, creator first, then most recent. Display only.
            "participants": ordered_participants(slot),
            # How many the list's cap dropped; the row's "+N" counts them too.
            "participants_dropped": participants_dropped(slot),
            # A code-channel conductor's workers at a glance, for the sidebar row:
            # ``{"state", "label", "counts"}`` (see ``board.model.work_aggregate``),
            # or ``None`` for every other session. Counts and fixed words only.
            "work_aggregate": getattr(slot, "_work_aggregate", None),
        }


def _tray_marks(
    asked: Any, marks: Mapping[str, Any], redact: Callable[[str], str]
) -> dict[str, str]:
    """What the decision tray's card needs beyond the chat's own: when the request was made,
    whether it is a shell call, and the tool's trusted identity, which is not its title
    (that one can be the model's). A coordinator record does not say if it is a shell call,
    nor if its input is whole.

    Nothing while the decision cards preview is off, so the card is unchanged then.
    """
    from kiro_crew.dashboard.decision_cards_gate import enabled  # circular

    if not enabled():
        return {}
    if isinstance(asked, (int, float)):
        asked = datetime.fromtimestamp(asked, UTC).isoformat()
    out = {"asked_at": str(asked or "")}
    for field in ("is_shell", "tool_name", "mcp_server", "picture", "input_whole"):
        if marks.get(field):
            out[field] = redact(str(marks[field]))
    return out


def _open_native_cards(
    slot: Any,
    rows: Sequence[dict],
    redact: Callable[[str], str],
    parse_cls_meta: Callable[[str], dict | None],
) -> list[dict[str, Any]]:
    """The slot's own approval cards that still wait, oldest first, in the wire shape.

    Only a row whose future is live counts: a stale unresolved row from an earlier turn
    describes nothing. A request id can recur, so its newest row is the one read.
    """
    from kiro_crew.dashboard.deferred_approvals import open_card_rows  # circular

    cards: list[dict[str, Any]] = []
    seen: set[str] = set()
    # An open card's own row answers for one that has left the window.
    for message in chain(reversed(rows), reversed(open_card_rows(slot))):
        if message.get("role") != "permission":
            continue
        meta = parse_cls_meta(message.get("cls") or "") or {}
        if meta.get("resolved"):
            continue
        request_id = meta.get("approval_id", meta.get("request_id", ""))
        if not isinstance(request_id, str) or request_id in seen:
            continue
        future = slot._approval_futures.get(request_id)
        if future is None or future.done():
            continue
        request_mid = slot.approval_instance(request_id, message)
        if not request_mid:
            continue
        seen.add(request_id)
        card: dict[str, Any] = {
            "origin": "native",
            "tool": redact(message.get("content") or ""),
            "tool_input": redact(meta.get("tool_input", "")),
            "tool_kind": redact(meta.get("tool_kind", "")),
            "request_id": redact(request_id),
            "request_mid": request_mid,
        }
        if meta.get("tool_purpose"):
            card["tool_purpose"] = redact(meta["tool_purpose"])
        # Whether the card's "trust" decision is grantable for this request
        # (the slot approve route's own proof), so a card that relays it
        # (the Crew Mode conductor's approval card) offers Trust only then.
        if str(meta.get("trust_grantable") or "") == "1":
            card["trust_grantable"] = "1"
        card.update(_card_marks(meta, redact))
        card.update(_tray_marks(message.get("ts"), meta, redact))
        if meta.get("outlives_turn") == "1":
            # Its row can be older than the page a client loads: the composer then
            # draws the card from here, so it needs every field the row has.
            card["card"] = {
                name: redact(value) for name, value in meta.items() if isinstance(value, str)
            }
        cards.append(card)
    cards.reverse()
    return cards


def _coordinator_card(record: Mapping[str, Any], redact: Callable[[str], str]) -> dict[str, Any]:
    """One ``ApprovalCoordinator`` record in the same wire shape.

    Its fields were redacted at registration; the redact here keeps both kinds on one
    contract.
    """
    approval_id = str(record.get("id") or "")
    card: dict[str, Any] = {
        "origin": "coordinator",
        "tool": redact(str(record.get("tool") or "")),
        "tool_input": redact(str(record.get("tool_input") or "")),
        "tool_kind": "spawn" if approval_id.startswith("spawn:") else "",
        "request_id": redact(approval_id),
        # Names THIS record (the id can recur), so a card that relays it
        # (the Crew Mode conductor's approval card) pins its decision.
        "request_instance": str(record.get("instance") or ""),
    }
    card.update(_card_marks(record, redact))
    card.update(_tray_marks(record.get("ts"), record, redact))
    if record.get("tool_purpose"):
        # Import after state initialization: chat_utils itself imports state.
        from kiro_crew.dashboard.chat_utils import _MAX_TOOL_PURPOSE, _redact_tool_field

        # Redact the full source before the display cap. Native metadata
        # is already capped upstream; recapping would split its notice.
        card["tool_purpose"] = _redact_tool_field(
            redact(str(record["tool_purpose"])), limit=_MAX_TOOL_PURPOSE
        )
    return card


def chat_yolo_remaining(slot: Any) -> int:
    """Seconds left on *slot*'s own YOLO where it reaches the chat; 0 when it does not."""
    from kiro_crew.dashboard import chat_yolo
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key
    from kiro_crew.dashboard.deny_override import slot_takes_chat_mode

    try:
        if not slot_takes_chat_mode(slot):
            return 0
        return chat_yolo.remaining_secs(effective_session_key(slot))
    except Exception:
        return 0
