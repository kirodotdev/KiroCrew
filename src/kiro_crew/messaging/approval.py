"""Tool approval by TYPED REPLY, for channels that have no interactive widget.

This is the fallback ``transport.py`` and ``renderer.py`` both already promise:
a channel declaring ``max_buttons=0`` renders no widget and strips the
``[OPTIONS:]`` trailer, and both docstrings say the numbered-text form "lands
with the approval-ladder work". This module is that work, and it is
channel-neutral for the same reason the button cap is: a channel cannot forget
what it does not implement itself.

Without it, a zero-widget channel is not merely less pretty -- it cannot run a
tool at all. ``TurnDriver`` in ``interactive`` mode is deny-by-default with no
decider (``driver.py``), so every permission request is refused, and nothing in
the conversation says so. The operator sees an agent that answers questions and
silently fails to act.

**The security shape, which is the whole point of the module:**

* **Deny on silence.** The wait resolves to DENY on timeout. There is no path
  where not answering means yes. :data:`TEXT_APPROVAL_TIMEOUT_S` is held well
  under ``acp/client_timeouts.py``'s ``_TOOL_STALL_TIMEOUT`` because no provider frame
  arrives while a permission is pending, so a longer window here would let the
  harness's own stall watchdog fire first and tear down a turn the operator was
  still deciding on.
* **An answer is bound to ONE request.** The registry is keyed by
  ``session_key`` AND ``request_id``, and a delivered verdict removes its
  entry. A "yes" typed after a request timed out cannot approve the NEXT tool
  the agent asks for -- the reply finds no open entry and is reported as
  expired instead of silently becoming consent.
* **Authorization is NOT here.** Whether a given sender may answer at all is a
  channel question (the transport knows who its operator is), so the channel
  gates the decider's construction. This module never sees a user id, which
  keeps it from being the place someone accidentally makes approval
  world-readable.
* **Trust reuses the session's own approval policy** rather than adding a
  second trust store, and the typed reply makes that grant before it resolves
  the request, so the receipt names what was actually granted.
  ``slack/handler.py`` keeps an in-memory ``_trusted_sessions`` set that
  ``dashboard/server_runtime/inherited_trust.py`` already reaches across a
  circular-import boundary to clear; a third copy of "is this session trusted"
  would be one more thing to keep in sync. ``SessionManager``'s
  approval policy is durable, already SEL-audited on write, and already what
  spawned subagents inherit.

Dependency direction: stdlib only. No channel import, and nothing from
``slack``.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from kiro_crew import platform_compat
from kiro_crew.constants import DENY_CAUSE_APPROVAL_TIMEOUT, DENY_CAUSE_APPROVAL_UNDELIVERABLE
from kiro_crew.messaging.approval_scan import (
    _BACKTICK_PAIR_RE,
    APPROVAL_INPUT_CHARS,
    _has_hidden_chars,
    bounded_scan,
)
from kiro_crew.messaging.display_safety import redact_for_display
from kiro_crew.messaging.renderer import mcp_identity_line, new_approval_nonce, nonce_eq
from kiro_crew.security import redact_credentials, redact_exfiltration_urls

logger = logging.getLogger(__name__)

#: How long a pending approval waits for a typed answer before DENYING.
#:
#: Must stay comfortably below ``acp/client_timeouts.py``'s ``_TOOL_STALL_TIMEOUT``
#: (720s): while a permission request is outstanding the provider emits no
#: frames, so that watchdog is armed against this wait. Five minutes is the
#: window for someone answering from a phone; the cost of it being too short is
#: a denied tool the operator can retry, and the cost of it being too long is a
#: torn-down turn.
TEXT_APPROVAL_TIMEOUT_S = 300.0

#: Longest a typed-reply wait sleeps before it reads its deadline again.
_DEADLINE_RECHECK_S = 5.0

#: Verdicts. Ordinals are what the operator types; the strings are internal.
APPROVE = "approve"
DENY = "deny"
TRUST = "trust"

#: Ordinal -> verdict, matching the order the prompt lists them in.
APPROVAL_ORDINALS = {"1": APPROVE, "2": DENY, "3": TRUST}

#: Word forms accepted in addition to the ordinals. Kept deliberately small:
#: every entry here is a word that stops reaching the model while a prompt is
#: open, so a chatty synonym list would start eating real messages.
APPROVAL_WORDS = {
    "approve": APPROVE,
    "allow": APPROVE,
    "yes": APPROVE,
    "y": APPROVE,
    "ok": APPROVE,
    "deny": DENY,
    "no": DENY,
    "n": DENY,
    "reject": DENY,
    "cancel": DENY,
    "trust": TRUST,
    "always": TRUST,
}

#: Prompt/receipt prose. Backend-owned chat strings have no translation catalog
#: (the i18n catalog covers the dashboard), so they live here as the owning
#: module's constants rather than inline at each call site.
APPROVAL_CHOICE_LABELS = ("Approve once", "Deny", "Trust this session")
PROMPT_HEADER = "Tool approval needed"
PROMPT_FOOTER = "Reply 1, 2 or 3. No reply within 5 minutes denies."
RECEIPT_APPROVED = "Approved."
RECEIPT_DENIED = "Denied."
RECEIPT_TRUSTED = "Trusted for this session; later tools run without asking."
RECEIPT_EXPIRED = "That approval request already timed out. Ask again if you still want it."
TIMEOUT_NOTICE = "No answer in time, so I denied the tool."
INPUT_HIDDEN = "Input hidden: it cannot be shown exactly as the tool gets it."


@dataclass
class PendingApproval:
    """One outstanding permission request awaiting a typed answer."""

    session_key: str
    request_id: str
    #: Bound to the RUNNING loop by :func:`open_approval`. Not a
    #: ``default_factory``: ``asyncio.Future()`` resolves its loop through the
    #: deprecated ``get_event_loop()``, which outside a running loop invents one
    #: the waiter will never run on -- so the future would never resolve and the
    #: approval would hang to its timeout instead of taking the answer.
    future: asyncio.Future
    #: The conversation the prompt was posted in. An answer must arrive HERE.
    #: Session is too coarse: with a unified DM scope several conversations share
    #: one session key, so a bare "1" typed in an unrelated chat would otherwise
    #: resolve a tool the operator was asked about somewhere else.
    conversation_id: str = ""
    tool_title: str = ""
    #: Told by the renderer that the window closed, so the prompt still on the
    #: operator's screen can be resolved where they are looking. Deny-on-silence
    #: is otherwise INVISIBLE: the tool is refused, the turn moves on, and a live
    #: -looking prompt sits in the chat that a later "1" cannot answer.
    #: A callback rather than a transport because this module never learns what a
    #: channel is; the renderer that posted the prompt is the only thing that
    #: knows which bubble to edit. Awaited from :meth:`wait`, so it must not raise
    #: -- it cannot change the verdict, and a failure to speak is not consent.
    on_timeout: Optional[Callable[[], Awaitable[None]]] = None
    #: Set by :meth:`wait` when the window closed with no answer. The verdict
    #: is still :data:`DENY` (the wire answer is the same), but the decider
    #: that reads this can tell the driver WHY, so the model is told the prompt
    #: expired rather than that a human refused.
    expired: bool = False
    #: The turn went on without the answer (:meth:`TextReplyApprovalDecider.note_went_on`).
    #: The agent talks meanwhile and can ask something itself, so only the prompt's own
    #: numbers answer it now: a "yes" is a message.
    numbers_only: bool = False
    #: When the window closes, on ``platform_compat.deadline_now()``: that clock
    #: counts a host suspend, which the event loop's own timers do not, and the
    #: prompt promises its reader five minutes of real time.
    deadline: float = field(
        default_factory=lambda: platform_compat.deadline_now() + TEXT_APPROVAL_TIMEOUT_S
    )

    def lapsed(self) -> bool:
        """Whether the window has closed, even if :meth:`wait` has not woken to say so."""
        return self.expired or platform_compat.deadline_now() >= self.deadline

    async def wait(self, timeout_s: float) -> str:
        """The typed verdict, or :data:`DENY` when the window closes.

        *timeout_s* can only shorten the window the entry opened with.

        Deny-on-timeout and deny-on-cancellation are the same answer on
        purpose: a turn torn down mid-decision must not leave a tool approved.
        """
        self.deadline = min(self.deadline, platform_compat.deadline_now() + timeout_s)
        try:
            while not self.future.done():
                remaining = self.deadline - platform_compat.deadline_now()
                if remaining <= 0:
                    self.expired = True
                    await self._announce_timeout()
                    return DENY
                # Sliced, so a prompt that lapsed in a suspend closes soon after resume.
                await asyncio.wait({self.future}, timeout=min(remaining, _DEADLINE_RECHECK_S))
            return str(self.future.result())
        except asyncio.CancelledError:
            # Two different events raise this, and conflating them is wrong in
            # opposite directions. The REQUEST being abandoned is a denial. The
            # TURN being torn down is cancellation, and swallowing it would
            # report a decision to a caller that has stopped listening and
            # break the cancellation it was told to honour -- so re-raise, which
            # is also the safe outcome: the tool is never approved.
            if self.future.cancelled():
                return DENY
            raise
        finally:
            _forget(self.session_key, self.request_id)

    async def _announce_timeout(self) -> None:
        """Let the channel resolve its own prompt. Never raises, never blocks long.

        Cancellation is re-raised because the caller is unwinding; every other
        failure is logged and swallowed, since the verdict is already DENY and a
        notice that could not be posted must not turn into an approval or an
        exception the decider reports as one.
        """
        if self.on_timeout is None:
            return
        try:
            await self.on_timeout()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001: the tool is already denied
            logger.warning("approval: could not announce the timeout", exc_info=True)


#: Open requests, keyed ``session_key:request_id``. Process-local and confined
#: to the gateway event loop, like the other per-conversation state in this
#: package, so no lock is taken.
_PENDING: dict[str, PendingApproval] = {}


def adoptable_reservation(
    pending: "asyncio.Future[bool] | None", loop: asyncio.AbstractEventLoop
) -> "asyncio.Future[bool] | None":
    """*pending* when this loop can still use it as a reservation, else ``None``.

    A channel's approval registry is process-global and outlives any one event
    loop, so a reservation a closed loop left behind stays reachable by key.
    Awaiting it raises ``RuntimeError: attached to a different loop``, and its
    lack of a result is not a decision either -- so from here it is not a
    reservation at all, and the caller opens a fresh window instead.

    Foreign-loop entries are refused whether or not they carry a result, because
    a decision belongs to the turn that asked for it: a verdict recorded on a
    loop that has ended cannot answer a request made after it.

    Lives here rather than in each channel because a reservation's adoption rule
    is one rule. Three copies of it is how the per-channel registries diverged.
    """
    if pending is None:
        return None
    if pending.get_loop() is not loop:
        return None
    return pending


def _registry_key(session_key: str, request_id: str) -> str:
    return f"{session_key}\n{request_id}"


def _forget(session_key: str, request_id: str) -> None:
    _PENDING.pop(_registry_key(session_key, request_id), None)


def open_approval(
    session_key: str,
    request_id: Any,
    tool_title: str = "",
    conversation_id: str = "",
    on_timeout: Optional[Callable[[], Awaitable[None]]] = None,
) -> PendingApproval:
    """Register the pending request. **Only a RENDERER may call this.**

    Who creates the entry is the load-bearing part. ``TurnDriver`` dispatches
    ``PROMPT_CHOICE`` to the renderer and only then awaits the decider -- two
    sequential ``await``s in one loop body, so the renderer always runs first.
    That ordering lets the decider treat "no entry" as "no prompt was
    delivered", which is the only safe reading: a request nobody was asked
    about must be denied at once, not waited on.

    It matters because the renderer is sometimes NOT the channel's. A muted
    conversation gets ``SilentRenderer``, whose ``on_prompt_choice`` drops the
    prompt on purpose. If the decider minted its own entry it would then wait
    the full timeout for an answer to a question that was never asked, turning
    a mute into a multi-minute stall on every tool call.

    Idempotent for the same ``(session, request)`` so a renderer that dispatches
    twice cannot orphan the first future.
    """
    key = _registry_key(session_key, str(request_id))
    entry = _PENDING.get(key)
    if entry is None:
        entry = PendingApproval(
            session_key=session_key,
            request_id=str(request_id),
            future=asyncio.get_running_loop().create_future(),
            conversation_id=conversation_id,
            tool_title=tool_title,
            on_timeout=on_timeout,
        )
        _PENDING[key] = entry
    elif tool_title and not entry.tool_title:
        entry.tool_title = tool_title
    return entry


def claim_approval(session_key: str, request_id: Any) -> Optional[PendingApproval]:
    """The entry a renderer already opened, or ``None`` if it never did.

    The decider's half of :func:`open_approval`. ``None`` means no prompt
    reached the user, so the caller must deny immediately rather than wait.
    """
    return _PENDING.get(_registry_key(session_key, str(request_id)))


def pending_for(session_key: str, conversation_id: str = "") -> Optional[PendingApproval]:
    """The oldest unresolved request for *session_key*, if any.

    Oldest-first because a reply answers the question the operator was just
    asked. Dict order is insertion order, which is what "oldest" means here.

    ``conversation_id`` narrows it to the chat the prompt was posted in. Pass it
    whenever the caller knows where the reply arrived: several conversations can
    share one session key, and an answer typed in a chat that was never asked
    must not resolve another chat's tool.

    A lapsed request is returned only when no live one is open, so it can earn a
    late reply its expired receipt but never shadow the prompt on screen.
    """
    lapsed: Optional[PendingApproval] = None
    for entry in _PENDING.values():
        if entry.session_key != session_key or entry.future.done():
            continue
        if conversation_id and entry.conversation_id and entry.conversation_id != conversation_id:
            continue
        if not entry.lapsed():
            return entry
        lapsed = lapsed or entry
    return lapsed


def pending_count() -> int:
    """Typed-reply approval prompts still waiting for an answer.

    What the update paths read (``kiro_crew.quiescence``): a restart now would
    deny every one of them, as a timeout does.
    """
    return sum(
        1
        for entry in list(_PENDING.values())
        if not entry.future.done() and not entry.future.get_loop().is_closed()
    )


def parse_approval_reply(text: str) -> str:
    """The verdict a typed reply carries, or ``""`` when it carries none.

    Only a reply that is ENTIRELY an answer counts. "no" is a verdict; "no, use
    the other file instead" is a message for the model, and consuming it as a
    denial would eat instructions.
    """
    token = (text or "").strip().lower().rstrip(".!")
    if not token:
        return ""
    if token in APPROVAL_ORDINALS:
        return APPROVAL_ORDINALS[token]
    return APPROVAL_WORDS.get(token, "")


def answers_prompt(entry: PendingApproval, text: str) -> bool:
    """Whether *text*, which reads as a verdict, answers *entry* rather than the agent."""
    return not entry.numbers_only or text.strip().rstrip(".!") in APPROVAL_ORDINALS


def deliver_verdict(
    session_key: str, verdict: str, conversation_id: str = "", *, sessions: Any = None
) -> str:
    """Hand *verdict* to the oldest open request; return the receipt to send.

    Returns :data:`RECEIPT_EXPIRED` when nothing is open, which is the case
    that must never be silent: the operator typed "yes" believing they were
    approving something, and they need to know they were not. A request whose
    window already closed counts as not open, also when it closed while the host
    slept and the waiter has not woken yet.

    Trust is granted HERE, strictly, before the request resolves, so the receipt
    names what was granted: with no *sessions* manager, or a grant refused or
    failed, this one tool is approved and the receipt says "Approved.".
    """
    entry = pending_for(session_key, conversation_id)
    if entry is None or entry.lapsed():
        return RECEIPT_EXPIRED
    if verdict == TRUST:
        verdict = _grant_session_trust(entry.session_key, sessions)
    if not entry.future.done():
        entry.future.set_result(verdict)
    _forget(entry.session_key, entry.request_id)
    if verdict == APPROVE:
        return RECEIPT_APPROVED
    if verdict == TRUST:
        return RECEIPT_TRUSTED
    return RECEIPT_DENIED


def _grant_session_trust(session_key: str, sessions: Any) -> str:
    """:data:`TRUST` when the session's Trust was granted whole, else :data:`APPROVE`.

    The grant is the session's approval policy, which is what makes a spawned
    subagent inherit it, so without a manager there is nothing to grant.
    """
    from kiro_crew.messaging.link import telemetry_channel_of
    from kiro_crew.messaging.session_trust import add_trusted_session, trust_permitted

    if not trust_permitted() or sessions is None:
        # A ``permission_mode`` deny of ``trust``, or no policy to write.
        return APPROVE
    try:
        # Through the shared grant, so its deny hook revokes it later (both halves).
        add_trusted_session(session_key, sessions, strict=True)
    except Exception:  # noqa: BLE001: a grant that failed still approves this one tool
        logger.warning(
            "approval: could not grant session trust on %s",
            telemetry_channel_of(session_key),
            exc_info=True,
        )
        return APPROVE
    return TRUST


def abandon_approval(session_key: str, request_id: Any) -> None:
    """Drop an entry whose prompt never reached the user.

    The renderer opens the entry before it sends, because the send is what can
    fail. If it does, the driver fails the turn but the entry would otherwise
    stay in the registry unresolved, and ``pending_for`` hands the NEXT typed
    message to it: the operator answers a question they never saw, for a tool
    from a turn that already ended.
    """
    _forget(session_key, str(request_id))


def _screened(text: str) -> str:
    """A tool title, purpose or input, screened for what the CHANNEL will show.

    All are agent-authored: the model chooses the tool name, writes the purpose
    and the arguments, so any can carry a credential or an exfiltration URL, and this
    prompt puts them straight into a chat message. Screening happens HERE rather
    than being left to each caller because that is the whole reason this helper is
    in the shared layer: a channel adopting the typed-reply ladder inherits the
    guarantee instead of re-deriving it, and a caller that forgets leaks on a
    security prompt of all places. A channel that screens again at its own sink is
    merely redundant, which costs a regex pass on two short strings and a bounded
    head of the input.
    """
    safe, _ = redact_for_display(text or "", _redact_all)
    return safe


def _redact_all(text: str) -> str:
    """The redactor pair ``TurnDriver`` streams provider text through."""
    out, _ = redact_exfiltration_urls(text or "")
    out, _ = redact_credentials(out)
    return out


def approval_input_text(tool_input: str) -> str | None:
    """A tool's arguments as a prompt shows them literally; ``""`` for no input.

    *tool_input* (the request's own redacted input) is screened and cut to
    ``APPROVAL_INPUT_CHARS``, its line breaks, indentation and runs of spaces kept.
    A literal display reads as exactly what the tool gets, so the input is shown
    only when the screen left it as the plain redactor does; when markup hid a key,
    the screen emits the rendered form, which drops link targets and markup the
    tool still gets. ``None`` then, and for a control or format character, such as
    a bidi override, which would make the text read other than what the tool gets:
    the caller shows :data:`INPUT_HIDDEN` instead.
    """
    if not tool_input.strip():
        return ""
    shown = bounded_scan(tool_input, _screened)
    if shown != bounded_scan(tool_input, _redact_all):
        return None
    if len(shown) > APPROVAL_INPUT_CHARS:
        shown = shown[: APPROVAL_INPUT_CHARS - 1].rstrip() + "…"
    return None if _has_hidden_chars(shown) else shown


def approval_input_lines(tool_input: str) -> str:
    """The prompt's lines for a tool's arguments, as Markdown; ``""`` for no input."""
    return approval_input_block(approval_input_text(tool_input))


def approval_input_block(shown: str | None) -> str:
    """*shown*, an :func:`approval_input_text` answer, as Markdown.

    A code block, so its markup does not render, no backtick in it can close the
    block and no ``<thinking>`` tag in it is removed as reasoning by a channel's
    converter; :data:`INPUT_HIDDEN` for ``None``, ``""`` for ``""``.
    """
    if shown is None:
        return INPUT_HIDDEN
    if not shown:
        return ""
    # Zero-width spaces the approver cannot see: after a backtick that meets
    # another, and after every "<", so no tag reads as a reasoning block.
    shown = _BACKTICK_PAIR_RE.sub("`\u200b", shown).replace("<", "<\u200b")
    return f"```\n{shown}\n```"


def build_approval_prompt(
    tool_title: str,
    tool_purpose: str = "",
    mcp_identity: tuple[str, str] = ("", ""),
    input_lines: str = "",
) -> str:
    """The numbered prompt text for one permission request, as Markdown.

    Names the tool, the MCP server and tool it runs as when *mcp_identity* (the
    renderer's trusted ``prompt_mcp_identity``) names a server, its stated
    purpose, and then *input_lines*, the tool's arguments as
    :func:`approval_input_lines` (or the channel) writes them.
    """
    lines = [PROMPT_HEADER, ""]
    lines.append(f"Tool: {_screened(tool_title) or 'unknown'}")
    identity = mcp_identity_line(*mcp_identity)
    if identity:
        lines.append(identity)
    if tool_purpose:
        lines.append(f"Purpose: {_screened(tool_purpose)}")
    if input_lines:
        lines.append(input_lines)
    lines.append("")
    for ordinal, label in enumerate(APPROVAL_CHOICE_LABELS, start=1):
        lines.append(f"{ordinal}. {label}")
    lines.append("")
    lines.append(PROMPT_FOOTER)
    return "\n".join(lines)


class TextReplyApprovalDecider:
    """An ``ApprovalDecider`` that waits for a typed answer.

    Constructed by the CHANNEL, and only once the channel has established that
    the sender may approve -- passing ``decider=None`` instead keeps
    ``TurnDriver`` at deny-by-default, which is the right answer for a sender
    who may chat but not authorize.
    """

    #: An answer names no prompt, so ``late_cards`` shows one at a time.
    typed_answers = True

    def note_went_on(self, event: Any) -> None:
        """The turn goes on while *event*'s prompt stays open."""
        entry = claim_approval(self.session_key, getattr(event, "request_id", ""))
        if entry is not None:
            entry.numbers_only = True

    def __init__(
        self,
        session_key: str,
        sessions: Any = None,
        timeout_s: float = TEXT_APPROVAL_TIMEOUT_S,
    ) -> None:
        self.session_key = session_key
        self._sessions = sessions
        self._timeout_s = timeout_s
        #: Why the LAST call denied -- see ``messaging.driver.ApprovalDecider``.
        self.last_deny_cause = ""

    async def __call__(self, event: Any) -> bool:
        self.last_deny_cause = ""
        request_id = str(getattr(event, "request_id", "") or "")
        entry = claim_approval(self.session_key, request_id)
        if entry is None:
            # The renderer did not open one, so no prompt reached anybody --
            # a muted conversation substitutes SilentRenderer, which drops the
            # prompt by design. Deny NOW: waiting the full window for an answer
            # to an unasked question would turn a mute into a stall on every
            # tool call.
            logger.debug(
                "approval: no prompt was delivered for %s; denying immediately",
                request_id,
            )
            self.last_deny_cause = DENY_CAUSE_APPROVAL_UNDELIVERABLE
            return False
        verdict = await entry.wait(self._timeout_s)
        if verdict == TRUST:
            # Granted by the reply in :func:`deliver_verdict`.
            return True
        if entry.expired:
            self.last_deny_cause = DENY_CAUSE_APPROVAL_TIMEOUT
        return verdict == APPROVE

    def trusted(self) -> bool:
        """Whether this session is already trusted.

        Wired to ``TurnDriver.auto_approve_session`` so a trusted session skips
        the prompt entirely instead of asking again for every tool.
        """
        if self._sessions is None:
            return False
        try:
            return bool(self._sessions.get_approval_policy(self.session_key) == "auto")
        except Exception:  # noqa: BLE001: a read failure must not grant trust
            logger.warning("approval: trust lookup failed", exc_info=True)
            return False


def reset_for_tests() -> None:
    """Drop every pending request. Test-only; the registry is process-local."""
    _PENDING.clear()


# ── Widget-approval awaiter (Webex Adaptive Card + typed 1/2) ──
#
# The registry above resolves a TYPED reply; the awaiter below resolves an
# INTERACTIVE widget press whose correlation id and per-prompt nonce travel a
# round trip this module cannot see (a Webex card over the device websocket).
# Same channel-neutral purpose, different affordance: kept as distinct classes
# (``PendingApprovals``/``SessionApprovalDecider``) so neither channel inherits
# the other's assumptions -- a typed answer has no nonce, a press has no free
# text.

#: How long a pending approval waits before denying by default.
#:
#: Deny-on-timeout is the security-relevant half: an unanswered prompt must not
#: leave the tool approved, and it must not hold the session semaphore forever.
#: The window is generous because a human has to read the prompt and type a
#: reply, and short enough that an abandoned conversation frees its session.
APPROVAL_TIMEOUT_S = 300.0


class PendingApprovals:
    """Registry of in-flight approval decisions for one channel.

    One instance per channel (as a module-level singleton in the channel's own
    package), so two channels cannot collide on a session key that happens to
    match. Instance state rather than class state for the same reason: a
    class-level dict shared by subclasses is how the existing per-channel
    copies became hard to reason about.
    """

    __slots__ = ("_channel_type", "_nonces", "_pending")

    def __init__(self, channel_type: str) -> None:
        self._channel_type = channel_type
        self._pending: dict[tuple[str, str], "asyncio.Future[bool]"] = {}
        #: key -> the nonce minted for that prompt's widget, if it has one.
        self._nonces: dict[tuple[str, str], str] = {}

    @staticmethod
    def key(session_key: str, request_id: str | int) -> tuple[str, str]:
        """The registry address for one prompt.

        Namespaced by session because ACP request ids restart at 1 per session:
        a bare request id would let a reply in one conversation resolve a
        pending prompt in another. A pair rather than a joined string, so a
        session is matched with ``==``: a generation-0 DM key followed by ``:``
        is a prefix of every later generation's key (``...:gen1``).
        """
        return (session_key, str(request_id))

    def _first_pending(
        self, session_key: str, request_id: str | int | None = None
    ) -> tuple[tuple[str, str], "asyncio.Future[bool]"] | None:
        """The unresolved prompt this answer belongs to, or ``None``.

        One predicate for both readers, because it IS the isolation guarantee:
        the session is compared exactly, so neither ``webex:a`` nor a new
        conversation's ``webex:a:gen1`` can match another session's prompt.

        With *request_id* the match is exact — the shape a widget channel needs,
        since a button press carries the correlation id. Without it, the oldest
        unresolved entry wins, which is what a TYPED answer needs: the user
        replies to "the question on screen" and names no id. Oldest-first is
        well-defined because ``TurnDriver`` is sequential over the event stream,
        so a turn awaits one prompt at a time and insertion order is decision
        order (dicts preserve it).
        """
        if request_id is not None:
            k = self.key(session_key, request_id)
            fut = self._pending.get(k)
            return (k, fut) if fut is not None and not fut.done() else None
        for k, fut in self._pending.items():
            if k[0] == session_key and not fut.done():
                return (k, fut)
        return None

    def has_pending(self, session_key: str) -> bool:
        """Whether *session_key* has an unresolved prompt waiting.

        Lets a channel's inbound path decide whether to read the next message
        as an approval answer at all, instead of consuming an ordinary message
        that merely looks like one.
        """
        return self._first_pending(session_key) is not None

    def resolve(
        self,
        session_key: str,
        approved: bool,
        *,
        request_id: str | int | None = None,
        expected_nonce: str = "",
    ) -> bool:
        """Resolve a pending prompt for *session_key*; return whether one waited.

        The return value is load-bearing: it lets a caller tell "your answer was
        applied" from "that prompt already expired" and say so, instead of
        reporting a decision that never reached the provider.

        *expected_nonce* is the WIDGET path's guard, and it is checked BEFORE
        anything is resolved. That ordering is the whole point: a channel that
        resolved first and validated after would have already approved the tool by
        the time it decided the press was stale, and the only thing the guard
        could still suppress is the confirmation message. Compared in constant
        time against the nonce minted for THIS entry, so a press on a card whose
        decision already resolved cannot answer a later prompt — which matters
        because a platform that refuses to edit a message carrying an attachment
        (Webex) leaves a resolved card's buttons clickable forever.

        A typed answer passes no nonce (``""``) and skips the check: there is no
        widget to have gone stale, and the sender was authorized upstream.
        """
        found = self._first_pending(session_key, request_id)
        if found is None:
            return False
        key, fut = found
        if expected_nonce:
            minted = self._nonces.get(key, "")
            if not minted or not nonce_eq(minted, expected_nonce):
                return False
        fut.set_result(bool(approved))
        return True

    def reserve(self, session_key: str, request_id: str | int) -> str:
        """Open the decision window BEFORE the prompt is sent; return its nonce.

        Called by the renderer as it renders the prompt, because ``TurnDriver``
        dispatches ``PROMPT_CHOICE`` and only then awaits the decider: between the
        prompt becoming visible in the room and ``decide`` registering, an answer
        that arrived would find nothing pending, fall through to the mid-turn path,
        and be discarded — the user would watch their decision do nothing and the
        tool deny itself minutes later. Reserving first means the window is open
        for the whole time the prompt is answerable. It is also how ``decide``
        knows a prompt was delivered: with no reservation it denies at once.

        Never replaces a LIVE future: a second reservation for the same address
        keeps the future already being awaited and only ensures a nonce exists for it.
        Replacing it would orphan the object the waiter is blocked on, and a
        resolved answer would set a future nobody reads — the prompt would hang for
        its whole window and then deny.
        """
        k = self.key(session_key, request_id)
        pending = self._pending.get(k)
        if pending is None or pending.done():
            self._pending[k] = asyncio.get_running_loop().create_future()
        # The SHARED generator, not a second one. Upstream's own reasoning applies:
        # every channel with a clickable approval mints one of these, and three
        # independent copies is how one ends up with a weaker token.
        nonce = self._nonces.get(k) or new_approval_nonce()
        self._nonces[k] = nonce
        return nonce

    def discard_reservations(self, session_key: str) -> None:
        """Drop every reservation of *session_key* as its turn ends, answered or not.

        A live ``decide`` holds the future it awaits, so it is unaffected. An answer no
        wait adopted has no reader left, and the next request reuses its address
        (ACP ids restart at 1): kept, it would answer a prompt nobody was shown.
        """
        for k in [k for k in self._pending if k[0] == session_key]:
            self._pending.pop(k, None)
            self._nonces.pop(k, None)

    async def decide_with_cause(self, session_key: str, event: Any) -> tuple[bool, str]:
        """Await the user's decision for *event*; return ``(approved, cause)``.

        The cause is ``""`` for a human's answer,
        :data:`DENY_CAUSE_APPROVAL_TIMEOUT` when the window closed unanswered, and
        :data:`DENY_CAUSE_APPROVAL_UNDELIVERABLE` when no prompt was delivered.
        Returned rather than stored on this object because one registry serves
        every session of a channel, so an attribute here would race between
        concurrent turns; :class:`SessionApprovalDecider` (one per session) is
        where the driver reads it from.
        """
        k = self.key(session_key, getattr(event, "request_id", ""))
        # Adopt the renderer's reservation. It opened this window before the prompt
        # was sent, which is the whole point: the answer may ALREADY have arrived
        # and resolved it, in which case that decision is the answer and there is
        # nothing left to await.
        reserved = self._pending.get(k)
        if reserved is None:
            # No reservation means no prompt reached anybody -- the rule at
            # ``open_approval``: a muted conversation's SilentRenderer drops it.
            # Deny NOW rather than wait the window for an unasked question, and
            # signal the stall: nobody can answer here, as on a timeout.
            logger.debug("%s: no prompt was delivered; denying immediately", self._channel_type)
            _notify_approval_stalled(session_key)
            return False, DENY_CAUSE_APPROVAL_UNDELIVERABLE
        if reserved.done():
            _notify_approval_answered(session_key)
            try:
                return bool(reserved.result()), ""
            finally:
                self._pending.pop(k, None)
                self._nonces.pop(k, None)
        try:
            answer = bool(await asyncio.wait_for(reserved, APPROVAL_TIMEOUT_S))
            _notify_approval_answered(session_key)
            return answer, ""
        except asyncio.TimeoutError:
            logger.info(
                "%s: approval prompt unanswered after %.0fs; denying",
                self._channel_type,
                APPROVAL_TIMEOUT_S,
            )
            _notify_approval_stalled(session_key)
            return False, DENY_CAUSE_APPROVAL_TIMEOUT
        finally:
            # Retire the address AND its nonce with the decision window, so a late
            # answer can never resolve a LATER prompt that reused this request id
            # and a stale widget's nonce can never match a live entry.
            self._pending.pop(k, None)
            self._nonces.pop(k, None)


def _notify_approval_stalled(session_key: str) -> None:
    """Tell AutoNudge that a prompt in *session_key* went unanswered or was never delivered.

    An unanswered prompt is the only evidence available that an UNATTENDED loop
    cannot act: without it a monitor loop bound to this conversation keeps
    firing, is denied every interactive tool, and burns its whole cycle budget
    while reporting itself healthy — the per-turn cap is measured in tens of
    minutes and the approval window in minutes, so every remaining cycle is spent
    waiting to be denied. With it the loop deactivates naming the remedy.

    Resolved through ``binding_key_for`` so it is inert for a key no loop could be
    bound to, lazily imported (autonudge imports channel packages, so a module
    import here would close a cycle), and best-effort: a monitoring convenience
    must never change how this turn's denial is reported.
    """
    try:
        from kiro_crew.autonudge import binding_key_for
        from kiro_crew.autonudge import get_instance as _autonudge_get

        slot_key = binding_key_for(session_key)
        instance = _autonudge_get() if slot_key else None
        if instance is not None and slot_key:
            instance.notify_approval_stalled(slot_key)
    except Exception:
        logger.debug("autonudge.notify_approval_stalled failed", exc_info=True)


def _notify_approval_answered(session_key: str) -> None:
    """Tell AutoNudge a person answered a prompt in *session_key*.

    The release half of :func:`_notify_approval_stalled`: a loop paused for
    approval in this conversation resumes, because someone is there to answer the
    next prompt. Resolved and guarded the same way, for the same reasons.
    """
    try:
        from kiro_crew.autonudge import binding_key_for, release_approval_hold_for

        release_approval_hold_for(binding_key_for(session_key), why="an approval was answered")
    except Exception:
        logger.debug("autonudge.release_approval_hold failed", exc_info=True)


class SessionApprovalDecider:
    """An :data:`ApprovalDecider` bound to one session's registry entry.

    ``TurnDriver`` calls the decider with just the event, so the session key is
    captured here rather than passed per call.
    """

    __slots__ = ("_pending", "_session_key", "last_deny_cause")

    #: An answer can be typed and then names no prompt, so ``late_cards`` shows one at a time.
    typed_answers = True

    def __init__(self, pending: PendingApprovals, *, session_key: str) -> None:
        self._pending = pending
        self._session_key = session_key
        #: Why the LAST call denied -- see ``messaging.driver.ApprovalDecider``.
        self.last_deny_cause = ""

    async def __call__(self, event: Any) -> bool:
        self.last_deny_cause = ""
        approved, cause = await self._pending.decide_with_cause(self._session_key, event)
        self.last_deny_cause = cause
        return approved
