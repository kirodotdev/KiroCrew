"""Delivery of a user message into a chat slot, independent of the caller.

The interesting cases are all in the bookkeeping: a mid-turn steer has to be
registered before the RPC suspends, the transcript segment has to be cut at the
steer boundary, and a steer the live client refuses must fall through to the
queue rather than vanish. Held here rather than inside the route handler so the
bookkeeping can be tested against a slot directly, without an HTTP request, and
so a second delivery caller inherits it rather than growing a second copy that
drifts until a message is silently dropped.

The helpers own that bookkeeping and nothing else — no HTTP, no request parsing,
no response shaping — so a caller layers its own authorization and response
format on top.
"""

from __future__ import annotations

import asyncio
import logging
import re
import uuid
import weakref
from collections.abc import Callable
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from kiro_crew.config import live
from kiro_crew.dashboard import crew_api_chat_stream
from kiro_crew.dashboard.background_tasks import creator_vouches
from kiro_crew.dashboard.chat_delivery_meta import (  # noqa: F401 -- callers' import path
    ATTACHMENT_LIST_MAX_ITEMS,
    ATTACHMENT_PATH_MAX_LEN,
    KNOWLEDGE_ENVELOPE_MAX_LEN,
    KNOWLEDGE_ENVELOPE_META_KEY,
    KNOWLEDGE_HASH_MAX_LEN,
    QUOTE_FIELD_MAX_LEN,
    QUOTE_META_KEY,
    QUOTE_ROLES,
    QUOTE_TEXT_MAX_LEN,
    attachment_meta,
    knowledge_meta,
    quote_meta,
)
from kiro_crew.dashboard.chat_delivery_turn_probes import (
    _engine_has_no_prompt,
    _native_turn_running,
    hold_until_prompt_in_flight,
)
from kiro_crew.dashboard.chat_paste_meta import PASTES_META_KEY, paste_meta
from kiro_crew.dashboard.chat_utils import (
    COMPOSER_SEND_META,
    STEER_POSSIBLY_DELIVERED_META,
    _redact_for_display,
)
from kiro_crew.dashboard.chat_utils_injected_rows import (
    AUTOMATION_STEER_META,
    AUTOMATION_STEER_WIRE_KEY,
    TEXT_INJECTED_META_KEY,
    WIRE_AUTOMATION_META_KEY,
    queue_card_meta,
)
from kiro_crew.dashboard.deny_override import (
    OUTSIDE_TEXT_META_KEY,
    another_persons,
    is_teammate_session,
    note_steer,
    teammate_steer_keeps_rights,
)
from kiro_crew.dashboard.slot_queue_repository import (
    LIVE_SENDER_KEY,
    PUT_BACK_KEY,
    RESTORED_QUEUE_KEY,
    is_held_queue_entry,
    refused_durable_ids,
    warn_if_not_durable,
)
from kiro_crew.dashboard.steer_supersedes_approval import reject_approvals_superseded_by_steer
from kiro_crew.dashboard.steer_wire_origin import steer_origin_kwargs  # noqa: F401
from kiro_crew.history import HUMAN_TURN_META_KEY
from kiro_crew.history_schema import (  # noqa: F401 -- the steer lifecycle's import path
    DELAYED_DELIVERY_META_KEY,
    STEER_STATE_RETRACTED,
    first_run_provenance_marks,
    is_retracted_steer_row,
)
from kiro_crew.security import redact_credentials, redact_exfiltration_urls
from kiro_crew.shared_crew import turn_sender
from kiro_crew.shared_crew.attribution import author_stamp, message_author
from kiro_crew.shared_crew.contracts import MESSAGE_AUTHOR_META_KEY
from kiro_crew.shared_crew.turn_sender import merge as merge_senders
from kiro_crew.slack.turn_requester import forget_turn_requester

if TYPE_CHECKING:  # pragma: no cover - typing only
    from kiro_crew.dashboard.state import DashboardState, _ChatSlot
    from kiro_crew.shared_crew.turn_sender import Senders

logger = logging.getLogger(__name__)

# Outcomes of :func:`steer_into_running_turn`.
#
# REQUEUED: teardown moved the text to the queue; it will run. DISCARDED: the
# registration vanished mid-RPC with nothing running it (a Force Stop, or the user
# cancelled its requeued card); a person stopped it, so an unattended caller drops it.
STEER_STEERED = "steered"
STEER_REQUEUED = "requeued"
STEER_UNAVAILABLE = "unavailable"
STEER_DISCARDED = "discarded"

# Lifecycle of a mid-turn steer as recorded on the persisted transcript row, in
# `meta["steerState"]`. These are three DIFFERENT facts and the row must not
# claim one while holding another:
#
#   written  -- the bytes reached the backend process and `steer()` returned. The
#              backend may answer `steering_queued`, which says only that it
#              accepted the message, NOT that the running turn took it.
#   consumed -- the backend echoed `steering_consumed` and the running turn
#              incorporated the message. This is the ONLY state that proves the
#              in-flight generation was actually redirected.
#   requeued -- the turn ended with no consumption echo, so the teardown moved the
#              message to the queue and it runs as its own turn.
#   superseded -- that own turn has written its row, so this one is not drawn.
#
# A steer can only be injected at a model-inference boundary, so a turn that is
# streaming text without dispatching a tool may never reach one before it ends
# (see `AcpSessionHandle.last_steer_monotonic`). That path is `written` followed
# by `requeued` and never touches `consumed`: such a row must not render as a
# successful injection.
STEER_STATE_WRITTEN = "written"
STEER_STATE_CONSUMED = "consumed"
STEER_STATE_REQUEUED = "requeued"
# The fourth state, `STEER_STATE_RETRACTED`, is reached only from `written`: the
# person took the steer back before the turn read it (`dashboard/steer_retract.py`).
# The row stays, so the transcript keeps its place, and says what became of the
# text. It is spelled in `history_schema`, beside the human-turn marker, because
# readers outside the dashboard step past such a row too.
# Row meta: this `written` steer can be taken back. Stamped only where the take-back
# works -- the session's own human typed it into the composer, and the running
# harness can drop a steer its turn has not read -- so the dashboard draws the
# controls from the row alone.
STEER_RETRACTABLE_META = "steerRetract"
# A requeued row whose own turn has since written a fresh row with the same text:
# the transcript keeps it, the client does not draw it again.
STEER_STATE_SUPERSEDED = "superseded"

# Upper bound on a client-minted ``meta.sendId`` accepted into the steer path.
# Client mints are ~17 chars; the bound exists because the value is raw client
# input that gets persisted into slot history and broadcast to every tab.
SEND_ID_MAX_LEN = 128

# Slots rarely have more than a handful pending; 32 leaves generous burst headroom.
MAX_PENDING_STEERS = 32

# The accepted send-id alphabet. Client mints are ``s-<base36>-<base36>``; the
# allowlist is deliberately a little wider (URL-safe id charset) so a future
# client id shape does not silently lose reconciliation, while still excluding
# every separator a structured secret needs (``/ + = .`` — base64 padding, JWT
# dots, path-shaped tokens).
_SEND_ID_RE = re.compile(rf"^[A-Za-z0-9_-]{{1,{SEND_ID_MAX_LEN}}}$")


# The short display label a scripted ``POST /api/chat`` may carry (``banner`` in
# the body). It rides on the user row's meta; the row's ``content`` and the turn's
# input stay the full message. Bounded and redacted by ``normalize_banner``, the
# monitor-loop banner's validator, so the two labels share one cap.
CHAT_BANNER_META_KEY = "banner"


def banner_meta(meta: object) -> dict[str, str]:
    """``{"banner": ...}`` for a queue entry's label when it is usable, else ``{}``.

    A restored queue file is hand-editable, so the label goes through the send
    handler's validator again: the same cap and credential redaction, and a
    label it rejects is dropped.
    """
    # Deferred: autonudge_authz pulls in the autonudge service at import time.
    from kiro_crew.autonudge_authz import normalize_banner

    value = meta.get(CHAT_BANNER_META_KEY) if isinstance(meta, dict) else None
    if not isinstance(value, str):
        return {}
    banner, error = normalize_banner(value, absent_ok=True)
    return {CHAT_BANNER_META_KEY: banner} if banner and error is None else {}


def normalize_send_id(value: object) -> str | None:
    """Return *value* when it is a usable client send-correlation id, else None.

    Deny-by-default over raw client input, in two gates:

    1. Shape: a non-empty string in the id alphabet within ``SEND_ID_MAX_LEN``.
    2. Content: the canonical credential scan (``redact_credentials``) finds
       nothing. The alphabet alone cannot exclude bare alphanumeric key shapes
       (an AWS access-key id, a ``ghp_`` token), and this value is persisted
       into slot history and broadcast on ``steer_push`` WITHOUT the outbound
       redaction the message text goes through — so anything the scanner would
       redact is refused outright here instead.

    A failing value is treated as ABSENT (the old-client shape), never
    truncated or redacted-in-place — a rewritten id would silently mismatch the
    client's copy and defeat the reconciliation it exists for. Lives here, with
    the sink that persists and broadcasts the value, so every caller inherits
    both gates.
    """
    if not isinstance(value, str) or not _SEND_ID_RE.fullmatch(value):
        return None
    cleaned, _warnings = redact_credentials(value)
    if cleaned != value:
        return None
    return value


def sanitize_outbound(text: str) -> str:
    """Return *text* with credentials and exfiltration URLs stripped.

    The single sanitization chain every delivery path uses before a message is
    persisted or broadcast: raw content must never reach an external surface.
    """
    sanitized, _ = redact_exfiltration_urls(text)
    sanitized, _ = redact_credentials(sanitized)
    return sanitized


def queued_text_for_display(text: str, *, user_origin: bool) -> str:
    """The form a queued or steered message is shown in.

    The session's own human sees their words as typed, which is the rule an
    ordinary send already follows: ``chat_persistence`` stores and serves a
    ``role == "user"`` row unredacted on both the write and the read path, and
    that row reaches every surface allowed to read the slot, apps holding a
    slot scope included. Text waiting in the queue, or steered into a running
    turn, is the same text from the same author, so its card and its cancel
    restore reach those same surfaces in the same form. This helper is the one
    decision for both: the drain
    (``chat_runner._start_next_queued_turn``), rewind and edit-resend route the
    owner's own text through it, so the pending card and the delivery the model
    and the saved row receive carry the identical form by construction.

    Anything else -- a ``session_send`` peer, an app's own message, a channel --
    is not the session's own human and keeps the full display redaction. An app
    route that relays text the human typed in the app's UI (spec builder's
    message route, for one) stamps it as user origin and shows it as typed, the
    same as the composer. ``user_origin``
    defaults to nothing here on purpose: every caller states it, so a new caller
    cannot get the unredacted form by omission.
    """
    return text if user_origin else _redact_for_display(text)


def queue_entry_is_user_origin(item: dict[str, Any] | None) -> bool:
    """Whether a queue entry was typed by the session's own human in the dashboard.

    ``_directive_user_origin`` alone does not say that: a message from an
    allowed user in a linked Slack channel carries it TOGETHER with
    ``_directive_channel_origin``, and that author is not the dashboard's
    reader. So the entry must carry the user stamp and not the channel one.
    It must also carry no producer ``kind``: a recovery requeue
    (``chat_turn.turn_ledgers._queue_recovery``) inherits the turn's user stamp, yet its
    text is host-built from tool titles and command input, so it is not what
    the human typed.
    An entry without the user stamp (a peer, an app's own message, or one restored from disk,
    where neither stamp is kept) is not the human's and stays redacted.
    """
    return bool(
        item
        and item.get("_directive_user_origin")
        and not item.get("_directive_channel_origin")
        and not item.get("kind")
    )


def _row_has_delivery_id(slot: Any, delivery_id: str) -> bool:
    """Whether a durable row already carries *delivery_id* in its meta.

    The drain unions every consumed queue entry's meta onto the row it appends, so
    this is true exactly when the requeue-then-drain path already persisted this
    delivery — including when the row merged several queued messages together, where
    no content comparison would match.
    """
    for m in reversed(slot.messages):
        meta = m.get("meta")
        if not isinstance(meta, dict):
            continue
        if meta.get("steer_delivery_id") == delivery_id:
            return True
        # A merged row names every delivery it stands for, so membership — not
        # equality — is the question once the drain has folded messages together.
        many = meta.get("steer_delivery_ids")
        if isinstance(many, list) and delivery_id in many:
            return True
    return False


def _queued_entry_id(slot: Any, delivery_id: str) -> str:
    """The id of the QUEUE entry carrying *delivery_id* in its meta, or ``""``.

    Non-empty exactly when the turn's teardown requeued THIS steer: the requeue
    moves the id out of `_steer_delivery_ids` and into the new queue entry's meta.

    Identity rather than content, because a content count cannot tell this steer's
    requeue apart from an unrelated client queueing the same text in the same
    window -- and reading that as "mine was requeued" drops the transcript row for
    a steer the turn actually consumed.

    The entry's OWN id is returned rather than a bool because the crew log records
    which queue entry the text became, and the only id this coroutine could
    otherwise reach is the client's `sendId` -- a different namespace, minted by a
    different party, which no reader could join against the queue.
    """
    for item in slot._queue:
        meta = item.get("meta")
        if isinstance(meta, dict) and meta.get("steer_delivery_id") == delivery_id:
            return str(item.get("id") or "")
    return ""


def find_written_steer_row(
    slot: Any, message: str, siblings: list[str] | None = None, was: str = STEER_STATE_WRITTEN
) -> dict[str, Any] | None:
    """Return the persisted row for *message* still in the state *was*, or None.

    The lifecycle transitions need the row they are correcting, and the delivery
    id cannot supply it: the successful-steer path is terminal for that id and
    pops it (the map is keyed by message text and would otherwise hold one full
    message string per steer for the slot's lifetime).

    Returns None while this steer still has an entry in ``_steer_delivery_ids``:
    that entry lives from registration until the persisting tail pops it, so its
    presence means THIS steer has no row yet. Any `written` row matching the
    content at that moment belongs to an EARLIER steer -- for instance one whose
    turn was hard-killed, which clears the pending list without reaching either
    transition and truthfully leaves its row `written` forever. Patching it would
    mark a steer consumed that never was.

    Otherwise resolved by the row content plus a still-`written` state. The row
    holds this message as typed when the session's own human steered it, and the
    SANITIZED form when a peer did (``steer_into_running_turn``), so either
    spelling identifies it. SEVERAL rows can match, because those hard-killed rows
    stay `written` for the slot's life, so the tie is broken by asking how many
    LIVE steers could own one: *siblings* is the in-flight message list (the slot's
    pending steers by default; the requeue passes the batch it captured before
    clearing). When exactly one of them sanitizes to this target, the NEWEST match
    is unambiguously this steer's row and every older one is a dead row. The
    count is taken on the sanitized form for both spellings: it can only
    over-count, which leaves a row `written` rather than patching the wrong one.

    When two or more LIVE steers share the sanitized content, this returns None and
    the rows keep `written`. That is the residual redaction collision: the
    in-flight guard admits one steer per RAW text while a peer steer's row stores
    the SANITIZED text, so two peer steers differing only in credential material
    are both admitted with byte-identical rows -- the same injectivity loss
    ``steer_settle`` documents for its own keys. Understating a state is
    recoverable; claiming the wrong message was the one the turn consumed is not.
    Real identity for a pending steer is a separate refactor.
    """
    if message in getattr(slot, "_steer_delivery_ids", {}):
        # Registered but not yet persisted: this steer owns no row, so every
        # candidate below is somebody else's.
        return None
    target = sanitize_outbound(message)
    live = siblings if siblings is not None else getattr(slot, "_pending_steers", [])
    if sum(1 for p in live if sanitize_outbound(p) == target) > 1:
        logger.info(
            "steer state left unchanged for slot %s: more than one live steer "
            "sanitizes to this content, so which row is this one's is unknowable",
            getattr(slot, "key", "?"),
        )
        return None
    # A composer steer's row holds the text as typed, a peer steer's the sanitized
    # form (see ``steer_into_running_turn``), so either spelling identifies it. The
    # sibling count above stays on the sanitized form: it can only over-count
    # collisions, which leaves a row `written` rather than patching the wrong one.
    matches = [
        m
        for m in slot.messages
        if isinstance(m.get("meta"), dict)
        and m["meta"].get("steerState") == was
        and m.get("content") in (target, message)
    ]
    # Newest wins: an older match is a row whose own steer already died without
    # transitioning, so it cannot be this one.
    return matches[-1] if matches else None


def _log_stop_race(slot: Any, stop_gen: int, *, preserved: bool) -> None:
    """Record a steer that raced a stop, and which way it resolved."""
    logger.info(
        "steer for slot %s raced a stop (generation %d -> %d); message %s",
        slot.key,
        stop_gen,
        int(getattr(slot, "_stop_generation", 0) or 0),
        "preserved" if preserved else "discarded",
    )


def _cut_segment(state: Any, slot: Any, *, apps_only: bool = False) -> None:
    """End the reply's open segment where a steer joins the turn, so the text before it is
    a row of its own and the app's stream gets its whole tail. *apps_only*: only in a turn
    an app started, where a steer that wrote no row of its own still ends what the app
    sees. Never raises."""
    if apps_only:
        record = crew_api_chat_stream.running(state, slot.key)
        if record is None or not record.starter:
            return
    cut = getattr(slot, "_steer_segment_cut", None)
    if cut is not None:
        try:
            cut()
        except Exception:
            logger.warning("steer segment cut failed for slot %s", slot.key, exc_info=True)


def _steer_target(slot: Any) -> tuple[object, bool, int]:
    """The turn a steer is aimed at: its task, whether it has finished, and the stop count."""
    task = getattr(slot, "task", None)
    return (
        task,
        bool(task is not None and task.done()),
        int(getattr(slot, "_stop_generation", 0) or 0),
    )


async def steer_into_running_turn(
    state: "DashboardState",
    slot: "_ChatSlot",
    message: str,
    *,
    send_id: str | None = None,
    user_origin: bool = False,
    channel_origin: bool = False,
    owner_origin: bool = False,
    teammate_origin: Senders = (),
    admission: dict | None = None,
    decision_strip: dict | None = None,
    attachments: dict | None = None,
    app_label: str | None = None,
    app_actor: bool = False,
    delivery_id: str | None = None,
    responsive: bool = False,
    nudge_meta: dict | None = None,
    loop_wake: bool | None = None,
    automation_origin: bool = False,
    banner: str = "",
    relay_meta: dict | None = None,
    author: dict | None = None,
    held_peer: bool = False,
    held_key: str = "",
    held_entry: object = None,
    text_injected: bool = False,
    sender_key: str = "",
    wire_automation: bool = False,
    card_meta: dict | None = None,  # a decision card answer's marks: its row and any requeue
    still_may: Callable[[], bool] | None = None,
    spoken: bool = False,
) -> str:
    """Inject *message* into the slot's RUNNING turn; return a ``STEER_*`` outcome.

    ``spoken`` says a hands-free phrase, not typed text: it leaves an approval card open.

    ``wire_automation`` tells the harness the host wrote the text (KAS's steer
    ``origin``) and requeues it as a ``cron`` turn: a script cron's steer.

    ``held_peer`` marks a peer steer the gateway held for this tool boundary: on a
    harness that can drop an accepted steer it skips the ``peer_steer_loss_recovery``
    refusal. ``held_key`` names that held steer (``dashboard.deferred_steer``): just
    before the RPC, with no await since the last check, this call confirms the steer is
    still held (a hard stop may have discarded it) and, on such a harness, marks it
    delivered, so the teardown requeue skips it and it is injected at most once.

    Requires a live, steer-capable inner ACP client that the turn published on
    the slot. Fire-and-forget by design: the inline steer card materializes when
    kiro-cli echoes ``steering_consumed``.

    ``send_id`` is the client-minted correlation id from the send's meta (the
    same ``sendId`` convention the plain send path persists). When present it is
    stamped onto the persisted steer row AND the ``steer_push`` broadcast, so the
    client can reconcile its optimistic bubble — and resolve the bubble's
    accepted-vs-new-turn ambiguity — by id identity instead of text. Optional
    and additive: a send without one keeps the exact prior row/payload shape.
    Normalized at entry (``normalize_send_id``) so the type/length bound holds
    for every caller, not just the current one.

    ``user_origin`` says whether this text was typed by the session's OWN human.
    The composer passes True, the ``session_send`` peer path passes False, and a
    channel conversation resumed into this session passes True (its owner gate
    makes the author the session's own human). The requeue is what needs it:
    ``directive_user_origin`` on the queue entry exempts it from the drain's
    LINKED drop, and that exemption is justified by the author having typed into
    the session's own surface. A peer's steer has no such author, so the flag has
    to be told apart per caller rather than read off the slot, which cannot
    distinguish the two.

    Defaults to FALSE so the human's exemption is the one thing a caller cannot
    acquire by saying nothing. A default of True would put the same trap one layer
    down: correct for whichever callers exist, wrong for the next one.

    ``channel_origin`` says the text arrived through a messaging channel rather
    than the dashboard's own composer. Two readers. The requeue reads it for
    ``directive_channel_origin`` on the queue entry: a requeued steer runs as its
    own turn, and channel authority is the narrower credential boundary, so a
    directive that turn issues is filed as channel-created the way a queued
    channel message's is. The row and its ``steer_push`` read it for the displayed
    form: a channel author is not the dashboard's reader, so with it set the row is
    stored sanitized and the card display-redacted even when ``user_origin`` is
    True -- the rule :func:`queue_entry_is_user_origin` applies to a queue entry
    carrying both stamps. A steer the turn CONSUMES runs under that turn's own
    provenance, as every steer does. Defaults to FALSE for the composer and the
    peer path, whose text did not come through a channel.

    ``owner_origin`` says the text was sent by the OWNER's dashboard request
    (``is_host_owner_dashboard_request``; a Shared Crew teammate's request is not the
    owner's), which ``user_origin`` does not: a channel user allow-listed for
    ``/kirocrew dashboard`` holds a dashboard token too, and the composer passes
    ``user_origin=True`` for them. Two readers, both narrower than the flags above. The
    running turn's ``_turn_owner_sent`` is cleared at admission for a steer that is not
    the owner's, since the model can act on the injected text before the RPC returns and
    a crew-scoped session read it then makes would carry the owner's authority. The
    requeue reads it for ``directive_owner_origin`` on the queue entry. Defaults to
    FALSE: the owner's mark is the one thing a caller cannot acquire by saying nothing.

    ``teammate_origin`` names the Shared Crew teammate whose own dashboard request sent
    it (``turn_sender.Senders``: the owner gate admitted it; the machine owner did not
    send it), empty for anyone else's. In a session,
    not a Bot's chat (``background_tasks.is_bot_slot``), such a steer into a turn
    that holds the owner's turn rights keeps them (``_turn_teammate_sent``), as the
    owner's own steer would; ``_turn_owner_sent`` is still cleared, so the turn's
    crew-scoped reads stay the owner's. The requeue reads it for
    ``directive_teammate_origin``. Defaults to nobody.

    ``admission`` is the containment that held when the caller's gate cleared this
    send (``session_control.containment_meta``). It is recorded for the REQUEUE,
    which runs in the turn's teardown -- on the far side of this function's
    suspension -- and would otherwise read the slot again and fold a mirror linked
    during that suspension into the entry's admission baseline, after which the
    drain reads the widened audience as one the authorization saw.

    Every caller passes it, and the requeue reads NOTHING else: a slot read there is
    not a fallback, so there is one baseline rather than two. An absent stamp
    therefore means the entry carries no containment key at all, which puts it on the
    drain's documented fail-closed floor (checked against every currently held
    constraint) rather than on the slot read this exists to remove. That matters
    because the LINKED exemption does not cover the case: a new outbound mirror is
    never exempt, since the author does not control mirror links.

    ``decision_strip`` is the ``message.steer`` decision row that chose THIS path
    (``decisions/points/message_steer.py``), stamped onto the persisted row as
    ``meta.decisions_strip`` so the transcript carries the receipt for it. Absent
    for every other caller and for a manual steer, which is what keeps their rows
    byte-identical.

    ``delivery_id`` is the identity this steer carries through every record it
    leaves: the pending registration, the queue entry a teardown requeue writes
    (``meta.steer_delivery_id``, durable with the queue), the row a drain writes
    for that entry, and the row this call persists itself. Minted here when the
    caller passes none, as the composer and the peer path do. A caller that must
    find its text again after this call returns -- the channel hand-off, whose
    slot can move while the RPC is suspended -- mints it and passes it in, so its
    reconciliation reads identity and never content: the same text can recur in
    a restored transcript, and only an id names THIS delivery.

    ``nudge_meta`` says the text is AUTOMATION (a monitor loop's work-ledger
    wake), and is the ``meta.nudge`` (``{"cycle", "loop_id"}``) its row carries,
    plus the loop's ``session_deliver.WAKE_GENERATION``, which no row carries.
    The row's role follows the origin, not the branch that ran: the steer is
    persisted as a ``nudge`` row, the same role the idle fire writes, so it
    draws as the nudge chip rather than a bubble the person typed. It
    implies ``user_origin=False``. A requeue stamps it on the queue entry
    (``AUTOMATION_STEER_META``), so the drained row is a ``nudge`` row too and
    never merges into a person's queued text. Absent for every other caller,
    which keeps their rows unchanged; ``loop_wake=False`` still ends the chat mode.

    ``automation_origin`` is a sound-only fact established by the server. A peer
    session's ``session_send`` passes it explicitly; ``nudge_meta`` implies it. An app actor alone says who routed the steer, not
    whether a person answered through the app's UI. Any steer without positive
    automation provenance makes the run chime. It does not grant authority or
    change the steer row's actor.

    ``app_label`` stamps ``meta.appLabel`` on the persisted row (and on a requeued
    steer's drained row), the attribution pill an app inject row uses. The
    app-facing ``/question/steer`` route passes the authenticated app's identity
    so a native card's answer reads as the app's; a human steer passes None and
    the row keeps its prior shape. It is display attribution ONLY.

    ``app_actor`` is the separate ROUTING signal: True stamps
    ``meta.turnActor='app'`` on the row and the requeued entry, so a requeued app
    answer drains as an app turn, not a ``user`` turn eligible for the user-only
    routing gate. It is decoupled from ``app_label`` on purpose: an app caller
    whose display label is malformed or over-long (dropped by the label's
    length/control-char bound) must still stamp the app ACTOR, or its answer would
    requeue as ``user``. The caller passes it from the authenticated identity
    (``bool(request_app)``), never from the label surviving validation. The
    human-turn marker remains governed by ``user_origin`` (an app steer sets it
    False). ``app_actor`` also stamps :data:`COMMANDS_OFF_META_KEY` on the
    requeued entry: an app native-card answer is the app user's own text (it may
    be "/clear"), so a requeued app steer drains as plain text, never a run
    command -- the same treatment a channel steer's requeue gets.

    ``text_injected`` says the person did not type the text. A steer reaches the
    running turn as text alone, so nothing changes there; the row this call
    persists, and the queue entry a requeue or a take-back to the queue writes,
    carry :data:`TEXT_INJECTED_META_KEY`, so the turn it may run as, and a
    regenerate, send it as injected context and a picture it names stays a path.
    Nor does such a steer reject the approval card open under it.
    ``still_may``, asked after the waits below, sends the text to the caller's queue path.
    """
    automation_origin = bool(automation_origin or nudge_meta is not None)
    if nudge_meta is not None:
        user_origin = False
    # Only api_chat's owner/member gate grants this mode. Keep the wire prefix
    # out of pending identity, transcript rows, mirrors and send receipts.
    from kiro_crew.dashboard import responsive_chat
    from kiro_crew.dashboard.crew_api_owner_bot_wake import kept_steers

    responsive = responsive and user_origin and not channel_origin
    send_id = normalize_send_id(send_id)
    quote = quote_meta(attachments)
    knowledge = knowledge_meta(attachments)
    # The composer's collapsed paste blocks, kept on the row, its frame and the
    # requeue entry, as a queued send keeps them (``queue_for_next_turn``).
    pastes = paste_meta(attachments, message)
    attachments = attachment_meta(attachments)
    # Display attribution for an app-authored steer, kept separate from the
    # attachment-list reduction above (which allowlists only the file/paste
    # lists). Coerced to a plain string so a non-str caller cannot stamp a
    # structured value onto the row; empty becomes None (no stamp).
    app_label = app_label if isinstance(app_label, str) and app_label else None
    # A take-back's `_session/steer/clear` drops every steer kiro-cli holds when it
    # runs, so this steer is not written until that clear has been answered.
    # circular import: steer_retract imports this module at module level.
    from kiro_crew.dashboard import steer_retract

    # The clear's answer can come from the turn ending or from a Stop, and either
    # one's teardown finishes before this resumes. A steer written then reaches no
    # turn, so it goes back to the caller's queue path instead.
    aimed_turn = _steer_target(slot)
    # A turn still starting has no prompt yet: a person's steer waits for it rather
    # than queueing. A peer or automation steer keeps its own hold or queue path.
    if user_origin:
        await hold_until_prompt_in_flight(slot)
    await steer_retract.wait_for_clear(slot)
    if _steer_target(slot) != aimed_turn or getattr(slot, "_kas_observing", False) is True:
        return STEER_UNAVAILABLE
    if still_may is not None and not still_may():
        return STEER_UNAVAILABLE
    # A desktop Stop is ending this turn: the words wait for the next one. Read here, after
    # every wait of this call and of its callers.
    if getattr(slot, "_desktop_stopping", False) is True:
        return STEER_UNAVAILABLE
    client = getattr(slot, "_acp_client", None)
    if client is None or not getattr(client, "supports_steer", False):
        return STEER_UNAVAILABLE
    loss_prone = getattr(client, "steer_needs_loss_recovery", False) is True
    if not user_origin and not held_peer and loss_prone:
        # The requeue keeps a steer this harness drops but may run it twice; peers opt in.
        # A held peer steer (``dashboard.deferred_steer``) opts in for itself: it is
        # sent at a tool boundary, registered pending, and marked delivered by its
        # sender first, so the requeue never queues a second copy of it.
        # A snapshot, not a load: no file read on the loop, no await before registering.
        live_config = live.snapshot()
        if live_config is None or not live_config.agent.peer_steer_loss_recovery:
            return STEER_UNAVAILABLE
    if _engine_has_no_prompt(client):
        # The slot reads running from the moment its turn task exists, which is
        # before the prompt reaches the engine (context build) and after it
        # returns (queue-cycle bookkeeping). A steer written then reaches no
        # prompt and nothing consumes it; the queue path delivers it as
        # the next turn instead.
        # When the engine still owes the prompt an answer the handle stopped
        # tracking, the log says the turn runs untracked, not "no prompt in
        # flight". The steer still queues: a Stop ends that turn, then it runs.
        if _native_turn_running(client):
            logger.info(
                "slot %s: native turn running but untracked by the handle; queueing "
                "the steer (a Stop ends the untracked turn, then it runs)",
                slot.key,
            )
        else:
            logger.info("no prompt in flight for slot %s; queueing instead of steering", slot.key)
        return STEER_UNAVAILABLE
    if getattr(slot, "_compact_command_turn", False) is True:
        # The turn IS a manual /compact: no prompt runs that a steer could join.
        logger.info("slot %s is compacting; queueing instead of steering", slot.key)
        return STEER_UNAVAILABLE

    # Register as pending BEFORE the await: ``steer()`` suspends on
    # ``stdin.drain()``, and if the turn's finally runs during that suspension
    # it must already see this steer to requeue it (an append after the await
    # would land on an idle slot and orphan the message). The force-stop
    # ``clear()`` races correctly for the same reason: a hard kill during the
    # await discards the entry, so a late write cannot resurrect it.
    # Captured BEFORE the await. ``_stop_generation`` counts stop INITIATIONS and
    # is never reset by turn teardown, so it detects a Stop that fired AND
    # resolved while ``steer()`` was suspended — re-reading ``_stop_state`` after
    # the await would miss exactly that window.
    stop_gen = int(getattr(slot, "_stop_generation", 0) or 0)

    # AT MOST ONE pending steer per distinct text, enforced here at entry.
    #
    # `_pending_steers` holds plain strings and every consumer of it matches by
    # CONTENT — the turn teardown requeues by content, the queue comparison below
    # matches by content. So with two identical entries in flight, no amount of
    # counting downstream can say WHOSE entry survived: if another caller's copy is
    # consumed while ours is refused, the count falls back exactly as it would if
    # ours had gone, and we would persist a refused message as delivered and then
    # let the teardown requeue it — the same text twice.
    #
    # Rather than try to resolve an ambiguous signal, remove the ambiguity: refuse
    # the second identical steer. Nothing is lost, because `STEER_UNAVAILABLE`
    # sends the caller down the queue path. And since a concurrent caller hits this
    # same guard, once our entry is appended no further identical entry can appear,
    # which is what makes every check after the await unambiguously about ours.
    # "In flight" is BOTH markers, not just the pending list. A steer whose pending
    # entry has already been consumed by the running turn is still in flight: it is
    # still awaiting and still owns an entry in `_steer_delivery_ids`. Consulting
    # only `_pending_steers` therefore lets a second identical steer through at
    # exactly that moment, and its `_steer_delivery_ids[message] = ...` overwrites
    # the first caller's live id -- after which reconciliation removes the second's
    # id and the first's row can persist twice. The dict is keyed by message
    # precisely because this guard promises one in-flight steer per text, so the
    # guard has to read it or the uniqueness it promises is not enforced.
    if slot._pending_steers.count(message) or message in slot._steer_delivery_ids:
        logger.info("identical steer already pending for slot %s; queueing instead", slot.key)
        return STEER_UNAVAILABLE

    retained_steer_count = kept_steers(state, slot, message) + len(
        set(slot._pending_steers).union(
            slot._steer_delivery_ids,
            slot._steer_send_ids,
            slot._steer_user_origin,
            slot._steer_channel_origin,
            slot._steer_owner_origin,
            slot._steer_teammate_origin,
            slot._steer_admissions,
            slot._steer_attachment_meta,
            slot._steer_act_now,
            slot._steer_decision_strips,
            slot._steer_automation,
        )
    )
    if retained_steer_count >= MAX_PENDING_STEERS:
        logger.warning(
            "pending steer limit reached for slot %s (%d); queueing instead",
            slot.key,
            MAX_PENDING_STEERS,
        )
        return STEER_UNAVAILABLE

    # A real identity, not a content match: text cannot survive the transitions,
    # because consumed, requeued, drained, or merged into a larger row all look
    # alike afterwards. The id is keyed by the
    # message only because the one-per-text guard above makes that key unique, and
    # it is handed to the requeue, which puts it on the queue entry; the drain then
    # unions entry meta onto the row it appends, so the id reaches the row even
    # through a merge.
    if held_key:
        # No await since `wait_for_clear` above: a hard stop that discarded this held
        # steer meanwhile has already emptied the list, and nothing is registered yet.
        # By identity: a discard followed by a re-send leaves an entry of the same id.
        if not any(h is held_entry for h in slot._deferred_steers):
            return STEER_UNAVAILABLE
        slot._deferred_steer_injected[held_key] = message
        # With the key on the operator wants the ordinary requeue-on-loss, so no mark.
        # A missing config reads as off, as the refusal above does.
        recovery_config = live.snapshot() if loss_prone else None
        if loss_prone and not (
            recovery_config is not None and recovery_config.agent.peer_steer_loss_recovery
        ):
            slot._deferred_steer_delivered[held_key] = message
    if not (isinstance(delivery_id, str) and delivery_id):
        delivery_id = uuid.uuid4().hex
    slot._steer_delivery_ids[message] = delivery_id
    # Recorded HERE, next to the delivery id, because the requeue is what needs it
    # and the requeue runs in the TURN's teardown -- another coroutine, which never
    # sees this call's arguments. The three `STEER_REQUEUED` returns below cannot
    # do this themselves: two of them have no queue entry to write to at the moment
    # they run (one returns before the teardown has requeued anything, the other
    # after the drain already wrote the row), so the only common writer is
    # `_requeue_unconsumed_steers`. Normalized value, not the raw argument -- the
    # entry meta is persisted with the queue and reaches the row, so it must clear
    # the same gate the row stamp does. Absent id stores nothing, which leaves the
    # requeued entry's meta unchanged.
    if send_id:
        slot._steer_send_ids[message] = send_id
    # Recorded unconditionally, unlike ``send_id``: absent must mean "not the
    # session's own human", and a map that only stores True cannot distinguish
    # that from "nobody told us". The requeue's fail-closed floor depends on
    # reading a definite False here for a peer's steer.
    slot._steer_user_origin[message] = bool(user_origin)
    # Same lockstep, same reason: the requeue reads this for the entry's
    # ``directive_channel_origin`` and must find a definite value for every
    # in-flight steer, so it is stored for the composer's False as well.
    slot._steer_channel_origin[message] = bool(channel_origin)
    # Same lockstep again: the requeue reads this for the entry's
    # ``directive_owner_origin`` and a definite False is what fails it closed.
    slot._steer_owner_origin[message] = bool(owner_origin)
    slot._steer_teammate_origin[message] = merge_senders(teammate_origin)
    # Sound is fail-open toward the person: one steer not established as
    # automation makes the run chime, and later automation cannot silence it.
    # Guarded like the turn's own fold (``turn_entry._turn_open``).
    slot._run_automation_started = (
        getattr(slot, "_run_automation_started", True) and automation_origin
    )
    # Any text steered in, from anyone, ends "one shared user asked for this
    # turn": its tool prompts go back to the owner alone. It also ends "this is
    # the Bot's own check-in" (``slot._turn_goal_checkin``). Before the RPC, as below.
    forget_turn_requester(slot)
    slot._turn_steered = True
    if channel_origin:
        # NARROW the running turn's directive provenance, at admission. The turn's
        # ``_directive_channel_origin`` is its opener's -- False for a
        # dashboard-driven turn -- and a channel human's text injected into it can
        # shape every directive the model emits from here on (``monitor_watch`` and
        # the like), which the turn stamps with its own provenance: unchanged, a
        # channel-shaped input would carry the dashboard's authority. Set BEFORE
        # the RPC: the client can inject the text and the model can act on it
        # before ``steer()`` returns, and the ``steering_consumed`` echo arrives
        # later still. Held for the remainder of this turn, a declined or requeued
        # steer included -- narrowing authority is the direction that cannot be
        # wrong, and a requeued text runs as its own channel-origin turn anyway;
        # ``chat_runner`` resets it at the turn's end and at the next turn's start.
        slot._turn_channel_narrowed = True
    if not user_origin:
        # The same narrowing for "the person sent this turn": a peer's or an
        # app's text steered into it can ask the model for a user-only action
        # (``update_self``), so the turn counts as one the user did not send.
        # Set before the RPC for the reason above; ``chat_runner`` resets it.
        slot._turn_user_sent = False
        from kiro_crew.dashboard.handlers.guide_turn_origin import note_other_voice

        note_other_voice(slot)
    elif not channel_origin:
        slot._turn_person_asked = True
    vouched = not owner_origin and creator_vouches(state, slot, sender_key)
    senders_undo = None
    if not owner_origin:
        # Not the owner's: no crew-scoped read; an app's or other dashboard user's ends the mode.
        # A teammate's text in a session leaves the turn's mode as the owner's would, any
        # turn's (one a conductor started included), and keeps a person-sent turn's owner
        # rights; it never makes a turn a person did not send into one.
        # The turn now runs the steering teammate's words too, whoever opened it: its
        # rights and mode hold only while every person it runs words of is admitted.
        senders_undo = turn_sender.steer_reached(
            slot, teammate_origin, keeps_rights=teammate_steer_keeps_rights(slot, teammate_origin)
        )
        # An explicit ``loop_wake=False`` is a steered resource wake: a server's text,
        # outside text as its queued wake is, so it ends the turn's chat mode.
        foreign_wake = loop_wake is False
        loop_wake = nudge_meta is not None if loop_wake is None else loop_wake
        in_session = bool(teammate_origin) and is_teammate_session(slot)
        out = (
            bool(app_actor)
            or foreign_wake
            or another_persons(user_origin, owner_origin, channel_origin, in_session)
        )
        note_steer(
            slot,
            loop_wake=loop_wake,
            state=state,
            creator_sent=vouched,
            keeps_turn_rights=in_session,
            outside_text=out,
        )
    if admission is not None:
        slot._steer_admissions[message] = admission
    if (
        attachments
        or quote
        or knowledge
        or pastes
        or app_label
        or app_actor
        or banner
        or relay_meta
        or author
        or text_injected
        or wire_automation
        or card_meta
    ):
        # Retained for the REQUEUE with the attachment lists: a steer the turn
        # ended before consuming is drained as a queued row, and that row is
        # rebuilt from this map -- without the quote here it would render its
        # blockquote as text instead of the card, without the knowledge mark
        # its queue card would show the knowledge envelope, without a peer's
        # cross-session sender (``relay``) it would draw as a raw
        # ``[sent by session …]`` bubble instead of the session-message card,
        # without appLabel the drained
        # row would lose the app attribution the delivered row carries, and
        # without turnActor the drain would read the requeued turn's actor as
        # ``user`` (``_actor_for_queue_items`` has no kind and no stamp to read),
        # making an app answer eligible for the user-only routing gate. The actor
        # is keyed on ``app_actor``, NOT on ``app_label`` surviving its bound: an
        # app whose label is dropped must still requeue as an app turn.
        slot._steer_attachment_meta[message] = {
            **attachments,
            **quote,
            **knowledge,
            **({PASTES_META_KEY: pastes} if pastes else {}),
            **({"relay": dict(relay_meta)} if relay_meta else {}),
            # The server-named Shared Crew author, so a requeued steer's drained row
            # names its person as the delivered row below does.
            **({MESSAGE_AUTHOR_META_KEY: dict(author)} if author else {}),
            **({"appLabel": app_label} if app_label else {}),
            **({TURN_ACTOR_META_KEY: "app"} if app_actor else {}),
            **({CHAT_BANNER_META_KEY: banner} if banner else {}),
            # An app native-card answer is the app user's own words -- a chosen
            # option, or a free-text answer that may literally be "/clear". A
            # channel steer gets commands-off on requeue for the same reason
            # (steer_queue.py); an app steer re-enters the queue the same way and
            # must not have its answer run as a dashboard command on drain. Keyed
            # on app_actor so a composer steer's requeue meta is unchanged.
            **({COMMANDS_OFF_META_KEY: True} if app_actor else {}),
            **({TEXT_INJECTED_META_KEY: True} if text_injected else {}),
            **({WIRE_AUTOMATION_META_KEY: True} if wire_automation else {}),
            **(card_meta or {}),
            # Held here too: the map above drops it once the row is written, and a
            # Bot's chat knows the requeued answer as that row by this id alone.
            **({"sendId": send_id} if card_meta and send_id else {}),
        }
    if automation_origin and nudge_meta is None:
        # A peer's steer requeues with no actor for the drain to read, so the
        # server's mark rides the entry as the peer queue arm's does. A nudge's
        # requeue already names its actor (``AUTOMATION_STEER_META``).
        slot._steer_attachment_meta.setdefault(message, {})[SOUND_AUTOMATION_META_KEY] = True
    if vouched:
        slot._steer_attachment_meta.setdefault(message, {})[LIVE_SENDER_KEY] = sender_key
    if user_origin and not channel_origin and not card_meta:
        # The composer's own human asked this to act now (a decision card's answer
        # waits for the sub-agent wave, as it does when queued). Held for the requeue
        # with the attachment lists rather than in the lockstep origin maps,
        # which the persisting tail drops while the steer is still unconsumed: a
        # steer the turn ends before taking keeps its intent past the sub-agent
        # hold (``COMPOSER_SEND_META``) instead of parking behind a wave its
        # sender chose not to wait for.
        slot._steer_act_now.add(message)
    if decision_strip:
        # Recorded for the REQUEUE, like the maps above: the three `STEER_REQUEUED`
        # returns below all come back before the stamp on the persisted row, and the
        # requeue that writes the entry instead runs in the turn's teardown, which
        # never sees this call's arguments. Absent stores nothing, so a manual steer's
        # requeued entry keeps the exact prior shape.
        slot._steer_decision_strips[message] = decision_strip
    if nudge_meta is not None:
        # Held for the REQUEUE like the maps above: a steer the turn ends before
        # taking drains as its own row, and that row must still be the nudge.
        slot._steer_automation[message] = dict(nudge_meta)
    slot._pending_steers.append(message)
    possibly_delivered = False
    wire_message = message
    # Marked before the send: while it is under way the turn is no app's to approve for.
    steer_sent = crew_api_chat_stream.steer_sending(state, slot)
    slot._steer_rpc_in_flight.add(message)
    try:
        wire_message = responsive_chat.steer_message(slot, message) if responsive else message
        steered = await client.steer(wire_message, **steer_origin_kwargs(slot, message))
    except Exception as exc:  # best-effort — the caller falls back to the queue
        logger.warning("steer failed for slot %s: %s", slot.key, exc)
        steered = False
        # A stdin stall with the child alive: the steer frame may already be in
        # the turn. Re-sending it as a fresh message could act on it twice.
        possibly_delivered = getattr(exc, "ambiguous_delivery", False) is True
    except BaseException:
        # Cancelled mid-write: it may have reached the turn, and no refusal follows.
        _cut_segment(state, slot, apps_only=True)
        steer_sent(True)
        turn_sender.steer_settled(slot, senders_undo)
        raise
    finally:
        slot._steer_rpc_in_flight.discard(message)
    if held_key and loss_prone and not steered and not possibly_delivered:
        # The client answered False but keeps the text as unresolved: the adapter took it
        # as its turn ended. Kept as possibly delivered, so the delivered mark stays and
        # the teardown neither queues it nor runs it again.
        unresolved = getattr(client, "held_steers_possibly_delivered", None)
        if isinstance(unresolved, (set, frozenset)) and (wire_message or "").strip() in unresolved:
            possibly_delivered = True

    # The append-only log records no steer of its own, and this coroutine is why.
    # ``steered`` means the client accepted the write and nothing more: the turn it
    # was written into may have ended during the await, and a steer left pending is
    # requeued by that turn's teardown without ever cutting anything. An entry
    # written here would assert into a permanent file that a turn received text it
    # may never see. What each site can PROVE is recorded instead -- the requeue as
    # ``message/queued`` below, and the reply the steer cut as a ``message/sent``
    # marked ``interrupted``.
    def _record_steer_requeued(queue_id: str) -> None:
        """Record that this steer became a QUEUED message instead of cutting a turn.

        It has to be recorded here because the requeue moves the text straight into
        the slot queue without passing the append that records ``message/queued``,
        so nothing else in the system knows it happened. No turn: a queued message
        belongs to no turn yet, and it names the one it eventually runs as when
        that turn starts.

        ``queue_id`` is the requeued entry's OWN id, read off the entry this path
        found. It is the same quantity `queue_for_next_turn` records, so one reader
        joins both against the queue; the client's `sendId` is a different
        namespace minted by a different party and would look like a queue id
        without being one.

        Called from the ONE path that has seen the queue entry, never from one that
        expects a requeue to happen later. A pending steer can still be discarded
        by a hard kill before its teardown requeues it, and this entry cannot be
        taken back.
        """
        # Deferred, not module-scope: this module is reached from the gateway boot
        # path, and AUTOSDE's no-new-work-on-gateway-boot-path rule asks for a
        # flag-gated subsystem's IMPORT to be gated, not just its use.
        from kiro_crew.crew_log import emit as crew_log_emit

        sid = crew_log_emit.session_id_of(client)
        if not sid:
            return
        crew_log_emit.on_message_queued(
            sid,
            source="steer",
            size_bytes=len(message.encode("utf-8", "surrogatepass")),
            queued_seq=queue_id,
        )

    # ONE reconciliation for every path. The outcome turns on WHERE the text is
    # now, not on `steered`: the RPC returning True only means the client
    # accepted the write, and the turn it was written into may already have ended
    # during the await. A natural teardown is the case a `steered`-gated check
    # misses entirely — it requeues the pending steer without touching
    # `_stop_generation`, so reporting STEERED would let the caller persist a row
    # that the queue drain then appends a second time.
    # Our entry is the only possible match (see the one-per-text guard), so a
    # surviving match is unambiguously ours.
    if _row_has_delivery_id(slot, delivery_id):
        # The whole requeue-then-drain sequence completed while we were suspended,
        # so the row is already written and the only thing left to get wrong is
        # writing a second one. Checked first: it is the one signal that survives
        # every intermediate transition, including a merged row.
        slot._steer_delivery_ids.pop(message, None)
        slot._steer_send_ids.pop(message, None)
        slot._steer_user_origin.pop(message, None)
        slot._steer_channel_origin.pop(message, None)
        slot._steer_owner_origin.pop(message, None)
        slot._steer_teammate_origin.pop(message, None)
        slot._steer_admissions.pop(message, None)
        slot._steer_attachment_meta.pop(message, None)
        slot._steer_act_now.discard(message)
        slot._steer_decision_strips.pop(message, None)
        slot._steer_automation.pop(message, None)
        logger.info(
            "steer for slot %s was requeued and drained during the RPC; row already " "persisted",
            slot.key,
        )
        turn_sender.steer_settled(slot, senders_undo)  # it ran
        steer_sent(False)  # as a turn of its own, not in the one it was sent to
        # No entry: the drain already STARTED a turn with this text, and
        # that turn recorded its own `message/received`. Writing `message/queued`
        # now would place the queued fact AFTER the received fact that supersedes
        # it, which reads as a message queued after it had already run.
        return STEER_REQUEUED

    still_registered = bool(slot._pending_steers.count(message))
    # The requeued entry's own id when the teardown moved our steer, else "". Held
    # rather than discarded to a bool, because the entry the crew log names has to be
    # the entry this path actually found.
    queued_id = _queued_entry_id(slot, delivery_id)
    queued = bool(queued_id)
    stopped = int(getattr(slot, "_stop_generation", 0) or 0) != stop_gen
    if not (still_registered and not steered and not possibly_delivered):
        # Past refusal: only the branch below takes a steer back.
        turn_sender.steer_settled(slot, senders_undo)

    if still_registered:
        if not steered and possibly_delivered:
            # Left registered: the dying turn's teardown requeues it, marked as
            # possibly delivered (``_requeue_unconsumed_steers``), so the caller
            # must not resend it.
            slot._steer_possibly_delivered.add(message)
            _cut_segment(state, slot, apps_only=True)
            steer_sent(True)  # perhaps taken: the turn is the owner's from here
            return STEER_REQUEUED
        if not steered:
            # Unwind the optimistic registration so a queue fallback cannot
            # double-deliver. Unambiguous by construction: the one-per-text guard
            # above means this is the only matching entry, which is why this is a
            # plain remove and not an index dance over possible duplicates.
            slot._pending_steers.remove(message)
            slot._steer_possibly_delivered.discard(message)
            responsive_chat.forget_steer(slot, message)
            # None of it reached the turn, so it rests on nobody new, unless the client
            # still holds the text unresolved: a late ``injected`` may run it.
            unresolved = getattr(client, "held_steers_possibly_delivered", None)
            if not (
                isinstance(unresolved, (set, frozenset))
                and (wire_message or "").strip() in unresolved
            ):
                turn_sender.steer_refused(slot, senders_undo)
            else:
                turn_sender.steer_settled(slot, senders_undo)
            slot._steer_delivery_ids.pop(message, None)
            slot._steer_send_ids.pop(message, None)
            slot._steer_user_origin.pop(message, None)
            slot._steer_channel_origin.pop(message, None)
            slot._steer_owner_origin.pop(message, None)
            slot._steer_teammate_origin.pop(message, None)
            slot._steer_admissions.pop(message, None)
            slot._steer_attachment_meta.pop(message, None)
            slot._steer_act_now.discard(message)
            slot._steer_decision_strips.pop(message, None)
            slot._steer_automation.pop(message, None)
            steer_sent(False)
            return STEER_UNAVAILABLE
        if stopped:
            # Still registered means the teardown has not run yet and will
            # requeue it, so the text still runs — the caller must NOT resend.
            #
            # No entry, because "will requeue" is a PREDICTION and this log
            # records only what is observed: a second stop can hard-kill and
            # discard the pending steers before the teardown runs, and then a
            # `message/queued` would permanently claim a queue entry that was
            # never made. When the requeue does happen the text runs as its own
            # turn and reaches the log as that turn's `message/received`.
            _log_stop_race(slot, stop_gen, preserved=True)
            steer_sent(False)
            return STEER_REQUEUED
        # Delivered and live: fall through to cut the segment and persist the row.

    # Ours vanished during the await, so some consumer took it. Which one decides
    # whether the message still runs, and only the queue can tell them apart.
    if queued:
        # The turn's teardown moved it — a natural end or a soft stop. Either
        # way it gets its own queue card and the drain appends it, so persisting
        # a row here would duplicate it.
        if possibly_delivered:
            # The teardown requeued it before this RPC's own stall surfaced.
            for item in slot._queue:
                if item.get("id") == queued_id and isinstance(item.get("meta"), dict):
                    item["meta"][STEER_POSSIBLY_DELIVERED_META] = True
        if stopped:
            _log_stop_race(slot, stop_gen, preserved=True)
        _record_steer_requeued(queued_id)
        steer_sent(False)
        return STEER_REQUEUED
    # Absence alone does not say WHICH consumer took the registration. THREE
    # things remove one: the running turn CONSUMING the steer, the hard-kill
    # clear, and a teardown requeue whose queue card the user then cancelled
    # before we resumed. Only the first means the text ran, and they are told
    # apart by the delivery id, because a consume leaves `_steer_delivery_ids`
    # populated while the hard kill and `_requeue_unconsumed_steers` both drop it
    # (the requeue moves it into the queue entry's meta, which the `queued` check
    # above already answered -- reaching here means that entry is gone too).
    #
    # Checked regardless of `stopped`: a natural stage end requeues without ever
    # touching `_stop_generation`, so the cancelled-card case arrives with
    # `stopped` false and would otherwise fall through to the persisting tail.
    if message not in slot._steer_delivery_ids:
        # It did not run -- either a hard kill discarded the turn it was written
        # into, or it was requeued and the user cancelled its card. Persisting
        # here would write a transcript row for text that never executed and
        # tell the caller it landed. Resending is safe because neither path ran
        # it, but a person discarded it, so an unattended caller must not.
        if stopped:
            _log_stop_race(slot, stop_gen, preserved=False)
        steer_sent(False)
        return STEER_DISCARDED
    if stopped:
        # Consumed, then stopped: the text is already delivered and its side
        # effects may be complete, so this must never tell the caller to resend.
        # A duplicate execution is worse than a transcript row for a turn that was
        # killed, and worse still for an unattended caller that retries on its own.
        _log_stop_race(slot, stop_gen, preserved=True)
    if not steered:
        # NOT discarded. The entry is gone and nothing queued it, and the thing
        # that removes a registration in that state is the running turn CONSUMING
        # it. `steer()` writing successfully and then raising on `stdin.drain()`
        # lands exactly here, so trusting the exception over the evidence would
        # answer 409 for a message the target already has: the caller resends and
        # the target runs it twice.
        #
        # The asymmetry is deliberate. Telling a caller to RESEND is the one
        # answer that can cause a duplicate execution, so nothing reports it on
        # evidence that cannot tell delivery from loss. Every path here is
        # accounted for by somebody, and a duplicate is worse than a stale error.
        logger.info(
            "steer RPC for slot %s failed but its registration was consumed; "
            "treating as delivered",
            slot.key,
        )
    # The entry is gone because the RUNNING turn consumed it — the
    # `steering_consumed` settle path removes it exactly as a requeue would, which
    # is why absence alone can never be read as loss. A real delivery, so it takes
    # the same persisting tail as the live case.

    # Terminal for this delivery: the row is persisted below rather than by a
    # later drain, so nothing downstream will ever read this id again. The map is
    # keyed by the message TEXT, so leaving it would hold one full message string
    # per successful steer for the slot's whole lifetime -- the requeue paths above
    # deliberately keep theirs because `chat_runner`'s drain still has to match it,
    # and that entry is bounded by the queue.
    slot._steer_delivery_ids.pop(message, None)
    # Same lockstep, same reason: this delivery stamps `sendId` onto its own row a
    # few lines below, so nothing will read the map entry again and leaving it
    # would hold a full message string for the slot's lifetime.
    slot._steer_send_ids.pop(message, None)
    # Same reason as `sendId` above, and why this is NOT held for the requeue the way
    # the attachments below are: the row persisted below carries the receipt, so a
    # turn-end requeue stamping it on the queue entry too would put one decision on
    # two rows -- the corrected REQUEUED row and the drained one, neither ever
    # removed. Attachments are payload the drained row must render; a receipt is an
    # attribution, and one send decided once.
    slot._steer_decision_strips.pop(message, None)
    # No ledger entry from here either. Reaching this point rules out every requeue
    # and discard KNOWN SO FAR, which is what entitles this path to persist a
    # transcript row -- but that row is mutable and starts as `written`, promoted to
    # `consumed` only when the echo confirms the injection. A crew log line has no
    # such state: it would assert consumption this coroutine cannot prove, and a
    # turn that ends without the echo still requeues the text.
    if not still_registered:
        slot._steer_attachment_meta.pop(message, None)
        slot._steer_act_now.discard(message)
        slot._steer_automation.pop(message, None)
        slot._steer_admissions.pop(message, None)
        slot._steer_user_origin.pop(message, None)
        slot._steer_channel_origin.pop(message, None)
        slot._steer_owner_origin.pop(message, None)
        slot._steer_teammate_origin.pop(message, None)
    # Still registered, the provenance is held like the attachments: the RPC
    # accepting the write is not consumption, and a turn that ends before the
    # `steering_consumed` echo requeues the text from these records. Dropping them
    # here would requeue an entry with no containment baseline and no origin marks:
    # the drain would check it against every currently held constraint, a channel
    # human's steer would lose its channel narrowing, and the session's own human's
    # would lose the user origin that vouches for a member self-arm. The echo's
    # settle or the requeue pops all three.

    ts = datetime.now(timezone.utc).isoformat()
    # Cut the in-flight text segment at the steer boundary BEFORE persisting the
    # user message, so the transcript reads [assistant(pre-steer), user(steer),
    # …] — the order the client rendered live. Without this the whole segment
    # lands BELOW the steer bubble at end-of-turn and the refresh visibly
    # reorders the reply. Best-effort: a cut failure must never lose the steer.
    _cut_segment(state, slot)
    steer_sent(True)  # the turn is the owner's from here, the steer's own row too

    sanitized = sanitize_outbound(message)
    # `steer` marks the row as a steer (the client's turn-boundary logic reads it
    # and must keep seeing it); `steerState` says WHICH of the three lifecycle
    # states it is in.
    #
    # TWO routes reach this tail and they are in different states, so the state is
    # derived rather than assumed. Still registered means the entry survived the
    # RPC: delivered and live, with no consumption echo yet, so `written`.
    #
    # Gone means SOME remover took it during the await, and absence alone does not
    # say which -- that is the whole difficulty. The settle path promotes an entry
    # a non-empty echo accounted for, and a remover that takes entries WITHOUT
    # such evidence (an empty-echo sweep, should any caller ever select one) looks
    # identical here after the fact. So inferring `consumed` from absence would
    # persist a success badge on a frame that proved nothing -- terminal and never
    # corrected. Nor have all other removers returned by this point, so their
    # absence cannot be assumed either.
    #
    # So the state comes from POSITIVE evidence: the settle path records the delivery
    # ids a non-empty echo accounted for, and only a recorded id yields `consumed`.
    # Absence of a record means `written`, which is what is actually known. "At least
    # two" is deliberate -- these files are hot, and a remover added later must not
    # inherit `consumed` by default. With this gate it cannot: it would have to
    # record evidence to get it.
    # FAIL CLOSED. "No evidence" and "no marker" must be the SAME branch: absent,
    # None, empty, or not a set (a future refactor, a slot rebuilt from disk) all
    # yield `written`. A marker whose absence produced the CONFIRMING value would
    # reintroduce this bug through a different door, and invisibly, because the row
    # is terminal. The isinstance test is load-bearing rather than defensive:
    # `in` raises TypeError on a non-container and `.discard` raises AttributeError
    # on a non-set, so an unreadable marker would otherwise crash the steer path
    # instead of degrading to the honest state.
    # Written as one `isinstance` BRANCH rather than a boolean plus two uses: a
    # narrowing does not survive being stored in a separate flag, so mypy still
    # saw `Any | None` at the `in` and the `.discard` and failed the type gate on
    # the very guard that exists to make those two calls safe.
    _confirmed_ids = getattr(slot, "_steer_confirmed", None)
    if isinstance(_confirmed_ids, set):
        _had_evidence = delivery_id in _confirmed_ids
        # Single-use: a later steer minting a new id must not inherit this one's.
        _confirmed_ids.discard(delivery_id)
    else:
        _had_evidence = False
    _state = (
        STEER_STATE_CONSUMED if (not still_registered and _had_evidence) else STEER_STATE_WRITTEN
    )
    meta: dict[str, Any] = {
        "steer": True,
        "steerState": _state,
        **({DELAYED_DELIVERY_META_KEY: True} if held_peer else {}),
        # A peer steer keeps its sender so the transcript draws an incoming card.
        **({"relay": dict(relay_meta)} if relay_meta else {}),
        # The row names its delivery, as a drained row names the deliveries it
        # stands for (``steer_delivery_ids``): a caller reconciling after this
        # call -- the channel hand-off on a slot that moved under the RPC -- finds
        # THIS delivery by identity rather than by text. Inert for the client,
        # which reads ``steer``, ``steerState``, ``mid`` and ``sendId``.
        "steer_delivery_id": delivery_id,
        # The server-named Shared Crew author (``shared_crew.attribution``): a
        # teammate's steer is their message like any other send, so its row and
        # its live push name them.
        **({MESSAGE_AUTHOR_META_KEY: dict(author)} if author else {}),
        **({TEXT_INJECTED_META_KEY: True} if text_injected else {}),
    }
    if user_origin and not card_meta:
        # A PERSON typed this into the session's own surface, same as an ordinary
        # send (see history.HUMAN_TURN_META_KEY for why the marker is explicit).
        # ``user_origin`` is the one signal that separates the composer from the
        # ``session_send`` peer path, where an agent steers another session: that
        # text has no human author and must not advance the ranking stamp. A decision
        # card's answer keeps ``user_origin`` (the turn's approvals stay as they were),
        # but its words are the Bot's, so its row says nobody typed them.
        meta[HUMAN_TURN_META_KEY] = True
    # No turn opens on a steer, so its row records its own first run for a Regenerate.
    meta.update(
        first_run_provenance_marks(
            person_sent=user_origin and not card_meta, channel_origin=channel_origin
        )
    )
    if getattr(slot, "_turn_foreign_steered", False) is True:
        meta[OUTSIDE_TEXT_META_KEY] = True  # nor does a Continue of this turn take the mode
    if decision_strip:
        # The same field the assistant row's strip rides on, read by the same
        # frontend reader. Stamped at APPEND time rather than written afterwards,
        # for the reason `chat_turn.decisions_hooks._decisions_strip_meta` states: `append`
        # broadcasts the live frame from inside the call, so a later write would
        # persist a receipt the open tab never renders.
        meta["decisions_strip"] = decision_strip
    if send_id:
        # Persist the client correlation id alongside the steer flag: the
        # transcript page is what mergePreservedThinking reads to resolve an
        # optimistic bubble by id (accepted steer vs raced new turn).
        meta["sendId"] = send_id
    if attachments:
        meta.update(attachments)
    if quote:
        meta.update(quote)
    if knowledge:
        meta.update(knowledge)
    if pastes:
        meta[PASTES_META_KEY] = pastes
    if banner and nudge_meta is None:
        # Already bounded and redacted by the caller (``normalize_banner``).
        meta[CHAT_BANNER_META_KEY] = banner
    if app_label:
        # App-authored steer: the attribution pill an app inject row uses, so a
        # native card's answer reads as the app's rather than a bare user bubble.
        # Display only; separate from HUMAN_TURN_META_KEY above (gated on
        # user_origin).
        meta["appLabel"] = app_label
    if app_actor:
        # The routing actor, keyed on the authenticated identity rather than on
        # the label surviving its bound: records the app as the row's actor, the
        # same stamp a requeued app steer carries, so the two delivery paths agree.
        meta[TURN_ACTOR_META_KEY] = "app"
    meta.update(card_meta or {})
    # Offered only on a steer still waiting for the turn, typed by the session's
    # own human into the composer, on a harness that can drop it unread. A peer's,
    # a channel's or an automation's steer is not that person's to take back.
    _retractable = (
        _state == STEER_STATE_WRITTEN
        and user_origin
        and not channel_origin
        and nudge_meta is None
        and not responsive
        # Not a card's answer: a take-back leaves a row no turn read, and nothing
        # would open the card again for another press.
        and not card_meta
        and getattr(client, "supports_steer_retract", False) is True
    )
    if _retractable:
        meta[STEER_RETRACTABLE_META] = True
    # The row survives a page reload via the dirty-flush cycle. The session's own
    # human's steer is stored as typed, like an ordinary send's row; a peer's is
    # stored sanitized, because its text has no human author to be its reader. A
    # channel human's is stored sanitized too -- the same rule
    # ``queue_entry_is_user_origin`` applies to a queue entry carrying both stamps:
    # that author is not the dashboard's reader, so the row and its card keep the
    # display redaction even though the provenance marks say a person typed it.
    _shown_as_typed = user_origin and not channel_origin
    _row_content = message if _shown_as_typed else sanitized
    if nudge_meta is not None:
        # Automation: the same `nudge` row the idle fire writes, so it draws as
        # the nudge chip. `meta.steer` stays, which keeps it a steer for every
        # reader that asks (it opens no turn). No `steer_push`: that frame is
        # drawn as a user bubble. The append broadcasts the row itself, and
        # since no tab drew an optimistic bubble for it, open tabs are told to
        # freeze their streaming text first, so the chip lands at the cut.
        # `append_and_surface`, not a bare append: with an HTTP stream reader
        # attached the append's own broadcast is suppressed, and the other tabs
        # would otherwise get the cut but never the row.
        # The role, cls and `meta.nudge` come from the wake's origin
        # (`session_deliver.origin_row`), the mapping the idle fire's row uses.
        from kiro_crew.dashboard.session_deliver import automation, origin_row
        from kiro_crew.dashboard.state import append_and_surface

        role, cls, origin_meta = origin_row(
            automation(nudge_meta.get("cycle", 0), nudge_meta.get("loop_id", ""))
        )
        meta.update(origin_meta)
        state.broadcast_ws("chat_segment", {"slot": slot.key})
        append_and_surface(state, slot, role, _row_content, cls, meta=meta)
        return STEER_STEERED
    _row = slot.append("user", _row_content, "msg msg-u", ts=ts, meta=meta)
    turn_sender.note_row(slot, _row, teammate_origin)  # for a Continue of this turn
    push_payload: dict[str, Any] = {
        "slot": slot.key,
        "content": queued_text_for_display(_row_content, user_origin=_shown_as_typed),
        "ts": ts,
        # Same state the row carries, so a live client and a page reload agree.
        # A later `chat_message_update` moves a `written` row to consumed or
        # requeued; a row already persisted as consumed is terminal.
        "steerState": _state,
    }
    if _retractable:
        push_payload[STEER_RETRACTABLE_META] = True
    # The row's own id, so the client stores it and the later state patch -- which
    # is keyed on `mid` -- can find this row. Without it the client row has no
    # `mid`, the mid-keyed patch matches nothing, and the promotion is a silent
    # no-op until the page is reloaded.
    _row_mid = (_row.get("meta") or {}).get("mid") if isinstance(_row, dict) else None
    if isinstance(_row_mid, str) and _row_mid:
        push_payload["mid"] = _row_mid
    if send_id:
        # Echoed back so the initiating tab reconciles its optimistic bubble by
        # id; omitted when absent so the payload shape is unchanged for sends
        # that never minted one.
        push_payload["sendId"] = send_id
    if attachments:
        push_payload["meta"] = attachments
    if quote:
        # Another open tab draws the steer row from this frame: without the
        # quote it would render the blockquote as text until a reload.
        push_payload.setdefault("meta", {}).update(quote)
    if knowledge:
        push_payload.setdefault("meta", {}).update(knowledge)
    if pastes:
        push_payload.setdefault("meta", {})[PASTES_META_KEY] = pastes
    if banner:
        push_payload.setdefault("meta", {})[CHAT_BANNER_META_KEY] = banner
    if relay_meta:
        # A peer's steer: an open tab draws the row from this frame, so without
        # the sender it would show the raw provenance prefix until a reload.
        push_payload.setdefault("meta", {})["relay"] = dict(relay_meta)
    if author:
        push_payload.setdefault("meta", {})[MESSAGE_AUTHOR_META_KEY] = dict(author)
    if card_meta:
        from kiro_crew.dashboard.decision_card_face import frame_card_meta

        push_payload.setdefault("meta", {}).update(frame_card_meta(card_meta))
    state.broadcast_ws("steer_push", push_payload)
    _rights = owner_origin or (bool(teammate_origin) and is_teammate_session(slot))
    if _state == STEER_STATE_WRITTEN and _shown_as_typed and _rights and not text_injected:
        # Still held, so a card open now is the one it was typed over. Without
        # this the steer waits behind the card until someone clicks it. Text the
        # owner did not type answers no card: it waits for the owner's own click.
        reject_approvals_superseded_by_steer(state, slot, spoken=spoken)
    if user_origin and not card_meta:
        from kiro_crew.dashboard import browser_continue

        browser_continue.forget(slot.key)  # their words lead the chat now
    return STEER_STEERED


#: Where a queue entry names the actor of the turn it will run as. Gateway-authored
#: (``meta`` is built by ``containment_meta``, never by a user), so it is as
#: structural as the ``kind`` tag beside it.
#:
#: It lives HERE rather than in ``chat_runner``, which re-exports it: this module is
#: where an entry's meta is assembled and ``chat_runner`` already imports from it, so
#: the stamp and the drain that reads it share one definition instead of a literal
#: spelled in two places.
TURN_ACTOR_META_KEY = "turnActor"

#: Sound-only queue provenance. True marks a run the server knows is automation:
#: a peer session's ``session_send`` or an app's own send. False marks words a
#: person edited or chose and overrides any unchanged automation actor. Request
#: metadata cannot set it. Queue restore drops True and may keep False, because
#: False can add a chime but cannot silence one.
SOUND_AUTOMATION_META_KEY = "_session_send_sound_automation"

#: Turn actors whose runs finish quietly unless they stop for the person, a subset
#: of the crew-log actors (``crew_log.emit_turn.ACTORS``). It is deliberately
#: narrower: an unclassified actor fails toward the chime instead of silently
#: hiding a reply. ``app`` is not in it: an app also relays what a person clicked,
#: sent or answered, so only the app turns the server knows are its own (an app's
#: Bot wake, an app's own send) carry an explicit True mark. Held here, not in
#: ``crew_log``, because the dashboard's boot path must not load the optional
#: crew-log package.
TURN_SOUND_AUTOMATION_ACTORS = frozenset({"crew", "cron", "autonudge", "subagent"})

#: Entry meta key marking a queued payload as turn CONTENT: the drain hands it to
#: the model as literal text and never reads its first word as a dashboard command.
#: Stamped by the channel hand-off (``channel_handoff._queue_arm``, and the requeue
#: of a channel steer the turn never consumed): a channel's own queue already
#: replays every entry with command interpretation off, because a queued ``/new``
#: or ``/clear`` is the sender's words waiting for the turn, not an instruction to
#: run when it ends. Without this mark the one path that crosses from a channel
#: into the dashboard queue would be the one path where a queued ``/clear`` wiped
#: the session. Deliberately a ``meta`` key, so the durable copy keeps it across a
#: restart: the mark only ever REMOVES a capability, so a hand-edited line that
#: carries it turns a command into prose and nothing more -- the opposite of the
#: provenance flags, which grant authority and are therefore never persisted.
COMMANDS_OFF_META_KEY = "commands_off"

#: Entry meta key keeping a queued payload's ``@prompt`` and ``$skill`` mentions as
#: text: stamped beside ``COMMANDS_OFF_META_KEY`` on a chat option tap, whose
#: label the model wrote. A separate key because a channel's typed text carries
#: commands-off too and still expands. Like that key, it only REMOVES something.
EXPANSIONS_OFF_META_KEY = "expansions_off"

#: Entry meta key asking for a BACKGROUND cold start for the turn the entry runs as,
#: whoever's provenance it carries. The bulk Resume stamps it on every entry it
#: queues: its request answers at once, so no person waits on any one of those
#: starts. The drain honours it only when every consumed entry carries it, so a
#: typed message drained beside it keeps its FOREGROUND start. A ``meta`` key, so
#: the durable copy keeps it; like ``COMMANDS_OFF_META_KEY`` it only ever REMOVES
#: something (a place in the person's class of the start queues).
START_BACKGROUND_META_KEY = "start_background"

#: The turn tasks the queue drain started from entries that ALL carried
#: ``START_BACKGROUND_META_KEY``: a bulk Resume's own turns and the retries they
#: queue for themselves. A bulk Resume reads it to keep its place in its bound
#: while a turn of its own hands over to such a retry; a turn started from a
#: person's message is never in it. Weak, so a finished task leaves on its own.
BACKGROUND_START_TASKS: "weakref.WeakSet[asyncio.Task[Any]]" = weakref.WeakSet()

#: Entry meta key marking a retry of a Bot's Heartbeat wake (``_queue_recovery``): it mirrors
#: only its reply, as the wake did. A queued Slack thread reply that may go unanswered
#: (``route_linked_thread``) carries it too. Honoured only when every consumed entry carries
#: it, so a person's message drained beside it keeps the normal mirror and is owed a reply.
MIRROR_REPLY_ONLY_META_KEY = "mirror_reply_only"


def queue_for_next_turn(
    state: "DashboardState",
    slot: "_ChatSlot",
    message: str,
    *,
    directive_user_origin: bool = False,
    directive_channel_origin: bool = False,
    directive_owner_origin: bool = False,
    directive_teammate_origin: Senders = (),
    send_id: str | None = None,
    attachments: dict[str, list[str]] | None = None,
    decision_strip: dict | None = None,
    turn_actor: str = "",
    channel_recipient: dict[str, Any] | None = None,
    quote: dict[str, Any] | None = None,
    commands_off: bool = False,
    composer_send: bool = False,
    author: dict[str, Any] | None = None,
    admission: dict[str, Any] | None = None,
    banner: str = "",
    queued_work: Any = None,
    knowledge: dict[str, Any] | None = None,
    pastes: list[dict[str, Any]] | None = None,
    source_channels: tuple[str, ...] = (),
    text_injected: bool = False,
    grant_mark: dict[str, str] | None = None,
) -> str:
    """Append *message* to the slot's queue and announce it; return the queue id.

    *grant_mark* is the server-set mark of an app's message in its own chat
    (``crew_api_app_chats.mark_meta``), kept on the entry and its drained row.

    *source_channels* are the channels admission judges the entry by. The entry
    carries them from the moment it joins the queue.

    *queued_work* is the fair-admission result for a parked send; its work id is
    stamped on the entry before the durable verdict, because the write weighs it.

    The running turn's teardown drains the queue, so this is how a message
    reaches a busy slot when steering is unavailable or not asked for.

    *composer_send* stamps :data:`COMPOSER_SEND_META`: the session's own human
    typed this into the composer, so the sub-agent hold releases it at the turn's
    end rather than parking it behind the wave. Only the composer passes it.

    *admission* supplies containment captured before an asynchronous queue path
    began; absent, it is captured here. A decision card's answer passes the whole meta
    it was saved with, and the entry takes that object, so it is the size it was saved at.

    *commands_off* stamps :data:`COMMANDS_OFF_META_KEY` on the entry: the drained
    turn hands the text to the model as content and never runs its first word as a
    dashboard command. Passed by the channel hand-off, whose text is a channel
    human's words crossing into this queue; the composer leaves it False, because
    a queued ``/clear`` typed into the session's own surface is that human's own
    command to run.

    *channel_recipient* is the channel conversation the message came FROM -- the
    address ``session_control.channel_recipient_meta`` builds (channel type,
    conversation id, the platform user the channel authorized) -- stamped onto the
    entry's ``meta`` under ``CHANNEL_RECIPIENT_META_KEY`` so a drain-time drop can
    be reported back to that conversation (``notify_channel_recipient_dropped``).
    Passed by ``channel_handoff`` for a channel human's text; the composer and the
    peer path leave it None and stamp nothing. One key, not a generic merge: the
    containment stamp is the drain's authorization input and nothing a caller
    passes here can reach it.

    *directive_channel_origin* marks the entry as a channel human's text
    (``_directive_channel_origin``), the mark the Slack linked-thread path stamps
    on its queued messages: channel authority is the narrower credential boundary,
    so the drained turn files any directive it issues as channel-created. Passed
    by a channel conversation resumed into this session; the composer leaves it
    False.

    *directive_owner_origin* marks the entry as the OWNER's words
    (``_directive_owner_origin``): the request that queued it passed
    ``is_host_owner_dashboard_request``, which a channel user's dashboard token or a
    Shared Crew teammate's does not. A crew-scoped session read needs it on every
    entry the turn consumes, and an entry with the user mark and not this one takes
    no chat mode (``deny_override.opener_is_outside``).

    *directive_teammate_origin* names the Shared Crew teammate whose own words the
    entry holds (``_directive_teammate_origin``, ``turn_sender.Senders``), which the
    drain reduces into the successor turn's ``_turn_teammate_sent`` and
    ``_turn_teammate_who``: the owner's turn rights in a session while they are admitted.

    *send_id* is the client-minted ``meta.sendId`` the plain send path persists
    on its user row, already passed through ``normalize_send_id`` by the caller.
    When present it is stamped onto the queue entry's meta: the drain unions
    every consumed entry's meta onto the row it writes, so this is what gives a
    QUEUED send's row the same ``meta.sendId`` a dispatched send's row gets --
    without it the drained row is id-less and a client that sent into a busy
    slot has no identity to prove its own delivery by (it would have to fall
    back to text, which a same-text resend or an injection can share). Additive:
    a send whose POST carried no usable id stores nothing here and the entry
    meta keeps the exact prior shape.

    *attachments* is the client's ordered attachment lists (``files``, ``dirs``),
    already reduced to lists of strings by ``attachment_meta``. Same reasoning
    as the id: a dispatched send persists ``meta.files`` on its row, and the
    renderer resolves each ``[attached_file N] path`` marker LOSSLESSLY against
    that list. A queued send's row had no such list, so the renderer fell back
    to a whitespace-bounded capture of the marker text and a path with a space
    (``/tmp/My Report.pdf``) came back as ``/tmp/My`` -- an attachment card that
    opens nothing. Stamping the lists onto the entry rides them onto the row.

    *decision_strip* is the ``message.steer`` decision row that chose THIS path
    (``decisions/points/message_steer.py``). It rides the entry meta for exactly
    the reason the id and the attachment lists do: the drain unions entry meta onto
    the row it appends, so this is the only way a QUEUED send's row carries the
    receipt for the decision that queued it. Absent on every send that was not
    decided, which keeps the entry's prior shape.

    *knowledge* is the send's :func:`knowledge_meta`, stamped on the entry and its
    ``queue_push`` frame so the queue card finds the knowledge envelope exactly.

    *pastes* is the send's :func:`~kiro_crew.dashboard.chat_paste_meta.paste_meta`:
    the drained row keeps them, so it draws the paste chips a dispatched send's
    row draws.

    *text_injected* stamps :data:`TEXT_INJECTED_META_KEY`: the person did not type
    the text, so the drained turn sends it as injected context and a picture it
    names stays a path.
    """
    # circular import: session_control imports this module at module level.
    from kiro_crew.dashboard.session_control import CHANNEL_RECIPIENT_META_KEY, containment_meta

    meta: dict[str, Any] = (
        dict(admission) if admission is not None else dict(containment_meta(state, slot))
    )
    if channel_recipient:
        meta[CHANNEL_RECIPIENT_META_KEY] = dict(channel_recipient)
    if turn_actor:
        # A queued turn reaches `_run_chat` through the DRAIN, not through the
        # caller, so a keyword on the dispatch cannot carry the actor across --
        # the entry's meta is the only thing that survives the wait, and
        # `_actor_for_queue_items` reads exactly this key. Unstamped, the drain
        # falls back to `user`, which files an app's send as a person's.
        meta[TURN_ACTOR_META_KEY] = turn_actor
    if send_id:
        meta["sendId"] = send_id
    if attachments:
        meta.update(attachments)
    if quote:
        # The whole-message quote rides the entry for the same reason the
        # attachment lists do: the drain unions entry meta onto the row it
        # writes, and without it the row would render its blockquote as text
        # instead of the card. Already bounded by
        # :func:`quote_meta`, which also redacted it when the sender was not
        # the session's own human.
        meta[QUOTE_META_KEY] = quote
    if decision_strip:
        meta["decisions_strip"] = decision_strip
    if commands_off:
        meta[COMMANDS_OFF_META_KEY] = True
    if text_injected:
        meta[TEXT_INJECTED_META_KEY] = True
    if composer_send:
        meta[COMPOSER_SEND_META] = True
    if author:
        # The server-derived author of a person's send (``attribution.author_meta``): the
        # drain unions it onto the row and charges the turn to that person.
        meta["author"] = dict(author)
    if banner:
        meta[CHAT_BANNER_META_KEY] = banner  # bounded and redacted by ``normalize_banner``
    if knowledge:
        meta.update(knowledge)
    if pastes:
        meta[PASTES_META_KEY] = pastes
    meta.update(grant_mark or {})
    channels: dict[str, Any] = {"source_channels": source_channels} if source_channels else {}
    qid = slot.queue_append(
        message,
        meta=admission if admission and queue_card_meta(admission) else meta,
        directive_user_origin=directive_user_origin,
        directive_channel_origin=directive_channel_origin,
        directive_owner_origin=directive_owner_origin,
        directive_teammate_origin=directive_teammate_origin,
        **channels,
    )
    if queued_work is not None:
        from kiro_crew.shared_crew import admission_entry as _sc_entry

        _sc_entry.stamp_queued_work(slot, qid, queued_work)
    # Append-only session ledger. The session id comes off the client the running
    # turn published on the slot -- a message is only queued because a turn IS
    # running, so it is there. No turn ordinal: this message belongs to no turn
    # yet, and it names the one it eventually runs as when that turn starts.
    # Deferred for the boot-path rule; see the note at the other call site.
    from kiro_crew.crew_log import emit as crew_log_emit

    crew_log_emit.on_message_queued(
        crew_log_emit.session_id_of(getattr(slot, "_acp_client", None)),
        source=slot.key,
        # "replace", not strict: a JSON body may carry a lone surrogate, which
        # strict UTF-8 refuses to encode. The message is ALREADY queued at this
        # point, so raising here would 500 the request while the queued message
        # still runs, and the retry would run it twice.
        size_bytes=len(message.encode("utf-8", "replace")),
        queued_seq=str(qid),
    )
    push: dict[str, Any] = {
        "slot": slot.key,
        # The same rule the queue view applies to the entry itself
        # (``queue_entry_is_user_origin``): as typed only for the session's own
        # human, and a channel author is not that reader.
        "content": queued_text_for_display(
            message, user_origin=directive_user_origin and not directive_channel_origin
        ),
        "ts": datetime.now(timezone.utc).isoformat(),
        "queue_id": qid,
    }
    if attachments:
        # The card this frame draws is what a cancel later restores from, on a
        # tab that never held the send's own composer state.
        push["meta"] = attachments
    if quote:
        push.setdefault("meta", {})[QUOTE_META_KEY] = quote
    push_identity = normalize_send_id(send_id)
    if push_identity:
        push.setdefault("meta", {})["sendId"] = push_identity
    if banner:
        push.setdefault("meta", {})[CHAT_BANNER_META_KEY] = banner
    if knowledge:
        push.setdefault("meta", {}).update(knowledge)
    if author:
        # Another open tab draws this send from the frame: without its author a
        # teammate's waiting message reads as the reader's own until it drains.
        push.setdefault("meta", {}).update(queue_author_meta(meta))
        from kiro_crew.dashboard.decision_card_face import frame_card_meta

        push["meta"].update(frame_card_meta(meta))
    # Accepted, and possibly not persisted: the write ceilings refuse an entry
    # past the count cap or the byte budget and the send is still accepted, so
    # that case is logged at WARNING and drawn on the card this frame makes.
    if not warn_if_not_durable(slot.durable_source(), qid, slot.key):
        push.setdefault("meta", {})["durable"] = False
    from kiro_crew.dashboard import responsive_chat as _rc

    _rc.mark_written_on_push(slot, qid, push)
    state.broadcast_ws("queue_push", push)
    start_queue_persist(state, slot)
    return qid


def start_queue_persist(state: "DashboardState", slot: "_ChatSlot") -> None:
    """Begin the durable write for a just-queued prompt, off the event loop.

    Called from both places a prompt is accepted onto a slot queue: the busy-slot
    path in this module, and the sub-agent hold branch in ``chat_api/chat_send``. Both
    accept a prompt onto the queue, so both must start the write that keeps it; an
    accept from one path and a write from only the other is the asymmetry this
    seam exists to prevent.

    The prompt's transcript row is written by the DRAIN, so between this accept
    and that drain the queue is the ONLY record of the user's words. Waiting for
    the periodic flush would leave that window as wide as the flush interval, and
    a gateway restart inside it is exactly how the prompt disappears.

    Started, not awaited. This function's caller answers the send synchronously,
    and the acknowledgment keeps the repository's existing meaning — accepted in
    memory, durable on a flush (``_save_slot_to_history``: "an edit is
    acknowledged when it lands in memory and persists on a later flush") — so
    the residual window is now one save's duration rather than one interval's.
    Making it a precondition instead would mean refusing a queued send on a slow
    or failing disk, which takes the user's words away at the one moment they
    cannot be re-read from the transcript.

    Self-limiting: the save is skipped unless the slot is dirty or its queue
    drifted from disk, so a burst of queued sends does not become a burst of
    transcript rewrites, and anything this pass skips stays owed to the periodic
    flush.

    Single-flight per slot. Two writers would each snapshot the queue
    independently, and the transcript's file lock orders their COMMITS, not their
    reads: the writer that snapshotted ``[q1]`` can acquire the lock after the one
    that snapshotted ``[q1, q2]`` and put the older value back. The drift check
    still leaves ``q2`` owed to the periodic flush, so nothing is lost forever —
    but a restart inside that interval loses an acknowledged prompt, which is the
    whole window this function exists to close. So one writer STARTED HERE runs
    per slot at a time and a send arriving mid-write records the debt for it to
    settle.

    Its scope is exactly that, and no wider: the periodic ``_flush_dirty_slots``
    pass and ``chat_summary``'s own ``flush_slot_now`` are separate writers that
    this flag does not gate, so an immediate write can still interleave with one
    of those. What that interleaving cannot do is put an older queue value back on
    disk: inside ``_locked(history_key)`` the save compares the slot's
    committed-queue witness against the value it held when it read the queue and
    refuses when another writer has committed in between
    (``_queue_snapshot_is_stale``). A refused pass leaves the queue owed by the
    drift check, so losing that race costs one flush interval of lag rather than
    an acknowledged prompt.
    """
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        # No loop here (a synchronous test or tool call): the periodic flush
        # owns the write, exactly as before.
        return
    if slot._queue_persist_inflight:
        # Owed, not dropped: the in-flight writer runs one more pass on the way
        # out if the queue still differs from what it wrote. Both this function
        # and the done callback run on the event loop, so these two fields need
        # no lock — the executor thread never touches them.
        slot._queue_persist_owed = True
        return
    slot._queue_persist_inflight = True
    # NEVER on the loop: this writes the transcript file.
    future = loop.run_in_executor(None, state.flush_slot_now, slot)
    future.add_done_callback(lambda done: _finish_queue_persist(state, slot, done))


def _finish_queue_persist(
    state: "DashboardState", slot: "_ChatSlot", future: "asyncio.Future[Any]"
) -> None:
    """Release the single-flight and settle a prompt that arrived mid-write.

    The follow-up is conditional on ``queue_persist_pending``, so a send whose
    entry the finished pass already carried costs nothing. Clearing the debt
    BEFORE the follow-up is what bounds the chain: each pass settles everything
    accumulated during it, and a pass with nothing owed starts nothing.
    """
    slot._queue_persist_inflight = False
    _log_queue_persist_failure(future)
    owed = slot._queue_persist_owed
    slot._queue_persist_owed = False
    if owed and slot.queue_persist_pending:
        start_queue_persist(state, slot)


def _log_queue_persist_failure(future: "asyncio.Future[Any]") -> None:
    """Report a failed background queue write; the flush still owes it."""
    if future.cancelled():
        return
    exc = future.exception()
    if exc is not None:
        logger.warning("Queued-prompt persist failed; the flush still owes it", exc_info=exc)


def queue_author_meta(meta: Any) -> dict[str, Any]:
    """A queue entry's server-derived author (``attribution.author_meta``), for its
    ``queue_push`` frame and its slot-detail listing; ``{}`` when it carries none.

    A surface that draws a waiting send as a message bubble (a crewmate's chat)
    reads it to tell a teammate's send from the reader's own. Never a client
    claim: the entry's author is stamped by the server when the send is accepted.
    Read through ``message_author`` as the drain's ``queue_pop`` reads it and
    written in the row's stamp shape (``author_stamp``), so the waiting card and
    the drained row name the same public, bounded principal.
    """
    if not isinstance(meta, dict) or not isinstance(meta.get(MESSAGE_AUTHOR_META_KEY), dict):
        return {}
    return {MESSAGE_AUTHOR_META_KEY: author_stamp(message_author(meta))}


def queue_entry_view(item: dict[str, Any]) -> dict[str, Any]:
    """The wire form of one queue entry: ``id``, ``content``, and ``meta``
    holding its attachment lists when it carries any.

    ``content`` passes :func:`queued_text_for_display`: as typed for an entry
    the session's own human wrote (:func:`queue_entry_is_user_origin`),
    display-redacted for every other origin.

    One serializer for the three slot-detail ``queue[]`` sites (the
    ``queue_edit`` frame reads the same lists off its entry directly, having
    already redacted the text), so the lists cannot be echoed on one and
    dropped on another. Without them the client rebuilds the entry from ``content`` alone
    and a cancel falls back to a whitespace-bounded marker parse, which
    truncates a spaced path or leaves the marker in the composer verbatim. The
    ``meta`` key is the same one the ``queue_push`` and ``queue_pop`` frames
    use for these lists, so the client reads one shape however the entry
    reaches it; it is omitted, not emptied, for an entry without attachments
    so that entry's shape is unchanged. The lists pass
    :func:`attachment_meta`, which redacts each path whatever the entry's
    origin, so a user-origin entry's paths stay redacted even though its
    ``content`` does not.
    """
    view: dict[str, Any] = {
        "id": item["id"],
        "content": queued_text_for_display(
            item["content"], user_origin=queue_entry_is_user_origin(item)
        ),
    }
    send_id = normalize_send_id((item.get("meta") or {}).get("sendId"))
    if send_id:
        view["meta"] = {"sendId": send_id}
    attachments = attachment_meta(item.get("meta"))
    if attachments:
        view.setdefault("meta", {}).update(attachments)
    # Redacted unless the entry is the session's own human's (an entry restored
    # from disk carries no origin stamp and so stays redacted), the same rule
    # the entry's text follows in `queued_text_for_display`.
    quote = quote_meta(item.get("meta"), user_origin=queue_entry_is_user_origin(item))
    if quote:
        view.setdefault("meta", {}).update(quote)
    if banner := banner_meta(item.get("meta")):
        view.setdefault("meta", {}).update(banner)
    if knowledge := knowledge_meta(item.get("meta")):
        view.setdefault("meta", {}).update(knowledge)
    if author := queue_author_meta(item.get("meta")):
        view.setdefault("meta", {}).update(author)
    from kiro_crew.dashboard.decision_card_face import frame_card_meta

    if card := frame_card_meta(item.get("meta")):
        view.setdefault("meta", {}).update(card)
    # The structural kind tag rides in ``meta`` so the queue card can classify
    # a system entry (an MCP-App message, for one) without parsing its text —
    # the same enqueue-time source the server's own drain reads, and the same
    # ``meta.kind`` spelling transcript rows use (e.g. compaction). Omitted for
    # a plain user prompt so its shape is unchanged.
    kind = item.get("kind")
    if isinstance(kind, str) and kind:
        view.setdefault("meta", {})["kind"] = kind
    # The display label the producer stamped beside the containment snapshot
    # rides with the kind — without it a reloaded queue card renders the
    # generic "app" attribution instead of the app's own name.
    for key in ("appLabel", "webhookLabel"):
        if isinstance(label := (item.get("meta") or {}).get(key), str) and label:
            view.setdefault("meta", {})[key] = label
    if isinstance((item.get("meta") or {}).get(AUTOMATION_STEER_META), dict):
        view.setdefault("meta", {})[AUTOMATION_STEER_WIRE_KEY] = True
    # Entries loaded from disk on restart carry RESTORED_QUEUE_KEY=True.
    # Projecting this as a boolean lets the client skip a restored queued row
    # when deciding whether to offer Resume — matching the backend gate in
    # continue_slot_turn that checks RESTORED_QUEUE_KEY.
    if item.get(RESTORED_QUEUE_KEY):
        view.setdefault("meta", {})["restored"] = True
    # Whether the entry waits for a person (``is_held_queue_entry``): restored
    # provenance alone is not that state, since a restored card the person chose
    # or the startup drain accepted is sent without another action.
    if is_held_queue_entry(item):
        view.setdefault("meta", {})["held"] = True
    edit_rev = item.get("edit_rev")
    if isinstance(edit_rev, int) and not isinstance(edit_rev, bool):
        view["editRev"] = edit_rev
    return view


def queue_view(
    queue: list[dict[str, Any]],
    refused: set[str] | None = None,
    written: set[str] | None = None,
) -> list[dict[str, Any]]:
    """The slot-detail ``queue[]`` field: :func:`queue_entry_view` per entry, with
    ``meta.durable: false`` on each prompt the durable write will not keep. Judged
    on this read, so a refresh corrects the verdict a ``queue_push`` frame drew.

    A caller rendering a trimmed copy of the queue passes ``refused``, read off the
    LIVE entries: the writer weighs fields such a copy drops (source channels, the
    system-entry stamps), so judging the copy would mark the wrong prompts.

    ``written`` holds the ids whose user row is already in the transcript
    (``responsive_chat.row_already_written``, read off the live slot): each gets
    ``meta.written: true``, because the cancel and edit endpoints refuse such an
    entry and the card must not offer either. A put-back entry among them also gets
    ``meta.withdrawable: true``: its cancel is allowed, its edit still refused."""
    snapshot = list(queue)
    if refused is None:
        refused = refused_durable_ids(snapshot)
    views = [queue_entry_view(item) for item in snapshot]
    for item, view in zip(snapshot, views):
        if view["id"] in refused:
            view.setdefault("meta", {})["durable"] = False
        if written and view["id"] in written:
            view.setdefault("meta", {})["written"] = True
            if item.get(PUT_BACK_KEY):
                view["meta"]["withdrawable"] = True
    return views
