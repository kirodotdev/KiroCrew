"""The notification bridge's sink for a registered ``MessagingTransport``.

Slack has its own client and sink (``bridge_slack.py``). Every other transport
the bridge serves is a ``MessagingTransport`` in ``DashboardState.channel_transports``,
and one sink class covers them all: it renders the note as compact markdown and
hands it to the proactive owner-DM leg ``send_message`` already uses
(``dashboard.messaging_api.channel_delivery._deliver_channel_dm``). That leg
looks the transport up by name, takes the owner from the transport's own
configured targets, re-runs the ``channels`` gate on the shared send ladder,
checks the recipient, applies the display-safe floor, and chunks at the
transport's own limit, so a long note degrades per transport.

The dispatcher has already vetted, rate-limited and redacted the note
(``bridge.py``). A transport that is not connected, cannot send proactively, or
names no single owner DM is an audited skip, and so is one outside
``constants.CHANNEL_OWNER_DM_NAMESPACES``, the channels whose configured targets
hold no learned peers and so can name the owner (the same roster ``send_message``
enforces for its owner DM). A refused or failed send is an audited error.

Loop safety: the send is the bot's own message, which each transport's inbound
path ignores, so a bridged note never comes back as a turn or a note.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Mapping
from typing import Any

from kiro_crew.constants import CHANNEL_OWNER_DM_NAMESPACES
from kiro_crew.messaging.transport import owner_direct_target
from kiro_crew.notifications.bridge import BridgeTransportUnavailable
from kiro_crew.notifications.bridge_approval_note import (
    ACTION_TOKEN_KEY,
    APPROVAL_DETAIL_KEY,
    APPROVAL_RISK_KEY,
    approval_mcp_identity,
    is_pending_approval_note,
)
from kiro_crew.notifications.bridge_question_note import OPTIONS_KEY, is_pending_question_note

#: The bridge transports this sink serves; ``DashboardState`` registers one each.
TRANSPORT_SINKS: tuple[str, ...] = ("discord", "telegram", "webex", "feishu")

#: The transports whose owner may answer a bridged approval by replying ``approve``
#: or ``deny`` to it (RFC bridge actions, B4d, B4g). Each needs an inbound reader that
#: knows which message a reply quotes; the others stay read-only until they get one.
REPLY_TRANSPORTS: tuple[str, ...] = ("discord", "telegram", "webex")

#: The marker a critical note's first line carries.
_CRITICAL_MARKER = "Critical:"

#: The ``user:`` prefix of a configured direct target.
_DM_PREFIX = "user:"


def reply_owner(state: Any, transport: str) -> str:
    """The owner's user id on reply transport *transport*, or ``""``. Never raises.

    The one owner rule the messaging layer already owns: the transport must be in
    ``constants.CHANNEL_OWNER_DM_NAMESPACES`` and name its owner through
    ``messaging.transport.owner_direct_target`` (an explicit owner setting, else
    exactly one available, non-learned direct target). Read live, so an owner
    dropped from the allow-list cannot answer.
    """
    try:
        if transport not in REPLY_TRANSPORTS or transport not in CHANNEL_OWNER_DM_NAMESPACES:
            return ""
        live = state.get_channel_transport(transport)
        if live is None:
            return ""
        target = owner_direct_target(live, live.configured_targets())
        return target.removeprefix(_DM_PREFIX) if target.startswith(_DM_PREFIX) else ""
    except Exception:
        return ""


def bound_owner(state: Any) -> str:
    """The owner a bridged decision is bound for, or ``""``. Never raises.

    Slack's configured ``owner_id``, else the owner DM of the first reply transport
    that names one. Only the audit records it: each reader still checks its own owner.
    """
    owner = getattr(state, "owner_id", "")
    if isinstance(owner, str) and owner:
        return owner
    return next((found for name in REPLY_TRANSPORTS if (found := reply_owner(state, name))), "")


#: The most a reply note may render to, in characters, per reply transport: below
#: the transport's per-message cap with room for the delivery leg's display pass, so
#: the note is one message and a reply to it can only quote the message that carries
#: the prompt. Telegram's counts the rendered HTML; Discord sends markdown as written
#: and the delivery leg chunks it at 1900; Webex caps a message in UTF-8 bytes
#: (``webex.client.WEBEX_MAX_TEXT``, 7000), so its budget is bytes too.
_ONE_MESSAGE = 3500
_ONE_DISCORD_MESSAGE = 1800
_ONE_WEBEX_MESSAGE_BYTES = 6000

#: The fewest characters of a cut detail still shown with a prompt: below it, what
#: an Approve would run is not readable enough to consent to, so no prompt is sent.
_MIN_SHOWN = 100


def _fits_one_message(transport: str, text: str) -> bool:
    """Whether *text* is one message on reply transport *transport*, as sent. MAY BLOCK.

    Discord's and Webex's are measured after the delivery leg's display pass
    (``messaging.renderer.display_safe_for``), which can lengthen it (Discord's
    mention defang); Webex's in UTF-8 bytes, its cap's unit.
    """
    if transport == "discord":
        from kiro_crew.discord.transport import DISCORD_CAPABILITIES
        from kiro_crew.messaging.renderer import display_safe_for

        return len(display_safe_for(text, DISCORD_CAPABILITIES)) <= _ONE_DISCORD_MESSAGE
    if transport == "webex":
        from kiro_crew.messaging.renderer import display_safe_for
        from kiro_crew.webex.transport import WEBEX_CAPABILITIES

        shown = display_safe_for(text, WEBEX_CAPABILITIES)
        return len(shown.encode("utf-8")) <= _ONE_WEBEX_MESSAGE_BYTES
    # Lazy: the Telegram renderer is not needed until a note is bound.
    from kiro_crew.telegram.renderer import md_to_telegram_html_safe

    return len(text) <= _ONE_MESSAGE and len(md_to_telegram_html_safe(text)) <= _ONE_MESSAGE


#: How the owner answers a bound note by reply, by what the note asks.
APPROVAL_PROMPT = "Reply **approve** or **deny** to this message."
QUESTION_PROMPT = "Reply with the number of your answer to this message."

#: What separates a question's numbered options on their one line.
_OPTION_SEPARATOR = " · "


def _identity_code_span(name: str) -> str:
    """One MCP identity name in backticks, so the transport shows it as code.

    A backtick in the name is swapped for the look-alike ``ˋ`` (U+02CB) and its
    whitespace collapsed, so the name cannot end its span or the line early.
    """
    return "`" + " ".join(name.split()).replace("`", "\u02cb") + "`"


def _approval_identity_line(note: Mapping[str, Any]) -> str:
    """The ``MCP tool:`` line a pending-approval *note* names, or ``""``.

    The trusted server and tool the note carries
    (:func:`bridge_approval_note.approval_mcp_identity`), through the shared
    ``messaging.renderer.mcp_identity_line``, which scrubs and bounds each name
    before it goes in a code span.
    """
    # Lazy: the shared renderer is not needed until a note is bound.
    from kiro_crew.messaging.renderer import mcp_identity_line

    return mcp_identity_line(*approval_mcp_identity(note), fmt=_identity_code_span)


def _input_is_hidden(text: str) -> bool:
    """Whether approval input *text* cannot be shown as the tool gets it.

    The Slack card's own test (``slack.approval_card.input_is_hidden``) on *text*
    with colour escapes stripped, as the native Telegram card strips them. Read
    before any whitespace is collapsed, which would turn a carriage return or a
    form feed into a space.
    """
    # Lazy: the hidden-input rule lives with the native approval cards.
    from kiro_crew.messaging.display_safety import strip_ansi
    from kiro_crew.slack.approval_card import input_is_hidden

    return input_is_hidden(strip_ansi(text))


def render_reply_text(
    head: str,
    detail: str,
    transport: str,
    prompt: str = APPROVAL_PROMPT,
    *,
    whole: bool = False,
    identity: str = "",
    risk: str = "",
) -> str:
    """*head* (the note) plus what it asks and how to answer, as one message, or ``""``.

    *detail* is what an approval will run, or a question's numbered options;
    *prompt* says how to answer it. *whole* refuses any cut: a question's options
    must all be readable in full before a number can pick one. *identity* is the
    approval's ``MCP tool:`` line (:func:`_approval_identity_line`), shown under
    *head* and above the detail; ``""`` adds no line.

    *detail* is scrubbed for display FIRST, so the cut can never sever a credential
    the scan would have caught, then collapsed to one line and cut the way
    Telegram's own approval card shows a call's input; every backtick is followed
    by a zero-width space, so untrusted input can neither close the code fence nor
    render as markup. The cut shrinks until the whole text is one message on
    *transport*; ``""`` when it would have to fall below :data:`_MIN_SHOWN`, and
    then the note carries no prompt. MAY BLOCK: run it off the loop.

    An approval's *detail* that :func:`_input_is_hidden` is not shown:
    ``messaging.approval.INPUT_HIDDEN`` takes its place and the prompt stays, as on
    the native approval cards. *risk*, the host's own high-risk line for the call
    (``bridge_approval_note.APPROVAL_RISK_KEY``), is then shown above it; nothing
    is read back off the hidden *detail*. A question (*whole*) is not tested.
    """
    # Lazy: the shared display scrub and the input cut live with Telegram's renderer.
    from kiro_crew.telegram.renderer import _APPROVAL_INPUT_CHARS, _display_safe

    lead = f"{head}\n{identity}" if identity else head
    if not whole and _input_is_hidden(detail):
        # Such a character would make the fence read other than what the tool
        # gets. Tested on the input as it came, before the scrub can drop it and
        # before the backtick break adds a zero-width space of its own.
        from kiro_crew.messaging.approval import INPUT_HIDDEN

        prompt = f"{INPUT_HIDDEN}\n{prompt}"
        if not risk.strip():
            text = f"{lead}\n\n{prompt}"
            return text if _fits_one_message(transport, text) else ""
        detail = risk
    shown = " ".join(_display_safe(" ".join(detail.split())).split())
    cut = _APPROVAL_INPUT_CHARS
    while cut >= _MIN_SHOWN:
        if whole and len(shown) > cut:
            return ""
        part = shown if len(shown) <= cut else shown[: cut - 1].rstrip() + "…"
        part = part.replace("`", "`\u200b")
        text = f"{lead}\n\n```\n{part}\n```\n{prompt}"
        if _fits_one_message(transport, text):
            return text
        cut //= 2
    return ""


#: The host's line under a fence whose hidden characters are drawn as codes.
CODES_LINE = "Characters you cannot see are shown as codes, like [U+200C]."

#: A drawn code, and a typed ``[`` that would read as the start of one.
_CODE_RE = re.compile(r"\[U\+([0-9A-F]{4,6})\]")
_TYPED_CODE_RE = re.compile(r"\[(?=U\+[0-9A-F]{4,6}\])")


def _coded_input(detail: str) -> tuple[str, str]:
    """*detail* with each hidden character drawn as ``[U+XXXX]``, and without them.

    The characters are the ones :func:`_input_is_hidden` hides for, on its own
    reading: colour escapes stripped, a CRLF and a closing carriage return as line
    breaks. A typed ``[`` that opens the text of a code is drawn as ``[U+005B]``,
    so a code in the result is always one drawn here.
    """
    # Lazy: the hidden-character rule lives with the native approval cards.
    from kiro_crew.messaging.approval_scan import _has_hidden_chars
    from kiro_crew.messaging.display_safety import strip_ansi

    text = strip_ansi(detail).removesuffix("\r").replace("\r\n", "\n")
    hidden = [ord(ch) for ch in set(text) if _has_hidden_chars(ch)]
    coded = _TYPED_CODE_RE.sub("[U+005B]", text).translate({cp: f"[U+{cp:04X}]" for cp in hidden})
    return coded, text.translate(dict.fromkeys(hidden))


def _wire_forms(text: str, transport: str, capabilities: Any) -> list[str]:
    """What the delivery leg would hand the client for *text*, or ``[]``. MAY BLOCK.

    The leg's own passes in its own order (``_deliver_channel_dm``: the display
    pass, the options pass, the chunker) with the live transport's *capabilities*;
    for Telegram also the HTML it renders, beside the plain text it sends when that
    is refused. ``[]`` unless it is one message that Telegram's client cap leaves
    whole (the chunker's own limit is under Discord's and Webex's).
    """
    # Lazy: the shared renderer is not needed until a note is bound.
    from kiro_crew.messaging.renderer import (
        chunk_for_transport,
        display_safe_for,
        render_options_as_text,
    )
    from kiro_crew.platform.context import redact_via_context

    shown = display_safe_for(text, capabilities, redactor=redact_via_context)
    forms = chunk_for_transport(
        render_options_as_text(shown, capabilities), capabilities, redactor=redact_via_context
    )
    if len(forms) != 1:
        return []
    if transport == "telegram":
        from kiro_crew.telegram.client import TELEGRAM_MAX_TEXT
        from kiro_crew.telegram.renderer import md_to_telegram_html_safe

        forms.append(md_to_telegram_html_safe(forms[0]))
        if any(len(form.encode("utf-16-le")) // 2 > TELEGRAM_MAX_TEXT for form in forms):
            return []
    return forms


def _coded_reply_text(
    head: str, detail: str, transport: str, capabilities: Any, identity: str = "", risk: str = ""
) -> str:
    """The reply note that shows a hidden approval *detail* with codes, or ``""``. MAY BLOCK.

    ``""`` keeps the note :func:`render_reply_text` built, which hides the input.
    The coded note is :func:`render_reply_text` of :func:`_coded_input` with
    :data:`CODES_LINE` above the prompt. It is returned only when what the leg would
    send for it (:func:`_wire_forms`) is, with the codes and that line taken out,
    exactly what the leg would send for the same input without its hidden
    characters: a later pass that masks, cuts or rewrites one and not the other
    keeps the input hidden. So does input the display scrub masks as the tool gets
    it, and a note that carries the host's *risk* line apart from its detail.
    """
    # Lazy: the shared display scrub lives with Telegram's renderer.
    from kiro_crew.messaging.display_safety import strip_ansi
    from kiro_crew.telegram.renderer import _display_safe

    if not _input_is_hidden(detail) or (risk.strip() and not detail.startswith(risk)):
        return ""
    coded, twin = _coded_input(detail)
    if not twin.strip() or _display_safe(detail) != strip_ansi(detail):
        return ""
    prompt = f"{CODES_LINE}\n{APPROVAL_PROMPT}"
    shown = render_reply_text(head, coded, transport, prompt, identity=identity)
    plain = render_reply_text(head, twin, transport, identity=identity)
    ours, mains = (_wire_forms(text, transport, capabilities) for text in (shown, plain))
    undrawn = [
        _CODE_RE.sub(
            lambda m: "[" if m[1] == "005B" else "", form.replace(f"{CODES_LINE}\n", "", 1)
        )
        for form in ours
    ]
    return shown if mains and undrawn == mains else ""


def _text(note: Mapping[str, Any], field: str) -> str:
    value = note.get(field)
    return value if isinstance(value, str) else ""


def render_transport_text(note: Mapping[str, Any]) -> str:
    """The note as markdown: bold title, body, then the deep-link path as text."""
    title, body, url = (_text(note, field) for field in ("title", "body", "url"))
    head = f"**{title}**" if title else ""
    if note.get("priority") == "critical":
        head = f"{_CRITICAL_MARKER} {head}".rstrip()
    return "\n".join(line for line in (head, body, url) if line)


class TransportBridgeSink:
    """Deliver bridged notes to the owner DM on one ``MessagingTransport``.

    *state* is the gateway's ``DashboardState``; *transport* is the channel type,
    one of ``bridge.BRIDGE_TRANSPORTS``. On a :data:`REPLY_TRANSPORTS` transport a
    bound pending approval also shows the MCP server and tool it names, what it will
    run and how to answer, and each delivered message is linked to its token by
    ``<chat id>:<message id>``.
    """

    def __init__(self, state: Any, transport: str) -> None:
        self._state = state
        self.transport = transport

    async def deliver(self, note: Mapping[str, Any]) -> None:
        live = self._state.get_channel_transport(self.transport)
        if live is None:
            raise BridgeTransportUnavailable(f"{self.transport} is not connected")
        if not live.capabilities.supports_proactive_send:
            raise BridgeTransportUnavailable(f"{self.transport} cannot send proactively")
        if self.transport not in CHANNEL_OWNER_DM_NAMESPACES:
            # The owner-DM leg infers the owner from configured targets; a channel
            # that mixes learned peers into them could name a stranger instead.
            raise BridgeTransportUnavailable(f"{self.transport} cannot name its owner")
        # Lazy: the dashboard handlers import the notification settings, which
        # import the bridge.
        from kiro_crew.dashboard.handlers import messaging

        token, action_detail, prompt = self._reply_action(note)
        text = render_transport_text(note)
        if token:
            from kiro_crew.messaging.approval import INPUT_HIDDEN

            identity, risk = _approval_identity_line(note), _text(note, APPROVAL_RISK_KEY)
            # Off the loop: the display scan reads the whole, model-authored detail.
            reply_text = await asyncio.to_thread(
                render_reply_text,
                text,
                action_detail,
                self.transport,
                prompt,
                whole=prompt == QUESTION_PROMPT,
                identity=identity,
                risk=risk,
            )
            if prompt == APPROVAL_PROMPT and INPUT_HIDDEN in reply_text:
                # The hidden input is shown with codes when the leg would send it
                # as it sends the same input without its hidden characters.
                coded = await asyncio.to_thread(
                    _coded_reply_text,
                    text,
                    action_detail,
                    self.transport,
                    live.capabilities,
                    identity,
                    risk,
                )
                reply_text = coded or reply_text
            text, token = (reply_text, token) if reply_text else (text, "")
        posted: list[tuple[str, str]] = []
        sent, code, detail = await messaging._deliver_channel_dm(
            self._state,
            self.transport,
            text,
            caller_session="",
            markdown=True,
            posted=posted,
        )
        registry = getattr(self._state, "bridge_actions", None)
        if token and registry is not None and len(posted) == 1:
            # Keyed by its chat and message id: a reply quotes one message, and a
            # message id alone repeats across chats. Only a note that went out as ONE
            # message is linked: a part without the prompt is not consent, so a note
            # the leg still split, whatever lengthened it, answers nothing.
            [(conversation_id, message_id)] = posted
            registry.link_message(self.transport, f"{conversation_id}:{message_id}", token)
        if sent:
            return
        if not code:
            # The leg's soft miss: no single configured owner DM to address.
            raise BridgeTransportUnavailable(f"{self.transport} names no owner DM")
        raise RuntimeError(f"{self.transport} delivery refused: {code}")

    def _reply_action(self, note: Mapping[str, Any]) -> tuple[str, str, str]:
        """The note's action token, detail and prompt when its owner may answer here.

        ``("", "", "")`` unless this is a reply transport whose owner DM is known, and
        the note is a bound pending approval carrying something to show (a reply the
        owner cannot read the call for is not consent), or a bound pending question
        carrying its options, shown numbered from 1 as the reply names them.
        """
        none = ("", "", "")
        if not reply_owner(self._state, self.transport):
            return none
        token = note.get(ACTION_TOKEN_KEY)
        if not isinstance(token, str) or not token:
            return none
        if is_pending_approval_note(note):
            detail = note.get(APPROVAL_DETAIL_KEY)
            if not isinstance(detail, str) or not detail.strip():
                return none
            return token, detail, APPROVAL_PROMPT
        if is_pending_question_note(note):
            labels = note.get(OPTIONS_KEY)
            if not isinstance(labels, list) or not labels:
                return none
            if not all(isinstance(label, str) and label.strip() for label in labels):
                return none
            # A label carrying the separator could read as another numbered option,
            # so such a card is answered in the dashboard or on Slack instead.
            if any(_OPTION_SEPARATOR.strip() in label for label in labels):
                return none
            options = _OPTION_SEPARATOR.join(f"{n}. {label}" for n, label in enumerate(labels, 1))
            return token, options, QUESTION_PROMPT
        return none
