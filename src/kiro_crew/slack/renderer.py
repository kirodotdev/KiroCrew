"""Slack ``Renderer`` for the channel-neutral ``TurnDriver``.

Maps the abstract ``OutputEvent`` stream emitted by
``kiro_crew.messaging.TurnDriver`` onto Slack's streaming + Block Kit surface
via ``SlackClientOps``. This is the Slack-specific half of the neutral
messaging layer.

Import direction: ``slack`` -> ``messaging`` (never the reverse), so this lives
in the ``slack`` package and consumes the neutral ``messaging`` contracts.

``prompt_choice`` (the first-class approval event) renders as Block Kit
approve/deny buttons. The interactive decision is awaited via
:class:`SlackApprovalDecider`, whose future is resolved by the Slack
interaction handler when the user clicks a button.

Two channel-neutral halves own work this module deliberately does not:

* **Length splitting** belongs to
  :func:`kiro_crew.messaging.split.split_markdown_safe`, the shared fence-safe
  splitter, so this renderer owns no fence grammar. ``slack/format.py``'s
  ``split_message`` cuts at a line break and repairs a cut fence through the same
  module's ``rebalance_fenced_cuts``; it stays for the native handler's call
  sites. The splitter's streaming contract is
  consumed as written: every chunk but the last is sealed, the final one is left
  open, and the one documented over-``limit`` case (a whole line placed with its
  fence scaffolding) is bounded again against the limit Slack's own update path
  truncates at.
* **Outbound local-image extraction** belongs to
  :mod:`kiro_crew.messaging.outbound_files`, with Slack's per-file ceiling, count
  cap and ``files_upload_v2`` call in :mod:`kiro_crew.slack.files`. Extraction
  runs once, at the SEMANTIC seal (``on_done``), never on a length cut, so a
  reference is always seen whole and in its original fence context. Slack's
  stream is append-only, so markup is withheld from live frames rather than
  hidden and later edited away, and the withheld tail lands at the seal.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from typing import Any, Awaitable, Callable, Sequence

from kiro_crew.constants import DENY_CAUSE_APPROVAL_TIMEOUT, strip_control_comments
from kiro_crew.dashboard.turn_dispatch import tool_approval_timeout_secs
from kiro_crew.messaging.approval import adoptable_reservation
from kiro_crew.messaging.display_safety import redact_for_display
from kiro_crew.messaging.empty_turn_copy import UNFINISHED_TURN_NOTICE
from kiro_crew.messaging.outbound_files import (
    OutboundFile,
    Rejection,
    hide_local_refs,
)
from kiro_crew.messaging.renderer import (
    Renderer,
    chunk_text,
    count_redaction_tags,
    new_approval_nonce,
    nonce_eq,
    redaction_notice,
)
from kiro_crew.messaging.split import repaired_for_delivery, split_markdown_safe
from kiro_crew.messaging.transport import TransportCapabilities
from kiro_crew.security import redact_credentials, redact_exfiltration_urls
from kiro_crew.slack.approval_card import approval_detail_blocks, approval_header_text, bounded_scan
from kiro_crew.slack.approval_tokens import (  # noqa: F401 -- re-exported
    _APPROVAL_TOKEN_SEP,
    _approval_registry_key,
    build_approval_token,
    split_approval_token,
)
from kiro_crew.slack.code_channels.binding import no_reactions as code_channel_quiet
from kiro_crew.slack.files import (
    extract_outbound_with_audit,
    rejection_notes,
    remaining_upload_limits,
    upload_outbound_files_reporting,
)
from kiro_crew.slack.format import (
    SLACK_MSG_LIMIT,
    TRUNCATION_NOTICE,
    extract_options,
    is_wait_identity,
    strip_thinking_tags,
)
from kiro_crew.slack.handler import (
    _APPROVAL_TIMEOUT,
    _NO_RESPONSE,
    _STREAM_CONTINUED,
    _THINKING,
    StatusReactionController,
    _append_footer_actions,
    build_timing_footer,
    seal_stream,
)
from kiro_crew.slack.no_stream_reply import markdown_blocks, post_markdown, seal_placeholder
from kiro_crew.slack.outbound import PostedOptions
from kiro_crew.slack.renderer_session_status import ApprovalSessionStatus
from kiro_crew.slack.renderer_steer_note import SteerNote, without_steer_notes
from kiro_crew.slack.renderer_stream_debt import StreamDebtNotice
from kiro_crew.slack.renderer_stream_renewal import StreamRenewal
from kiro_crew.slack.renderer_thinking import ThinkingReply
from kiro_crew.slack.reply_pieces import (  # noqa: F401 -- re-exported
    _NARRATION_MAX_CHARS,
    _SPLIT_HEADROOM,
    _STREAM_APPEND_MAX,
    PARTIAL_TURN_MARKER,
    _append_pieces,
    _reply_construct_open,
)
from kiro_crew.slack.step_labels import slack_step_label
from kiro_crew.slack.stream_window import messages_noted, stream_clock
from kiro_crew.slack.transport import SLACK_CAPABILITIES
from kiro_crew.tool_call_title import format_raw_command

logger = logging.getLogger(__name__)

#: Block Kit action_id prefixes for tool approve/deny buttons.
TOOL_APPROVE_ACTION_PREFIX = "mc_tool_approve_"
TOOL_DENY_ACTION_PREFIX = "mc_tool_deny_"
#: "Trust" auto-approves all subsequent tools for THIS session only (not
#: global). Mirrors the native path's per-session trust_tool button.
TOOL_TRUST_ACTION_PREFIX = "mc_tool_trust_"

#: Thread-status text shown while the turn is in flight (mirrors handler).
_STATUS_WORKING = "is working on your request"


def _redact_all(text: str) -> str:
    """Both outbound redactors as one callable, in the canonical order."""
    text, _ = redact_exfiltration_urls(text)
    return redact_credentials(text)[0]


def _display_safe(text: str) -> str:
    """Redact against what Slack RENDERS, not only the bytes sent.

    The twin of the Discord renderer's ``_redact_transformed``, and applied at
    EVERY model-authored egress in this file rather than at whichever one a
    reviewer last looked at. Neither ``AKIA**<rest>**`` nor
    ``[AKIA](https://x)<rest>`` matches a credential pattern as written, and Slack
    renders the markup away and shows the reader an intact key -- so a literal-only
    scan is not a floor, it is a scan of one of the two forms that leave here.

    Idempotent, so applying it twice on a path (a released tail, then its append)
    costs nothing and keeps the guarantee at the sink instead of at the caller.
    """
    return redact_for_display(text, _redact_all)[0]


#: Slack channel capabilities live in ``slack/transport.py`` (imported above).
#: This module deliberately carries no second literal copy of the declaration;
#: two literals for one fact is a drift hazard.


def build_approval_blocks(
    title: str,
    request_id: str | int,
    session_key: str = "",
    nonce: str = "",
    *,
    purpose: str = "",
    tool_input: str = "",
    mcp_identity: tuple[str, str] = ("", ""),
) -> list[dict[str, Any]]:
    """Build Block Kit approve/deny buttons for a tool-permission request.

    Above them, the tool, the trusted *mcp_identity* server it runs on, its *purpose*
    and *tool_input*, drawn by :mod:`kiro_crew.slack.approval_card` for the approver.

    The ``action_id``s and ``value`` encode a session-namespaced approval token
    (``session_key:request_id``) so the interaction handler correlates a click
    back to the awaiting decider WITHOUT colliding across concurrent sessions
    (kiro-cli request ids restart at 1 per session).

    *nonce* is this prompt's own discriminator, minted by
    :meth:`SlackApprovalDecider.reserve`. Without it the token names only a
    session and a request id, both of which recur: a provider restart puts request
    id ``1`` back in play, and buttons from a timed-out prompt stay clickable
    because only a DECIDED click rewrites the message. A press on those would then
    carry a token the registry accepts and would approve -- or Trust -- a request
    nobody read. An empty *nonce* builds a token the decider refuses, so a caller
    that armed no window cannot post buttons that authorize anything.

    The nonce rides in each button's ``value`` and NOT in its ``action_id``: the
    interaction handler falls back to the ``action_id`` suffix when a payload
    carries no value, and that fallback splits on ``_``, which the nonce's own
    alphabet contains. A nonce in the ``action_id`` would come back cut in half.
    """
    key = _approval_registry_key(session_key, request_id)
    token = build_approval_token(session_key, request_id, nonce)
    return [
        {"type": "section", "text": {"type": "mrkdwn", "text": approval_header_text(title)}},
        *approval_detail_blocks(purpose, tool_input, mcp_identity),
        {
            "type": "actions",
            "elements": [
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "Approve"},
                    "style": "primary",
                    "action_id": f"{TOOL_APPROVE_ACTION_PREFIX}{key}",
                    "value": token,
                },
                {
                    # Per-session trust: auto-approve all subsequent tools for
                    # THIS session only (not global YOLO). Mirrors native.
                    "type": "button",
                    "text": {"type": "plain_text", "text": "Trust session"},
                    "action_id": f"{TOOL_TRUST_ACTION_PREFIX}{key}",
                    "value": token,
                },
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "Deny"},
                    "style": "danger",
                    "action_id": f"{TOOL_DENY_ACTION_PREFIX}{key}",
                    "value": token,
                },
            ],
        },
    ]


class SlackApprovalDecider:
    """Awaits a human approve/deny/trust decision for an interactive tool prompt.

    The Slack interaction handler calls :meth:`resolve` when a button is
    clicked; :meth:`__call__` (the ``TurnDriver`` decider) awaits that result.
    Registry is keyed by request id (stringified). ``session_key`` lets the
    interaction handler map a click back to its session (for per-session Trust).

    The decision window opens when the prompt is rendered, not when the wait
    starts: :meth:`reserve` opens it and ``__call__`` adopts it. So a click lands
    inside the window from the moment the blocks are built, including across the
    post that makes them visible. It closes at the decision, at the wait's
    timeout, or at a :meth:`discard` / :meth:`discard_session` for a prompt that
    never went out or was never awaited.
    """

    #: Process-global registry mapping request_id -> the decider currently
    #: awaiting it. The Slack interaction handler (module-level, no direct
    #: reference to the per-turn decider) resolves clicks through this.
    _REGISTRY: dict[str, "SlackApprovalDecider"] = {}

    #: Registry keys a wait currently OWNS -- added when ``__call__`` takes the
    #: future and discarded in the same ``finally`` that unregisters it.
    #: :meth:`discard_session` reads this to leave an owned window alone, since a
    #: wait under one session key need not belong to the turn running that sweep.
    _AWAITED: set[str] = set()

    #: Registry key -> the nonce minted for the buttons now showing for it. A
    #: press whose nonce does not match is refused, which is what stops a button
    #: left over from an earlier prompt at the same key from deciding this one.
    #: Retired with the window, so a nonce never outlives the prompt it authorizes.
    _NONCES: dict[str, str] = {}

    def __init__(self, session_key: str = "", requester: str = "") -> None:
        self._futures: dict[str, asyncio.Future[bool]] = {}
        self.session_key = session_key
        self.requester = requester  # the asking turn's Slack user (slack.shared_access)
        #: Why the LAST call denied -- see ``messaging.driver.ApprovalDecider``.
        self.last_deny_cause = ""

    async def __call__(self, event: Any) -> bool:
        self.last_deny_cause = ""
        rid = str(getattr(event, "request_id", ""))
        key = _approval_registry_key(self.session_key, rid)
        # Adopt the reservation opened when the prompt was rendered. The click may
        # ALREADY have landed, in the gap between the blocks going out and this
        # wait starting, in which case the reservation holds the user's decision
        # and there is nothing left to await. Minting a fresh future here would
        # discard that decision and deny when the window elapsed.
        loop = asyncio.get_running_loop()
        reserved = adoptable_reservation(self._futures.get(rid), loop)
        if reserved is not None and reserved.done():
            if reserved.cancelled() or reserved.exception() is not None:
                # A torn-down reservation, not a decision. Open a fresh window
                # rather than read it as consent or as a refusal.
                reserved = None
            else:
                try:
                    return bool(reserved.result())
                finally:
                    self._futures.pop(rid, None)
                    if SlackApprovalDecider._REGISTRY.get(key) is self:
                        SlackApprovalDecider._REGISTRY.pop(key, None)
                        # Retire the nonce with the prompt: a button for a request
                        # id the provider reuses later must match nothing.
                        SlackApprovalDecider._NONCES.pop(key, None)
        fut: asyncio.Future[bool] = reserved if reserved is not None else loop.create_future()
        # _futures is per-decider, so keying by the bare rid is unambiguous
        # here; the process-global _REGISTRY must use the session-namespaced
        # key to avoid cross-session collisions (kiro-cli rids restart at 1).
        self._futures[rid] = fut
        SlackApprovalDecider._REGISTRY[key] = self
        # This wait now owns the key, so the end-of-turn sweep must leave it be.
        SlackApprovalDecider._AWAITED.add(key)
        try:
            # Deny-by-default if the user never clicks within the window.
            window = (
                _APPROVAL_TIMEOUT if _APPROVAL_TIMEOUT is not None else tool_approval_timeout_secs()
            )
            return await asyncio.wait_for(fut, timeout=window)
        except asyncio.TimeoutError:
            # Recorded for the driver, which steers the cause into the turn
            # before it rejects, so the model hears "expired" not "denied".
            self.last_deny_cause = DENY_CAUSE_APPROVAL_TIMEOUT
            return False
        finally:
            SlackApprovalDecider._AWAITED.discard(key)
            self._futures.pop(rid, None)
            if SlackApprovalDecider._REGISTRY.get(key) is self:
                SlackApprovalDecider._REGISTRY.pop(key, None)
                SlackApprovalDecider._NONCES.pop(key, None)

    def reserve(self, request_id: str | int) -> str:
        """Open the decision window BEFORE the prompt is posted, and mint its nonce.

        Called by the renderer as it renders the prompt, because ``TurnDriver``
        dispatches ``PROMPT_CHOICE`` and only then awaits the decider: between the
        blocks becoming visible in the thread and ``__call__`` registering, a click
        that arrived found no decider in ``_REGISTRY``, so ``resolve_global``
        reported it as already expired and the request denied itself when the
        window elapsed. Reserving first means the window is open for the whole time
        the buttons are clickable.

        Registers the decider in the process-global registry too, since that is
        what the interaction handler resolves and reads Trust's session through --
        a reserved future nobody can reach would close no gap at all.

        Returns the nonce the buttons must carry. The registry key recurs -- a
        provider restart replays request id ``1`` -- so the key alone cannot tell
        this prompt's buttons from an earlier prompt's still sitting in the thread.
        The nonce is minted per prompt and retired with it, which is what makes a
        stale press unusable instead of authoritative.

        Never replaces a LIVE future, in either direction: a second reserve for one
        request, or a reserve that follows the wait, keeps the object the waiter is
        blocked on. Replacing it would leave that waiter on a future nobody
        resolves. A DONE future IS replaced, so a decision left unawaited cannot be
        adopted by the next request to reuse this id. The nonce is re-minted either
        way, so the buttons going out now are the only ones that can decide.

        Inert off the event loop: a reservation is a promise to a wait that runs on
        THIS loop, so without one there is no waiter to hold a window open for, and
        a caller that cannot await the decider cannot be raced by a click. Nothing
        is armed and no nonce is returned, so such a caller's buttons resolve
        nothing rather than carrying an authorization no wait will honour.
        """
        rid = str(request_id)
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return ""
        pending = adoptable_reservation(self._futures.get(rid), loop)
        if pending is None or pending.done():
            self._futures[rid] = loop.create_future()
        key = _approval_registry_key(self.session_key, rid)
        SlackApprovalDecider._REGISTRY[key] = self
        nonce = new_approval_nonce()
        SlackApprovalDecider._NONCES[key] = nonce
        return nonce

    def on_decided(self, request_id: str | int, callback: Callable[[], None]) -> bool:
        """Run *callback* once the reserved window for *request_id* is decided.

        Any end counts -- a click, the deny-by-default timeout, a teardown -- since
        after each one the turn waits on nobody. A window already decided (a click
        that beat this call) runs *callback* on the next loop pass. False when no
        reservation is open (off the loop).
        """
        fut = self._futures.get(str(request_id))
        if fut is None:
            return False
        # On a done future asyncio schedules the callback instead of dropping it.
        fut.add_done_callback(lambda _f: callback())
        return True

    def discard(self, request_id: str | int) -> None:
        """Close a window whose prompt never went out (idempotent).

        ``__call__`` clears its own entry in a ``finally``, but a renderer that
        reserves and then fails to post has no wait to run it, and the driver
        unwinds with the raise rather than reaching the decider. Without this the
        reservation would outlive a prompt nobody saw, and a later click would
        resolve a future nobody awaits while the user is told it worked.
        """
        rid = str(request_id)
        self._futures.pop(rid, None)
        key = _approval_registry_key(self.session_key, rid)
        if SlackApprovalDecider._REGISTRY.get(key) is self:
            SlackApprovalDecider._REGISTRY.pop(key, None)
            SlackApprovalDecider._NONCES.pop(key, None)

    @classmethod
    def discard_session(cls, session_key: str) -> None:
        """Drop *session_key*'s unawaited reservations at the end of its turn.

        Covers the one case neither ``__call__`` nor :meth:`discard` can: the
        prompt went out and the turn then ended before the driver reached the
        decider -- a cancellation, or a failure between the two. No wait ever ran,
        so nothing else closes that window, and a click landing in it would resolve
        a future nobody awaits and be reported to the user as applied.

        Drops every reservation no wait OWNS, whatever state its future is in, and
        matches on the namespaced prefix with its own ``:`` so one session key
        cannot match another that merely starts the same way. A completed future no
        wait adopted has no reader -- ``__call__`` for that turn never ran, and
        :meth:`reserve` replaces a done future rather than letting the next request
        at this id inherit it -- so keeping it retains the future, its nonce and
        this decider for the life of the process, once per request id. The retained
        nonce is the worse half: the buttons stay in the thread, so a later press
        still matches, and while :meth:`resolve_global` refuses it as already
        answered, :meth:`session_for` would hand back the session and grant Trust.

        Skips a key a wait OWNS, which keeps this a sweep of unawaited windows
        rather than of every window a session holds. A wait under one session key
        need not belong to the turn running the sweep, and popping a future an
        operator is still deciding on would deny at its timeout on a refusal
        nobody made. Ownership is the predicate rather than the shape of the
        request id, so a wait added later is covered without being enumerated.
        """
        prefix = f"{session_key}:"
        for key in [k for k in cls._REGISTRY if k.startswith(prefix) and k not in cls._AWAITED]:
            dec = cls._REGISTRY.get(key)
            if dec is None:
                continue
            rid = key.rsplit(":", 1)[-1]
            dec._futures.pop(rid, None)
            cls._REGISTRY.pop(key, None)
            # The nonce is what authorizes a press, so a swept window must not
            # leave one live: the buttons stay in the thread after the turn.
            cls._NONCES.pop(key, None)

    def resolve(self, request_id: str | int, approved: bool) -> bool:
        """Resolve a pending approval. Returns True iff a future was waiting."""
        fut = self._futures.get(str(request_id))
        if fut is not None and not fut.done():
            fut.set_result(approved)
            return True
        return False

    @classmethod
    def nonce_matches(cls, registry_key: str | int, nonce: str) -> bool:
        """Whether *nonce* is the one minted for the prompt currently at that key.

        The registry key is ``session_key:request_id`` and BOTH halves recur: ids
        restart at ``1`` in every provider process, and a session key outlives any
        one prompt. So a button still sitting in the thread from an earlier prompt
        names a key that can be live again for a different tool, and a press on it
        would otherwise be indistinguishable from a press on the real one. Only an
        unpredictable per-prompt value tells them apart.

        Deny-by-default: no nonce armed, or none supplied, is a refusal rather than
        a pass. Compared in constant time, since a mismatch is a security answer.
        """
        expected = cls._NONCES.get(str(registry_key))
        if not expected or not nonce:
            return False
        return nonce_eq(expected, nonce)

    @classmethod
    def resolve_global(cls, registry_key: str | int, approved: bool, *, nonce: str = "") -> bool:
        """Resolve a pending approval via the process-global registry.

        *registry_key* is the session-namespaced token from the button
        (``session_key:request_id``, or a bare id when no session), and *nonce* is
        that button's per-prompt discriminator. Used by the Slack interaction
        handler, which has no direct reference to the per-turn decider. Returns
        True iff a matching pending prompt was resolved (False if it already
        expired, was answered, or the press came from a stale prompt's buttons).
        """
        if not cls.nonce_matches(registry_key, nonce):
            return False
        dec = cls._REGISTRY.get(str(registry_key))
        if dec is None:
            return False
        # Split the namespaced token back to the bare rid for the decider's
        # per-turn _futures lookup (rsplit is safe: the rid never contains ':').
        rid = str(registry_key).rsplit(":", 1)[-1]
        return dec.resolve(rid, approved)

    @classmethod
    def session_for(cls, registry_key: str | int, *, nonce: str = "") -> str:
        """Return the session_key of the decider awaiting *registry_key* (or "").

        Lets the interaction handler grant per-session Trust for a click without
        a direct decider reference. *registry_key* is the session-namespaced
        token from the button.

        Gated on the nonce as well, because Trust is the wider grant of the two:
        the handler escalates the session BEFORE resolving, so a stale press that
        named a live key would auto-approve every later tool in that session even
        if the resolve behind it then refused.

        Answered only while a press could also DECIDE: the prompt's future must
        exist and still be pending. The nonce alone is the weaker question, because
        it is retired by the wait's ``finally`` rather than by the decision itself
        -- so between a Deny resolving the future and that wait resuming, and for
        any window a sweep left behind, the nonce still matches a prompt nothing can
        answer. Trust granted there escalates the session for every later tool while
        the handler reports the press as expired.
        """
        if not cls.nonce_matches(registry_key, nonce):
            return ""
        dec = cls._REGISTRY.get(str(registry_key))
        if dec is None:
            return ""
        rid = str(registry_key).rsplit(":", 1)[-1]
        fut = dec._futures.get(rid)
        if fut is None or fut.done():
            return ""
        return dec.session_key


class SlackRenderer(
    ApprovalSessionStatus, SteerNote, StreamDebtNotice, StreamRenewal, ThinkingReply, Renderer
):
    """Renders abstract output events onto a Slack thread.

    Holds (and exposes) the underlying ``SlackClientOps`` so the inline
    dashboard->Slack mirror keeps working unchanged (guardrail G2). The
    streaming message is lazily opened on the first text/tool event.
    """

    channel_type = "slack"

    def __init__(
        self,
        slack: Any,
        channel: str,
        thread_ts: str | None,
        *,
        react_ts: str | None = None,
        reactions_enabled: bool = True,
        show_thinking: bool = True,
        capabilities: TransportCapabilities | None = None,
        decider: SlackApprovalDecider | None = None,
        now: Callable[[], float] | None = None,
        user_id: str = "",
        uploads_allowed: bool = True,
        upload_root: str = "",
    ) -> None:
        super().__init__(capabilities or SLACK_CAPABILITIES)
        self.slack = slack
        self.channel = channel
        self.thread_ts = thread_ts
        # The sending user. Two consumers:
        #   * DashboardContributor.decorate_reply on the final outbound text, so a
        #     composed edition can refresh its auth window / append an expiry
        #     footer on the transport reply path too (native handle_message
        #     already wires decorate_reply; this closes the gap so the DEFAULT
        #     non-review Slack traffic gets the same treatment).
        #   * chat.startStream recipient routing. Slack rejects the call with
        #     ``missing_recipient_user_id`` when it is absent, and the renderer
        #     then silently demotes to the non-streaming chat.update surface, so
        #     dropping this value kills streaming for the whole transport path.
        # Empty when the caller has no sender id; both consumers no-op on "".
        self._user_id = user_id
        # Message ts to react to (the user's triggering message). Falls back
        # to thread_ts so reactions still attach when not supplied separately.
        self._react_ts = react_ts or thread_ts or ""
        # The message answered is the root of a 1:1 DM thread: the footer says how to go on.
        self._dm_root = channel.startswith("D") and bool(thread_ts) and react_ts == thread_ts
        self._reactions_enabled = reactions_enabled and not code_channel_quiet(channel)
        # When slack.show_thinking is on, surface the model's reasoning as a Thinking
        # thread reply above the answer (``ThinkingReply``). Off => reasoning stays
        # private, only the typing indicator moves.
        self._show_thinking = show_thinking
        self._thinking_accumulated = ""
        self._init_thinking()
        self.decider = decider
        # Monotonic clock seam: injectable so tool timing is deterministic
        # in tests and harness-controllable once handle_message drives this.
        self._now = now or time.monotonic
        self._stream_ts: str | None = None
        # ``stream_clock()`` reading when the live stream was opened; 0 when none is
        # open. Slack ends a stream 10 minutes after it starts (``stream_window``).
        self._stream_started_at = 0.0
        # ``messages_noted()`` count when the live stream was opened; None with none open.
        self._stream_messages_noted: int | None = None
        self._renewal: asyncio.Task | None = None  # the ``_renew_stream_if_due`` in flight
        self._use_slack_stream = True  # False => chat.update cursor fallback
        # Set at turn end when this turn's footer carried an OPTIONS control, so
        # the dispatcher can record it against the session and expire it later.
        self.posted_options: PostedOptions | None = None
        # Supplied by the dispatcher when it can make this turn durable and stamp
        # the control it is about to post. Takes the final reply text, returns the
        # staleness token (or None to post untokened, which clicks then honour).
        #
        # It is a callback rather than session state on the renderer because the
        # two halves live on opposite sides of this seam: only the renderer knows
        # the final text and whether the turn produced options, and only the
        # dispatcher knows which conversation ran the turn and where its
        # transcript is. Keeping identity out of the renderer is the point of the
        # transport split, so the dispatcher passes in the one operation it owns.
        self.stamp_options: Callable[[str], Awaitable[str | None]] | None = None
        self._accumulated = ""
        # Text Slack has actually SHOWN for this turn — the delivery ledger read by
        # the dispatcher's partial-progress rescue (see ``delivered_text``). It is
        # deliberately NOT ``_accumulated``: that one grows the instant a chunk
        # arrives, while the reply reaches Slack only at the end of the turn, so
        # until then ``_accumulated`` holds text nobody has seen.
        self._delivered = ""
        # Delivery debt: real answer text Slack refused for good -- the append
        # failed AND its post-rotation retry failed, so those characters are on no
        # message.
        #
        # Never cleared, including at a wait boundary. That boundary discards
        # ``_accumulated`` and abandons the message, so text lost before it can no
        # longer be restated from anything the turn still holds -- which is why the
        # debt has to outlive it and be disclosed at the end.
        #
        # Only the streaming finalize reads it. A refused append always attempts a
        # rotation, so a for-good loss leaves the turn in one of two states: the
        # rotation succeeded and the answer now spans two messages, where the loss
        # is disclosed because restating the whole text in the message the reader
        # is watching would repeat the abandoned one; or the rotation failed and
        # the stream was demoted, where the end-of-turn ``chat.update`` already
        # re-sends that segment's complete text and there is nothing to disclose.
        self._stream_debt = False
        #: Raw text of the last closed step that had any: the reply when the
        #: turn ends on a tool call, and the narration a held run completes.
        self._last_segment = ""
        #: Every step's raw narration this turn: a step's details cannot carry a
        #: file, so the images it links go with the reply's (``on_done``).
        self._narration_raw = ""
        #: The text before the last call stayed in the reply; its held end too.
        self._held_end_to_reply = False
        #: The pending step whose narration an approval already showed.
        self._narration_previewed = ""
        #: The step still waiting for the end of its narration, as
        #: ``(task_id, tool_name, stream_ts)``; see ``on_text_continuation``.
        self._narration_pending: tuple[str, str, str | None] | None = None
        #: Last ``(title, status)`` each step was drawn with, so a step can be
        #: redrawn unchanged when its details arrive late.
        self._task_state: dict[str, tuple[str, str]] = {}
        #: Steps already drawn with details (see ``_append_task``).
        self._task_with_details: set[str] = set()
        #: Error outcomes held for a step whose narration is pending (``_outcome``).
        self._deferred_outcomes: dict[str, str] = {}
        #: The turn's raw text as the driver sent it, every step's included:
        #: what ``stamp_options`` records as this turn's reply.
        self._turn_raw = ""
        #: A tool ran since the last text, so the thread status still names it.
        self._status_on_tool = False
        self._task_counter = 0
        self._active_task_id = ""
        self._active_task_title = ""
        #: The purpose the open card is titled with, which a refined title keeps.
        self._active_task_purpose = ""
        #: ACP tool_call_id of the task card ``_active_task_id`` is showing, so a
        #: ``tool_result`` can be matched to the card it finalizes. "" when no
        #: card is open or the transport sent no id.
        self._active_tool_call_id = ""
        #: Terminal outcomes seen for THIS turn's tool calls, keyed by ACP
        #: ``tool_call_id`` -> a ``TERMINAL_TOOL_STATUSES`` value. A call's card
        #: is finalized against this: anything other than "completed" adds the
        #: exact outcome to the card's details. Entries are consumed as their
        #: card closes.
        self._tool_outcomes: dict[str, str] = {}
        #: Cards already finalized this turn, keyed by ACP ``tool_call_id`` ->
        #: (task_id, final title), so a result that lands after its card closed
        #: (out-of-order parallel tool use) can re-emit that exact card.
        self._closed_task_ids: dict[str, tuple[str, str]] = {}
        self._tool_start_time = 0.0  # monotonic ts of current tool start
        self._tool_timer_task: asyncio.Task | None = None  # 30s elapsed updater
        self._controller: Any = None
        self._finalized = False  # guards close() from double-finalizing
        # Redaction placeholders in text this turn shipped: the final answer
        # body counted once at on_done, plus the posted Thinking reasoning. Feeds the
        # post-answer notice, mirroring the native handler's per-turn tally.
        self._redacted_creds = 0
        self._redacted_urls = 0
        self._t0 = 0.0
        self._started = False  # guards on_turn_start against double-fire
        # Whether the "is working" thread status has been cleared. Tracked
        # SEPARATELY from _finalized because on_done sets _finalized=True BEFORE
        # it awaits the file upload and only then clears the status: a
        # cancellation in that window leaves the status set with _finalized
        # already True, so a close() guarded on _finalized would skip the clear
        # and leave the indicator stuck. close() clears whenever the status was
        # set but not yet cleared, regardless of _finalized.
        self._status_cleared = False
        # Outbound-upload gates. The root is the provider's resolved cwd, so it
        # is UNSET until the dispatcher authorizes one (``authorize_upload_root``)
        # and uploads stay off until then: extraction reads files the model named,
        # and "anywhere" is not an approved root.
        self._upload_root = upload_root if os.path.isabs(upload_root) else ""
        # The session's own scratch directory, set only by the dispatcher beside
        # a valid root (``authorize_upload_root``).
        self._scratch_root = ""
        self._uploads_allowed = uploads_allowed
        #: The session's cwd once known (``authorize_upload_root``), for step labels.
        self._label_root = self._upload_root
        # The agent session is paused on a tool-approval prompt (``suspended``);
        # the decision, or failing that the next output, puts it back to
        # ``processing``. Only ever set while agent sessions are live.
        self._suspended = False
        self._resume_tasks: set[asyncio.Task[None]] = set()

    async def on_turn_start(self) -> None:
        # Native sets the working thread-status before streaming and, only where
        # Slack does not show that status, acks the message with the "queued"
        # reaction. Idempotent: the dispatcher fires this early (before session
        # acquisition) so the status or ack reaches the user immediately; the
        # TurnDriver's later call then no-ops.
        if self._started:
            return
        self._started = True
        self._t0 = self._now()
        # Best-effort: MUST NOT raise. Decoration only.
        native_status = False
        try:
            native_status = bool(
                await self.slack.set_thread_status(
                    self.channel, self.thread_ts or "", _STATUS_WORKING
                )
            )
        except Exception:
            logger.warning("Slack set_thread_status failed — skipping status", exc_info=True)
        if self._reactions_enabled:
            # The same controller native uses, so both paths wear one reaction.
            self._controller = StatusReactionController(
                self.slack, self.channel, self._react_ts, enabled=True
            )
            self._controller.start(native_status=native_status)

    async def _ensure_stream(self) -> str | None:
        if self._stream_ts is None:
            # The answer's message opens here, so the Thinking reply goes first.
            await self._reserve_thinking(opening_answer=True)
            noted = messages_noted()  # before the request: one landing meanwhile is below it
            ts = await self._start_stream_if_threaded()
            if ts:
                self._stream_ts = ts
                self._stream_started_at = stream_clock()
                self._stream_messages_noted = noted
                self._use_slack_stream = True
            else:
                # No streaming surface — fall back to chat.update on a posted
                # placeholder message (native ``_ensure_stream_started``).
                # The placeholder post is best-effort too: on failure leave
                # ``_stream_ts`` None — there is no placeholder to edit, and
                # ``on_done`` posts the final answer directly with a fresh
                # ``post_markdown`` (mirrors the native semantics; do NOT
                # substitute a truthy sentinel).
                self._use_slack_stream = False
                try:
                    self._stream_ts = await post_markdown(
                        self.slack, self.channel, _THINKING, self.thread_ts
                    )
                except Exception:
                    logger.warning("Failed to post chat.update placeholder", exc_info=True)
                    self._stream_ts = None
        return self._stream_ts

    async def _start_stream_if_threaded(self, *, initial_text: str | None = None) -> str | None:
        """Start a Slack stream, unless this reply has no thread to stream into.

        ``chat.startStream`` streams into a thread. A flat reply (``thread_ts``
        None, as a single-session DM posts at channel root) has none, so calling
        it would fail and log a warning on every turn for no gain. Returning None
        routes the caller to the chat.update fallback, which still renders the
        answer progressively.

        Best-effort: MUST NOT raise. The real client swallows and returns None,
        but a raising client/transport would escape into the transport catch-all
        and post a terminal error on a live turn. A raise is the same event as a
        None return — streaming unavailable — so map it onto the fallback.
        """
        if not self.thread_ts:
            return None
        try:
            return await self.slack.start_stream(
                self.channel,
                self.thread_ts,
                initial_text=initial_text,
                user_id=self._user_id or None,
            )
        except Exception:
            logger.warning("Slack start_stream failed — demoting to chat.update", exc_info=True)
            return None

    async def _rotate_stream(self) -> str | None:
        """Stop the dead stream and start a fresh one (native ``_rotate_stream``).

        Best-effort: MUST NOT raise. A failed rotation is the existing,
        handled outcome (``new_ts`` None → demote), so map a raise onto it
        rather than letting it reach the transport catch-all.
        """
        if self._stream_ts:
            try:
                await self.slack.stop_stream(self.channel, self._stream_ts)
            except Exception:
                logger.warning(
                    "Slack stop_stream failed during rotation — abandoning old stream",
                    exc_info=True,
                )
        noted = messages_noted()  # before the request, as in ``_ensure_stream``
        new_ts = await self._start_stream_if_threaded(initial_text=_STREAM_CONTINUED)
        if new_ts:
            self._stream_ts = new_ts
            self._stream_started_at = stream_clock()
            self._stream_messages_noted = noted
        else:
            self._stream_started_at = 0.0
            self._stream_messages_noted = None
            self._use_slack_stream = False
        return new_ts

    async def _append_stream(self, text: str) -> bool:
        """Append to the stream, rotating once on failure (native ``_append_stream``)."""
        if not text or not self._stream_ts:
            return True
        # The last sink an appended string passes, so the floor lands here too:
        # appended text on this path is FINAL (chat.stopStream does not replace
        # it), which makes an unscanned append unrecoverable.
        text = _display_safe(text)
        self._text_since_step = True
        await self._renew_stream_if_due()
        # Best-effort: MUST NOT raise. A raising append is the same event as a
        # refused append — the text is not on the stream — and the refusal
        # path below (rotate, then retry once) already handles it. Letting it
        # raise would reach the transport catch-all and fake a terminal error
        # on a live turn.
        try:
            ok = await self.slack.append_stream(self.channel, self._stream_ts, text)
        except Exception:
            logger.warning("Slack append_stream failed — attempting rotation", exc_info=True)
            ok = False
        if not ok and self._use_slack_stream:
            if await self._rotate_stream():
                assert self._stream_ts is not None
                try:
                    ok = await self.slack.append_stream(self.channel, self._stream_ts, text)
                except Exception:
                    logger.warning("Slack append_stream failed after rotation", exc_info=True)
                    ok = False
        # A delta that failed both the append and the post-rotation retry is on no
        # message. Record the debt rather than dropping it silently, so finalize can
        # tell the reader. The early returns above are not deliveries and never
        # reach here, so withheld text does not count as lost.
        if ok:
            # Delivery ledger. This is the ONE sink every streamed assistant string
            # passes through, and it reports whether Slack accepted the append — so
            # recording here, and only on success, is what makes ``delivered_text``
            # mean "shown" rather than "produced". Appends on this path are
            # cumulative and final, so the ledger needs no reconciliation when
            # ``_accumulated`` is reset at a ``wait`` boundary.
            self._delivered += text
        else:
            self._stream_debt = True
        return ok

    async def _shown(self, raw: str) -> str:
        """Model text as a reader may see it outside the sealed reply.

        Options markup, inline thinking, control tags and local image paths
        removed, then redacted -- in that order, because removing a path rejoins
        the text around it and the join can spell a credential neither half
        did. Used for a step's narration and for the reply a dying turn was
        holding; the sealed reply in ``on_done`` takes the same steps there.
        """
        text, _ = extract_options(raw)
        text, _ = strip_thinking_tags(text, strip_whitespace=False)
        text = strip_control_comments(text)
        # Off-loop: pure CPU over model-authored text on the gateway's one loop.
        text = await asyncio.to_thread(hide_local_refs, text)
        return _display_safe(text)

    # -- outbound local-image uploads ---------------------------------------
    def authorize_upload_root(self, root: str, scratch_root: str = "") -> None:
        """Authorize the provider's resolved cwd; an invalid root disables uploads.

        *scratch_root* is the session's own ``$KIROCREW_SCRATCH`` directory. It
        is admitted only beside a valid cwd, and extraction re-checks that it is
        one allocation under the managed scratch root
        (``outbound_files.session_scratch_root``) before it counts.
        """
        self._upload_root = root if os.path.isabs(root) else ""
        # Step labels show paths under the session's cwd relative to it.
        self._label_root = self._upload_root
        self._scratch_root = (
            scratch_root if self._upload_root and os.path.isabs(scratch_root) else ""
        )

    def _uploads_enabled(self) -> bool:
        """Require the transport capability, an unrestricted session, and a root."""
        return (
            bool(self.capabilities.files_outbound)
            and self._uploads_allowed
            and bool(self._upload_root)
        )

    async def _extract_uploads(
        self, text: str, spent: Sequence[OutboundFile] = ()
    ) -> tuple[str, list[OutboundFile], str]:
        """Pull local images out of the sealed reply; returns (body, files, notes).

        Thin wrapper over the shared Slack admission seal
        (:func:`kiro_crew.slack.files.extract_outbound_with_audit`) so the chat
        renderer and every other Slack posting site (the cron delivery leg) share
        one implementation of extraction, the SEL audit of file egress, and the
        refusal notes. ``notes`` is the refusal text, already folded into
        ``body``, and returned separately because the streaming path cannot
        re-render ``body``: Slack's ``chat.stopStream`` does not replace what was
        appended, so the notes have to be appended there instead.
        """
        return await extract_outbound_with_audit(
            text,
            within_root=self._upload_root,
            scratch_root=self._scratch_root,
            audit_caller=self._audit_caller(),
            # One message's budget, across every pass over this reply's text.
            limits=remaining_upload_limits(spent),
        )

    def _rejection_notes(self, rejections: list[Rejection]) -> str:
        """Refusal lines for the thread (shared implementation)."""
        return rejection_notes(rejections)

    async def _upload_files(self, files: list[OutboundFile]) -> None:
        """Upload the extracted files, reporting any Slack would not take.

        Delegates to the shared
        :func:`kiro_crew.slack.files.upload_outbound_files_reporting`, which
        posts a redacted note into the thread for every upload Slack refuses.
        """
        await upload_outbound_files_reporting(self.slack, self.channel, self.thread_ts or "", files)

    def _audit_caller(self) -> str:
        """Identity for the SEL audit line: the session, else the conversation."""
        session_key = self.decider.session_key if self.decider else ""
        return session_key or self.channel or "slack"

    # -- length splitting ---------------------------------------------------
    def _limit(self) -> int:
        """Split budget: the declared cap less headroom for fence scaffolding.

        Capped at what the send path actually accepts. A declaration above
        :data:`SLACK_MSG_LIMIT` cannot buy longer messages, because ``_render_fallback``
        truncates there regardless. It would only move every cut past the point
        where the fence-safe boundary is still honoured.
        """
        cap = min(self.capabilities.max_message_chars or SLACK_MSG_LIMIT, SLACK_MSG_LIMIT)
        return max(500, cap - _SPLIT_HEADROOM)

    async def _split_for_slack(self, text: str, *, reserve: int = 0) -> list[str]:
        """Fence-safe chunks Slack will accept whole.

        The shared splitter budgets each chunk against :meth:`_limit`, except for
        a logical line placed whole, which carries its fence scaffolding on top.
        :func:`chunk_text` bounds that residue at Slack's own message limit,
        because the alternative there is ``_render_fallback``'s tail truncation, which
        drops the synthetic closer with the content and leaves an unterminated
        code block. Blind slicing costs a boundary Markdown may render badly and
        keeps every authored character.

        That slice lands AFTER the splitter graded its own boundaries, and each
        piece is posted as its own message, so each chunk's own slices are graded
        once more: a credential the scaffolding pushed across a slice would
        otherwise be whole on screen. A chunk that repairs is the repair's subject,
        because the concatenation of the slices is not the reply -- the seam
        whitespace is trimmed out of it -- while the chunk is text this function
        holds. The repair is safe to bound again, which is why one grade per chunk
        is enough.
        """
        limit = self._limit()
        if len(text) + reserve <= limit:
            return [text]

        def _bounded() -> list[str]:
            chunks = split_markdown_safe(text, limit, reserve=reserve, redactor=_redact_all)
            cap = SLACK_MSG_LIMIT - reserve

            def capped(chunk: str) -> list[str]:
                return chunk_text(chunk, cap) or [chunk]

            out: list[str] = []
            for chunk in chunks:
                pieces = capped(chunk)
                repaired = repaired_for_delivery(chunk, pieces, _redact_all, capped)
                if repaired is not None:
                    pieces = capped(repaired)
                out.extend(pieces)
            return out

        return await asyncio.to_thread(_bounded) or [text]

    async def _render_fallback(self, text: str) -> None:
        """Final no-stream render: the whole answer, not a truncated prefix.

        ``_safe_update`` truncates at Slack's message limit, so an over-limit
        answer would lose its tail with only a notice where the native handler
        splits. Consumes the splitter's contract by sealing chunk 0 into the live
        message and posting the rest as thread replies, in order.

        Chunk 0 is the answer-carrying delivery on this path. A refused edit
        posts it as its own message (``seal_placeholder``); any other failure
        raises, leaving ``on_done`` with the turn un-finalized so the dispatcher
        records a failure and runs its rescue. The overflow continuations are
        best-effort — a dropped tail is a truncated answer, not a missing one.
        """
        chunks = await self._split_for_slack(text)
        if self._stream_ts is not None:
            first = chunks[0]
            first, _ = redact_exfiltration_urls(first)
            if len(first) > SLACK_MSG_LIMIT:
                first = first[:SLACK_MSG_LIMIT] + TRUNCATION_NOTICE
            # A tool-only / reasoning-only turn reaches here with empty text, which
            # Slack refuses as ``no_text``: send the native path's ``_No response._``
            # so an empty answer finalizes cleanly instead of failing the turn.
            await seal_placeholder(
                self.slack, self.channel, self._stream_ts, first or _NO_RESPONSE, self.thread_ts
            )
            self._delivered += chunks[0]
        for part in chunks[1:]:
            try:
                await post_markdown(self.slack, self.channel, part, self.thread_ts)
            except Exception:
                logger.debug("slack: posting a continuation chunk failed", exc_info=True)
                continue
            # Recorded like every other confirmed send: the ledger IS the subject
            # the redaction notice counts, so a continuation left out of it makes an
            # over-limit answer announce fewer placeholders than it shipped.
            self._delivered += part

    async def _append_task(self, task_id: str, title: str, status: str, details: str = "") -> bool:
        """Append a task card. Never rotates on a refusal (native ``_append_task``).

        The card is progress decoration and ``_tool_elapsed_updater`` re-sends it
        every 30s for as long as a tool runs, so on a long tool phase it is the
        only caller touching the stream — and rotating on its failure would cost
        the reader the message they are watching and split the answer in two.
        ``_append_stream`` still rotates for real text. An old stream is still
        renewed first (``_renew_stream_if_due``), before Slack ends it.

        Best-effort: MUST NOT raise. Guarded at this single definition,
        covering all call sites (the native handler guards its twin the same
        way): the unguarded ``on_tool_call`` call site runs before any text
        streams, and a propagated Slack error there reaches the transport
        catch-all in ``transport_dispatch``, which posts a terminal "🔧
        Something went wrong (transport path)" reply on a turn that is still
        live.
        """
        # Renewed before this card's state is recorded: the renewal redraws the
        # running step as it last stood, and a renewed step's details start clean.
        # Only a running step moves below a newer message; a closing card stays put.
        await self._renew_stream_if_due(step=status == "in_progress")
        if not self._stream_ts:
            return False
        # Model-authored (a purpose, a narration), so it meets the same display
        # floor as every other egress here.
        title = _display_safe(title)
        details = _display_safe(details) if details else ""
        self._task_state[task_id] = (title, status)
        if details:
            # Slack adds details sent for a step to what it already shows, so
            # a second piece starts on its own line.
            if task_id in self._task_with_details:
                details = "\n" + details
            self._task_with_details.add(task_id)
        try:
            return await self.slack.append_task(
                self.channel, self._stream_ts, task_id, title, status, details=details
            )
        except Exception:
            logger.warning("Slack append_task failed — skipping progress card", exc_info=True)
            return False

    def _outcome(self, task_id: str, outcome: str) -> str:
        """A failed step's outcome detail, held back while its narration is.

        A step waiting for the end of its narration gets its details written
        once, narration first; an outcome sent now would land above it. So it
        rides along with the narration (``on_text_continuation``), or goes out
        on its own where the wait ends without one (``_flush_outcomes``).
        """
        pending = self._narration_pending
        if pending is not None and pending[0] == task_id != self._narration_previewed:
            self._deferred_outcomes[task_id] = outcome
            return ""
        return outcome

    async def _flush_outcomes(self) -> None:
        """Send outcomes held for steps whose narration will not come."""
        deferred, self._deferred_outcomes = self._deferred_outcomes, {}
        for task_id, outcome in deferred.items():
            title, status = self._task_state.get(task_id, ("", "complete"))
            await self._append_task(task_id, title, status, details=outcome)

    async def on_tool_result(self, tool_call_id: str, tool_status: str) -> None:
        """Record a tool call's terminal outcome for its card.

        The card for the ACTIVE call is finalized later (at the next
        ``on_tool_call``, a ``wait`` boundary, or ``on_done``), where the
        elapsed time is known — so the outcome is remembered for that finalize.
        A result that arrives for a card ALREADY CLOSED (parallel / out-of-order
        tool use, where the next call opened before this call's result landed)
        is applied immediately: re-emitting that card's ``task_id`` with the
        outcome in its details updates it in place, so a late failure is not
        lost. A terminal status other than "completed" is a call that did not
        succeed.
        """
        if not tool_call_id:
            return
        self._tool_outcomes[tool_call_id] = tool_status
        # Active card: leave it for the deferred finalize, which reads the
        # outcome and adds elapsed time. An already-closed card: update it now.
        if tool_call_id == self._active_tool_call_id or tool_call_id not in self._closed_task_ids:
            return
        if tool_status and tool_status != "completed":
            task_id, title = self._closed_task_ids[tool_call_id]
            self._tool_outcomes.pop(tool_call_id, None)
            await self._append_task(
                task_id, title, "complete", details=self._outcome(task_id, tool_status)
            )

    async def _finalize_active_task(self) -> None:
        """Close the open task card against its recorded outcome, if any.

        Replaces the three bare ``_append_task(..., "complete")`` calls that
        marked EVERY tool card complete regardless of what the call did. A call
        whose ``on_tool_result`` recorded a non-"completed" terminal status gets
        a detail naming the EXACT outcome (``failed`` / ``cancelled`` /
        ``canceled`` / ``refused``), so a declined or cancelled call is never
        relabelled as a failure; everything else (a success, or a call whose
        transport sent no result event) gets no outcome detail. The card's
        ``task_id`` and final title are remembered under its ``tool_call_id`` so
        a result that lands AFTER this close (out-of-order parallel use) can
        re-emit the card. Idempotent: clears ``_active_task_id`` so a second
        call is a no-op.
        """
        if not self._active_task_id:
            return
        elapsed = self._tool_elapsed_str()
        title = f"{self._active_task_title}  {elapsed}" if elapsed else self._active_task_title
        outcome = self._tool_outcomes.pop(self._active_tool_call_id, "") or ""
        succeeded = not outcome or outcome == "completed"
        # NEVER ``error``: with ``task_display_mode: "plan"`` Slack titles the
        # whole plan "Something went wrong" (red) when any one task is
        # ``error``, on a turn that is still running fine. The detail carries
        # the exact outcome string, so refused/cancelled read as themselves.
        details = "" if succeeded else self._outcome(self._active_task_id, outcome)
        await self._append_task(self._active_task_id, title, "complete", details=details)
        if self._active_tool_call_id:
            self._closed_task_ids[self._active_tool_call_id] = (self._active_task_id, title)
        self._active_task_id = ""
        self._active_tool_call_id = ""

    def _tool_elapsed_str(self) -> str:
        """Formatted elapsed time for the active tool, or '' (native helper)."""
        if not self._tool_start_time:
            return ""
        elapsed = self._now() - self._tool_start_time
        if elapsed < 1:
            return ""
        mins, secs = divmod(elapsed, 60)
        if mins:
            return f"⏱ {int(mins)}m {secs:.1f}s"
        return f"⏱ {secs:.1f}s"

    async def _tool_elapsed_updater(self) -> None:
        """Every 30s, refresh the active task card's title with elapsed time."""
        while True:
            await asyncio.sleep(30)
            if self._active_task_id and self._tool_start_time and self._use_slack_stream:
                elapsed = self._now() - self._tool_start_time
                mins, secs = divmod(int(elapsed), 60)
                time_str = f"{mins}m {secs}s" if mins else f"{secs}s"
                # Elapsed goes in the TITLE (Slack replaces title on same
                # task_id), never details (which Slack appends).
                await self._append_task(
                    self._active_task_id, f"{self._active_task_title}  ⏱ {time_str}", "in_progress"
                )

    def _start_tool_timer(self) -> None:
        self._cancel_tool_timer()
        self._tool_start_time = self._now()
        self._tool_timer_task = asyncio.ensure_future(self._tool_elapsed_updater())

    def _cancel_tool_timer(self) -> None:
        if self._tool_timer_task and not self._tool_timer_task.done():
            self._tool_timer_task.cancel()
        self._tool_timer_task = None

    async def close(self) -> None:
        """Idempotent teardown for the transport dispatcher's ``finally``.

        Cancels the 30s ``_tool_elapsed_updater`` timer and finalizes the
        reaction controller. Without this, a ``TurnDriver.run()`` exception
        (which skips ``on_done``) would leave the timer task alive, issuing
        ``append_task`` calls every 30s against a dead stream until the event
        loop shuts down. Safe to call after ``on_done`` (no-op) and multiple
        times: the ``_finalized`` guard prevents flipping a already-successful
        turn's reaction to the error state.
        """
        self._cancel_tool_timer()
        await self._cancel_renewal()
        await self._cancel_resumes()
        if not self._finalized and self._controller is not None:
            try:
                self._controller.finalize(error=True)
            except Exception:
                pass  # non-critical teardown; never raise from close()
        # A turn that reaches close() without the status being cleared — a
        # cancellation (!stop, a warm-pool reclaim, shutdown) that skipped
        # on_done entirely, OR one that landed inside on_done AFTER _finalized
        # was set but BEFORE the status clear (the file-upload await) — still
        # has the "is working" thread status on_turn_start set. Clear it here so
        # the Slack thread does not keep showing a working indicator for a turn
        # that already ended. Guarded on _started (status was actually set) and
        # not _status_cleared (on_done has not already cleared it) — NOT on
        # _finalized, which on_done sets before its own clear. Best-effort and
        # MUST NOT raise: close() is the dispatcher's finally and a failing
        # status clear must never mask the cancellation.
        if self._started and not self._status_cleared:
            try:
                await self.slack.set_thread_status(self.channel, self.thread_ts or "", "")
                self._status_cleared = True
            except Exception:
                logger.warning(
                    "Slack set_thread_status failed at teardown — skipping status clear",
                    exc_info=True,
                )
        # A turn that died before on_done must not leave "Thinking…" up. Last,
        # so a slow Slack does not hold back the reaction and the status clear.
        try:
            await self._settle_thinking(post_new=False)
        except Exception:
            logger.warning("Slack: settling the thinking reply at teardown failed", exc_info=True)
        self._finalized = True

    async def release_held_text(self) -> None:
        """Send the text the turn was holding when it dies before ``on_done``.

        The reply is held until the end of the turn (``on_text_chunk``), and a
        turn that DIES mid-stream never reaches it. Its last text is then the
        nearest thing to a reply it has, and it was on screen as it streamed
        before replies were held, so it goes out here rather than vanishing.
        That matters beyond the screen: the dispatcher's partial-progress rescue
        persists ``delivered_text``, so call this BEFORE reading that ledger.
        Narration already folded into a step stays there.

        Best-effort and idempotent, like ``close()``: it runs on an exception
        path, so it must not replace the real error with a bookkeeping one. On
        the no-stream fallback it only edits the placeholder and never posts a
        second copy of an answer ``on_done``'s post may have delivered; that edit
        cannot be confirmed, so the ledger stays silent about it.
        """
        if self._delivered or self._finalized:
            return  # ``on_done`` already delivered (some of) the reply
        raw = self._accumulated if self._accumulated.strip() else self._last_segment
        self._accumulated = self._last_segment = ""
        if not raw.strip():
            return
        try:
            if self._stream_ts is None and self.thread_ts:
                await self._ensure_stream()
            shown = await self._shown(raw.lstrip("\n"))
            if self._use_slack_stream and self._stream_ts:
                for piece in _append_pieces(shown):
                    await self._append_stream(piece)
            elif self._stream_ts and shown.strip():
                first = (await self._split_for_slack(shown))[0]
                await self.slack.update_message(
                    self.channel, self._stream_ts, first, markdown_blocks(first)
                )
        except Exception:
            logger.warning("Slack: releasing the held reply failed", exc_info=True)

    @property
    def delivered_text(self) -> str:
        """Assistant text Slack has actually SHOWN for this turn.

        The dispatcher's partial-progress rescue persists this when a turn dies
        mid-flight, so that a retry resumes from what was already established
        instead of re-deriving it. It is a delivery ledger, not a copy of the
        model's output, and the distinction is the whole point: ``_accumulated``
        grows the moment a chunk arrives, but the reply only reaches Slack at the
        end of the turn (or in ``release_held_text``), so persisting that would
        record text nobody saw as established fact.

        Only a send Slack accepted advances it. Two consequences worth knowing
        before relying on it:

        * On the no-stream fallback (``_use_slack_stream`` False) a dying turn
          leaves this empty, because that sink cannot confirm delivery. The
          rescue then does nothing, which is correct.
        * It holds the text as SHOWN: thinking tags, ``[OPTIONS:…]`` markup,
          control tags, local image paths and steer notes removed, redacted. Narration folded
          into a step is not on it: it was never reply text.

        Slack is the only renderer this exists on because Slack is the only
        renderer that can say afterwards WHICH bytes the user retained. Others on
        the shared ``messaging/dispatch.drive_turn`` path do emit mid-turn —
        ``telegram`` live-edits per chunk, ``wecom`` pushes stream frames,
        ``webex`` rides the buffer tail on a status frame — but each of those
        frames is throttled, replaced wholesale, or truncated, so none yields a
        per-append record of acknowledged output to rescue from.
        """
        return without_steer_notes(self._delivered)

    @property
    def turn_finalized(self) -> bool:
        """Whether this turn already reached a normal end.

        ``on_done`` sets it, so it answers exactly one question for the
        dispatcher's partial-progress rescue: did the reply COMPLETE before the
        exception? A failure raised after a finished stream — a footer post that
        4xxs, say — still unwinds through the same ``except``, and marking that
        already-complete reply as cut off would tell the next turn to resume
        work that had in fact finished.

        Read it in the ``except`` branch only. ``close()`` also sets it during
        the dispatcher's ``finally``, which runs AFTER that branch, so by the
        time teardown flips it the rescue has already made its decision.
        """
        return self._finalized

    async def on_text_chunk(self, text: str) -> None:
        # Text is NOT streamed as it arrives. Until the next event nothing says
        # whether it is the reply or narration before a tool call ("Let me find
        # the repo and check the backlog."), and an append to Slack's stream is
        # final, so streaming it would put narration in the reply for good --
        # where the dashboard folds it into the turn's steps. It is held here:
        # a tool call folds it into that call's step (``on_tool_call``), and the
        # end of the turn sends what is left as the reply (``on_done``). The
        # thread status and the plan's steps are the progress signal meanwhile.
        # Post the reasoning so far as the Thinking reply, above the answer
        # (no-op when show_thinking is off, nothing accumulated, or already up).
        await self._reserve_thinking(opening_answer=False)
        await self._resume_from_suspended()
        if text.strip() != UNFINISHED_TURN_NOTICE:
            # The driver's cut-off notice is not part of the turn it records.
            self._turn_raw += text
        if not self.thread_ts:
            # A flat reply has no thread status, so its placeholder message is
            # what shows the turn is running.
            await self._ensure_stream()
        if self._status_on_tool and text.strip():
            # The thread status still names the last tool; the model is writing
            # again. Best-effort: MUST NOT raise. Decoration only.
            self._status_on_tool = False
            try:
                await self.slack.set_thread_status(
                    self.channel, self.thread_ts or "", _STATUS_WORKING
                )
            except Exception:
                logger.warning("Slack set_thread_status failed — skipping status", exc_info=True)
        if not self._accumulated:
            # The paragraph break the driver puts after a tool call separates
            # two steps' text; it does not open the reply. Nor does the one
            # space of a sentence the model carried on across the call.
            text = text.lstrip("\n")
            if text.startswith(" ") and not text.startswith("  "):
                text = text[1:]
            if not text:
                return
        # Accumulate the FULL raw text (incl. any [OPTIONS:...]); the reader's view derives from it.
        self._add_reply_text(text)

    async def on_text_continuation(self, text: str) -> None:
        """The held end of the text before the last tool call: finish its step.

        The driver's redactor held the last run of that text ("overlay.") until
        it saw what followed, so it arrives only now, after the step was drawn.
        It belongs to the narration, never to the reply, and the step's details
        are written now, whole -- once, because Slack adds details sent for the
        same step to what it already shows.
        """
        self._turn_raw += text
        if self._held_end_to_reply:
            self._held_end_to_reply = False
            self._accumulated += text
            return
        pending_on = self._narration_pending[2] if self._narration_pending else None
        if not self._use_slack_stream and (
            self._narration_pending is None or pending_on == self._stream_ts
        ):
            # The fallback keeps narration in the reply (``_close_segment``), and
            # its held end too. Narration a stream closed before the turn fell
            # back (a ``wait``) is in ``_last_segment``; its end joins it below.
            self._narration_pending = None
            self._accumulated += text
            return
        if self._narration_pending is not None and _reply_construct_open(self._last_segment + text):
            # The held end opens a construct the cut could not see (``[`` then
            # ``OPTIONS:``): that text was the reply's, so it goes back there whole.
            if self._narration_raw.endswith(self._last_segment):
                self._narration_raw = self._narration_raw[: -len(self._last_segment)]
            self._accumulated = self._last_segment + text + self._accumulated
            self._last_segment, self._narration_pending = "", None
            return
        self._last_segment += text
        self._narration_raw += text
        pending, self._narration_pending = self._narration_pending, None
        if pending is not None and pending[0] != self._narration_previewed:
            await self._finish_pending_step(pending, self._last_segment)

    async def _finish_pending_step(self, pending: tuple[str, str, str | None], text: str) -> None:
        """Write the details of the step *pending* names: *text*, then its outcome."""
        task_id, tool_name, stream_ts = pending
        # A step drawn on a stream that has since rotated or ended cannot be
        # updated: the same id on the new stream would draw a second step.
        if not stream_ts or stream_ts != self._stream_ts:
            self._deferred_outcomes.pop(task_id, None)
            return
        title, status = self._task_state.get(task_id, (self._active_task_title, "in_progress"))
        details = await self._step_details(text, tool_name)
        outcome = self._deferred_outcomes.pop(task_id, "")
        details = "\n".join(part for part in (details, outcome) if part)
        await self._append_task(task_id, title, status, details=details)

    def _close_segment(self) -> str | None:
        """End the text since the last step; return it, raw, as the next step's narration.

        ``None`` when an earlier step is still waiting for the end of its own
        narration: no text came since that step (its held run would have come
        first), so the call opening now has none of its own. The closed text is
        also kept as the turn's last text, because a turn that ends on a tool
        call answers with it (``on_done``).
        """
        if not self._use_slack_stream:
            # No plan block to hold narration (the chat.update fallback: a
            # top-level DM, or a stream Slack refused): a step has no details
            # to fold it into, so the text stays in the reply rather than
            # vanishing. The step gets none of its own; an earlier step still
            # waiting for the end of its narration keeps it (``None``).
            return None if self._narration_pending is not None else ""
        self._held_end_to_reply = False
        if self._narration_pending is None and _reply_construct_open(self._accumulated):
            # A tool call inside an open construct (``_reply_construct_open``):
            # the text stays whole in the reply, and its held end joins it. The
            # step gets no narration; the next cut, or the turn's end, takes it.
            self._held_end_to_reply = self.tool_text_held
            return None
        segment = self._accumulated
        self._accumulated = ""
        self._narration_raw += segment
        if self._narration_pending is not None:
            return None
        if segment.strip() or self.tool_text_held:
            self._last_segment = segment
        return segment

    async def _step_details(self, narration: str, tool_name: str) -> str:
        """A step's details: its narration as the reader sees text, then the tool."""
        shown = (await self._shown(narration)).strip() if narration.strip() else ""
        if len(shown) > _NARRATION_MAX_CHARS:
            # Re-floored: a cut can change how what is left reads.
            shown = _display_safe(shown[: _NARRATION_MAX_CHARS - 1].rstrip() + "…")
        if shown:
            # Shown to the reader, so it counts toward the turn's redaction notice.
            cred_count, url_count = count_redaction_tags(shown)
            self._redacted_creds += cred_count
            self._redacted_urls += url_count
        return "\n".join(part for part in (shown, tool_name) if part)

    async def on_thinking(self, text: str) -> None:
        # Thinking is surfaced via the thread status indicator, not the stream.
        # Best-effort: MUST NOT raise. Decoration only.
        try:
            await self.slack.set_thread_status(self.channel, self.thread_ts or "", "is_typing")
        except Exception:
            logger.warning("Slack set_thread_status failed — skipping status", exc_info=True)
        # When enabled, accumulate the reasoning so it can be posted as a Thinking
        # thread reply above the answer (honors slack.show_thinking, matching
        # native). When disabled, reasoning is never accumulated or surfaced.
        if self._show_thinking:
            self._thinking_accumulated += text or ""

    def _thinking_text(self) -> str:
        """The reasoning as the Thinking reply shows it (``ThinkingReply`` sends it)."""
        reasoning = self._thinking_accumulated.strip()
        return _display_safe(reasoning) if reasoning else ""

    async def on_tool_call(
        self, tool_call_id: str, title: str, tool_kind: str = "", tool_purpose: str = ""
    ) -> None:
        # Mirror native EVENT_TOOL_CALL: status update, fold the text since the
        # last step into this one, complete the previous task (with elapsed),
        # start a new in-progress task + its 30s elapsed timer.
        await self._ensure_stream()
        tool_name = title.removeprefix("Running: ")
        label = self._step_label(title, self.current_tool_raw_title)
        purpose = slack_step_label(tool_purpose, self._label_root) if tool_purpose else ""
        # Best-effort: MUST NOT raise. Decoration only — a raise
        # escapes to the transport catch-all and fakes a terminal error on a
        # live turn.
        self._status_on_tool = True
        try:
            await self.slack.set_thread_status(
                self.channel, self.thread_ts or "", _display_safe(f"is using {label}")
            )
        except Exception:
            logger.warning("Slack set_thread_status failed — skipping tool status", exc_info=True)
        # The text since the last step was narration ("Let me check the
        # backlog."), not the reply: it folds into this call's step below.
        narration = self._close_segment()
        if self._active_task_id:
            self._cancel_tool_timer()
            await self._finalize_active_task()
        self._text_since_step = False
        self._task_counter += 1
        self._active_task_id = f"tool_{self._task_counter}"
        self._active_tool_call_id = tool_call_id or ""
        self._active_task_title = purpose or label
        self._active_task_purpose = purpose
        if narration is not None and self.tool_text_held:
            # Its last run is still held by the driver's redactor and arrives
            # with the first text after this call (``on_text_continuation``).
            # The step's details are written once, whole, when it does, so no
            # half sentence is ever shown.
            self._narration_pending = (self._active_task_id, label, self._stream_ts)
            await self._append_task(self._active_task_id, self._active_task_title, "in_progress")
        else:
            await self._append_task(
                self._active_task_id,
                self._active_task_title,
                "in_progress",
                details=await self._step_details(narration or "", label),
            )
        self._start_tool_timer()
        # The `wait` tool blocks MCP for up to 30min — finalize the streaming
        # message now so Slack doesn't show an error; the next text chunk opens
        # a fresh stream when wait returns. Keyed on the tool's programmatic
        # identity (Renderer.current_tool_name, from the transport's
        # `_meta.kiro.toolName`): `title` is display copy — the derived
        # `Wait` / `Wait: <reason>` — and must not drive behaviour. The title
        # equality is the fallback for a transport that sent no identity.
        is_wait = (
            is_wait_identity(self.current_tool_name)
            if self.current_tool_name
            else tool_name == "wait"
        )
        if is_wait and self._use_slack_stream and self._stream_ts:
            if self._active_task_id:
                self._cancel_tool_timer()
                await self._finalize_active_task()
            # This message's steps end here. A step still waiting for the end
            # of its narration cannot be finished on a stopped stream, so it
            # keeps the details it has (none) rather than a half sentence. The
            # wait stays pending without a step, so the held run still ends
            # that narration, not the next call's.
            if self._narration_pending is not None:
                self._narration_pending = ("", "", None)
            await self._flush_outcomes()
            # Last chance to tell the reader: the seal below drops ``_stream_ts``,
            # so a turn that ends with no post-wait text opens no further stream
            # and reaches no other disclosure point. Settling here also puts the
            # notice on the message the gap is in.
            await self._settle_stream_debt(self._stream_ts)
            # Best-effort: MUST NOT raise. The stream is being abandoned
            # either way (``_stream_ts`` is cleared just below and the reply
            # opens a fresh one), so a raising ``stop_stream`` changes
            # nothing except — unguarded — faking a terminal error on a live
            # turn via the transport catch-all.
            try:
                await self.slack.stop_stream(self.channel, self._stream_ts)
            except Exception:
                logger.warning(
                    "Slack stop_stream failed at wait finalize — abandoning stream",
                    exc_info=True,
                )
            self._stream_ts = None

    def _step_label(self, title: str, raw_title: str) -> str:
        """What the thread shows of a step: the derived title without env
        assignments, absolute paths or this host's name. A raw command is
        scrubbed whole and then cut to a line, so the cut lands on what the
        reader sees rather than on the paths taken out."""
        tool_name = title.removeprefix("Running: ")
        if raw_title:
            return format_raw_command(
                slack_step_label(raw_title, self._label_root)
            ) or slack_step_label(tool_name, self._label_root)
        return slack_step_label(tool_name, self._label_root)

    async def on_tool_title(self, tool_call_id: str, title: str, raw_title: str = "") -> None:
        # The open step's card takes its call's real title in place (same
        # task_id). A purpose the card is titled with stays, a closed card keeps
        # its title, and the step's details keep the title it opened with.
        if not self._active_task_id or tool_call_id != self._active_tool_call_id:
            return
        label = self._step_label(title, raw_title)
        if self._active_task_purpose or label == self._active_task_title:
            return
        self._active_task_title = label
        await self._append_task(self._active_task_id, label, "in_progress")

    async def on_prompt_choice(
        self,
        options: list[dict[str, Any]],
        request_id: str | int,
        tool_title: str = "",
        tool_purpose: str = "",
        tool_input: str = "",
    ) -> None:
        # The tool THIS request asks about. The options are the ANSWERS ("Allow",
        # "Reject"), so falling back to the first one's label puts a verb where the
        # card promises a tool name; it stays only as the last resort for a
        # permission event that carried no title at all.
        title = tool_title or (
            (options[0].get("label") or options[0].get("id", "tool")) if options else "tool"
        )
        pending = self._narration_pending
        if pending is not None and pending[0] != self._narration_previewed:
            # The approver decides before the held end of this narration comes
            # (with the next text): show it now, marked as cut. The step stays
            # pending, so the held end still completes this narration.
            self._narration_previewed = pending[0]
            shown = self._last_segment.rstrip()
            await self._finish_pending_step(pending, f"{shown}…" if shown.strip() else "")
        # The display-form scan every egress here takes, over what the card shows: the
        # driver's byte-level pass reads ``AKIA**...**`` as no key; Slack shows it whole.
        title, purpose, detail = (
            bounded_scan(text, _display_safe) for text in (title, tool_purpose, tool_input)
        )
        # Namespace the approval buttons by this turn's session so a click can
        # only resolve THIS session's pending tool (kiro-cli rids restart at 1
        # per session — a bare id would collide across concurrent threads).
        session_key = self.decider.session_key if self.decider else ""
        # Open the decision window BEFORE the blocks go out. The driver awaits the
        # decider only after this returns, and the post below suspends, so a click
        # landing in that gap would otherwise find no decider registered and be
        # reported as an approval that already expired. The same call mints the
        # nonce the buttons carry, so the window and the token that opens it are
        # armed together rather than one of them trailing the post.
        nonce = self.decider.reserve(request_id) if self.decider is not None else ""
        try:
            await self.slack.post_blocks(
                self.channel,
                build_approval_blocks(
                    title,
                    request_id,
                    session_key,
                    nonce,
                    purpose=purpose,
                    tool_input=detail,
                    mcp_identity=self.prompt_mcp_identity,
                ),
                "Tool approval requested",
                self.thread_ts,
            )
        except BaseException:
            # The prompt never reached the thread, so nothing can be clicked and
            # the driver unwinds with this raise rather than reaching the decider:
            # no wait will run the ``finally`` that normally closes this window.
            # Raised on, because swallowing it would leave the turn waiting out the
            # whole window on an invisible prompt.
            if self.decider is not None:
                self.decider.discard(request_id)
            raise

        await self._suspend_for_approval(request_id, self.decider)

    async def on_compaction(self, context_usage_pct: float) -> None:
        # Best-effort: MUST NOT raise. Decoration only.
        try:
            await self.slack.set_thread_status(
                self.channel, self.thread_ts or "", "compacting context…"
            )
        except Exception:
            logger.warning("Slack set_thread_status failed — skipping status", exc_info=True)

    async def on_done(self, stop_reason: str = "") -> None:
        # The Thinking reply gets the whole reasoning, in the messages above the
        # answer (or posted now, before the answer opens below). What it shows
        # counts toward this turn's redaction notice.
        shown_thinking = await self._settle_thinking()
        if shown_thinking:
            cred_count, url_count = count_redaction_tags(shown_thinking)
            self._redacted_creds += cred_count
            self._redacted_urls += url_count
        if self._controller is not None:
            self._controller.finalize(error=False)
        # ``_finalized`` is set AFTER the answer-carrying delivery below, not
        # here. It has one reader — the dispatcher's partial-progress rescue via
        # ``turn_finalized`` — and it means "the answer completed", not "on_done
        # is running". Setting it before the delivery would flag the turn
        # finalized while the one send that carries the answer can still fail, so
        # a raise from that send would reach the transport catch-all with the
        # rescue suppressed and the turn on track to be recorded a success. With
        # the flag past the delivery, the answer-carrying send simply propagates
        # on failure and no call site has to reset a flag.
        if self._active_task_id and self._stream_ts is not None:
            self._cancel_tool_timer()
            await self._finalize_active_task()
        self._cancel_tool_timer()
        self._narration_pending = None
        await self._flush_outcomes()
        if self._last_segment.strip() and self._accumulated.strip() in ("", UNFINISHED_TURN_NOTICE):
            # The turn ended on a tool call, so no text followed the last step
            # (or only the driver's cut-off notice did). Its last text is then
            # the reply, as the dashboard shows it, with the notice after it.
            notice = self._accumulated.strip()
            self._accumulated = self._last_segment.lstrip("\n") + (
                f"\n\n{notice}" if notice else ""
            )
            # It is the reply now, so its images go with the reply's below.
            if self._narration_raw.endswith(self._last_segment):
                self._narration_raw = self._narration_raw[: -len(self._last_segment)]
        if self._accumulated.strip() and self._stream_ts is None:
            # Nothing has opened the reply yet (a turn with no tool call, or the
            # first text after a ``wait``): open it now, on the surface the
            # reply streams to.
            await self._ensure_stream()
        clean_text, options = extract_options(self._accumulated)
        if not options and self._narration_raw:
            # Choices the model offered before a tool call: the step showed the
            # question, so the buttons go in this turn's footer.
            # The LAST marker, as the dashboard reads the same row.
            rest, found = extract_options(self._narration_raw)
            while found:
                options = found
                rest, found = extract_options(rest)
        # Inline ``<thinking>`` tags are never reply text, on any surface.
        clean_text, _ = strip_thinking_tags(clean_text, strip_whitespace=False)
        # Trailing control-tag lines (``<!-- keep-visible -->`` and siblings)
        # are protocol, never reply text.
        clean_text = strip_control_comments(clean_text)
        # THE semantic seal, and the only place local images are extracted: the
        # whole reply is in hand, in its original fence context, so each reference
        # is seen once and whole. A length cut never extracts, because that is how a cut
        # ends up bisecting `![alt](path)` and losing the attachment.
        files: list[OutboundFile] = []
        narration, self._narration_raw = self._narration_raw, ""
        if narration.strip() and self._uploads_enabled():
            # The images the steps' narration linked: its details showed the
            # text without them (``_shown``), so they go out here, before the
            # reply's own, and a refused one gets its note in the reply.
            narration, _ = extract_options(narration)
            narration, _ = strip_thinking_tags(narration, strip_whitespace=False)
            _, files, notes = await self._extract_uploads(narration)
            if notes:
                clean_text = f"{clean_text.rstrip()}\n\n{notes}" if clean_text.strip() else notes
        if clean_text and self._uploads_enabled():
            clean_text, reply_files, _ = await self._extract_uploads(clean_text, files)
            files = files + reply_files
        # Defensive final full-text redaction before posting — belt-and-braces
        # with the driver's StreamRedactor (mirrors native's final redact pass),
        # so nothing unredacted reaches the channel even if a chunk slipped
        # through the rolling buffer. It runs AFTER extraction because removing
        # markup rejoins the text around it, and the join can spell a credential
        # neither half did.
        if clean_text:
            clean_text = _display_safe(clean_text)
            # Outbound-reply decorator seam (Default: identity, OSS-identical) —
            # the transport-path twin of the native handle_message wiring, so the
            # DEFAULT non-review Slack path also refreshes a composed edition's auth
            # window / appends its expiry footer. Runs AFTER redaction; any text the
            # decorator INTRODUCES is re-scanned so a decorator cannot smuggle a URL
            # or credential past the redaction above. Fail-safe: a raising decorator
            # falls back to the undecorated text.
            from kiro_crew.platform import current_context, safe_context_call

            _pre_decorate = clean_text
            clean_text = safe_context_call(
                lambda: current_context().dashboard.decorate_reply(
                    _pre_decorate, channel=self.channel, user_id=self._user_id
                ),
                fallback=_pre_decorate,
                log_message="dashboard.decorate_reply failed; sending undecorated reply",
            )
            if clean_text != _pre_decorate:
                # Re-scan decorator-introduced text (the redaction above ran before
                # decoration). No module logger here — the redaction itself is the
                # security property; the native path logs counts, this path stays
                # silent to avoid adding a logger to the renderer.
                clean_text = _display_safe(clean_text)
        footer_inline = False  # the stream's seal carried the timing footer
        if self._stream_ts is not None:
            if self._use_slack_stream and clean_text:
                # The answer-carrying delivery. The reply was held whole until
                # now (``on_text_chunk``), so the stream gets the sealed text
                # itself: options and control tags gone, images extracted and
                # their refusal notes folded in, redacted and decorated -- the
                # same text every other surface below delivers.
                for piece in _append_pieces(clean_text):
                    await self._append_stream(piece)
            if self._use_slack_stream and clean_text and not self._delivered:
                # F1: the streaming branch treats the appends as the
                # answer-carrying delivery, and the seal below is best-effort. But
                # if there WAS an answer (`clean_text`) and NOTHING reached the
                # reader — every ``_append_stream`` failed its append and its
                # post-rotation retry while each rotation's ``start_stream`` kept
                # ``_use_slack_stream`` True, so the delivery ledger is still empty
                # — the best-effort seal would let ``on_done`` fall through to
                # ``_finalized = True`` and the dispatcher would book success for a
                # turn the reader never saw. Route the undelivered answer through
                # ``_render_fallback`` instead: its ``chat.update`` on the live ts,
                # or the post a refused edit makes, PROPAGATES when neither delivers,
                # so ``_finalized`` stays False and the dispatcher records a failure
                # and runs its rescue. On success it records into the delivery
                # ledger, so a transient all-appends-failure the final update
                # recovers is correctly booked delivered. Falls through to the
                # shared finalize tail (files / status / footer) below.
                await self._render_fallback(clean_text)
            elif self._use_slack_stream:
                # Delivery-debt settlement, after the appends above so a piece
                # that was itself refused counts, and before the seal because
                # an append past ``stop_stream`` would be refused.
                #
                # Reaching here with debt means a rotation succeeded, because a
                # refused append always attempts one and a failed rotation leaves
                # the ledger empty and takes the wholly-refused branch above. So
                # the answer spans the abandoned message and this one: restating
                # the whole text here would repeat what the reader already has
                # above. Saying so is what a reader can act on -- they can ask
                # again -- where a complete-looking answer with a hole in it gives
                # them nothing to notice.
                if self._stream_debt:
                    await self._settle_stream_debt(self._stream_ts)
                # stop_stream is a SEAL, not a delivery: the answer already
                # reached the reader append by append (each confirmed into the
                # delivery ledger), and chat.stopStream only closes the live
                # stream. A failed seal leaves the shown answer exactly where it
                # is, so it stays best-effort — failing the turn here would record
                # a failure for a turn the reader fully received. With no [OPTIONS]
                # the timing footer rides in the seal (see ``seal_stream``).
                turn_elapsed = (self._now() - self._t0) if self._t0 else 0.0
                footer_inline = await seal_stream(
                    self.slack,
                    self.channel,
                    self._stream_ts,
                    clean_text or None,
                    None if options else build_timing_footer(turn_elapsed, None, self._dm_root)[0],
                    self.thread_ts,
                )
            else:
                # No-stream fallback: _stream_ts is a regular message ts (the
                # _THINKING placeholder), not a stream handle — finalize it via
                # chat.update. This IS the answer-carrying delivery on this path
                # (nothing streamed incrementally), so a failed primary send
                # propagates: the reader got no answer, the turn is a failure, and
                # the flag below is never set so the rescue is not suppressed.
                await self._render_fallback(clean_text or "")
        elif clean_text:
            # No stream and no placeholder exists (both the stream start and the
            # placeholder post failed) — post the final answer directly. This is
            # the answer-carrying call, not decoration: a raise propagates (the
            # transport catch-all recording a failure is the honest outcome), and
            # each confirmed part is recorded in the delivery ledger so the rescue
            # knows what was already shown. The flag below is the sole ``_finalized``
            # write, so a raise here leaves it False by construction.
            for part in await self._split_for_slack(clean_text):
                await post_markdown(self.slack, self.channel, part, self.thread_ts)
                self._delivered += part
        # The answer is delivered at this point (or there was none to deliver: a
        # tool-only turn with empty ``clean_text`` and no placeholder legitimately
        # sends nothing). Mark the turn finalized so ``close()`` does not re-flip
        # the reaction to error and the rescue treats it as a completed reply.
        # Every send below this line — files, status clear, footer — is decoration
        # whose failure must not turn a delivered answer into a recorded failure,
        # and each is guarded to never raise.
        #
        # EXCEPT when the reply carries [OPTIONS]: the trailer was stripped from
        # the answer, so the choices ride ONLY in the footer below, making that
        # footer answer-carrying. Finalizing here would let a cancellation or
        # failure at the footer post be treated as a finalized success though the
        # choices never reached the reader (F2). So on an OPTIONS turn defer the
        # finalize to AFTER the footer delivers; a cancellation before then leaves
        # ``_finalized`` False so the dispatcher records a failure.
        if not options:
            self._finalized = True
        if files:
            # After the text, so the answer reads first and each picture lands
            # under the sentence that introduced it.
            await self._upload_files(files)
        # The answer is out in one of the delivery forms above (stream finalize,
        # placeholder update, or direct post — the direct post raises on
        # failure, skipping this). Count its placeholders once, over the final
        # display-safe body: the per-append stream scans run the same idempotent
        # redactors, so this is the form the reader is left with.
        if clean_text:
            # The parts that SHIPPED, not the source they were cut from: a
            # boundary repair can add a placeholder of its own.
            cred_count, url_count = count_redaction_tags(self._delivered or clean_text)
            self._redacted_creds += cred_count
            self._redacted_urls += url_count
        # Clear thread status now that the turn is complete. Best-effort, and
        # MUST NOT raise: the answer is already delivered above — a
        # raising status clear must not convert a delivered turn into a
        # recorded failure.
        self._suspended = False  # an approval decided after this must not re-arm it
        await self._settle_resumes()
        try:
            await self.slack.set_thread_status(self.channel, self.thread_ts or "", "")
            self._status_cleared = True
        except Exception:
            logger.warning("Slack set_thread_status failed — skipping status clear", exc_info=True)
        # Timing footer, mirroring native (unless the stream's seal carried it); no
        # blocks when slack.show_timing_footer is off.
        turn_elapsed = (self._now() - self._t0) if self._t0 else 0.0
        footer_blocks, footer_text = build_timing_footer(turn_elapsed, None, self._dm_root)
        # Make the turn durable and stamp the control BEFORE it goes out. This is
        # the canonical Slack path, so a control posted from here with no stamp is
        # a control whose clicks can never be judged: the check abstains and
        # honours it however far the conversation has since moved. The stamp has to
        # happen here rather than in the dispatcher's post-turn bookkeeping because
        # the token rides IN this message, and it has to follow the persist because
        # it records how far this turn got.
        #
        # Best-effort by construction: a failing stamp leaves the control untokened
        # (honoured on click, i.e. today's behaviour) and leaves the turn for the
        # dispatcher's own persist to cover, rather than costing the user a footer.
        _options_token: str | None = None
        if options and self.stamp_options is not None:
            try:
                # The RAW accumulated text, not the stripped/re-redacted copy that
                # goes to Slack. This value replaces the dispatcher's own persist,
                # so it has to be what the dispatcher would have written: the
                # driver accumulates exactly the chunks it forwards here, so this
                # is byte-identical to its `accumulated` and already
                # credential-redacted by its StreamRedactor.
                #
                # Keeping the `[OPTIONS: ...]` trailer is the load-bearing part. It
                # is how a replayed turn knows to re-render the question as a
                # control instead of as literal text, so persisting the stripped
                # copy would silently turn every replayed control into prose.
                _options_token = await self.stamp_options(self._turn_raw)
            except Exception:
                _options_token = None
        footer_blocks = _append_footer_actions(
            footer_blocks, options, self.thread_ts, None, None, _options_token
        )
        # The footer is decoration EXCEPT when it carries an [OPTIONS] control:
        # the trailer was stripped from the answer, so the choices ride only in
        # the footer. A bare raise would drop user-facing content while the turn
        # is already delivered and finalized, and would also reach the dispatcher
        # catch-all and record a failure for a received turn. So the post is
        # guarded, and when it carried options the choices are re-sent as plain
        # text — the user gets their choices rather than losing them silently. A
        # footer with no options is pure decoration; a failure just logs. When the
        # footer carries the [OPTIONS] choices it is answer-carrying, so if BOTH
        # the footer and its plain-text fallback fail the choices never reached
        # the reader: re-raise so the dispatcher records a failure rather than
        # booking success for a turn whose choices are gone. This mirrors the
        # native handler's deferred-OPTIONS verdict -- one policy, both sites.
        footer_ts: str | None = None
        try:
            # An empty footer (timing hidden, no choices) posts nothing.
            if not footer_inline and footer_blocks:
                footer_ts = await self.slack.post_blocks(
                    self.channel, footer_blocks, footer_text, self.thread_ts
                )
        except Exception:
            logger.warning("Slack footer post_blocks failed — skipping footer", exc_info=True)
            if options:
                try:
                    # The choices are model-authored, so they pass the same
                    # display-safe scrubber every other egress in this file uses
                    # before reaching Slack — a fallback delivery carries the same
                    # redaction obligation as the answer it stands in for.
                    fallback = _display_safe("*Options:*\n" + "\n".join(f"• {o}" for o in options))
                    await self.slack.post_message(self.channel, fallback, self.thread_ts)
                except Exception:
                    logger.warning(
                        "Slack options fallback post failed — choices dropped", exc_info=True
                    )
                    # Both answer-carrying OPTIONS deliveries failed: the reader
                    # has no choices, so this is a failed turn, not a success.
                    raise
        if options and footer_ts:
            # The footer carries this turn's OPTIONS control. Record where it
            # landed so the next turn can strike it through once the
            # conversation has moved past the question it asked.
            self.posted_options = PostedOptions(
                channel=self.channel,
                ts=footer_ts,
                choices=tuple(options),
                blocks=tuple(footer_blocks),
                text=footer_text,
            )
        # OPTIONS turns deferred the finalize above (the footer is answer-carrying);
        # the choices have now been delivered (or their delivery raised and left
        # this un-set so the dispatcher books a failure), so finalize here. On a
        # non-OPTIONS turn this is already True from above, so this is a no-op.
        self._finalized = True
        if self._redacted_creds or self._redacted_urls:
            # One notice for the whole turn, threaded under the answer it
            # describes. Best-effort by the shared contract: the answer is
            # already delivered, so a failed notice send is logged, never
            # raised.
            try:
                await self.slack.post_message(
                    self.channel,
                    redaction_notice(self._redacted_creds, self._redacted_urls),
                    self.thread_ts,
                )
            except Exception:
                logger.warning(
                    "Slack transport: could not deliver the redaction notice "
                    "(answer already sent)",
                    exc_info=True,
                )
