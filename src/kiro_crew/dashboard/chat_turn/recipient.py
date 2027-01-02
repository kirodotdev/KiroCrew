"""Who a cross-surface delivery may reach and the delivery itself: the recipient principal
ladder, the channel target, and the linked-Slack and cross-surface legs."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from kiro_crew import redaction_seams
from kiro_crew.dashboard.chat_utils import (
    RecoveryPayload,
    is_synthetic_recovery_item,
    slack_mirror_is_paused,
)
from kiro_crew.dashboard.session_notice_marks import _session_notice_is_new
from kiro_crew.dashboard.slack_reconnect_wait import wait_for_slack_reconnect
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.messaging.display_safety import redact_for_display
from kiro_crew.messaging.egress import channel_egress_parts, send_channel_parts
from kiro_crew.messaging.link import (
    CHAT_TYPE_DIRECT,
    parse_session_key,
    split_namespaced_channel_id,
)
from kiro_crew.messaging.outbound_files import (
    OutboundFile,
    extract_local_refs_off_loop,
    iter_local_refs,
    strip_url_syntax,
)
from kiro_crew.messaging.renderer import MIRROR_ECHO_LABEL, split_options_trailer
from kiro_crew.messaging.upload_gate import uploads_restricted
from kiro_crew.messaging.workflow_markers import mirror_text
from kiro_crew.mirror_admission import admission_required, verify_mirror_admission
from kiro_crew.platform import redact_via_context
from kiro_crew.span_rewrite import rewrite_spans

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_runner import (
        _RECIPIENT_LOGGED,
        _RECIPIENT_LOGGED_CAP,
        SLACK_NAMESPACE,
        STOP_REASON_CANCELLED,
        _reply_by_voice,
        append_and_surface,
        code_channel_post_thread,
        logger,
        mirror_is_paused,
        sel,
    )


def _session_principal(session_key: str) -> str:
    """The platform user id a DIRECT session key names, or ``""``.

    The persisted ``ChannelLink`` records a conversation, and a conversation id is
    what made a revoked recipient unanswerable for the transports whose conversation
    id is not their user id. The session KEY carries the peer: the canonical grammar is
    ``{surface}:{agent}:{chat_type}:{scope…}`` and for a 1:1 DM the scope is exactly
    the peer's platform id. Parsing goes through ``messaging.link.parse_session_key``
    because that module is the ONE canonical address parser (RFC §9 rule 4); a second
    decomposition here would drift from the grammar the keys are built with.

    Derived from the KEY ALONE, deliberately. Two other records name a peer and
    neither is safe here, because a principal is only usable if it describes the
    conversation the link points at:

    * the session's stored channel value (``{namespace}:{user_id}``) is written ONCE,
      when the session is created, while the origin/mirror link is rewritten on
      later turns. Under a ``unified`` bucket -- which collapses several peers' 1:1
      DMs into one session on purpose -- the two therefore drift: the attribution can
      name the peer who created the session while the link points at a different
      peer's conversation. Authorizing against it would check the wrong person and
      pass, which is worse than declining to name one.
    * a **forum or group** scope is ``(chat_id, thread_id)``, so its audience is a
      room and no single principal owns it. Returning ``scope[0]`` would hand a
      supergroup id to a check that tests USER rosters.

    Empty therefore means "the key does not name one principal", never "no principal
    is authorized". A transport whose other rosters can still judge the route (a
    Discord thread against its thread allow-list) uses them; one with nothing left to
    consult refuses, because this feeds a network egress boundary.

    A third source IS consulted, but by the ladder rather than here, and only when
    this returns ``""``: the peer the mirror link recorded when the GATEWAY admitted
    it (``ChannelLink.principal``), under a MAC the gateway alone can mint over the
    session key and the whole location (``ChannelLink.admission``, see
    :func:`_recipient_principal`). That record is free of the drift above because
    it is written in the same write as the conversation id it describes and signed
    together with it, so a row rewritten, moved or unsigned by anything but the
    gateway fails to verify; the transport's own record of the conversation
    (``MessagingTransport.direct_peer_of``) must agree with it whenever the
    transport has one. That is what serves a dashboard-born session mirrored to a
    Discord DM, whose key names nobody and whose DM channel id cannot be tested
    against a user roster.
    """
    parsed = parse_session_key(session_key)
    if parsed is None or parsed.chat_type != CHAT_TYPE_DIRECT or len(parsed.scope) != 1:
        return ""
    return parsed.scope[0]


def _link_principal(link: Any) -> str:
    """The peer a mirror link records as the one its conversation was admitted for,
    or ``""`` when the link names none (or predates the field). Trusted only under
    the row's gateway admission: see :func:`_recipient_principal`."""
    return str(getattr(link, "principal", None) or "")


def _attested_peer(transport: Any, conversation_id: str) -> str:
    """What the transport itself attests about who *conversation_id* belongs to.

    ``MessagingTransport.direct_peer_of`` -- for Discord the ``dm_channel_id ->
    user_id`` pairing its client learns when it opens a DM or an authorized message
    arrives in one. ``""`` for a transport without the hook, one that keeps no such
    record, an id it never placed, and a hook that raised: "not on record", which the
    ladder treats as no contradiction rather than as a refusal, since the admitted
    record is what it is checking against. Defense in depth over that record, never
    a substitute for it.
    """
    attest = getattr(transport, "direct_peer_of", None)
    if attest is None or not conversation_id:
        return ""
    try:
        return str(attest(conversation_id) or "")
    except Exception:
        logger.debug(
            "cross-surface: DM peer attestation failed; treating as unrecorded", exc_info=True
        )
        return ""


def _recipient_principal(session_key: str, link: Any, transport: Any) -> str:
    """The principal the per-send recipient check is handed for *link*.

    The session KEY first, exactly as :func:`_session_principal` reads it, so every
    key that names a peer keeps its established reading. When the key names nobody
    -- a dashboard-born ``chat-*`` key, the shape a mirror made from the dashboard
    menu or a Discord ``!sessions`` pick hangs off -- the answer is the peer the
    link recorded when the gateway admitted it (:func:`_link_principal`), and it is
    handed in only under two conditions:

    * the row's ADMISSION verifies (:func:`verify_mirror_admission`): a MAC the
      gateway alone can mint, over this session key and the whole location. The
      session map is writable by in-sandbox code, so without it a row rewritten to
      name an allow-listed user for a revoked user's DM, or to aim one session's
      replies at another allow-listed user's DM, would be authorized against the
      wrong person and pass. A row with no admission, one that does not verify, and
      one signed under a rotated key are refused, audited, and logged once, and the
      remedy is named: re-link the session, which mints a fresh record;
    * the transport's own record of the conversation, when it has one, AGREES
      (:func:`_attested_peer`, defense in depth): a pairing the client learned on its
      authorized paths that names someone else refuses the send whatever the record
      says. A transport that knows nothing -- the ordinary state right after a
      restart, before the peer has written into the DM -- confirms nothing and
      contradicts nothing, so the verified record stands and this leg admits the
      mirror across a restart with no inbound message. (Discord's REST ladder keeps
      its own mid-send re-check over the pairing alone, so a send that hits one of
      that ladder's waits before the pairing is re-learned is still refused there;
      a send that never waits is delivered.)

    The roster still decides, per send, whether the named peer is admitted.
    """
    named = _session_principal(session_key)
    if named:
        return named
    hint = _link_principal(link)
    if not hint:
        return ""
    channel_type = str(getattr(link, "channel_type", "") or "channel")
    channel_id = str(getattr(link, "channel_id", "") or "")
    if not verify_mirror_admission(session_key, link):
        _audit_admission_refusal(session_key, link)
        _log_once(
            ("unadmitted", channel_type, channel_id),
            logging.WARNING,
            "cross-surface: the %s mirror link names a peer but carries no valid gateway "
            "admission (an unsigned or rewritten row, or a rotated signing key); refusing "
            "the send. Re-link the session from the dashboard to restore delivery",
            channel_type,
        )
        return ""
    attested = _attested_peer(transport, channel_id)
    if attested and attested != hint:
        # The transport learned, on its own authorized paths, that this conversation
        # belongs to someone else. Its record outranks the admitted one -- a wrong
        # record here is stale at best -- and the disagreement is worth a louder
        # line than the ordinary refusal. Ids stay out of the log, as everywhere on
        # this path.
        _audit_admission_refusal(session_key, link, outcome="contradicted")
        _log_once(
            ("contradicted", channel_type, channel_id),
            logging.WARNING,
            "cross-surface: the %s mirror link's admitted peer disagrees with the "
            "transport's own record of the conversation; refusing the send",
            channel_type,
        )
        return ""
    return hint


def _is_origin_location(state: Any, session_key: str, link: Any) -> bool:
    """Whether *link* is the conversation the gateway saw *session_key* read in.

    ``SessionManager.get_origin_link`` is held in gateway memory and written only
    by a transport's inbound path from the conversation's real send target, so it
    is out of reach of in-sandbox code. Compared by location; any failure to read
    it answers ``False``.
    """
    getter = getattr(getattr(state, "sessions", None), "get_origin_link", None)
    if getter is None:
        return False
    try:
        origin = getter(session_key)
    except Exception:
        return False
    if origin is None:
        return False
    try:
        return all(
            getattr(origin, name, None) == getattr(link, name, None)
            for name in ("channel_type", "channel_id", "thread_id")
        )
    except Exception:
        return False


def _key_named_row_admitted(state: Any, session_key: str, link: Any) -> bool:
    """Whether a send to *link* on behalf of *session_key* may proceed past the row.

    Answers ``True`` outright for a session whose key names nobody (a dashboard
    ``chat-*`` key): its row is judged by :func:`_recipient_principal`. For a
    KEY-NAMED session (``mirror_admission.admission_required``) the recipient check
    is handed the peer off the KEY, so it cannot tell which conversation the row
    points at, and the session map is writable by in-sandbox code: a row whose
    ``channel_id`` was rewritten to another allow-listed user's DM would pass and
    deliver this session's replies, cron results and notices there. Such a row is
    admitted only when

    * its admission verifies (:func:`verify_mirror_admission`): a MAC the gateway
      minted over this key and this whole location when the conversation's own peer
      bound it or a dashboard / ``!sessions`` link authorized it; or
    * it IS the conversation the gateway saw this session read in
      (:func:`_is_origin_location`), a record no agent can write; or
    * it addresses the key's own peer by id, on the key's own channel, with no
      thread: the peer the roster check is handed is then the very destination,
      so a rewrite cannot move it.

    Anything else -- an unsigned row from before rows were signed, a rewritten or
    moved one, one signed under a rotated key -- is refused, audited, and logged
    once naming the remedy: re-bind it from the conversation or the dashboard.
    """
    if _key_named_row_verified(state, session_key, link):
        return True
    channel_type = str(getattr(link, "channel_type", "") or "channel")
    _audit_admission_refusal(session_key, link)
    _log_once(
        ("unadmitted-key-named", channel_type, str(getattr(link, "channel_id", "") or "")),
        logging.WARNING,
        "cross-surface: a %s channel session's mirror row carries no valid gateway "
        "admission (written before rows were signed, rewritten outside the gateway, or "
        "signed under a rotated key); refusing the send. Re-bind it: send a message or "
        "the channel's link command in that conversation, or re-link from the dashboard",
        channel_type,
    )
    return False


def _key_named_row_verified(state: Any, session_key: str, link: Any) -> bool:
    """The decision :func:`_key_named_row_admitted` takes, with no audit and no log.

    Also asked by the dashboard-turn leg after a refused send, to tell the user why
    the reply did not reach the channel; it never admits anything the leg refused.
    """
    if not admission_required(session_key):
        return True
    if verify_mirror_admission(session_key, link):
        return True
    if _is_origin_location(state, session_key, link):
        return True
    peer = _session_principal(session_key)
    parsed = parse_session_key(session_key)
    if (
        peer
        and parsed is not None
        # A user id means that user only on its own surface: the same digits on
        # another channel are someone else, so a cross-channel row stays signed.
        and getattr(link, "channel_type", None) == parsed.surface
        and not getattr(link, "thread_id", None)
        and getattr(link, "channel_id", None) == peer
    ):
        # Addressed to the key's own peer by id: where a conversation id IS the
        # user id (Telegram, iMessage) and the cron leg's user-id rung, which
        # resolves the postable DM through the transport for exactly this peer.
        return True
    return False


def _audit_admission_refusal(session_key: str, link: Any, *, outcome: str = "unverified") -> None:
    """SEL-record a mirror admission that did not hold. Guarded like every other
    audit write on this path: a failed audit must not crash the send leg.

    ``caller`` and ``source`` are in-tree constants, never values off the row: the
    row comes from a file in-sandbox code can write, and those two fields land in
    the append-only log verbatim, so a credential planted in a ``channel_id`` would
    be published unredacted. The identifiers go into ``resources``, which is
    redacted and clipped on the way in.
    """
    try:
        sel().log_api_access(
            caller="cross-surface",
            operation="channel.mirror_admission",
            outcome=outcome,
            source="session_map",
            resources=(
                f"{session_key} -> {getattr(link, 'channel_type', '')}:"
                f"{getattr(link, 'channel_id', '') or 'unknown'}"
            ),
        )
    except Exception:
        logger.debug("SEL logging failed for a mirror admission refusal", exc_info=True)


def _marker_digest(marker: tuple[str, str, str]) -> str:
    """The fixed-length key the said-once set retains for *marker*."""
    material = b"\x00".join(part.encode("utf-8", "surrogatepass") for part in marker)
    return hashlib.sha256(material).hexdigest()


def _log_once(marker: tuple[str, str, str], level: int, message: str, *args: Any) -> None:
    """Log *message* at *level* the first time *marker* is seen, at DEBUG after."""
    key = _marker_digest(marker)
    if key in _RECIPIENT_LOGGED:
        logger.debug(message, *args)
        return
    if len(_RECIPIENT_LOGGED) >= _RECIPIENT_LOGGED_CAP:
        _RECIPIENT_LOGGED.clear()
    _RECIPIENT_LOGGED.add(key)
    logger.log(level, message, *args)


def _authorize_recipient(
    transport: Any,
    channel_type: str,
    conversation_id: str,
    thread_id: str | None,
    *,
    principal: str,
    session_key: str,
    audit_allowed: bool = False,
) -> bool:
    """Decide and SEL-audit RECIPIENT authorization for one proactive target.

    The ONE spelling of the recipient decision, shared by the ladder's own
    recipient leg and the mirror-link creation handler's post-resolve
    re-decision, so the two cannot drift: hardening the check (principal
    derivation, thread semantics, audit shape) lands on both paths at once,
    and a caller that opts out of the ladder leg is handed the exact function
    it is obligated to call against the resolved id.

    Fails closed on a raising transport — an allow-list check that errored has
    authorized nobody, and this feeds a network egress boundary. A denial is
    always SEL-audited (``channel.proactive_send_authorize`` / ``denied``): a
    revoked recipient silently losing its messages looks exactly like an idle
    agent. ``audit_allowed=True`` records the ALLOWED outcome too — the
    mirror-link creation contract, where the decision sits beside the
    resolver's both-outcome audit and admits a recipient once per link. The
    per-send ladder legs keep denial-only, deliberately: they run per delivered
    unit (a mirror backfill re-enters the ladder for every message), so an
    allowed record there would write an audit row per mirrored message.

    The SEL write itself is guarded: an audit-log failure must not turn a
    decided outcome into a crashed send path, and the miss is logged.
    """
    try:
        permitted = bool(transport.may_send_to(conversation_id, thread_id, principal=principal))
    except Exception:
        logger.warning(
            "outbound recipient authorization check failed for %s; refusing (fail-closed)",
            channel_type,
            exc_info=True,
        )
        permitted = False
    if not permitted or audit_allowed:
        try:
            sel().log_api_access(
                caller=str(conversation_id or "unknown"),
                operation="channel.proactive_send_authorize",
                outcome="allowed" if permitted else "denied",
                source=channel_type,
                resources=f"{session_key} -> {channel_type}",
            )
        except Exception:
            logger.debug("SEL logging failed for outbound authz decision", exc_info=True)
    return permitted


def _resolve_channel_target(
    state: Any,
    session_key: str,
    link: Any,
    *,
    principal: str | None = None,
    check_recipient: bool = True,
) -> Any:
    """Resolve ``(link, transport)`` through the cross-surface send ladder.

    *principal* lets a caller that has ALREADY established the recipient
    authoritatively supply it, instead of having it derived from *session_key*.
    ``session_control``'s drop notice is the case: it supplies the peer the
    dropped entry's own metadata recorded alongside the conversation id.
    ``None`` means derive; a string is used verbatim.

    *check_recipient* lets a caller whose link does not yet name a conversation
    opt out of the recipient leg. Two run this ladder on the CONFIGURED-TARGET
    spelling (``user:<id>``) because channel-scope governance must precede
    ``resolve_configured_target``'s possible network side effect: the
    mirror-link creation pre-check (``chat_mirror.api_chat_slot_mirror_link``)
    and the proactive owner DM (``handlers/messaging._deliver_channel_dm``). But
    ``may_send_to`` is a recipient predicate over conversation ids, so that
    spelling can never match a roster of bare ids and the leg would refuse
    every allow-listed recipient. ``False`` skips ONLY the recipient leg;
    governance and transport capability still gate the resolve, and the caller
    MUST re-decide recipient authorization against the resolved conversation id
    via :func:`_authorize_recipient` — the same function this leg runs — or
    revocation stops being enforced on that path.
    Every persisted-link caller keeps the default.

    This is the shared capability/governance seam for both actual mirror
    delivery and the dashboard's read-only ``links[].live`` projection.  It
    intentionally skips Slack, whose dedicated client and streaming path are
    not registered in ``channel_transports``.
    """
    if link is None or link.channel_type == SLACK_NAMESPACE or not link.channel_id:
        return None
    try:
        from kiro_crew.platform.context import PlatformCompositionError
        from kiro_crew.platform.governance_profiles import vet_and_audit

        # vet_and_audit == governance_permits + a SEL governance-decision record
        # for BOTH grant and denial. Every call here is a real send/link
        # decision (the read-only links[].live projection uses the in-memory
        # state._channel_link_is_live instead), so a governance decision at this
        # egress chokepoint MUST land in the SEL trail — the security contract
        # requires every permission decision to be audited.
        decision = vet_and_audit(
            "channels",
            link.channel_type,
            session_key=session_key,
            tool_name="chat.channel_mirror",
            # fail_closed=True: this is an EGRESS chokepoint on a network
            # surface, so a degraded governance evaluation must DENY rather than
            # degrade-to-permit. vet_and_audit forwards this to
            # governance_permits, which swallows its own internal errors and
            # returns a non-permissive Decision under fail_closed. Matches the
            # other "channels"-scope gates: messaging/identity.py,
            # slack/gateway.py, dashboard/handlers_system.py.
            fail_closed=True,
        )
        # Default False, not True: a Decision without ``permitted`` is an
        # unusable answer from a gate, and must not read as permission.
        if not getattr(decision, "permitted", False):
            logger.info(
                "cross-surface: outbound to %s denied by governance policy; " "skipping mirror",
                link.channel_type,
            )
            return None
    except PlatformCompositionError:
        # A composition error means the governance ceiling itself is invalid.
        # governance_permits deliberately re-raises it rather than degrading;
        # swallowing it here would defeat that contract and let a broken
        # ceiling read as an ordinary skip.
        raise
    except Exception:
        logger.debug(
            "cross-surface: governance check failed for %s; skipping mirror " "(fail-closed)",
            link.channel_type,
            exc_info=True,
        )
        return None
    transport = state.get_channel_transport(link.channel_type)
    if transport is None or not transport.capabilities.supports_proactive_send:
        logger.debug(
            "cross-surface: skip mirror to %s (transport=%s, proactive=%s)",
            link.channel_type,
            transport is not None,
            getattr(
                getattr(transport, "capabilities", None),
                "supports_proactive_send",
                None,
            ),
        )
        return None
    # Re-decide RECIPIENT authorization, not just channel-scope governance. The
    # link is persisted, so it outlives the roster that authorized it: dropping a
    # recipient from a channel's allow-list and restarting leaves every proactive
    # leg (cron result, compaction notice, subagent completion) still resolving
    # and still sending. Governance above answers "may this session use the
    # telegram channel at all", which is a different question and stays permitted.
    #
    # Fail closed on a raising transport: an allow-list check that errored has not
    # authorized anybody, and this is a network egress boundary.
    #
    # Skipped only under check_recipient=False (see the docstring): a link that
    # carries a configured-target id instead of a conversation id cannot be
    # judged here, and its caller re-decides against the resolved id.
    #
    # The derived principal reads the session key first and, when that names
    # nobody, the peer the GATEWAY admitted on the link -- trusted only under the
    # row's admission MAC, with the transport's own pairing as defense in depth
    # (``_recipient_principal``): a dashboard-born key names nobody, and for a
    # Discord DM the conversation id alone cannot answer, so without that record
    # every dashboard-driven reply into such a mirror would be refused right here.
    if not check_recipient:
        return link, transport
    # A KEY-NAMED session's principal comes off its key, so the roster check
    # below cannot tell WHICH conversation the row points at: the row itself must
    # be one the gateway wrote (``_key_named_row_admitted``). A caller-supplied
    # principal came with its own in-memory conversation id and is judged as is.
    if principal is None and not _key_named_row_admitted(state, session_key, link):
        return None
    if not _authorize_recipient(
        transport,
        link.channel_type,
        link.channel_id,
        link.thread_id,
        principal=(
            _recipient_principal(session_key, link, transport) if principal is None else principal
        ),
        session_key=session_key,
    ):
        logger.info(
            "cross-surface: outbound to %s refused - recipient not allow-listed",
            link.channel_type,
        )
        return None
    return link, transport


def _resolve_mirror_target(state: Any, session_key: str) -> Any:
    """Resolve a session's outbound mirror through the shared send ladder."""
    return _resolve_channel_target(
        state,
        session_key,
        state.sessions.get_mirror_link(session_key),
    )


def cross_surface_withheld(state: Any, slot: Any) -> bool:
    """Whether *slot*'s turn must NOT publish its reply to a linked channel.

    True when the containment holding NOW is not the containment an admission this
    turn rests on was made under -- a peer steered this turn, or this turn was
    ADMITTED to a session-control verb or a work-ledger route (the caller-side
    gates record the caller's own containment through
    ``session_control.record_audience_admission``, since what those return -- a
    peer's transcript, a roster, a ledger -- becomes part of the reply). Asked by
    the Slack legs, synchronously with the publication each guards, which is the
    only place the answer cannot go stale: a link bound at any point before this
    moment is effective, and a reply already sent cannot be recalled. The
    channel-neutral leg (``_deliver_cross_surface_reply``) does not ask it: that leg
    resolves its target from one read of the binding and judges THAT row through
    ``session_control.publication_withheld`` -- the same comparison -- so its
    decision and its delivery cannot straddle a retarget.

    Neither writer can answer this on its own behalf. A sender records the admission
    before its RPC and keeps it for the whole turn, because a check it runs when the
    RPC returns says nothing about a mirror bound between then and the reply; a reader
    records and returns, and its reply publishes later still. So the writer's job is
    to record (and, for a steer, to stop the turn on what it can see); the decision
    about publishing belongs to the publisher.

    Costs the channel audience nothing when nothing moved -- the comparison is exact
    rather than precautionary. Withholds only when a constraint that
    ``authorize_target`` refuses newly holds, and then the transcript still keeps the
    reply.
    """
    fences = getattr(slot, "_steer_audience_fences", None)
    if not fences:
        return False
    # circular import: session_control imports this package's modules at module level.
    from kiro_crew.dashboard.session_control import containment_snapshot, newly_held_constraints

    now = containment_snapshot(state, slot, on_probe_failure=True)
    return any(newly_held_constraints(now, admission) for admission in fences.values())


def slack_publication_withheld(state: Any, slot: Any, channel_id: Any, thread_ts: Any) -> bool:
    """Whether *slot*'s turn must NOT publish to the Slack thread its legs cached.

    The Slack legs post to the ``(channel, thread)`` they read ONCE at turn start, so
    the room they publish to is not the binding holding now. A Slack thread unlinked
    mid-turn is therefore in neither side of :func:`cross_surface_withheld`'s
    comparison -- the admission a gate recorded after the unlink names no Slack room,
    and the live binding names none -- while the cached destination still receives the
    reply: an operator who unlinks the shared thread and mirrors the tab to their own
    DM before a transcript read would have that read posted into the thread they just
    left. Judged here as the room the leg actually posts to
    (``session_control.publication_withheld`` over a binding naming only that thread):
    a room no recorded admission saw withholds the leg. Asked BESIDE
    :func:`cross_surface_withheld`, never instead of it -- that one still catches a
    constraint the live binding newly holds. Nothing recorded, or no destination,
    withholds nothing.
    """
    fences = getattr(slot, "_steer_audience_fences", None)
    if not fences or not channel_id or not thread_ts:
        return False
    # circular import: session_control imports this package's modules at module level.
    from kiro_crew.dashboard.session_control import publication_withheld

    return publication_withheld(state, slot, (None, str(thread_ts), str(channel_id)))


async def app_link_withheld(channel_id: Any, thread_ts: Any) -> bool:
    """Whether a turn may not post into Slack thread *thread_ts* of *channel_id*, as an app's link.

    A thread an app linked (``ctx.slack.link_thread``) takes a turn only while a post of
    that app's there would pass (``apps.slack_sdk.linked_thread_refusal``: which app linked
    it is read by the thread alone from the sandbox-hidden store, never from the session
    map, then its grant, a configured channel and governance are asked again now), so a
    revocation after the link holds. A thread no app linked withholds nothing here. An
    error withholds.
    """
    if not thread_ts:
        return False
    try:
        # Deferred: the seam's module is only needed for a linked thread.
        from kiro_crew.apps.slack_sdk import linked_thread_refusal

        refusal = await asyncio.to_thread(
            linked_thread_refusal, str(channel_id or ""), str(thread_ts)
        )
    except Exception:
        logger.warning(
            "a Slack link could not be vetted as an app's; nothing is sent there", exc_info=True
        )
        return True
    return bool(refusal)


#: How many times a vet re-reads a Slack destination that moved while it was asked before
#: it gives up and withholds: a destination churning that fast is answered on the dashboard.
_LINK_VET_ROUNDS = 3


def _slack_link_pair(value: Any) -> tuple[str, str] | None:
    """``(thread_ts, channel_id)`` from a ``get_slack_link`` answer, or ``None`` for no link."""
    try:
        thread_ts, channel_id = value
    except (TypeError, ValueError):
        return None
    if not isinstance(thread_ts, str) or not thread_ts:
        return None
    return thread_ts, channel_id if isinstance(channel_id, str) else ""


def _turn_link_pairs(state: Any, slot: Any, session_key: str) -> list[tuple[str, str]]:
    """The Slack destinations a turn could post into now: the session's link and the slot's."""
    pairs: list[tuple[str, str]] = []
    sessions = getattr(state, "sessions", None)
    if sessions is not None:
        try:
            pair = _slack_link_pair(sessions.get_slack_link(session_key))
        except Exception:
            logger.debug("the session's Slack link could not be read", exc_info=True)
            pair = None
        if pair is not None:
            pairs.append(pair)
    own = _slack_link_pair(
        (getattr(slot, "_slack_thread_ts", ""), getattr(slot, "_slack_channel", ""))
    )
    if own is not None and own not in pairs:
        pairs.append(own)
    return pairs


async def app_link_verdicts(state: Any, slot: Any, session_key: str) -> dict[tuple[str, str], bool]:
    """Whether each Slack destination this turn could post into is withheld.

    Keyed by ``(thread_ts, channel_id)``, asked when the turn is dispatched
    (:func:`app_link_withheld`) for the session's link (``get_slack_link``, where the mirror
    posts) and the slot's own (``_slack_thread_ts``, where an approval prompt posts). Each
    ask awaits, so the destinations are read again after it and any that moved meanwhile is
    asked too, until the read finds every one answered; the caller reads its destination
    with no await after this returns, so the answer it finds is for the destination it
    posts to. One still moving after :data:`_LINK_VET_ROUNDS` reads has no answer, which
    its reader takes as withheld.
    """
    verdicts: dict[tuple[str, str], bool] = {}
    for _round in range(_LINK_VET_ROUNDS):
        pending = [
            pair for pair in _turn_link_pairs(state, slot, session_key) if pair not in verdicts
        ]
        if not pending:
            break
        for thread_ts, channel_id in pending:
            verdicts[(thread_ts, channel_id)] = await app_link_withheld(channel_id, thread_ts)
    return verdicts


async def slack_approval_withheld(turn: Any, slot: Any) -> bool:
    """Whether an approval prompt may not go into the slot's Slack thread, as an app's link.

    The answer :func:`app_link_verdicts` gave when the turn was dispatched when it covers
    the slot's destination, with no await. A destination the slot was linked to after that
    is asked now (:func:`app_link_withheld`), so a thread a person linked during the turn
    takes its prompt as before and one an app linked is held to the app's rules. That ask
    awaits, so the destination is read again after it and asked again if it moved; the
    answer returned is for the destination the slot holds when this returns, which the
    caller posts to with no await between. One still moving after
    :data:`_LINK_VET_ROUNDS` reads withholds. The caller asks before the card's future
    exists: the prompt's post is the one cancellable await between that future and the
    block that pops it.
    """
    try:
        verdicts = turn._slack_link_verdicts
    except (AttributeError, NameError):
        verdicts = {}
    if not isinstance(verdicts, dict):
        verdicts = {}
    for _round in range(_LINK_VET_ROUNDS):
        destination = _slack_link_pair(
            (getattr(slot, "_slack_thread_ts", ""), getattr(slot, "_slack_channel", ""))
        )
        if destination is None:
            return False
        if destination in verdicts:
            return bool(verdicts[destination])
        withheld = await app_link_withheld(destination[1], destination[0])
        verdicts = {**verdicts, destination: withheld}
    return True


async def _deliver_linked_slack_message(
    state: Any,
    slot: Any,
    sessions: Any,
    session_key: str,
    message: str,
) -> None:
    """Mirror one system message to a linked Slack thread."""
    thread_ts = getattr(slot, "_slack_thread_ts", "")
    channel_id = getattr(slot, "_slack_channel", "")
    if (not thread_ts or not channel_id) and sessions is not None:
        thread_ts, channel_id = sessions.get_slack_link(session_key)
    if not (thread_ts and channel_id):
        return
    # A thread an app linked takes the notice only while a post of the app's would pass.
    if await app_link_withheld(channel_id, thread_ts):
        return
    # A reconnect may have taken the client: post through the one it publishes.
    await wait_for_slack_reconnect(state)
    slack_client = getattr(state, "slack_client", None)
    if slack_client is None:
        return
    if slack_mirror_is_paused(state, session_key):
        return
    try:
        # Top-level in a code channel, like every other post its session makes.
        await slack_client.post_message(
            channel_id, message, code_channel_post_thread(channel_id, thread_ts)
        )
    except Exception:
        logger.debug("Failed to deliver a message to the linked Slack thread", exc_info=True)


def _cross_surface_reply_text(segments: list[str], trailing: str) -> str:
    """The text :func:`_deliver_cross_surface_reply` mirrors for a completed turn.

    *segments* are the turn's own reply rows in window order, and the result joins
    all of them, as the transcript shows the answer. *trailing* is
    ``turn.assistant_text``: a tool boundary flushes it to a row and resets it, so a
    turn that answers before its last tool call holds only the fragment after that
    call in it, or nothing. It is used only when no row is named.

    Only the FINAL segment keeps its ``[OPTIONS:]`` trailer, which the egress leg
    renders as numbered choices. An earlier segment's trailer asked a question the
    turn has since moved past, so it is stripped rather than offered: an answer to
    it would arrive as a reply to a superseded ask. The Slack leg follows the same
    rule.
    """
    if not segments:
        return trailing
    earlier = [split_options_trailer(s)[0] for s in segments[:-1]]
    return "\n\n".join([*(e for e in earlier if e), segments[-1]])


#: Refusal lines a mirrored reply's follow-up names before the rest collapse into a
#: count -- the channel renderers' own budget.
_MAX_REJECTION_LINES = 3


def _local_file_name(path: str) -> str:
    """The name a reader is shown for a local file at *path*, never the path."""
    tail = path.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
    return _upload_display_name(tail)


def _label_local_images(text: str) -> str:
    """*text* with each local ``![alt](path)`` replaced by ``Image: <name>``.

    The mirror never prints a path on this host: a picture it does not send is
    named instead. The scan is the channel renderers' own
    (``outbound_files.iter_local_refs``), so inline code, fences and remote
    destinations are left as written. Blocking; call it off the event loop.
    """
    labels: list[tuple[int, int, str]] = []
    for ref in iter_local_refs(text):
        name = _local_file_name(strip_url_syntax(ref.dest))
        labels.append((ref.start, ref.end, f"{_ECHO_IMAGE_PREFIX}{name}" if name else ""))
    return rewrite_spans(text, labels)


async def _mirror_upload_roots(state: Any, session_key: str) -> tuple[str, str]:
    """``(cwd, scratch)`` a mirrored reply's pictures may come from, or ``("", "")``.

    The live provider's own ``cwd`` and ``$KIROCREW_SCRATCH``, read the way the
    channel dispatchers read them at ``bind_provider``; a reply is delivered after
    its turn, so the provider that wrote it is still bound. A non-absolute cwd is
    no root at all, and scratch counts only beside a valid cwd.
    """
    get_provider = getattr(getattr(state, "sessions", None), "get_provider", None)
    provider = get_provider(session_key) if callable(get_provider) else None
    root = str(getattr(provider, "cwd", "") or "")
    if not os.path.isabs(root):
        return "", ""
    scratch = str(getattr(provider, "work_scratch_dir", None) or "")
    return root, scratch if os.path.isabs(scratch) else ""


async def _cross_surface_images(
    state: Any, session_key: str, channel_type: str, text: str, limits: Any
) -> tuple[str, list[OutboundFile], list[str]]:
    """Pull a mirrored reply's local images out for upload; name every other one.

    Returns ``(text, files, notes)``: the text with every local reference either
    cut (it is in *files*) or replaced by ``Image: <name>``, the validated files, and
    one ``Warning:`` line per refused reference, naming it rather than its path. *limits*
    is the channel's answer for this conversation (``outbound_image_limits``, its
    renderer's budgets), ``None`` where its renderer would send no picture there.
    Every admission gate is the renderers' own: the shared ``uploads_restricted``
    ceiling, extraction rooted at the provider's cwd and scratch only
    (:func:`_mirror_upload_roots`), and the channel's budgets. A gate that does not
    admit costs the picture, never the text.
    """
    # Off-loop like the renderers' scans; asked first so a reply with no picture
    # costs no session probe and writes no restricted-session audit row.
    if not await asyncio.to_thread(iter_local_refs, text):
        return text, [], []
    root, scratch = await _mirror_upload_roots(state, session_key)
    if limits is None or not root:
        return await asyncio.to_thread(_label_local_images, text), [], []
    # circular import: the handlers package imports the dashboard chat world.
    from kiro_crew.dashboard.handlers._shared import _probe_persisted_session

    if await uploads_restricted(
        state,
        session_key,
        channel_type=channel_type,
        persisted_probe=_probe_persisted_session,
    ):
        return await asyncio.to_thread(_label_local_images, text), [], []
    try:
        result = await extract_local_refs_off_loop(
            text, within_root=root, limits=limits, scratch_root=scratch
        )
    except Exception:
        logger.warning("cross-surface: outbound image extraction failed", exc_info=True)
        return await asyncio.to_thread(_label_local_images, text), [], []
    operation = f"{channel_type}_mirror.upload_files"
    if result.rejections:
        sel().log_api_access(
            caller=session_key,
            operation=operation,
            outcome="denied",
            source=channel_type,
            resources=f"{len(result.rejections)} rejection(s)",
            # Only the closed reason CODES, never the LLM-authored destination.
            error=",".join(sorted({item.reason for item in result.rejections})),
        )
    if result.files:
        sel().log_api_access(
            caller=session_key,
            operation=operation,
            outcome="allowed",
            source=channel_type,
            resources=f"{len(result.files)} file(s)",
        )
    notes = [
        f"Warning: {_local_file_name(strip_url_syntax(item.dest)) or 'image'} not sent: {item.detail}"
        for item in result.rejections[:_MAX_REJECTION_LINES]
    ]
    if len(result.rejections) > _MAX_REJECTION_LINES:
        notes.append(f"Warning: …and {len(result.rejections) - _MAX_REJECTION_LINES} more")
    body = await asyncio.to_thread(_label_local_images, result.rewritten_text.strip())
    return body, list(result.files), notes


async def _send_mirror_images(
    transport: Any, link: Any, images: list[OutboundFile], notes: list[str]
) -> None:
    """Send each image through *transport*; add a ``Warning:`` line naming each that failed."""
    for image in images:
        try:
            sent = await transport.send_outbound_image(
                link.channel_id, image, thread_id=link.thread_id
            )
        except Exception:
            logger.debug(
                "cross-surface: image upload to %s raised", link.channel_type, exc_info=True
            )
            sent = False
        if not sent:
            # Extraction cut this reference out of the text, so a failed upload
            # names the picture rather than leave a reply about a picture with no
            # picture.
            notes.append(f"Warning: Couldn't upload: {_local_file_name(image.path) or 'image'}")


def _notice_unsigned_mirror_refusal(state: Any, slot: Any, session_key: str, link: Any) -> None:
    """Tell the dashboard chat that its replies are not reaching the linked channel.

    Called after the cross-surface leg resolved no target. Shown only when the
    reason was a key-named mirror row whose admission does not hold
    (:func:`_key_named_row_verified`) -- most often a row saved before rows were
    signed -- because the refusal is otherwise visible only in a log, and the turn
    looks delivered. Says what re-binds it. Decides nothing: the send was already
    refused. Shown once per chat for each row; best-effort, never fails a turn.
    """
    if slot is None or link is None:
        return
    try:
        channel_type = getattr(link, "channel_type", None)
        # A registered transport means the channel type is one of ours, so no text
        # off the agent-writable row reaches the notice.
        if not isinstance(channel_type, str) or state.get_channel_transport(channel_type) is None:
            return
        if _key_named_row_verified(state, session_key, link):
            return
        text = (
            f"This reply was not sent to the linked {channel_type} conversation. Its link "
            "was saved before Kiro Crew signed links, or was changed outside Kiro Crew, so "
            "sends to it are refused. To re-link it, send one message from that "
            "conversation, or link the session again from the dashboard."
        )
        # Keyed on the location only: the admission field is agent-writable, so a
        # mark over it could be churned to repeat the row and evict other marks.
        mark = (channel_type, str(getattr(link, "channel_id", "") or ""))
        if not _session_notice_is_new(slot, text, *mark):
            return
        append_and_surface(
            state,
            slot,
            "notice",
            text,
            "msg msg-info",
        )
    except Exception:  # noqa: BLE001 - an informational row must never fail a turn
        logger.debug("cross-surface: could not show the mirror refusal notice", exc_info=True)


#: The channel the unlinked-origin notice speaks for. A Feishu DM row can carry its
#: ``feishu:<open_id>`` origin with no binding (one saved by a build that did not bind
#: Feishu conversations); there the origin spells the very location the inbound bind
#: writes, and no session-resume pick can move the conversation, so one message from the
#: DM links it to the session that answers there. Other channels get no notice: Discord,
#: Teams and Webex spell the origin differently from the bound location, Telegram,
#: Discord and Teams offer resume picks, WhatsApp and iMessage bind nothing, WeCom can push
#: only into a conversation the user has written to, and Weixin, which binds as Feishu
#: does, has no notice of its own.
_UNLINKED_ORIGIN_CHANNEL = "feishu"


async def _notice_unlinked_origin(state: Any, slot: Any, session_key: str) -> None:
    """Tell the dashboard chat that its replies reach no channel, though one shows as linked.

    Called after the cross-surface leg found no binding at all. A channel-born
    session can hold only its namespaced origin in ``slack_channel_id`` and no
    ``mirror`` row. The dashboard draws that origin as a live link, but this leg
    sends through the ``mirror`` row alone, so every reply is dropped until a
    message from the conversation binds the session that answers it
    (``bind_origin_mirror``). Says so once per conversation, in the chat and at
    WARNING, for a :data:`_UNLINKED_ORIGIN_CHANNEL` DM key whose origin is on that
    channel, while the channel runs, the origin is not muted and the conversation
    has not opted out. Decides nothing: nothing was sent. Best-effort, never fails
    a turn.
    """
    if slot is None:
        return
    try:
        sessions = state.sessions
        origin = split_namespaced_channel_id(sessions.get_slack_link(session_key)[1])
        parsed = parse_session_key(session_key)
        if origin is None or parsed is None or parsed.chat_type != CHAT_TYPE_DIRECT:
            return
        channel_type, conversation_id = origin
        if channel_type != _UNLINKED_ORIGIN_CHANNEL or parsed.surface != channel_type:
            return
        if state.get_channel_transport(channel_type) is None:
            return
        if mirror_is_paused(state, session_key, origin=True):
            return
        # Off the loop: this read promotes a legacy opt-out, which writes the map.
        if await asyncio.to_thread(sessions.mirror_opt_out, session_key):
            return
        # Ids stay out of the WARNING, as out of the admission refusals above.
        _log_once(
            ("unlinked-origin", channel_type, conversation_id),
            logging.WARNING,
            "cross-surface: a %s channel session has no mirror binding to the "
            "conversation it started in, so its dashboard replies are not sent there; "
            "the next message from that conversation binds the session that answers it",
            channel_type,
        )
        text = (
            f"This reply was not sent to the {channel_type} conversation this session "
            "started in, because this session is not linked to it. One message from "
            "that conversation links it to the session that answers there."
        )
        if not _session_notice_is_new(slot, text, channel_type, conversation_id):
            return
        append_and_surface(state, slot, "notice", text, "msg msg-info")
    except Exception:  # noqa: BLE001 - an informational row must never fail a turn
        logger.debug("cross-surface: could not show the unlinked-origin notice", exc_info=True)


async def _deliver_cross_surface_reply(
    state: Any, session_key: str, assistant_text: str, *, slot: Any = None
) -> None:
    """Deliver a completed dashboard reply to a linked NON-Slack channel.

    The channel-neutral leg of cross-surface sync: reads the session's outbound
    mirror link, resolves the registered ``MessagingTransport`` for that channel
    and pushes the reply via ``send_message`` — capability-gated on
    ``supports_proactive_send``. Slack keeps its dedicated rich streaming mirror
    inline in the turn loop, so it is skipped here. Sends nothing when the session
    has no non-Slack mirror, the transport is not registered, or the channel
    cannot send proactively (WhatsApp outside its 24-hour window). A Feishu DM
    with no binding says so in the chat (:func:`_notice_unlinked_origin`), as a
    refused unsigned row does (:func:`_notice_unsigned_mirror_refusal`). A channel whose
    push is per-TARGET rather than blanket answers that in ``send_message`` itself
    — WeCom pushes through ``aibot_send_msg`` but only into a conversation the user
    has already written to. Best-effort: a delivery failure never disrupts the
    dashboard turn.

    The publish decision and the delivery rest on ONE read of the binding
    (``get_mirror_link`` and ``get_slack_link``, through
    ``session_control._read_mirror_binding``): the row is judged against the
    admissions *slot*'s turn recorded (``session_control.publication_withheld``, the
    audience fence) and the send resolves its transport from that same row. The
    mirror-link writer runs off the loop (``chat_mirror._claim_binding`` under
    ``asyncio.to_thread``), so a decision taken on one read and a send resolved from
    another could straddle a retarget and publish a transcript the decision never
    saw into the new room. An unreadable store delivers nothing. *slot* carries the
    record; a caller with no slot has no turn and no admissions, and gets the plain
    delivery.
    """
    if not assistant_text:
        return
    # Disconnected: the binding is retained so a reply there still resolves here,
    # but turn output stops. Asked before resolving so a muted channel costs no
    # transport lookup.
    if mirror_is_paused(state, session_key):
        return
    # circular import: session_control imports this package's modules at module level.
    from kiro_crew.dashboard.session_control import _read_mirror_binding, publication_withheld

    sessions = getattr(state, "sessions", None)
    if getattr(sessions, "get_mirror_link", None) is None:
        return
    binding = _read_mirror_binding(sessions, session_key)
    if publication_withheld(state, slot, binding):
        logger.info(
            "withholding cross-surface reply for %s: %d unresolved audience "
            "fence(s) (peer steers into, or transcript reads by, this turn)",
            session_key,
            len(slot._steer_audience_fences),
        )
        return
    if binding is None:
        logger.debug(
            "cross-surface: mirror binding unreadable for %s; skipping mirror", session_key
        )
        return
    target = _resolve_channel_target(state, session_key, binding[0])
    if target is None:
        if binding[0] is None:
            await _notice_unlinked_origin(state, slot, session_key)
        else:
            _notice_unsigned_mirror_refusal(state, slot, session_key, binding[0])
        return
    link, transport = target
    # Local images first, BEFORE any splitter (the outbound-files contract): a
    # reference cut in half by chunking is unrecognisable to extraction. The
    # channel answers its renderer's budgets for THIS conversation, or None where
    # its renderer would send no picture (a Feishu group, a Webex space, a channel
    # with no upload path), and the picture is then named instead.
    limits = None
    budgets = getattr(transport, "outbound_image_limits", None)
    if getattr(transport.capabilities, "files_outbound", False) and callable(budgets):
        try:
            limits = await budgets(link.channel_id, link.thread_id)
        except Exception:
            logger.debug("cross-surface: no image budget from %s", link.channel_type, exc_info=True)
    text, images, notes = await _cross_surface_images(
        state, session_key, link.channel_type, assistant_text, limits
    )
    # Strip, display-redact, number the ``[OPTIONS:]`` choices (neither send takes
    # any, so the mirror builds no button), chunk and send: the shared
    # unattended-egress leg, ``messaging.egress``. Chunking keeps a long reply
    # whole rather than hard-truncated by the transport (Telegram caps at 4096).
    # An answer that was nothing but images sends only the images.
    parts = (
        await channel_egress_parts(text, transport.capabilities, number_options=True)
        if text or not images
        else []
    )
    try:
        # The reply is the agent's markdown; the image notes below are host text.
        await send_channel_parts(
            transport, link.channel_id, parts, thread_id=link.thread_id, markdown=True
        )
        await _send_mirror_images(transport, link, images, notes)
        if notes:
            # A follow-up rather than appended text: prose after an
            # ``[OPTIONS:]`` trailer would break its parse.
            note_parts = await channel_egress_parts("\n".join(notes), transport.capabilities)
            await send_channel_parts(
                transport, link.channel_id, note_parts, thread_id=link.thread_id
            )
        logger.info(
            "cross-surface: mirrored reply to %s:%s (%d part(s), %d image(s))",
            link.channel_type,
            link.channel_id,
            len(parts),
            len(images),
        )
    except Exception:
        logger.debug("Failed to mirror reply to %s", link.channel_type, exc_info=True)


async def _deliver_cross_surface_user_message(
    state: Any, session_key: str, user_message: str
) -> None:
    """Mirror the user's dashboard message to a linked NON-Slack channel.

    The user-message half of the channel-neutral cross-surface leg: before the
    turn's reply is delivered, push what the user typed in the dashboard to the
    linked channel so the remote conversation reads coherently (question then
    reply), matching Slack's labelled echo. The label is the same
    ``MIRROR_ECHO_LABEL`` in plain text: ``transport.send_message`` takes one
    string for every channel, and no bold markup renders the same on all of
    them. Capability-gated and best-effort, mirroring
    ``_deliver_cross_surface_reply``. Slack is handled by its dedicated
    streaming mirror; the caller guards out slash commands and recovery turns.
    """
    if not user_message:
        return
    # Same gate as the reply leg: these are the two sites that carry turn output,
    # and a disconnect silences both or the remote conversation reads as a
    # question with no answer.
    if mirror_is_paused(state, session_key):
        return
    target = _resolve_mirror_target(state, session_key)
    if target is None:
        return
    link, transport = target
    try:
        await transport.send_message(
            link.channel_id,
            f"{MIRROR_ECHO_LABEL} {_prepare_mirror_msg(user_message)}",
            thread_id=link.thread_id,
        )
        logger.info(
            "cross-surface: mirrored user message to %s:%s",
            link.channel_type,
            link.channel_id,
        )
    except Exception:
        logger.debug("Failed to mirror user message to %s", link.channel_type, exc_info=True)


#: What a dashboard attachment reads as in the cross-surface echo.
_ECHO_IMAGE_PREFIX = "Image: "
_ECHO_FILE_PREFIX = "File: "


def _upload_display_name(name: str) -> str:
    """*name* without the ``<32 hex>_`` prefix the dashboard upload handler adds.

    ``file_api/uploads.py`` stores each upload as ``f"{uuid4().hex}_{name}"``;
    the prefix is for uniqueness on disk and means nothing to a reader.
    """
    head, sep, rest = name.partition("_")
    if sep and rest and len(head) == 32 and all(c in "0123456789abcdef" for c in head):
        return rest
    return name


def _name_local_attachments(message: str, attached_files: Sequence[str] = ()) -> str:
    """*message* with each dashboard attachment named instead of its server path.

    The composer writes a pasted picture as ``![image](<uploads path>)`` and a
    file as ``[attached_file N] <uploads path>``, *attached_files* being the
    message's ``meta.files`` the markers index into; mirrored as typed, the
    channel shows a path on this host that no phone can open. Each becomes its
    file name; the file itself stays in the dashboard. The bytes are NOT sent:
    the uploads store is no root a channel upload admits (only the provider's cwd
    and scratch are), so sending them would widen what may leave this host. The
    image scan is the channel renderers' own (``outbound_files.iter_local_refs``),
    and the file marker parse is the title path's
    (``chat_title._strip_attached_file_tokens``), given every name in full: the
    echo's own 500-character cut (``_prepare_mirror_msg``) is the only bound, so
    no attachment is dropped from it unseen.

    Blocking (a full scan of the message); call it off the event loop.
    """
    # circular import: chat_title imports the dashboard state this package is part of.
    from kiro_crew.dashboard.chat_title import _strip_attached_file_tokens

    message = _label_local_images(message)
    files = tuple(attached_files)
    named = _strip_attached_file_tokens(
        message,
        files,
        labels={path: _local_file_name(path) for path in files if path},
        budget=[len(message) + 1],
        label_prefix=_ECHO_FILE_PREFIX,
    )
    return named.strip() if named != message else message


async def _mirror_echo_text(turn: Any, message: str) -> str:
    """*message* as both mirror echoes show it: every dashboard attachment named.

    The ``[attached_file N]`` markers index into this turn's own ``meta.files``
    (``turn._attachment_meta``, else the flat ``turn._attachments``). Off-loop:
    the image scan walks the whole message.
    """
    files = (getattr(turn, "_attachment_meta", None) or {}).get(
        "files", getattr(turn, "_attachments", ())
    )
    if runtime_fabric_on():
        from kiro_crew.turn_facts_fabric import here  # noqa: PLC0415 -- on only

    # A worst case of this length, image after image, takes 4 ms; a page of prose 0.01 ms.
    return await (here if runtime_fabric_on() and len(message) <= 4_000 else asyncio.to_thread)(
        _name_local_attachments, message, tuple(files or ())
    )


_MIRROR_ECHO_LIMIT = 500

#: The dashboard -> Slack mirror's working placeholder, posted under the prompt
#: echo and deleted once the task stream, the answer or the turn's end takes over.
_MIRROR_THINKING = "_Thinking…_"


async def _speak_linked_reply(turn: Any, spoken: str) -> None:
    """Speak *spoken*, the answer the linked-Slack mirror just posted, into that thread.

    Only a turn that answers a message routed from the thread carries
    ``_slack_voice`` (the session key the thread resolved to, the sender, and whether
    it was a voice memo), and ``_reply_by_voice`` then applies the voice settings an
    unlinked thread's answer gets. A cancelled turn has no finished answer to speak,
    and a bound code channel's own session (posted top-level, ``mirror_post_thread``
    gives None) stays text-only, a button answer as much as a typed message.
    The clip reaches every member of the thread, so it is made in the CHANNELS seam,
    as the thread's text is, not in the turn's own CHAT seam.
    """
    voice = turn._slack_voice
    if voice is None or turn._mirror_post_ts is None or turn._stop_reason == STOP_REASON_CANCELLED:
        return
    thread_key, user_id, had_voice_input = voice
    with redaction_seams.output_seam(redaction_seams.CHANNELS):
        await _reply_by_voice(
            turn.state.slack_client,
            turn._mirror_chan,
            turn._mirror_post_ts,
            user_id,
            thread_key,
            spoken,
            spoken,
            had_voice_input,
        )


async def _retire_mirror_thinking(slack_client: Any, channel: str | None, ts: str) -> str:
    """Delete the mirror's "Thinking…" placeholder *ts*; return the new (empty) ts.

    Best-effort and never raises: the placeholder is decoration, and a failed
    delete must not fail a turn that already delivered. Returns ``""`` either
    way, so the caller stops owing the delete and never repeats it.
    """
    if ts and channel:
        try:
            await slack_client.delete_message(channel, ts)
        except Exception:
            logger.debug("Failed to delete the mirror's Thinking placeholder", exc_info=True)
    return ""


@redaction_seams.in_seam(redaction_seams.CHANNELS)
def _prepare_mirror_msg(raw_user_message: str) -> str:
    """Prepare a user message for the cross-surface / Slack mirror echo.

    Redacts through the canonical ``redact_via_context`` egress shim over the
    FULL text, then truncates — bounding first can cut a credential at the
    boundary into fragments no redaction regex matches, so it would escape into
    the mirrored echo. The shim's standalone fallback is the OSS baseline
    ``security.redact``, so a standalone host keeps the previous redaction
    behaviour.

    Scanned in DISPLAY form as well, like the assistant leg above and the Slack
    chokepoint: this echo goes to a channel without passing a renderer, and a
    credential the user typed with markdown between its halves is whole once the
    client renders the markup away.

    A workflow marker row (launch / reconnect / observe, each carrying a turn
    token) is echoed as its one short human line instead, never with the token.
    """
    raw_user_message = mirror_text(raw_user_message or "")
    safe, _ = redact_for_display(raw_user_message or "", redact_via_context)
    if len(safe) <= _MIRROR_ECHO_LIMIT:
        return safe
    # Mark the cut. A bare slice ends mid-word with nothing after it, which
    # reads as a message that broke rather than one that was shortened.
    return safe[: _MIRROR_ECHO_LIMIT - 1] + "…"


def _prompt_typed_in_dashboard(turn: Any) -> bool:
    """Whether this turn's prompt is one a person typed in the dashboard.

    The mirror echo (Slack's ``> *Sent from Kiro Crew:*`` quote and the
    cross-surface leg) exists to show a remote surface what was asked in the
    dashboard. It is an ALLOWLIST:
    every condition is a positive structural stamp the dispatch set, and each
    defaults to the answer "no", so a producer added later is never echoed
    until it says it is the person. None is read off the message text, which
    anyone can write to look like a banner.

    * ``_directive_user_origin``: the dispatch says the session's own human sent
      it. Every injector (monitor / autonudge / work-ledger wake, cron, task
      runner, sub-agent completion, ``session_send``, an app, auto-resume)
      passes False or leaves the False default; a queue batch carries it only
      when EVERY entry does.
    * not ``_directive_channel_origin``: a message typed in a linked channel (the
      Slack thread or code channel itself, or a Telegram/Teams/Discord hand-off)
      is already on that surface. A merged batch is channel-origin when ANY
      entry is, so a mixed batch stays unechoed.
    * the turn's actor is ``user``: no dispatch claimed it for a producer and it
      is not a loop's self-wake.
    * not a runner-authored payload, a recovery requeue (host-built text, or the
      person's words a second time) or a queue entry restored from disk (its
      stamps are a writable file's, not observed). The one recovery let through
      is a verbatim replay of a dashboard prompt whose first attempt died before
      its echo was posted (``_recovery_echo_owed``, carried on the requeued entry
      by ``_mirror_echo_owed``), so the thread never shows an answer without its
      question, and never shows the question twice.
    * not ``_prompt_on_channel``: a channel challenge link's prompt, sent by the
      dashboard but already in the thread it came from (``channel_prompt``).
    """
    return bool(
        turn._directive_user_origin
        and not turn._directive_channel_origin
        and turn._crew_log_actor == "user"
        # Read before the slash gate binds it when a turn fails that early;
        # ``_synthetic_payload`` is its runner-text half.
        and not getattr(turn, "_is_synthetic", turn._synthetic_payload)
        and (not turn._synthetic_recovery_turn or turn._recovery_echo_owed)
        and not turn._turn_provenance_restored
        and not getattr(turn, "_prompt_on_channel", False)
    )


#: Queue-entry meta: this verbatim recovery replay still owes the mirror its echo.
MIRROR_ECHO_OWED_META_KEY = "mirrorEchoOwed"


def _mirror_echo_owed(turn: Any) -> bool:
    """Whether *turn*'s prompt qualifies for the echo and it has not been posted."""
    return not getattr(turn, "_mirror_echo_posted", False) and _prompt_typed_in_dashboard(turn)


def _batch_recovery_echo_owed(consumed: list[Any]) -> bool:
    """Every consumed entry is a verbatim recovery replay stamped as still owing its echo."""
    return bool(consumed) and all(
        isinstance(item, dict)
        and is_synthetic_recovery_item(item)
        and item.get("payload") == RecoveryPayload.ORIGINAL
        and (item.get("meta") or {}).get(MIRROR_ECHO_OWED_META_KEY) is True
        for item in consumed
    )
