"""Channel-neutral cross-surface mirror linking.

Links a dashboard session to a NON-Slack channel conversation so a completed
turn's reply is mirrored out via the neutral ``MessagingTransport.send_message``
(delivered by the dashboard turn path — see ``chat_runner._deliver_cross_surface_reply``).

Slack keeps its dedicated ``slack-link`` endpoint (rich thread creation + the
streaming mirror); this is the generalized counterpart for proactive-capable
channels such as Telegram, built on ``SessionMap.set/clear_mirror_link``.

Auth posture matches ``slack-link``/``slack-unlink`` with no new surface: both
routes live under the ``/api/chat`` prefix (``mixed_internal_paths`` in
server.py), so they accept the internal secret on loopback and otherwise fall
back to normal dashboard-token + CSRF auth. They must NOT be added to the strict
``internal_paths`` set.
"""

from __future__ import annotations

import asyncio
import dataclasses
import functools
import json
import logging
from typing import Any

from aiohttp import web

from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.constants import strip_control_comments
from kiro_crew.dashboard.chat_backfill import (
    backfill_content,
    gap_summary,
    select_backfill_messages,
    session_deep_link,
)
from kiro_crew.dashboard.chat_runner import (
    _authorize_recipient,
    _resolve_channel_target,
    _resolve_mirror_target,
)
from kiro_crew.dashboard.chat_slack import (
    api_chat_slot_slack_unlink,
    list_slack_channels,
    slot_is_live,
)
from kiro_crew.dashboard.chat_utils import effective_session_key
from kiro_crew.dashboard.conductor_audience import (
    CONDUCTOR_ALREADY_MIRRORED_MESSAGE,
    canonical_channel_link,
    conductor_has_slack_audience,
    conductor_mode_active,
    conductor_second_audience,
)
from kiro_crew.dashboard.slot_ownership import checkpoint_slot_replaced, slot_not_found
from kiro_crew.dashboard.state import (
    DashboardState,
    _expected_binding,
)
from kiro_crew.llm_helpers_parts.model_fallback import slot_switch_session_lock
from kiro_crew.messaging.display_safety import redact_for_display
from kiro_crew.messaging.link import (
    SLACK_NAMESPACE,
    UNBIND_REASON_DASHBOARD_UNLINK,
    ChannelLink,
    is_channel_session_key,
)
from kiro_crew.messaging.renderer import render_options_as_text
from kiro_crew.messaging.split import bounded_for_delivery, split_markdown_safe
from kiro_crew.messaging.transport import MessagingTransport
from kiro_crew.mirror_admission import restorable_link, sign_mirror_admission
from kiro_crew.platform.context import redact_via_context
from kiro_crew.platform.governance_profiles import vet_and_audit
from kiro_crew.sel import sel
from kiro_crew.session_map import ConversationOwnershipConflict

logger = logging.getLogger(__name__)


class _ConductorAudienceConflict(Exception):
    """The mirror would give a Conductor a second or non-owner audience."""

    def __init__(self, code: str = "conductor_already_mirrored") -> None:
        super().__init__(code)
        self.code = code


class _SlotClosed(Exception):
    """The slot closed or was replaced while the request waited."""


def _conductor_mirror_refusal(slot: Any, target: str, code: str) -> web.Response:
    """The 409 for a Conductor mirror that session control would refuse."""
    error = CONDUCTOR_ALREADY_MIRRORED_MESSAGE
    sel().log_api_access(
        caller="dashboard",
        operation="chat.mirror_link",
        outcome="denied",
        source=code,
        resources=f"{slot.key} -> {target}",
        error=error,
    )
    return web.json_response({"error": error, "code": code}, status=409)


async def _channel_origin_target_is_origin(
    state: DashboardState,
    transport: MessagingTransport,
    session_key: str,
    channel_type: str,
    target_id: str,
) -> bool:
    """Whether a channel-born slot's configured target names its own origin.

    A channel-born Conductor has one audience already: the conversation it came
    from. It may mirror only to that same conversation, and the answer has to be
    known BEFORE ``resolve_configured_target`` runs, because a Discord ``user:``
    resolution opens the DM. The transport's side-effect-free resolver places the
    target from its own records; an origin it cannot place reads ``False`` and is
    refused rather than resolved to find out.
    """
    sessions = getattr(state, "sessions", None)
    origin = sessions.get_origin_link(session_key) if sessions is not None else None
    if not isinstance(origin, ChannelLink) or origin.channel_type != channel_type:
        return False
    resolved = await transport.resolve_configured_target_without_side_effects(target_id)
    if resolved is None:
        return False
    conversation_id, thread_id = resolved
    candidate = ChannelLink(
        channel_type=channel_type,
        channel_id=conversation_id,
        thread_id=thread_id,
    )
    candidate = canonical_channel_link(state, session_key, candidate)
    return candidate == origin


# Used only when a transport reports no message-length capability. Matches
# ``TransportCapabilities.max_message_chars``' own default, which is the
# smallest common ceiling across the proactive-capable channels (Telegram and
# WhatsApp cap at 4096).
_FALLBACK_MAX_MESSAGE_CHARS = 4096

# Ceiling on how many messages the INLINE mirror backfill will deliver. Each unit
# costs a governance thread-hop plus a transport send, and a rate-limited channel
# (Telegram is roughly one message per second) makes the request duration a
# function of the unit count. Twelve covers a normal opening-turn-plus-five-turns
# preview outright, so the cap only bites on pathologically long history, and it
# keeps the request inside a browser fetch timeout.
_MAX_INLINE_BACKFILL_UNITS = 12

#: The one transport whose private topics have a target grammar of their own.
_TOPIC_CHANNEL = "telegram"

# The notice a link posts into the conversation, first on connect and again as the
# reminder. Only a link that carries replies back may say "continuing here": on a
# send-only link a reply typed under the notice goes to the conversation's own
# chat, which can be another session with its own open question.
_LINK_NOTICE_TWO_WAY = "Session linked from dashboard — continuing here."
_LINK_NOTICE_ONE_WAY = (
    "Session linked from dashboard. Replies here do not reach the linked chat; "
    "answer in the dashboard."
)


def _link_notice(accepts_inbound: bool) -> str:
    """The link notice for a link that does, or does not, carry replies back."""
    return _LINK_NOTICE_TWO_WAY if accepts_inbound else _LINK_NOTICE_ONE_WAY


async def api_channel_targets(request: web.Request) -> web.Response:
    """GET /api/chat/channel-targets — list configured outbound destinations."""
    state: DashboardState = request.app["state"]
    targets: list[dict] = []
    if state.slack_client is not None and getattr(state, "owner_id", None):
        try:
            for channel in await list_slack_channels(state):
                channel_id = str(channel.get("id", "") or "")
                name = str(channel.get("name", "") or channel_id)
                if channel_id:
                    targets.append(
                        {
                            "channel_type": SLACK_NAMESPACE,
                            "target_id": channel_id,
                            "label": f"Slack · {name}",
                            "available": True,
                            "unavailable_reason": "",
                        }
                    )
        except Exception:
            logger.warning("channel-targets: failed to enumerate Slack", exc_info=True)
    for channel_type, transport in sorted(state.channel_transports.items()):
        try:
            targets.extend(
                target.to_dict(channel_type) for target in transport.configured_targets()
            )
        except Exception:
            logger.warning("channel-targets: failed to enumerate %s", channel_type, exc_info=True)
    return web.json_response(targets)


async def api_channel_topics(request: web.Request) -> web.Response:
    """GET /api/chat/channel-topics — the private Telegram topics the bot already talks in.

    The Bot API cannot list a chat's topics, so they are read from the persisted
    mirror link of each open dashboard conversation: a Telegram link with a thread is
    a topic, kept only when the transport's own allow-list resolves its
    ``topic:<user id>:<topic id>`` target, and labelled with the conversation's
    title. They are not configured targets: listing them as such would offer
    them to the mirror-link picker as well.
    """
    # Function-local, like the cron routes' owner gate: ``source_providers``
    # reaches back into chat-state modules this one is imported by.
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    owner_denied = await require_owner_dashboard_request(request, "chat.channel_topics")
    if owner_denied is not None:
        return owner_denied
    state: DashboardState = request.app["state"]
    transport = state.channel_transports.get(_TOPIC_CHANNEL)
    if transport is None:
        return web.json_response([])
    topics: dict[str, str] = {}
    for slot in list(state._slots.values()):
        link = state.sessions.get_mirror_link(effective_session_key(slot))
        if link is None or link.channel_type != _TOPIC_CHANNEL or not link.thread_id:
            continue
        target_id = f"topic:{link.channel_id}:{link.thread_id}"
        if target_id not in topics and await transport.resolve_configured_target(target_id):
            topics[target_id] = slot.title or target_id
    return web.json_response(
        [
            {"channel_type": _TOPIC_CHANNEL, "target_id": target_id, "label": label}
            for target_id, label in topics.items()
        ]
    )


def _resumes_inbound(
    transport: Any,
    conversation_id: str,
    thread_id: str | None,
) -> bool:
    """Whether this resolved target may route replies back to the session.

    The capability proves the transport has an inbound binding resolver. The
    transport's target hook then applies roster- and topology-specific ownership
    policy; Telegram, for example, permits only its single configured owner DM.
    A missing hook keeps legacy test doubles capability-driven, while a real hook
    error fails closed to outbound-only.
    """
    capable = bool(
        getattr(getattr(transport, "capabilities", None), "supports_session_resume", False)
    )
    if not capable:
        return False
    check = getattr(transport, "may_resume_from", None)
    if not callable(check):
        return True
    try:
        return bool(check(conversation_id, thread_id))
    except Exception:
        logger.warning("mirror-link: target resume policy failed", exc_info=True)
        return False


async def api_chat_slot_mirror_link(request: web.Request) -> web.Response:
    """POST /api/chat/slots/{name}/mirror-link — mirror a session to a channel.

    Body: ``{channel_type, target_id}``. Slack is rejected with a hint to use
    ``slack-link`` (which owns Slack's rich thread + streaming mirror).
    ``target_id`` is REQUIRED and is always resolved through the transport's
    configured-target allowlist (``resolve_configured_target``): a raw
    conversation id is never accepted as a send target, so a session's transcript
    can only be anchored into a channel the user has actually configured. The
    target channel's transport must be registered at boot AND
    ``supports_proactive_send``, which every shipped channel declares. WeCom
    shows why that flag is necessary but not sufficient — its
    availability is per-TARGET rather than blanket: ``aibot_send_msg`` needs no
    token, but the platform only delivers into a conversation the user has already
    written to, so ``configured_targets`` lists an allow-listed userid that has
    never messaged the bot with a reason instead of offering it. What
    ``resolve_configured_target`` rechecks here is MEMBERSHIP; deliverability is
    WeCom's to answer, and it comes back on the send ACK.
    """
    state: DashboardState = request.app["state"]
    name = request.match_info.get("name") or request.match_info.get("slot", "")
    slot = state.get_slot(name)
    if not slot:
        return web.json_response({"error": "not found"}, status=404)

    # Read the ACTUAL payload rather than branching on Content-Length: a chunked
    # request carries a body with ``content_length is None``, so a Content-Length
    # test treats it as empty and falls into reminder mode below — turning a
    # malformed link attempt into an unsolicited send to the persisted channel.
    raw_body = ""
    try:
        raw_body = (await request.text()).strip()
    except (UnicodeDecodeError, LookupError):
        # Invalid UTF-8, or an unknown charset in Content-Type. That is a
        # malformed request, not a server fault — answer 400 rather than
        # letting the decode error surface as a 500 traceback.
        return web.json_response({"error": "body must be valid UTF-8"}, status=400)
    if raw_body:
        try:
            body = json.loads(raw_body)
        except ValueError:
            return web.json_response(
                {"error": "body must be valid JSON", "code": "invalid_json"}, status=400
            )
    else:
        body = {}
    # Reminder mode keys off an EMPTY body, so a non-dict payload must be
    # rejected here rather than reaching the truthiness test below.
    if not isinstance(body, dict):
        return web.json_response(
            {"error": "body must be a JSON object", "code": "body_not_object"}, status=400
        )
    channel_type = str(body.get("channel_type", "") or "").strip()
    target_id = str(body.get("target_id", "") or "").strip()
    thread_id = str(body.get("thread_id", "") or "").strip() or None
    # A sandboxed caller admitted on its own slot is held to that session here, after
    # the body read: a slot rebound meanwhile is refused (``rebound_refusal``).
    from kiro_crew.dashboard.chat_utils import effective_session_key as _effective_key
    from kiro_crew.dashboard.sandboxed_internal_caller import rebound_refusal

    if (rebound := rebound_refusal(request, _effective_key(slot), slot)) is not None:
        return rebound

    # An EMPTY body on an existing mirror mirrors Slack's "Post reminder"
    # behavior. Gate on the body being empty, NOT on channel_type/conversation_id
    # being absent: a partial payload (e.g. {"thread_id": "x"}) has neither field
    # but is a malformed link attempt, and must still hit the required-field
    # validation below instead of silently posting to the persisted channel.
    # The menu only exposes this action when the link reads live, but resolve
    # again here — through the governed async send ladder — so a disconnect or
    # governance change between render and click fails closed at the side-effect
    # boundary.
    if not body:
        session_key = effective_session_key(slot)
        target = await asyncio.to_thread(_resolve_mirror_target, state, session_key)
        if target is None:
            existing = state.sessions.get_mirror_link(session_key)
            if existing is None:
                # Same condition, and so the same code, as the explicit-body
                # check below: nothing names a channel. Two sites emitting one
                # sentence must not carry two different machine contracts.
                return web.json_response(
                    {"error": "channel_type required", "code": "channel_type_required"},
                    status=400,
                )
            return web.json_response({"error": "mirror channel is not live"}, status=503)
        link, transport = target
        # Whether replies come back is the binding's own flag. One that cannot be
        # read gets the send-only text: it never promises a reply path.
        try:
            accepts_inbound = bool(state.sessions.mirror_accepts_inbound(session_key))
        except Exception:
            logger.debug("mirror-link reminder: could not read the inbound flag", exc_info=True)
            accepts_inbound = False
        try:
            await transport.send_message(
                link.channel_id,
                _link_notice(accepts_inbound),
                thread_id=link.thread_id,
            )
        except Exception:
            logger.debug("mirror-link reminder delivery failed", exc_info=True)
            return web.json_response({"error": "failed to post reminder"}, status=502)
        sel().log_api_access(
            caller="dashboard",
            operation="chat.mirror_reminder",
            outcome="success",
            source="dashboard",
            resources=f"{slot.key} -> {link.channel_type}",
        )
        return web.json_response(
            {"ok": True, "already_linked": True, "channel_type": link.channel_type}
        )

    if not channel_type:
        return web.json_response(
            {"error": "channel_type required", "code": "channel_type_required"}, status=400
        )
    if channel_type == SLACK_NAMESPACE:
        return web.json_response(
            {"error": "use /slack-link for Slack", "code": "use_slack_link"}, status=400
        )
    if not target_id:
        return web.json_response(
            {"error": "target_id required", "code": "target_id_required"}, status=400
        )
    transport = state.get_channel_transport(channel_type)
    if transport is None:
        return web.json_response(
            {"error": f"channel '{channel_type}' not connected", "code": "channel_not_connected"},
            status=503,
        )
    if not transport.capabilities.supports_proactive_send:
        # The channel type stays in the advisory prose only. ``code`` is the
        # stable contract, so it names the CONDITION and never interpolates a
        # request value a client would have to parse back out.
        return web.json_response(
            {
                "error": f"channel '{channel_type}' cannot mirror (no proactive send)",
                "code": "channel_not_proactive",
            },
            status=400,
        )
    session_key = effective_session_key(slot)
    # Resolving an opaque configured target can itself open a remote
    # conversation (for example, Discord creates a DM channel). The governance
    # check runs inside the lock below, after the wait, so a profile edit while
    # this request is queued is honored before that network side effect.
    provisional_link = ChannelLink(
        channel_type=channel_type,
        channel_id=target_id,
        thread_id=thread_id,
    )

    async def _resolve_and_claim() -> web.Response | tuple[ChannelLink, str, str | None, bool, Any]:
        """Run governance, conductor checks, target resolution and claim atomically.

        Resolving a Discord target can create a DM, so an agent switch must not
        land between the conductor check and the claim: the switch holds
        ``slot._lock`` and the session switch lock, and the caller takes both
        across this whole transaction. Returns the claimed-link context, or the
        refusal response.
        """
        # The lock waits above can outlive a governance profile edit. Decide
        # permission only now, inside both locks, before the resolve below opens
        # a DM: a revoked target must not leave a remote conversation behind.
        #
        # check_recipient=False, deliberately: this provisional link carries the
        # configured-target SPELLING (``user:<id>``), not a conversation id, and
        # ``may_send_to`` is a recipient predicate over conversation ids — the
        # prefixed spelling can never match a roster of bare ids, so the recipient
        # question is unanswerable at this point. Channel-scope governance and
        # transport capability still run HERE, before the resolve's side effect;
        # the recipient leg is decided below, against the resolved conversation id.
        governed = await asyncio.to_thread(
            functools.partial(
                _resolve_channel_target,
                state,
                session_key,
                provisional_link,
                check_recipient=False,
            )
        )
        if governed is None:
            return web.json_response(
                {"error": "channel is not permitted", "code": "channel_not_permitted"}, status=403
            )
        _, transport = governed
        # The lock waits above can outlive the tab: a close does not take them.
        # Refuse before resolving a target (which can open a DM) for a slot that
        # is gone or closing.
        if not slot_is_live(state, slot):
            return slot_not_found()
        # Check under the lock before the resolve below opens a DM: a Conductor
        # with a Slack audience must be refused before that side effect.
        if conductor_has_slack_audience(state, slot, session_key):
            return _conductor_mirror_refusal(
                slot, f"{channel_type}:{target_id}", "conductor_already_mirrored"
            )
        # A channel-born Conductor already has its one audience: the conversation
        # it came from. It may mirror only to that same origin. Decide that BEFORE
        # resolve_configured_target, which opens a Discord DM for a user target: a
        # refused second audience must not leave a new conversation behind. The
        # atomic check in _claim_binding still judges the resolved conversation.
        if conductor_mode_active(slot) and getattr(slot, "channel_origin", False):
            if not await _channel_origin_target_is_origin(
                state, transport, session_key, channel_type, target_id
            ):
                return _conductor_mirror_refusal(
                    slot, f"{channel_type}:{target_id}", "conductor_already_mirrored"
                )
        # target_id is required and opaque: ALWAYS resolve it through the transport's
        # configured-target allowlist. A raw conversation_id is never accepted as a
        # send target — that would let a caller anchor a session's transcript into an
        # arbitrary, non-allowlisted channel of a governance-permitted type.
        resolved = await transport.resolve_configured_target(target_id)
        # Audit the allowlist decision (allowed/denied) BEFORE branching: a
        # stale/tampered target id that the resolver rejects is an authorization
        # outcome and must land in the SEL trail, not just return a bare 409.
        sel().log_api_access(
            caller="dashboard",
            operation="chat.mirror_target_resolve",
            outcome="allowed" if resolved is not None else "denied",
            source="dashboard",
            resources=f"{slot.key} -> {channel_type}:{target_id}",
        )
        if resolved is None:
            return web.json_response(
                {
                    "error": "configured target is unavailable",
                    "code": "configured_target_unavailable",
                },
                status=409,
            )
        conversation_id, thread_id = resolved

        # Recipient authorization, decided against the RESOLVED conversation id —
        # the leg the pre-resolve ladder call above skipped (check_recipient=False),
        # because only now does an id of the kind ``may_send_to`` judges exist. One
        # shared spelling: ``_authorize_recipient`` is the exact function the
        # ladder's own recipient leg runs, so the two paths cannot drift. The
        # principal comes from the target spelling, the posture
        # ``handlers/messaging._deliver_channel_dm`` established for a ``user:<id>``
        # target: the id came off the transport's own allow-list (the resolver just
        # enforced membership), which is the authoritative answer a session-key
        # derivation cannot reach here — a dashboard key names no channel peer. A
        # non-``user:`` target (Webex ``room:``, Discord ``thread:``) names no single
        # principal, and the empty string tells the transport so rather than handing
        # a room id to a check that tests user rosters.
        #
        # audit_allowed=True: this decision admits a recipient once per link, sits
        # beside the resolver's both-outcome audit, and the SEL trail must show the
        # authorization that admitted the recipient, not only refusals.
        target_kind, target_sep, target_value = target_id.partition(":")
        recipient_principal = target_value if (target_sep and target_kind == "user") else ""
        if not _authorize_recipient(
            transport,
            channel_type,
            conversation_id,
            thread_id,
            principal=recipient_principal,
            session_key=session_key,
            audit_allowed=True,
        ):
            return web.json_response(
                {"error": "channel is not permitted", "code": "channel_not_permitted"}, status=403
            )

        # Webex resolves a ``user:<email>`` target to the email its send path
        # addresses, while the origin link records the same direct conversation
        # by room id. Canonicalize before the link and its admission are built so
        # the stored location and the audience check agree with the origin.
        canonical = canonical_channel_link(
            state,
            session_key,
            ChannelLink(channel_type=channel_type, channel_id=conversation_id, thread_id=thread_id),
        )
        conversation_id, thread_id = canonical.channel_id, canonical.thread_id

        # The link records the peer it was just authorized for. A ``chat-*`` key
        # names no principal, so on every later dashboard-driven delivery into a DM
        # whose conversation id cannot be tested against a user roster -- Discord's
        # -- the per-send ladder (``chat_runner._recipient_principal``) reads this
        # record instead. This handler is one of the two paths that may MINT its
        # admission: a MAC only the gateway can compute, over this session and this
        # whole location, signed HERE right after the admission above and in the same
        # object as the conversation id, so it can only ever describe this
        # conversation; the map stores it verbatim and never re-signs, so a row
        # rewritten by in-sandbox code (the session map is writable there) fails to
        # verify and is refused. The transport's own record of the DM -- the pairing
        # the ``resolve_configured_target`` call above just left when it opened it --
        # must agree whenever it exists. A room or thread target names nobody and is
        # signed only when the session is key-named, whose every row is signed.
        link = ChannelLink(
            channel_type=channel_type,
            channel_id=conversation_id,
            thread_id=thread_id,
            principal=recipient_principal or None,
        )
        link = dataclasses.replace(link, admission=sign_mirror_admission(session_key, link) or None)
        accepts_inbound = _resumes_inbound(transport, conversation_id, thread_id)

        # Refuse an occupied conversation BEFORE anything is posted into it. The
        # authoritative check is the atomic one inside ``set_mirror_link`` at the
        # bottom, but that fires only after the link notice and the whole catch-up
        # transcript have already been delivered — and a binding can be unwound
        # while posted messages cannot. So ask the same question here, at the first
        # point the real location is known, and answer with the same 409.
        #
        # ``accepts_inbound`` is threaded through so this asks the writer's EXACT
        # question. Without it the precheck would refuse where the writer allows —
        # rejecting a second outbound-only mirror on transports that cannot resume at
        # all, whose in-channel link handlers do not translate the refusal because
        # they can never provoke it.
        #
        # Degrades open on anything it cannot interpret: a SessionManager double that
        # lacks the accessor simply gets no precheck, and the writer still enforces.
        # That trades a late refusal for a missing one, never a wrong binding.
        #
        # The ``isinstance`` is load-bearing, not defensive clutter. A stubbed
        # SessionManager answers with a Mock, and a Mock is TRUTHY — read as a rival
        # list it would refuse every connect in every test double's world, and the
        # refusal would look like a real conflict. Only an actual list is an answer.
        try:
            rivals = state.sessions.mirror_claim_blockers(
                session_key, link, accepts_inbound=accepts_inbound
            )
        except Exception:
            logger.debug("mirror-link: occupancy precheck unavailable", exc_info=True)
            rivals = None
        occupants = list(rivals) if isinstance(rivals, list) else []
        if occupants:
            sel().log_api_access(
                caller="dashboard",
                operation="chat.mirror_link",
                outcome="denied",
                source="dashboard",
                resources=f"{slot.key} -> {channel_type}:{conversation_id} (occupied)",
            )
            return web.json_response(
                {
                    "error": "another session is already linked to this conversation",
                    "code": "conversation_occupied",
                },
                status=409,
            )

        # Claim the binding BEFORE anything is posted into the conversation.
        #
        # The notice announces a link that does not exist yet, and the catch-up
        # transcript after it is delivered one message at a time against the
        # transport's rate limit — Telegram is roughly one per second — so the gap
        # between the announcement and the claim is as many seconds as there are
        # backfill messages, not an instant. An inbound reply arriving in it resolves
        # no binding and runs in the channel's NATIVE session: the very session the
        # notice just said the user had left, with none of this transcript.
        #
        # Claiming first is what this module's own precheck reasoning argues for — a
        # binding can be unwound, posted messages cannot — so the unwindable half goes
        # first and every failure path below releases it. The prior state is captured
        # rather than assumed, because linking is also how an EXISTING mirror is
        # rebound: a failed rebind must leave the old binding exactly as it was, not
        # unlink the session.
        previous_link = state.sessions.get_mirror_link(session_key)
        previous_inbound = False
        if previous_link is not None:
            try:
                previous_inbound = session_key in state.sessions.find_mirror_sessions(
                    previous_link, inbound_only=True
                )
            except Exception:
                logger.debug("mirror-link: could not read the prior inbound flag", exc_info=True)
        previous_opt_out: bool | None
        try:
            # Off the loop: this READ writes. On a legacy row ``mirror_opt_out``
            # promotes it inside ``batched_save``, which rewrites the whole map file —
            # the same synchronous stall the claim below is offloaded to avoid.
            previous_opt_out = bool(
                await asyncio.to_thread(state.sessions.mirror_opt_out, session_key)
            )
        except Exception:
            # UNKNOWN, not False. A failed read must not mutate state: defaulting here
            # would let the rollback below write an opt-out the user never chose,
            # silently clearing a standing refusal to mirror. Unknown means the
            # rollback leaves that flag alone.
            logger.debug("mirror-link: could not read the prior opt-out", exc_info=True)
            previous_opt_out = None

        def _claim_binding() -> None:
            # Off the loop, and one critical section: ``batched_save`` holds the map
            # lock across the block and rewrites the whole map file on the way out, so
            # on the loop this write stalls every other task. Await-free by
            # construction, because the lock is per-thread reentrant.
            with state.sessions.batched_save():
                # The target resolution above awaits; the tab may have closed
                # during it. Do not claim a conversation for a slot that is no
                # longer live.
                if not slot_is_live(state, slot):
                    raise _SlotClosed
                # Same map-lock critical section as the Slack link's audience check
                # and write, so a Slack commit cannot land between this check and
                # the mirror write. A mirror replaces a mirror; only a Slack thread
                # or a channel origin makes this a second audience.
                if conductor_second_audience(
                    state, slot, session_key, adding_slack=False, candidate=link
                ):
                    raise _ConductorAudienceConflict
                # The LINK first, deliberately. ``set_mirror_link`` is the call that can
                # refuse (``ConversationOwnershipConflict``), and it refuses before
                # mutating, so ordering it first means a refused claim leaves nothing
                # behind. Withdrawing the opt-out first would flip a standing refusal
                # for a link that never happened. Both writes share this one critical
                # section and one file write, so the order costs nothing.
                state.sessions.set_mirror_link(
                    session_key,
                    link,
                    # Mark the binding inbound-capable only where the transport's
                    # inbound path actually resolves it. Without this the connect
                    # writes an outbound-only binding, ``resumed_session`` skips it,
                    # and the user's reply starts a brand-new session with none of
                    # this transcript.
                    accepts_inbound=accepts_inbound,
                )
                # An explicit bind is explicit intent to mirror, so it withdraws any
                # standing refusal of the AUTOMATIC bind. Without this the two
                # disagree: a channel that re-asserts its own conversation every turn
                # would keep declining while the user is looking at a link they just
                # made, and a later automatic pass would have to guess which of the
                # two the user meant.
                state.sessions.set_mirror_opt_out(session_key, False)

        def _release_binding() -> None:
            with state.sessions.batched_save():
                # Conditional, and the check shares this critical section with the
                # writes below so it cannot go stale between them. A rebind — from the
                # dashboard, another channel, or a second link request — may have landed
                # between the claim and this failure, and it takes no lock of ours. Undo
                # only while the binding is still THIS request's claim; anything newer is
                # deliberate state and outranks a stale restore, the opt-out included.
                # Whole-row identity, not location: a re-link of this session to the same
                # conversation under a refreshed admission (after a signing-key rotation)
                # is exactly such newer state, and a location match would clear it and
                # put the obsolete row back.
                current = state.sessions.get_mirror_link(session_key)
                if current is None or not current.same_row(link):
                    logger.info(
                        "mirror-link: leaving a newer binding for %s in place after a failed link",
                        session_key,
                    )
                    return
                if previous_opt_out is not None:
                    state.sessions.set_mirror_opt_out(session_key, previous_opt_out)
                if previous_link is None:
                    state.sessions.clear_mirror_link(
                        session_key, reason=UNBIND_REASON_DASHBOARD_UNLINK
                    )
                else:
                    # The prior row came back from the store, which in-sandbox code can
                    # write, so it is restored as a rollback may restore it: its peer
                    # rides along only under an admission that still verifies for this
                    # session; otherwise the binding goes back without one and the
                    # recipient check refuses it until the session is re-linked.
                    state.sessions.set_mirror_link(
                        session_key,
                        restorable_link(session_key, previous_link),
                        accepts_inbound=previous_inbound,
                        reason=UNBIND_REASON_DASHBOARD_UNLINK,
                    )

        async def _release_after_failure() -> None:
            """Undo the claim, best-effort: the caller is already returning an error."""
            try:
                await asyncio.to_thread(_release_binding)
            except Exception:
                logger.warning(
                    "mirror-link: could not release the claim for %s after a failed link",
                    session_key,
                    exc_info=True,
                )

        # The caller holds slot._lock and then the session switch lock across
        # the conductor checks, target resolution and this claim. Alias tabs
        # share a TranscriptBinding but hold different slot locks, so the
        # session lock is what orders an agent switch against this claim. The
        # worker takes the map lock inside.
        #
        # The claim is written for the session this link was judged for: a binder
        # that rebound the slot during the awaits above is refused before anything
        # is written.
        if effective_session_key(slot) != session_key:
            from kiro_crew.dashboard.sandboxed_internal_caller import audit_late_rebind

            await audit_late_rebind(request)
            return web.json_response(
                {"error": "the session changed while linking", "code": "session_changed"},
                status=409,
            )
        try:
            await asyncio.to_thread(_claim_binding)
            # Persist before publishing, like the pause and unlink routes: from here
            # on the notice in the channel, the transcript that follows it, the slots
            # push and the `{ok, ...}` answer all report a link the user acts on. The
            # claim ran off the loop, where a batch writes the file inline without a
            # disk sync, so this await writes it again, synced. A failure here undoes
            # the claim (the generic handler below).
            await state.sessions.aflush()
        except _SlotClosed:
            return slot_not_found()
        except _ConductorAudienceConflict as exc:
            # A Conductor gets one audience. The Slack commit checks the mirror under
            # the same map lock, so this is the other half of the same invariant.
            return _conductor_mirror_refusal(slot, f"{channel_type}:{conversation_id}", exc.code)
        except ConversationOwnershipConflict:
            # The precheck above covers the common case; this is the genuine race —
            # someone claimed the conversation while this request was resolving. Report
            # the same conflict rather than a 500, so the client offers "unlink there
            # first" instead of inviting a retry of a request that is behaving
            # correctly. Nothing has been posted, so there is nothing to take back.
            logger.info("mirror-link refused: conversation claimed before the notice")
            sel().log_api_access(
                caller="dashboard",
                operation="chat.mirror_link",
                outcome="denied",
                source="dashboard",
                resources=f"{slot.key} -> {channel_type}:{conversation_id} (raced)",
            )
            return web.json_response(
                {
                    "error": "another session claimed this conversation",
                    "code": "conversation_occupied",
                },
                status=409,
            )
        except Exception:
            # A batch mutates memory inside the block and writes the file on the way
            # OUT, so a failed write leaves a binding that is live but not durable:
            # inbound routing would resolve a session whose link no restart can
            # recover. Put the pre-claim state back and fail with a controlled error
            # rather than letting the 500 leave that binding standing.
            logger.warning(
                "mirror-link: the claim for %s did not persist", session_key, exc_info=True
            )
            await _release_after_failure()
            return web.json_response(
                {"error": "failed to create channel link", "code": "channel_link_failed"},
                status=502,
            )
        # The channel reconciler can bind an unbound tab to its real session
        # without either lock held here, so the key is read again after the
        # off-loop claim: a link that no turn of this tab would reach is undone
        # and refused before any notice says it was made.
        if effective_session_key(slot) != session_key:
            from kiro_crew.dashboard.sandboxed_internal_caller import audit_late_rebind

            await _release_after_failure()
            await audit_late_rebind(request)
            return web.json_response(
                {"error": "the session changed while linking", "code": "session_changed"},
                status=409,
            )
        return link, conversation_id, thread_id, accepts_inbound, _release_after_failure

    async with slot._lock, slot_switch_session_lock(session_key):
        outcome = await _resolve_and_claim()
    if isinstance(outcome, web.Response):
        return outcome
    link, conversation_id, thread_id, accepts_inbound, _release_after_failure = outcome


    try:
        # Recheck at the actual send boundary as well: target resolution can
        # yield while governance is updated. ``link`` is what the map stored -- this
        # handler signed its admission above, and the map stores bytes verbatim --
        # so the recipient leg judges the same record it will judge on every later
        # delivery.
        governed = await asyncio.to_thread(_resolve_channel_target, state, session_key, link)
        if governed is None:
            await _release_after_failure()
            return web.json_response(
                {"error": "channel is not permitted", "code": "channel_not_permitted"}, status=403
            )
        _, live_transport = governed
        await live_transport.send_message(
            conversation_id,
            _link_notice(accepts_inbound),
            thread_id=thread_id,
        )
    except Exception:
        logger.debug("mirror-link initial delivery failed", exc_info=True)
        await _release_after_failure()
        return web.json_response(
            {"error": "failed to create channel link", "code": "channel_link_failed"}, status=502
        )

    # Build the ordered delivery units BEFORE the loop. Each unit is one Slack-
    # free chunk of text, and the gap marker is a unit like any other, so every
    # single thing that crosses the egress boundary gets its own governance
    # re-check below rather than riding along on a message's decision.
    #
    # Offloaded: selection reads the on-disk transcript when the opening turn is
    # off-window, and that read parses every tab_id sibling file. On the loop
    # thread it would stall every other chat turn and the liveness heartbeat.
    selection = await asyncio.to_thread(select_backfill_messages, state, slot)
    if effective_session_key(slot) != session_key:
        # Rebound during the reads: those rows are another session's, so none are sent.
        selection = selection._replace(first_turn=[], recent=[], skipped_turns=0)
    capabilities = getattr(live_transport, "capabilities", None)
    max_chars = getattr(capabilities, "max_message_chars", 0) or _FALLBACK_MAX_MESSAGE_CHARS
    # An answer is markdown and goes out through ``send_markdown``, as the live
    # mirror's does. Where that renders (a transport overriding the base's plain
    # send: Telegram), the label takes its own line, so an answer that opens with
    # a heading, a list or a fence is read as one.
    label_own_line = isinstance(live_transport, MessagingTransport) and (
        type(live_transport).send_markdown is not MessagingTransport.send_markdown
    )

    def _units_for(row: dict) -> list[tuple[str, bool]]:
        # redact_via_context is the canonical egress shim (a loaded companion's
        # extra credential regexes apply, not just the OSS baseline) and it never
        # truncates. Splitting at the transport's own limit matches how a normal
        # mirrored turn is delivered in _deliver_cross_surface_reply, so a long
        # message arrives in full instead of being cut at 2,000 chars. No Slack
        # mrkdwn conversion here: this path targets Telegram/Discord/Teams.
        speaker = "You" if row.get("role") == "user" else "Kiro Crew"
        answer = speaker == "Kiro Crew"
        # DISPLAY form, not just the byte scan: a catch-up row reaches the channel
        # without passing a renderer, so a markdown-collapse credential would be
        # reassembled whole by the client. Same floor and same context-aware
        # redactor as the live legs in ``chat_runner``.
        text, _ = redact_for_display(
            strip_control_comments(backfill_content(row)), redact_via_context
        )
        if answer and capabilities is not None:
            # ``send_markdown`` takes no choices, so a backfilled answer builds no
            # button: number its ``[OPTIONS:]`` choices rather than ship the raw
            # marker, as the live mirror in ``_deliver_cross_surface_reply`` does.
            text = render_options_as_text(text, capabilities)
        label = f"{speaker}:\n" if answer and label_own_line else f"{speaker}: "
        units = split_markdown_safe(f"{label}{text}", max_chars, redactor=redact_via_context)
        # Re-bound: the splitter declines to cut when no budget is clean, and a
        # transport that caps what it accepts truncates the rest after every
        # scan has run. Each unit carries whether it is markdown.
        return [
            (unit, answer) for unit in bounded_for_delivery(units, max_chars, redact_via_context)
        ]

    def _compose_units() -> tuple[list[list[tuple[str, bool]]], list[tuple[str, bool]]]:
        """Every selected row's units, composed off the loop thread.

        Offloaded for the same reason the selection above is, and it matters more
        here: splitting redacts and re-scans each candidate boundary, an imported
        history row carries no size cap, and on the loop thread one large row
        holds the loop long enough for the liveness watchdog to exit the process.
        The Slack twin offloads its own split for this reason.
        """
        return (
            [[unit for row in turn for unit in _units_for(row)] for turn in selection.recent],
            [unit for row in selection.first_turn for unit in _units_for(row)],
        )

    # Bound the INLINE delivery. Unlike the Slack drain this cannot be
    # backgrounded -- the per-unit governance re-check below has to be able to
    # fail the request closed with 403 -- so an unbounded loop would reintroduce
    # the very defect backgrounding fixed on the Slack side: a rate-limited
    # transport (Telegram is roughly one message per second) would hold the HTTP
    # request open past the browser's fetch timeout and the user would see a
    # failed link that had actually persisted.
    #
    # The budget is spent on WHOLE turns in priority order, and every turn it
    # cannot afford is folded into the gap marker's count. Trimming composed
    # units instead would cut a reply mid-sentence and could drop the marker
    # itself -- the one line telling the reader history is missing.
    recent_turn_units, head_units = await asyncio.to_thread(_compose_units)

    total_turns = len(recent_turn_units)

    def _fits(keep: int, with_head: bool) -> bool:
        """Would keeping the newest *keep* turns fit the budget?

        The marker costs a unit only when something is ACTUALLY skipped -- either
        selection already skipped turns, or this budget drops one. Reserving it
        unconditionally made a self-fulfilling gap: with six two-message turns
        every unit fits, but the reservation pushed the oldest turn out and then
        spent the reserved slot announcing the omission it had just caused.
        """
        tail = recent_turn_units[total_turns - keep :] if keep else []
        dropped = total_turns - keep
        marker = 1 if (selection.skipped_turns or dropped) else 0
        head = len(head_units) if with_head else 0
        return sum(len(u) for u in tail) + marker + head <= _MAX_INLINE_BACKFILL_UNITS

    # Priority order: keep as much recent history as fits WITH the opening turn;
    # only give the opening turn up if not even the newest turn fits alongside
    # it; and always keep the newest turn, which is irreducible (shrinking one
    # turn means cutting a reply mid-sentence), even if it alone overruns.
    keep_turns, include_head = 0, False
    if head_units:
        for candidate in range(total_turns, 0, -1):
            if _fits(candidate, True):
                keep_turns, include_head = candidate, True
                break
    if not keep_turns:
        for candidate in range(total_turns, 0, -1):
            if _fits(candidate, False):
                keep_turns, include_head = candidate, False
                break
    if not keep_turns and total_turns:
        keep_turns, include_head = 1, False

    kept = recent_turn_units[total_turns - keep_turns :] if keep_turns else []
    skipped_total = (
        selection.skipped_turns
        + (total_turns - keep_turns)
        + (1 if selection.first_turn and not include_head else 0)
    )

    units: list[tuple[str, bool]] = list(head_units) if include_head else []
    if skipped_total and kept:
        summary = gap_summary(skipped_total)
        deep_link = ""
        try:
            # Offloaded for the same reason as the transcript read: config load
            # is blocking file I/O and must not run on the event loop.
            cfg = await asyncio.to_thread(KiroCrewConfig.load)
            # Same origin choice as send_message's session-link button: this
            # link lands in Slack, so honor slack.use_tunnel_url — a local-only
            # origin is unreachable from a phone. No click token: mirror links
            # can reach shared channels. The tunnel-vs-not decision lives in one
            # shared helper (tunnel_origin_if_opted_in).
            from kiro_crew.dashboard.urls import tunnel_origin_if_opted_in

            tunnel_url = tunnel_origin_if_opted_in(cfg.slack.use_tunnel_url)
            deep_link = session_deep_link(cfg.dashboard.url, slot.key, tunnel_url=tunnel_url)
        except Exception:
            logger.debug("mirror-link: could not build session link", exc_info=True)
        units.append((f"… {summary} — {deep_link}" if deep_link else f"… {summary}", False))
    for turn_units in kept:
        units.extend(turn_units)

    for unit, markdown in units:
        try:
            # Historical context is a sequence of separate egress actions.
            # Stop immediately if policy narrows while the loop is yielding.
            governed = await asyncio.to_thread(_resolve_channel_target, state, session_key, link)
            if governed is None:
                # Policy narrowed mid-delivery: fail closed. Release the claim so
                # no binding outlives the latest governance decision, and do NOT
                # report success. The denial is already SEL-audited inside
                # _resolve_channel_target via vet_and_audit.
                await _release_after_failure()
                return web.json_response(
                    {"error": "channel is not permitted", "code": "channel_not_permitted"},
                    status=403,
                )
            _, live_transport = governed
            send = live_transport.send_markdown if markdown else live_transport.send_message
            await send(conversation_id, unit, thread_id=thread_id)
        except Exception:
            logger.debug("mirror-link context delivery failed", exc_info=True)

    sel().log_api_access(
        caller="dashboard",
        operation="chat.mirror_link",
        outcome="success",
        source="dashboard",
        resources=f"{slot.key} -> {channel_type}",
    )
    state.push_slots_update()
    logger.info("mirror-link: %s -> %s:%s", slot.key, channel_type, conversation_id)
    return web.json_response(
        {"ok": True, "channel_type": channel_type, "conversation_id": conversation_id}
    )


async def api_chat_slot_mirror_pause(request: web.Request) -> web.Response:
    """POST /api/chat/slots/{name}/mirror-pause — set whether turns reach the channel.

    The channel-neutral twin of ``slack-pause``, and what the dashboard's single
    row calls for a non-Slack channel. Body: ``{"paused": bool, "origin": bool}``,
    ``paused`` defaulting to ``true``; it sets a state in both directions for the
    same reason its Slack counterpart does — a session BORN in a channel has no
    binding to re-establish, so reconnecting cannot go through the link endpoint.

    ``origin`` says WHICH non-Slack delivery the row is, because a session can
    hold two: the conversation it was born in and an explicit mirror binding. They
    carry separate flags, so a session born in Discord that also mirrors to
    Telegram can disconnect one without silencing the other. ``409`` when the
    named one is not connected — answering ok would tell the UI it disconnected
    something that was never connected.

    The binding survives, so inbound routing is untouched and a reply still
    resolves to THIS session; only the turn's outbound mirroring stops (see
    ``chat_utils.mirror_is_paused`` for the exact scope). Written on the event
    loop, matching the link writers in this module.
    """
    state: DashboardState = request.app["state"]
    name = request.match_info.get("name") or request.match_info.get("slot", "")
    slot = state.get_slot(name)
    if not slot:
        return slot_not_found()

    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}
    # Only an explicit boolean `false` connects; anything else disconnects, so
    # ambiguous input fails toward the quiet side. Same rule as slack-pause.
    paused = body.get("paused", True) is not False
    # WHICH non-Slack delivery this row is: the conversation the session was born
    # in, or an explicit mirror binding. A session can hold both at once and they
    # mute independently, so the row tells us rather than us guessing from the
    # channel type — which is identical for both.
    origin = body.get("origin", False) is True

    session_key = effective_session_key(slot)
    link = state.sessions.get_mirror_link(session_key)
    explicit_mirror = link is not None and link.channel_type != SLACK_NAMESPACE
    # Checked against the delivery actually named. A Slack-only session
    # synthesizes a Slack ChannelLink from its dedicated fields, which would pass
    # a bare None-check and then mute nothing; Slack is disconnected through its
    # own endpoint, so refusing here keeps the reply honest.
    connected = is_channel_session_key(session_key) if origin else explicit_mirror
    if not connected:
        return web.json_response({"error": "not linked", "code": "mirror_not_linked"}, status=409)

    # Coerced for the same reason as the Slack path: this lands in the response
    # body, so a non-bool from a stubbed manager would 500 at the JSON boundary.
    # On the loop, for the same reason as the Slack twin — see the note there:
    # offloading picks ``_save``'s inline-write branch and holds ``_MAP_LOCK``
    # across the write, which is what stalls the loop rather than what avoids it.
    was_paused = bool(state.sessions.set_mirror_paused(session_key, paused, origin=origin))
    # Persist before publishing: the flag's write is debounced, and everything
    # below -- the note in the channel, the slots push, the `{ok, paused}` answer
    # -- reports a pause (or resume) the user just acted on. A gateway exit before
    # the deferred write would revert it on restart without a word: a channel the
    # user muted starts delivering again. (Same point as the unlink routes.)
    await state.sessions.aflush()

    # Same courtesy note as the Slack thread, for the same reason and under the
    # same governance: a conversation that simply goes quiet cannot be told from a
    # stalled one. Only on the transition, and only when a send target actually
    # resolves — a channel-born session with no explicit binding has nothing this
    # path can address, and a missing note is better than a failed send.
    #
    # Skipped entirely for an ORIGIN disconnect. ``_resolve_mirror_target``
    # resolves the EXPLICIT mirror, which is a different conversation from the one
    # being disconnected whenever a session holds both — so notifying from here
    # would tell the mirror it had been disconnected when it is still connected.
    # A silent origin disconnect is the honest outcome; addressing the born-in
    # conversation is the channel handler's job, not this endpoint's.
    if paused and not was_paused and not origin:
        target = await asyncio.to_thread(_resolve_mirror_target, state, session_key)
        if target is not None:
            mirror_link, transport = target
            note_permitted = False
            try:
                decision = await asyncio.to_thread(
                    vet_and_audit,
                    "channels",
                    mirror_link.channel_type,
                    session_key=session_key,
                    tool_name="chat.mirror_disconnect_note",
                    fail_closed=True,
                )
                note_permitted = bool(getattr(decision, "permitted", False))
            except Exception:
                logger.debug("disconnect note governance check failed", exc_info=True)
                note_permitted = False
            if note_permitted:
                try:
                    await transport.send_markdown(
                        mirror_link.channel_id,
                        "\U0001f50c _Disconnected — the conversation continues in the dashboard._",
                        thread_id=mirror_link.thread_id,
                    )
                except Exception:
                    logger.debug("disconnect note delivery failed", exc_info=True)

    state.push_slots_update()
    sel().log_api_access(
        caller="dashboard",
        operation="chat.mirror_pause" if paused else "chat.mirror_resume",
        outcome="noop" if was_paused == paused else "success",
        source="dashboard",
        resources=slot.key,
    )
    logger.info("mirror-pause: %s paused=%s (was=%s)", slot.key, paused, was_paused)
    return web.json_response({"ok": True, "was_paused": was_paused, "paused": paused})


async def api_chat_slot_mirror_unlink(request: web.Request) -> web.Response:
    """POST /api/chat/slots/{name}/mirror-unlink — stop mirroring this session.

    Clears the session's outbound mirror binding. Idempotent: unlinking a session
    with no mirror returns ``{ok, was_linked: false}``. Unlike Slack links, a
    mirror link is set on the slot's own session key — the channel key for a
    conversation that started on a channel, ``dashboard:<slot>`` otherwise — and
    a single clear on that key suffices: ``SessionMap.clear_mirror_link`` drops
    the canonical binding and, in the same save, any pre-unification derived-key
    row it superseded. Dropping the winner alone would hand the map's read
    fallback to that older row, and the session this request just reported
    unlinked would redraw as mirrored to its previous target.

    Body (optional): ``{channel_type, binding}`` — the binding the caller believes
    it is severing, spelled as the slots projection spells its link row: the
    channel and the row's opaque ``binding`` token, a digest of the whole binding
    (thread id included). The session menu sends it, because the row it renders
    can be stale: a tab that missed a slots push (a reconnecting socket) still
    shows the Discord row after another tab has rebound the slot to Telegram,
    and a key-only clear would then delete the Telegram binding the clicker
    never saw. When the body names one, the compare and the clear are ONE step
    in the map (``SessionMap.clear_mirror_link_if``: the current mirror must
    match on both, under the map's lock, and only then is it cleared -- a rebind
    landing between a route-level read and its clear would otherwise be cleared
    by the stale unlink that matched the binding before it); a mismatch is 409
    ``mirror_changed`` and nothing is cleared — and
    nothing is pushed either, so it is the menu's own slots refetch on that
    answer that corrects the stale row. An empty
    body keeps the unconditional clear for callers that have no row in hand.

    A body naming a ``slack`` binding is the slot's Slack THREAD, and this
    handler hands it to ``slack-unlink``'s, which owns that teardown (both key
    spellings, the slot's own fields, the thread's reverse index, the courtesy
    note). The menu therefore posts every row's Unlink here and carries no
    transport assumption of its own; the assumption lives beside the code that
    enforces it: ``mirror-link`` refuses Slack on channel type
    (``use_slack_link``), so no slack-typed mirror binding is creatable, and
    ``SessionMap.get_mirror_link`` already reads the thread as the session's
    mirror. The delegate re-reads the body; aiohttp serves it from the cache
    the first read filled.
    """
    state: DashboardState = request.app["state"]
    expected = await _expected_binding(request)
    if expected is not None and expected[0] == SLACK_NAMESPACE:
        return await api_chat_slot_slack_unlink(request)
    name = request.match_info.get("name") or request.match_info.get("slot", "")
    slot = state.get_slot(name)
    # The body read above can outlast a close and a same-name create; the slot the
    # per-slot checkpoint judged is the only one this may unlink.
    if not slot or checkpoint_slot_replaced(request, slot):
        return slot_not_found()

    session_key = effective_session_key(slot)
    if expected is not None:
        # Compare and clear are ONE guarded step in the map: a rebind landing
        # between a route-level read and its clear (another thread's `!sessions`
        # pick, a rival claim, the dispatcher re-asserting an origin mirror)
        # would be cleared by the stale unlink that matched the binding before
        # it. False is a mismatch and nothing was touched.
        channel_type, token = expected
        if not state.sessions.clear_mirror_link_if(
            session_key, channel_type, token, reason=UNBIND_REASON_DASHBOARD_UNLINK
        ):
            sel().log_api_access(
                caller="dashboard",
                operation="chat.mirror_unlink",
                outcome="denied",
                source="dashboard",
                resources=f"{slot.key} reason=mirror_changed",
            )
            logger.info("mirror-unlink: %s refused, the binding changed under the menu", slot.key)
            return web.json_response(
                {
                    "error": "the session's linked channel changed; nothing was unlinked",
                    "code": "mirror_changed",
                },
                status=409,
            )
        cleared = True
    else:
        cleared = state.sessions.clear_mirror_link(
            session_key, reason=UNBIND_REASON_DASHBOARD_UNLINK
        )
    # Persist before publishing. The map's writer is debounced, so without this
    # the slots push and the `{ok, was_linked: true}` below would report a
    # sever that a gateway exit before the flush undoes: the binding reloads on
    # restart and the channel keeps driving a session the user was told it no
    # longer does. Awaited here rather than made the map's default because the
    # writers that are not answering a user (inbound turns, the dispatcher's
    # origin rebind) tolerate the debounce; every dashboard route that publishes
    # a state the user just acted on -- link, pause, unlink, on both the mirror
    # and the Slack side -- flushes first.
    await state.sessions.aflush()
    state.push_slots_update()
    sel().log_api_access(
        caller="dashboard",
        operation="chat.mirror_unlink",
        outcome="success" if cleared else "noop",
        source="dashboard",
        resources=slot.key,
    )
    logger.info("mirror-unlink: %s (was_linked=%s)", slot.key, cleared)
    return web.json_response({"ok": True, "was_linked": cleared})
